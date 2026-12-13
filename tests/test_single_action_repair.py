"""Short renders and independent lines should keep their original H3 graph and inputs."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from PIL import Image

from h3_studio import action_review, batch, config, history, jobs, media, rewriter
from tests import test_auto_director as fixture
from tests.test_action_repair import APPROVED, BAD, OK, UNSURE, reply
from tests.test_job_lifecycle import URL


class TestSingleActionRepair(unittest.TestCase):
    def setUp(self):
        case = fixture.TestAutoDirector()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.remote, self.model, self.poll, self.decide = case.remote, case.llm, case.poll, case.decide
        self.decode = case.mock(action_review, "_decode", return_value=[Image.new("RGB", (8, 8))] * 10)
        self.model.return_value = reply(OK)
        media.validate_video_output.return_value = 243
        self.case = case
        self.base = dict(colab_url=URL, mode="text", seconds=10, prompt="接过包裹。", seed=35,
                         action_review_consent=dict(APPROVED, shots=1))
        files = [dict(id=k, kind="image", file=k+".png", remote_name=k+".png", name=k)
                 for k in ["key", "end", "other"]]
        for item in files:
            Image.new("RGB", (32,32)).save(config.LIBRARY_DIR / item["file"])
        config.save_json(config.ASSETS_PATH, files)

    def graph(self):
        return self.remote.queue_prompt.call_args.args[1]

    def test_same_first_graph_as_normal_shoot_including_lite_keyframes_and_references(self):
        for engine in ("lite", "enhanced"):
            for extra in ({}, dict(mode="frames", first_id="key"), dict(mode="frames", last_id="end"),
                          dict(mode="frames", first_id="key", last_id="end"),
                          dict(mode="ref", character_id="key", tray=["other"], prompt="把包裹递给@图片2。")):
                with self.subTest(engine=engine, extra=extra):
                    params = dict(self.base, engine=engine, **extra)
                    direct = jobs.submit_video_job({k:v for k,v in params.items() if k!="action_review_consent"})
                    expected = self.graph()
                    initial = jobs.submit_video_job(params)
                    self.assertTrue(initial["single_take"])
                    self.assertTrue(history.summary(initial)["single_take"])
                    self.assertEqual(expected, self.graph())
                    self.assertEqual(initial["engine"], engine)
                    self.model.side_effect = [reply(BAD), reply(OK)]
                    retry = self.poll(initial)
                    self.assertEqual(retry["status"], "queued", retry)
                    patched = self.graph()
                    prompts = [node["inputs"] for node in patched.values() if "prompt" in node["inputs"]]
                    self.assertEqual(len(prompts), 1)
                    revised = prompts[0]["prompt"]
                    self.assertIn(BAD["fix"], revised)
                    self.assertEqual(revised.count(rewriter.CHARACTER_DIRECTION), int(extra.get("mode") == "ref"))
                    prompts[0]["prompt"] = direct["final_prompt"]
                    self.assertEqual(expected, patched)
                    done = self.poll(retry)
                    self.assertEqual(done["status"], "done")
                    self.assertEqual(done["local_file"], done["segments"][0]["file"])
                    self.assertEqual(done["final_prompt"], revised)
                    self.assertEqual(done["segments"][0]["frames"], 243)
                    self.assertEqual(self.decode.call_args.args[3][-1], 242)
        self.case.join.assert_not_called()
        self.remote.ensure_video_support.assert_not_called()

    def test_batch_uses_only_one_approved_budget_per_line_with_no_cross_talk(self):
        params = dict(self.base, prompts=["递书", "开门", "上台阶"], action_review_consent=APPROVED)
        with self.assertRaisesRegex(ValueError, "段数"):
            batch.submit_videos(dict(params, action_review_consent=dict(APPROVED, shots=2)))
        self.remote.queue_prompt.assert_not_called()
        one, two, three = batch.submit_videos(params)["jobs"]
        self.assertEqual([s["video_index"] for s in (one,two,three)], [1,2,3])
        self.model.side_effect = [reply(r) for r in (BAD, OK, UNSURE, OK)]
        repair = self.poll(one)
        good = self.poll(two)
        paused = self.poll(three)
        fixed = self.poll(repair)
        self.assertEqual(self.remote.queue_prompt.call_count, 4)
        self.assertEqual([v["status"] for v in (good, paused, fixed)], ["done", "review", "done"])
        self.assertEqual(fixed["action_review"]["retakes"], [1])
        self.assertEqual(good["action_review"]["retakes"], [0])
        self.assertEqual(paused["action_review"]["checks"], [1])
        self.assertNotIn(BAD["fix"], good["final_prompt"])
        self.assertEqual([v["seed"] for v in (fixed, good, paused)], [35,36,37])
        self.assertEqual(fixed["video_batch_id"], good["video_batch_id"])

    def test_extension_sends_no_source_or_tail_to_vision_and_publishes_one_source(self):
        video = dict(id="source", kind="video", name="private-source", file="private.mp4", has_audio=True)
        (config.LIBRARY_DIR / video["file"]).write_bytes(b"original")
        config.save_json(config.ASSETS_PATH, [*jobs.list_assets(), video])
        self.model.side_effect = [reply(BAD), reply(OK)]
        media.validate_video_output.return_value = 222
        with patch.object(media, "conform_video") as tail, patch.object(media, "source_video_frames", return_value=46):
            initial = jobs.submit_video_job(dict(self.base, mode="ref", tray=["key", dict(id="source", extend=True)]))
            with self.assertRaises(ValueError):
                jobs.delete_asset("source")
            self.assertIn("mc", self.graph())
            self.assertIn("ri1", self.graph())
            done = self.poll(self.poll(initial))
        self.assertEqual(tail.call_count, 2)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["clip_file"], done["segments"][0]["file"])
        self.assertNotEqual(done["clip_file"], done["local_file"])
        self.assertEqual(done["final_prompt"].count("<Picture 2> is the last frame"), 1)
        self.assertEqual(self.case.join.call_args.args[1], [46,222])
        self.assertEqual(self.case.join.call_args.args[0][0].name, video["file"])
        for call in self.decode.call_args_list:
            self.assertEqual(call.args[0].parent, config.OUTPUTS_DIR)
            self.assertNotIn("private", call.args[0].name)
        self.assertNotIn("private-source", str(self.model.call_args_list))

    def test_single_take_restore_uses_each_takes_duration_and_shared_files_survive_delete(self):
        self.model.side_effect = [reply(BAD), reply(UNSURE)]
        media.validate_video_output.side_effect = [244, 247, 241]
        initial = jobs.submit_video_job(dict(self.base, engine="lite"))
        paused = self.poll(self.poll(initial))
        self.assertEqual(paused["status"], "review")
        part = paused["segments"][0]
        old = part["versions"][0]
        req = dict(file=old["file"], segment_index=0, status="review", revision=0)
        self.decode.side_effect = lambda path,w,h,indices: [Image.new("RGB",(4,4)) for _ in indices]
        sample = action_review.preview(initial["id"], req)
        self.assertEqual(sample["frames"][-1]["frame"], 243)
        approved = self.decide(paused, file=old["file"])
        self.assertEqual(approved["local_file"], old["file"])
        self.assertEqual(approved["segments"][0]["frames"], 244)
        self.assertNotIn(BAD["fix"], approved["final_prompt"])
        fork = self.decide(approved, "retake", retake_only=True, prompt="换一双手。")
        self.assertTrue(fork["single_take"])
        self.assertNotIn("action_review", fork)
        reviewed = self.poll(fork)
        jobs.delete_job(approved["id"])
        self.assertTrue((config.OUTPUTS_DIR / old["file"]).is_file())
        selected = self.decide(reviewed, file=old["file"])
        self.assertEqual(selected["local_file"], old["file"])
        self.assertEqual(self.model.call_count, 2)
        jobs.delete_job(selected["id"])
        self.assertFalse(list(config.OUTPUTS_DIR.iterdir()))

    def test_trial_cannot_inherit_approval_or_send_frames(self):
        for extra in (dict(trial_for=30, seconds=4), dict(action_logic=False), dict(engine="image")):
            with self.assertRaises(ValueError):
                jobs.submit_video_job(dict(self.base, **extra))
        self.model.assert_not_called()
        self.remote.queue_prompt.assert_not_called()

    def test_long_unsegmented_keeps_one_native_clip_and_checks_full_duration(self):
        media.validate_video_output.return_value = 3592
        job = self.poll(jobs.submit_video_job(dict(self.base, engine="lite", seconds=150)))
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(self.decode.call_args.args[3][-1], 3591)
        self.assertEqual(len(job["segments"]), 1)
        self.assertEqual(job["action_review"]["checks"], [1])
        self.assertEqual(len(json.loads(self.model.call_args.args[1]["messages"][1]["content"][0]["text"])["sample_times"]), 10)
