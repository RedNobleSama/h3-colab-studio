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
