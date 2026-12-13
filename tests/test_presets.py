"""Reference shortcuts resolve through the same local asset rules as video prompts."""
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from PIL import Image

from h3_studio import config, jobs, presets, reference_check
from tests.studio_test_case import StudioTestCase


class TestPostPresets(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.settings = dict(canvas="portrait", fit="cover", sharpen=True, interpolate=False,
                             original_volume=0, music_volume=35, voice_volume=150)
        self.body = dict(name="竖屏", selection=self.settings)

    def test_cross_project_post_preset_is_independent_of_media_and_revisioned(self):
        with patch.object(jobs, "list_assets", side_effect=AssertionError):
            row = presets.save("post", self.body)
            self.assertEqual(presets.list_presets("post"), [row])
            request = {key: row[key] for key in ("id", "revision", "stamp")}
            self.assertEqual(presets.resolve("post", request), {"selection": self.settings})
            with self.assertRaisesRegex(ValueError, "变化"):
                presets.resolve("post", dict(request, stamp="stale"))
            updated = presets.save("post", dict(self.body, id=row["id"], revision=1, name="竖屏裁切"))
            with self.assertRaisesRegex(ValueError, "已修改"):
                presets.resolve("post", request)
            with self.assertRaisesRegex(ValueError, "已修改"):
                presets.delete("post", row["id"], 1)
            presets.delete("post", updated["id"], 2)
            self.assertFalse(presets.list_presets("post"))
        self.assertFalse((config.DATA_DIR / "cast_presets.json").exists())
        self.assertFalse(config.JOBS_PATH.exists())

    def test_do_not_store_captions_track_ids_burn_or_unchecked_settings(self):
        for delta in [dict(srt="a"), dict(voice_id="a"), dict(music_id="b"), dict(burn=True),
                      dict(voice_volume=True), dict(original_volume=201), dict(sharpen=1), dict(fit="bad")]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                presets.save("post", dict(self.body, selection=dict(self.settings, **delta)))
        self.assertFalse(presets.list_presets("post"))


class TestCastPresets(StudioTestCase):
    def setUp(self):
        super().setUp()
        assets = []
        for name in ["lead", "friend", "view", "store", *[f"i{i}" for i in range(10)]]:
            path = config.LIBRARY_DIR / (name + ".png")
            Image.new("RGB", (40, 40), "red").save(path)
            assets.append(dict(id=name, file=path.name, name=path.name, kind="image"))
        for name, kind, ext in (("voice", "audio", ".wav"), ("clip", "video", ".mp4")):
            path = config.LIBRARY_DIR / (name + ext)
            path.write_bytes(b"no decoding allowed")
            assets.append(dict(id=name, file=path.name, name=path.name, kind=kind))
        config.save_json(config.ASSETS_PATH, assets)
        jobs.set_character_profile("lead", "旅人", "蓝外套", views={"left": "view"}, voice_id="voice")
        jobs.set_character_profile("friend", "店员")
        jobs.set_scene("store", "花店")
        self.combo = dict(character_id="lead", co_star_ids=["friend"], tray=[{"id": "store"}])
        self.body = dict(name="旅人进店", selection=self.combo)

    @staticmethod
    def request(row, **kwargs):
        return dict(dict(id=row["id"], revision=row["revision"], stamp=row["stamp"],
                         engine="enhanced", segmented=False), **kwargs)

    def test_save_read_apply_preserves_roles_order_and_does_not_capture_other_inputs(self):
        with patch.object(jobs, "extract_last_frame", side_effect=AssertionError), \
                patch.object(jobs, "probe_media", side_effect=AssertionError):
            row = presets.save("cast", self.body)
            self.assertFalse(row["changed"])
            self.assertEqual(presets.list_presets("cast"), [row])
            self.assertEqual([r["id"] for r in row["references"]], ["lead", "friend", "store", "view", "voice"])
            self.assertEqual(row["references"][2]["role"], "场景 · 花店")
            self.assertEqual(row["references"][2]["tag"], "@图片3")
            data = presets.resolve("cast", self.request(row))
        self.assertEqual(data["assets"], jobs.list_assets())
        check = reference_check.inspect(dict(data["selection"], mode="ref", prompt="在 @图片3 见面"))["takes"][0]
        self.assertEqual([r["id"] for r in row["references"]], [r["id"] for r in check["references"]])
        stored = (config.DATA_DIR / "cast_presets.json").read_text()
        for text in ("外套", "mp4", ".png", "prompt", "colab", "voice", "description", "file"):
            self.assertNotIn(text, stored)
        self.assertFalse(config.JOBS_PATH.exists())

    def test_missing_or_changed_references_never_silently_substitute(self):
        row = presets.save("cast", self.body)
        jobs.set_character_profile("lead", "旅人", "红围巾", views={})
        with self.assertRaisesRegex(ValueError, "预览后"):
            presets.resolve("cast", self.request(row))
        new, = presets.list_presets("cast")
        self.assertTrue(new["changed"])
        self.assertNotIn("voice", [r["id"] for r in new["references"]])
        self.assertEqual(presets.resolve("cast", self.request(new))["selection"]["character_id"], "lead")
        jobs.delete_asset("store")
        self.assertIn("已移除", presets.list_presets("cast")[0]["error"])
        with self.assertRaises(ValueError):
            presets.resolve("cast", self.request(new))
        saved = presets.save("cast", dict(self.body, id=row["id"], revision=1,
                                          selection=dict(self.combo, tray=[{"id": "i1"}])))
        self.assertEqual(saved["revision"], 2)
        self.assertFalse(saved["changed"])
        with self.assertRaises(ValueError):
            presets.delete("cast", row["id"], 1)
        presets.delete("cast", row["id"], 2)
        self.assertEqual(presets.list_presets("cast"), [])
        self.assertEqual(jobs.get_asset("i1")["name"], "i1.png")

    def test_engine_and_segment_slots_rechecked_without_extracting_tail(self):
        clip = dict(id="clip", use_audio=False, extend=True)
        with patch.object(jobs, "extract_last_frame", side_effect=AssertionError):
            row = presets.save("cast", dict(self.body, selection=dict(self.combo, tray=[clip])))
            self.assertEqual(row["extension"], "clip.mp4")
            self.assertEqual(presets.resolve("cast", self.request(row))["selection"]["tray"], [clip])
            with self.assertRaisesRegex(ValueError, "增强"):
                presets.resolve("cast", self.request(row, engine="lite"))
        many = dict(self.combo, tray=[{"id": f"i{i}"} for i in range(6)])
        row = presets.save("cast", dict(name="多张", selection=many))
        with self.assertRaisesRegex(ValueError, "8 张"):
            presets.resolve("cast", self.request(row, segmented=True))

    def test_strict_fields_paths_and_duplicate_saves(self):
        for bad in (None, {}, dict(self.body, name=" "), dict(self.body, name="x"*49), dict(self.body, revision=0),
                    dict(self.body, token="secret"), dict(self.body, selection=dict(self.combo, prompt="private"))):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                presets.save("cast", bad)
        for tray in ([{"id": "lead"}], [{"id": "../x"}], [{"id": []}], [{"id": "i1", "local_path": "../"}],
                     [{"id": "i1", "extend": 1}], [{"id": "lead", "extend": True}], [{"id": "i1"}]*2):
            with self.subTest(tray=tray), self.assertRaises(ValueError):
                presets.save("cast", dict(self.body, selection=dict(self.combo, tray=tray)))
        with self.assertRaises(ValueError):
            presets.list_presets("../../tmp")
        self.assertFalse((config.DATA_DIR / "cast_presets.json").exists())
        row = presets.save("cast", self.body)
        with self.assertRaisesRegex(ValueError, "名称"):
            presets.save("cast", self.body)

        def update(n):
            try:
                return presets.save("cast", dict(self.body, name=str(n), id=row["id"], revision=1))["revision"]
            except ValueError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(update, (1, 2)), [2, "conflict"])
        bad = config.DATA_DIR / "cast_presets.json"
        bad.write_text(json.dumps([{"id": "corrupt"}]))
        with self.assertRaisesRegex(ValueError, "格式"):
            presets.save("cast", self.body)
        self.assertEqual(json.loads(bad.read_text()), [{"id": "corrupt"}])
