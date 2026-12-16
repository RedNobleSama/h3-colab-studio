"""Tests for MyDrive/h3-colab persistence, stable env key, named tunnel, Drive output backup, and task checkpoints."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from colab import drive_outputs, reconnect, studio_runtime
from h3_studio import checkpoints, config, jobs
from h3_studio.comfy_client import COMFY, ComfyError


class TestColabPersistenceUpgrades(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_resolve_drive_root_defaults_to_h3_colab_and_rejects_unsafe_paths(self):
        mydrive = self.root / "MyDrive"
        mydrive.mkdir()
        target = studio_runtime.resolve_drive_root(mydrive, "h3-colab")
        self.assertEqual(target, mydrive / "h3-colab")
        self.assertTrue(target.is_dir())
        for bad in ("", "../escape", "/abs/path", r"a\b", "a/../b"):
            with self.assertRaises(ValueError):
                studio_runtime.resolve_drive_root(mydrive, bad)
        link = mydrive / "linked"
        link.symlink_to(self.root)
        with self.assertRaises(OSError):
            studio_runtime.resolve_drive_root(mydrive, "linked")

    def test_environment_key_ignores_unrelated_system_package_bumps(self):
        fake_pkg_v1 = [SimpleNamespace(metadata={"Name": "pandas"}, version="2.1.0", locate_file=lambda _: "/usr/lib")]
        fake_pkg_v2 = [SimpleNamespace(metadata={"Name": "pandas"}, version="2.9.9", locate_file=lambda _: "/usr/lib")]
        with patch("importlib.metadata.distributions", return_value=fake_pkg_v1):
            k1 = studio_runtime.environment_key(self.root / "rt", {}, "inst-v1")
        with patch("importlib.metadata.distributions", return_value=fake_pkg_v2):
            k2 = studio_runtime.environment_key(self.root / "rt", {}, "inst-v1")
        self.assertEqual(k1, k2)

    def test_named_tunnel_passes_token_via_env_only_and_sets_fixed_url(self):
        bin_path = self.root / "cloudflared"
        bin_path.write_bytes(b"fake")
        bin_path.chmod(0o755)
        captured = {}
        token = "cf-secret-token-" + "x" * 30

        def fake_popen(cmd, *, env, stdout, stderr):
            captured["cmd"] = cmd
            captured["env"] = env
            stdout.write("INF Registered tunnel connection connIndex=0\n")
            stdout.flush()
            proc = Mock()
            proc.poll.return_value = None
            return proc

        scope = {
            "_H3_TUNNEL_BIN": str(bin_path),
            "USE_NAMED_TUNNEL": True,
            "NAMED_TUNNEL_URL": "https://h3.example.com/",
        }
        colab_mod = SimpleNamespace(userdata=SimpleNamespace(get=Mock(return_value=token)))
        denial = urllib.error.HTTPError("https://h3.example.com/system_stats", 401, "denied", {}, None)
        with patch.dict(sys.modules, {"google.colab": colab_mod}), \
                patch("subprocess.Popen", side_effect=fake_popen), \
                patch("urllib.request.urlopen", side_effect=denial) as probe, \
                patch.object(reconnect, "start_tunnel_watchdog"), \
                patch("time.sleep"), \
                patch("tempfile.NamedTemporaryFile") as ntf:
            log = self.root / "tunnel.log"
            log.write_text("", encoding="utf-8")
            ctx = Mock()
            ctx.__enter__ = Mock(return_value=SimpleNamespace(name=str(log)))
            ctx.__exit__ = Mock(return_value=False)
            ntf.return_value = ctx
            with patch.object(Path, "replace", lambda self, target: self):
                reconnect.start_tunnel(scope)

        self.assertEqual(scope["tunnel_url"], "https://h3.example.com")
        probe.assert_called_once()
        self.assertEqual(probe.call_args.args[0].full_url, denial.url)
        self.assertIsNone(probe.call_args.args[0].get_header("Authorization"))
        self.assertEqual(captured["cmd"], [str(bin_path), "tunnel", "--no-autoupdate", "run"])
        self.assertNotIn(token, " ".join(captured["cmd"]))
        self.assertEqual(captured["env"]["TUNNEL_TOKEN"], token)
        self.assertTrue(reconnect._valid_active_url(scope))

    def test_drive_outputs_backup_lookup_and_sha256_integrity(self):
        out_dir = self.root / "comfy_out"
        drive_dir = self.root / "MyDrive" / "h3-colab" / "outputs"
        out_dir.mkdir(parents=True)
        video = out_dir / "clip_01.mp4"
        payload = b"fake-mp4-video-bytes-123456"
        video.write_bytes(payload)
        entry = {
            "status": {"status_str": "success", "completed": True, "messages": []},
            "prompt": [1, "pid-100", {}, {"h3_request_id": "marker-100"}],
            "outputs": {
                "save": {"videos": [{"filename": "clip_01.mp4", "subfolder": "", "type": "output"}]}
            },
        }
        meta = drive_outputs.backup_history_entry("pid-100", entry, out_dir, drive_dir)
        self.assertIsNotNone(meta)
        self.assertEqual(meta["prompt_id"], "pid-100")
        self.assertEqual(meta["request_marker"], "marker-100")
        self.assertEqual(meta["files"][0]["sha256"], hashlib.sha256(payload).hexdigest())

        by_marker = drive_outputs.find_backup_by_marker(drive_dir, "marker-100")
        self.assertEqual(by_marker["prompt_id"], "pid-100")

        path, file_meta = drive_outputs.resolve_backup_file(drive_dir, "pid-100", "clip_01.mp4")
        self.assertEqual(path.read_bytes(), payload)
        self.assertEqual(file_meta["size"], len(payload))


class TestCheckpointsAndRecovery(unittest.TestCase):
    OLD_URL = "https://old-worker.trycloudflare.com"
    NEW_URL = "https://new-worker.trycloudflare.com"

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.data_dir = tmp / "data"
        self.outputs_dir = self.data_dir / "outputs"
        self.tmp_dir = self.data_dir / "tmp"
        self.lib_dir = self.data_dir / "library"
        self.outputs_dir.mkdir(parents=True)
        self.tmp_dir.mkdir(parents=True)
        self.lib_dir.mkdir(parents=True)
        for module in (config, jobs, checkpoints):
            for name, value in [
                ("DATA_DIR", self.data_dir),
                ("OUTPUTS_DIR", self.outputs_dir),
                ("TMP_DIR", self.tmp_dir),
                ("LIBRARY_DIR", self.lib_dir),
                ("JOBS_PATH", self.data_dir / "jobs.json"),
                ("ASSETS_PATH", self.lib_dir / "assets.json"),
                ("CONFIG_PATH", self.data_dir / "config.json"),
                ("STATS_PATH", self.data_dir / "stats.json"),
            ]:
                if hasattr(module, name):
                    self.stack.enter_context(patch.object(module, name, value))
        config.save_config({"colab_url": self.NEW_URL})
        config.save_json(config.ASSETS_PATH, [])
        config.save_json(config.JOBS_PATH, [])

    def wait_idle(self):
        deadline = time.time() + 5
        while time.time() < deadline:
            with config.STORAGE_LOCK:
                if not jobs._TRANSFERRING:
                    return
            time.sleep(0.02)

    def test_locate_job_recovers_from_drive_backup_on_new_instance(self):
        disconnected = {
            "id": "job-drive-1",
            "status": "running",
            "colab_url": self.OLD_URL,
            "mode": "text",
            "engine": "enhanced",
            "prompt": "a test clip",
            "final_prompt": "a test clip",
            "request_marker": "req-1",
            "sync_error": "HTTPS 连接提前关闭（TLS EOF）",
        }
        jobs._record_job(disconnected)
        drive_item = {
            "version": 1,
            "prompt_id": "job-drive-1",
            "request_marker": "req-1",
            "files": [{"kind": "videos", "filename": "out.mp4", "subfolder": "", "stored": "out.mp4", "sha256": "a" * 64}],
        }
        with patch.object(COMFY, "find_prompt", side_effect=ComfyError("没有找到匹配的原任务。已保留本地记录，未重新提交。")), \
                patch.object(COMFY, "get_drive_output", return_value=drive_item), \
                patch.object(jobs, "_start_transfer") as start:
            found = jobs.locate_job("job-drive-1", colab_url=self.NEW_URL)
        self.assertEqual(found["status"], "downloading")
        self.assertEqual(found["colab_url"], self.NEW_URL)
        self.assertEqual(found["remote_output"]["source"], "drive")
        self.assertEqual(found["remote_output"]["prompt_id"], "job-drive-1")
        start.assert_called_once()

    def test_pause_checkpoint_and_restore_deleted_job(self):
        (self.outputs_dir / "series_cp_01.mp4").write_bytes(b"seg1")
        seg_job = {
            "id": "series_cp",
            "status": "running",
            "colab_url": self.OLD_URL,
            "mode": "text",
            "engine": "enhanced",
            "segmented": True,
            "segment_index": 1,
            "references": [],
            "prompt": "story",
            "sync_error": "TLS EOF",
            "segments": [
                {"frames": 240, "seconds": 10.0, "prompt": "s1", "file": "series_cp_01.mp4", "prompt_id": "p1"},
                {"frames": 240, "seconds": 10.0, "prompt": "s2", "prompt_id": "p2"},
            ],
        }
        jobs._record_job(seg_job)
        paused = jobs.pause_job("series_cp", note="第 1 段已完成")
        self.assertEqual(paused["status"], "paused")
        self.assertNotIn("sync_error", paused)
        self.assertEqual(paused["retry_stage"], "generate")
        cps = jobs.list_job_checkpoints()
        self.assertEqual(len(cps), 1)
        self.assertEqual(cps[0]["completed_segments"], 1)
        self.assertEqual(cps[0]["total_segments"], 2)

        # Delete job from jobs.json, then restore from checkpoint.
        jobs.delete_job("series_cp")
        self.assertEqual(jobs._read_jobs(), [])
        restored = jobs.restore_checkpoint("series_cp")
        self.assertEqual(restored["status"], "paused")
        self.assertEqual(restored["segments"][0]["file"], "series_cp_01.mp4")

    def test_single_video_job_migrates_to_new_colab_url(self):
        failed = {
            "id": "single-vid-1",
            "status": "error",
            "colab_url": self.OLD_URL,
            "mode": "text",
            "task": "T2VA",
            "engine": "enhanced",
            "prompt": "a rider",
            "final_prompt": "a rider",
            "seed": 42,
            "aspect": "16:9",
            "resolution": "540p",
            "width": 960,
            "height": 544,
            "seconds": 8.0,
            "intensity": "off",
            "fast": True,
            "steps": 8,
            "transition_step": 4,
            "tray": [],
            "sound_mode": "original",
            "error": "disconnected",
        }
        jobs._record_job(failed)
        with patch.object(jobs.media, "ffmpeg_exe", return_value="ffmpeg"), \
                patch.object(COMFY, "queue_prompt", return_value="new-pid-99") as q:
            jobs.retry_job("single-vid-1", colab_url=self.NEW_URL)
            self.wait_idle()
        updated = jobs._get_job("single-vid-1")
        self.assertEqual(updated["status"], "queued")
        self.assertEqual(updated["colab_url"], self.NEW_URL)
        self.assertEqual(updated["remote_prompt_id"], "new-pid-99")
        q.assert_called_once()

    def test_batch_recover_separates_zero_gpu_drive_recovery_and_migration(self):
        j1 = {
            "id": "j-drive",
            "status": "running",
            "colab_url": self.OLD_URL,
            "mode": "text",
            "engine": "enhanced",
            "prompt": "has drive backup",
            "final_prompt": "has drive backup",
            "request_marker": "m-drive",
            "sync_error": "TLS EOF",
        }
        j2 = {
            "id": "j-migrate",
            "status": "paused",
            "colab_url": self.OLD_URL,
            "mode": "text",
            "task": "T2VA",
            "engine": "enhanced",
            "prompt": "needs new gpu",
            "final_prompt": "needs new gpu",
            "seed": 7,
            "width": 960,
            "height": 544,
            "seconds": 6.0,
            "tray": [],
        }
        jobs._record_job(j1)
        jobs._record_job(j2)
        drive_item = {
            "version": 1,
            "prompt_id": "j-drive",
            "request_marker": "m-drive",
            "files": [{"kind": "videos", "filename": "ok.mp4", "subfolder": "", "stored": "ok.mp4", "sha256": "b" * 64}],
        }

        def fake_drive(url, pid, *, marker=None):
            return drive_item if pid == "j-drive" else None

        with patch.object(COMFY, "find_prompt", side_effect=ComfyError("没有找到匹配的原任务。已保留本地记录，未重新提交。")), \
                patch.object(COMFY, "get_drive_output", side_effect=fake_drive), \
                patch.object(jobs, "_start_transfer"):
            scan = jobs.recover_jobs_on_worker(self.NEW_URL, mode="locate")
        self.assertEqual(len(scan["recovered"]), 1)
        self.assertEqual(scan["recovered"][0]["source"], "drive")
        self.assertEqual([item["id"] for item in scan["needs_migrate"]], ["j-migrate"])

        with patch.object(COMFY, "find_prompt", side_effect=ComfyError("没有找到匹配的原任务。已保留本地记录，未重新提交。")), \
                patch.object(COMFY, "get_drive_output", return_value=None), \
                patch.object(jobs, "_start_transfer") as start:
            mig = jobs.recover_jobs_on_worker(self.NEW_URL, mode="migrate")
        self.assertEqual([item["id"] for item in mig["migrated"]], ["j-migrate"])
        self.assertEqual(jobs._get_job("j-migrate")["status"], "preparing")
        start.assert_called_once()


class TestFixedTunnelPriority(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.token = "cf-secret-token-" + "x" * 30
        self.proc = Mock(**{"poll.return_value": None})
        binary = self.root / "cloudflared"
        binary.write_bytes(b"fake")
        binary.chmod(0o755)
        self.binary = binary

    def remember(self, provider, url):
        (self.root / "tunnel.json").write_text(json.dumps({
            "version": 2, "url": "https://old.trycloudflare.com",
            "fixed": {"provider": provider, "url": url},
        }), encoding="utf-8")

    def scope(self, **extra):
        return dict(_H3_DRIVE_ROOT=self.root, TUNNEL_PROVIDER="auto",
                    _H3_TUNNEL_BIN=str(self.binary), _H3_VERIFY_PUBLIC_TUNNEL=False, **extra)

    def launch(self, calls, quick_url="https://fresh.trycloudflare.com"):
        def fake(scope, binary, attempts, env, *, use_named, named_url, named_token, verify_public):
            calls.append(("named" if use_named else "quick", named_url))
            if use_named and calls[-1] == ("named", "https://down.example.com"):
                return None, "", None, ["=== named ===\n"], "no tunnel", 1
            if use_named:
                return self.proc, named_url, None, [], "", None
            return self.proc, quick_url, None, [], "", None
        return fake

    def start(self, scope, secret, calls):
        with patch("colab.reconnect._read_colab_secret", side_effect=lambda name, required=False: secret.get(name, "")), \
                patch("colab.reconnect._launch_cloudflared_attempts", side_effect=self.launch(calls)), \
                patch("colab.reconnect._write_failed_log"), \
                patch("colab.reconnect.start_tunnel_watchdog"):
            reconnect.start_tunnel(scope)

    def test_auto_reuses_remembered_named_domain_before_quick_tunnel(self):
        self.remember("named", "https://h3.example.com/")
        scope, calls = self.scope(), []
        self.start(scope, {"CLOUDFLARE_TUNNEL_TOKEN": self.token}, calls)
        self.assertEqual(calls, [("named", "https://h3.example.com")])
        self.assertEqual(scope["tunnel_url"], "https://h3.example.com")
        self.assertEqual(scope["tunnel_provider"], "cloudflare-named")
        self.assertEqual(scope["_h3_tunnel_fixed"], {"provider": "named", "url": "https://h3.example.com"})
        self.assertTrue(reconnect._valid_active_url(scope))
        self.assertFalse(reconnect._wants_backup(scope))
        saved = json.loads((self.root / "tunnel.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["fixed"], {"provider": "named", "url": "https://h3.example.com"})
        self.assertTrue(saved["named"])

    def test_remembered_domain_needs_its_colab_secret(self):
        self.remember("named", "https://h3.example.com/")
        scope, calls = self.scope(), []
        self.start(scope, {}, calls)
        self.assertEqual(calls, [("quick", "")])
        self.assertEqual(scope["tunnel_url"], "https://fresh.trycloudflare.com")
        self.assertNotIn("_h3_tunnel_fixed", scope)

    def test_failed_remembered_domain_falls_back_and_is_retried_next_time(self):
        self.remember("named", "https://down.example.com/")
        scope, calls = self.scope(), []
        self.start(scope, {"CLOUDFLARE_TUNNEL_TOKEN": self.token}, calls)
        self.assertEqual(calls, [("named", "https://down.example.com"), ("quick", "")])
        self.assertEqual(scope["tunnel_provider"], "cloudflare")
        self.assertNotIn("_h3_tunnel_fixed", scope)
        saved = json.loads((self.root / "tunnel.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["fixed"], {"provider": "named", "url": "https://down.example.com/"})

    def test_remembered_ngrok_domain_uses_fixed_hostname(self):
        self.remember("ngrok", "my-h3.ngrok-free.app")
        scope, calls = self.scope(), []
        launched = {}

        def fake_ngrok(scope, *, domain, token, verify_public):
            launched.update(domain=domain, token=token)
            return self.proc, "https://my-h3.ngrok-free.app", None, "", None

        with patch("colab.reconnect._read_colab_secret", return_value="ngrok-secret-token-123456"), \
                patch("colab.reconnect._launch_ngrok", side_effect=fake_ngrok), \
                patch("colab.reconnect.start_tunnel_watchdog"):
            reconnect.start_tunnel(scope)
        self.assertEqual(launched["domain"], "my-h3.ngrok-free.app")
        self.assertEqual(scope["tunnel_provider"], "ngrok")
        self.assertEqual(scope["_h3_tunnel_fixed"], {"provider": "ngrok", "url": "my-h3.ngrok-free.app"})
        self.assertTrue(reconnect._valid_active_url(scope))

    def test_notebook_puts_fixed_domain_before_temporary_tunnel(self):
        from colab import build_notebook
        form = build_notebook.WORKER_FORM
        self.assertLess(form.index("USE_NAMED_TUNNEL"), form.index("TUNNEL_PROVIDER"))
        self.assertLess(form.index("NGROK_DOMAIN"), form.index("TUNNEL_PROVIDER"))
        self.assertIn("固定地址只需配置一次", build_notebook.CELLS[3]["source"])
        self.assertIn("固定地址（推荐）", build_notebook.QUICK_INTRO)


if __name__ == "__main__":
    unittest.main()
