"""The durable local series must submit exactly one active remote clip at a time."""
from __future__ import annotations

import json
import threading
import time
from unittest.mock import patch

from h3_studio import config, jobs, media, storyboard, workflows
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import OTHER, SUCCESS, URL, queue


class TestSegmentJobs(StudioTestCase):
    def mock(self, module, name, **kwargs):
        p = patch.object(module, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        super().setUp()
        self.remote = self.mock(jobs, "COMFY", spec=jobs.COMFY)
        self.remote.get_queue.return_value = queue()
        self.remote.get_history.return_value = SUCCESS
        self.remote.queue_prompt.side_effect = [f"pid{i}" for i in range(15)]
        self.remote.upload_file.side_effect = lambda url, path, remote_name, **kw: remote_name
        self.remote.download_view.side_effect = lambda url, info, dest: dest.write_bytes(b"clip")
        self.mock(media, "ffmpeg_exe")
        self.mock(media, "ffprobe_exe")
        self.mock(media, "extract_last_frame")
        self.tail = self.mock(media, "make_segment_tail")
        self.validate = self.mock(media, "validate_video_output")
        self.join = self.mock(media, "join_segments", side_effect=self.assemble)
        self.addCleanup(self.wait)

    @staticmethod
    def assemble(paths, frames, dest, width, height):
        dest.write_bytes(b"movie")
        return dest

    def submit(self, **kwargs):
        request = dict(colab_url=URL, segmented=True, mode="text", seconds=16, seed=42, prompt="A journey")
        return jobs.submit_video_job(dict(request, **kwargs))

    def wait(self):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            with config.STORAGE_LOCK:
                if not jobs._TRANSFERRING and not jobs._SYNCING:
                    return
            time.sleep(.005)
        self.fail("The background worker failed to return")

    def poll(self, job):
        jobs.refresh_jobs(job["id"])
        self.wait()
        return jobs._get_job(job["id"])

    def test_invalid_inputs_never_queue_or_record(self):
        for bad in (dict(mode="image"), dict(mode="frames"), dict(engine="lite"), dict(seconds=15),
                    dict(segmented="false"),
                    dict(seconds=150.1), dict(seconds="nan"), dict(seconds=None), dict(prompt="  "),
                    dict(segment_prompts=["ok", ""]), dict(segment_prompts=["one"]),
                    dict(segment_prompts=["ok", 1]), dict(segmented=False, segment_prompts=["a", "b"]),
                    dict(segment_prompts=["ok", "<Picture 2>"]), dict(segment_prompts=["ok", "@图片1"])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.submit(**bad)
        with self.assertRaises(ValueError):
            jobs.submit_image_job({"segmented": True, "prompt": "demo", "colab_url": URL})
        self.remote.queue_prompt.assert_not_called()
        self.assertEqual(jobs.list_jobs(), [])

    def test_150_seconds_grid_budget_and_no_implicit_llm(self):
        config.save_config({"rewriter": {"gemini": {"api_key": "test-private-key"}}})
        with patch.object(storyboard, "rewrite_storyboard") as rewrite:
            job = self.submit(seconds=150)
            self.assertEqual(job["status"], "queued")
            self.assertNotIn("test-private-key", json.dumps(job))
            self.assertEqual(len(job["segments"]), 11)
            self.assertEqual(sum(s["frames"] for s in job["segments"]), 3600)
            for i, segment in enumerate(job["segments"]):
                self.assertEqual(self.remote.queue_prompt.call_count, i + 1)
                wf = self.remote.queue_prompt.call_args.args[1]
                self.assertEqual(wf[workflows.N_SAMPLER]["inputs"]["seed"], 42 + i)
                requested = round(wf[workflows.N_SECONDS]["inputs"]["value"] * 24)
                self.assertEqual(requested, segment["frames"] + (22 if i else 0))
                self.assertLessEqual(requested + (5 - requested) % 17, 362)
                if i:
                    self.assertEqual(wf["mc"]["inputs"]["hold"], "pinned")
                    self.assertEqual(wf["mt"]["inputs"]["trim_frames"], ["mc", 1])
                    self.assertIn("<Picture 1>", wf[workflows.N_COND]["inputs"]["prompt"])
                self.assertIn(f"第 {i + 1}/11 段", jobs.list_jobs()[0]["progress"]["label"])
                job = self.poll(job)
            rewrite.assert_not_called()
        self.assertEqual(job["status"], "done")
        self.assertEqual(self.join.call_args.args[1], storyboard.plan_frames(150))
        self.assertEqual(len(list(config.OUTPUTS_DIR.glob("*.mp4"))), 12)
        jobs.delete_job(job["id"])
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [])

    def test_ref_order_and_muted_video_survive_new_clips(self):
        assets = [dict(id=name, kind=kind, remote_name=name, file=name, has_audio=True)
                  for name, kind in (("one", "image"), ("two", "image"), ("v", "video"), ("a", "audio"))]
        config.save_json(config.ASSETS_PATH, assets)
        for a in assets:
            (config.LIBRARY_DIR / a["file"]).write_bytes(b"mock")
        job = self.submit(mode="ref", prompt="@图片2 @图片1 @视频1 @音频1",
                          tray=["one", "two", {"id": "v", "use_audio": False}, "a"])
        for a in assets:
            with self.assertRaises(ValueError):
                jobs.delete_asset(a["id"])
        self.poll(job)
        for call in self.remote.queue_prompt.call_args_list:
            wf = call.args[1]
            self.assertEqual(wf["ri0"]["inputs"]["image"], "two")
            self.assertEqual(wf["ri1"]["inputs"]["image"], "one")
            cond = wf[workflows.N_COND]["inputs"]
            self.assertNotIn("ref_video_audios.ref_video_audio_0", cond)
            self.assertEqual(cond["ref_audios.ref_audio_0"], ["ra0", 0])
        self.assertIn("<Picture 3>", cond["prompt"])

    def test_generation_retry_checks_all_completed_inputs_and_bypasses_remote_cache(self):
        asset = dict(id="a", kind="image", remote_name="ref.png", file="ref.png")
        config.save_json(config.ASSETS_PATH, [asset])
        (config.LIBRARY_DIR / "ref.png").write_bytes(b"image")
        job = self.poll(self.submit(mode="ref", tray=["a"]))
        self.remote.get_history.return_value = {"status": {"status_str": "error"}}
        self.poll(job)
        clip = config.OUTPUTS_DIR / job["segments"][0]["file"]
        clip.unlink()
        with self.assertRaisesRegex(ValueError, "第 1 段缺失"):
            jobs.retry_job(job["id"])
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
        clip.write_bytes(b"clip")
        jobs.retry_job(job["id"])
        self.wait()
        refs = [c for c in self.remote.upload_file.call_args_list if c.kwargs["remote_name"] == "ref.png"]
        self.assertEqual([c.kwargs["force"] for c in refs], [False, False, True])

    def test_deleted_extension_source_blocks_later_gpu_work(self):
        source = dict(id="src", kind="video", name="src", file="src.mp4")
        config.save_json(config.ASSETS_PATH, [source])
        (config.LIBRARY_DIR / "src.mp4").write_bytes(b"clip")
        with patch.object(media, "probe_media", return_value={"duration": 1}):
            job = self.poll(self.submit(mode="ref", tray=[{"id": "src", "extend": True}]))
        self.remote.get_history.return_value = {"status": {"status_str": "error"}}
        self.poll(job)
        jobs.delete_asset("src")
        with self.assertRaisesRegex(ValueError, "原片"):
            jobs.retry_job(job["id"])
        self.assertEqual(self.remote.queue_prompt.call_count, 2)

    def test_first_queue_disconnect_and_restart_require_explicit_retry(self):
        self.remote.queue_prompt.side_effect = [TimeoutError("connection lost"), "second"]
        with self.assertLogs("h3_studio.jobs"), self.assertRaisesRegex(ValueError, "series_"):
            self.submit()
        job = jobs.list_jobs()[0]
        self.assertTrue(job["submission_uncertain"])
        self.assertEqual(job["retry_stage"], "generate")
        # Simulate a hard exit between the POST and receipt of the remote ID.
        jobs._transition(job, status="submitting", submission_uncertain=None)
        with self.assertLogs("h3_studio.jobs"):
            jobs.recover_jobs()
            self.wait()
        self.assertTrue(jobs._get_job(job["id"])["submission_uncertain"])
        self.remote.queue_prompt.assert_called_once()
        jobs.retry_job(job["id"])
        self.wait()
        self.assertEqual(jobs._remote_id(jobs._get_job(job["id"])), "second")

    def test_locate_uncertain_segment_across_tunnels_never_reposts_it(self):
        self.remote.queue_prompt.side_effect = [TimeoutError("lost")]
        with self.assertLogs("h3_studio.jobs"), self.assertRaisesRegex(ValueError, "series_"):
            self.submit()
        waiting, = jobs._read_jobs()
        self.assertEqual(waiting["submission_id"], self.remote.queue_prompt.call_args.args[3])
        self.remote.find_prompt.return_value = "original"
        found = jobs.locate_job(waiting["id"], colab_url=OTHER)
        self.remote.find_prompt.assert_called_once_with(OTHER, waiting["submission_id"], unconfirmed=True)
        self.assertEqual(jobs._remote_id(found), "original")
        self.assertEqual(found["status"], "queued")
        self.assertNotIn("submission_uncertain", found)
        self.assertNotIn("submission_id", found)
        self.remote.queue_prompt.assert_called_once()
        # Even after a successful lookup, gate the next clip on the new endpoint.
        self.remote.ensure_video_support.side_effect = RuntimeError("missing motion")
        with self.assertLogs("h3_studio.jobs"):
            stopped = self.poll(found)
        self.assertEqual(stopped["status"], "error")
        self.assertEqual(stopped["segment_index"], 1)
        self.assertIn("missing motion", stopped["error"])
        self.assertEqual(self.remote.ensure_video_support.call_args.args[0], OTHER)
        self.remote.queue_prompt.assert_called_once()

    def test_failed_second_clip_reuses_first_on_a_new_worker(self):
        job = self.poll(self.submit(prompt="", segment_prompts=["first", "second"]))
        first = job["segments"][0]
        self.remote.get_history.return_value = {"status": {"status_str": "error"}}
        error = self.poll(job)
        self.assertEqual(error["retry_stage"], "generate")
        jobs.retry_job(job["id"], colab_url=OTHER + "/")
        self.wait()
        updated = jobs._get_job(job["id"])
        self.assertEqual(updated["segments"][0], first)
        self.assertEqual(updated["segments"][1]["seed"], 43)
        self.assertEqual(jobs._remote_id(updated), "pid2")
        self.assertEqual(self.remote.ensure_video_support.call_args.args[0], OTHER)
        self.assertEqual(self.remote.queue_prompt.call_args.args[0], OTHER)
        self.assertIn("second", self.remote.queue_prompt.call_args.args[1][workflows.N_COND]["inputs"]["prompt"])
        self.remote.download_view.assert_called_once()
        self.assertIsNone(jobs._transition(job, after_cancel=True, status="cancelled"))

    def test_download_and_join_retry_without_repeating_generation(self):
        job = self.poll(self.submit())
        self.validate.side_effect = ValueError("缺少视频轨道")
        with self.assertLogs("h3_studio.jobs"):
            error = self.poll(job)
        self.assertEqual(error["retry_stage"], "download")
        self.assertEqual(len(list(config.OUTPUTS_DIR.iterdir())), 1)
        self.validate.side_effect = None
        self.join.side_effect = RuntimeError("no disk space")
        with self.assertLogs("h3_studio.jobs"):
            jobs.retry_job(job["id"])
            self.wait()
        self.assertEqual(jobs._get_job(job["id"])["retry_stage"], "join")
        self.join.side_effect = self.assemble
        with self.assertRaises(ValueError):
            jobs.retry_job(job["id"], colab_url=OTHER)
        jobs.retry_job(job["id"])
        self.wait()
        self.assertEqual(jobs._get_job(job["id"])["status"], "done")
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
        self.assertEqual(self.remote.download_view.call_count, 3)

    def test_corrupt_segment_allows_explicit_regeneration_on_the_same_worker(self):
        job = self.poll(self.submit())
        first = job["segments"][0]
        self.validate.side_effect = media.InvalidVideoOutput("short")
        with self.assertLogs("h3_studio.jobs"):
            failed = self.poll(job)
        self.assertTrue(failed["invalid_video"])
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
        jobs.retry_job(job["id"], colab_url=URL)
        self.wait()
        result = jobs._get_job(job["id"])
        self.assertEqual(result["segments"][0], first)
        self.assertEqual(result["segment_index"], 1)
        self.assertEqual(jobs._remote_id(result), "pid2")
        self.assertNotIn("invalid_video", result)

    def test_lost_download_can_be_replaced_on_explicit_new_worker(self):
        job = self.poll(self.submit())
        self.remote.download_view.side_effect = TimeoutError("tunnel expired")
        with self.assertLogs("h3_studio.jobs"):
            self.poll(job)
        with self.assertRaises(ValueError):
            jobs.retry_job(job["id"], colab_url=URL)
        jobs.retry_job(job["id"], colab_url=OTHER)
        self.wait()
        result = jobs._get_job(job["id"])
        self.assertEqual(result["segment_index"], 1)
        self.assertEqual(result["colab_url"], OTHER)
        self.assertEqual(jobs._remote_id(result), "pid2")
        self.assertNotIn("remote_output", result)

    def test_sync_failure_requires_explicit_different_worker(self):
        job = self.submit()
        self.remote.get_queue.side_effect = TimeoutError("offline")
        job = self.poll(job)
        for url in (None, URL + "/", ""):
            with self.assertRaises(ValueError):
                jobs.retry_job(job["id"], colab_url=url)
        self.remote.queue_prompt.assert_called_once()
        jobs.retry_job(job["id"], colab_url=OTHER)
        self.wait()
        result = jobs._get_job(job["id"])
        self.assertNotIn("sync_error", result)
        self.assertEqual(jobs._remote_id(result), "pid1")
        self.assertEqual(result["colab_url"], OTHER)
        self.assertIsNone(jobs._transition(job, status="downloading"))

    def test_cancel_running_uses_clip_id_and_saves_racing_result(self):
        job = self.submit()
        self.remote.get_queue.side_effect = [queue(running=["pid0"]), queue()]
        jobs.cancel_job(job["id"])
        self.wait()
        self.remote.interrupt.assert_called_once_with(URL, "pid0")
        result = jobs._get_job(job["id"])
        self.assertEqual(result["status"], "cancelled")
        self.assertIn("file", result["segments"][0])
        self.assertEqual(result["segment_index"], 1)
        self.remote.queue_prompt.assert_called_once()
        jobs.retry_job(job["id"])
        self.wait()
        self.assertEqual(jobs._remote_id(jobs._get_job(job["id"])), "pid1")

    def test_cancel_during_context_upload_and_concurrent_poll_cannot_queue(self):
        job = self.submit()
        started = threading.Event()
        release = threading.Event()

        def prepare(*args):
            started.set()
            release.wait(3)

        self.tail.side_effect = prepare
        try:
            jobs.refresh_jobs()
            self.assertTrue(started.wait(2))
            jobs.refresh_jobs()
            jobs.recover_jobs()
            with self.assertRaises(ValueError):
                jobs.delete_job(job["id"])
            jobs.cancel_job(job["id"])
        finally:
            release.set()
        self.wait()
        self.remote.queue_prompt.assert_called_once()
        self.assertEqual(jobs._get_job(job["id"])["status"], "cancelled")
