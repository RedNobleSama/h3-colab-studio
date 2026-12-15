"""Offline credential isolation, worker authentication and notebook startup."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import sys
import threading
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from colab import build_notebook, smoke_worker
from h3_studio import cli, config, jobs, server
from h3_studio.comfy_client import COMFY, MONITOR, ComfyError, WebSocketMonitor
from tests.studio_test_case import StudioTestCase
from tests.test_sd_workflow import MODELS, catalog

SECRET = "example-private-worker-token"


class Worker(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data, code=200):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        header = self.headers.get("Authorization")
        self.server.requests.append((self.path, header))
        if self.server.protected and header != "Bearer " + SECRET:
            self.respond({"error": header}, 401)
        elif self.path.startswith("/ws?"):
            self.protocol_version = "HTTP/1.1"
            self.send_response(101)
            challenge = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            digest = hashlib.sha1(challenge.encode("ascii"), usedforsecurity=False).digest()
            self.send_header("Upgrade", "WebSocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", base64.b64encode(digest).decode("ascii"))
            self.end_headers()
        elif self.path == "/system_stats":
            self.respond({"devices": [{"name": "Fake", "vram_total": 8 * 2**30}]})
        elif self.path.startswith("/object_info"):
            self.respond(catalog(MODELS))
        elif self.path == "/queue":
            self.respond({"queue_pending": [], "queue_running": []})
        elif self.path.startswith("/view?"):
            self.respond(b"content")
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", self.server.redirect)
            self.end_headers()
        else:
            self.respond({"error": header}, 500)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        header = self.headers.get("Authorization")
        self.server.requests.append((self.path, header))
        if header != "Bearer " + SECRET:
            self.respond({"error": header}, 401)
        elif self.path == "/upload/image":
            self.respond({"name": "input.png"})
        elif self.path == "/prompt":
            self.respond({"prompt_id": "test-job"})
        else:
            self.respond({})


class TestWorkerAuth(StudioTestCase):
    def serve(self, handler, protected=True):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        httpd.requests = []
        httpd.protected = protected
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        return httpd, f"http://127.0.0.1:{httpd.server_port}"

    def setUp(self):
        super().setUp()
        self.worker, self.url = self.serve(Worker)
        self.other, self.other_url = self.serve(Worker, False)

    def test_all_transports_receive_only_their_exact_worker_token(self):
        config.save_config({"colab_url": self.url, "colab_token": SECRET})
        config.save_config({"colab_url": self.other_url})
        self.assertFalse(config.load_config()["has_colab_token"])
        info = COMFY.check_connection(self.url + "/")
        self.assertTrue(info["has_colab_token"])
        self.assertTrue(any("显存" in line for line in info["advice"]))
        self.assertNotIn(SECRET, json.dumps(info))
        path = self.data_dir / "sample.png"
        path.write_bytes(b"sample")
        self.assertEqual(COMFY.upload_file(self.url, path), "input.png")
        self.assertEqual(COMFY.queue_prompt(self.url, {}, "client"), "test-job")
        self.assertEqual(COMFY.download_view(self.url, {"filename": "a.png"}, path).read_bytes(), b"content")
        WebSocketMonitor().probe(self.url)
        COMFY.free_memory(self.url)
        self.assertTrue(all(auth == "Bearer " + SECRET for _, auth in self.worker.requests))
        self.assertTrue(all(SECRET not in path for path, _ in self.worker.requests))
        COMFY.check_connection(self.other_url)
        self.assertTrue(all(auth is None for _, auth in self.other.requests))
        self.assertEqual(config.worker_token(self.url + "/different"), "")

    def test_authenticated_redirects_and_reflected_errors_do_not_expose_secrets(self):
        config.save_config({"colab_url": self.url, "colab_token": SECRET})
        self.worker.redirect = self.other_url + "/system_stats"
        for path in ("/redirect", "/error"):
            with self.subTest(path=path), self.assertRaises(ComfyError) as err:
                COMFY.request_json(self.url, path)
            self.assertNotIn(SECRET, str(err.exception))
        self.assertEqual(self.other.requests, [])
        for url in ("http://untrusted.invalid", "https://u:pass@invalid", "https://invalid?token=abc"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                config.save_config({"colab_url": url, "colab_token": SECRET})

    def test_api_saves_only_on_success_and_reconnects_after_rotation(self):
        studio, _ = self.serve(server.StudioHandler)
        config.save_config({"colab_url": self.url})

        def post(path, token, expected):
            conn = HTTPConnection(*studio.server_address, timeout=5)
            try:
                conn.request("POST", path, json.dumps({"colab_url": self.url, "colab_token": token, "save": True}))
                response = conn.getresponse()
                body = response.read().decode()
                self.assertEqual(response.status, expected, body)
                self.assertNotIn(SECRET, body)
                return json.loads(body)
            finally:
                conn.close()

        with patch.object(MONITOR, "notify_url_changed") as reconnect:
            post("/api/colab/check", SECRET + "wrong", 502)
            self.assertEqual(config.worker_token(self.url), "")
            post("/api/colab/check", SECRET, 200)
            reconnect.assert_called_once()
            self.assertEqual(config.worker_token(self.url), SECRET)
            self.assertNotIn(SECRET, config.CONFIG_PATH.read_text())
            body = post("/api/config", "", 200)
            self.assertTrue(body["config"]["has_colab_token"])
            post("/api/config", "__CLEAR__", 200)
            self.assertFalse(config.load_config()["has_colab_token"])
            self.assertEqual(config.worker_token(self.url), "")

    def test_cli_and_read_only_smoke_never_print_tokens_or_generate(self):
        output = io.StringIO()
        with (patch("getpass.getpass", side_effect=[SECRET, SECRET + "wrong", SECRET]),
              redirect_stdout(output), redirect_stderr(output)):
            self.assertEqual(smoke_worker.main(["--url", self.url, "--ask-token", "--require", "sdxl"]), 0)
            self.assertEqual(config.worker_token(self.url), "")
            self.assertEqual(cli.main(["check", "--ask-token", "--save", "--url", self.url]), 1)
            self.assertEqual(config.worker_token(self.url), "")
            self.assertEqual(cli.main(["check", "--ask-token", "--save", "--url", self.url]), 0)
            self.assertEqual(config.worker_token(self.url), SECRET)
            self.assertEqual(smoke_worker.main(["--require", "enhanced"]), 1)
            self.assertEqual(smoke_worker.main(["--generate"]), 1)  # incomplete H3 worker
        self.assertNotIn(SECRET, output.getvalue())
        self.assertNotIn("/prompt", [path for path, _ in self.worker.requests])
        self.assertEqual(jobs.list_jobs(), [])


class TestWorkerValidation(StudioTestCase):
    def test_invalid_legacy_url_does_not_lock_the_user_out_of_settings(self):
        legacy = "https://old.invalid/?token=" + SECRET
        config.save_json(config.CONFIG_PATH, {"colab_url": legacy, "auto_free_on_switch": True})
        public = config.public_config(config.load_config())
        self.assertEqual(public["colab_url"], "")
        self.assertNotIn(SECRET, json.dumps(public))
        for invalid in (legacy, None, 42):
            with self.assertRaises(ValueError):
                config.save_config({"colab_url": invalid})
        updated = config.save_config({"colab_url": "https://new.invalid/"})
        self.assertEqual(updated["colab_url"], "https://new.invalid")
        self.assertTrue(updated["auto_free_on_switch"])

    def test_generate_requires_the_full_flag(self):
        with (patch.object(COMFY, "check_connection") as check, patch.object(smoke_worker, "_generate") as generate,
              redirect_stderr(io.StringIO())):
            for arg in ("--g", "--gen", "--generat"):
                with self.subTest(arg=arg), self.assertRaises(SystemExit) as stop:
                    smoke_worker.main(["--url", "https://fake.invalid", arg])
                self.assertEqual(stop.exception.code, 2)
            check.assert_not_called()
            generate.assert_not_called()

    def test_probe_requires_a_valid_upgrade_bound_to_the_nonce(self):
        # RFC 6455 sample key. Header names and connection tokens are case-insensitive.
        status = b"HTTP/1.1 101 Switching Protocols\r\n"
        upgrade = b"upGRade: WebSocket\r\nconnection: keep-alive, uPgrADe\r\n"
        accept = b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n"
        monitor = WebSocketMonitor()
        url = "http://127.0.0.1:8188"
        with patch("socket.create_connection") as connect, patch("os.urandom", return_value=b"the sample nonce"):
            sock = connect.return_value
            sock.recv.return_value = status + upgrade + accept + b"\r\n"
            monitor.probe(url)
            for fields in (b"", upgrade, accept, upgrade + accept + accept,
                           upgrade + accept.lower(), upgrade.replace(b"uPgrADe", b"not-upgrade") + accept,
                           upgrade + accept + b"Sec-WebSocket-Extensions: permessage-deflate\r\n"):
                sock.recv.return_value = status + fields + b"\r\n"
                with self.subTest(fields=fields), self.assertRaises(ConnectionError):
                    monitor.probe(url)


class TestColabAuth(StudioTestCase):
    def test_auth_middleware_guards_every_http_route_and_ws_handshake(self):
        app = SimpleNamespace(middlewares=[])
        modules = {
            "server": SimpleNamespace(PromptServer=SimpleNamespace(instance=SimpleNamespace(app=app))),
            "aiohttp": SimpleNamespace(web=SimpleNamespace(middleware=lambda fn: fn, Response=SimpleNamespace)),
        }
        digest = hashlib.sha256(SECRET.encode()).hexdigest()
        with patch.dict(sys.modules, modules), patch.dict(os.environ, H3_AUTH_SHA256=digest):
            exec(build_notebook.AUTH_SRC, {})
        handler = AsyncMock(return_value="ok")
        for path in ("/prompt", "/upload/image", "/view", "/ws"):
            req = SimpleNamespace(path=path, headers={})
            self.assertEqual(asyncio.run(app.middlewares[0](req, handler)).status, 401)
            req.headers["Authorization"] = "Bearer " + SECRET
            self.assertEqual(asyncio.run(app.middlewares[0](req, handler)), "ok")
        self.assertEqual(handler.await_count, 4)

    def test_startup_refuses_tunnel_until_denial_is_verified(self):
        source = build_notebook.CELLS[3]["source"].replace("/content", self.data_dir.as_posix())
        (self.data_dir / "ComfyUI").mkdir()
        (self.data_dir / "cloudflared").touch()

        def start(cmd, *, stdout, **kw):
            if "tunnel" in cmd:
                stdout.write("https://test.trycloudflare.com")
                stdout.close()
            else:
                self.assertEqual(kw["env"]["H3_AUTH_SHA256"], hashlib.sha256(SECRET.encode()).hexdigest())
                self.assertNotIn(SECRET, str(cmd) + str(kw["env"]))
            return Mock(**{"poll.return_value": None})

        for protected in (True, False):
            stats = io.BytesIO(b'{"devices":[{"name":"Test","vram_total":1}]}')
            challenge = urllib.error.HTTPError("local", 401, "denied", {}, None) if protected else io.BytesIO(b"{}")
            responses = [stats, challenge, io.BytesIO(json.dumps(catalog(MODELS)).encode())]
            if protected:
                responses.extend([io.BytesIO(b'{"Status":0,"Answer":[{"data":"192.0.2.1"}]}'),
                                  urllib.error.HTTPError("public", 401, "denied", {}, None)])
            display, output, state = Mock(), io.StringIO(), {}
            modules = {"google.colab": SimpleNamespace(output=display)}
            with (patch.dict(sys.modules, modules), patch("secrets.token_urlsafe", return_value=SECRET),
                  patch("subprocess.Popen", side_effect=start) as launch, patch("time.sleep"),
                  patch("urllib.request.urlopen", side_effect=responses) as fetch, redirect_stdout(output)):
                try:
                    if protected:
                        exec(source, state)
                        probe = fetch.call_args_list[-1].args[0]
                        self.assertEqual(probe.full_url, "https://test.trycloudflare.com/system_stats")
                        self.assertIsNone(probe.get_header("Authorization"))
                        display.eval_js.assert_called_once()
                    else:
                        with self.assertRaisesRegex(RuntimeError, "访问令牌校验未生效"):
                            exec(source, state)
                finally:
                    state["comfy_log"].close()
                self.assertEqual(launch.call_count, 2 if protected else 1)
                self.assertEqual(fetch.call_args_list[0].args[0].get_header("Authorization"), "Bearer " + SECRET)
                self.assertIsInstance(fetch.call_args_list[1].args[0], str)
                self.assertNotIn(SECRET, output.getvalue())
