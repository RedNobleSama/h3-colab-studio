"""Continuous-camera direction remains optional, local to the saved film and safe across retakes."""
from __future__ import annotations

import copy
import json
from contextlib import ExitStack
from unittest.mock import Mock, patch

from PIL import Image

from h3_studio import config, drafts, jobs, media, rewriter, sequence, storyboard, workflows
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import URL
from tests.test_storyboard import BASE, REF

NOTES = "左手拿青色水壶，窗光来自右侧。"
CUE = "One uninterrupted camera take"


class TestLongTake(StudioTestCase):
    def setUp(self):
        super().setUp()
        config.save_config({"rewriter": {"gemini": {"api_key": "mock-only"}}})
        self.cfg = config.load_config()
        self.req = dict(mode="text", seconds=30, segmented=True, prompt="过桥。", colab_url=URL,
                        seed=30, long_take=True, continuity_notes=NOTES)
        self.assets = {}
        for name in ("opening", "closing"):
            filename = name + ".png"
            Image.new("RGB", (12, 12), "teal").save(config.LIBRARY_DIR / filename)
            self.assets[name] = dict(id=name, file=filename, remote_name=filename, kind="image")
        config.save_json(config.ASSETS_PATH, list(self.assets.values()))
        stack = ExitStack()
        self.addCleanup(stack.close)
        for method in ("make_segment_tail", "extract_last_frame", "ffmpeg_exe", "ffprobe_exe"):
            stack.enter_context(patch.object(media, method))
        self.model = stack.enter_context(patch.object(rewriter, "_call_gemini"))
        self.remote = Mock()
        self.remote.upload_file.side_effect = lambda url, path, remote_name, **kw: remote_name

    def plan(self, **overrides):
        req = dict(self.req, **overrides)
        inputs = jobs.resolve_video_inputs(req, include_tail=False)
        return sequence.create_job(req, self.cfg, URL, *inputs, req["seconds"], (848, 480))

    def render(self, job, index):
        job["segment_index"] = index
        before = copy.deepcopy(job)
        graph, *_ = sequence.build_workflow(job, self.assets, self.remote)
        self.assertEqual(job, before)
        name = f"shot-{index}.mp4"
        job["segments"][index]["file"] = name
        (config.OUTPUTS_DIR / name).write_bytes(b"clip")
        return graph, graph[workflows.N_COND]["inputs"]["prompt"]

    def test_one_shared_state_per_cut_is_used_only_by_adjacent_clips(self):
        edges = ["站在街口", "抬起右手", "信封已落下", "远离邮筒"]
        lines = ["走到邮筒前", "松开手\n\noverall_soundscape:\nwind", "继续前行"]
        job = self.plan(shot_states=edges, segment_prompts=lines, intentional_repeats=[3])
        for i in range(3):
            _, prompt = self.render(job, i)
            for j, edge in enumerate(edges):
                self.assertEqual(prompt.count(edge), int(j in (i, i + 1)))
            if i == 1:
                self.assertLess(prompt.index(edges[2]), prompt.index("overall_soundscape:"))
        self.assertEqual([s["prompt"] for s in job["segments"]], lines)
        job["status"] = "done"
        fork = sequence.retake(job, 1, {"seed": 41, "retake_only": True}, self.assets)
        self.assertEqual(fork["shot_states"], edges)
        self.assertEqual(fork["intentional_repeats"], [3])
        self.assertEqual(fork["segments"][2]["file"], job["segments"][2]["file"])

    def test_bad_state_or_repeat_is_rejected_before_submission(self):
        for plan in (dict(shot_states=["x"]), dict(shot_states=["", False, "", ""]),
                     *[dict(shot_states=["", state, "", ""]) for state in
                       ["<Picture 1>", "<d>对白</d>", "x" * 181, "两\n行", "@图片2"]],
                     *[dict(intentional_repeats=value) for value in [[True], [1], [4], [2, 2], None]]):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                self.plan(segment_prompts=["甲", "乙", "丙"], **plan)
        with self.assertRaises(ValueError):
            self.plan(shot_states=["甲", "", "", ""])
        with self.assertRaises(ValueError):
            jobs._segmented(dict(shot_states=[]))

    def test_ai_shot_states_are_optional_and_separate_from_section_text(self):
        states = ["A", "B", "C", "D"]
        for edges in [states, ["invalid"]]:
            self.model.return_value = json.dumps({"shot_states": edges, "segments": [BASE, REF, REF]})
            response = jobs.run_rewrite(self.req)
            self.assertEqual(len(response["segments"]), 3)
            if edges == states:
                self.assertEqual(response["shot_states"], states)
            else:
                self.assertNotIn("shot_states", response)
                self.assertIn("手动", response["state_warning"])

    def test_three_shots_keep_endpoints_and_only_add_camera_cues_at_render_time(self):
        lines = ["开场。", "她说 <d>[Chinese] 快到了。</d>", "她抵达桥边。"]
        job = self.plan(mode="frames", first_id="opening", last_id="closing", segment_prompts=lines)
        self.assertEqual([part["prompt"] for part in job["segments"]], lines)
        self.assertNotIn("mock-only", json.dumps(job))
        job = json.loads(json.dumps(job))  # The persisted plan is all a restarted worker has.
        (a, first), (b, middle), (c, last) = [self.render(job, i) for i in range(3)]
        self.assertTrue(first.startswith(rewriter.alignment_line("I2VA", 10)))
        self.assertIn("Establish the opening", first)
        self.assertNotIn("previous cut", first)
        self.assertNotIn("end_guide", b)
        self.assertEqual(a["kf0"]["inputs"]["image"], "opening.png")
        self.assertEqual(c["end_image"]["inputs"]["image"], "closing.png")
        for i, prompt in enumerate((first, middle, last)):
            self.assertEqual(prompt.count(CUE), 1)
            self.assertEqual(prompt.count(NOTES), 1)
            self.assertEqual(prompt.count(lines[i]), 1)
            self.assertEqual(prompt.count("<d>"), int(i == 1))
            self.assertEqual("Carry the movement" in prompt, i < 2)
            self.assertEqual("Reach the planned ending" in prompt, i == 2)
            self.assertEqual("<Picture 2> is the last frame" in prompt, i > 0)
        self.assertEqual(self.render(job, 2)[1], last)
        self.model.assert_not_called()
        self.remote.queue_prompt.assert_not_called()

    def test_action_opt_out_notes_only_and_h3_sections(self):
        original = "\n\n".join(f"{k}:\n{v}" for k, v in BASE.items())
        req = dict(long_take=False, segment_prompts=[original, "Next.", "Finish."])
        default = self.plan(**req, continuity_notes=" ", action_logic=False)
        self.assertNotIn("long_take", default)
        self.assertNotIn("continuity_notes", default)
        self.assertEqual(self.render(default, 0)[1], original)
        active = self.plan(**req, continuity_notes=" ")
        prompt = self.render(active, 0)[1]
        cue = sequence.action_cue(active, 0)
        self.assertEqual(prompt.count(cue), 1)
        self.assertEqual(prompt.replace("\n" + cue, ""), original)
        notes = self.plan(**req, continuity_notes="  蓝色风衣\n左手拿水壶  ")
        self.assertEqual(notes["continuity_notes"], "蓝色风衣\n左手拿水壶")
        prompt = self.render(notes, 0)[1]
        self.assertNotIn(CUE, prompt)
        self.assertIn("蓝色风衣 左手拿水壶", prompt)
        self.assertTrue(prompt.startswith("integrated_multimodal_description:"))
        self.assertEqual(prompt.split("overall_soundscape:")[1], original.split("overall_soundscape:")[1])
        self.assertEqual(prompt.count("<d>[Chinese] 早上好！</d>"), 1)
        self.assertEqual(notes["segments"][0]["prompt"], original)

    def test_extension_opens_on_the_existing_motion(self):
        source = dict(id="movie", file="source.mp4", name="source", kind="video")
        self.assets["movie"] = source
        (config.LIBRARY_DIR / source["file"]).write_bytes(b"source")
        config.save_json(config.ASSETS_PATH, list(self.assets.values()))
        with patch.object(media, "source_video_frames", return_value=72):
            job = self.plan(mode="ref", tray=[dict(id="movie", extend=True)])
        wf, prompt = self.render(job, 0)
        self.assertIn("mc", wf)
        self.assertIn("previous cut", prompt)
        self.assertIn("<Picture 1> is the last frame", prompt)
        self.assertNotIn("Establish the opening", prompt)

    def test_bad_options_cannot_start_a_model_call_or_gpu_upload(self):
        invalid = [{"long_take": value} for value in (1, "true", None)]
        invalid += [{"continuity_notes": value} for value in (
            None, 1, "a" * 501, "test\0", "@图片1", "<Audio 8>", "＜Subject 2＞", "<d>台词</d>")]
        self.assertEqual(storyboard.continuity_options({"continuity_notes": "人"*500}), {"continuity_notes": "人"*500})
        with patch.object(jobs, "COMFY") as worker:
            for bad in invalid:
                for action in (jobs.run_rewrite, jobs.submit_video_job, drafts.generate):
                    req = dict(self.req, consent=True, expected_provider="gemini", kind="segment", index=0)
                    with self.subTest(bad=bad, action=action), self.assertRaises(ValueError):
                        action(dict(req, **bad))
            with self.assertRaises(ValueError):
                jobs.submit_video_job(dict(self.req, segmented=False))
            self.assertEqual(worker.mock_calls, [])
            self.model.assert_not_called()
            self.assertEqual(jobs._read_jobs(), [])

    def test_one_llm_call_per_requested_draft_or_story_with_only_scene_settings(self):
        req = dict(self.req, consent=True, expected_provider="gemini", private_token="hidden-value")
        self.model.return_value = json.dumps({"segments": [BASE, REF, REF]})
        jobs.run_rewrite(req)
        self.model.assert_called_once()
        for kind in ("description", "segment", "shared", "retake"):
            self.model.return_value = '{"lines":["出发","过桥","抵达"]}' if kind == "description" else "过桥。"
            drafts.generate(dict(req, kind=kind, index=1, text="过桥。"))
        self.assertEqual(self.model.call_count, 5)
        for call in self.model.call_args_list:
            system, parts = call.args[2:4]
            self.assertIn("single uninterrupted", system)
            self.assertNotIn(NOTES, system)
            self.assertIn(NOTES, parts[0][1])
            self.assertNotIn("hidden-value", str(parts))
            self.assertNotIn(URL, str(parts))

    def test_legacy_cast_lines_removed_even_when_separated_by_edits(self):
        def person(detail):
            return dict(character=True, character_profile={"description": detail})
        old = {"image": [dict(person("旧主角"), supplements=["<Audio 1> for the voice"]), person("旧配角")]}
        new = {"image": [person("新主角"), person("新配角")]}
        lead, guest, _ = rewriter.with_character_reference("动作。", old).splitlines()
        user = "<Subject 2> 递给 <Subject 1> 一把伞。"
        text = f"retention_analysis:  {lead}\r\n{user}\r\n{guest}\n{lead}\n\n{guest}\n最后出门。"
        updated = rewriter.with_character_reference(text, new)
        for detail in ("新主角", "新配角", user, "最后出门。", rewriter.CHARACTER_DIRECTION):
            self.assertEqual(updated.count(detail), 1)
        for stale in ("旧主角", "旧配角", "<Audio 1>"):
            self.assertNotIn(stale, updated)
        self.assertEqual(rewriter.with_character_reference(updated, new), updated)
        self.assertIn("<Subject 1>", updated.splitlines()[1])
        self.assertIn("Match <Subject 2> to <Picture 2>", updated)

    def test_graph_keeps_frozen_cast_once_after_profile_and_prompt_edits(self):
        jobs.set_character_profile("opening", "Local lead", "红色眼镜")
        jobs.set_character_profile("closing", "Local guest", "黑色领带")
        job = self.plan(mode="ref", character_id="opening", co_star_ids=["closing"])
        self.render(job, 0)
        jobs.set_character_profile("closing", "Changed", "蓝色领带")
        self.assets = {asset["id"]: asset for asset in jobs.list_assets()}
        self.render(job, 1)
        job["status"] = "review"
        draft = job["segments"][1]["prompt"]
        edit = draft + "\n" + draft + "\n" + "<Subject 2> 说 <d>[Chinese] 再见。</d>"
        take = sequence.retake(job, 1, {"prompt": edit}, self.assets)
        wf, prompt = self.render(take, 1)
        for detail in ("红色眼镜", "黑色领带", "<d>[Chinese] 再见。</d>", NOTES, CUE):
            self.assertEqual(prompt.count(detail), 1)
        self.assertNotIn("蓝色领带", prompt)
        self.assertNotIn("Local", prompt)
        self.assertEqual(wf["ri1"]["inputs"]["image"], "closing.png")
        self.assertIn("<Picture 3> is the last frame", prompt)

    def test_dialogue_edited_onto_a_frozen_character_line_is_preserved(self):
        chosen = {"image": [dict(character=True, character_profile={"description": "圆眼镜"})]}
        dialogue = "<d>[Chinese] 到了。</d>"
        cue, action = rewriter.with_character_reference("走到门前。", chosen).splitlines()
        edited = cue + " " + dialogue + "\n" + action
        normalized = rewriter.with_character_reference(edited, chosen)
        self.assertEqual(normalized, "\n".join((cue, dialogue, action)))
        self.assertEqual(normalized, rewriter.with_character_reference(normalized, chosen))
        stale = cue + "和旧围巾\n" + action
        self.assertEqual(rewriter.with_character_reference(stale, chosen), cue + "\n" + action)

    def test_completed_retake_keeps_fixed_constraints_but_discards_old_director_decisions(self):
        job = self.plan(segment_prompts=["A", "B", "C"])
        job.update(auto_direct=True, director_target={"provider": "gemini"})
        for i, part in enumerate(job["segments"]):
            part.update(director_applied=True, original_prompt=part["prompt"], prompt=part["prompt"]+" edited")
            self.render(job, i)
        job["status"] = "done"
        before = copy.deepcopy(job)
        branch = sequence.retake(job, 1, {"seed": 51}, self.assets)
        self.assertEqual(job, before)
        self.assertTrue(branch["review"])
        self.assertTrue(branch["long_take"])
        self.assertEqual(branch["continuity_notes"], NOTES)
        for key in ("auto_direct", "director_target"):
            self.assertNotIn(key, branch)
        self.assertEqual(branch["segments"][0], job["segments"][0])
        self.assertEqual(branch["segments"][1]["prompt"], "B edited")
        self.assertEqual(branch["segments"][2]["prompt"], "C")
        for part in branch["segments"][1:]:
            self.assertNotIn("director_applied", part)
            self.assertNotIn("original_prompt", part)
        self.assertIn(NOTES, self.render(branch, 1)[1])

    def test_warning_and_director_retakes_pause_once_and_keep_original_take_provenance(self):
        for flag in ("review_on_warning", "auto_direct"):
            job = self.plan()
            self.render(job, 0)
            job.update(status="review", **{flag: True})
            job["segments"][0].update(director_applied=True, original_prompt="Before edit")
            current = sequence.retake(job, 0, {"seed": 6, "prompt": "New version."}, self.assets)
            self.assertFalse(current["review"])
            self.assertTrue(current["pause_after_retake"])
            take = sequence.select_take(current["segments"][0], "shot-0.mp4")
            self.assertTrue(take["director_applied"])
            self.assertEqual(take["original_prompt"], "Before edit")
            self.assertNotIn("director_applied", current["segments"][0])
