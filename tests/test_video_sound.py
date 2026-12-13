"""Sound settings across the H3 graph, local transfer, recovery and final cut."""
import json
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

from h3_studio import cli, config, history, jobs, media, rewriter, sequence, soundtrack, workflows
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import OUTPUT, SUCCESS, URL, queue


class SoundPolicyTests(StudioTestCase):
    def test_invalid_modes_never_reach_worker_or_writer(self):
        with patch.object(jobs, "COMFY") as worker, patch.object(rewriter, "_call_gemini") as write:
            for mode in (None, False, "music", {}, ["mute"]):
                req = dict(prompt="walk", mode="text", sound_mode=mode, colab_url=URL)
                with self.assertRaises(ValueError):
                    jobs.run_rewrite(req)
                with self.assertRaises(ValueError):
                    jobs.submit_video_job(req)
            self.assertFalse(worker.mock_calls)
            write.assert_not_called()

    def test_writer_and_multi_shot_restore_requested_mix(self):
        line = "She turns. Ambient sound: rustling clothes. She says <d>[Chinese] 你好。</d>"
        plan = dict(integrated_multimodal_description=line, overall_soundscape="Wind buffeting the microphone.",
                    non_diegetic_music="Driving drums.")
        second = {key: plan.get(key, "She walks away.") for key in rewriter.REF_SECTIONS}
        second["detailed_description"] = line
        single = "\n".join(k + ": " + v for k, v in plan.items())
        scripts = [single, json.dumps({"segments": [plan, second]}), single]
        req = dict(mode="text", prompt="她转身说你好。", seconds=8, sound_mode="speech")
        with patch.object(rewriter, "get_guide_text", return_value="guide"), \
                patch.object(rewriter, "_call_gemini", side_effect=scripts) as writer:
            first = jobs.run_rewrite(req)
            multi = jobs.run_rewrite(dict(req, seconds=16, segmented=True))
            before = jobs.run_rewrite(dict(req, sound_mode="original"))
        for p in [first["prompt"], *(s["prompt"] for s in multi["segments"])]:
            self.assertNotIn("microphone", p)
            self.assertNotIn("drums", p)
            self.assertEqual(p.count("<d>[Chinese] 你好。</d>"), 1)
            self.assertIn("scripted dialogue", p)
        self.assertIn("microphone", before["prompt"])
        self.assertIn("drums", before["prompt"])
        for call in writer.call_args_list[:2]:
            self.assertIn("scripted dialogue", call.args[2])

    def test_cli_video_default_and_opt_out(self):
        parser = cli.build_parser()
        for opts, mode in (([], "clean"), (["--sound-mode", "original"], "original"),
                           (["--sound-mode", "mute"], "mute")):
            args = parser.parse_args(["video", "--mode", "text", "--prompt", "open door", *opts])
            self.assertEqual(cli._build_request(args)["sound_mode"], mode)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class DeliveryTests(StudioTestCase):
    def setUp(self):
        super().setUp()
        remote = patch.object(jobs, "COMFY", spec=jobs.COMFY)
        self.remote = remote.start()
        self.addCleanup(remote.stop)
        self.remote.get_queue.return_value = queue()
        self.remote.get_history.return_value = SUCCESS
        self.remote.queue_prompt.side_effect = ["shot1", "shot2", "shot3"]
        self.source = self.data_dir / "low.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=s=160x96:r=24:d=8",
                        "-f", "lavfi", "-i", "sine=f=80:r=32000:d=8", "-c:v", "libx264", "-threads", "1",
                        "-c:a", "aac", str(self.source)], check=True, timeout=20)
        self.remote.download_view.side_effect = lambda url, info, dest: shutil.copyfile(self.source, dest)
        self.tails = []

        def upload(url, path, remote_name, **kwargs):
            if path.suffix == ".mp4":
                self.tails.append(soundtrack.analyze(path))
            return remote_name
        self.remote.upload_file.side_effect = upload

    def poll(self, job):
        jobs.refresh_jobs(job["id"])
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with config.STORAGE_LOCK:
                if job["id"] not in jobs._TRANSFERRING:
                    updated = jobs._get_job(job["id"])
                    self.assertNotEqual(updated["status"], "error", updated.get("error"))
                    return updated
            time.sleep(.02)
        self.fail("Transfer did not finish")

    def submit(self, sound_mode, **kwargs):
        req = dict(colab_url=URL, mode="text", prompt="Move. Ambient sound: wind in a microphone.",
                   sound_mode=sound_mode, seconds=8, seed=22, action_logic=False)
        with patch.object(jobs, "video_dims", return_value=(160, 96)):
            return jobs.submit_video_job(dict(req, **kwargs))

    def test_clean_single_and_speech_on_segmented_context(self):
        level = soundtrack.analyze(self.source)["sub_dbfs"]
        single = self.poll(self.submit("clean"))
        self.assertLess(single["audio_report"]["sub_dbfs"], level - 6)
        self.assertNotIn("microphone", single["final_prompt"])
        self.assertIn("audio_report", history.summary(single))
        drafts = ["First shot. Ambient sound: a microphone.", "Second shot."]
        multi = self.poll(self.submit("speech", segmented=True, seconds=16, segment_prompts=drafts))
        self.assertEqual(len(self.tails), 1)
        self.assertLess(self.tails[0]["sub_dbfs"], level - 9)
        done = self.poll(multi)
        self.assertEqual(done["status"], "done")
        self.assertEqual(sequence.fork_plan(done)["sound_mode"], "speech")
        self.assertEqual(len(history.summary(done)["segments"]), 2)
        for i, part in enumerate(done["segments"]):
            self.assertEqual(part["prompt"], drafts[i])
            self.assertLess(part["audio_report"]["sub_dbfs"], level - 9)
            wf = self.remote.queue_prompt.call_args_list[i + 1].args[1]
            prompt = wf[workflows.N_COND]["inputs"]["prompt"]
            self.assertEqual(prompt.count("scripted dialogue"), 1)
            self.assertNotIn("microphone", prompt)
        self.assertIn("<Picture 1>", prompt)
        self.assertLess(done["audio_report"]["sub_dbfs"], level - 9)
        self.assertFalse(list(config.TMP_DIR.glob("sound-*.mp4")))

    def test_mute_removes_audio_from_every_clip_and_finished_cut(self):
        done = self.poll(self.poll(self.submit("mute", segmented=True, seconds=16)))
        self.assertEqual(done["status"], "done")
        self.assertEqual(len(self.tails), 1)
        self.assertIsNone(self.tails[0]["loudness_lufs"])  # H3 still expects a context stream.
        for name in sequence.output_files(done):
            self.assertFalse(media.probe_media(config.OUTPUTS_DIR / name, "video")["has_audio"])
        self.assertEqual(media.validate_video_output(config.OUTPUTS_DIR / done["local_file"]), 384)

    def test_mute_extension_also_removes_source_audio_without_altering_asset(self):
        asset = jobs.add_asset_file(self.source)
        done = self.poll(self.submit("mute", mode="ref", tray=[{"id": asset["id"], "extend": True}]))
        self.assertIsNone(self.tails[0]["loudness_lufs"])
        for key in ("local_file", "clip_file"):
            self.assertFalse(media.probe_media(config.OUTPUTS_DIR / done[key], "video")["has_audio"])
        self.assertEqual((config.LIBRARY_DIR / asset["file"]).read_bytes(), self.source.read_bytes())

    def test_retry_uses_cached_input_and_never_filters_a_published_file_again(self):
        job = dict(id="cache", sound_mode="clean", seconds=8, mode="text", remote_output=OUTPUT, colab_url=URL)
        target = config.OUTPUTS_DIR / "single.mp4"
        with patch.object(soundtrack, "render", side_effect=ValueError("disk full")), \
                self.assertRaisesRegex(ValueError, "无需重新生成"):
            jobs._download_file(job, target)
        self.assertFalse(target.exists())
        self.assertTrue(jobs._audio_cache(job).exists())
        with patch.object(soundtrack, "render", wraps=soundtrack.render) as convert:
            for _ in range(2):
                self.assertEqual(jobs._download_file(job, target), 192)
            convert.assert_called_once()
        self.remote.download_view.assert_called_once()
        self.assertFalse(jobs._audio_cache(job).exists())

    def test_regeneration_never_uses_stale_cache(self):
        job = dict(id="regenerate", sound_mode="clean", seconds=8, mode="text", remote_output=OUTPUT,
                   colab_url=URL, segmented=True, segment_index=0, segments=[dict(prompt_id="old", frames=192)])
        old = jobs._audio_cache(job)
        shutil.copyfile(self.source, old)
        self.assertEqual(old, jobs._audio_cache(dict(job, colab_url="https://new.invalid")))
        self.assertNotEqual(old, jobs._audio_cache(dict(job, attempt=1)))
        job["segments"][0]["prompt_id"] = "fresh"
        self.assertNotEqual(old, jobs._audio_cache(job))
        jobs._download_file(job, config.OUTPUTS_DIR / "new.mp4")
        self.remote.download_view.assert_called_once()
        self.assertFalse(old.exists())

    def test_analysis_failure_never_blocks_or_requeues_and_legacy_does_not_filter(self):
        with patch.object(soundtrack, "analyze", side_effect=ValueError("meter unavailable")):
            result = self.poll(self.submit("clean"))
        self.assertEqual(result["status"], "done")
        self.assertIn("未完成", result["audio_report"]["summary"])
        job = self.submit("original")
        done = self.poll(job)
        self.assertEqual((config.OUTPUTS_DIR / done["local_file"]).read_bytes(), self.source.read_bytes())
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
        self.assertIn("microphone", job["final_prompt"])
