"""Exercise SD prompt routing and both providers with local fixtures only."""
from __future__ import annotations

import base64
import io
from unittest.mock import patch

from PIL import Image

from h3_studio import config, jobs, rewriter
from tests.studio_test_case import StudioTestCase


class TestSDRewriter(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = config.load_config()
        self.rw = self.cfg["rewriter"]
        self.rw["gemini"]["api_key"] = "stub"
        self.rw["openai"]["base_url"] = "https://example.invalid/v1"
        self.rw["image_side"] = 80
        self.path = self.data_dir / "source.png"
        Image.new("RGBA", (320, 180), "blue").save(self.path)
        self.refs = [{"local_path": str(self.path)}]
        for name, target in (("http", patch.object(rewriter, "_http_json")),
                             ("config", patch.object(jobs, "load_config", return_value=self.cfg))):
            setattr(self, name, target.start())
            self.addCleanup(target.stop)

    def test_sd15_text_to_image_uses_gemini_and_keeps_only_positive_tags(self):
        text = "**Positive Prompt:** a sailboat, sunset,\n soft light\n**Negative prompt:** blurred"
        self.http.return_value = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
        result = jobs.run_rewrite({"mode": "image", "engine": "sd15", "prompt": "日落下的帆船"})
        self.assertEqual(set(result), {"prompt", "seconds_used", "task", "provider"})
        self.assertEqual(result["task"], "T2I")
        self.assertEqual(result["provider"], "gemini")
        self.assertEqual(result["prompt"], "a sailboat, sunset, soft light")
        request = self.http.call_args.args[1]
        system = request["system_instruction"]["parts"][0]["text"]
        self.assertIn("Stable Diffusion 1.5", system)
        self.assertIn("CLIP", system)
        self.assertEqual(request["contents"][0]["parts"], [{"text": "日落下的帆船"}])

    def test_sdxl_image_to_image_sends_one_resized_jpeg_and_removes_placeholders(self):
        self.rw["provider"] = "openai"
        text = '```json\n{"positive_prompt":"<Picture 1>, a snowy forest", "negative_prompt":"fog"}\n```'
        self.http.return_value = {"choices": [{"message": {"content": text}}]}
        asset = jobs.add_asset_file(self.path)
        result = jobs.run_rewrite({"mode": "image", "engine": "sdxl", "prompt": "@图片1 改成雪景",
                                   "tray": [{"id": asset["id"]}], "negative_prompt": "rain"})
        self.assertEqual(result["task"], "I2I")
        self.assertEqual(result["provider"], "openai")
        self.assertEqual(result["prompt"], "a snowy forest")
        url, payload, _headers = self.http.call_args.args
        self.assertEqual(url, "https://example.invalid/v1/chat/completions")
        system, user = payload["messages"]
        self.assertIn("Stable Diffusion XL", system["content"])
        text_part, image_part = user["content"]
        self.assertEqual(text_part["text"], "改成雪景")
        header, data = image_part["image_url"]["url"].split(",", 1)
        self.assertEqual(header, "data:image/jpeg;base64")
        with Image.open(io.BytesIO(base64.b64decode(data))) as image:
            self.assertEqual(image.size, (80, 45))
            self.assertEqual(image.mode, "RGB")

    def test_main_reference_removal_preserves_regular_text_and_weights(self):
        for marker in ("@圖片1", "@图片1", "@image 1", "<Picture 1>", "<image 1>"):
            with self.subTest(marker=marker):
                text = f"soft light, {marker}, (blue:1.15)"
                self.assertEqual(rewriter.strip_sd_references(text), "soft light, (blue:1.15)")
        original = 'a sign with "Picture 1",  (red:1.2)'
        self.assertEqual(rewriter.strip_sd_references(original), original)

    def test_bad_input_rejected_locally(self):
        for prompt, refs, engine in (("tag", self.refs * 2, "sdxl"), ("tag", [], "h3_image"),
                                     ("<Picture 1>", self.refs, "sd15"),
                                     ("tag", [{"local_path": str(self.data_dir / "missing")}], "sd15")):
            with self.subTest(prompt=prompt, refs=refs, engine=engine), self.assertRaises(ValueError):
                rewriter.rewrite_sd_prompt(self.cfg, prompt, refs, engine)
        self.http.assert_not_called()

    def test_empty_or_malformed_positive_prompt_is_not_used(self):
        for text in ("", "风景", "<Picture 1>", "Negative Prompt: blur", '{"prompt":', '{"positive_prompt":4}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.http.return_value = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
                rewriter.rewrite_sd_prompt(self.cfg, "下雪", [], "sdxl")

    def test_h3_image_preserves_numbered_picture_edits(self):
        self.rw["provider"] = "openai"
        text = '{"expanded_caption":"Make <Picture 1> warmer."}'
        self.http.return_value = {"choices": [{"message": {"content": text}}]}
        result = rewriter.rewrite_image_prompt(self.cfg, "<Picture 1> 暖色", self.refs)
        self.assertEqual(result["task"], "Edit")
        self.assertEqual(result["prompt"], "Make <Picture 1> warmer.")
        parts = self.http.call_args.args[1]["messages"][-1]["content"]
        self.assertEqual(parts[1]["text"], "<Picture 1>:")
