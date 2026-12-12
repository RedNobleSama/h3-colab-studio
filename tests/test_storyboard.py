"""Offline checks for shot planning, reference order and provider response validation."""
from __future__ import annotations

import json
import math
from unittest.mock import patch

from PIL import Image

from h3_studio import config, rewriter
from h3_studio.storyboard import plan_frames, rewrite_storyboard
from tests.studio_test_case import StudioTestCase


BASE = {
    "integrated_multimodal_description": "[Shot 1] At dawn the cyclist says <d>[Chinese] 早上好！</d>",
    "overall_soundscape": "The bicycle rattles over cobbles.",
    "non_diegetic_music": "N/A",
}
REF = {
    "subject_definitions": "<Subject 1> is the cyclist from <Picture 1>.",
    "summary": "The cyclist nears the bridge.",
    "retention_analysis": "Keep the red raincoat and the green bicycle.",
    "detailed_description": "[Shot 1] The camera tracks the cyclist over the bridge.",
    "overall_soundscape": "Wheels continue rattling on cobbles.",
    "non_diegetic_music": "N/A",
}


class TestStoryboard(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = config.load_config()
        self.cfg["rewriter"]["image_side"] = 32
        self.cfg["rewriter"]["openai"]["base_url"] = "https://test.invalid/v1"
        self.cfg["rewriter"]["gemini"]["api_key"] = "fake"
        transport = patch.object(rewriter, "_http_json")
        self.http = transport.start()
        self.addCleanup(transport.stop)

    def test_frame_budget_matches_entire_supported_range(self):
        for total in range(15 * config.FPS + 1, 150 * config.FPS + 1):
            frame_counts = plan_frames(total / config.FPS)
            self.assertEqual(len(frame_counts), math.ceil(total / (14 * config.FPS)))
            self.assertEqual(sum(frame_counts), total)
            self.assertLessEqual(max(frame_counts) - min(frame_counts), 1)
            self.assertLessEqual(max(frame_counts), 14 * config.FPS)
        self.assertEqual(plan_frames(28.01), [336, 336])
        self.assertEqual(plan_frames(28.03), [225, 224, 224])
        self.assertEqual(plan_frames(150), [328] * 3 + [327] * 8)
        for duration in (0, 15, 150.01, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                plan_frames(duration)

    def test_gemini_text_clip_then_continuations_with_local_frame_timings(self):
        raw = json.dumps({"segments": [BASE, REF, REF]}, ensure_ascii=False)
        self.http.return_value = {"candidates": [{"content": {"parts": [{"text": f"```json\n{raw}\n```"}]}}]}
        result = rewrite_storyboard(self.cfg, "骑车过桥", {}, "T2VA", 28.03)
        self.http.assert_called_once()
        self.assertEqual(result["provider"], "gemini")
        self.assertEqual(result["task"], "T2VA")
        self.assertNotIn("prompt", result)
        segments = result["segments"]
        self.assertEqual([s["seconds"] * config.FPS for s in segments], [225, 224, 224])
        self.assertTrue(segments[0]["prompt"].startswith("integrated_multimodal_description:"))
        self.assertIn("<d>[Chinese] 早上好！</d>", segments[0]["prompt"])
        self.assertTrue(segments[1]["prompt"].startswith("subject_definitions:"))
        text = self.http.call_args.args[1]["contents"][0]["parts"][0]["text"]
        self.assertEqual(text.count('"task": "T2VA"'), 1)
        self.assertEqual(text.count('"task": "Ref2VA"'), 2)
        self.assertEqual(text.count('"continuation_frame": "<Picture 1>"'), 2)

    def test_openai_keeps_media_labels_and_reuses_the_last_picture_slot(self):
        self.cfg["rewriter"]["provider"] = "openai"
        image = self.data_dir / "ref.png"
        Image.new("RGB", (8, 16)).save(image)
        video = self.data_dir / "clip.mp4"
        video.touch()
        chosen = {
            "image": [{"local_path": str(image)}, {"local_path": str(image)}],
            "video": [{"local_path": str(video)}],
            "audio": [{"local_path": str(self.data_dir / "unread.wav")}],
        }
        ref = dict(REF, retention_analysis="Keep <Picture 1>, motion from <Video 1>, and voice from <Audio 1>.")
        raw = json.dumps({"segments": [ref, ref]})
        self.http.return_value = {"choices": [{"message": {"content": raw}}]}
        samples = (3.0, [(1.5, Image.new("RGB", (12, 9)))])
        with patch.object(rewriter, "extract_sparse_frames", return_value=samples) as extract:
            story = rewrite_storyboard(self.cfg, "Continue from here", chosen, "Ref2VA", 20, {"id": "src"})
            extract.assert_called_once_with(video, 8)
        self.assertEqual(story["provider"], "openai")
        self.assertEqual(story["segments"][1]["seconds"], 10)
        self.assertIn(ref["retention_analysis"], story["segments"][1]["prompt"])
        self.http.assert_called_once()
        url, payload, _ = self.http.call_args.args
        self.assertEqual(url, "https://test.invalid/v1/chat/completions")
        content = payload["messages"][-1]["content"]
        self.assertEqual(sum(p["type"] == "image_url" for p in content), 3)
        text = "".join(p["text"] for p in content if p["type"] == "text")
        self.assertEqual(text.count('"continuation_frame": "<Picture 2>"'), 2)
        self.assertIn("<Video 1> frame near 1.50s", text)
        self.assertIn("reference audio 1: <Audio 1>", text)
        self.assertNotIn(str(self.data_dir), text)

    def test_invalid_inputs_do_not_call_the_model(self):
        cases = [
            ("", {}, "T2VA", 20, None),
            ("demo", {}, "FL2VA", 20, None),
            ("demo", {}, "Ref2VA", 12, None),
            ("demo", {"image": [{}] * 9}, "Ref2VA", 20, None),
            ("demo", {}, "Ref2VA", 20, {"id": "src"}),
        ]
        for args in cases:
            with self.assertRaises(ValueError):
                rewrite_storyboard(self.cfg, *args)
        self.http.assert_not_called()

    def test_single_clip_rewrite_still_sends_one_image_and_returns_a_prompt(self):
        image = self.data_dir / "image.png"
        Image.new("RGB", (12, 8)).save(image)
        chosen = {"image": [{"local_path": str(image)}]}
        text = "A cyclist from <Picture 1> crosses the bridge."
        self.http.return_value = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
        with patch.object(rewriter, "get_guide_text", return_value="reference guide"):
            result = rewriter.rewrite_video_prompt(self.cfg, "<Picture 1> 骑车过桥", chosen, "Ref2VA", 10)
        self.assertEqual(result["prompt"], text)
        self.assertNotIn("segments", result)
        parts = self.http.call_args.args[1]["contents"][0]["parts"]
        self.assertEqual(len(parts), 2)
        self.assertIn("reference image 1: <Picture 1>", parts[0]["text"])
        self.assertEqual(parts[1]["inline_data"]["mime_type"], "image/jpeg")

    def test_malformed_model_outputs_do_not_produce_partial_storyboards(self):
        cases = [
            ("truncated", "JSON"),
            ("[]", "segments"),
            (json.dumps({"segments": [BASE]}), "需要 2 段"),
            (json.dumps({"segments": [BASE, BASE]}), "第 2 段"),
            (json.dumps({"segments": [BASE, dict(REF, seconds=500)]}), "第 2 段"),
            (json.dumps({"segments": [BASE, dict(REF, summary=" ")]}), "summary"),
            (json.dumps({"segments": [BASE, dict(REF, summary=123)]}), "summary"),
            (json.dumps({"segments": [BASE, dict(REF, summary="See <Picture 2>.")]}), "不存在"),
        ]
        for raw, msg in cases:
            self.http.return_value = {"candidates": [{"content": {"parts": [{"text": raw}]}}]}
            with self.subTest(msg=msg), self.assertRaisesRegex(ValueError, msg):
                rewrite_storyboard(self.cfg, "demo", {}, "T2VA", 20)
