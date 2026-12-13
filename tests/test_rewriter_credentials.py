"""OpenAI-compatible providers must not inherit each other's credentials."""
import io
import urllib.error
import urllib.request
from unittest.mock import patch

from h3_studio import config, rewriter
from tests.studio_test_case import StudioTestCase


BASE = "https://api.example.invalid/v1"
LOCAL = "http://127.0.0.1:1234/v1"
SECRET = "old-private-key"


def _save(**values):
    return config.save_config({"rewriter": {"openai": values}})


class TestRewriterCredentials(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = _save(base_url=BASE, api_key=SECRET)

    def _check_credentials(self, override, expected):
        chat = {"choices": [{"message": {"content": "OK"}}]}
        with patch.object(rewriter, "_http_json", side_effect=[chat, {"data": []}]) as transport:
            reply = rewriter.test_provider(self.cfg, "openai", override)
        self.assertTrue(reply["ok"])
        self.assertEqual(transport.call_count, 2)
        ping, listing = transport.call_args_list
        headers = {"Authorization": "Bearer " + expected} if expected else {}
        self.assertEqual(ping.args[2], headers)
        self.assertEqual(listing.kwargs["headers"], headers)
        self.assertEqual(ping.args[0].removesuffix("/chat/completions") + "/models", listing.args[0])
        self.assertEqual(self.cfg["rewriter"]["openai"]["api_key"], SECRET)

    def test_vision_probe_only_accepts_the_pattern_and_never_sends_saved_media_or_wrong_key(self):
        def read_pixels(conf, rw, system, parts, **kwargs):
            self.assertFalse(conf.get("api_key"))
            self.assertEqual(conf["base_url"], LOCAL)
            self.assertEqual([p[0] for p in parts], ["text", "image"])
            im = parts[1][1]
            self.assertEqual(im.size, (256, 96))
            colors = {(255, 0, 0): "R", (0, 255, 0): "G", (0, 0, 255): "B", (255, 255, 0): "Y"}
            return "".join(colors[im.getpixel((x, 45))] for x in (32, 96, 160, 224))

        with patch.object(rewriter, "_call_openai", side_effect=read_pixels) as mock:
            result = rewriter.test_provider(self.cfg, "openai", {"base_url": LOCAL}, vision=True)
            self.assertTrue(result["vision"])
            mock.assert_called_once()
        with patch.object(rewriter, "_call_gemini", return_value="OK"):
            with self.assertRaisesRegex(ValueError, "未能正确识别"):
                rewriter.test_provider(self.cfg, "gemini", vision=True)

    def test_billable_requests_are_never_automatically_repeated_or_switched(self):
        for status in (402, 408, 429, 500, 502, 503, 504):
            failure = urllib.error.HTTPError(BASE, status, "test", {}, io.BytesIO(SECRET.encode()))
            with self.subTest(status=status), patch("urllib.request.urlopen", side_effect=failure) as call:
                with self.assertRaises(RuntimeError) as error:
                    rewriter._http_json(BASE, {})
                self.assertNotIn(SECRET, str(error.exception))
                self.assertIn("超时" if status in (408, 504) else str(status), str(error.exception))
                call.assert_called_once()
        for err in (TimeoutError(), urllib.error.URLError(TimeoutError()), ConnectionResetError()):
            with patch("urllib.request.urlopen", side_effect=err) as call:
                with self.assertRaisesRegex(RuntimeError, "手动重试"):
                    rewriter._http_json(BASE, {})
                call.assert_called_once()

    def test_vision_override_is_scoped_and_validated(self):
        for value in (None, "bad\nmodel", 123, "m" * 201):
            with self.assertRaises(ValueError):
                config.save_config({"rewriter": {"vision_model": value}})
        with self.assertRaises(ValueError):
            config.save_config({"rewriter": {"vision_provider": "unknown"}})
        text = self.cfg["rewriter"]
        routed = rewriter.for_vision(dict(text, vision_provider="openai", vision_model="other-model"))
        self.assertEqual(routed["openai"]["model"], "other-model")
        self.assertNotEqual(text["openai"]["model"], "other-model")
        self.assertEqual(routed["openai"]["api_key"], SECRET)

    def test_test_provider_never_inherits_key_on_new_endpoint(self):
        for url in (LOCAL, "https://api.deepseek.com", BASE + "/other",
                    "https://api.example.invalid:444/v1", BASE.replace("https:", "http:")):
            for key in ("", "   ", None):
                with self.subTest(url=url, key=key):
                    self._check_credentials({"base_url": url, "api_key": key}, "")
        self._check_credentials({"base_url": LOCAL}, "")
        self._check_credentials({"base_url": LOCAL, "api_key": " new-key "}, "new-key")
        self._check_credentials({"api_key": "__CLEAR__"}, "")

    def test_equivalent_endpoint_keeps_key_for_ping_listing_and_save(self):
        self._check_credentials({"model": "other"}, SECRET)
        for url in (BASE, BASE + "/", " " + BASE + "/chat/completions/ "):
            with self.subTest(url=url):
                self._check_credentials({"base_url": url, "api_key": ""}, SECRET)
                cfg = _save(base_url=url, api_key="", model="other")
                self.assertEqual(cfg["rewriter"]["openai"]["api_key"], SECRET)

    def test_changed_url_requires_replacement_or_clear_and_preserves_old_files_on_error(self):
        for values in ({}, {"api_key": ""}, {"api_key": "  "}, {"api_key": None}):
            with self.assertRaisesRegex(ValueError, "清除"):
                _save(base_url=LOCAL, **values)
            self.assertEqual(config.load_config(), self.cfg)
        updated = _save(base_url=LOCAL, api_key="new")
        self.assertEqual(updated["rewriter"]["openai"]["api_key"], "new")
        self.assertNotIn(SECRET, config.SECRETS_PATH.read_text())
        self.assertNotIn('"new"', config.CONFIG_PATH.read_text())
        cleared = _save(base_url=BASE, api_key="__CLEAR__")
        self.assertFalse(cleared["rewriter"]["openai"]["api_key"])
        self.assertNotIn("openai_binding", config.load_json(config.SECRETS_PATH, {}))
        self.assertEqual(_save(base_url=LOCAL)["rewriter"]["openai"]["base_url"], LOCAL)

    def test_legacy_keys_and_interrupted_save_do_not_cross_endpoints(self):
        config.save_json(config.SECRETS_PATH, {"openai": SECRET})
        with self.assertRaisesRegex(ValueError, "清除"):
            _save(base_url=LOCAL)
        save = config.save_json

        def interrupt(path, data):
            if path == config.CONFIG_PATH:
                raise OSError("full")
            save(path, data)

        with patch.object(config, "save_json", side_effect=interrupt), self.assertRaises(OSError):
            _save(base_url=LOCAL, api_key="local-key")
        stored = config.load_config()["rewriter"]["openai"]
        self.assertEqual(stored["base_url"], BASE)
        self.assertFalse(stored["api_key"])
        self.assertFalse(_save(model="other")["rewriter"]["openai"]["api_key"])

    def test_redirects_do_not_forward_credentials(self):
        with patch("urllib.request.urlopen", return_value=io.BytesIO(b"{}")) as send:
            rewriter._http_json(BASE, headers={"Authorization": "Bearer " + SECRET})
        req = send.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), "Bearer " + SECRET)
        redirected = urllib.request.HTTPRedirectHandler().redirect_request(req, None, 302, "", {}, LOCAL)
        self.assertFalse(redirected.has_header("Authorization"))
