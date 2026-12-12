"""Only the chosen portrait and visible draft may reach the mocked model."""
import base64
import io
import json
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from h3_studio import config, jobs, portrait_prompts, rewriter
from tests.studio_test_case import StudioTestCase


class TestPortraitPrompts(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.cfg = config.load_config()
        self.rw = self.cfg["rewriter"]
        self.rw["gemini"]["api_key"] = "fake-key"
        self.rw["openai"].update(base_url="https://service.invalid/v1", api_key="fake-key")
        self.rw["image_side"] = 64
        transport = patch.object(rewriter, "_http_json")
        self.http = transport.start()
        self.addCleanup(transport.stop)
        data = io.BytesIO()
        im = Image.new("RGBA", (256, 128), (250, 0, 0, 0))
        im.paste("green", (128, 0, 256, 128))
        meta = PngImagePlugin.PngInfo()
        meta.add_text("Comment", "private metadata")
        im.save(data, format="PNG", pnginfo=meta)
        asset = jobs.add_asset_bytes("private-name.png", data.getvalue(),
                                     sd_recipe={"final_prompt": "private recipe"})
        self.asset = jobs.set_character_profile(asset["id"], "private alias", "private notes")
        self.path = config.LIBRARY_DIR / asset["file"]

    def _reply(self, text):
        if self.rw["provider"] == "gemini":
            self.http.return_value = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
        else:
            self.http.return_value = {"choices": [{"message": {"content": text}}]}

    def _request(self, kind, **fields):
        return portrait_prompts.generate(self.cfg, {"kind": kind, "asset_id": self.asset["id"], **fields})

    def test_profile_shares_only_selected_pixels_and_draft_without_saving(self):
        self._reply("  黑色短发，银色圆框眼镜  ")
        result = self._request("profile", text="保留眼镜", name="private input", path="/ignored",
                               images=[{"id": "unrelated"}])
        self.assertEqual(result, {"prompt": "黑色短发，银色圆框眼镜"})
        self.assertEqual(jobs.get_asset(self.asset["id"]), self.asset)
        self.http.assert_called_once()
        payload = self.http.call_args.args[1]
        text, pic = payload["contents"][0]["parts"]
        self.assertEqual(json.loads(text["text"]), {"text": "保留眼镜"})
        serialized = json.dumps(payload)
        for hidden in ("private", "unrelated", "ignored", self.asset["file"], str(self.path), "fake-key"):
            self.assertNotIn(hidden, serialized)
        self.assertEqual(pic["inline_data"]["mime_type"], "image/jpeg")
        data = base64.b64decode(pic["inline_data"]["data"])
        self.assertNotIn(b"private metadata", data)
        with Image.open(io.BytesIO(data)) as uploaded:
            self.assertEqual(uploaded.size, (64, 32))
            self.assertEqual(uploaded.mode, "RGB")
            self.assertGreater(min(uploaded.getpixel((4, 4))), 235)
            self.assertLess(uploaded.getpixel((58, 4))[0], 30)

    def test_appearance_and_caption_use_distinct_english_instructions(self):
        self.rw["provider"] = "openai"
        cases = [
            ("appearance", "short black hair, round glasses, green apron", "different view"),
            ("caption", "left side profile, green apron, in a flower shop", "trigger"),
        ]
        for kind, reply, instruction in cases:
            with self.subTest(kind=kind):
                self._reply(reply)
                result = self._request(kind, text="", trigger="ignored-token", name="ignored-name")
                self.assertEqual(result, {"prompt": reply})
                system, user = self.http.call_args.args[1]["messages"]
                self.assertIn(instruction, system["content"])
                self.assertIn("English", system["content"])
                text, pic = user["content"]
                self.assertEqual(json.loads(text["text"]), {"text": ""})
                self.assertTrue(pic["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(self.http.call_count, 2)

    def test_trigger_never_looks_up_a_picture_even_when_given_an_asset_id(self):
        with patch.object(jobs, "get_asset") as load:
            for hints in ({}, {"text": "lan_1", "name": "florist-v1"}):
                self._reply("xLan_08")
                self.assertEqual(self._request("trigger", **hints), {"prompt": "xLan_08"})
                parts = self.http.call_args.args[1]["contents"][0]["parts"]
                self.assertEqual(len(parts), 1)
                self.assertEqual(json.loads(parts[0]["text"]), {"text": "", "name": "", **hints})
            load.assert_not_called()

    def test_invalid_request_never_calls_a_model(self):
        for req in (None, {}, {"kind": []}, {"kind": "other"}, {"kind": "caption"},
                    {"kind": "profile", "asset_id": str(self.path)},
                    {"kind": "appearance", "asset_id": ["id"]},
                    {"kind": "trigger", "name": "x" * 49}, {"kind": "trigger", "text": "x" * 33},
                    {"kind": "trigger", "name": "a\x00b"}):
            with self.subTest(req=req), self.assertRaises(ValueError):
                portrait_prompts.generate(self.cfg, req)
        for kind, limit in (("profile", 300), ("caption", 300), ("appearance", 1000)):
            for text in (True, "x" * (limit + 1)):
                with self.assertRaises(ValueError):
                    self._request(kind, text=text)
        self.http.assert_not_called()

    def test_only_decodable_library_images_may_be_used(self):
        external = self.data_dir / "other.png"
        external.write_bytes(self.path.read_bytes())
        (config.LIBRARY_DIR / "link.png").symlink_to(external)
        for changes in ({"file": "link.png"}, {"file": "../other.png"}, {"file": "missing.png"},
                        {"kind": "video"}, {"file": str(external)}):
            config.save_json(config.ASSETS_PATH, [dict(self.asset, **changes)])
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self._request("appearance")
        config.save_json(config.ASSETS_PATH, [self.asset])
        self.path.write_bytes(b"invalid")
        with self.assertRaisesRegex(ValueError, "解码"):
            self._request("profile")
        frames = [Image.new("RGB", (8, 8), color) for color in ("blue", "red")]
        frames[0].save(self.path, format="PNG", save_all=True, append_images=frames[1:])
        with self.assertRaisesRegex(ValueError, "静态"):
            self._request("caption")
        self.http.assert_not_called()

    def test_replies_must_fit_the_actual_fields(self):
        bad = {
            "profile": ["", "眼镜\n另一行", "a" * 301, "＠图片2", "<Picture 3>", "名字\u200b"],
            "appearance": ["黑发", "blue眼睛", "Prompt: brown hair", "x" * 1001, '{"prompt": "abc"}',
                           "short hair, facing right"],
            "caption": ["   ", "sitting\nnext line", "a" * 301, "侧身", "123", "shirt, @image1",
                        "xlan01 person, wearing a scarf"],
            "trigger": ["x", "xy z", "x-a", "头发", "1bad", "x" * 33, "xlan person"],
        }
        for kind, values in bad.items():
            for reply in values:
                self._reply(reply)
                with self.subTest(kind=kind, reply=reply), self.assertRaises(ValueError):
                    self._request(kind)
        for kind, limit in (("profile", 300), ("appearance", 1000), ("caption", 300), ("trigger", 32)):
            self._reply("a" * limit)
            self.assertEqual(self._request(kind), {"prompt": "a" * limit})
