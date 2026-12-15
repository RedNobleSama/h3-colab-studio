"""Offline tests for Step 2 Drive cache speed/space checks, auto-resume TLS drops, tunnel sync, and cloud series runner."""
from __future__ import annotations

import hashlib
import io
import json
import ssl
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from colab import cloud_runner, model_cache, reconnect
from h3_studio import config, jobs, sequence, transfers
from h3_studio.comfy_client import COMFY
from tests.studio_test_case import StudioTestCase


class TestResilienceAndCloudRunner(StudioTestCase):
    def test_model_cache_stream_backup_avoids_drive_readback_and_checks_h3_drive_space(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            comfy = root / "ComfyUI"
            cache = root / "drive_models"
            (comfy / "models/diffusion_models").mkdir(parents=True)
            cache.mkdir(parents=True)

            # Fail fast when Drive free space cannot hold pinned models, and warn when tight for H3.
            pinned_models = [("repo/sd", "sd.safetensors", "diffusion_models")]
            pinned_checks = {"sd.safetensors": (20 * 2**30, "0" * 64)}
            with patch("shutil.disk_usage", return_value=SimpleNamespace(free=10 * 2**30)):
                with self.assertRaisesRegex(RuntimeError, "Drive 空间不足"):
                    model_cache.install_models(comfy, pinned_models, pinned_checks, cache, True, False, 37, persistent=True)

            # Single-pass streaming backup writes to Drive and never re-reads the Drive copy to re-hash.
            src = root / "local.safetensors"
            payload = b"stream-test-bytes" * 100
            src.write_bytes(payload)
            dst = cache / src.name
            expected = hashlib.sha256(payload).hexdigest()
            checks = {src.name: (len(payload), expected)}
            read_calls = []
            orig_sha = model_cache._sha256

            def spy_sha(path, **kw):
                read_calls.append(path)
                return orig_sha(path, **kw)

            with patch.object(model_cache, "_sha256", side_effect=spy_sha):
                model_cache._backup(src, dst, checks)
            self.assertEqual(dst.read_bytes(), payload)
            self.assertEqual(read_calls, [])
            stamp = cache / f".{src.name}.h3-verified.json"
            self.assertEqual(json.loads(stamp.read_text(encoding="utf-8"))["sha256"], expected)

    def test_transfers_auto_resumes_mid_file_ssl_eof_error(self):
        payload = bytes(range(256)) * 2000  # 512 KiB
        split = 180_000
        tag = '"etag-ssl-eof-1"'
        seen_ranges = []

        class DroppingStream:
            def __init__(self, start: int, drop_at: int | None):
                self.pos = start
                self.drop_at = drop_at
                self.status = 206 if start else 200
                self.headers = {
                    "Content-Length": str(len(payload) - start),
                    "ETag": tag,
                    "Accept-Ranges": "bytes",
                }
                if start:
                    self.headers["Content-Range"] = f"bytes {start}-{len(payload) - 1}/{len(payload)}"

            def read(self, n: int) -> bytes:
                if self.drop_at is not None and self.pos >= self.drop_at:
                    raise ssl.SSLEOFError("EOF occurred in violation of protocol")
                end = min(len(payload), self.pos + n)
                if self.drop_at is not None:
                    end = min(end, self.drop_at)
                chunk = payload[self.pos:end]
                self.pos = end
                return chunk

            def close(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        def fetch(extra):
            rng = extra.get("Range")
            seen_ranges.append(rng)
            if not rng:
                return DroppingStream(0, split)
            start = int(rng[6:-1])
            return DroppingStream(start, None)

        dest = self.data_dir / "lora.safetensors"
        with patch("h3_studio.transfers.time.sleep"), transfers.track(config.TMP_DIR, "lora-job"):
            transfers.download("https://worker.invalid/view?file=lora", dest, fetch)

        self.assertEqual(dest.read_bytes(), payload)
        self.assertEqual(seen_ranges, [None, f"bytes={split}-"])

    def test_reconnect_publishes_non_secret_tunnel_state_to_drive(self):
        with tempfile.TemporaryDirectory() as tmp:
            drive_root = Path(tmp) / "h3-colab"
            drive_root.mkdir()
            scope = {
                "tunnel_url": "https://fresh-cloud-12.trycloudflare.com",
                "USE_NAMED_TUNNEL": False,
                "ENABLE_TOKEN": True,
                "_H3_DRIVE_ROOT": drive_root,
                "_worker_token": "SUPER-SECRET-TOKEN",
            }
            reconnect._publish_tunnel_state(scope)
            state_file = drive_root / "tunnel.json"
            self.assertTrue(state_file.is_file())
            raw = state_file.read_text(encoding="utf-8")
            self.assertNotIn("SUPER-SECRET-TOKEN", raw)
            parsed = json.loads(raw)
            self.assertEqual(parsed["url"], "https://fresh-cloud-12.trycloudflare.com")
            self.assertTrue(parsed["token_protected"])

    def test_cloud_series_plan_and_runner_end_to_end_offline(self):
        cfg = config.load_config()
        job = {
            "id": "series_cloudtest01",
            "mode": "text",
            "task": "T2VA",
            "engine": "enhanced",
            "colab_url": "https://worker.invalid",
            "width": 64,
            "height": 64,
            "fast": True,
            "intensity": "off",
            "sound_mode": "clean",
            "tail_image_ref": True,
            "segment_index": 0,
            "references": [],
            "settings": cfg,
            "segments": [
                {"prompt": "integrated_multimodal_description:\n[Shot 1, 0.0-4.0s] Dawn mist.\n\noverall_soundscape:\nWind.\n\nnon_diegetic_music:\nN/A", "frames": 24, "seconds": 1.0, "seed": 11},
                {"prompt": "subject_definitions:\n<Subject 1> traveler.\n\nsummary:\nWalks on.\n\nretention_analysis:\nCoat.\n\ndetailed_description:\n[Shot 1, 0.0-4.0s] Continues walking.\n\noverall_soundscape:\nSteps.\n\nnon_diegetic_music:\nN/A", "frames": 24, "seconds": 1.0, "seed": 22},
                {"prompt": "subject_definitions:\n<Subject 1> traveler.\n\nsummary:\nReaches bridge.\n\nretention_analysis:\nCoat.\n\ndetailed_description:\n[Shot 1, 0.0-4.0s] Arrives.\n\noverall_soundscape:\nRiver.\n\nnon_diegetic_music:\nN/A", "frames": 24, "seconds": 1.0, "seed": 33},
            ],
        }
        plan = sequence.build_cloud_series_plan(job, {}, Mock())
        self.assertEqual(len(plan["segments"]), 3)
        self.assertIn(sequence.CLOUD_TAIL_VIDEO, json.dumps(plan["segments"][1]["workflow"]))
        self.assertIn(sequence.CLOUD_TAIL_IMAGE, json.dumps(plan["segments"][1]["workflow"]))
        self.assertIn(sequence.CLOUD_ANCHOR_IMAGE, json.dumps(plan["segments"][2]["workflow"]))

        # Run the cloud worker synchronously against fake loopback ComfyUI & real FFmpeg.
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "output"
            in_dir = Path(tmp) / "input"
            drive_dir = Path(tmp) / "drive_outputs"
            out_dir.mkdir()
            in_dir.mkdir()
            drive_dir.mkdir()

            submitted_wfs = []
            histories = {}

            def fake_loopback(path, payload=None, **kw):
                if path == "/prompt":
                    pid = payload["prompt_id"]
                    idx = payload["extra_data"]["h3_segment"]
                    submitted_wfs.append(payload["prompt"])
                    clip_name = f"clip_{idx}.mp4"
                    subprocess.run(
                        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=blue:s=64x64:d=1.2:r=24",
                         "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1.2",
                         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(out_dir / clip_name)],
                        check=True,
                    )
                    histories[pid] = {
                        "status": {"status_str": "success", "completed": True, "messages": []},
                        "prompt": [0, pid, payload["prompt"], payload["extra_data"]],
                        "outputs": {"save": {"videos": [{"filename": clip_name, "subfolder": "", "type": "output"}]}},
                    }
                    return {"prompt_id": pid}
                if path.startswith("/history/"):
                    pid = path.split("/history/", 1)[1]
                    return {pid: histories[pid]} if pid in histories else {}
                return {}

            with patch.object(cloud_runner, "_loopback_json", side_effect=fake_loopback):
                cloud_runner.start_series(
                    plan, output_dir=out_dir, input_dir=in_dir, drive_root=drive_dir, spawn=False,
                )
                cloud_runner._run_series_worker(plan["series_id"], out_dir, in_dir, drive_dir, "")

            state = cloud_runner._load_state(plan["series_id"], out_dir, drive_dir)
            self.assertEqual(state["status"], "done")
            self.assertEqual(len(submitted_wfs), 3)
            # Sentinels must have been replaced before hitting loopback ComfyUI.
            self.assertNotIn(cloud_runner.TAIL_VIDEO_PLACEHOLDER, json.dumps(submitted_wfs[1]))
            self.assertNotIn(cloud_runner.ANCHOR_IMAGE_PLACEHOLDER, json.dumps(submitted_wfs[2]))
            # Final stitched clip exists both in ComfyUI output and mirrored in Drive!
            final_name = state["final_output"]["filename"]
            self.assertTrue((out_dir / final_name).is_file())
            self.assertTrue((drive_dir / f"cloud_{plan['series_id']}" / "meta.json").is_file())

    def test_local_reconcile_tracks_cloud_autonomous_job_to_download(self):
        job_rec = {
            "id": "series_track01",
            "mode": "text",
            "task": "T2VA",
            "segmented": True,
            "cloud_autonomous": True,
            "status": "running",
            "colab_url": "https://worker.invalid",
            "segment_index": 0,
            "segments": [
                {"prompt": "p1", "frames": 24, "seconds": 1.0, "seed": 1},
                {"prompt": "p2", "frames": 24, "seconds": 1.0, "seed": 2},
            ],
        }
        config.save_json(config.JOBS_PATH, [job_rec])
        running_state = {
            "series_id": "series_track01",
            "status": "running",
            "current_index": 1,
            "segments": [
                {"index": 0, "status": "done", "prompt_id": "p0"},
                {"index": 1, "status": "running", "prompt_id": "p1"},
            ],
        }
        done_state = {
            "series_id": "series_track01",
            "status": "done",
            "current_index": 1,
            "segments": [
                {"index": 0, "status": "done", "prompt_id": "p0"},
                {"index": 1, "status": "done", "prompt_id": "p1"},
            ],
            "final_output": {"filename": "h3_cloud_series_track01.mp4", "subfolder": "", "type": "output"},
        }
        with patch.object(COMFY, "get_cloud_series", side_effect=[running_state, done_state]), \
                patch.object(jobs, "_start_transfer") as transfer:
            jobs.refresh_jobs()
            mid = jobs._get_job("series_track01")
            self.assertEqual(mid["status"], "running")
            self.assertEqual(mid["segment_index"], 1)
            transfer.assert_not_called()

            jobs.refresh_jobs()
            fin = jobs._get_job("series_track01")
            self.assertEqual(fin["status"], "downloading")
            self.assertEqual(fin["remote_output"]["filename"], "h3_cloud_series_track01.mp4")
            transfer.assert_called_once()

    def test_start_tunnel_uses_http2_and_retries_after_quick_tunnel_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "cloudflared"
            binary.write_bytes(b"fake")
            binary.chmod(0o755)
            cmds = []

            def fake_popen(cmd, *, env, stdout, stderr):
                cmds.append(cmd)
                proc = Mock()
                if len(cmds) == 1:
                    stdout.write("ERR failed to request quick Tunnel: 429 Too Many Requests\n")
                    stdout.flush()
                    proc.poll.return_value = 1
                else:
                    stdout.write("INF | https://recovered-h3.trycloudflare.com |\n")
                    stdout.flush()
                    proc.poll.return_value = None
                return proc

            logs = []

            def fake_ntf(*args, **kwargs):
                p = root / f"tunnel-{len(logs)}.log"
                p.write_text("", encoding="utf-8")
                logs.append(p)
                ctx = Mock()
                ctx.__enter__ = Mock(return_value=SimpleNamespace(name=str(p)))
                ctx.__exit__ = Mock(return_value=False)
                return ctx

            scope = {"_H3_TUNNEL_BIN": str(binary), "TUNNEL_PROVIDER": "cloudflare"}
            with patch("subprocess.Popen", side_effect=fake_popen), \
                    patch("time.sleep"), \
                    patch("tempfile.NamedTemporaryFile", side_effect=fake_ntf), \
                    patch("colab.reconnect._verify_public_tunnel", return_value=(True, "")), \
                    patch("colab.reconnect.start_tunnel_watchdog"), \
                    patch.object(Path, "replace", lambda self, target: self):
                reconnect.start_tunnel(scope)

            self.assertEqual(len(cmds), 2)
            self.assertIn("--protocol", cmds[0])
            self.assertIn("http2", cmds[0])
            self.assertEqual(scope["tunnel_url"], "https://recovered-h3.trycloudflare.com")

    def test_start_tunnel_failure_includes_redacted_summary_and_repairs_broken_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "cloudflared"
            binary.write_bytes(b"corrupt")
            calls = []

            def fake_popen(cmd, *, env, stdout, stderr):
                calls.append(cmd)
                if len(calls) == 1:
                    raise OSError(8, "Exec format error")
                stdout.write("ERR failed to request quick Tunnel: 429 Too Many Requests https://spoof.invalid/x\n")
                stdout.flush()
                proc = Mock()
                proc.poll.return_value = 1
                return proc

            def fake_run(cmd, **kw):
                if cmd[0] == "wget":
                    Path(cmd[3]).write_bytes(b"repaired")

            logs = []

            def fake_ntf(*args, **kwargs):
                p = root / f"fail-{len(logs)}.log"
                p.write_text("", encoding="utf-8")
                logs.append(p)
                ctx = Mock()
                ctx.__enter__ = Mock(return_value=SimpleNamespace(name=str(p)))
                ctx.__exit__ = Mock(return_value=False)
                return ctx

            scope = {"_H3_TUNNEL_BIN": str(binary), "TUNNEL_PROVIDER": "cloudflare"}
            with patch("subprocess.Popen", side_effect=fake_popen), \
                    patch("subprocess.run", side_effect=fake_run) as run_mock, \
                    patch("time.sleep"), \
                    patch("tempfile.NamedTemporaryFile", side_effect=fake_ntf), \
                    patch.object(Path, "replace", lambda self, target: self):
                with self.assertRaises(RuntimeError) as raised:
                    reconnect.start_tunnel(scope)

            msg = str(raised.exception)
            self.assertIn("未能获取新的 Cloudflare 地址", msg)
            self.assertIn("429 Too Many Requests", msg)
            self.assertIn("进程退出码：1", msg)
            self.assertNotIn("https://spoof.invalid/x", msg)
            self.assertTrue(any(c.args[0][0] == "wget" for c in run_mock.call_args_list))

    def test_localhost_run_accepts_only_known_origins_and_busy_banner(self):
        url = "https://demo-123.app.lhr.life"
        self.assertEqual(reconnect._lhr_address(f"tunneled with tls termination, \x1b[32m{url}/\x1b[0m"), url)
        self.assertEqual(reconnect._lhr_address("https://old.lhr.life"), "https://old.lhr.life")
        self.assertTrue(reconnect._valid_active_url({"tunnel_url": url}))
        for invalid in ("http://bad.app.lhr.life", url + ".invalid", url + "@invalid.org", url + ":8080",
                        url + "/path", url + "?key=x", "https://foo.other.lhr.life",
                        "https://bad.invalid/" + url, "https://-bad.lhr.life", "demo.app.lhr.life",
                        "https://" + "a" * 64 + ".lhr.life"):
            with self.subTest(invalid=invalid):
                self.assertFalse(reconnect._lhr_address(invalid))
                self.assertFalse(reconnect._valid_active_url({"tunnel_url": invalid}))
        self.assertFalse(reconnect._lhr_address("The free tier is busy, so demo.app.lhr.life.invalid is being slowed"))

    def test_auto_tunnel_separates_ssh_failure_from_previous_cloudflare_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "cloudflared"
            binary.touch()
            worker, previous = Mock(), Mock()
            scope = {"_H3_TUNNEL_BIN": str(binary), "comfy_proc": worker, "tunnel_proc": previous}
            text = ("No such file or directory\nThe free tier is busy, so demo.app.lhr.life is being slowed\n"
                    "公网自检返回 HTTP 503\n")
            with patch.object(reconnect, "_launch_cloudflared_attempts",
                              return_value=(None, "", None, [], "NXDOMAIN", 1)), \
                    patch.object(reconnect, "_read_colab_secret", return_value=""), \
                    patch.object(reconnect, "_launch_localhost_run", return_value=(None, "", None, text, None)), \
                    patch.object(reconnect, "_write_failed_log"):
                with self.assertRaises(RuntimeError) as caught:
                    reconnect.start_tunnel(scope)
            error = str(caught.exception)
            self.assertIn("NXDOMAIN", error)
            self.assertEqual(error.count("进程退出码"), 1)
            self.assertIn("localhost.run 可能原因：公网自检返回 HTTP 503", error)
            self.assertIn("免费节点繁忙", error)
            self.assertNotIn("已损坏", error)
            self.assertNotIn("demo.app.lhr.life", error)
            worker.terminate.assert_not_called()
            previous.terminate.assert_not_called()

    def test_auto_tunnel_falls_back_to_localhost_run_when_trycloudflare_dns_is_nxdomain(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "cloudflared"
            binary.write_bytes(b"fake")
            binary.chmod(0o755)
            cmds = []

            def fake_popen(cmd, *, env, stdout, stderr, **kw):
                cmds.append(cmd)
                proc = Mock()
                proc.poll.return_value = None
                if "tunnel" in cmd:
                    stdout.write("INF | https://stalled-dns.trycloudflare.com |\n")
                else:
                    stdout.write("This domain periodically rotates to a new one.\n"
                                 "The free tier is busy, so \x1b[32mbackup-h3.app.lhr.life\x1b[0m "
                                 "is being slowed: delayed 0.7s so far.\n")
                stdout.flush()
                return proc

            logs = []

            def fake_ntf(*args, **kwargs):
                p = root / f"auto-{len(logs)}.log"
                p.write_text("", encoding="utf-8")
                logs.append(p)
                ctx = Mock()
                ctx.__enter__ = Mock(return_value=SimpleNamespace(name=str(p)))
                ctx.__exit__ = Mock(return_value=False)
                return ctx

            def fake_verify(url, scope, proc, **kw):
                if url.endswith(".trycloudflare.com"):
                    return False, "Cloudflare 临时隧道 DNS 尚未下发（1.1.1.1 返回 NXDOMAIN）"
                return True, ""

            scope = {"_H3_TUNNEL_BIN": str(binary), "TUNNEL_PROVIDER": "auto"}
            with patch("subprocess.Popen", side_effect=fake_popen), \
                    patch("shutil.which", return_value="/usr/bin/ssh"), \
                    patch("time.sleep"), \
                    patch("tempfile.NamedTemporaryFile", side_effect=fake_ntf), \
                    patch("colab.reconnect._read_colab_secret", return_value=""), \
                    patch("colab.reconnect._verify_public_tunnel", side_effect=fake_verify) as verify, \
                    patch("colab.reconnect.start_tunnel_watchdog"), \
                    patch.object(Path, "replace", lambda self, target: self):
                reconnect.start_tunnel(scope)

            self.assertEqual(scope["tunnel_url"], "https://backup-h3.app.lhr.life")
            self.assertEqual(verify.call_args.args[0], scope["tunnel_url"])
            self.assertEqual(scope["tunnel_provider"], "localhost.run")
            self.assertTrue(any("nokey@localhost.run" in c for c in cmds))

    def test_ngrok_fixed_domain_and_local_client_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ngrok_bin = root / "ngrok"
            ngrok_bin.write_bytes(b"fake")
            ngrok_bin.chmod(0o755)
            seen = {}

            def fake_popen(cmd, *, env, stdout, stderr):
                seen["cmd"] = cmd
                seen["env"] = env
                stdout.write("t=2026-12-15 lvl=info msg=\"started tunnel\" url=https://my-h3.ngrok-free.app\n")
                stdout.flush()
                proc = Mock()
                proc.poll.return_value = None
                return proc

            logs = []

            def fake_ntf(*args, **kwargs):
                p = root / f"ngrok-{len(logs)}.log"
                p.write_text("", encoding="utf-8")
                logs.append(p)
                ctx = Mock()
                ctx.__enter__ = Mock(return_value=SimpleNamespace(name=str(p)))
                ctx.__exit__ = Mock(return_value=False)
                return ctx

            scope = {
                "_H3_NGROK_BIN": str(ngrok_bin),
                "TUNNEL_PROVIDER": "auto",
                "NGROK_DOMAIN": "https://my-h3.ngrok-free.app/",
            }
            with patch("subprocess.Popen", side_effect=fake_popen), \
                    patch("time.sleep"), \
                    patch("tempfile.NamedTemporaryFile", side_effect=fake_ntf), \
                    patch("colab.reconnect._read_colab_secret", return_value="ngrok-secret-token-123456"), \
                    patch("colab.reconnect._verify_public_tunnel", return_value=(True, "")), \
                    patch("colab.reconnect.start_tunnel_watchdog"), \
                    patch.object(Path, "replace", lambda self, target: self):
                reconnect.start_tunnel(scope)

            self.assertEqual(scope["tunnel_url"], "https://my-h3.ngrok-free.app")
            self.assertEqual(scope["tunnel_provider"], "ngrok")
            self.assertIn("--domain", seen["cmd"])
            self.assertIn("my-h3.ngrok-free.app", seen["cmd"])
            self.assertEqual(seen["env"]["NGROK_AUTHTOKEN"], "ngrok-secret-token-123456")

        from h3_studio import comfy_client
        self.assertTrue(comfy_client._is_ngrok_url("https://my-h3.ngrok-free.app"))
        self.assertFalse(comfy_client._is_ngrok_url("https://demo.trycloudflare.com"))
        req = comfy_client.urllib.request.Request("https://my-h3.ngrok-free.app/system_stats")
        with patch("urllib.request.urlopen") as opened:
            comfy_client._open_worker("https://my-h3.ngrok-free.app", req, 5, token="")
            self.assertEqual(req.get_header("Ngrok-skip-browser-warning"), "1")
            opened.assert_called_once()


if __name__ == "__main__":
    unittest.main()
