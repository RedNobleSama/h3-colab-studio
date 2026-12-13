"""CLI contract checks. All generated files are stubs in the isolated test directory."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from h3_studio import cli, config, jobs
from tests.studio_test_case import StudioTestCase


class TestSegmentCLI(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.prompts = ["Dawn. <d>[Chinese] 早安</d>", "The road curves.", "The bridge."]
        self.job = {
            "id": "local", "status": "running", "task": "T2VA", "mode": "text", "seed": 42,
            "width": 960, "height": 544, "seconds": 30, "colab_url": "https://old.invalid",
            "segments": [{"prompt": p, "seconds": 10} for p in self.prompts],
        }
        self.done = dict(self.job, status="done", local_file="result.mp4")
        (config.OUTPUTS_DIR / self.done["local_file"]).write_bytes(b"video")
        self.file = self.data_dir / "prompts.json"
        self.out = self.data_dir / "exports" / "video.mp4"
        for name in ("run_rewrite", "submit_video_job", "_wait_job", "_monitor", "add_asset_file"):
            mock = patch.object(cli, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.submit_video_job.return_value = self.job
        self._wait_job.return_value = self.done
        self.run_rewrite.return_value = {"segments": self.job["segments"], "seconds_used": 1, "provider": "gemini"}
        self.add_asset_file.side_effect = lambda path: {"id": path.name}

    def invoke(self, *args, expected=0):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stderr(errors), redirect_stdout(output):
            status = cli.main(list(args))
        self.assertEqual(status, expected, errors.getvalue())
        return output.getvalue() if status == 0 else errors.getvalue()

    def test_director_options_require_explicit_segmented_input_and_pin_configured_service(self):
        for flag in ("--long-take", "--auto-direct", "--review-on-warning", "--review"):
            self.invoke("video", "--prompt", "walk", "--image", "one.png", flag, expected=1)
        self.submit_video_job.assert_not_called()
        self.add_asset_file.assert_not_called()
        config.save_config({"rewriter": {"gemini": {"model": "local-fixture", "api_key": "test-secret"}}})
        self.file.write_text(json.dumps(self.prompts), encoding="utf-8")
        text = self.invoke("video", "--segment-prompts", str(self.file), "--seconds", "30", "--mode", "text",
                           "--long-take", "--continuity-notes", "蓝色雨伞", "--auto-direct", "--review-on-warning")
        req = self.submit_video_job.call_args.args[0]
        self.assertEqual(req["director_consent"], {"provider": "gemini", "model": "local-fixture"})
        self.assertTrue(req["review_on_warning"] and req["auto_direct"] and req["long_take"])
        self.assertEqual(req["continuity_notes"], "蓝色雨伞")
        self.assertIn("最多另调用 2 次", text)
        self.assertNotIn("test-secret", text + str(req))
        self.invoke("rewrite", "--mode", "text", "--segmented", "--seconds", "30", "--prompt", "walk",
                    "--long-take", "--continuity-notes", "blue")
        draft = self.run_rewrite.call_args.args[0]
        self.assertTrue(draft["long_take"])
        self.assertEqual(draft["continuity_notes"], "blue")
        self.assertNotIn("director_consent", draft)

    def test_without_rewrite_uses_local_segments_and_time_budget(self):
        self.invoke("video", "--mode", "text", "--seconds", "30", "--segmented", "--prompt", "daybreak")
        req = self.submit_video_job.call_args.args[0]
        self.assertTrue(req["segmented"])
        self.assertNotIn("segment_prompts", req)
        self.assertEqual(req["prompt"], "daybreak")
        self.run_rewrite.assert_not_called()
        self._wait_job.assert_called_once_with("local", timeout_min=120)

    def test_automatic_actions_are_explicit_and_bound_to_the_vision_settings(self):
        config.save_config({"rewriter": {"provider":"openai", "vision_provider":"gemini",
                            "vision_model":"eyes", "gemini":{"api_key":"sensitive"}}})
        base = ("video", "--mode", "text", "--seconds", "30", "--segmented", "--prompt", "open the box")
        for flag in ("--no-action-logic", "--check-actions"):
            self.invoke(*base, flag, "--auto-check-actions", expected=1)
        self.submit_video_job.assert_not_called()
        for limit in range(3):
            flags = ["--auto-repair-actions", str(limit)] if limit else ["--auto-check-actions"]
            text = self.invoke(*base, *flags)
            msg = self.submit_video_job.call_args.args[0]["action_review_consent"]
            self.assertEqual(msg, dict(approved=True, target=dict(provider="gemini", model="eyes"),
                                       shots=3, limit=limit))
            self.assertIn(f"最多检查 {3*(limit+1)} 次", text)
            self.assertNotIn("sensitive", text + str(msg))
        text = self.invoke("video", "--mode", "text", "--lite", "--seconds", "6",
                           "--prompt", "open the box", "--auto-repair-actions", "1")
        req = self.submit_video_job.call_args.args[0]
        self.assertNotIn("segmented", req)
        self.assertEqual(req["action_review_consent"]["shots"], 1)
        self.assertIn("全部新增画面", text)
        self.assertIn("最多检查 2 次", text)

    def test_video_rewrites_once_and_honors_explicit_timeout(self):
        self.invoke("video", "--seconds", "30", "--segmented", "--rewrite", "--prompt", "daybreak",
                    "--timeout-min", "45", "--out", str(self.out))
        self.run_rewrite.assert_called_once()
        req = self.submit_video_job.call_args.args[0]
        self.assertEqual(req["segment_prompts"], self.prompts)
        self.assertNotIn("final_prompt", req)
        self._wait_job.assert_called_once_with("local", timeout_min=45)
        self.assertEqual(self.out.read_bytes(), b"video")

    def test_rewrite_output_is_editable_and_round_trips_with_the_same_references(self):
        common = ("--seconds", "30", "--mode", "ref", "--extend", "original.mp4",
                  "--image", "ref.png", "--prompt", "@图片1 骑自行车")
        text = self.invoke("rewrite", "--segmented", *common)
        self.assertEqual(json.loads(text), self.prompts)
        self.file.write_text(text, encoding="utf-8")
        self.invoke("video", "--segment-prompts", str(self.file), *common)
        self.run_rewrite.assert_called_once()
        req = self.submit_video_job.call_args.args[0]
        self.assertTrue(req["segmented"])
        self.assertEqual(req["segment_prompts"], self.prompts)
        self.assertEqual(req["tray"], self.run_rewrite.call_args.args[0]["tray"])
        self.assertEqual(req["tray"][-1], {"id": "original.mp4", "extend": True})

    def test_segment_prompts_can_replace_the_original_text(self):
        self.file.write_text(json.dumps(self.prompts), encoding="utf-8")
        self.invoke("video", "--mode", "text", "--seconds", "30", "--segment-prompts", str(self.file))
        req = self.submit_video_job.call_args.args[0]
        self.assertEqual(req["prompt"], "")
        self.assertEqual(req["segment_prompts"], self.prompts)
        self.run_rewrite.assert_not_called()

    def test_frames_storyboard_round_trip_keeps_both_endpoints_out_of_tray(self):
        common = ("--mode", "frames", "--seconds", "30", "--first", "opening.png", "--last", "end.png")
        text = self.invoke("rewrite", "--segmented", "--prompt", "Cross the river", *common)
        self.file.write_text(text, encoding="utf-8")
        self.invoke("video", "--segment-prompts", str(self.file), *common)
        self.run_rewrite.assert_called_once()
        self.submit_video_job.assert_called_once()
        for call in (self.run_rewrite.call_args, self.submit_video_job.call_args):
            req = call.args[0]
            self.assertTrue(req["segmented"])
            self.assertEqual(req["mode"], "frames")
            self.assertEqual((req["first_id"], req["last_id"]), ("opening.png", "end.png"))
            self.assertEqual(req["tray"], [])
        submitted = self.submit_video_job.call_args.args[0]
        self.assertEqual(submitted["engine"], "enhanced")
        self.assertEqual(submitted["segment_prompts"], self.prompts)

    def test_frames_can_use_a_single_endpoint_with_inline_rewrite(self):
        for flag, key, absent in (("--first", "first_id", "last_id"), ("--last", "last_id", "first_id")):
            with self.subTest(flag=flag):
                self.invoke("video", "--mode", "frames", "--seconds", "30", "--segmented",
                            flag, "frame.png", "--rewrite", "--prompt", "Cross the river")
                req = self.submit_video_job.call_args.args[0]
                self.assertTrue(req["segmented"])
                self.assertEqual(req[key], "frame.png")
                self.assertNotIn(absent, req)
                self.assertEqual(req["segment_prompts"], self.prompts)

    def test_segmented_frames_reject_incompatible_inputs_before_import(self):
        for options in ((), ("--last", "last.png", "--lite"), ("--first", "first.png", "--image", "ref.png"),
                        ("--last", "last.png", "--extend", "source.mp4"), ("--first", "first.png", "--audio", "voice.wav"),
                        ("--first", "first.png", "--video", "source.mp4")):
            with self.subTest(options=options):
                self.invoke("video", "--seconds", "30", "--segmented", "--mode", "frames", *options, expected=1)
        self.invoke("rewrite", "--seconds", "30", "--segmented", "--mode", "ref", "--last", "end.png",
                    "--prompt", "Cross the river", expected=1)
        self.add_asset_file.assert_not_called()
        self.run_rewrite.assert_not_called()
        self.submit_video_job.assert_not_called()

    def test_invalid_settings_and_files_fail_before_import_or_submission(self):
        for options in (("--seconds", "15"), ("--seconds", "151"), ("--lite",), ("--mode", "frames"),
                        ("--mode", "text"), ("--rewrite", "--segment-prompts", str(self.file))):
            with self.subTest(options=options):
                self.invoke("video", "--seconds", "30", "--segmented", "--image", "unused.png", *options, expected=1)
        for data in ("bad json", '["one"]', '["one","two",false]', '["one","two"," "]'):
            self.file.write_text(data, encoding="utf-8")
            self.invoke("video", "--seconds", "30", "--segment-prompts", str(self.file), expected=1)
        self.add_asset_file.assert_not_called()
        self.run_rewrite.assert_not_called()
        self.submit_video_job.assert_not_called()

    def test_resume_does_not_resubmit_or_switch_the_worker(self):
        config.save_json(config.JOBS_PATH, [self.job])
        with patch.object(jobs, "retry_job") as retry:
            self.invoke("resume", "local")
            self._monitor.assert_called_once_with(self.job)
            self._wait_job.assert_called_once_with("local", timeout_min=120)
            self.invoke("resume", "local", "--url", "https://new.invalid", expected=1)
            self.invoke("resume", "local", "--retry", "--url", " ", expected=1)
            config.save_json(config.JOBS_PATH, [dict(self.job, status="error", error="offline")])
            self.assertIn("--retry", self.invoke("resume", "local", expected=1))
            retry.assert_not_called()
        self.submit_video_job.assert_not_called()

    def test_locate_follows_original_without_retry(self):
        url = "https://reconnected.invalid"
        config.save_json(config.JOBS_PATH, [dict(self.job, sync_error="offline")])
        found = dict(self.job, colab_url=url)
        with patch.object(jobs, "locate_job", return_value=found) as locate, patch.object(jobs, "retry_job") as retry:
            self.invoke("resume", "local", "--locate", "--url", url)
            locate.assert_called_once_with("local", colab_url=url)
            self._monitor.assert_called_once_with(found)
            retry.assert_not_called()

    def test_retry_is_explicit_and_follows_the_updated_worker(self):
        new = "https://new.invalid"
        resumed = dict(self.job, colab_url=new)
        config.save_json(config.JOBS_PATH, [dict(self.job, status="error", retry_stage="generate")])
        with patch.object(jobs, "retry_job", side_effect=lambda *a, **k: config.save_json(config.JOBS_PATH, [resumed])) as retry:
            text = self.invoke("resume", "local", "--retry", "--url", new, "--out", str(self.out), "--timeout-min", "77")
            self.assertIn("GPU", text)
            retry.assert_called_once_with("local", colab_url=new)
            self._monitor.assert_called_once_with(resumed)
            self._wait_job.assert_called_once_with("local", timeout_min=77)
            self.assertEqual(self.out.read_bytes(), b"video")

    def test_completed_job_exports_without_polling(self):
        config.save_json(config.JOBS_PATH, [self.done])
        self.invoke("resume", "local", "--out", str(self.out))
        self._wait_job.assert_not_called()
        self._monitor.assert_not_called()
        self.assertEqual(self.out.read_bytes(), b"video")
