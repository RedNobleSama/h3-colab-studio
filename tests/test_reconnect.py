"""Offline checks for Colab kernel reuse, with no outbound network access."""
import io
import json
import unittest
import urllib.request
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from colab.reconnect import reuse_worker


class TestReconnect(unittest.TestCase):
    def setUp(self):
        self.local = "http://127.0.0.1:8188"
        self.url = "https://quiet-flower-3.trycloudflare.com"
        self.secret = "fake-non-disclosable"
        self.responses = {
            "/system_stats": {"devices": [{"name": "Local GPU"}]},
            "/queue": {"queue_running": [], "queue_pending": []},
        }
        self.paths = []

        def prepare(path):
            req = urllib.request.Request(self.local + path)
            req.add_unredirected_header("Authorization", "Bearer " + self.secret)
            return req

        def send(req, timeout):
            self.assertEqual(req.get_header("Authorization"), "Bearer " + self.secret)
            self.assertEqual(req.full_url, self.local + req.selector)
            self.assertGreater(timeout, 0)
            self.paths.append(req.selector)
            data = self.responses[req.selector]
            if isinstance(data, Exception):
                raise data
            return io.BytesIO(json.dumps(data).encode())

        self.scope = {"_h3_start_signature": "same", "tunnel_url": self.url, "local_request": prepare}
        for key in ("comfy_proc", "tunnel_proc"):
            self.scope[key] = Mock()
            self.scope[key].poll.return_value = None
        self.output = io.StringIO()
        self.opener = Mock()
        self.opener.open.side_effect = send
        patcher = patch.object(urllib.request, "build_opener", return_value=self.opener)
        self.builder = patcher.start()
        self.addCleanup(patcher.stop)

    def invoke(self, signature="same", restart=False):
        with redirect_stdout(self.output):
            return reuse_worker(self.scope, signature, restart=restart)

    def tearDown(self):
        self.assertNotIn(self.secret, self.output.getvalue())
        for key in ("comfy_proc", "tunnel_proc"):
            if key in self.scope:
                self.scope[key].terminate.assert_not_called()
                self.scope[key].kill.assert_not_called()

    def test_no_worker_does_not_probe(self):
        self.scope["comfy_proc"].poll.return_value = 0
        self.assertFalse(self.invoke(restart=True))
        del self.scope["comfy_proc"]
        self.assertFalse(self.invoke())
        self.assertEqual(self.paths, [])

    def test_healthy_pair_is_reused_even_if_busy_and_does_not_call_public_url(self):
        self.responses["/queue"]["queue_running"] = [self.secret]
        self.assertTrue(self.invoke())
        self.assertEqual(self.paths, ["/system_stats"])
        self.assertIn(self.url, self.output.getvalue())
        self.assertIn("show_colab_token()", self.output.getvalue())
        proxy, redirects = self.builder.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirects.redirect_request())

    def test_new_settings_restart_and_dead_tunnel_need_an_empty_queue(self):
        self.assertFalse(self.invoke("changed"))
        self.assertFalse(self.invoke(restart=True))
        self.scope["tunnel_proc"].poll.return_value = 1
        self.assertFalse(self.invoke())
        self.assertEqual(self.paths, ["/queue"] * 3)
        self.responses["/queue"]["queue_pending"] = [self.secret]
        with self.assertRaisesRegex(RuntimeError, "1 个排队"):
            self.invoke()
        self.scope["tunnel_proc"].poll.return_value = None
        for params in ({"restart": True}, {"signature": "changed"}):
            with self.assertRaisesRegex(RuntimeError, "未重启"):
                self.invoke(**params)

    def test_invalid_url_never_displayed_and_unhealthy_worker_checked_before_restart(self):
        for value in (None, self.url + ".example.org", self.url + "/?" + self.secret, self.url.replace("https", "http")):
            self.scope["tunnel_url"] = value
            self.assertFalse(self.invoke())
        self.assertNotIn(self.url, self.output.getvalue())
        self.scope["tunnel_url"] = self.url
        self.responses["/system_stats"] = RuntimeError(self.secret)
        self.responses["/queue"]["queue_running"] = [self.secret]
        with self.assertRaisesRegex(RuntimeError, "1 个运行中") as raised:
            self.invoke()
        self.assertNotIn(self.secret, str(raised.exception))
        self.assertEqual(self.paths[-2:], ["/system_stats", "/queue"])

    def test_unknown_queue_and_untrusted_url_fail_closed_without_exposing_token(self):
        for response in (RuntimeError(self.secret), {}, None, {"queue_running": []},
                         {"queue_running": 0, "queue_pending": []}):
            self.responses["/queue"] = response
            with self.assertRaisesRegex(RuntimeError, "无法确认") as raised:
                self.invoke(restart=True)
            self.assertNotIn(self.secret, str(raised.exception))
        self.opener.open.reset_mock()
        self.scope["local_request"] = lambda path: self.url + path
        with self.assertRaisesRegex(RuntimeError, "无法确认"):
            self.invoke()
        self.opener.open.assert_not_called()

    def test_custom_secret_hint_never_runs_token_popup(self):
        self.scope.update(USE_CUSTOM_TOKEN=True, show_colab_token=Mock())
        self.assertTrue(self.invoke())
        self.assertIn("H3_COLAB_TOKEN", self.output.getvalue())
        self.assertNotIn("show_colab_token()", self.output.getvalue())
        self.scope["show_colab_token"].assert_not_called()
