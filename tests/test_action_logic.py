"""The submitted H3 condition, not just the preflight, must preserve physical relationships."""
import io
import itertools
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from PIL import Image

from h3_studio import action_logic as logic, batch, cli, config, drafts, jobs, portable_draft, rewriter, workflows
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import URL
from tests.test_storyboard import BASE, REF


class LocalRules(unittest.TestCase):
    def test_different_interactions_and_intentional_spills(self):
        scenarios = [
            ("拿起纸袋，将粉倒入滤杯。", "物料去向"),
            ("Pour water into the narrow neck of the vase.", "物料去向"),
            ("把包裹递给快递员。", "交接"),
            ("A robot inserts a plug into a socket.", "对接"),
            ("她打开车门。", "开合"),
            ("He presses the switch.", "接触与反馈"),
            ("把花盆放在矮凳上。", "拿取与放置"),
            ("A player kicks the ball.", "运动轨迹"),
            ("舞者迈步走上台阶。", "重心与支撑"),
            ("做咖啡", "操作顺序"),
            ("Preparing a meal", "操作顺序"),
        ]
        for prompt, kind in scenarios:
            with self.subTest(prompt=prompt):
                report = logic.analyze(prompt, {})
                self.assertIn(kind, str(report["hints"]))
                self.assertNotIn("咖啡", report["cue"])
                self.assertNotIn("coffee", report["cue"])
                self.assertLess(len(report["cue"]), 700)
        self.assertTrue(logic.analyze("早上他倒出一些粉。", {})["warnings"])
        self.assertFalse(logic.analyze("往花瓶里倒水。", {})["warnings"])
        self.assertFalse(logic.analyze("倒出奶。", {"action_notes": "对准蓝杯。"})["warnings"])
        for prompt in ("把茶叶倒在桌子上。", "Deliberately pour milk onto the counter."):
            rendered = logic.analyze(prompt, {})
            self.assertIn("平面", rendered["warnings"][0])
            self.assertIn(prompt, logic.add_visual_cues(prompt, [rendered["cue"]]))
        self.assertFalse(logic.analyze("她把粉倒在桌上的碗里。", {})["warnings"])

    def test_only_echo_unambiguous_receiving_locations(self):
        for text, target in [("她把颜料倒入蓝色量杯中。", "蓝色量杯中"), ("Pour water into a glass.", "a glass")]:
            report = logic.analyze(text, {})
            self.assertIn(target, report["cue"])
            self.assertFalse(report["warnings"])
        for text in ("倒入牛奶。", "倒入一勺盐。", "倒入甲杯，接着倒入乙杯。", "不要倒入杯中。", "她说「别倒入杯中」。"):
            self.assertNotIn("point of arrival", logic.analyze(text, {})["cue"])
        self.assertTrue(logic.analyze("倒入牛奶。", {})["warnings"])

    def test_transfer_target_is_not_the_surface_under_a_vessel_or_a_negated_location(self):
        for text in ("咖啡粉直接倒在台子上了", "粉末落在地面上啦。", "把豆子往地上倒。", "油滴落在桌面。",
                     "They pour paint on the floor.", "Pour milk onto the counter."):
            with self.subTest(text=text):
                self.assertIn("平面", str(logic.analyze(text, {})["warnings"]))
        for text in ("不要倒在台面上。", "倒入瓶子。", "倒入量杯，不要洒到桌上。", "他把糖倒进碗里，再放在桌上。",
                     "Pour into a glass on the counter.", "Pour into the mug and set it down on the table."):
            with self.subTest(text=text):
                self.assertFalse(logic.analyze(text, {})["warnings"])
        report = logic.analyze("把水倒进量杯后放到桌面上。", {})
        self.assertIn("核对落点 · 量杯", report["hints"])
        self.assertNotIn("桌面", report["cue"])

    def test_separate_transfers_do_not_share_a_single_inferred_destination(self):
        for prompt in ("倒出一些粉，接着把水倒进壶里。", "先倒出黄粉再把水倒进壶里。",
                       "Pour out some powder. Then pour water into a kettle."):
            report = logic.analyze(prompt, {})
            self.assertIn("多次转移", str(report["warnings"]))
            self.assertNotIn("point of arrival", report["cue"])
        two = logic.analyze("把油倒进锅里，再把酱汁倒入碗中。", {})
        self.assertIn("each transfer separately", two["cue"])
        self.assertFalse(two["warnings"])
        one = logic.analyze("倒出蜂蜜，流进碗里。", {})
        self.assertFalse(one["warnings"])
        self.assertNotIn("separately", one["cue"])
        self.assertIn("碗里", one["cue"])
        self.assertNotIn("point of arrival", logic.analyze("倒入红杯子放回桌面上。", {})["cue"])
        self.assertNotIn("开合", str(logic.analyze("Close-up of the open door.", {})["hints"]))
        self.assertNotIn("物料去向", str(logic.analyze("大树倒下了。", {})["hints"]))

    def test_catching_in_flight_is_distinct_from_a_handoff_and_consumption_requires_contact(self):
        for text in ("她扔出书，他伸手接住。", "小狗接住球。", "He caught the ball."):
            with self.subTest(text=text):
                cue = logic.analyze(text, {})["cue"]
                self.assertIn("after release", cue)
                self.assertNotIn("handoff", cue)
        self.assertIn("handoff", logic.analyze("把球递给他，他接稳了。", {})["cue"])
        for text in ("他拿起来喝了一口。", "She takes a bite.", "她抿了一口水。"):
            self.assertIn("lips", logic.analyze(text, {})["cue"])
        self.assertNotIn("receiv", logic.analyze("她做出后空翻。", {})["cue"])

    def test_dialogue_metadata_soundtrack_and_ambiguous_words_do_not_trigger_actions(self):
        for text in ("他摔倒在地。", "她看着倒影。", "反倒是他先笑了。", "Her hand touches the handle.",
                     "The open door of an empty cabin.", "A mountain stream flows gently.",
                     "她说「把书递给小明，倒出颜料」。", "<d>[English] Please pour water.</d>",
                     "summary: Pour all the milk.\ndetailed_description:\nClouds.\noverall_soundscape: Pouring water."):
            with self.subTest(prompt=text):
                self.assertNotRegex(str(logic.analyze(text, {})["hints"]), "物料去向|交接")

    def test_typed_rules_no_extra_media_dialogue_or_sections(self):
        for setting in ({"action_logic": None}, {"action_logic": "false"}, {"action_logic": 1},
                        {"action_logic": False, "action_notes": "unused"},
                        *({"action_notes": v} for v in ("a" * 301, "x\nx", "a\u2028b", "@图片1", "＠Image ２",
                                                       "＜Subject 2＞", "<d>quote</d>", "\x00", 5, None))):
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                logic.options(setting)
        for notes in (["one"], ["a", {}], ["a", "b" * 181], None):
            with self.assertRaises(ValueError):
                logic.preview({"prompts": ["a", "b"], "shot_actions": notes})
        for prompts in ("foo", [], [False], ["a"] * 12, ["a" * 64001]):
            with self.assertRaises(ValueError):
                logic.preview({"prompts": prompts})


class ActionPipeline(StudioTestCase):
    def setUp(self):
        super().setUp()
        config.save_config({"rewriter": {"gemini": {"api_key": "local-only"}}})
        worker = patch.object(jobs, "COMFY", spec=jobs.COMFY)
        self.worker = worker.start()
        self.addCleanup(worker.stop)
        self.worker.queue_prompt.side_effect = (f"take-{n}" for n in itertools.count())
        self.worker.upload_file.side_effect = lambda url, path, remote_name, **kw: remote_name
        transport = patch.object(rewriter, "_call_gemini")
        self.model = transport.start()
        self.addCleanup(transport.stop)
        self.base = dict(mode="text", colab_url=URL, seconds=10, prompt="从纸袋中倒出一些粉。", seed=17)

    def test_short_text_reference_and_keyframes_both_engines_and_raw_opt_out(self):
        for name in ("open", "end"):
            Image.new("RGB", (32, 32), "navy").save(config.LIBRARY_DIR / (name + ".png"))
        config.save_json(config.ASSETS_PATH, [
            dict(id=name, kind="image", file=name+".png", remote_name=name+".png", name=name) for name in ("open", "end")
        ])
        for engine in ("lite", "enhanced"):
            for fields in ({}, dict(mode="ref", character_id="open"), dict(mode="frames", first_id="open"),
                           dict(mode="frames", last_id="end"), dict(mode="frames", first_id="open", last_id="end")):
                with self.subTest(fields=fields, engine=engine):
                    job = jobs.submit_video_job(dict(self.base, engine=engine, action_notes="粉只进入滤杯。", **fields))
                    graph = self.worker.queue_prompt.call_args.args[1]
                    prompt, = [node["inputs"]["prompt"] for node in graph.values() if "prompt" in node["inputs"]]
                    self.assertEqual(job["prompt"], self.base["prompt"])
                    self.assertEqual(prompt, job["final_prompt"])
                    self.assertEqual(prompt.count("align source"), 1)
                    self.assertEqual(prompt.count("粉只进入滤杯。"), 1)
                    if fields.get("mode") == "frames":
                        self.assertTrue(prompt.startswith(rewriter.alignment_line(job["task"], 10)))
                    if fields.get("character_id"):
                        self.assertEqual(prompt.count(rewriter.CHARACTER_DIRECTION), 1)
                    self.assertEqual(job["seed"], 17)
        off = jobs.submit_video_job(dict(self.base, action_logic=False))
        self.assertEqual(off["final_prompt"], self.base["prompt"])
        self.model.assert_not_called()

    def test_effective_prompt_only_and_audio_sections_untouched(self):
        dialogue = "<d>[Chinese] 倒些水。</d>"
        music = "overall_soundscape: pouring\n\nnon_diegetic_music: soft bells"
        final = "integrated_multimodal_description: She hands the parcel to him. " + dialogue + "\n\n" + music
        job = jobs.submit_video_job(dict(self.base, final_prompt=final))
        prompt = job["final_prompt"]
        self.assertIn("handoff", prompt)
        self.assertNotIn("align source", prompt)
        self.assertEqual(prompt.count(dialogue), 1)
        self.assertTrue(prompt.endswith(music))
        self.assertEqual(prompt, logic.add_visual_cues(prompt, [logic.analyze(final, {})["cue"]]))
        self.assertLess(prompt.index("handoff"), prompt.index("overall_soundscape"))

    def test_batch_each_line_stands_alone_no_new_requests(self):
        result = batch.submit_videos(dict(self.base, prompts=["将豆子倒入漏斗。", "把包裹递给来人。"]))
        first, second = result["jobs"]
        self.assertIn("align source", first["final_prompt"])
        self.assertNotIn("handoff", first["final_prompt"])
        self.assertNotIn("align source", second["final_prompt"])
        self.assertIn("handoff", second["final_prompt"])
        self.assertEqual(self.worker.queue_prompt.call_count, 2)
        self.model.assert_not_called()

    def test_validation_before_worker_model_or_disk_and_trial_scope(self):
        for patch_req in (dict(action_logic="yes"), dict(action_notes="<Picture 3>"), dict(shot_actions=["stale"]),
                          dict(shot_actions=["a", "b"], trial_for=20, seconds=4),
                          dict(shot_actions=["a"], segment_prompts=["a", "b"], segmented=True, seconds=20)):
            with self.assertRaises(ValueError):
                jobs.submit_video_job(dict(self.base, **patch_req))
        self.assertEqual(self.worker.mock_calls, [])
        self.assertEqual(jobs.list_jobs(), [])
        self.model.assert_not_called()
        short = jobs.submit_video_job(dict(self.base, seconds=4, trial_for=30, shot_actions=["接收处是量筒"]))
        self.assertIn("接收处是量筒", short["final_prompt"])

    def test_writer_plans_visible_effects_only_for_video_and_uses_one_call(self):
        for kind, fields, answer in (
                ("description", {}, "先对准开口。"),
                ("shared", {"segmented": True, "seconds": 30}, "先对准开口。"),
                ("segment", {"segmented": True, "seconds": 30, "index": 1, "action_note": "拿稳漏斗"}, "拿稳漏斗"),
                ("batch", {"count": 2}, '{"lines":["伸手接住球","起跳接住球"]}'),
                ("retake", {"text": "Pour.", "shot_states": ["对准开口", "已装满"]}, "Tilt, then pour."),
                ("action", {"tray": ["ignored"], "mode": "ref"}, "接收端始终在出口下方。")):
            with self.subTest(kind=kind):
                self.model.reset_mock()
                self.model.return_value = answer
                req = dict(self.base, kind=kind, consent=True, expected_provider="gemini",
                           action_notes="来自右手", project_name="do-not-send", **fields)
                self.assertTrue(drafts.generate(req)["prompt"])
                self.model.assert_called_once()
                system, parts = self.model.call_args.args[2:4]
                self.assertIn("visible cause and effect", system)
                self.assertNotIn("来自右手", system)
                self.assertIn("来自右手", str(parts))
                self.assertNotIn(URL, str(parts))
                self.assertNotIn("do-not-send", str(parts))
                if kind == "segment":
                    self.assertIn("拿稳漏斗", str(parts))
                if kind == "retake":
                    self.assertIn("已装满", str(parts))
                if kind == "action":
                    self.assertEqual([part[0] for part in parts], ["text"])
        self.model.return_value = "A meadow."
        jobs.run_rewrite(dict(self.base, action_notes="左侧的量杯"))
        self.assertIn("visible cause and effect", self.model.call_args.args[2])
        self.assertIn("左侧的量杯", str(self.model.call_args.args[3]))
        jobs.run_rewrite(dict(self.base, action_logic=False))
        self.assertNotIn("visible cause and effect", self.model.call_args.args[2])
        drafts.generate(dict(self.base, kind="description", mode="image", consent=True, expected_provider="gemini"))
        self.assertNotIn("visible cause and effect", self.model.call_args.args[2])

    def test_fill_existing_board_uses_one_text_request_and_preserves_locked_notes_and_boundaries(self):
        config.save_config({"rewriter": {"vision_provider": "openai", "vision_model": "not-the-text-service"}})
        req = dict(kind="action", consent=True, expected_provider="gemini", seconds=30, mode="ref",
                   colab_url=URL, tray=[{"id": "hidden-source"}], character_id="hidden-person", prompt="hidden-story",
                   segment_prompts=["引出包裹", "递给乙", "乙离开"], action_notes="只传一个包裹",
                   shot_actions=["贴有标签", "", ""], shot_states=["", "甲持包裹", "", ""],
                   continuity_notes="保持方向", intentional_repeats=[2])
        actions = ["换掉已有的标签", "乙先接稳，甲才松手", "乙双手托稳"]
        states = ["包裹放在桌上", "错误状态", "乙拿稳，甲双手空着", "乙抱着包裹离开"]
        self.model.return_value = json.dumps(dict(shot_actions=actions, shot_states=states))
        result = drafts.generate(req)
        self.assertEqual(result, dict(shot_actions=["贴有标签", *actions[1:]],
                                      shot_states=[states[0], "甲持包裹", *states[2:]]))
        self.model.assert_called_once()
        system, parts = self.model.call_args.args[2:4]
        self.assertIn("visible cause and effect", system)
        self.assertEqual([p[0] for p in parts], ["text"])
        self.assertNotIn("hidden-", str(parts))
        self.assertNotIn(URL, str(parts))
        data = json.loads(parts[0][1])
        self.assertEqual(data["shot_states"], req["shot_states"])
        self.assertEqual(data["intentional_repeats"], [2])
        self.assertEqual(data["continuity_notes"], "保持方向")
        self.assertEqual(data["action_notes"], "只传一个包裹")
        self.assertEqual([p["description"] for p in data["shots"]], req["segment_prompts"])
        self.assertEqual([p["seconds"] for p in data["shots"]], [10, 10, 10])
        self.assertFalse(self.worker.mock_calls)
        self.assertEqual(jobs.list_jobs(), [])

    def test_invalid_or_already_complete_board_never_calls_the_model_or_returns_partial_notes(self):
        req = dict(kind="action", consent=True, expected_provider="gemini", seconds=20, segment_prompts=["拿起", "放下"])
        for change in (dict(action_logic=False), dict(seconds=15), dict(seconds=30), dict(shot_actions=["one"]),
                       dict(segment_prompts=["a", " "]), dict(segment_prompts=["a", 1]), dict(shot_states=["a"]),
                       dict(shot_states=["开场", "手中", "桌面"], shot_actions=["抓稳", "轻放"])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                drafts.generate(req | change)
        self.model.assert_not_called()
        complete = dict(shot_actions=["稳稳拿起", "平稳放下"], shot_states=["空手", "手中", "桌面"])
        for change in (dict(shot_actions=["错位"]), dict(shot_states=["", "手中", "桌面"]), dict(prompt="override"),
                       dict(shot_actions=["<d>台词</d>", "调整"]), dict(shot_states=["x", None, "z"]),
                       dict(shot_states=["x", "＠图片 １", "z"]), dict(shot_actions=["a\nb", "c"])):
            self.model.return_value = json.dumps(complete | change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                drafts.generate(req)
        self.model.return_value = json.dumps(complete)
        self.assertEqual(drafts.generate(req), complete)
        self.assertFalse(self.worker.mock_calls)

    def test_ai_shot_constraints_validated_independently_and_scoped_to_the_correct_clip(self):
        notes = ["量杯保持直立", "只在碗上方倾斜", "碗里只留一份"]
        states = ["手空", "已拿稳", "已倒完", "手空"]
        req = dict(self.base, segmented=True, seconds=30)
        for values in [notes, None, ["a", "bad <Video 7>", "c"], ["wrong count"]]:
            self.model.return_value = json.dumps(dict(segments=[BASE, REF, REF], shot_actions=values, shot_states=states))
            result = jobs.run_rewrite(req)
            self.assertEqual(result["shot_states"], states)
            self.assertIn("shot_actions", self.model.call_args.args[2])
            self.assertEqual(len(result["segments"]), 3)
            if values == notes:
                self.assertEqual(result["shot_actions"], notes)
            else:
                self.assertIn("action_warning", result)
                self.assertNotIn("shot_actions", result)
        parts = [segment["prompt"] for segment in result["segments"]]
        job = jobs.submit_video_job(dict(req, segment_prompts=parts, shot_actions=notes, shot_states=states))
        graph = self.worker.queue_prompt.call_args.args[1]
        actual = graph[workflows.N_COND]["inputs"]["prompt"]
        self.assertEqual(actual.count(notes[0]), 1)
        self.assertNotIn(notes[1], actual)
        self.assertNotIn(notes[2], actual)
        self.assertIn(job["segments"][0]["action_cue"], actual)
        self.assertEqual([p["prompt"] for p in job["segments"]], parts)
        self.assertEqual([p["action_note"] for p in job["segments"]], notes)

    def test_cli_check_only_text_without_provider_asset_import_or_worker(self):
        output = io.StringIO()
        with redirect_stdout(output):
            status = cli.main(["video", "--check-actions", "--prompt", "She hands him the book.",
                               "--action-notes", "只有一本书", "--image", "nonexistent.png"])
        self.assertEqual(status, 0)
        result, = json.loads(output.getvalue())["shots"]
        self.assertIn("handoff", result["cue"])
        self.assertIn("只有一本书", result["cue"])
        self.assertEqual(self.worker.mock_calls, [])
        self.model.assert_not_called()
        self.assertFalse(jobs.list_assets())

    def test_project_preserves_only_typed_action_settings_and_sanitizes_old_sources(self):
        for enabled, notes in ((True, "保持盒子直立"), (False, "")):
            inputs = ["text", None, "story", 30, [], None, None, None, True, True, "红盒", ["actions", enabled, notes]]
            source = json.dumps(inputs, ensure_ascii=False, separators=(",", ":"))
            draft = dict(version=1, mode="text", media={"video": {"prompt": "story"}}, segmented=True,
                         longTake=True, actionLogic=enabled, values={"continuityNotes": "红盒", "actionNotes": notes,
                                                                   "secondsNumberInput": "30"},
                         storyboard={"source": source, "shot_actions": ["左手拿稳", "放上托盘", "空手离开"],
                                     "segments": [{"prompt": "shot", "seconds": 10}] * 3})
            restored = portable_draft.sanitize_sources(draft, {})
            self.assertEqual(restored["storyboard"], draft["storyboard"])
            draft["actionLogic"] = not enabled
            self.assertEqual(portable_draft.sanitize_sources(draft, {})["storyboard"]["source"], "stale")
            draft["storyboard"]["shot_actions"] = ["<Audio 2>", "", ""]
            with self.assertRaises(ValueError):
                portable_draft.collect(draft)
