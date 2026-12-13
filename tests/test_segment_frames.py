"""Keyframe sequences use the same visible cut for motion, labels and ending guides."""
from __future__ import annotations

import json
from contextlib import ExitStack
from unittest.mock import patch

from PIL import Image

from h3_studio import config, jobs, media, rewriter, sequence, storyboard, workflows
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import URL, queue
from tests.test_storyboard import BASE, REF


class TestSegmentFrames(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.assets = {}
        for key, color in (("start", "red"), ("end", "blue")):
            name = f"{key}.png"
            self.assets[key] = dict(id=key, file=name, kind="image", remote_name=name)
            Image.new("RGB", (8, 8), color).save(config.LIBRARY_DIR / name)
        config.save_json(config.ASSETS_PATH, list(self.assets.values()))
        self.cfg = config.load_config()
        self.cfg["rewriter"]["image_side"] = 8
        self.req = dict(mode="frames", segmented=True, seconds=30, prompt="Cross the bridge.",
                        first_id="start", last_id="end", colab_url=URL, seed=19)
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        self.client = mocks.enter_context(patch.object(jobs, "COMFY", spec=jobs.COMFY))
        self.client.upload_file.side_effect = lambda url, path, remote_name, **kw: remote_name
        self.client.get_queue.return_value = queue()
        self.client.queue_prompt.return_value = "remote"
        self.tail = mocks.enter_context(patch.object(media, "make_segment_tail"))
        mocks.enter_context(patch.object(media, "extract_last_frame"))
        mocks.enter_context(patch.object(media, "ffmpeg_exe"))
        mocks.enter_context(patch.object(media, "ffprobe_exe"))

    def plan(self, **overrides):
        req = dict(self.req, **overrides)
        inputs = jobs.resolve_video_inputs(req)
        return sequence.create_job(req, self.cfg, URL, *inputs, sequence.duration(req), (640, 352))

    def render(self, job):
        for i, part in enumerate(job["segments"]):
            job["segment_index"] = i
            graph, *_ = sequence.build_workflow(job, self.assets, self.client)
            part["file"] = f"clip{i}.mp4"
            (config.OUTPUTS_DIR / part["file"]).write_bytes(b"generated")
            yield graph

    def test_submission_checks_end_guide_and_protects_both_assets(self):
        job = jobs.submit_video_job(self.req)
        self.client.ensure_video_support.assert_called_once_with(
            URL, job["settings"], initial_task="I2VA", end_guide=True, audio=False, intensity="off")
        self.assertEqual(job["task"], "FL2VA")
        self.assertEqual((job["first_id"], job["last_id"]), ("start", "end"))
        self.client.upload_file.assert_called_once()
        graph = self.client.queue_prompt.call_args.args[1]
        cond = graph[workflows.N_COND]["inputs"]
        self.assertIn("first_frame", cond)
        self.assertTrue(cond["prompt"].startswith(rewriter.alignment_line("I2VA", 10)))
        self.assertNotIn("last_frame", cond)
        self.assertNotIn("end_guide", graph)
        self.assertNotIn("mc", graph)
        for key in self.assets:
            with self.assertRaises(ValueError):
                jobs.delete_asset(key)

    def test_identity_and_continuation_frames_are_independent_of_endpoint_guide(self):
        job = self.plan()
        first, middle, last = self.render(job)
        self.assertEqual(first["kf0"]["inputs"]["image"], "start.png")
        for i, graph in enumerate((middle, last), 1):
            self.assertEqual(graph["ri0"]["inputs"]["image"], "start.png")
            self.assertEqual(graph["ri1"]["inputs"]["image"], f"h3s_{job['id']}_{i}.png")
            self.assertNotIn("ri2", graph)
            self.assertIn("<Picture 2>", graph[workflows.N_COND]["inputs"]["prompt"])
            self.assertEqual(graph["mc"]["inputs"]["context_frames"], ["ec", 0])
            self.assertEqual(graph["mt"]["inputs"]["trim_frames"], ["mc", 1])
            self.assertEqual(self.tail.call_args_list[i - 1].args[2], job["segments"][i - 1]["frames"])
        self.assertNotIn("end_guide", middle)
        self.assertEqual(last["end_image"]["inputs"]["image"], "end.png")
        self.assertEqual(last[workflows.N_SAMPLER]["inputs"]["positive"], ["end_guide", 0])
        self.assertEqual(last["end_guide"]["inputs"], dict(
            positive=["mc", 0], latent=[workflows.N_COND, 1], vae=[workflows.N_VAE, 0],
            image=["end_image", 0], frame_idx=22 + 240 - 1))
        self.assertEqual(sum(c.kwargs["remote_name"] == "end.png" for c in self.client.upload_file.call_args_list), 1)

    def test_single_endpoint_and_same_image_loop(self):
        first, middle, last = self.render(self.plan(last_id=None))
        self.assertIn("first_frame", first[workflows.N_COND]["inputs"])
        self.assertTrue(all("end_guide" not in node for node in (first, middle, last)))
        for initial in (None, "end"):
            first, middle, last = self.render(self.plan(first_id=initial))
            if initial is None:
                self.assertEqual(first["ri0"]["inputs"]["image"], "end.png")
                self.assertNotIn("first_frame", first[workflows.N_COND]["inputs"])
            self.assertEqual(middle["ri0"]["inputs"]["image"], "end.png")
            self.assertNotIn("end_guide", middle)
            self.assertEqual(last["end_image"]["inputs"]["image"], "end.png")

    def test_endpoint_at_last_visible_frame_with_and_without_surplus(self):
        for seconds in (15.01, 17, 28, 28.03, 150):
            job = self.plan(seconds=seconds)
            graph = list(self.render(job))[-1]
            frames = job["segments"][-1]["frames"]
            target = graph["end_guide"]["inputs"]["frame_idx"]
            self.assertEqual(target - int(graph["mc"]["inputs"]["context_length"]), frames - 1)
            requested = round(graph[workflows.N_SECONDS]["inputs"]["value"] * config.FPS)
            self.assertEqual(requested, target + 1)
            self.assertLessEqual(requested + (5 - requested) % 17, 362)

    def test_edit_retake_and_missing_assets(self):
        job = self.plan()
        list(self.render(job))
        job["segments"][2]["continuity"] = {"available": True}
        with self.assertRaises(ValueError):
            sequence.validate_part_prompt(job, 0, "<Picture 2>", self.assets)
        with self.assertRaises(ValueError):
            sequence.validate_part_prompt(job, 1, "<Picture 3>", self.assets)
        job["status"] = "review"
        review = sequence.retake(job, 2, {"prompt": "Continue <Picture 2>."}, self.assets)
        self.assertTrue(review["segments"][2]["versions"][0]["continuity"]["available"])
        job["status"] = "done"
        fork = sequence.retake(job, 2, {"seed": 7}, self.assets)
        self.assertEqual((fork["first_id"], fork["last_id"]), ("start", "end"))
        graph, *_ = sequence.build_workflow(fork, self.assets, self.client)
        self.assertIn("end_guide", graph)
        self.client.upload_file.reset_mock()
        (config.LIBRARY_DIR / "end.png").unlink()
        with self.assertRaisesRegex(ValueError, "首尾帧"):
            sequence.build_workflow(dict(job, segment_index=0), self.assets, self.client)
        self.client.upload_file.assert_not_called()

    def test_ai_storyboard_uses_real_image_slots_and_validates_sections(self):
        for first, last in (("start", "end"), ("start", None), (None, "end")):
            tagged, chosen, task, _ = jobs.resolve_video_inputs(dict(self.req, first_id=first, last_id=last))
            entries = [BASE if first else REF, REF, REF]
            with patch.object(rewriter, "_call_gemini", return_value=json.dumps({"segments": entries})) as call:
                story = storyboard.rewrite_storyboard(self.cfg, tagged, chosen, task, 30)
                self.assertEqual(story["task"], task)
                parts = call.call_args.args[3]
                schedule = json.loads(parts[0][1].splitlines()[1])
                self.assertEqual(schedule[0]["task"], "I2VA" if first else "Ref2VA")
                self.assertEqual(schedule[0]["first_frame"], "<Picture 1>" if first else None)
                self.assertIsNone(schedule[1]["last_frame"])
                self.assertEqual(schedule[2]["continuation_frame"], "<Picture 2>")
                self.assertEqual(bool(schedule[2]["last_frame"]), bool(last))
                self.assertEqual(sum(k == "image" for k, _ in parts), len(chosen["image"]))
                call.return_value = json.dumps({"segments": [entries[0], REF, dict(REF, summary="<Picture 3>")]})
                with self.assertRaisesRegex(ValueError, "第 3 段"):
                    storyboard.rewrite_storyboard(self.cfg, tagged, chosen, task, 30)
