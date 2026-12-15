"""Offline prompt generation, including input scope, structured output and HTTP integration."""
import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from PIL import Image

from h3_studio import config, drafts, jobs, rewriter, server
from tests.studio_test_case import StudioTestCase


class TestDrafts(StudioTestCase):
    def setUp(self):
        super().setUp()
        config.save_config({"rewriter": {"gemini": {"api_key": "test-only"}}})
        self.base = dict(consent=True, expected_provider="gemini", mode="text")
        transport = patch.object(rewriter, "_http_json")
        self.http = transport.start()
        self.addCleanup(transport.stop)

    def answer(self, value):
        self.http.return_value = {"candidates": [{"content": {"parts": [{"text": value}]}}]}

    def write(self, kind, **kwargs):
        return drafts.generate(dict(self.base, kind=kind, **kwargs))

    def test_only_active_provider_and_explicit_consent(self):
        for patch_req in ({"consent": None}, {"consent": 1}, {"expected_provider": "openai"},
                          {"expected_model": "previous-model"}):
            with self.assertRaises(ValueError):
                self.write("description", **patch_req)
        with self.assertRaisesRegex(ValueError, "服务已改变"):
            jobs.run_rewrite(dict(self.base, expected_model="old", from_scratch=True))
        config.save_config({"rewriter": {"provider": "openai", "openai": {"base_url": "http://localhost:1234"}}})
        with self.assertRaisesRegex(ValueError, "服务已改变"):
            self.write("description", expected_provider="openai", expected_url="http://localhost:4321")
        self.http.assert_not_called()
        self.http.return_value = {"choices": [{"message": {"content": "日出时分，渔船靠岸。"}}]}
        self.assertIn("渔船", self.write("description", expected_provider="openai",
                                      expected_url="http://localhost:1234")["prompt"])
        self.assertNotIn("Authorization", self.http.call_args.args[2])

    def test_write_long_story_without_an_idea(self):
        lines = ["她进门。", "她坐下。", "她打开书。"]
        self.answer(json.dumps({"lines": lines}))
        out = self.write("description", segmented=True, seconds=30, colab_url="private.invalid",
                         final_prompt="private final", negative_prompt="private negative", project_name="private title")
        self.assertEqual(out["prompt"].splitlines(), lines)
        payload = self.http.call_args.args[1]
        self.assertNotIn("private", str(payload))
        self.assertEqual(json.loads(payload["contents"][0]["parts"][0]["text"])["shot_seconds"], [10, 10, 10])

    def test_media_and_text_use_separately_confirmed_services(self):
        cfg = config.save_config({"rewriter": {
            "provider": "openai", "vision_provider": "gemini", "vision_model": "visual-test",
            "openai": {"model": "writing", "base_url": "https://test.invalid/v1", "api_key": "text-only"}}})
        photo = self.data_dir / "still.png"
        Image.new("RGB", (64, 48), "green").save(photo)
        asset = jobs.add_asset_file(photo)
        visual = dict(mode="ref", tray=[{"id": asset["id"]}], prompt="打开窗户", expected_model="visual-test")
        self.answer("走到窗边。")
        self.write("description", **visual)
        url, data, headers = self.http.call_args.args
        self.assertIn("/visual-test:", url)
        self.assertNotIn("text-only", str(headers))
        self.assertIn("inline_data", str(data))
        self.http.reset_mock()
        consent = dict(expected_provider="openai", expected_model="writing", expected_url="https://test.invalid/v1")
        with self.assertRaisesRegex(ValueError, "服务已改变"):
            self.write("description", **{**visual, **consent})
        self.http.assert_not_called()
        self.http.return_value = {"choices": [{"message": {"content": "走到窗边。"}}]}
        self.write("description", **consent)
        self.assertEqual(self.http.call_args.args[1]["model"], "writing")
        self.assertNotIn("image_url", str(self.http.call_args.args))
        self.assertEqual(cfg["rewriter"]["provider"], "openai")
        with patch.object(jobs, "list_assets", return_value=[{"id": "voice", "kind": "audio"}]):
            self.assertIs(jobs.prompt_config(cfg, dict(mode="ref", tray=["voice"])), cfg)
        for kind in ("retake", "trigger", "negative"):
            self.assertIs(jobs.prompt_config(cfg, dict(kind=kind), draft=True), cfg)

    def test_images_from_library_and_preserved_mentions(self):
        photo = self.data_dir / "portrait.png"
        Image.new("RGB", (64, 48), "green").save(photo)
        asset = jobs.add_asset_file(photo)
        self.answer("@图片1 中的人走到窗边。")
        req = dict(mode="ref", tray=[asset["id"]], prompt="@图片1")
        self.write("description", **req)
        parts = self.http.call_args.args[1]["contents"][0]["parts"]
        self.assertEqual(sum("inline_data" in part for part in parts), 1)
        self.assertNotIn("portrait.png", str(parts))
        for answer in ("@图片2 奔跑", "他在奔跑", "<Picture 1> stops"):
            self.answer(answer)
            with self.assertRaises(ValueError):
                self.write("description", **req)
        self.answer("风吹过麦田。")
        self.write("description", mode="frames", first_id=asset["id"], last_id=asset["id"])
        parts = self.http.call_args.args[1]["contents"][0]["parts"]
        self.assertEqual(sum("inline_data" in part for part in parts), 2)
        self.assertIn("FL2VA", parts[0]["text"])

    def test_batch_is_independent_and_validated(self):
        self.answer('```json\n{"lines":["Scene A","Scene B"]}\n```')
        self.assertEqual(self.write("batch", count=2)["prompt"], "Scene A\nScene B")
        for value in (["a"], ["a", "a"], ["a", ""], ["a", "b\nc"], ["a", 1], ["a", "@图片1"]):
            self.answer(json.dumps({"lines": value}))
            with self.assertRaises(ValueError):
                self.write("batch", count=2)
        self.http.reset_mock()
        for count in [True, 1, 9, "3"]:
            with self.assertRaises(ValueError):
                self.write("batch", count=count)
        self.http.assert_not_called()

    def test_keyframed_shot_uses_rendered_slots_and_unnumbered_endpoint(self):
        assets = {}
        for key, color in (("first_id", "red"), ("last_id", "blue")):
            path = self.data_dir / (key + ".png")
            Image.new("RGB", (32, 32), color).save(path)
            assets[key] = jobs.add_asset_file(path)["id"]
        req = dict(mode="frames", seconds=30, segmented=True, **assets)
        with self.assertRaisesRegex(ValueError, "不存在的素材"):
            self.write("segment", index=0, text="Open with <Picture 2>.", **req)
        self.http.assert_not_called()
        for i in range(3):
            with self.subTest(index=i):
                line = "Match <Picture 2>." if i else "Match <Picture 1>."
                self.answer(line)
                self.write("segment", index=i, text=line, **req)
                payload = self.http.call_args.args[1]
                parts = payload["contents"][0]["parts"]
                instructions = payload["system_instruction"]["parts"][0]["text"]
                self.assertIn("actual preceding cut", instructions)
                self.assertNotIn("picture 2 ends it", instructions)
                shot = json.loads(parts[0]["text"].splitlines()[0])
                self.assertEqual(shot["task"], "Ref2VA" if i else "I2VA")
                self.assertEqual(shot["first_frame"], None if i else "<Picture 1>")
                self.assertEqual(shot["continuation_frame"], "<Picture 2>" if i else None)
                self.assertEqual(shot["last_frame"], "ending image" if i == 2 else None)
                self.assertIn("reference image 1: <Picture 1>", parts[0]["text"])
                self.assertIn("unnumbered", parts[2]["text"])
                self.assertEqual(sum("inline_data" in part for part in parts), 2)
        self.answer("Move towards the ending.")
        for key in assets:
            self.write("segment", index=2, **dict(req, **{key: None}))
            parts = self.http.call_args.args[1]["contents"][0]["parts"]
            shot = json.loads(parts[0]["text"].splitlines()[0])
            self.assertEqual(shot["last_frame"], "<Picture 1>" if key == "first_id" else None)
            self.assertEqual(shot["continuation_frame"], "<Picture 2>")
            self.assertEqual(sum("inline_data" in part for part in parts), 1)
        self.answer("从桥的一端走向另一端。")
        self.write("shared", **req)
        parts = self.http.call_args.args[1]["contents"][0]["parts"]
        schedule = json.loads(parts[0]["text"].splitlines()[0])["schedule"]
        self.assertEqual([s["last_frame"] for s in schedule], [None, None, "ending image"])
        self.assertIn("unnumbered", parts[2]["text"])

    def test_sd_description_can_be_used_as_a_positive_prompt(self):
        photo = self.data_dir / "flower.png"
        Image.new("RGB", (64, 48), "green").save(photo)
        asset = jobs.add_asset_file(photo)
        for engine in ("sdxl", "sd15"):
            self.answer("Positive prompt: florist in a green apron, soft daylight")
            out = self.write("description", mode="image", engine=engine, tray=[asset["id"]],
                             prompt="把@图片1 中的围裙改成绿色", negative_prompt="private negative")
            self.assertEqual(out["prompt"], "florist in a green apron, soft daylight")
            payload = self.http.call_args.args[1]
            self.assertIn("English", payload["system_instruction"]["parts"][0]["text"])
            self.assertNotIn("private negative", str(payload))
            self.assertEqual(sum("inline_data" in p for p in payload["contents"][0]["parts"]), 1)
        self.answer("绿色围裙")
        with self.assertRaisesRegex(ValueError, "英文正向"):
            self.write("description", mode="image", engine="sd15")

    def test_plain_character_draft_does_not_request_h3_section_headers(self):
        photo = self.data_dir / "hero.png"
        Image.new("RGB", (32, 32), "red").save(photo)
        asset = jobs.add_asset_file(photo)
        jobs.set_character_profile(asset["id"], "private alias", "蓝色镜框")
        self.answer("她走到窗边。")
        self.write("description", mode="ref", character_id=asset["id"])
        text = self.http.call_args.args[1]["contents"][0]["parts"][0]["text"]
        self.assertIn("蓝色镜框", text)
        self.assertNotIn("private alias", text)
        self.assertNotIn("subject_definitions", text)

    def test_pair_and_text_only_negative(self):
        self.answer('{"positive":"cinematic forest","negative":"blur, watermark"}')
        pair = self.write("pair", mode="image", engine="sdxl")
        self.assertEqual(pair, {"prompt":"cinematic forest", "negative_prompt":"blur, watermark"})
        self.http.assert_called_once()
        self.write("pair", mode="image", engine="sdxl", final_prompt="evening forest")
        self.assertIn("evening forest", self.http.call_args.args[1]["contents"][0]["parts"][0]["text"])
        self.answer("Negative prompt: blur, bad lighting")
        out = self.write("negative", mode="image", engine="sd15", tray=["missing"], final_prompt="misty morning")
        self.assertEqual(out["prompt"], "blur, bad lighting")
        parts = self.http.call_args.args[1]["contents"][0]["parts"]
        self.assertEqual(len(parts), 1)
        self.assertIn("misty morning", parts[0]["text"])
        for raw in ('{"positive":"ok"}', '{"positive":"ok","negative":"@图片2"}', "not structured"):
            self.answer(raw)
            with self.assertRaises(ValueError):
                self.write("pair", mode="image", engine="sdxl")

    def test_only_neighboring_shots_and_shared_prompt(self):
        self.answer("她端起茶壶，倒了一杯茶。")
        self.write("segment", seconds=30, segmented=True, index=1, previous="开门", following="喝茶",
                   segment_prompts=["private first", "private second"], text="")
        parts = self.http.call_args.args[1]["contents"][0]["parts"]
        context = json.loads(parts[0]["text"])
        self.assertEqual((context["shot"], context["total"], context["shot_seconds"]), (2, 3, 10))
        self.assertEqual((context["previous"], context["following"]), ("开门", "喝茶"))
        self.assertNotIn("private", str(parts))
        self.write("shared", segmented=True, seconds=30)
        self.answer("她正在喝茶。")
        with self.assertRaisesRegex(ValueError, "台词"):
            self.write("segment", seconds=30, segmented=True, index=1, text="她说「请喝茶」。")
        with self.assertRaises(ValueError):
            self.write("segment", seconds=30, segmented=True, index=3)

    def test_retake_is_text_only_and_preserves_labels(self):
        self.answer("Follow <Picture 1> into the garden.")
        self.write("retake", original="Follow <Picture 1>.", text="", seconds=8, file="../private")
        self.assertNotIn("private", str(self.http.call_args.args[1]))
        self.answer("Follow <Picture 2> down the road.")
        with self.assertRaisesRegex(ValueError, "编号"):
            self.write("retake", original="Follow <Picture 1>.", text="", seconds=8)

    def test_retake_text_context_excludes_files_and_does_not_expand_allowed_labels(self):
        self.answer("Follow <Picture 1> and stop by the gate.")
        extras = dict(original="Follow <Picture 1>.", seconds=5, previous="Arrive.",
                      following="Meet <Picture 2>.", segments=["private"], file="private.mp4")
        self.write("retake", **extras)
        parts = self.http.call_args.args[1]["contents"][0]["parts"]
        self.assertEqual(len(parts), 1)
        self.assertEqual(set(parts[0]), {"text"})
        data = json.loads(parts[0]["text"])
        self.assertEqual((data["previous"], data["following"]), ("Arrive.", "Meet <Picture 2>."))
        self.assertNotIn("private", str(data))
        self.answer("Follow <Picture 1> to meet <Picture 2>.")
        with self.assertRaisesRegex(ValueError, "编号"):
            self.write("retake", **extras)
        with self.assertRaises(ValueError):
            self.write("retake", **dict(extras, previous={"file": "private.mp4"}))
        self.assertEqual(self.http.call_count, 2)

    def test_empty_final_rewrite_requires_opt_in_and_no_second_call(self):
        self.answer("soft portrait in daylight")
        with self.assertRaises(ValueError):
            jobs.run_rewrite(dict(mode="image", engine="sdxl", from_scratch=True))
        self.http.assert_not_called()
        for engine in ("h3_image", "sdxl", "sd15"):
            req = dict(self.base, mode="image", engine=engine, prompt="", from_scratch=True)
            self.assertEqual(jobs.run_rewrite(req)["prompt"], "soft portrait in daylight")
        self.answer("At sunrise a rider crosses a bridge.")
        self.assertIn("rider", jobs.run_rewrite(dict(self.base, from_scratch=True))["prompt"])
        result = {"segments": [{key: "opening" for key in rewriter.BASE_SECTIONS},
                               {key: "ending" for key in rewriter.REF_SECTIONS}]}
        self.answer(json.dumps(result))
        out = jobs.run_rewrite(dict(self.base, segmented=True, seconds=20, from_scratch=True))
        self.assertEqual(len(out["segments"]), 2)
        self.assertEqual(self.http.call_count, 5)

    def test_draft_http_service_does_not_create_jobs(self):
        self.answer("林间小路，阳光透过树叶。")
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as worker:
            thread = threading.Thread(target=worker.serve_forever, daemon=True)
            thread.start()
            conn = HTTPConnection("127.0.0.1", worker.server_port, timeout=4)
            try:
                conn.request("POST", "/api/prompt-draft", json.dumps(dict(self.base, kind="description")))
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn("林间小路", json.load(response)["prompt"])
            finally:
                conn.close()
                worker.shutdown()
                thread.join(3)
        self.assertEqual(jobs.list_jobs(), [])
        self.http.assert_called_once()
