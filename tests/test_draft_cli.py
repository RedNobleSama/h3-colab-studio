"""Draft-only CLI paths using an isolated config and stubbed model transport."""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from PIL import Image

from h3_studio import cli, config, drafts, rewriter
from tests.studio_test_case import StudioTestCase


class TestDraftCLI(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.url = "https://model.invalid/v1"
        config.save_config({"rewriter": {
            "provider": "openai", "openai": {"base_url": self.url, "api_key": "fake-private-key"},
        }})
        for name, mock in (
            ("http", patch.object(rewriter, "_http_json")),
            ("network", patch("urllib.request.urlopen", side_effect=AssertionError("offline only"))),
            ("submit", patch.object(cli, "_submit")),
            ("rewrite", patch.object(cli, "run_rewrite", wraps=cli.run_rewrite)),
            ("generate", patch.object(drafts, "generate", wraps=drafts.generate)),
        ):
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def tearDown(self):
        self.submit.assert_not_called()
        self.network.assert_not_called()
        super().tearDown()

    def invoke(self, *flags, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["rewrite", *flags])
        self.assertEqual(status, expected, err.getvalue())
        if status:
            self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def reply(self, text):
        self.http.return_value = {"choices": [{"message": {"content": text}}]}

    def test_blank_prompt_requires_explicit_flag_before_import_or_rewrite(self):
        blank = self.data_dir / "empty.txt"
        blank.write_text(" \t\n", encoding="utf-8")
        with patch.object(cli, "add_asset_file") as add:
            for flags in ((), ("--prompt", "  "), ("--prompt-file", str(blank)),
                          ("--mode", "image", "--engine", "sdxl", "--with-negative"),
                          ("--mode", "image", "--engine", "sd15", "--with-negative", "--prompt", "@图片1"),
                          ("--mode", "image", "--engine", "sdxl", "--with-negative", "--prompt", "ignore",
                           "--prompt-file", str(blank))):
                with self.subTest(flags=flags):
                    msg = self.invoke(*flags, "--image", "unused.png", expected=1)
                    self.assertIn("--from-scratch", msg)
            add.assert_not_called()
        self.rewrite.assert_not_called()
        self.generate.assert_not_called()
        self.http.assert_not_called()

    def test_empty_sd_rewrite_goes_through_existing_backend_once(self):
        self.reply("a canoe at sunset")
        output = self.invoke("--mode", "image", "--engine", "sd15", "--from-scratch")
        self.assertEqual(output, "a canoe at sunset\n")
        self.rewrite.assert_called_once()
        request = self.rewrite.call_args.args[0]
        self.assertEqual(request["prompt"], "")
        self.assertIs(request["from_scratch"], True)
        self.assertIs(request["consent"], True)
        self.generate.assert_not_called()
        self.http.assert_called_once()
        self.assertIn("original still image", self.http.call_args.args[1]["messages"][-1]["content"][0]["text"])

    def test_segmented_from_scratch_keeps_string_array_output(self):
        self.rewrite.return_value = {"segments": [{"prompt": "登船"}, {"prompt": "抵达"}]}
        output = self.invoke("--from-scratch", "--mode", "text", "--segmented", "--seconds", "20")
        self.assertEqual(json.loads(output), ["登船", "抵达"])
        request = self.rewrite.call_args.args[0]
        self.assertTrue(request["segmented"] and request["from_scratch"] and request["consent"])
        self.assertEqual(request["seconds"], 20)
        self.generate.assert_not_called()

    def test_pair_is_one_provider_request_and_only_two_json_fields(self):
        self.reply(json.dumps({"positive": "a canoe", "negative": "blur, watermark"}))
        prompt = self.data_dir / "idea.txt"
        prompt.write_text("一叶扁舟", encoding="utf-8")
        output = self.invoke("--mode", "image", "--engine", "sdxl", "--with-negative",
                             "--prompt-file", str(prompt))
        self.assertEqual(json.loads(output), {"prompt": "a canoe", "negative_prompt": "blur, watermark"})
        self.rewrite.assert_not_called()
        self.generate.assert_called_once()
        request = self.generate.call_args.args[0]
        self.assertEqual(request["prompt"], "一叶扁舟")
        self.assertEqual(request["kind"], "pair")
        self.assertIs(request["consent"], True)
        self.assertEqual(request["expected_provider"], "openai")
        self.assertEqual(request["expected_url"], self.url)
        self.assertNotIn("fake-private-key", json.dumps(request))
        self.http.assert_called_once()

    def test_pair_from_scratch_uses_optional_sd_image_without_extra_rewrite(self):
        image = self.data_dir / "reference.png"
        Image.new("RGB", (16, 12), "green").save(image)
        self.reply('{"positive":"green hills","negative":"low contrast"}')
        output = self.invoke("--mode", "image", "--engine", "sd15", "--image", str(image),
                             "--with-negative", "--from-scratch")
        self.assertEqual(json.loads(output), {"prompt": "green hills", "negative_prompt": "low contrast"})
        self.rewrite.assert_not_called()
        self.generate.assert_called_once()
        self.http.assert_called_once()
        content = self.http.call_args.args[1]["messages"][-1]["content"]
        self.assertEqual([part["type"] for part in content], ["text", "image_url"])

    def test_pair_rejects_non_sd_and_incompatible_media_before_import(self):
        with patch.object(cli, "add_asset_file") as add:
            for options in ((), ("--mode", "image"), ("--mode", "image", "--engine", "h3_image"),
                            ("--mode", "text", "--engine", "sdxl"),
                            ("--mode", "image", "--engine", "sdxl", "--segmented"),
                            ("--mode", "image", "--engine", "sd15", "--audio", "a.wav")):
                with self.subTest(options=options):
                    self.invoke(*options, "--image", "unused.png", "--prompt", "帆船", "--with-negative", expected=1)
            add.assert_not_called()
        self.rewrite.assert_not_called()
        self.generate.assert_not_called()
        self.http.assert_not_called()

    def test_bad_pair_reply_is_not_printed_or_retried(self):
        self.reply('{"positive":"a boat"}')
        self.invoke("--mode", "image", "--engine", "sdxl", "--prompt", "帆船", "--with-negative", expected=1)
        self.rewrite.assert_not_called()
        self.http.assert_called_once()
