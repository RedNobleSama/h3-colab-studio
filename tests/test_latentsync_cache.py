"""Exercise the optional LatentSync cache entirely on temporary files."""
from contextlib import redirect_stdout
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from colab import ai_lipsync_install as installer, runtime_cache


class LatentSyncCache(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "runtime"
        self.root.mkdir()
        self.cache = Path(temp.name) / "cache"
        self.repo = self.root / "repo"
        for factory in (patch.multiple(installer, ROOT=self.root, REPO=self.repo,
                                      PYTHON=self.root / ".venv/bin/python"),
                        patch.dict(os.environ, H3_LATENTSYNC_CACHE=str(self.cache)),
                        redirect_stdout(io.StringIO())):
            factory.__enter__()
            self.addCleanup(factory.__exit__, None, None, None)

    def test_offline_weights_and_corruption_repair(self):
        weight = b"model"
        sha = hashlib.sha256(weight).hexdigest()
        manifest = {"checkpoints/weights.pt": 5, installer.FACE_DIR + "/face.onnx": 5}
        for name in manifest:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(weight)
        download = Mock(side_effect=lambda *args, **kw: (kw["local_dir"] / args[1]).write_bytes(weight))
        with patch.multiple(installer, FACE_WEIGHTS={"face.onnx": sha},
                            MODELS=[("repo", "rev", "checkpoints", {"weights.pt": sha})]), \
                patch.dict(sys.modules, huggingface_hub=SimpleNamespace(hf_hub_download=download)), \
                patch.object(installer.urllib.request, "urlopen", side_effect=AssertionError("offline")):
            self.assertEqual(installer._install_models(), manifest)
            shutil.rmtree(self.repo)
            self.assertEqual(installer._install_models(), manifest)
            download.assert_not_called()
            cached = self.cache / "models/checkpoints/weights.pt"
            cached.write_bytes(b"other")
            (self.repo / "checkpoints/weights.pt").unlink()
            self.assertEqual(installer._install_models(), manifest)
            download.assert_called_once()
            self.assertEqual(cached.read_bytes(), weight)
            self.assertFalse(list(self.cache.rglob("*.part")))

    def test_uses_private_managed_interpreter(self):
        with patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=installer.REVISION)) as run:
            installer._install_environment()
        venv = next(call for call in run.call_args_list if "venv" in call.args[0])
        self.assertIn("--managed-python", venv.args[0])
        self.assertEqual(venv.kwargs["env"]["UV_PYTHON_INSTALL_DIR"], str(self.root / "python"))
        self.assertEqual(venv.kwargs["env"]["UV_LINK_MODE"], "copy")

    def make_tree(self, folder, key):
        py = folder / "python/3.10/bin/python"
        py.parent.mkdir(parents=True)
        py.touch(mode=0o755)
        venv = folder / ".venv/bin/python"
        venv.parent.mkdir(parents=True)
        venv.symlink_to("../../python/3.10/bin/python")
        (folder / "environment.key").write_text(key)
        for name in ("scripts/inference.py", "configs/unet/stage2_512.yaml", "latentsync/utils/face_detector.py"):
            path = folder / "repo" / name
            path.parent.mkdir(parents=True)
            path.touch()

    def test_environment_cache_key_and_startup_probe(self):
        key = installer._environment_key()
        with patch.object(installer, "REVISION", "new"):
            self.assertNotEqual(key, installer._environment_key())

        def stage(archive, folder, fingerprint):
            self.assertEqual((archive, fingerprint), (self.cache / "env.tar.gz", key))
            self.make_tree(folder, key)
            return True

        helper = SimpleNamespace(restore_tree=stage, save_tree=Mock())
        with patch.dict(sys.modules, h3_runtime_cache=helper), patch.object(subprocess, "run") as run:
            run.side_effect = subprocess.CalledProcessError(1, "probe")
            self.assertFalse(installer._restore_environment(self.cache, key))
            self.assertFalse(list(self.root.iterdir()))
            run.side_effect = None
            self.assertTrue(installer._restore_environment(self.cache, key))
            self.assertTrue(installer._valid_environment(self.root, key))
            for name in ("ready.json", "credentials.json", "repo/checkpoints", "repo/.cache"):
                (self.root / name).touch()
            installer._save_environment(self.cache, key)
            skipped = helper.save_tree.call_args.kwargs["exclude"]
            self.assertCountEqual(skipped, ["ready.json", "credentials.json", "repo/checkpoints", "repo/.cache"])
            installer.PYTHON.unlink()
            installer.PYTHON.symlink_to(sys.executable)
            self.assertFalse(installer._valid_environment(self.root, key))

    def test_opt_out_and_unavailable_storage(self):
        os.environ.pop("H3_LATENTSYNC_CACHE")
        self.assertIsNone(installer._cache())
        self.assertFalse(installer._restore_environment(None, installer._environment_key()))
        self.cache.touch()
        os.environ["H3_LATENTSYNC_CACHE"] = str(self.cache)
        self.assertIsNone(installer._cache())

    def test_real_archive_roundtrip_filters_models_and_relocates_internal_python_link(self):
        key = installer._environment_key()
        self.make_tree(self.root, key)
        exe = installer.PYTHON.resolve()
        installer.PYTHON.unlink()
        installer.PYTHON.symlink_to(exe)
        (self.repo / "checkpoints").mkdir()
        (self.repo / "checkpoints/large.pt").touch()
        (self.root / "secret").touch()
        with patch.dict(sys.modules, h3_runtime_cache=runtime_cache), patch.object(subprocess, "run"):
            installer._save_environment(self.cache, key)
            self.root.rename(self.root.with_name("old"))
            self.root.mkdir()
            self.assertTrue(installer._restore_environment(self.cache, key))
        self.assertFalse(installer.PYTHON.readlink().is_absolute())
        self.assertEqual(installer.PYTHON.resolve(strict=True), exe)
        self.assertFalse((self.root / "secret").exists())
        self.assertFalse((self.repo / "checkpoints").exists())
