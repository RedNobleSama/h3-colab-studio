"""Test the LatentSync boundary offline with real media and a stand-in inference process."""
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

from colab import ai_lipsync as node, ai_lipsync_install as install


class LatentSyncTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.repo = self.root / "repo"
        for name in ("scripts", "configs", "latentsync", "stabilityai", "checkpoints"):
            (self.repo / name).mkdir(parents=True)
        self.mm = Mock()
        modules = {
            "folder_paths": SimpleNamespace(get_input_directory=lambda: str(self.root)),
            "comfy": SimpleNamespace(model_management=self.mm),
            "comfy.model_management": self.mm,
            "comfy_api": SimpleNamespace(),
            "comfy_api.latest": SimpleNamespace(InputImpl=SimpleNamespace(VideoFromFile=lambda stream: stream)),
        }
        for factory in (patch.dict(sys.modules, modules),
                        patch.multiple(node, ROOT=self.root, PYTHON=Path(sys.executable), REPO=self.repo)):
            factory.start()
            self.addCleanup(factory.stop)
        self.model = node.H3LatentSync()

    def test_widget_contract_and_paths(self):
        self.assertEqual(self.model.RETURN_TYPES, ("VIDEO",))
        self.assertEqual(self.model.INPUT_TYPES(), {"required": {"video": ("STRING",), "audio": ("STRING",)}})
        (self.root / "clip.mp4").write_bytes(b"video")
        (self.root / "voice.mp3").write_bytes(b"voice")
        (self.root / "link.mp4").symlink_to(self.root / "clip.mp4")
        self.assertEqual(len(self.model.IS_CHANGED("clip.mp4", "voice.mp3")), 2)
        for name in ("../a.mp4", "link.mp4", "a/b.mp4", "$test.mp4", "a.mp4;ls", "missing.mp4", "voice.mp3"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.model.IS_CHANGED(name, "voice.mp3")
        with self.assertRaises(ValueError):
            self.model.IS_CHANGED("clip.mp4", "other.mp4")

    def test_no_ready_marker_after_failed_install(self):
        ready = self.root / "ready.json"
        ready.write_text("{}")
        with patch.object(install, "ROOT", self.root), patch.object(install.shutil, "which", return_value=True), \
                patch.object(install, "_install_environment", side_effect=OSError("dependency failed")), \
                self.assertRaises(OSError):
            install.main()
        self.assertFalse(ready.exists())
        self.assertFalse(node._ready())

    def test_installer_verifies_downloads_before_reuse(self):
        dummy = b"model"
        sha = hashlib.sha256(dummy).hexdigest()
        weights = {"landmarks.onnx": sha}
        models = [("example", "fixed", "checkpoints", {"network.pt": sha})]

        def fetch(source, name, *, revision, local_dir, force_download):
            self.assertEqual(revision, "fixed")
            (local_dir / name).write_bytes(dummy)

        hub = Mock(side_effect=fetch)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("landmarks.onnx", dummy)
            zipped.writestr("../unwanted.bin", dummy)
        archive.seek(0)
        with patch.multiple(install, REPO=self.repo, FACE_WEIGHTS=weights, MODELS=models), \
                patch.dict(sys.modules, huggingface_hub=SimpleNamespace(hf_hub_download=hub)), \
                patch.object(install.urllib.request, "urlopen", return_value=archive) as url:
            first = install._install_models()
            self.assertEqual(first, install._install_models())
            self.assertEqual(len(first), 2)
            self.assertEqual(hub.call_count, 1)
            self.assertEqual(url.call_count, 1)
            self.assertFalse(list(self.root.rglob("unwanted.bin")))
            (self.repo / "checkpoints/network.pt").write_bytes(b"corrupt")
            hub.side_effect = None
            with self.assertRaisesRegex(RuntimeError, "校验失败"):
                install._install_models()
            self.assertTrue(hub.call_args.kwargs["force_download"])

    def test_interrupt_terminates_inference_group(self):
        proc = Mock(pid=42)
        proc.poll.return_value = None
        with tempfile.TemporaryDirectory() as folder, patch.object(node.subprocess, "Popen", return_value=proc), \
                patch.object(node.os, "killpg", create=True) as kill, self.assertRaises(InterruptedError):
            node._infer(Path(folder), Mock(side_effect=InterruptedError))
        kill.assert_called_once_with(42, node.signal.SIGKILL)
        proc.wait.assert_called_once_with()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_video_timing_audio_and_cleanup(self):
        clip = self.root / "sample.mp4"
        subprocess.run([*node.FFMPEG, "-f", "lavfi", "-i", "color=s=96x64:r=24",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "1",
                        "-c:v", "libx264", "-c:a", "aac", clip], check=True)
        # Emulate upstream's 25 fps output and check that the worker uses the
        # provided audio, not the model output or original silent soundtrack.
        (self.repo / "scripts/inference.py").write_text("""
from pathlib import Path
import subprocess, sys
Path("scripts/workdir").write_text(str(Path.cwd()))
assert "--enable_deepcache" in sys.argv
assert Path("voice.wav").stat().st_size > 100000
subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "input.mp4", "-an",
                "-r", "25", "-c:v", "libx264", "synced.mp4"], check=True)
""")
        manifest = {f"model{i}": 1 for i in range(6)}
        for name in manifest:
            (self.repo / name).write_bytes(b"x")
        (self.root / "ready.json").write_text(json.dumps(manifest))
        self.assertTrue(node._ready())
        for seconds in ("0.3", "1.5", None):
            voice = self.root / "voice.wav"
            if seconds:
                subprocess.run([*node.FFMPEG, "-f", "lavfi", "-i", "sine=frequency=440",
                                "-t", seconds, voice], check=True)
            stream, = self.model.sync(clip.name, voice.name if seconds else clip.name)
            self.assertIsInstance(stream, io.BytesIO)
            work = Path((self.repo / "scripts/workdir").read_text())
            self.assertFalse(work.exists())
            output = self.root / "download.mp4"
            output.write_bytes(stream.read())
            self.assertEqual(node._timing(output), (1, 24))
            track = subprocess.check_output([*node.FFMPEG, "-i", output, "-map", "0:a:0",
                                             "-ac", "1", "-ar", "16000", "-f", "s16le", "-"])
            self.assertAlmostEqual(len(track) / 32000, 1, delta=.05)
            self.assertEqual(any(track[:5000]), bool(seconds))
            self.assertEqual(any(track[-5000:]), seconds == "1.5")
        self.assertEqual(self.mm.unload_all_models.call_count, 3)
        (self.repo / "model1").unlink()
        self.assertFalse(node._ready())


if __name__ == "__main__":
    unittest.main()
