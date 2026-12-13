"""Verify multipart uploads against a streaming loopback server, with no Colab access."""
import hashlib
import mimetypes
import os
import tempfile
import threading
import tracemalloc
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from h3_studio.comfy_client import ComfyClient, ComfyError


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(5)
        left = int(self.headers["Content-Length"])
        digest = hashlib.sha256()
        if self.server.truncate == "during":
            self.server.path.write_bytes(b"")
        while left:
            block = self.rfile.read(min(left, 64 * 1024))
            if not block:
                return
            digest.update(block)
            left -= len(block)
        self.server.received.append((self.path, self.headers, digest.digest()))
        if self.server.truncate == "before_ack":
            self.server.path.write_bytes(b"")
        body = b'{"name":"accepted.mp4","subfolder":"inputs"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestStreamUpload(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.file = Path(root.name) / "file.mp4"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        self.server.received = []
        self.server.truncate = None
        self.server.path = self.file
        thread = threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.client = ComfyClient()
        token = patch("h3_studio.comfy_client.worker_token", return_value="test-secret")
        token.start()
        self.addCleanup(token.stop)
        # Never route even loopback traffic through a configured external proxy.
        proxy = patch.dict(os.environ, {"no_proxy": "127.0.0.1"})
        proxy.start()
        self.addCleanup(proxy.stop)

    def test_64_mib_body_wire_format_and_peak_python_allocations(self):
        target = "人物 素材.mp4"
        block = bytes(range(256)) * 1024
        with self.file.open("wb") as stream:
            for _ in range(256):
                stream.write(block)
        mime = mimetypes.guess_type(target)[0]
        self.assertEqual(self.file.stat().st_size, 64 * 2**20)
        own_trace = not tracemalloc.is_tracing()
        if own_trace:
            tracemalloc.start()
        try:
            reference = tracemalloc.get_traced_memory()[0]
            result = self.client.upload_file(self.url, self.file, remote_name=target)
            self.peak = tracemalloc.get_traced_memory()[1] - reference
        finally:
            if own_trace:
                tracemalloc.stop()
        if own_trace:
            self.assertLess(self.peak, 8 * 2**20, "Uploads should never buffer the entire video")
        self.assertEqual(result, "inputs/accepted.mp4")
        [(endpoint, headers, actual)] = self.server.received
        self.assertEqual(endpoint, "/upload/image")
        self.assertEqual(headers.get("Authorization"), "Bearer test-secret")
        self.assertIsNone(headers.get("Transfer-Encoding"))
        self.assertEqual(headers.get_content_type(), "multipart/form-data")
        boundary = headers.get_boundary()
        prefix = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{target}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
        suffix = f"\r\n--{boundary}--\r\n".encode("ascii")
        expected = hashlib.sha256(prefix)
        for _ in range(256):
            expected.update(block)
        expected.update(suffix)
        self.assertEqual(int(headers["Content-Length"]), len(prefix) + self.file.stat().st_size + len(suffix))
        self.assertEqual(actual, expected.digest())

    def test_cache_hit_force_and_same_second_file_replacement(self):
        self.file.write_bytes(b"video")
        t = 1_704_067_200 * 10**9
        os.utime(self.file, ns=(t, t))
        send = self.client.upload_file
        self.assertEqual(send(self.url, self.file), send(self.url + "/", self.file))
        self.assertEqual(len(self.server.received), 1)
        send(self.url, self.file, force=True)
        self.file.write_bytes(b"other")
        os.utime(self.file, ns=(t, t + 500_000_000))
        send(self.url, self.file)
        self.assertEqual(len(self.server.received), 3)

    def test_truncation_during_send_or_before_reply_never_cached(self):
        for stage in ("during", "before_ack"):
            with self.subTest(stage=stage):
                with self.file.open("wb") as stream:
                    stream.truncate(16 * 2**20 if stage == "during" else 128)
                self.server.truncate = stage
                with self.assertRaisesRegex(ComfyError, "截断|变更"):
                    self.client.upload_file(self.url, self.file, force=True)
                self.assertEqual(self.file.stat().st_size, 0)
                self.assertFalse(self.client._upload_cache)
                self.server.truncate = None
                self.file.write_bytes(b"fixed")
                self.assertEqual(self.client.upload_file(self.url, self.file), "inputs/accepted.mp4")
