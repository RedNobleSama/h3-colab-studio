"""Execute both generated worker forms across disposable simulated Colab VMs."""
import io
import json
import os
import runpy
from contextlib import ExitStack, nullcontext, redirect_stdout
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error

from colab import build_notebook


class TestQuickStart(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        notebook = build_notebook.build_quick(self.root / "quick.ipynb")
        self.assertEqual(notebook.read_bytes(), (build_notebook.COLAB_DIR / "H3_Quick_Start.ipynb").read_bytes())
        cells = [c for c in json.loads(notebook.read_text())["cells"] if c["cell_type"] == "code"]
        self.assertEqual(len(cells), 1)
        self.source = cells[0]["source"].replace("/content", str(self.root))
        for name in ["INSTALL_SDXL", "INSTALL_IMAGE", "INSTALL_ENHANCED"]:
            self.source = self.source.replace(name + " = True ", name + " = False ")
        self.calls = []
        self.drive = Mock()
        self.output = Mock()
        self.download = Mock(side_effect=self.model)
        self.colab = SimpleNamespace(drive=self.drive, output=self.output,
                                     userdata=SimpleNamespace(get=Mock(return_value="hf-private")))
        torch = Mock(version=SimpleNamespace(cuda="13.0"))
        torch.cuda.get_device_capability.return_value = (8, 9)
        torch.cuda.get_device_properties.return_value.total_memory = 24 * 2**30
        modules = {
            "google.colab": self.colab,
            "torch": torch,
            "huggingface_hub": SimpleNamespace(hf_hub_download=self.download),
            "safetensors": SimpleNamespace(SafetensorError=ValueError,
                                          safe_open=lambda *a, **kw: nullcontext({"weights": 1})),
        }
        stack.enter_context(patch.dict(sys.modules, modules))
        stack.enter_context(patch.dict(os.environ, {}))
        stack.enter_context(patch.object(sys, "path", list(sys.path)))
        stack.enter_context(patch("importlib.metadata.distributions", return_value=[]))
        stack.enter_context(patch("subprocess.run", side_effect=self.run_command))
        self.git = stack.enter_context(patch("subprocess.check_output", return_value="1"*40))
        self.process = stack.enter_context(patch("subprocess.Popen", side_effect=self.start_process))
        stack.enter_context(patch("urllib.request.urlopen", side_effect=self.stats))
        self.local = stack.enter_context(patch("urllib.request.build_opener")).return_value.open
        self.local.side_effect = self.stats
        self.tunnel_link = "https://active.trycloudflare.com"
        self.queue = {"queue_running": [], "queue_pending": []}
        stack.enter_context(patch("time.sleep"))
        self.log = stack.enter_context(redirect_stdout(io.StringIO()))
        self.active = {}
        self.archive = self.root / "drive/MyDrive/h3-colab/environment/worker.tar.gz"
        self.working = self.root / "ComfyUI"
        self.home = self.root / "h3-studio-runtime"

    def model(self, *, repo_id, filename, local_dir):
        path = Path(local_dir) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"small fixture")
        return str(path)

    def run_command(self, cmd, **kw):
        if cmd[0] == "nvidia-smi":
            return SimpleNamespace(stdout="580.88\n")
        if cmd[:2] == ["git", "clone"]:
            dest = Path(cmd[-1])
            dest.mkdir(parents=True)
            (dest / "main.py").write_text("pass")
            (dest / "__init__.py").touch()
            (dest / ".git").mkdir()
        elif cmd[1:3] == ["-m", "venv"]:
            folder = Path(cmd[-1]) / "bin"
            folder.mkdir(parents=True)
            (folder / "python").touch()
        elif cmd[1:3] == ["-m", "pip"]:
            pass
        elif cmd[0] == "wget":
            Path(cmd[3]).write_bytes(b"cloudflared")
        elif cmd[1:4] == ["-E", "-s", "-c"]:
            self.assertTrue(Path(cmd[0]).exists())
            return SimpleNamespace(stdout="CUDA test", returncode=0)
        else:
            self.fail(f"Unexpected command {cmd[0]}")
        self.calls.append(cmd)

    def start_process(self, cmd, *, stdout, **kw):
        if "tunnel" in cmd or "nokey@localhost.run" in cmd:
            if "tunnel" in cmd:
                self.assertEqual(Path(cmd[0]), self.home / "cloudflared")
            self.assertFalse({"HF_TOKEN", "H3_AUTH_SHA256", "H3_COLAB_TOKEN"} & kw["env"].keys())
            stdout.write(self.tunnel_link)
            stdout.close()
        else:
            self.assertEqual(Path(cmd[0]), self.home / "env/bin/python")
            self.assertTrue((Path(kw["cwd"]) / "main.py").exists())
            self.assertTrue(kw["env"]["H3_AUTH_SHA256"])
            self.assertNotIn("HF_TOKEN", kw["env"])
            self.addCleanup(stdout.close)
        proc = Mock()
        proc.poll.return_value = None
        proc.terminate.side_effect = lambda: setattr(proc.poll, "return_value", 0)
        return proc

    def stats(self, request, **kw):
        url = request if isinstance(request, str) else request.full_url
        if url.startswith("https://cloudflare-dns.com/dns-query"):
            self.assertIsNone(request.get_header("Authorization"))
            return io.BytesIO(json.dumps({"Status": 0, "Answer": [{"data": "104.16.230.132"}]}).encode())
        if url.startswith("https://") and url.endswith("/system_stats"):
            self.assertIsNone(request.get_header("Authorization"))
            if self.active.get("ENABLE_TOKEN", True):
                raise urllib.error.HTTPError(url, 401, "denied", {}, None)
            return io.BytesIO(json.dumps({"devices": [{"name": "L4", "vram_total": 1}]}).encode())
        self.assertTrue(url.startswith("http://127.0.0.1:8188/"))
        if isinstance(request, str):
            raise urllib.error.HTTPError(request, 401, "denied", {}, None)
        self.assertEqual(request.get_header("Authorization"), "Bearer " + self.active["_worker_token"])
        if request.selector == "/queue":
            data = self.queue
        elif "object_info" in request.full_url:
            data = {"CheckpointLoaderSimple":{"input":{"required":{"ckpt_name":[[]]}}}}
        else:
            data = {"devices":[{"name":"L4", "vram_total":1}]}
        return io.BytesIO(json.dumps(data).encode())

    def run_cell(self):
        exec(self.source, self.active)

    def use_step_three(self):
        self.source = build_notebook.CELLS[3]["source"].replace("/content", str(self.root))
        self.working.mkdir()
        (self.working / "main.py").touch()
        self.home.mkdir()
        binary = self.home / "cloudflared"
        binary.touch()
        self.active.update(_H3_TUNNEL_BIN=binary, _H3_PYTHON=self.home / "env/bin/python")

    def test_step_three_checks_live_credentials_and_queue_before_any_changes(self):
        self.use_step_three()
        self.run_cell()
        token = self.active["_worker_token"]
        worker, tunnel = self.active["comfy_proc"], self.active["tunnel_proc"]
        original = self.source
        self.queue["queue_pending"] = [[0, "paid"]]
        self.run_cell()
        self.assertEqual(self.process.call_count, 2)
        for source, queue in (
            (original.replace("ENABLE_TOKEN = True ", "ENABLE_TOKEN = False "), self.queue),
            (original.replace("USE_CUSTOM_TOKEN = False ", "USE_CUSTOM_TOKEN = True "),
             {"queue_running": [[0, "running"]], "queue_pending": []}),
            (original.replace("RESTART_WORKER = False ", "RESTART_WORKER = True "), {}),
        ):
            self.source, self.queue = source, queue
            with self.assertRaisesRegex(RuntimeError, "未重启"):
                self.run_cell()
            self.assertTrue(self.active["ENABLE_TOKEN"])
            self.assertFalse(self.active["USE_CUSTOM_TOKEN"])
            self.assertEqual(self.active["_worker_token"], token)
            self.assertEqual(self.local.call_args.args[0].get_header("Authorization"), "Bearer " + token)
            self.assertEqual(self.local.call_args.args[0].selector, "/queue")
            self.colab.userdata.get.assert_not_called()
            worker.terminate.assert_not_called()
            tunnel.terminate.assert_not_called()
        self.queue = {"queue_running": [], "queue_pending": []}
        self.run_cell()
        worker.terminate.assert_called_once()
        tunnel.terminate.assert_called_once()
        self.assertNotEqual(self.active["_worker_token"], token)
        self.assertEqual(self.process.call_count, 4)
        self.assertNotIn(token, self.log.getvalue())

    def test_step_three_rechecks_queue_after_secret_permission_prompt(self):
        self.use_step_three()
        self.run_cell()
        token = self.active["_worker_token"]
        self.source = self.source.replace("USE_CUSTOM_TOKEN = False ", "USE_CUSTOM_TOKEN = True ")
        def approve_secret(_):
            self.queue["queue_pending"] = [[0, "new"]]
            return "fake-token-after-approval"
        self.colab.userdata.get.side_effect = approve_secret
        with self.assertRaisesRegex(RuntimeError, "1 个排队"):
            self.run_cell()
        self.assertEqual(self.active["_worker_token"], token)
        self.active["comfy_proc"].terminate.assert_not_called()
        self.active["tunnel_proc"].terminate.assert_not_called()

    def test_in_flight_submission_is_detected_before_stopping_worker(self):
        self.use_step_three()
        self.run_cell()
        token = self.active["_worker_token"]
        self.active["tunnel_proc"].wait.side_effect = lambda **kw: self.queue["queue_running"].append([0, "new"])
        self.source = self.source.replace("RESTART_WORKER = False ", "RESTART_WORKER = True ")
        with self.assertRaisesRegex(RuntimeError, "1 个运行中"):
            self.run_cell()
        self.assertEqual(self.active["_worker_token"], token)
        self.active["comfy_proc"].terminate.assert_not_called()

    def test_step_three_repairs_dead_tunnel_and_reuses_old_worker_and_outputs(self):
        self.use_step_three()
        self.run_cell()
        token = self.active["_worker_token"]
        worker = self.active["comfy_proc"]
        self.active["tunnel_proc"].poll.return_value = 1
        output = self.working / "output/undownloaded.mp4"
        output.write_bytes(b"generated")
        self.queue["queue_running"] = [[0, "still running"]]
        self.tunnel_link = "https://replacement.trycloudflare.com"
        self.run_cell()
        self.assertEqual(self.active["tunnel_url"], self.tunnel_link)
        self.assertEqual(self.active["H3_STARTUP_REPORT"]["service"], "tunnel")
        self.assertEqual(self.active["_worker_token"], token)
        self.assertIs(self.active["comfy_proc"], worker)
        worker.terminate.assert_not_called()
        self.assertEqual(output.read_bytes(), b"generated")
        self.assertEqual(self.process.call_count, 3)
        self.assertEqual(self.output.eval_js.call_count, 1)
        self.assertIn("查找原任务", self.log.getvalue())

    def test_quick_tunnel_only_skips_setup_and_uses_existing_custom_token(self):
        self.source = self.source.replace("USE_CUSTOM_TOKEN = False ", "USE_CUSTOM_TOKEN = True ")
        self.colab.userdata.get.return_value = "fake-custom-token-for-test"
        self.run_cell()
        worker, tunnel = self.active["comfy_proc"], self.active["tunnel_proc"]
        self.colab.userdata.get.reset_mock()
        self.calls.clear()
        self.run_cell()
        self.assertEqual(self.process.call_count, 2)
        self.source = self.source.replace("RECONNECT_TUNNEL = False ", "RECONNECT_TUNNEL = True ")
        self.tunnel_link = "https://new.trycloudflare.com"
        self.run_cell()
        tunnel.terminate.assert_called_once()
        worker.terminate.assert_not_called()
        self.assertEqual(self.active["_worker_token"], "fake-custom-token-for-test")
        self.assertNotIn(self.active["_worker_token"], self.log.getvalue())
        self.assertEqual(self.active["tunnel_url"], self.tunnel_link)
        self.assertEqual(self.process.call_count, 3)
        self.assertEqual(self.drive.mount.call_count, 1)
        self.colab.userdata.get.assert_not_called()
        self.output.eval_js.assert_not_called()
        self.assertFalse(self.calls)

    def test_step_three_recovers_app_lhr_without_restarting_worker_or_disabling_auth(self):
        self.use_step_three()
        self.source = self.source.replace('TUNNEL_PROVIDER = "auto"', 'TUNNEL_PROVIDER = "localhost.run"')
        self.tunnel_link = "tunneled with tls termination, https://demo.app.lhr.life"
        accepted = False
        probes = []

        def check(request, **kw):
            if not isinstance(request, str) and request.full_url.startswith("https://"):
                probes.append(request.full_url)
                self.assertIsNone(request.get_header("Authorization"))
                if not accepted:
                    return io.BytesIO(b"{}")
            return self.stats(request, **kw)

        with patch("shutil.which", return_value="/usr/bin/ssh"), patch("urllib.request.urlopen", side_effect=check):
            with self.assertRaisesRegex(RuntimeError, "未触发访问口令拦截"):
                self.run_cell()
            self.assertNotIn("tunnel_url", self.active)
            worker, token = self.active["comfy_proc"], self.active["_worker_token"]
            accepted = True
            # Also exercise the recovery cell for a notebook already running on Colab.
            script = self.root / "reconnect.py"
            script.write_text(build_notebook.RECONNECT_SRC.replace("/content", str(self.root)))
            restore = runpy.run_path(str(script))["reuse_worker"]
            self.assertTrue(restore(self.active, self.active.get("_h3_start_signature"), reconnect=True))
            self.assertEqual(self.active["tunnel_url"], "https://demo.app.lhr.life")
            self.assertEqual(set(probes), {"https://demo.app.lhr.life/system_stats"})
            self.assertIs(self.active["comfy_proc"], worker)
            self.assertEqual(self.active["_worker_token"], token)
            worker.terminate.assert_not_called()
            self.assertEqual(self.process.call_count, 3)
            self.run_cell()
            self.assertEqual(self.process.call_count, 3)

    def test_tunnel_failure_preserves_previous_address_and_processes(self):
        self.use_step_three()
        self.run_cell()
        previous = {key: self.active[key] for key in ("tunnel_url", "tunnel_proc", "comfy_proc", "_worker_token")}
        self.source = self.source.replace("RECONNECT_TUNNEL = False ", "RECONNECT_TUNNEL = True ")
        self.tunnel_link = "https://bad.trycloudflare.com.invalid"
        with self.assertRaisesRegex(RuntimeError, "未能获取"):
            self.run_cell()
        for key, value in previous.items():
            self.assertEqual(self.active[key], value)
        self.active["comfy_proc"].terminate.assert_not_called()
        self.active["tunnel_proc"].terminate.assert_not_called()
        self.assertNotIn(self.tunnel_link, self.log.getvalue())

    def fresh_vm(self):
        # Keep only Drive, exactly as on a new VM.
        self.active = {}
        shutil.rmtree(self.home)
        shutil.rmtree(self.working)
        self.calls.clear()
        self.git.reset_mock()
        self.download.reset_mock()

    def test_preset_overrides_manual_flags_and_ignores_unused_changes_while_busy(self):
        self.source = self.source.replace('MODEL_PROFILE = "自定义"', 'MODEL_PROFILE = "仅 H3 增强视频"')
        self.run_cell()
        self.assertEqual(self.download.call_count, 12)
        self.assertEqual(self.active["H3_STARTUP_REPORT"]["profile"], "仅 H3 增强视频")
        self.queue["queue_running"] = [[1, "paid"]]
        self.source = self.source.replace("INSTALL_IMAGE = False ", "INSTALL_IMAGE = True ")
        self.run_cell()
        self.assertEqual(self.active["H3_STARTUP_REPORT"]["service"], "reused")
        self.assertEqual(self.download.call_count, 12)
        self.source = self.source.replace('MODEL_PROFILE = "仅 H3 增强视频"', 'MODEL_PROFILE = "只生图 · SDXL"')
        with self.assertRaisesRegex(RuntimeError, "未重启"):
            self.run_cell()
        self.active["comfy_proc"].terminate.assert_not_called()
        self.assertEqual(self.download.call_count, 12)

    def test_cold_start_new_vm_then_live_reconnect(self):
        self.run_cell()
        report = self.active["H3_STARTUP_REPORT"]
        self.assertEqual(report["environment"]["action"], "install")
        self.assertEqual(report["environment"]["backup"], "saved")
        self.assertIn("没有环境备份", report["environment"]["reason"])
        self.assertEqual(report["models"]["downloaded_bytes"], 4 * len(b"small fixture"))
        self.assertEqual(report["service"], "started")
        for secret in (self.active["_worker_token"], "hf-private", self.tunnel_link):
            self.assertNotIn(secret, json.dumps(report))
        self.assertEqual(self.download.call_count, 4)
        self.assertEqual(self.git.call_count, 4)
        self.assertTrue(self.archive.is_file())
        self.colab.userdata.get.assert_called_once_with("HF_TOKEN")
        self.colab.userdata.get.reset_mock()
        self.assertEqual(self.process.call_count, 2)
        self.assertEqual(self.output.eval_js.call_count, 1)
        self.assertNotIn("hf-private", self.log.getvalue())
        (self.working / "input/private.png").write_bytes(b"private")
        self.fresh_vm()
        self.run_cell()
        self.assertFalse(self.calls)
        self.git.assert_not_called()
        self.download.assert_not_called()
        self.colab.userdata.get.assert_not_called()
        self.assertFalse((self.working / "input/private.png").exists())
        weights = list((self.working / "models").rglob("*.safetensors"))
        self.assertEqual(len(weights), 4)
        self.assertTrue(all(p.is_symlink() for p in weights))
        self.assertIn("已从 Drive 恢复环境", self.log.getvalue())
        report = self.active["H3_STARTUP_REPORT"]
        self.assertEqual(report["environment"]["action"], "restore")
        self.assertEqual(report["models"]["downloaded_bytes"], 0)
        self.assertEqual(report["models"]["reused_bytes"], 4 * len(b"small fixture"))
        self.assertEqual({item["source"] for item in report["models"]["files"]}, {"linked"})
        self.assertGreaterEqual(report["run_seconds"], 0)
        self.assertEqual(self.drive.mount.call_count, 2)
        token = self.active["_worker_token"]
        with patch("urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(b'{"devices":[{}]}')
            self.run_cell()
        self.assertEqual(self.active["_worker_token"], token)
        self.assertIn("复用当前", self.log.getvalue())
        self.assertEqual(self.active["H3_STARTUP_REPORT"]["service"], "reused")
        self.assertEqual(self.drive.mount.call_count, 2)
        self.assertEqual(self.process.call_count, 4)
        self.assertEqual(self.output.eval_js.call_count, 2)

    def test_corrupt_archive_rebuilds_without_fetching_models(self):
        self.run_cell()
        self.fresh_vm()
        self.archive.write_bytes(b"truncated")
        self.run_cell()
        self.assertIn("备份大小不符", self.active["H3_STARTUP_REPORT"]["environment"]["reason"])
        self.assertEqual(self.git.call_count, 4)
        self.download.assert_not_called()
        self.assertGreater(self.archive.stat().st_size, 16)
        self.fresh_vm()
        self.run_cell()
        self.assertFalse(self.calls)
        self.download.assert_not_called()

    def test_busy_worker_rejects_rebuild_before_changes(self):
        self.run_cell()
        self.source = self.source.replace("REBUILD_ENV = False ", "REBUILD_ENV = True ")
        self.source = self.source.replace("USE_CUSTOM_TOKEN = False ", "USE_CUSTOM_TOKEN = True ")
        with patch("urllib.request.build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(b'{"queue_running":[{}],"queue_pending":[]}')
            with self.assertRaisesRegex(RuntimeError, "未重启"):
                self.run_cell()
        self.active["comfy_proc"].terminate.assert_not_called()
        self.active["show_colab_token"]()
        self.assertEqual(self.output.eval_js.call_count, 2)
        self.assertEqual(self.drive.mount.call_count, 1)

    def test_repairs_interrupted_backup_from_local_environment(self):
        self.run_cell()
        self.archive.unlink()
        self.calls.clear()
        self.download.reset_mock()
        self.source = self.source.replace("RESTART_WORKER = False ", "RESTART_WORKER = True ")
        self.run_cell()
        self.assertFalse(self.calls)
        self.download.assert_not_called()
        self.assertTrue(self.archive.is_file())
        self.assertIn("沿用当前实例", self.log.getvalue())

    def test_drive_model_folder_unavailable_never_downloads_entire_set(self):
        folder = self.root / "drive/MyDrive/h3-colab/models"
        folder.parent.mkdir(parents=True)
        folder.touch()
        with self.assertRaisesRegex(RuntimeError, "暂停下载"):
            self.run_cell()
        self.download.assert_not_called()
        self.process.assert_not_called()

    def test_failed_drive_backup_preserves_local_model_and_stops_further_downloads(self):
        code = self.source.replace('exec(MODEL_CACHE_SRC, _cache_tools)',
                                   'exec(MODEL_CACHE_SRC, _cache_tools)\n    _cache_tools["_backup"] = fail')
        self.active["fail"] = Mock(side_effect=OSError("quota"))
        with self.assertRaisesRegex(RuntimeError, "暂停后续下载"):
            exec(code, self.active)
        self.assertEqual(self.download.call_count, 1)
        files = list((self.working / "models").rglob("*.safetensors"))
        self.assertEqual(len(files), 1)
        self.assertFalse(files[0].is_symlink())
        self.process.assert_not_called()

    def test_no_mount_no_download_or_install(self):
        self.drive.mount.side_effect = OSError("mount failed")
        with self.assertRaisesRegex(RuntimeError, "挂载"):
            self.run_cell()
        self.download.assert_not_called()
        self.process.assert_not_called()
        self.assertFalse(self.calls)
