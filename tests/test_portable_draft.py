"""Only explicit asset positions cross workspaces. No real files or services required."""
import json
import unittest

from h3_studio import portable_draft as portable


def source(mode, refs, *, cast=None, continuous=False):
    # Match JSON.stringify(rewriteSource(...)) in static/app.js.
    data = [mode, "sdxl" if mode == "image" else None, "base" if mode == "image" else "lead @图片1 base",
            None if mode == "image" else 30,
            refs, cast[0][0] if cast else None, cast[0][1] if cast else None, cast, mode != "image"]
    if continuous:
        data.extend([True, "lead 侧光"])
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def workspace():
    refs = [dict(id="cafe", use_audio=True, extend=False), dict(id="film", extend=True), dict(id="sound")]
    cast = [["lead", "lead 🐈", {"left": "side", "outfit": "suit"}, "voice"], ["guest", "guest", {}, None]]
    shot = source("ref", [{"id": "lead"}, {"id": "guest"}, *refs], cast=cast, continuous=True)
    return {
        "version": 1, "mode": "ref", "characterId": "lead", "coStarIds": ["guest"],
        "media": {"image": {"mode": "image", "segmented": False, "prompt": "base", "tray": [{"id": "base"}]},
                  "video": {"prompt": "lead @图片1 base", "tray": refs}},
        "prompts": {"video": {"text": "lead", "source": shot},
                    "sdxl": {"text": "base", "source": source("image", [{"id": "base"}])},
                    "h3_image": {"text": "", "source": None}},
        "values": {"imgEngineInput": "sdxl", "engineInput": "enhanced", "secondsNumberInput": "30", "sdLoraWeight": ".5",
                   "sdLora": "sdxl/lead.safetensors", "sdCheckpointInput": "custom/base.safetensors",
                   "videoTakes": "@图片2 lead\n@图片3 cafe", "continuityNotes": "lead 侧光"},
        "firstId": "base", "lastId": "end", "review": False, "reviewOnWarning": True, "segmented": True,
        "videoAspectSelected": True, "autoDirect": True, "longTake": True,
        "storyboard": {"segments": [{"prompt": "lead", "seconds": 10}, {"prompt": "", "seconds": 10},
                                    {"prompt": "film", "seconds": 10}], "source": shot},
        "takeRefs": {"Picture": ["lead", "guest", "cafe"], "Video": [], "Audio": ["sound"]},
        "promptRefs": {"Picture": {"0": "lead", "2": "cafe"}, "Audio": {"0": "sound"}},
    }


class TestPortableDraft(unittest.TestCase):
    def setUp(self):
        self.draft = workspace()
        self.index = {aid: {"kind": "image"} for aid in ("base", "cafe", "lead", "end", "side", "suit")}
        self.index["lead"]["character_profile"] = {"name": "主角", "description": "lead 🐈",
                                                    "views": {"left": "side", "outfit": "suit"}, "voice_id": "voice"}
        self.index.update(guest={"kind": "image", "character_profile": {"name": "配角", "description": "guest"}},
                          film={"kind": "video"}, sound={"kind": "audio"}, voice={"kind": "audio"})
        self.mapping = {aid: "new_" + aid for aid in self.index}

    def test_sound_mode_follows_remapped_storyboard_and_action_directions(self):
        for controls in ([], [["actions", False, ""]]):
            for mode in ("original", "clean", "speech", "mute"):
                d = workspace()
                d["values"]["soundMode"] = mode
                d["actionLogic"] = not controls
                entries = json.loads(d["storyboard"]["source"]) + controls
                if mode != "clean":
                    entries.append(["sound", mode])
                d["storyboard"]["source"] = json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
                clean = portable.sanitize_sources(d, self.index)
                self.assertEqual(clean["storyboard"], d["storyboard"])
                moved = portable.remap(clean, self.mapping)
                self.assertEqual(json.loads(moved["storyboard"]["source"])[5], "new_lead")
                self.assertEqual(moved["values"]["soundMode"], mode)
                d["values"]["soundMode"] = "mute" if mode != "mute" else "clean"
                self.assertEqual(portable.sanitize_sources(d, self.index)["storyboard"]["source"], "stale")
        with self.assertRaises(ValueError):
            portable.collect(dict(self.draft, values={"soundMode": "custom"}))

    def test_portable_sdxl_stack_is_validated_even_in_video_mode(self):
        params = self.draft["values"]
        params.update(sdStyleLora="sdxl/ink.safetensors", sdStyleLoraWeight="-0.4")
        self.assertEqual(portable.remap(self.draft, self.mapping)["values"], params)
        for change in [dict(sdStyleLoraWeight="3"), dict(sdStyleLora=params["sdLora"]), dict(imgEngineInput="h3_image"),
                       dict(sdLora=""), dict(sdStyleLora="sd15/oil.safetensors")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                portable.collect(dict(self.draft, values=dict(params, **change)))

    def test_keep_shot_states_and_strict_review_when_remapping_assets(self):
        self.draft["storyboard"].update(shot_states=["起点", "抬手", "双手空着", ""], intentional_repeats=[3])
        self.draft.update(reviewUnchecked=True, reviewOnWarning=False)
        converted = portable.remap(self.draft, self.mapping)
        self.assertFalse(converted["reviewOnWarning"])
        self.assertTrue(converted["reviewUnchecked"])
        self.assertEqual(converted["storyboard"]["shot_states"], ["起点", "抬手", "双手空着", ""])
        self.assertEqual(converted["storyboard"]["intentional_repeats"], [3])

    def test_multi_turn_speakers_keep_their_order_when_remapping_a_project(self):
        turns = [dict(subject=1, dialogue="一个人？"), dict(subject=2, dialogue="嗯。"),
                 dict(subject=1, dialogue="一起吧。", action="推开门")]
        self.draft["storyboard"].update(cast_ids=["lead","guest"], shot_cast=[turns, [], None])
        self.draft["singleCasting"] = dict(cast_ids=["lead","guest"], shot_cast=[turns])
        portable.collect(self.draft)
        converted = portable.remap(self.draft, self.mapping)
        self.assertEqual(converted["singleCasting"]["cast_ids"], ["new_lead","new_guest"])
        self.assertEqual(converted["storyboard"]["shot_cast"][0], turns)
        self.assertEqual(converted["singleCasting"]["shot_cast"], [turns])
        portable.collect(converted)

    def test_unselected_performers_are_not_archived_or_reassigned_by_slot(self):
        line = dict(subject=2, dialogue="guest，你好。", action="递信")
        self.draft["storyboard"].update(cast_ids=["lead", "guest"], shot_cast=[None, [line], []])
        self.draft["singleCasting"] = dict(cast_ids=["guest", "old"], shot_cast=[[line]])
        self.assertNotIn("old", portable.collect(self.draft))
        converted = portable.remap(self.draft, self.mapping)
        self.assertEqual(converted["singleCasting"]["cast_ids"], ["new_guest", ""])
        self.assertEqual(converted["storyboard"]["cast_ids"], ["new_lead", "new_guest"])
        self.assertEqual(converted["storyboard"]["shot_cast"], [None, [line], []])
        portable.collect(converted)
        for change in ({"cast_ids": ["guest"]}, {"shot_cast": [None]}, {"shot_cast": [None, None, [{"subject": 3}]]}):
            with self.assertRaises(ValueError):
                portable.collect(dict(self.draft, storyboard=dict(self.draft["storyboard"], **change)))

    def test_both_editors_and_multiple_cast_remap_ids_without_text_replacement(self):
        self.assertEqual(portable.collect(self.draft), ["base", "cafe", "film", "sound", "lead", "guest", "end"])
        portable.validate_links(self.draft, self.index)
        converted = portable.remap(self.draft, self.mapping)
        self.assertFalse(converted["autoDirect"])
        self.assertTrue(converted["reviewOnWarning"])
        self.assertEqual(converted["media"]["video"]["tray"][1], {"id": "new_film", "extend": True})
        self.assertEqual(converted["media"]["image"]["tray"], [{"id": "new_base"}])
        self.assertEqual(converted["firstId"], "new_base")
        self.assertEqual(converted["lastId"], "new_end")
        self.assertEqual(converted["coStarIds"], ["new_guest"])
        self.assertEqual(converted["takeRefs"]["Picture"], ["new_lead", "new_guest", "new_cafe"])
        self.assertEqual(converted["promptRefs"]["Picture"], {"0": "new_lead", "2": "new_cafe"})
        self.assertEqual(converted["values"], self.draft["values"])
        cast = [["new_lead", "lead 🐈", {"left": "new_side", "outfit": "new_suit"}, "new_voice"],
                ["new_guest", "guest", {}, None]]
        refs = [{"id": "new_lead"}, {"id": "new_guest"}, *converted["media"]["video"]["tray"]]
        expected = source("ref", refs, cast=cast, continuous=True)
        self.assertEqual(converted["storyboard"]["source"], expected)
        self.assertEqual(converted["prompts"]["video"]["source"], expected)
        self.assertEqual(converted["prompts"]["sdxl"]["source"], source("image", [{"id": "new_base"}]))
        self.assertEqual(converted["storyboard"]["segments"], self.draft["storyboard"]["segments"])
        converted["storyboard"]["segments"][0]["prompt"] = "本机改写"
        self.assertEqual(self.draft, workspace())

    def test_leads_remap_inactive_and_unprofiled_portraits_without_translating_traits(self):
        self.index["guest"].pop("character_profile")
        roles = [{"role": "lead", "outfit": "lead"}, {"role": "lead", "voice": "guest"}]
        self.draft.update(mode="image", castRoles=roles)
        self.draft["media"]["video"].update(mode="ref", segmented=True)
        portable.validate_links(self.draft, self.index)
        original = portable._current_source(self.draft, self.index, "video")
        self.draft["storyboard"]["source"] = original
        clean = portable.sanitize_sources(self.draft, self.index)
        moved = portable.remap(clean, self.mapping)
        self.assertEqual(moved["castRoles"], roles)
        people = json.loads(moved["storyboard"]["source"])[7]
        self.assertEqual(people[1], ["new_guest", "", {}, None, roles[1]])
        roles[0]["outfit"] = "changed"
        self.assertEqual(portable.sanitize_sources(self.draft, self.index)["storyboard"]["source"], "stale")
        with self.assertRaises(ValueError):
            portable.collect(dict(self.draft, castRoles=roles[1:]))

    def test_backward_compatible_v1_text_and_keyframe_drafts(self):
        old = {"version": 1, "mode": "text", "prompt": "镜头转向咖啡店"}
        self.assertEqual(portable.collect(old), [])
        self.assertEqual(portable.remap(old, {})["media"]["video"], {"prompt": old["prompt"], "tray": []})
        for mode, before, after in (("frames", [None, "end"], [None, "new_end"]), ("text", [], [])):
            old.update(mode=mode, lastId="end", prompts={"video": {"text": "lead", "source": source(mode, before)}})
            self.assertEqual(portable.remap(old, self.mapping)["prompts"]["video"]["source"], source(mode, after))

    def test_preserve_matching_video_and_image_fingerprints_even_when_hidden(self):
        d = self.draft
        d["values"]["continuityNotes"] = "  lead 侧光\n"
        d["media"]["image"]["tray"][0].update(extend=False, use_audio=True)
        for active in ("ref", "image"):
            if active == "image":
                d.update(mode=active, segmented=False)
                d["media"]["video"].update(mode="ref", segmented=True)
            clean = portable.sanitize_sources(d, self.index)
            self.assertEqual(clean["storyboard"], d["storyboard"])
            self.assertEqual(clean["prompts"], d["prompts"])
            self.assertFalse(clean["autoDirect"])
            self.assertTrue(d["autoDirect"])
        for mode, refs in (("text", []), ("frames", ["base", "end"])):
            d["media"]["video"]["mode"] = mode
            d["storyboard"]["source"] = source(mode, refs, continuous=True)
            clean = portable.sanitize_sources(d, self.index)
            self.assertEqual(clean["storyboard"], d["storyboard"])
            self.assertEqual(clean["prompts"]["video"]["source"], "stale")

    def test_single_prompt_sources_follow_browser_duration_limits_for_older_projects(self):
        for raw, seconds in ((None, 10), ("", 4), ("-3", 4), ("4", 4), ("10.25", 10.25), ("240", 150)):
            expected = json.dumps(["text", None, "tea", seconds, [], None, None, None, False], separators=(",", ":"))
            d = {"version": 1, "mode": "text", "prompt": "tea", "values": {"engineInput": "lite"},
                 "prompts": {"video": {"text": "tea shop", "source": expected}}}
            if raw is not None:
                d["values"]["secondsNumberInput"] = raw
            with self.subTest(raw=raw):
                self.assertEqual(portable.sanitize_sources(d, {})["prompts"]["video"]["source"], expected)
        for raw in ("nan", "Infinity", "not a number", []):
            d["values"]["secondsNumberInput"] = raw
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                portable.sanitize_sources(d, {})

    def test_export_scrubs_only_obsolete_fingerprints_without_rewriting_creative_text(self):
        for field in ("video", "image", "notes", "description", "guest", "voice_id", "views", "duration"):
            d, assets = workspace(), self.index.copy()
            if field in ("video", "image"):
                d["media"][field]["prompt"] = "当前主描述"
            elif field == "notes":
                d["values"]["continuityNotes"] = "当前备注"
            elif field == "duration":
                d["values"]["secondsNumberInput"] = "31"
            elif field == "guest":
                assets["guest"] = {"character_profile": {"description": "新配角"}}
            else:
                profile = assets["lead"]["character_profile"].copy()
                profile.pop(field)
                assets["lead"] = {"character_profile": profile}
            clean = portable.sanitize_sources(d, assets)
            with self.subTest(field=field):
                self.assertEqual(clean["media"], d["media"])
                self.assertEqual(clean["storyboard"]["segments"], d["storyboard"]["segments"])
                self.assertEqual(clean["prompts"]["video"]["text"], d["prompts"]["video"]["text"])
                self.assertIsNone(clean["prompts"]["h3_image"]["source"])
                if field == "image":
                    self.assertEqual(clean["prompts"]["sdxl"]["source"], "stale")
                    self.assertEqual(clean["storyboard"], d["storyboard"])
                else:
                    self.assertEqual(clean["prompts"]["sdxl"], d["prompts"]["sdxl"])
                    self.assertEqual(clean["storyboard"]["source"], "stale")
                    self.assertEqual(clean["prompts"]["video"]["source"], "stale")
                self.assertEqual(d["prompts"], workspace()["prompts"])

    def test_deleted_slots_never_select_local_lookalikes_or_pull_historical_files(self):
        d = self.draft
        d["takeRefs"]["Video"] = ["deleted"]
        d["promptRefs"]["Audio"] = {"0": "", "3": "deleted", "4": "voice"}
        d["prompts"]["video"]["source"] = source("ref", [{"id": "deleted"}])
        self.assertNotIn("deleted", portable.collect(d))
        portable.validate_links(d, self.index)
        result = portable.remap(d, self.mapping)
        self.assertEqual(result["takeRefs"]["Video"], [""])
        self.assertEqual(result["promptRefs"]["Audio"], {"0": "", "3": "", "4": ""})
        self.assertTrue(result["prompts"]["video"]["source"])
        self.assertNotIn("deleted", str(result))
        self.assertEqual(portable.remap(result, {"new_" + aid: aid for aid in self.index})["takeRefs"]["Video"], [""])

    def test_unknown_fingerprints_keep_nonempty_stale_guard_without_preserving_embedded_data(self):
        current = self.draft["storyboard"]["source"]
        reviewed = portable.remap(self.draft, self.mapping)["storyboard"]["source"]
        for raw in ("unknown", "[]", '{"token":"private"}', source("ref", [{"id": "cafe", "key": "private"}]),
                    source("ref", [{"id": "unused"}]), source("ref", [], cast=[["lead", "lead", [], None]]),
                    source([], []), " " + current):
            self.draft["storyboard"]["source"] = raw
            translated = portable.remap(self.draft, self.mapping)["storyboard"]["source"]
            self.assertTrue(translated)
            self.assertNotIn("private", translated)
            self.assertNotEqual(translated, raw)
            self.assertNotEqual(translated, reviewed)

    def test_missing_live_mappings_and_wrong_asset_kinds_fail(self):
        for aid in portable.collect(self.draft):
            with self.subTest(aid=aid), self.assertRaises(ValueError):
                portable.remap(self.draft, {key: value for key, value in self.mapping.items() if key != aid})
        for aid in ("base", "lead", "cafe", "end", "guest", "film", "sound"):
            for replacement in (None, ["wrong type"], {"kind": "video" if aid != "film" else "image"}):
                with self.subTest(aid=aid), self.assertRaises(ValueError):
                    portable.validate_links(self.draft, {**self.index, aid: replacement})
        with self.assertRaisesRegex(ValueError, "档案"):
            portable.validate_links(self.draft, dict(self.index, guest={"kind": "image"}))

    def test_reject_untrusted_nested_controls_and_non_browser_values(self):
        invalid = [
            dict(version=True), dict(mode="invalid"), dict(autoDirect=1), dict(colab_url="http://worker"),
            dict(mode=[]), dict(mode={}), dict(media={"image": {"mode": "ref"}}),
            dict(media={"video": {"mode": "image"}}), dict(media={"video": {"mode": []}}),
            dict(media={"image": {"mode": {}}}), dict(storyboard=dict(self.draft["storyboard"], source=[])),
            dict(characterId="__proto__"), dict(characterId=None), dict(coStarIds=["lead"]),
            dict(values={"setGeminiKey": "private"}), dict(values={"constructor": {}}),
            dict(values={"engineInput": "unknown"}), dict(values={"sdCheckpointInput": "../bad.safetensors"}),
            dict(values={"sdLora": "/a.safetensors"}), dict(values={"secondsNumberInput": "1e999"}),
            dict(prompts={"video": {"text": 1}}), dict(prompts={"video": {"text": "ok", "source": {}}}),
            dict(media={"video": {"tray": [{"id": "a", "local_path": "/tmp/a"}]}}),
            dict(media={"image": {"tray": [{"id": "a", "extend": True}]}}),
            dict(media={"video": {"tray": [{"id": "a", "use_audio": 1}]}}),
            dict(storyboard={"segments": []}), dict(storyboard={"segments": [{"prompt": "", "seconds": True}]}),
            dict(storyboard={"segments": [{"prompt": "", "seconds": 1, "director_consent": True}]}),
            dict(takeRefs={"Audio": {"constructor": "abc"}}), dict(promptRefs={"Video": ["../video"]}),
            dict(promptRefs={"Video": "abc"}), dict(takeRefs=[]), dict(promptRefs={"Invalid": {}}),
            dict(promptRefs={"Video": [None]}), dict(media={"video": {"tray": [None]}}),
        ]
        for delta in invalid:
            with self.subTest(changed=delta), self.assertRaises(ValueError):
                portable.collect(dict(self.draft, **delta))
