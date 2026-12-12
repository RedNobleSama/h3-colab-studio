"""Offline review suggestions. Only the FFmpeg fixture uses actual media."""
import base64
import copy
import io
import json
import shutil
import subprocess
import unittest
import urllib.error
from unittest.mock import patch

from PIL import Image

from h3_studio import config, direction, jobs, rewriter
from tests.studio_test_case import StudioTestCase


DRAFT = "summary:\n<Subject 1> from <Picture 1> crosses the bridge.\ndetailed_description:\n<d>[Chinese] 到了。</d>"
EDIT = DRAFT.replace("crosses", "keeps pedaling right, crossing")


class TestDirection(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = config.load_config()
        self.rw = self.cfg["rewriter"]
        self.rw["image_side"] = 32
        self.rw["gemini"]["api_key"] = "fake-secret"
        self.rw["openai"].update(api_key="fake-secret", base_url="https://api.deepseek.com/v1", model="deepseek-flash")
        self.path = config.OUTPUTS_DIR / "take.mp4"
        self.path.write_bytes(b"placeholder")
        self.job = {
            "status": "review", "segment_index": 0, "width": 96, "height": 64,
            "colab_url": "https://private.invalid", "prompt": "private title",
            "segments": [
                {"file": self.path.name, "prompt": "A cyclist enters.", "frames": 24,
                 "versions": [{"prompt": "a discarded take"}]},
                {"prompt": DRAFT, "frames": 192},
                {"prompt": "future action", "frames": 180},
            ],
        }
        transport = patch.object(rewriter, "_http_json")
        self.http = transport.start()
        self.addCleanup(transport.stop)
        self.http.return_value = {"candidates": [{"content": {"parts": [{"text": EDIT}]}}]}

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_final_cut_frames_only_and_no_unrelated_inputs_sent(self):
        # Only frame 23 is green. Blue is beyond the final cut and must never be sent.
        source = ("color=red:s=96x64:r=24:d=2,drawbox=color=lime:t=fill:enable='eq(n,23)',"
                  "drawbox=color=blue:t=fill:enable='gte(n,24)'")
        subprocess.run(["ffmpeg", "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", source,
                        "-c:v", "libx264", "-preset", "ultrafast", str(self.path)], check=True, timeout=10)
        saved = copy.deepcopy(self.job)
        result = direction.suggest_next(self.job, self.cfg)
        self.assertEqual(result, {"prompt": EDIT, "provider": "gemini"})
        self.assertEqual(self.job, saved)
        self.http.assert_called_once()
        payload = self.http.call_args.args[1]
        parts = payload["contents"][0]["parts"]
        context = json.loads(parts[0]["text"])
        self.assertEqual(context["preceding_prompt"], self.job["segments"][0]["prompt"])
        self.assertEqual(context["next_draft"], DRAFT)
        self.assertEqual(context["next_seconds"], 8)
        self.assertFalse(context["final_clip"])
        for private in ("private.invalid", "private title", "future action", "discarded take", "fake-secret",
                        str(self.path)):
            self.assertNotIn(private, json.dumps(payload))
        channels = []
        for frame in parts[1:]:
            data = frame["inline_data"]
            self.assertEqual(data["mime_type"], "image/jpeg")
            with Image.open(io.BytesIO(base64.b64decode(data["data"]))) as image:
                self.assertLessEqual(max(image.size), 32)
                pixel = image.getpixel((10, 10))
                channels.append(pixel.index(max(pixel)))
        self.assertEqual(channels, [0, 0, 1])

    def test_deepseek_vision_and_no_duplicated_alignment(self):
        self.rw["provider"] = "openai"
        self.job["segments"].pop()
        raw = "```text\n" + rewriter.continuation_prompt(EDIT, 2) + "\n```"
        self.http.return_value = {"choices": [{"message": {"content": raw}}]}
        with patch.object(direction, "_sample_cut", return_value=[Image.new("RGB", (4, 4))] * 3):
            result = direction.suggest_next(self.job, self.cfg)
        self.assertEqual(result, {"prompt": EDIT, "provider": "openai"})
        url, payload, headers = self.http.call_args.args
        self.assertEqual(url, "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(headers, {"Authorization": "Bearer fake-secret"})
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        parts = payload["messages"][-1]["content"]
        self.assertTrue(json.loads(parts[0]["text"])["final_clip"])
        self.assertEqual(len(parts), 4)
        for frame in parts[1:]:
            self.assertTrue(frame["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_local_compatible_provider_needs_no_token(self):
        self.rw["provider"] = "openai"
        self.rw["openai"].update(base_url="http://localhost:8080/v1", api_key="", model="local")
        self.http.return_value = {"choices": [{"message": {"content": EDIT}}]}
        with patch.object(direction, "_sample_cut", return_value=[Image.new("RGB", (4, 4))] * 3):
            self.assertEqual(direction.suggest_next(self.job, self.cfg)["prompt"], EDIT)
        self.assertNotIn("Authorization", self.http.call_args.args[2])

    def test_changed_provider_blocks_rewrite_before_reading_media(self):
        self.rw["provider"] = "openai"
        with patch.object(jobs, "load_config", return_value=self.cfg):
            for provider in ("openai", "gemini"):
                with self.assertRaisesRegex(ValueError, "服务已改变"):
                    jobs.run_rewrite(dict(expected_provider=provider, expected_url="https://old.invalid"))
        self.http.assert_not_called()

    def test_invalid_review_or_absent_credentials_never_sample_or_send(self):
        cases = [dict(self.job, status="done"), dict(self.job, segment_index=-1),
                 dict(self.job, segment_index=2), dict(self.job, segments=[])]
        for name in ("missing.mp4", "../take.mp4", str(self.path), "link.mp4", "data.json", None):
            test = copy.deepcopy(self.job)
            test["segments"][0]["file"] = name
            cases.append(test)
        (config.OUTPUTS_DIR / "link.mp4").symlink_to(self.path)
        with patch.object(direction, "_sample_cut") as sample:
            for test in cases:
                with self.assertRaises(ValueError):
                    direction.suggest_next(test, self.cfg)
            for provider in ("gemini", "openai"):
                self.rw["provider"] = provider
                self.rw[provider]["api_key"] = "  "
                with self.assertRaisesRegex(ValueError, "API Key"):
                    direction.suggest_next(self.job, self.cfg)
            sample.assert_not_called()
        self.http.assert_not_called()

    def test_invalid_replies_cannot_change_references_or_dialogue(self):
        for raw in ("", EDIT + " <Audio 4>", EDIT + " <video 9>", EDIT + " @图片1",
                    EDIT.replace("<Picture 1>", ""), EDIT.replace("<Subject 1>", "<Subject 2>"),
                    EDIT.replace("到了", "别来了"), EDIT.replace("summary:", "")):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                direction._validate(raw, DRAFT)
        with self.assertRaisesRegex(ValueError, "台词"):
            direction._validate("她说“再见”。", "她说“你好”。")

    def test_failure_messages_do_not_quote_private_provider_data(self):
        with patch.object(direction, "_sample_cut", return_value=[Image.new("RGB", (4, 4))]):
            self.http.side_effect = RuntimeError("LLM HTTP 401：Bearer fake-secret")
            with self.assertRaisesRegex(RuntimeError, "401") as caught:
                direction.suggest_next(self.job, self.cfg)
            self.assertNotIn("fake-secret", str(caught.exception))
            self.http.side_effect = RuntimeError(rewriter.BILLING_ERROR)
            with self.assertRaisesRegex(RuntimeError, "余额"):
                direction.suggest_next(self.job, self.cfg)


class TestRewriterCompatibility(unittest.TestCase):
    def test_402_message_no_retries_or_server_response_echo(self):
        error = urllib.error.HTTPError("https://test.invalid", 402, "Billing", {},
                                       io.BytesIO(b'{"error": "private key"}'))
        with patch("urllib.request.urlopen", side_effect=error) as send:
            with self.assertRaisesRegex(RuntimeError, "402.*余额") as caught:
                rewriter._http_json("https://test.invalid", {})
            send.assert_called_once()
            self.assertNotIn("private key", str(caught.exception))

    def test_only_official_flash_gets_thinking_flag(self):
        parts = [("text", "Hello")]
        with patch.object(rewriter, "_http_json", return_value={"choices": [{"message": {"content": "OK"}}]}) as http:
            for base, model in (("https://api.deepseek.com.invalid/v1", "deepseek-flash"),
                                ("https://other.invalid", "deepseek-flash"),
                                ("https://api.deepseek.com", "deepseek-v4-pro")):
                rewriter._call_openai({"base_url": base, "model": model}, {}, "", parts)
                self.assertNotIn("thinking", http.call_args.args[1])
            http.reset_mock()
            with self.assertRaisesRegex(ValueError, "deepseek-flash"):
                rewriter._call_openai({"base_url": base, "model": model}, {}, "", [("image", Image.new("RGB", (4, 4)))])
            http.assert_not_called()
