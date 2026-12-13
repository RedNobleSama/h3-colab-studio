"""Exercise actual IPv4 binds without accepting traffic or starting a worker."""
import io
import socket
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from h3_studio import cli, config, server
from tests.studio_test_case import StudioTestCase


class ServeCLITests(StudioTestCase):
    def invoke(self, *args, port=0, expected=0):
        out = io.StringIO()
        listeners = []
        with (
            redirect_stdout(out), redirect_stderr(out),
            patch.object(server, "MONITOR"), patch.object(server, "edit_queue"),
            patch.object(server, "_background_poller"),
            patch.object(server.ThreadingHTTPServer, "serve_forever", autospec=True,
                         side_effect=lambda httpd: listeners.append(httpd.socket.getsockname())),
        ):
            status = cli.main(["serve", "--port", str(port), *args])
        self.assertEqual(status, expected, out.getvalue())
        if expected:
            self.assertEqual(listeners, [])
            return out.getvalue()
        (address, actual_port), = listeners
        self.assertGreater(actual_port, 0)
        self.assertIn(f":{actual_port}", out.getvalue())
        return address, out.getvalue()

    def test_all_interfaces_opt_in_override_and_restore(self):
        self.assertEqual(self.invoke()[0], "127.0.0.1")
        self.assertEqual(self.invoke("--host", "0.0.0.0")[0], "0.0.0.0")
        self.assertFalse((self.data_dir / "serve.json").exists())
        self.invoke("--host", "0.0.0.0", "--save-host")
        self.assertEqual(self.invoke("--host", "127.0.0.1")[0], "127.0.0.1")
        address, text = self.invoke()
        self.assertEqual(address, "0.0.0.0")
        self.assertIn("无需登录", text)
        self.assertIn("http://127.0.0.1:", text)
        self.assertNotIn("http://0.0.0.0", text)
        self.invoke("--host", "127.0.0.1", "--save-host")
        self.assertEqual(self.invoke()[0], "127.0.0.1")

    def test_web_settings_cannot_enable_or_disable_network_access(self):
        server._save_config({"host": "0.0.0.0", "serve": {"host": "0.0.0.0"}})
        self.assertEqual(self.invoke()[0], "127.0.0.1")
        self.invoke("--host", "0.0.0.0", "--save-host")
        server._save_config({"host": "127.0.0.1", "auto_free_on_switch": True})
        self.assertEqual(self.invoke()[0], "0.0.0.0")
        self.assertNotIn("host", config.public_config(config.load_config()))

    def test_invalid_or_busy_bind_cannot_change_preference(self):
        self.invoke("--host", "127.0.0.1", "--save-host")
        self.assertIn("--host", self.invoke("--save-host", expected=1))
        self.invoke("--host", " ", "--save-host", expected=1)
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            self.invoke("--host", "0.0.0.0", "--save-host", port=busy.getsockname()[1], expected=1)
        self.assertEqual(self.invoke()[0], "127.0.0.1")

    def test_explicit_local_bind_recovers_bad_saved_data(self):
        settings = self.data_dir / "serve.json"
        for data in ({"host": ""}, {"host": None}, {"host": 0}, []):
            config.save_json(settings, data)
            self.assertIn("--host", self.invoke(expected=1))
        settings.write_text("{", encoding="utf-8")
        self.assertIn("--host", self.invoke(expected=1))
        self.invoke("--host", "127.0.0.1", "--save-host")
        self.assertEqual(self.invoke()[0], "127.0.0.1")
