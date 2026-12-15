"""Run the Colab download and startup cells offline using tiny model fixtures."""
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from colab import build_notebook


XL = "sd_xl_base_1.0.safetensors"
V15 = "v1-5-pruned-emaonly.safetensors"
CHECKPOINTS = {
    XL: (6938078334, "31e35c80fc4829d14f90153f4c74cd59c90b779f6afe05a74cd6120b893f7e5b"),
    V15: (4265146304, "6ce0161689b3853acaa03779ec93eafe75a02f4ced659bee03f50797806fa2fa"),
}


class TestSDNotebook(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.comfy = self.root / "ComfyUI"
        self.comfy.mkdir()
        self.checkpoints = self.comfy / "models" / "checkpoints"
        self.cache = self.root / "drive" / "MyDrive" / "h3-colab" / "models"
        self.downloads = []
        self.corrupt = set()

    def download(self, *, repo_id, filename, local_dir):
        self.downloads.append((repo_id, filename))
        path = Path(local_dir) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"?" * len(path.name) if path.name in self.corrupt else path.name.encode())
        return str(path)

    def install(self, profile="自定义", quant=None, **flags):
        source = build_notebook.CELLS[2]["source"].replace("/content", self.root.as_posix())
        source = source.replace('MODEL_PROFILE = "自定义"', f'MODEL_PROFILE = "{profile}"')
        if quant is not None:
            source = source.replace('H3_IMAGE_QUANT = "w4a8"', f'H3_IMAGE_QUANT = "{quant}"')
        for flag, enabled in flags.items():
            source = source.replace(f"{flag} = {not enabled} ", f"{flag} = {enabled} ")
        for name, (size, digest) in CHECKPOINTS.items():
            # Exercise the actual size and checksum logic without fetching model weights.
            self.assertIn(f'{size}, "{digest}"', source)
            source = source.replace(f'{size}, "{digest}"', f'{len(name)}, "{hashlib.sha256(name.encode()).hexdigest()}"')
        modules = {
            "huggingface_hub": SimpleNamespace(hf_hub_download=self.download),
            "safetensors": SimpleNamespace(SafetensorError=ValueError, safe_open=Mock(
                side_effect=lambda *a, **kw: nullcontext({"tensor": 1}))),
            "google.colab": SimpleNamespace(drive=Mock()),
        }
        namespace = {}
        with patch.dict(sys.modules, modules), redirect_stdout(io.StringIO()):
            exec(source, namespace)
        return namespace

    def test_checked_in_notebook_matches_generator(self):
        fresh = build_notebook.build(self.root / "worker.ipynb")
        notebook = build_notebook.COLAB_DIR / "H3_Colab_Worker.ipynb"
        self.assertEqual(fresh.read_bytes(), notebook.read_bytes())

    def test_only_picture_and_sd_video_presets_keep_downloads_incremental(self):
        picture = self.install("只生图 · SDXL", INSTALL_SD15=True)
        self.assertEqual([line[1] for line in picture["MODEL_LIST"]], [XL])
        self.assertEqual(picture["H3_STARTUP_REPORT"]["models"]["downloaded_bytes"], len(XL))
        movie = self.install("SDXL 人物到 H3 视频")
        self.assertEqual(len(movie["MODEL_LIST"]), 13)
        self.assertEqual(movie["H3_STARTUP_REPORT"]["models"]["reused_bytes"], len(XL))
        self.assertEqual(len(self.downloads), 13)
        with self.assertRaisesRegex(ValueError, "预设"):
            self.install("incorrect")

    def test_default_and_incremental_download(self):
        state = self.install()
        self.assertTrue(state["INSTALL_IMAGE"] and state["INSTALL_ENHANCED"])
        self.assertTrue(state["USE_DRIVE_CACHE"])
        self.assertTrue(state["DRIVE_DIRECT"])
        self.assertTrue(state["BACKUP_OUTPUTS_TO_DRIVE"])
        self.assertTrue(state["USE_DRIVE_LORAS"])
        self.assertEqual(set(self.checkpoints.iterdir()), {self.checkpoints / XL})
        self.assertIn(("stabilityai/stable-diffusion-xl-base-1.0", XL), self.downloads)
        self.downloads.clear()
        self.install(INSTALL_SD15=True)
        self.assertEqual(self.downloads, [("stable-diffusion-v1-5/stable-diffusion-v1-5", V15)])
        self.assertEqual((self.checkpoints / V15).read_bytes(), V15.encode())
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            self.assertEqual(self.install(INSTALL_SD15=True)["needed"], 0)
        self.assertEqual(len(self.downloads), 1)

    def test_sd_optional_and_disk_preflight(self):
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(RuntimeError, "空间不足"):
                self.install(USE_DRIVE_CACHE=False, DRIVE_DIRECT=False)
        self.assertFalse(self.downloads)
        self.install(INSTALL_ENHANCED=False, INSTALL_IMAGE=False, INSTALL_SDXL=False)
        self.assertEqual(len(self.downloads), 4)
        self.assertFalse(self.checkpoints.exists())

    def test_reject_incomplete_target_and_invalid_download(self):
        self.checkpoints.mkdir(parents=True)
        dest = self.checkpoints / XL
        dest.write_bytes(b"partial")
        self.corrupt.add(XL)
        with self.assertRaisesRegex(RuntimeError, "校验失败"):
            self.install(USE_DRIVE_CACHE=False, DRIVE_DIRECT=False)
        self.assertEqual(dest.read_bytes(), b"partial")
        self.corrupt.clear()
        self.install(USE_DRIVE_CACHE=False, DRIVE_DIRECT=False)
        self.assertEqual(dest.read_bytes(), XL.encode())

    def test_drive_restore_and_corrupt_cache_repair(self):
        self.install(USE_DRIVE_CACHE=True, DRIVE_DIRECT=False)
        self.downloads.clear()
        dest = self.checkpoints / XL
        dest.unlink()
        self.install(USE_DRIVE_CACHE=True, DRIVE_DIRECT=False)
        self.assertFalse(self.downloads)
        self.assertEqual(dest.read_bytes(), XL.encode())
        dest.unlink()
        (self.cache / XL).write_bytes(b"?" * len(XL))
        self.install(USE_DRIVE_CACHE=True, DRIVE_DIRECT=False)
        self.assertEqual(self.downloads, [("stabilityai/stable-diffusion-xl-base-1.0", XL)])
        self.assertEqual((self.cache / XL).read_bytes(), XL.encode())
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_same_worker_reports_checkpoints_before_starting_tunnel(self):
        source = build_notebook.CELLS[3]["source"].replace("/content", self.root.as_posix())
        source = source.replace("ENABLE_TOKEN = True ", "ENABLE_TOKEN = False ")
        (self.root / "cloudflared").touch()

        def start(cmd, *, stdout, **kwargs):
            if "tunnel" in cmd:
                stdout.write("https://test.trycloudflare.com")
                stdout.close()
            return Mock(**{"poll.return_value": None})

        for choices in ([[XL]], ["COMBO", {"options": [XL]}]):
            stats = {"devices": [{"name": "Test", "vram_total": 1}]}
            catalog = {"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": choices}}}}
            doh = {"Status": 0, "Answer": [{"data": "104.16.230.132"}]}
            responses = [io.BytesIO(json.dumps(data).encode()) for data in (stats, catalog, doh, stats)]
            output = io.StringIO()
            state = {"SD_CHECKS": {XL: None, V15: None}}
            with (patch("subprocess.Popen", side_effect=start) as launch,
                  patch("subprocess.run", side_effect=AssertionError("unexpected external command")),
                  patch("urllib.request.urlopen", side_effect=responses) as request,
                  patch("time.sleep"), redirect_stdout(output)):
                try:
                    exec(source, state)
                finally:
                    state["comfy_log"].close()
            self.assertEqual(launch.call_count, 2)
            self.assertEqual(request.call_args_list[1].args[0], "http://127.0.0.1:8188/object_info/CheckpointLoaderSimple")
            self.assertEqual(state["checkpoints"], [XL])
            self.assertIn("未识别到 " + V15, output.getvalue())

    def test_h3_image_standalone_profile_and_quant_selection(self):
        standalone = self.install("只生图 · H3 Image")
        self.assertEqual(
            standalone["MODEL_LIST"],
            [
                ("Comfy-Org/MiniMax-H3-Image", "diffusion_models/minimax_h3_image_pruned_w4a8.safetensors", "diffusion_models"),
                ("Comfy-Org/MiniMax-H3-Image", "vae/minimax_h3_image_vae_fp16.safetensors", "vae"),
                ("Comfy-Org/MiniMax-H3-Image", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "text_encoders"),
            ],
        )
        self.downloads.clear()
        int8 = self.install("只生图 · H3 Image", quant="int8_convrot")
        self.assertEqual(
            int8["MODEL_LIST"][0],
            ("Comfy-Org/MiniMax-H3-Image", "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors", "diffusion_models"),
        )
        # Reuses VAE and text encoder, only downloads the new int8_convrot UNET.
        self.assertEqual(
            self.downloads,
            [("Comfy-Org/MiniMax-H3-Image", "diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors")],
        )
