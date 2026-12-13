"""Exercise HTTP/1.1 client disconnects deterministically, including keep-alive reuse."""
import io
import socket
from unittest.mock import patch

from h3_studio import config, server
from tests.studio_test_case import StudioTestCase


class ClientStream(io.BytesIO):
    """Simulate TCP resets at the next request boundary or during a request body."""
    reset_at_eof = False
    reset_body = False

    def readline(self, *args):
        line = super().readline(*args)
        if not line and self.reset_at_eof:
            raise ConnectionResetError("client left between requests")
        return line

    def read(self, *args):
        if self.reset_body:
            raise ConnectionResetError("upload cancelled")
        return super().read(*args)


class ClientSocket:
    def __init__(self, request, *, fail_at=None, error=BrokenPipeError):
        self.reader = ClientStream(request)
        self.fail_at = fail_at
        self.error = error
        self.attempts = 0
        self.response = bytearray()
        self.options = {}

    def setsockopt(self, level, name, value):
        self.options[level, name] = value

    def makefile(self, *args):
        return self.reader

    def sendall(self, data):
        self.attempts += 1
        if self.fail_at and self.attempts >= self.fail_at:
            raise self.error("write interrupted")
        self.response.extend(data)

    def serve(self):
        return server.StudioHandler(self, ("127.0.0.1", 12345), None)


GET_FILE = b"GET /media/outputs/sample.mp4 HTTP/1.1\r\nHost: localhost\r\n"
GET_ASSETS = b"GET /api/assets HTTP/1.1\r\nHost: localhost\r\n\r\n"


class ClientDisconnectTests(StudioTestCase):
    def setUp(self):
        super().setUp()
        (config.OUTPUTS_DIR / "sample.mp4").write_bytes(b"v" * 180000)

    def test_cancel_full_and_partial_download_never_sends_a_second_response(self):
        for header, status in ((b"", b"200"), (b"Range: bytes=20-\r\n", b"206")):
            for error in (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                with self.subTest(status=status, error=error):
                    client = ClientSocket(GET_FILE + header + b"\r\n", fail_at=3, error=error)
                    with patch.object(server.LOG, "exception") as log:
                        self.assertTrue(client.serve().close_connection)
                        log.assert_not_called()
                    self.assertEqual(client.attempts, 3)
                    self.assertTrue(client.response.startswith(b"HTTP/1.1 " + status))
                    self.assertIn(b"\r\n\r\nv", client.response)

    def test_idle_keepalive_reset_after_successful_range(self):
        client = ClientSocket(GET_FILE + b"Range: bytes=12-15\r\n\r\n")
        client.reader.reset_at_eof = True
        self.assertTrue(client.serve().close_connection)
        self.assertEqual(client.options[socket.IPPROTO_TCP, socket.TCP_NODELAY], 1)
        self.assertIn(b"Content-Range: bytes 12-15/180000", client.response)
        self.assertTrue(client.response.endswith(b"\r\n\r\nvvvv"))

    def test_aborted_mix_preview_never_appends_json(self):
        client = ClientSocket(b"POST /api/jobs/source/post/preview HTTP/1.1\r\nHost: localhost\r\n"
                              b"Content-Length: 2\r\nContent-Type: application/json\r\n\r\n{}",
                              fail_at=2, error=ConnectionResetError)
        with patch.object(server.postprocess, "preview_mix", return_value=(b"RIFF", "test")) as mix:
            self.assertTrue(client.serve().close_connection)
        mix.assert_called_once_with("source", {})
        self.assertEqual(client.attempts, 2)
        self.assertIn(b"Content-Type: audio/wav", client.response)
        self.assertEqual(client.response.count(b"HTTP/1.1 "), 1)

    def test_disconnect_sending_headers_json_and_error_reply(self):
        for request, attempt in ((GET_ASSETS, 1), (GET_ASSETS, 2),
                                 (b"POST /api/projects HTTP/1.1\r\nContent-Length: 0\r\n\r\n", 1),
                                 (b"DELETE /api/projects/invalid HTTP/1.1\r\n\r\n", 2)):
            with self.subTest(request=request, attempt=attempt):
                client = ClientSocket(request, fail_at=attempt)
                self.assertTrue(client.serve().close_connection)
                self.assertEqual(client.attempts, attempt)

    def test_interrupted_request_bodies_are_not_processed_or_replied_to(self):
        for path in (b"/api/projects", b"/api/assets/upload", b"/api/project-packages/inspect"):
            with self.subTest(path=path):
                client = ClientSocket(b"POST " + path + b" HTTP/1.1\r\nContent-Length: 40\r\n\r\n")
                client.reader.reset_body = True
                self.assertTrue(client.serve().close_connection)
                self.assertEqual(client.attempts, 0)
                self.assertFalse(list(config.LIBRARY_DIR.rglob("*.png")))
                self.assertFalse(list(config.TMP_DIR.iterdir()))

    def test_upstream_reset_after_keepalive_still_returns_json_error(self):
        req = b"POST /api/rewriter/test HTTP/1.1\r\nHost: localhost\r\nContent-Length: 2\r\n\r\n{}"
        client = ClientSocket(GET_ASSETS + req)
        with patch.object(server, "test_provider", side_effect=ConnectionResetError("upstream reset")):
            client.serve()
        self.assertEqual(client.response.count(b"HTTP/1.1 "), 2)
        self.assertIn(b"HTTP/1.1 500", client.response)
        self.assertIn(b'"error": "upstream reset"', client.response)

    def test_real_stream_error_is_logged_without_appending_a_500(self):
        client = ClientSocket(GET_FILE + b"\r\n", fail_at=2, error=OSError)
        with patch.object(server.LOG, "exception") as log:
            self.assertTrue(client.serve().close_connection)
            log.assert_called_once()
        self.assertEqual(client.attempts, 2)
        self.assertEqual(client.response.count(b"HTTP/1.1 "), 1)
