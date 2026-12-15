"""Asset records travel without copying local or remote state to the manifest."""
import copy
import json
import unittest

from h3_studio import portable_assets, sd


def image(aid, **extra):
    return dict(id=aid, name=f"人物 {aid}.png", kind="image", **extra)


def recipe(**extra):
    return dict(engine="sdxl", checkpoint="自选模型/portrait.safetensors", **extra)


class TestPortableAssets(unittest.TestCase):
    def test_only_creative_fields_survive_including_nested_metadata(self):
        original = image("lead", file="secret.png", thumb="secret.jpg", source_job_id="secret",
                         remote_name="secret", local_path="secret", colab_url="secret",
                         scene_name="咖啡馆", width=120, duration=None,
                         character_profile=dict(name="小夏", description="红围巾", views={"left": "side"},
                                                voice_id="voice", api_key="secret"),
                         sd_recipe=recipe(task="I2I", denoise=0.65, steps=25, seed=0, cfg=7.5, aspect="3:4",
                                          tray=[dict(id="base", remote_name="secret")],
                                          lora_name="sdxl/衣服.safetensors", lora_strength=0.5,
                                          style_lora_name="sdxl/水墨.safetensors", style_lora_strength=.35,
                                          sampler=sd.SAMPLER, scheduler=sd.SCHEDULER,
                                          prompt="主角走到窗前\n回头", final_prompt="portrait", negative_prompt="blur",
                                          settings={"token": "secret"}, width=896, height=1152))
        result = portable_assets.describe(original)
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(set(result), {"id", "kind", "name", "scene_name", "character_profile", "sd_recipe"})
        self.assertEqual(result["sd_recipe"]["tray"], [{"id": "base"}])
        self.assertEqual(result["sd_recipe"]["style_lora_strength"], .35)
        self.assertEqual(result["sd_recipe"]["style_lora_name"], "sdxl/水墨.safetensors")
        self.assertEqual(result["sd_recipe"]["prompt"], original["sd_recipe"]["prompt"])
        self.assertEqual(result, portable_assets.describe(result))
        result["character_profile"]["views"].clear()
        self.assertEqual(original["character_profile"]["views"], {"left": "side"})

    def test_nested_views_and_a_cyclic_img2img_recipe_are_collected_once(self):
        index = {
            "main": image("main", character_profile={"name": "主角", "views": {"left": "side"}, "voice_id": "voice"}),
            "scene": image("scene", scene_name="外景"),
            "side": image("side", sd_recipe=recipe(task="I2I", tray=["main"]),
                          character_profile={"name": "侧面", "views": {"outfit": "coat"}}),
            "voice": dict(id="voice", kind="audio", name="主角 1.wav"),
            "coat": image("coat", sd_recipe=recipe(task="I2I", tray=[{"id": "scene"}])),
            "other": image("other", character_profile={"name": "其他", "voice_id": "missing"}),
        }
        items = portable_assets.collect(["main", "scene", "main"], index)
        self.assertEqual([item["id"] for item in items], ["main", "scene", "side", "voice", "coat"])
        self.assertEqual(portable_assets.collect([], index), [])

    def test_long_dependency_chains_do_not_recurse(self):
        index = {str(i): image(str(i), sd_recipe=recipe(tray=[str(i + 1)])) for i in range(1100)}
        index["1100"] = image("1100")
        self.assertEqual(len(portable_assets.collect(["0"], index)), 1101)

    def test_remap_changes_only_ids_and_never_mutates_the_record(self):
        source = image("hero", scene_name="hero", character_profile=dict(name="hero", description="left voice base",
                       views={"left": "side"}, voice_id="voice"),
                       sd_recipe=recipe(task="I2I", prompt="hero side voice base", view_caption="base",
                                        tray=[{"id": "base"}]))
        snapshot = copy.deepcopy(source)
        mapping = {"hero": "a", "side": "b", "voice": "c", "base": "d"}
        target = portable_assets.remap(source, mapping)
        self.assertEqual(source, snapshot)
        self.assertEqual(target["id"], "a")
        self.assertEqual(target["name"], source["name"])
        self.assertEqual(target["scene_name"], source["scene_name"])
        self.assertEqual(target["character_profile"], dict(name="hero", description="left voice base",
                                                           views={"left": "b"}, voice_id="c"))
        self.assertEqual(target["sd_recipe"], dict(source["sd_recipe"], tray=[{"id": "d"}]))
        source["sd_recipe"]["tray"] = ["base"]
        self.assertEqual(portable_assets.remap(source, mapping)["sd_recipe"]["tray"], ["d"])
        for invalid in (None, {}, {"hero": "a"}, dict(mapping, voice="../id"), dict(mapping, side="a")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                portable_assets.remap(source, invalid)

    def test_invalid_links_are_checked_even_when_the_target_was_visited_first(self):
        photo = image("side")
        clip = dict(id="v", name="动作.mp4", kind="video")
        for target, attrs, problem in (
            (photo, dict(character_profile={"name": "人", "voice_id": "side"}), "人物声音"),
            (clip, dict(character_profile={"name": "人", "views": {"left": "v"}}), "人物附图"),
            (clip, dict(sd_recipe=recipe(tray=["v"])), "SD 底图"),
            (photo, dict(sd_recipe=recipe(tray=["missing"])), "missing"),
        ):
            index = {target["id"]: target, "p": image("p", **attrs)}
            with self.subTest(problem=problem), self.assertRaisesRegex(ValueError, problem):
                portable_assets.collect([target["id"], "p"], index)
        with self.assertRaisesRegex(ValueError, "索引"):
            portable_assets.collect(["other"], {"other": photo})

    def test_paths_kind_mismatches_and_invalid_character_fields_are_refused(self):
        for value in ("", "x" * 65, "__proto__", "constructor", "prototype", "..", "x/1", "x\\1", None, ["x"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                portable_assets.asset_id(value)
        for name in ("../parent.png", "/private/hero.png", "C:\\hero.png", "a\0b.png", "https://host/x.png",
                     "x.png\n", "photo.wav", "image.exe", "", None, {}):
            with self.subTest(name=name), self.assertRaises(ValueError):
                portable_assets.describe(dict(id="a", name=name, kind="image"))
        for profile in (None, {}, {"name": "@图片1"}, {"name": "\ud800"}, {"name": "A", "description": "x\nx"},
                        {"name": "A", "views": {"unknown": "b"}}, {"name": "A", "views": {"right": "a"}},
                        {"name": "A", "views": {"right": "b", "left": "b"}}, {"name": "A", "voice_id": []}):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                portable_assets.describe(image("a", character_profile=profile))
        with self.assertRaisesRegex(ValueError, "场景"):
            portable_assets.describe(image("a", scene_name="\0test"))
        with self.assertRaisesRegex(ValueError, "图片"):
            portable_assets.describe(dict(id="a", name="a.wav", kind="audio", character_profile={"name": "A"}))

    def test_actual_text_to_image_recipe_and_bad_model_or_sampling_options(self):
        valid = recipe(task="T2I", tray=[], denoise=1.0, sampler=sd.SAMPLER, scheduler=sd.SCHEDULER)
        self.assertEqual(portable_assets.describe(image("a", sd_recipe=valid))["sd_recipe"], valid)
        for patch in ({"denoise": True}, {"denoise": 0.5}, {"task": "I2I"}, {"tray": ["one", "two"]},
                      {"tray": ["a"]}, {"tray": [{}]}, {"tray": ["one"], "task": "I2I", "denoise": -2},
                      {"engine": "h3_image"}, {"checkpoint": "https://worker.invalid/x.safetensors"},
                      {"lora_name": "../secret.safetensors"}, {"lora_name": "sd15/other.safetensors"},
                      {"cfg": float("nan")}, {"seed": False}, {"steps": -4}, {"width": []},
                      {"prompt": {"key": "private"}}, {"aspect": {}}, {"sampler": "other"}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                portable_assets.describe(image("a", sd_recipe=dict(valid, **patch)))
