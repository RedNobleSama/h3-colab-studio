"""Offline checks for optional AI enhancement nodes, batching and notebook downloads."""
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from colab import ai_enhance, ai_lipsync, build_notebook
from h3_studio import enhance_graph as graph
from tests import test_sd_notebook


WEIGHTS = {
    graph.SEED_MODEL: (3392794232, "a0226eaa2c3e6f47ae5ce83225120f16479da890ced1a3bc32b1a14619787914"),
    graph.SEED_VAE: (501324814, "20678548f420d98d26f11442d3528f8b8c94e57ee046ef93dbb7633da8612ca1"),
    graph.RIFE_MODEL: (22674688, "151874592c877740e5db11522f4514df569eeafb0a0fcb2696f16e9e8d317c94"),
}


def catalog():
    names = ("LoadVideo", "SaveVideo", "FrameInterpolate", "VAEEncode", "VAEDecode", "KSampler",
             "SeedVR2Conditioning", "SeedVR2Preprocess", "SeedVR2PostProcessing")
    nodes = {name: {} for name in names}
    nodes.update({
        "UNETLoader": {"input": {"required": {"unet_name": [[graph.SEED_MODEL]]}}},
        "VAELoader": {"input": {"required": {"vae_name": [[graph.SEED_VAE]]}}},
        "FrameInterpolationModelLoader": {"input": {
            "required": {"model_name": ["COMBO", {"options": [graph.RIFE_MODEL]}]}}},
    })
    for cls in (ai_enhance.H3EnhanceVideo, ai_lipsync.H3LatentSync):
        nodes[cls.__name__] = {"input": cls.INPUT_TYPES(), "output": cls.RETURN_TYPES}
    return json.loads(json.dumps(nodes))


class TestEnhanceGraph(unittest.TestCase):
    def test_seven_possible_workflows_and_original_audio(self):
        for mask in range(1, 8):
            seed, rife, lips = (bool(mask & n) for n in (1, 2, 4))
            with self.subTest(mask=mask):
                wf = graph.build_workflow("a.mp4", seedvr2=seed, rife=rife, latentsync=lips,
                                          resolution=720, fps=30000/1001)
                self.assertEqual("latentsync" in wf, lips)
                self.assertEqual("load" in wf, not lips)
                self.assertEqual("model" in wf and "vae" in wf, seed)
                self.assertEqual("interp" in wf, rife)
                self.assertEqual("enhance" in wf, seed or rife)
                if lips:
                    self.assertEqual(wf["latentsync"]["inputs"], {"video": "a.mp4", "audio": "a.mp4"})
                if seed or rife:
                    options = wf["enhance"]["inputs"]
                    self.assertEqual(options["video"], ["latentsync" if lips else "load", 0])
                    self.assertEqual(options["fps"], 30000/1001)
                    self.assertEqual(options["resolution"], 720 if seed else 0)
                    self.assertEqual("interp_model" in options, rife)
                self.assertEqual(wf["sv"]["inputs"]["video"], ["enhance" if seed or rife else "latentsync", 0])
                self.assertEqual(wf["sv"]["inputs"]["format.codec"], "h264")
        wf = graph.build_workflow("a.mp4", audio="b.wav", latentsync=True, seedvr2=True, rife=True)
        self.assertEqual(wf["latentsync"]["inputs"]["audio"], "b.wav")

    def test_bad_inputs(self):
        defaults = dict(video="a.mp4", seedvr2=True, rife=False, latentsync=False)
        for patch_args in (dict(video="../bad.mov"), dict(video=None), dict(rife=1), dict(seedvr2=False),
                           dict(rife=True, fps=61), dict(fps=float("nan")), dict(resolution=2048),
                           dict(latentsync=True, audio="path/sub.wav")):
            with self.subTest(patch_args=patch_args), self.assertRaises(ValueError):
                graph.build_workflow(**{**defaults, **patch_args})

    def test_independent_capability_checks(self):
        inventory = catalog()
        self.assertEqual(graph.missing_features(inventory), {"rife": [], "seedvr2": [], "latentsync": []})
        del inventory["SeedVR2Conditioning"]
        inventory["VAELoader"]["input"]["required"]["vae_name"] = [[]]
        inventory["FrameInterpolationModelLoader"]["input"]["required"]["model_name"] = [["other.safetensors"]]
        missing = graph.missing_features(inventory)
        self.assertCountEqual(missing["seedvr2"], ["SeedVR2Conditioning", graph.SEED_VAE])
        self.assertEqual(missing["rife"], [graph.RIFE_MODEL])
        self.assertEqual(missing["latentsync"], [])
        inventory = catalog()
        del inventory["H3EnhanceVideo"]["input"]["optional"]["interp_model"]
        inventory["H3LatentSync"]["output"] = ["IMAGE"]
        self.assertEqual(graph.missing_features(inventory), {
            "rife": ["H3EnhanceVideo.interp_model"], "seedvr2": [], "latentsync": ["H3LatentSync.VIDEO"]})


class TestEnhanceNotebook(unittest.TestCase):
    def setUp(self):
        self.fixture = test_sd_notebook.TestSDNotebook()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_standalone_and_verified_incremental_downloads(self):
        flags = dict(INSTALL_H3=False, INSTALL_IMAGE=False, INSTALL_SDXL=False)
        self.assertFalse(self.fixture.install(**flags)["MODEL_LIST"])
        with patch.dict(test_sd_notebook.CHECKPOINTS, WEIGHTS), patch("shutil.which", return_value="/bin/ffmpeg"):
            opts = dict(**flags, INSTALL_SEEDVR2=True, INSTALL_RIFE=True)
            installed = self.fixture.install(**opts)
            self.assertEqual(installed["SD_CHECKS"], {})
            self.assertCountEqual(installed["MODEL_CHECKS"], WEIGHTS)
            self.assertCountEqual(self.fixture.downloads, [
                ("Comfy-Org/SeedVR2", "diffusion_models/" + graph.SEED_MODEL),
                ("Comfy-Org/SeedVR2", "vae/" + graph.SEED_VAE),
                ("Comfy-Org/Frame-Interpolation", "frame_interpolation/" + graph.RIFE_MODEL),
            ])
            self.assertEqual(self.fixture.install(**opts)["needed"], 0)
            self.assertEqual(len(self.fixture.downloads), 3)
            node = self.fixture.comfy / "custom_nodes/h3_enhance/__init__.py"
            self.assertEqual(node.read_text(), build_notebook.ENHANCE_FILES["ai_enhance.py"])
            self.fixture.corrupt.add(graph.RIFE_MODEL)
            (self.fixture.comfy / "models/frame_interpolation" / graph.RIFE_MODEL).write_bytes(b"incomplete")
            with self.assertRaisesRegex(RuntimeError, "校验失败"):
                self.fixture.install(**opts)

    def test_optional_lipsync_install(self):
        with patch("subprocess.run") as run:
            self.fixture.install(INSTALL_H3=False, INSTALL_IMAGE=False, INSTALL_SDXL=False, INSTALL_LATENTSYNC=True)
        self.assertFalse(self.fixture.downloads)
        installer = self.fixture.root / "ai_lipsync_install.py"
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args, ([sys.executable, str(installer)],))
        self.assertTrue(kwargs.get("check"))
        self.assertEqual(
            kwargs.get("env", {}).get("H3_LATENTSYNC_CACHE"),
            str(self.fixture.root / "drive/MyDrive/h3-colab/latentsync"),
        )
        self.assertIn("LatentSync", installer.read_text())
        self.assertIn("H3LatentSync", (self.fixture.comfy / "custom_nodes/h3_latentsync/__init__.py").read_text())


class TestWorker(unittest.TestCase):
    def test_restoration_and_interpolation_process_each_pair_and_frame_once(self):
        # An identity restorer plus synthetic midpoints make frame order and
        # continuity observable across the 17-frame boundary without a GPU.
        class Array(list):
            def float(self):
                return self

            def div_(self, _):
                return self

            def clone(self):
                return self[:]

            def __getitem__(self, item):
                value = super().__getitem__(item)
                return Array(value) if isinstance(item, slice) else value

        class Pixel(float):
            def lerp_(self, other, _):
                if self != other:
                    raise AssertionError("Crossfade mixed unrelated frames")

        def interpolate(_, images, multiplier):
            self.assertEqual(multiplier, 2)
            return (Array(x / 2 for x in range(2 * int(images[0]), 2 * int(images[-1]) + 1)),)

        modules = {
            "comfy": Mock(), "comfy.model_management": Mock(),
            "comfy_extras.nodes_frame_interpolation": SimpleNamespace(
                FrameInterpolate=SimpleNamespace(execute=interpolate)),
            "numpy": SimpleNamespace(stack=Array),
            "torch": SimpleNamespace(from_numpy=Array, cat=lambda groups: Array(groups[0] + groups[1])),
        }
        with patch.dict(sys.modules, modules), patch.object(ai_enhance, "_restore", side_effect=lambda x, *_: x):
            for count in (1, 2, 16, 17, 18, 25, 29, 30, 33, 96, 360):
                for resolution, rife in ((0, True), (720, True), (1080, False), (1440, True), (2160, False)):
                    with (self.subTest(count=count, resolution=resolution, rife=rife),
                          patch.object(ai_enhance, "_frames", return_value=map(Pixel, range(count)))):
                        batches = ai_enhance._batches("clip", resolution, None, None, True if rife else None)
                        result = [v for batch in batches for v in batch]
                        expected = [v / 2 for v in range(2*count-1)] + [count-1] if rife else list(range(count))
                        self.assertEqual(result, expected)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_encode_with_and_without_a_short_audio_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, dest = Path(tmp) / "source.mp4", Path(tmp) / "result.mp4"
            for audio in (False, True):
                cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=64x48:d=1"]
                if audio:
                    cmd.extend(["-f", "lavfi", "-i", "sine=d=0.2"])
                subprocess.run([*cmd, "-c:v", "libx264", str(source)], check=True)
                with ai_enhance._encoder(source, dest, 64, 48, Fraction(60000, 1001)) as stream:
                    stream.write(bytes(64 * 48 * 3 * 60))
                streams = json.loads(subprocess.check_output(
                    ["ffprobe", "-v", "error", "-of", "json", "-show_streams", str(dest)]))["streams"]
                self.assertEqual(streams[0]["avg_frame_rate"], "60000/1001")
                self.assertEqual(streams[0]["nb_frames"], "60")
                self.assertEqual(len(streams), 2 if audio else 1)
                if audio:
                    self.assertEqual(streams[1]["codec_name"], "aac")
                    self.assertAlmostEqual(float(streams[1]["duration"]), 1.001, delta=.05)
