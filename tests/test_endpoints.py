"""Offline contract checks for local HTTP, CLI, and the worker client."""
from __future__ import annotations

import io
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection, IncompleteRead
from http.server import ThreadingHTTPServer
from unittest.mock import call, patch

from h3_studio import cli, config, connection_checks, server, workflows
from h3_studio.comfy_client import COMFY, MONITOR, ComfyError, WebSocketMonitor
from tests.studio_test_case import StudioTestCase

OLD = "https://original.invalid"
NEW = "https://selected.invalid"


class TestStudioEndpoints(StudioTestCase):
    def setUp(self):
        super().setUp()
        config.save_config({"colab_url": OLD})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        self.address = httpd.server_address

    def request(self, path, data=None, *, method="POST", expected=200):
        connection = HTTPConnection(*self.address, timeout=3)
        try:
            connection.request(method, path, json.dumps(data) if data is not None else None)
            response = connection.getresponse()
            body = json.load(response)
            self.assertEqual(response.status, expected, body)
            self.assertEqual(body["ok"], expected == 200, body)
            return body
        finally:
            connection.close()

    def test_check_and_free_use_explicit_target(self):
        with patch.object(MONITOR, "notify_url_changed") as notify, patch.object(COMFY, "check_connection") as check:
            check.side_effect = ComfyError("offline")
            self.request("/api/colab/check", {"colab_url": NEW, "save": True}, expected=502)
            self.assertEqual(config.load_config()["colab_url"], OLD)
            notify.assert_not_called()
            check.side_effect = None
            check.return_value = {"ok": True, "url": NEW}
            self.request("/api/colab/check", {"colab_url": NEW, "save": False})
            self.assertEqual(config.load_config()["colab_url"], OLD)
            self.request("/api/colab/check", {"colab_url": NEW + "/", "save": True})
            self.assertEqual(config.load_config()["colab_url"], NEW)
            notify.assert_called_once_with()
        with patch.object(COMFY, "free_memory") as free:
            self.request("/api/colab/free", {"colab_url": OLD})
            self.request("/api/colab/free", {"colab_url": ""}, expected=400)
            free.assert_called_once_with(OLD)

    def test_submit_pins_target_and_only_saves_on_success(self):
        for kind, mode in (("video", "text"), ("image", "image")):
            config.save_config({"colab_url": OLD})
            path = f"/api/generate/{kind}"
            payload = {"colab_url": NEW + "/", "mode": mode, "prompt": "demo"}
            with patch.object(COMFY, "queue_prompt", side_effect=[ComfyError("offline"), kind]) as queue:
                with patch.object(MONITOR, "notify_url_changed") as notify:
                    self.request(path, payload, expected=502)
                    self.assertEqual(config.load_config()["colab_url"], OLD)
                    job = self.request(path, payload)["job"]
                    self.assertEqual([c.args[0] for c in queue.call_args_list], [NEW, NEW])
                    self.assertEqual(job["colab_url"], NEW)
                    self.assertEqual(config.load_config()["colab_url"], NEW)
                    notify.assert_called_once_with()

    def test_late_check_cannot_undo_a_newer_address_selection(self):
        def delayed_check(url):
            # A second HTTP request selects the current address before the first check returns.
            self.request("/api/config", {"colab_url": OLD})
            return {"ok": True, "url": url}

        with patch.object(COMFY, "check_connection", side_effect=delayed_check):
            result = self.request("/api/colab/check", {"colab_url": NEW, "save": True})
            self.assertTrue(result["stale"])
            self.request("/api/colab/check", {"colab_url": NEW, "check_id": uuid.uuid4().hex, "save": True},
                         expected=409)
        self.assertEqual(config.load_config()["colab_url"], OLD)

    def test_cancel_during_inventory_then_retry_before_old_read_finishes(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        probe = {"colab_url": NEW, "check_id": uuid.uuid4().hex, "save": True, "colab_token": "not-saved"}
        paths = []

        def read(url, path, *args):
            paths.append(path)
            if path == "/system_stats":
                return {"devices": [{"name": "Mock GPU"}]}
            started.set()
            release.wait(3)
            finished.set()
            return {"node": {}}

        with patch.object(COMFY, "_request_once", side_effect=read), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.request, "/api/colab/check", probe, expected=409)
            try:
                self.assertTrue(started.wait(2))
                url = "/api/colab/check/status?check_id=" + probe["check_id"]
                self.assertEqual(self.request(url, method="GET"), {"ok": True, "stage": "节点清单"})
                self.request("/api/colab/check", probe, expected=409)
                self.assertTrue(self.request("/api/colab/check/cancel", {"check_id": probe["check_id"]})["cancelled"])
                self.assertIn("取消", first.result(timeout=1)["error"])
                self.assertEqual(self.request(url, method="GET")["stage"], "")
                with patch.object(COMFY, "check_connection", return_value={"ok": True, "url": OLD}):
                    self.request("/api/colab/check", {"colab_url": OLD, "save": True, "check_id": uuid.uuid4().hex})
                self.assertFalse(finished.is_set())
            finally:
                release.set()
                finished.wait(1)
        self.assertEqual(paths[0], "/system_stats")
        self.assertTrue(paths[1].startswith("/object_info/"))
        self.assertTrue(all(path.startswith("/object_info/") for path in paths[1:]))
        self.assertNotIn("/object_info", paths)
        self.assertEqual(config.load_config()["colab_url"], OLD)
        self.assertFalse(config.worker_token(NEW))

    def test_total_timeout_includes_blocked_resolution_and_rejects_late_success(self):
        for path, fn, label in [("check", "check_connection", "设备检测"), ("diagnose", "diagnose_network", "DNS")]:
            with self.subTest(path=path):
                ready, done = threading.Event(), threading.Event()

                def slow(*args, **kwargs):
                    ready.wait(2)
                    done.set()
                    return {"ok": True, "url": NEW}

                with patch.object(COMFY, fn, side_effect=slow), patch.object(connection_checks, "TIMEOUT", 0.15):
                    try:
                        failure = self.request("/api/colab/" + path, {"colab_url": NEW, "save": True}, expected=504)
                        self.assertIn(label, failure["error"])
                        self.assertIn("超时", failure["error"])
                        self.assertFalse(done.is_set())
                    finally:
                        ready.set()
                        self.assertTrue(done.wait(1))
                self.assertEqual(config.load_config()["colab_url"], OLD)

    def test_cancel_before_check_and_bad_ids(self):
        cid = uuid.uuid4().hex
        self.request("/api/colab/check/cancel", {"check_id": cid})
        with patch.object(COMFY, "check_connection") as check:
            self.request("/api/colab/check", {"check_id": cid}, expected=409)
            self.request("/api/colab/check/status?check_id=no", method="GET", expected=400)
            self.request("/api/colab/check/cancel", {}, expected=400)
            self.request("/api/colab/check", {"check_id": []}, expected=400)
            check.assert_not_called()

    def test_cancel_during_stream_stops_next_read_and_frees_capacity(self):
        cid = uuid.uuid4().hex
        slots = threading.BoundedSemaphore(1)

        class SlowBody:
            def read1(self, size):
                self.reads += 1
                if self.reads > 1:
                    raise AssertionError("read after cancellation")
                connection_checks.cancel(cid)
                return b"x"

        body = SlowBody()
        body.reads = 0
        with patch.object(connection_checks, "_slots", slots):
            with self.assertRaises(connection_checks.CheckError) as caught:
                connection_checks.run(cid, "节点清单", connection_checks.read_response, body)
            self.assertEqual(caught.exception.status, 409)
            self.assertTrue(slots.acquire(timeout=1))
            try:
                self.assertEqual(body.reads, 1)
                self.request("/api/colab/check", {"colab_url": NEW}, expected=503)
            finally:
                slots.release()
            truncated = io.BytesIO(b"{")
            truncated.length = 1
            with self.assertRaises(IncompleteRead):
                connection_checks.run(None, "节点清单", connection_checks.read_response, truncated)

    def test_job_list_is_local_and_polling_runs_in_background(self):
        with patch.object(server, "refresh_jobs") as refresh:
            self.assertEqual(self.request("/api/jobs", method="GET")["jobs"], [])
            refresh.assert_not_called()
            stop = threading.Event()
            refresh.side_effect = lambda **kwargs: stop.set()
            server._background_poller(stop)
            refresh.assert_called_once_with(background=True)

    def test_switching_default_during_upload_cannot_redirect_job(self):
        asset = {"id": "ref", "kind": "image", "file": "ref.png", "remote_name": "ref.png"}
        config.save_json(config.ASSETS_PATH, [asset])

        def switch_worker(url, path, remote_name):
            config.save_config({"colab_url": "https://third.invalid"})
            return remote_name

        with patch.object(COMFY, "upload_file", side_effect=switch_worker) as upload:
            with patch.object(COMFY, "queue_prompt", return_value="id") as queue:
                result = self.request("/api/generate/image", {"colab_url": NEW, "tray": ["ref"], "prompt": "edit"})
        self.assertEqual(upload.call_args.args[0], NEW)
        self.assertEqual(queue.call_args.args[0], NEW)
        self.assertEqual(result["job"]["colab_url"], NEW)

    def test_job_actions_forward_failures_and_explicit_forget(self):
        with patch.object(server, "cancel_job", side_effect=ComfyError("offline")):
            self.assertIn("offline", self.request("/api/jobs/a/cancel", expected=502)["error"])
        with patch.object(server, "retry_job") as retry:
            self.request("/api/jobs/a/retry")
            retry.assert_called_once_with("a")
            self.request("/api/jobs/a/retry", {"colab_url": NEW})
            retry.assert_called_with("a", colab_url=NEW)
            self.request("/api/jobs/a/retry", {"colab_url": ""}, expected=400)
            self.assertEqual(retry.call_count, 2)
        with patch.object(server, "delete_job", side_effect=[ValueError("active"), None]) as delete:
            self.request("/api/jobs/a", method="DELETE", expected=400)
            self.request("/api/jobs/a?forget=1", method="DELETE")
            self.assertEqual(delete.call_args_list, [call("a", forget=False), call("a", forget=True)])


class TestWorkerClient(StudioTestCase):
    def test_cancellation_is_scoped_to_a_single_prompt(self):
        with patch.object(COMFY, "request_json") as request:
            COMFY.delete_queued(NEW, "queued")
            COMFY.interrupt(NEW, "running")
            with self.assertRaises(ValueError):
                COMFY.interrupt(NEW, "")
            self.assertEqual(request.call_args_list, [
                call(NEW, "/queue", {"delete": ["queued"]}, timeout=15),
                call(NEW, "/interrupt", {"prompt_id": "running"}, timeout=15),
            ])

    def test_download_validates_content_length_and_nonempty_body(self):
        dest = self.data_dir / "temp"
        for data, length, valid in ((b"", "0", False), (b"x", "2", False), (b"x", "1", True), (b"x", None, True)):
            response = io.BytesIO(data)
            response.headers = {"Content-Length": length} if length is not None else {}
            with patch("urllib.request.urlopen", return_value=response), self.subTest(length=length):
                if valid:
                    self.assertEqual(COMFY.download_view(NEW, {"filename": "image.png"}, dest).read_bytes(), data)
                else:
                    with self.assertRaises(ComfyError):
                        COMFY.download_view(NEW, {"filename": "image.png"}, dest)

    def test_capability_probe_checks_models_and_motion_trim(self):
        cfg = config.load_config()
        size = (960, 544)
        graph, *_ = workflows.build_enhanced_video_workflow(
            cfg, "", "Ref2VA", {"image": [{"remote_name": "a.png"}]}, seconds=10, size=size,
            seed=1, extend_tail_remote="tail.mp4",
        )
        catalog = {}
        for node in graph.values():
            fields = catalog.setdefault(node["class_type"], {"input": {"required": {}}})["input"]["required"]
            for key, value in node["inputs"].items():
                if isinstance(value, str) and value.endswith(".safetensors"):
                    fields.setdefault(key, [[]])[0].append(value)
        video_unet = next(n["inputs"]["unet_name"] for n in graph.values() if n["class_type"] == "UNETLoader")
        catalog["UNETLoader"]["input"]["required"]["unet_name"] = ["COMBO", {"options": [video_unet]}]
        stats = {"devices": [{"name": "Fake GPU"}]}

        def route(url, path, **kwargs):
            if path == "/system_stats":
                return stats
            if path.startswith("/object_info/"):
                name = path.rsplit("/", 1)[-1]
                return {name: catalog[name]} if name in catalog else {}
            return {}

        with patch.object(COMFY, "request_json", side_effect=route):
            self.assertTrue(COMFY.check_connection(NEW)["capabilities"]["motion_context"])
            required = catalog["MiniMaxH3MotionContext"]["input"]["required"]
            required["hold"] = [["masked"]]
            required["new_setting"] = ["INT"]
            missing = COMFY.check_connection(NEW)["capabilities"]["missing"]["motion_context"]
            self.assertEqual(missing, ["MiniMaxH3MotionContext.hold=pinned", "MiniMaxH3MotionContext.new_setting"])
            required.clear()
            del catalog["MiniMaxH3MotionContextTrim"]
            caps = COMFY.check_connection(NEW)["capabilities"]
            self.assertTrue(caps["enhanced"])
            self.assertFalse(caps["motion_context"])
            self.assertEqual(caps["missing"]["motion_context"], ["MiniMaxH3MotionContextTrim"])
            catalog["UNETLoader"]["input"]["required"]["unet_name"] = [["other.safetensors"]]
            caps = COMFY.check_connection(NEW)["capabilities"]
            self.assertFalse(caps["enhanced"])
            self.assertIn(video_unet, caps["missing"]["enhanced"])

    def test_h3_image_auto_detects_installed_quant_variant(self):
        cfg = config.load_config()
        h3_nodes = {
            "UNETLoader": {"input": {"required": {"unet_name": [["minimax_h3_image_pruned_int8_convrot.safetensors"]]}}},
            "CLIPLoader": {"input": {"required": {"clip_name": [["qwen3vl_32b_minimax_h3_int8_convrot.safetensors"]]}}},
            "VAELoader": {"input": {"required": {"vae_name": [["minimax_h3_image_vae_fp16.safetensors"]]}}},
            "MiniMaxH3ImageConditioning": {"input": {"required": {}}},
            "ConditioningZeroOut": {"input": {"required": {}}},
            "KSampler": {"input": {"required": {}}},
            "VAEDecode": {"input": {"required": {}}},
            "SaveImage": {"input": {"required": {}}},
            "LoadImage": {"input": {"required": {}}},
        }
        stats = {"devices": [{"name": "A100"}]}

        def route(url, path, **kwargs):
            if path == "/system_stats":
                return stats
            if path.startswith("/object_info/"):
                name = path.rsplit("/", 1)[-1]
                return {name: h3_nodes[name]} if name in h3_nodes else {}
            return {}

        with patch.object(COMFY, "request_json", side_effect=route):
            caps = COMFY.check_connection(NEW)["capabilities"]
        self.assertTrue(caps["h3_image"])
        self.assertEqual(caps["h3_image_unet"], "minimax_h3_image_pruned_int8_convrot.safetensors")
        self.assertEqual(
            COMFY.resolve_h3_image_models(NEW, cfg),
            ("minimax_h3_image_pruned_int8_convrot.safetensors", "qwen3vl_32b_minimax_h3_int8_convrot.safetensors"),
        )

    def test_monitor_accepts_progress_after_missing_start_event_and_closes_on_failure(self):
        monitor = WebSocketMonitor()
        msg = {"type": "progress", "data": {"prompt_id": "cli", "node": "54", "value": 1, "max": 6}}
        frame = json.dumps(msg).encode()
        with patch("socket.create_connection") as connect:
            sock = connect.return_value
            sock.recv.side_effect = [b"HTTP/1.1 400 Bad Request\r\n\r\n"]
            with self.assertRaisesRegex(ConnectionError, "refused"):
                monitor._listen("http://worker.invalid")
            sock.__exit__.assert_called_once()
            sock.recv.side_effect = [
                b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n",
                b"Connection: keep-alive, Upgrade\r\nSec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n\r\n"
                + bytes([0x81, len(frame)]) + frame,
                b"\x88\x00",
            ]
            with patch("os.urandom", return_value=b"the sample nonce"), self.assertRaisesRegex(ConnectionError, "closed by remote"):
                monitor._listen("http://worker.invalid")
        self.assertIsNotNone(monitor.snapshot("cli")["started"])
        self.assertEqual(monitor.snapshot("cli")["steps"][-1][1], 1)

    def test_cli_saves_only_successful_check_and_monitors_its_own_job(self):
        config.save_config({"colab_url": OLD})
        args = ["check", "--save", "--url", NEW + "/"]
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()), patch.object(COMFY, "check_connection") as check:
            check.side_effect = [ComfyError("offline"), {"ok": True, "url": NEW}]
            self.assertEqual(cli.main(args), 1)
            self.assertEqual(config.load_config()["colab_url"], OLD)
            self.assertEqual(cli.main(args), 0)
            self.assertEqual(config.load_config()["colab_url"], NEW)
        with patch.object(COMFY, "queue_prompt", return_value="id"), patch.object(MONITOR, "start_for_job") as start:
            job = cli._submit({"mode": "text", "prompt": "demo"}, OLD)
            start.assert_called_once_with(OLD)
        with patch.object(cli, "refresh_jobs", return_value=[dict(job, status="cancelled")]) as refresh:
            with self.assertRaisesRegex(RuntimeError, "取消"):
                cli._wait_job(job["id"])
            refresh.assert_called_once_with(job_id=job["id"])
