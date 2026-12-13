"""Story IDs and speech stay stable while each graph receives only its own cast."""
import json
import unittest
from unittest.mock import Mock, patch

from h3_studio import (config, drafts, jobs, media, performance, reference_check, rewriter,
                       sequence, storyboard, workflows)
from tests import test_cast as fixture
from tests.test_storyboard import REF


class TestPerformance(unittest.TestCase):
    def setUp(self):
        case = fixture.TestCast()
        self.addCleanup(case.doCleanups)
        case.setUp()
        config.save_config({"rewriter": {"gemini": {"api_key": "fake"}}})
        self.req = dict(case.request, seconds=30, segmented=True, cast_roles=[{"role": "lead"}] * 3,
                        segment_prompts=["<Picture 2> 手持花束，站在 <Picture 4> 门口。",
                                         "<Picture 1> 和 <Picture 3> 坐在桌前，<Picture 8>。", "桌上留着花束。"],
                        shot_cast=[[dict(subject=2, action="双手递出花束", dialogue="你好。")],
                                   [dict(subject=3, dialogue="花真好看。"), dict(subject=1, action="点头")], []])
        self.assets = {r["id"]: dict(r, name=r["id"]) for r in jobs.list_assets()}
        self.worker = Mock()
        self.worker.upload_file.side_effect = lambda *args, **kwargs: kwargs["remote_name"]

    def create(self, **changes):
        req = dict(self.req, **changes)
        return sequence.create_job(req, config.load_config(), "https://worker.invalid",
                                   *jobs.resolve_video_inputs(req), 30, (848, 480))

    def render(self, job, i):
        self.worker.reset_mock()
        for k in range(i):
            name = f"prior-{k}.mp4"
            (config.OUTPUTS_DIR / name).write_bytes(b"prior")
            job["segments"][k]["file"] = name
        with patch.object(media, "make_segment_tail"), patch.object(media, "extract_last_frame"):
            graph, *_ = sequence.build_workflow(dict(job, segment_index=i), self.assets, self.worker)
        return graph, graph[workflows.N_COND]["inputs"]["prompt"]

    def test_real_graph_filters_views_voices_and_keeps_continuation_after_scene(self):
        job = self.create()
        actual = reference_check._take(self.req, self.assets)["shot_references"]
        self.assertEqual(actual[0], ["<Picture 2>", "<Picture 4>", "<Picture 7>", "<Audio 1>", "<Audio 3>"])
        self.assertEqual(actual[2], ["<Picture 4>", "<Audio 1>"])
        graph, first = self.render(job, 0)
        self.assertEqual([graph["ri" + str(i)]["inputs"]["image"] for i in range(3)],
                         ["second.png", "scene.png", "outfit.png"])
        self.assertNotIn("ri3", graph)
        self.assertEqual(graph["ra1"]["inputs"]["audio"], "other_voice.wav")
        self.assertEqual(self.worker.upload_file.call_count, 5)
        self.assertIn("Match <Subject 2> to <Picture 1>", first)
        self.assertIn("站在 <Picture 2>", first)
        self.assertIn("<Picture 3> for the outfit, <Audio 2> for the voice", first)
        self.assertIn("<Subject 2> speaks once: <d>[Chinese] 你好。</d>", first)
        self.assertNotIn("黑色短发", first)
        self.assertIn("递出花束", first)
        self.assertIn("<Picture 4>", job["segments"][0]["prompt"])
        graph, second = self.render(job, 1)
        self.assertIn("<Picture 6> is the last frame", second)
        self.assertIn("桌前，<Picture 6>", second)
        self.assertEqual(graph["ri1"]["inputs"]["image"], "third.png")
        self.assertNotIn("红色围巾", second)
        self.assertNotIn("你好", second)
        graph, empty = self.render(job, 2)
        self.assertIn("Empty cutaway", empty)
        self.assertIn("<Picture 2> is the last frame", empty)
        self.assertNotIn("ri2", graph)
        self.assertNotIn("ra1", graph)
        self.assertNotIn("<Subject", empty)
        self.assertEqual(sequence.fork_plan(job)["shot_cast"], self.req["shot_cast"])

    def test_first_cutaway_no_static_refs_and_unspecified_following(self):
        job = self.create(character_id="third", co_star_ids=["other"], cast_roles=[{"role":"lead"}] * 2,
                          tray=[], prompt="风吹过花园", segment_prompts=["空无一人的庭院", "两人入场", "互相问好"],
                          shot_cast=[[], None, None])
        graph, text = self.render(job, 0)
        self.worker.upload_file.assert_not_called()
        self.assertNotIn("ri0", graph)
        self.assertNotIn("ReferenceToVideo", graph[workflows.N_COND]["class_type"])
        self.assertNotIn("<Subject", text)
        graph, second = self.render(job, 1)
        self.assertEqual(graph["ri1"]["inputs"]["image"], "other.png")
        self.assertIn("<Subject 2>", second)

    def test_original_speech_once_retake_and_manual_override_conflicts_rejected(self):
        req = dict(self.req, segment_prompts=["<Subject 2> 说「你好。」", "两人交谈", "特写"])
        job = self.create(**req)
        self.assertEqual(self.render(job, 0)[1].count("你好。"), 1)
        for text in ("<Picture 1> 出镜", "<Audio 2> 说话", "对比 <Picture 5>", "<Subject 1> 接信", "他说「不行。」"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "第 1 段"):
                sequence.validate_part_prompt(job, 0, text, self.assets)
        for text in ("<Subject 1> 说「花真好看。」", "(S1) speaks: <d>[Chinese] 花真好看。</d>"):
            with self.assertRaisesRegex(ValueError, "说话人"):
                sequence.validate_part_prompt(job, 1, text, self.assets)
        self.assertIn("红色围巾", sequence.validate_part_prompt(job, 0, "向前挥手", self.assets))
        self.assertNotIn("黑色短发", sequence.validate_part_prompt(job, 0, "向前挥手", self.assets))

    def test_no_unapproved_bindings_or_number_changes(self):
        default = self.req["shot_cast"]
        for raw in (False, [], default[:1], ["2", None, None], [None, [None], []],
                    *([[entry], None, None] for entry in [
                        {"subject": False}, {"subject": 4}, {"subject": 1, "voice_id": "audio"},
                        {"subject": 2, "dialogue": "<d>wrong</d>"}, {"subject": 2, "action": "＠图片３"},
                        {"subject": 2, "action": "x" * 121},
                    ]), [[{"subject": 2}, {"subject": 2}], None, None]):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.create(shot_cast=raw)
        with self.assertRaisesRegex(ValueError, "未出场"):
            self.create(shot_cast=[[], None, None])
        with self.assertRaisesRegex(ValueError, "未出场"):
            reference_check._take(dict(self.req, shot_cast=[[], None, None]), self.assets)

    def test_text_only_assignment_locks_existing_and_rejects_changed_speaker_and_silent_scenes(self):
        story = "@图片2 说「你好。」 @图片3 说「花真好看。」"
        req = dict(self.req, kind="casting", prompt=story, tray=[], consent=True, expected_provider="gemini",
                   shot_cast=[None, self.req["shot_cast"][1], []], segment_prompts=["<Picture 2> 说「你好。」",
                                                                                 "花束被接住", "花束在桌上"])
        answer = {"shot_cast":[self.req["shot_cast"][0], [{"subject":1, "action":"不应写入"}], None]}
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(answer)) as call:
            data = drafts.generate(req)
            self.assertEqual(data["shot_cast"], self.req["shot_cast"])
            parts = call.call_args.args[3]
            self.assertEqual([k for k,_ in parts], ["text"])
            message = parts[0][1]
            self.assertIn("黑色短发", message)
            for private in ("本地主角", "不应写入", "lead_voice", "second.png", "fake"):
                self.assertNotIn(private, message)
            with self.assertRaisesRegex(ValueError, "说话人"):
                drafts.generate(dict(req, prompt=story.replace("@图片2", "@图片1")))
            with self.assertRaisesRegex(ValueError, "无对白"):
                drafts.generate(dict(req, prompt="无对白"))
            with self.assertRaisesRegex(ValueError, "已有出场"):
                drafts.generate(dict(req, shot_cast=self.req["shot_cast"]))
            self.assertEqual(call.call_count, 3)

    def test_ai_storyboard_single_call_supplies_editable_assignments_and_preserves_quotes(self):
        req = dict(self.req, prompt="@图片2 说「早上好！」。", seconds=20)
        tagged, chosen, task, _ = jobs.resolve_video_inputs(req)
        first = dict(REF, subject_definitions="<Subject 2> from <Picture 2>.",
                     detailed_description="(S2) speaks: <d>[Chinese] 早上好！</d>")
        answer = dict(segments=[first, REF], shot_cast=[[dict(subject=2, dialogue="早上好！")], [dict(subject=1)]])
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(answer)) as call:
            result = storyboard.rewrite_storyboard(config.load_config(), tagged, chosen, task, 20)
            self.assertEqual(result["shot_cast"], answer["shot_cast"])
            self.assertEqual(call.call_count, 1)
            self.assertIn("shot_cast", call.call_args.args[2])
            self.assertIn("only in clips", call.call_args.args[3][0][1])
            call.return_value = json.dumps(dict(answer, shot_cast=[[], []]))
            with self.assertRaisesRegex(ValueError, "未出场"):
                storyboard.rewrite_storyboard(config.load_config(), tagged, chosen, task, 20)
            call.return_value = json.dumps(dict(segments=[first, REF]))
            result = storyboard.rewrite_storyboard(config.load_config(), tagged, chosen, task, 20)
            self.assertIn("cast_warning", result)
            self.assertNotIn("shot_cast", result)

    def test_turn_order_two_bound_voices_one_appearance_per_person(self):
        turns = [dict(subject=1, action="伸手", dialogue="有票吗？"),
                 dict(subject=2, action="点头", dialogue="还有。"),
                 dict(subject=1, action="扫码", dialogue="两张。")]
        job = self.create(segment_prompts=["两人买票", "进入大厅", "灯光特写"], shot_cast=[turns, None, []])
        graph, prompt = self.render(job, 0)
        self.assertEqual(graph["ra1"]["inputs"]["audio"], "lead_voice.wav")
        self.assertEqual(graph["ra2"]["inputs"]["audio"], "other_voice.wav")
        self.assertNotIn("ra3", graph)
        self.assertNotIn("third.png", str(graph))
        self.assertEqual(prompt.count("Match <Subject 1>"), 1)
        self.assertIn("Only these performers appear in this interval: <Subject 1>, <Subject 2>.", prompt)
        self.assertEqual(performance.speech(prompt),
                         [(1, "有票吗？"), (2, "还有。"), (1, "两张。")])
        self.assertLess(prompt.index("点头"), prompt.index("扫码"))
        self.assertEqual(sequence.fork_plan(job)["shot_cast"][0], turns)
        self.assertIn("Turn 3.", prompt)
        words = '<Picture 1> 问「有票吗？」 人物 2 回答“还有。” (S1) replies: <d>[Chinese] 两张。</d>'
        prompt = sequence.validate_part_prompt(job, 0, words, self.assets)
        job["segments"][0]["prompt"] = prompt
        rendered = self.render(job, 0)[1]
        self.assertIn("Spoken line 3 belongs only to <Subject 1>", rendered)
        for line in turns:
            self.assertEqual(rendered.count(line["dialogue"]), 1)
        for changed in (words.replace("(S1)", "(S2)"), words.replace("两张。", "一张。"),
                        words.replace("还有。","还有！"), words.split("(S1)")[0]):
            with self.assertRaisesRegex(ValueError, "说话人"):
                sequence.validate_part_prompt(job, 0, changed, self.assets)

    def test_extraction_requires_unambiguous_attribution_and_preserves_silent_listeners(self):
        original = '<Picture 2> 问「我们看默片吗？」 <Picture 1> 保持沉默。门口写着“剧场”。'
        existing = [None, None, []]
        req = dict(self.req, shot_cast=existing,
                   segment_prompts=[original, '他说「出发。」 <Picture 1> 回答“好。”', "门口特写"])
        with patch.object(rewriter, "_http_json") as call, patch.object(jobs, "COMFY") as worker:
            result = drafts.extract_dialogue(req)
            self.assertEqual(result["shot_cast"], [[dict(subject=2, dialogue="我们看默片吗？"),
                                                       dict(subject=1), dict(subject=3)], None, []])
            self.assertEqual(result["filled"], [1])
            self.assertEqual(result["unclear"], [2])
            self.assertEqual(existing, [None, None, []])
            for text in ('她说「早！」', '「走吧。」', '<Picture 3> 说「在这。」', '海报写着「开门」。'):
                with self.assertRaisesRegex(ValueError, "说话人"):
                    performance.extract([text], [None], 2)
            call.assert_not_called()
            worker.upload_file.assert_not_called()

    def test_silence_is_scoped_to_one_listener_when_explicit(self):
        cue = '<Subject 1> 说「我不说话了。」 <Subject 2> 一直不说话。'
        first, second = dict(subject=1, dialogue="我不说话了。"), dict(subject=2, dialogue="好。")
        performance.check_speech(cue, [first, dict(subject=2)], 0)
        for text in ("人物 2 保持沉默", "<Subject 2>不出声", "(S2) remains silent"):
            performance.check_speech(text, [first], 0)
            with self.assertRaisesRegex(ValueError, "人物 2"):
                performance.check_speech(text, [first, second], 0)
        with self.assertRaisesRegex(ValueError, "无对白"):
            performance.check_speech("本段无对白，只有脚步声", [first], 0)
        with self.assertRaisesRegex(ValueError, "说话人未出场"):
            performance.check_speech("(S2) replies: <d>[English] Yes.</d>", [dict(subject=1)], 0)

    def test_ai_casting_keeps_repeated_speaker_and_rejects_unapproved_extra_turn(self):
        story = "@图片1 问「几点？」 @图片2 回答「三点。」 @图片1 追问「下午？」"
        rows = [dict(subject=1, dialogue="几点？"),dict(subject=2, dialogue="三点。"),dict(subject=1, dialogue="下午？")]
        req = dict(self.req, kind="casting", consent=True, prompt=story, expected_provider="gemini",
                   segment_prompts=["路上交谈", "上车", "车站特写"], shot_cast=[None, [dict(subject=2)], []])
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps({"shot_cast":[rows,None,None]})) as call:
            response = drafts.generate(req)
            self.assertEqual(response["shot_cast"], [rows, [dict(subject=2)], []])
            self.assertIn("several turns", call.call_args.args[2])
            for bad in (rows[::-1], rows[:2], rows + [dict(subject=2, dialogue="新增")],
                        [*rows[:2], dict(rows[2], subject=2)]):
                call.return_value = json.dumps({"shot_cast":[bad, None, None]})
                with self.assertRaisesRegex(ValueError, "说话人"):
                    drafts.generate(req)

    def test_turn_limits_and_duplicate_empty_slots(self):
        rows = [dict(subject=1, action="点头 " + str(n)) for n in range(performance.MAX_TURNS)]
        self.assertEqual(performance.plan([rows], 1, 1), [rows])
        with self.assertRaisesRegex(ValueError, "轮"):
            performance.plan([rows + [dict(subject=1, dialogue="结束")]], 1, 1)
        with self.assertRaisesRegex(ValueError, "空白"):
            performance.plan([[dict(subject=1), dict(subject=1, action="挥手"), dict(subject=1)]], 1, 1)

    def test_silence_in_later_cut_does_not_mute_the_conversation_or_other_performer(self):
        a = dict(subject=1, dialogue="早上好！")
        b = dict(subject=2, dialogue="早。")
        shots = [[a, dict(subject=2)], [b, dict(subject=1)], []]
        story = ("@图片1 说「早上好！」 @图片2 只点头，保持沉默。\n"
                 "@图片2 回答「早。」 @图片1 微笑，不说话。\n空镜，无对白。")
        req = dict(self.req, kind="casting", prompt=story, consent=True, expected_provider="gemini",
                   segment_prompts=["见面", "回应", "窗外"], shot_cast=[None] * 3)
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(dict(shot_cast=shots))):
            self.assertEqual(drafts.generate(req)["shot_cast"], shots)
            for changed, reason in (("全片无对白。\n" + story, "故事要求无对白"),
                                    ("只拍空镜，无对白。", "故事要求无对白"),
                                    (story.replace("只点头，保持沉默", "全程沉默"), "人物 2"),
                                    (story.replace("@图片1 微笑，不说话", "本段没有人说话"), "第 2 段"),
                                    (story.replace("@图片1 微笑，不说话", "@图片2 不说话"), "第 2 段人物 2")):
                with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, reason):
                    drafts.generate(dict(req, prompt=changed))
            with self.assertRaisesRegex(ValueError, "第 1 段"):
                drafts.generate(dict(req, segment_prompts=["无人说话", "回应", "窗外"]))
            # A free-form synopsis has no reliable line-to-shot mapping.
            self.assertEqual(drafts.generate(dict(req, prompt=story.replace("\n", " ")))["shot_cast"], shots)

    def test_explicit_actor_shorthand_checks_actions_without_interpreting_spoken_words(self):
        job = self.create()
        for absent in ("人物 1", "人物1", "(S1)", "(s1)"):
            with self.subTest(absent=absent), self.assertRaisesRegex(ValueError, "第 1 段.*未出场"):
                sequence.validate_part_prompt(job, 0, absent + " 递来信封", self.assets)
            with self.assertRaisesRegex(ValueError, "第 1 段.*未出场"):
                performance.plan([[dict(subject=2, action="把信递给" + absent)]], 1, 3)
            with self.assertRaisesRegex(ValueError, "第 3 段.*未出场"):
                reference_check._take(dict(self.req, segment_prompts=["挥手", "取信", absent + " 拆信"]), self.assets)
        prompt = "人物 2 说「人物 1 呢？」 (S4) is an envelope."
        shot = [dict(subject=2, dialogue="人物 1 呢？")]
        performance.validate_shot(prompt, shot, job["cast_slots"], 0)
        self.assertEqual(performance.project(prompt, shot, job["cast_slots"], 0), prompt)
        # Persistent notes describe the entire story, even if one actor has left the scene.
        job["continuity_notes"] = "人物 1 穿白色外套，人物 2 系红围巾。"
        self.assertIn(job["continuity_notes"], self.render(job, 2)[1])

    def test_large_cast_library_fits_solo_shots_and_blocks_an_overfull_shot_before_upload(self):
        jobs.set_character_profile("third", "第三位", "短发", views={"left":"extra", "right":"more", "full":"other"},
                                   voice_id="music")
        self.assets = {r["id"]: dict(r, name=r["id"]) for r in jobs.list_assets()}
        req = dict(self.req, prompt="相遇与告别", tray=["scene", "extra_audio"], segment_prompts=[
            "<Picture 1> 与 <Picture 2> 见面", "<Picture 3> 走到 <Picture 4> 前", "空镜"],
            shot_cast=[[dict(subject=1), dict(subject=2)], [dict(subject=3)], []])
        data = jobs.resolve_video_inputs(req, include_tail=False)
        self.assertEqual([len(data[1][k]) for k in ("image", "audio")], [10, 4])
        report = reference_check._take(req, self.assets)
        job = sequence.create_job(req, config.load_config(), "https://worker.invalid", *data, 30, (848, 480))
        for index, usage in enumerate(report["shot_usage"]):
            graph, prompt = self.render(job, index)
            self.assertEqual(sum(k.startswith(("ri", "ra")) for k in graph), usage["peak_files"])
            if index:
                self.assertIn(usage["tail_label"] + " is the last frame", prompt)
            self.assertEqual("music.wav" in str(graph), index == 1)
            self.assertIn("extra_audio.wav", str(graph))
        for tray, n, reason in ((req["tray"], 2, "参考图"), (["extra_audio"], 1, "音频")):
            shots = list(req["shot_cast"])
            shots[n - 1] = None
            wrong = dict(req, tray=tray, segment_prompts=["见面", "讨论", "空镜"],
                         shot_cast=shots, colab_url="https://worker.invalid")
            with self.assertRaisesRegex(ValueError, f"第 {n} 段.*" + reason):
                reference_check._take(wrong, self.assets)
            with patch.object(jobs, "COMFY") as worker, self.assertRaisesRegex(ValueError, f"第 {n} 段.*" + reason):
                jobs.submit_video_job(wrong)
            self.assertFalse(worker.mock_calls)
            self.assertFalse(jobs.list_jobs())

    def test_worker_does_not_require_audio_nodes_for_actors_who_never_appear(self):
        req = dict(prompt="单人", tray=[], shot_cast=[[dict(subject=3)], [], []],
                   segment_prompts=["站在窗前", "桌上花束", "窗外"])
        job = self.create(**req)
        with patch.object(jobs.COMFY, "ensure_video_support") as support:
            jobs._check_series_worker(job, True)
            self.assertFalse(support.call_args.kwargs["audio"])
            job["shot_cast"][2] = [dict(subject=2)]
            jobs._check_series_worker(job, True)
            self.assertTrue(support.call_args.kwargs["audio"])
            jobs._check_series_worker(dict(job, retake_only=True), True)
            self.assertFalse(support.call_args.kwargs["audio"])
