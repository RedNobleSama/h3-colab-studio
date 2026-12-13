"""Opt-in vision continuations and warning-only review, with no external requests."""
from __future__ import annotations

import json
import threading
from unittest.mock import patch

from PIL import Image

from h3_studio import config, continuity, direction, jobs, media, projects, rewriter, workflows
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import OTHER, SUCCESS, URL, queue

TARGET = {"provider": "openai", "base_url": "https://llm.invalid/v1", "model": "vision-model"}
WARNING = {"available": True, "kind": "repeat", "warning": "疑似跨段重复"}
CLEAN = {"available": True, "kind": "", "warning": ""}


def answer(prompt, reason="stop"):
    return {"choices": [{"message": {"content": prompt}, "finish_reason": reason}]}


class TestAutoDirector(StudioTestCase):
    def mock(self, obj, name, **kw):
        mock = patch.object(obj, name, **kw)
        self.addCleanup(mock.stop)
        return mock.start()

    def setUp(self):
        super().setUp()
        config.save_config({"rewriter": {"provider": "openai", "openai": dict(
            base_url=TARGET["base_url"], model=TARGET["model"], api_key="private-test-key")}})
        self.remote = self.mock(jobs, "COMFY", spec=jobs.COMFY)
        self.remote.get_queue.return_value = queue()
        self.remote.get_history.return_value = SUCCESS
        self.remote.queue_prompt.side_effect = [f"pid{i}" for i in range(30)]
        self.remote.download_view.side_effect = lambda url, info, dest: dest.write_bytes(b"valid")
        self.remote.upload_file.side_effect = lambda url, path, remote_name, **kw: remote_name
        self.mock(media, "ffmpeg_exe")
        self.mock(media, "ffprobe_exe")
        self.mock(media, "validate_video_output")
        self.mock(media, "extract_last_frame")
        self.mock(media, "make_segment_tail")
        self.join = self.mock(media, "join_segments", side_effect=lambda files, counts, dest, w, h: dest)
        self.inspect = self.mock(continuity, "inspect_segment", return_value=CLEAN)
        self.sample = self.mock(direction, "_sample_cut", return_value=[Image.new("RGB", (4, 4))] * 3)
        self.llm = self.mock(rewriter, "_http_json", return_value=answer("Keep moving."))
        self.transfer = self.mock(jobs, "_start_transfer", side_effect=lambda job: jobs._download_worker(job["id"]))

    def submit(self, **options):
        req = dict(mode="text", prompt="A journey", seconds=30, segment_prompts=["step one", "step two", "step three"],
                   segmented=True, colab_url=URL, auto_direct=True, director_consent=TARGET, seed=42)
        return jobs.submit_video_job(dict(req, **options))

    @staticmethod
    def poll(job):
        jobs.refresh_jobs(job["id"])
        return jobs._get_job(job["id"])

    @staticmethod
    def decide(job, action="approve", **values):
        req = dict(action=action, revision=job["review_revision"], segment_index=job["segment_index"], **values)
        result = jobs.review_segment(job["id"], req)
        return jobs._get_job(result["id"])

    def test_bad_options_stale_confirmation_or_missing_key_never_upload_or_queue(self):
        for bad in (dict(director_consent=None), dict(director_consent=True), dict(auto_direct=False),
                    dict(auto_direct=1), dict(review=True, review_on_warning=True), dict(review_on_warning="yes"),
                    dict(director_consent=dict(TARGET, model="other")),
                    dict(director_consent=dict(TARGET, base_url="https://other.invalid")),
                    dict(director_consent=dict(TARGET, api_key="key")),
                    dict(long_take=1), dict(continuity_notes="x" * 501)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.submit(**bad)
        for option in ("long_take", "auto_direct", "review_on_warning"):
            with self.subTest(option=option), self.assertRaises(ValueError):
                jobs.submit_video_job(dict(mode="text", colab_url=URL, prompt="walk", **{option: True}))
        config.save_config({"rewriter": {"openai": {"api_key": "__CLEAR__"}}})
        with self.assertRaisesRegex(ValueError, "API Key"):
            self.submit()
        with self.assertRaises(ValueError):
            projects.save({"name": "x", "draft": {"version": 1, "mode": "text", "director_consent": {"model": "x"}}})
        self.assertFalse(jobs.list_jobs())
        self.remote.ensure_video_support.assert_not_called()
        self.remote.queue_prompt.assert_not_called()
        self.remote.upload_file.assert_not_called()
        self.llm.assert_not_called()

    def test_full_run_keeps_original_drafts_and_only_sends_two_neighboring_shots(self):
        self.llm.side_effect = [answer("turn to the left"), answer("reach the gate")]
        first = self.submit(long_take=True, continuity_notes="红色雨伞", review_on_warning=True)
        self.llm.assert_not_called()
        self.assertEqual(first["director_target"], TARGET)
        second = self.poll(first)
        self.assertEqual(second["status"], "queued")
        self.assertEqual(second["segments"][1]["original_prompt"], "step two")
        self.assertTrue(second["segments"][1]["director_applied"])
        self.assertEqual(second["segments"][1]["seed"], 43)
        graph = self.remote.queue_prompt.call_args.args[1]
        self.assertIn("turn to the left", graph[workflows.N_COND]["inputs"]["prompt"])
        self.assertIn("红色雨伞", graph[workflows.N_COND]["inputs"]["prompt"])
        third = self.poll(second)
        self.assertEqual(third["segments"][2]["original_prompt"], "step three")
        self.assertEqual(third["segments"][2]["prompt"], "reach the gate")
        done = self.poll(third)
        self.assertEqual(done["status"], "done")
        self.assertEqual(self.llm.call_count, 2)
        self.assertEqual(self.remote.queue_prompt.call_count, 3)
        self.assertNotIn("private-test-key", json.dumps(jobs._read_jobs()))
        for i, call in enumerate(self.llm.call_args_list):
            self.assertEqual(call.args[0], TARGET["base_url"] + "/chat/completions")
            self.assertEqual(call.kwargs["retries"], 0)
            parts = call.args[1]["messages"][1]["content"]
            self.assertEqual([p["type"] for p in parts], ["text", "image_url", "image_url", "image_url"])
            context = json.loads(parts[0]["text"])
            self.assertEqual(context["preceding_prompt"], ["step one", "turn to the left"][i])
            self.assertEqual(context["next_draft"], ["step two", "step three"][i])
            self.assertEqual(context["continuity_notes"], "红色雨伞")
            self.assertTrue(context["long_take"])
            self.assertEqual(context["final_clip"], bool(i))
            self.assertNotIn(URL, str(parts))
        self.assertNotIn("step three", str(self.llm.call_args_list[0].args[1]))
        new = self.decide(done, "retake", prompt="new ending", seed=17)
        self.assertTrue(new["review"])
        self.assertNotIn("auto_direct", new)
        self.assertNotIn("director_target", new)

    def test_director_reasons_about_visible_objects_with_only_neighbor_notes(self):
        first = self.submit(action_notes="单个包裹", shot_actions=["甲托着包裹", "乙接稳", "尚未发送"])
        self.llm.return_value = answer("She hands him the parcel.")
        second = self.poll(first)
        self.assertEqual(second["status"], "queued")
        system, user = self.llm.call_args.args[1]["messages"]
        self.assertIn("observed object locations", system["content"])
        self.assertNotIn("尚未发送", str(user))
        data = json.loads(user["content"][0]["text"])
        self.assertEqual(data["action_notes"], "单个包裹")
        self.assertEqual(data["preceding_action"], "甲托着包裹")
        self.assertEqual(data["action_note"], "乙接稳")
        self.assertIn("handoff", second["segments"][1]["action_cue"])
        self.assertIn("乙接稳", second["segments"][1]["action_cue"])
        self.assertNotIn("甲托着包裹", second["segments"][1]["action_cue"])

    def test_clear_action_conflict_pauses_before_the_next_shot_with_no_extra_request(self):
        self.llm.return_value = answer(json.dumps({"action_conflict": "包裹已落地，接收者仍空手。"}))
        first = self.submit(shot_actions=["乙接稳包裹", "乙拆包", "展示内容"])
        pending = self.poll(first)
        self.assertEqual((pending["status"], pending["review_reason"], pending["segment_index"]),
                         ("review", "action_conflict", 0))
        self.assertIn("接收者仍空手", pending["review_message"])
        self.assertFalse(pending.get("director_started"))
        self.assertEqual(pending["segments"][1]["prompt"], "step two")
        self.assertIn("action_conflict", self.llm.call_args.args[1]["messages"][0]["content"])
        self.assertEqual(self.poll(pending), pending)
        self.remote.queue_prompt.assert_called_once()
        self.sample.assert_called_once()
        self.llm.assert_called_once()
        second = self.decide(pending)
        self.assertEqual((second["status"], second["segment_index"]), ("queued", 1))
        self.assertNotIn("review_reason", second)
        self.assertEqual(second["segments"][1]["prompt"], "step two")
        self.llm.assert_called_once()
        self.assertEqual(self.remote.queue_prompt.call_count, 2)

    def test_action_pause_can_be_overridden_with_explicit_direction_or_retake(self):
        conflict = answer(json.dumps({"action_conflict": "门仍然关着。"}))
        self.llm.side_effect = [conflict, answer("The door opens."), conflict]
        first = self.poll(self.submit())
        second = self.decide(first, keep_next_prompt=False)
        self.assertTrue(second["segments"][1]["director_applied"])
        paused = self.poll(second)
        retaken = self.poll(self.decide(paused, "retake", action_note="先转动把手再拉开门。"))
        self.assertEqual(retaken["review_reason"], "retake")
        self.assertEqual(retaken["segments"][1]["action_note"], "先转动把手再拉开门。")
        self.assertEqual(self.remote.queue_prompt.call_count, 3)
        self.assertEqual(self.llm.call_count, 3)

    def test_action_flag_disabled_or_invalid_report_cannot_become_a_director_prompt(self):
        for enabled, value in ((False, "not enabled"), (True, "invalid <Picture 1>"), (True, ["wrong type"])):
            with self.subTest(value=value):
                self.llm.return_value = answer(json.dumps({"action_conflict": value}))
                result = self.poll(self.submit(action_logic=enabled))
                self.assertEqual(result["review_reason"], "director_error")
                self.assertEqual(result["segments"][1]["prompt"], "step two")
                self.assertNotIn(str(value), result["review_message"])
                system = self.llm.call_args.args[1]["messages"][0]["content"]
                self.assertEqual("action_conflict" in system, enabled)

    def test_director_uses_approved_visual_route_and_pins_it_before_sending(self):
        config.save_config({"rewriter": {"provider": "gemini", "vision_provider": "openai",
                                         "vision_model": "visual-route"}})
        target = dict(TARGET, model="visual-route")
        first = self.submit(director_consent=target, shot_states=["入口", "屋内", "落座", "离开"])
        second = self.poll(first)
        self.assertEqual(second["status"], "queued")
        self.assertEqual(second["director_target"], target)
        payload = self.llm.call_args.args[1]
        self.assertEqual(payload["model"], "visual-route")
        context = json.loads(payload["messages"][-1]["content"][0]["text"])
        self.assertEqual([context["next_start"], context["next_end"]], ["屋内", "落座"])
        self.llm.reset_mock()
        config.save_config({"rewriter": {"vision_model": "other"}})
        paused = self.poll(second)
        self.assertEqual(paused["review_reason"], "director_error")
        self.llm.assert_not_called()

    def test_long_take_cut_pause_precedes_next_director_and_gpu_request(self):
        jump = {"available": True, "kind": "cut", "warning": "疑似跳切", "previous_segment": 1}
        self.inspect.side_effect = [CLEAN, jump]
        first = self.submit(long_take=True, review_on_warning=True)
        second = self.poll(first)
        paused = self.poll(second)
        self.assertEqual((paused["status"], paused["review_reason"]), ("review", "warning"))
        self.assertEqual(paused["segments"][1]["continuity"], jump)
        self.assertTrue(self.inspect.call_args.kwargs["long_take"])
        self.assertEqual(len(self.inspect.call_args.args[2]), 1)
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
        self.llm.assert_called_once()

    def test_warning_pauses_before_either_service_and_retake_keeps_warning_mode(self):
        self.inspect.side_effect = [WARNING, CLEAN, CLEAN, WARNING]
        first = self.poll(self.submit(review_on_warning=True))
        self.assertEqual((first["status"], first["review_reason"]), ("review", "warning"))
        self.remote.queue_prompt.assert_called_once()
        self.llm.assert_not_called()
        original = first["segments"][0]["file"]
        again = self.poll(self.decide(first, "retake", prompt="revised"))
        self.assertEqual(again["review_reason"], "retake")
        self.assertFalse(again["review"])
        self.llm.assert_not_called()
        second = self.decide(again, file=original, colab_url=OTHER)
        self.assertEqual(self.sample.call_args.args[0].name, original)
        self.assertEqual(self.remote.queue_prompt.call_args.args[0], OTHER)
        self.assertNotIn("review_reason", second)
        third = self.poll(second)
        self.assertEqual(third["status"], "queued")
        final = self.poll(third)
        self.assertEqual(final["status"], "review")
        self.assertEqual(final["segment_index"], 2)
        self.join.assert_not_called()
        self.assertEqual(self.decide(final)["status"], "done")
        self.assertEqual(self.llm.call_count, 2)

    def test_user_edits_skip_a_call_and_disable_revokes_remaining_calls(self):
        first = self.poll(self.submit(review=True))
        for extra in (dict(keep_next_prompt=1), dict(disable_director="false")):
            with self.assertRaises(ValueError):
                self.decide(first, **extra)
        second = self.decide(first, next_prompt="manually edited", keep_next_prompt=False)
        self.assertEqual(second["segments"][1]["prompt"], "manually edited")
        self.assertTrue(second["auto_direct"])
        third = self.decide(self.poll(second), disable_director=True)
        self.assertNotIn("director_target", third)
        self.assertNotIn("auto_direct", third)
        self.assertEqual(third["segments"][2]["prompt"], "step three")
        self.llm.assert_not_called()
        self.assertEqual(self.remote.queue_prompt.call_count, 3)

    def test_destination_changes_stop_before_frames_are_read(self):
        first = self.submit()
        config.save_config({"rewriter": {"openai": {"model": "changed"}}})
        paused = self.poll(first)
        self.assertEqual(paused["status"], "review")
        self.assertIn("已改变", paused["review_message"])
        self.sample.assert_not_called()
        self.llm.assert_not_called()
        self.remote.queue_prompt.assert_called_once()
        resumed = self.decide(paused, disable_director=True)
        self.assertEqual(self.poll(resumed)["status"], "queued")
        self.llm.assert_not_called()

    def test_billing_error_or_untrusted_response_preserves_draft_no_automatic_retries(self):
        for failure in (RuntimeError(rewriter.BILLING_ERROR), RuntimeError(rewriter.RATE_ERROR),
                        RuntimeError(rewriter.TIMEOUT_ERROR), RuntimeError("LLM HTTP 403：private-data"),
                        answer("bad <Picture 8>"), answer("missing dialogue"), answer("new 「你好」", "length")):
            with self.subTest(failure=failure):
                self.llm.side_effect = [failure]
                submitted = self.submit(segment_prompts=["a", "old 「你好」", "end"])
                count = self.remote.queue_prompt.call_count
                paused = self.poll(submitted)
                self.assertEqual((paused["status"], paused["review_reason"]), ("review", "director_error"))
                self.assertEqual(paused["segments"][1]["prompt"], "old 「你好」")
                self.assertNotIn("private-data", str(paused))
                if str(failure) == rewriter.BILLING_ERROR:
                    self.assertIn("402", paused["review_message"])
                self.assertEqual(self.remote.queue_prompt.call_count, count)
                self.llm.assert_called_once()
                self.assertEqual(self.poll(paused), paused)
                preserved = self.decide(paused)
                self.assertEqual(preserved["segments"][1]["prompt"], "old 「你好」")
                self.llm.assert_called_once()
                self.llm.reset_mock()

    def test_restart_during_request_requires_review_then_can_explicitly_retry(self):
        approved = self.poll(self.submit(review=True))
        with patch.object(jobs, "_start_transfer"):
            intent = self.decide(approved)
        self.assertEqual(intent["status"], "directing")
        jobs._transition(intent, director_started=True)
        jobs.recover_jobs()
        paused = jobs._get_job(intent["id"])
        self.assertIn("中断", paused["review_message"])
        self.assertEqual(paused["status"], "review")
        self.llm.assert_not_called()
        self.remote.queue_prompt.assert_called_once()
        second = self.decide(paused, keep_next_prompt=False)
        self.assertEqual(second["segments"][1]["prompt"], "Keep moving.")
        self.llm.assert_called_once()
        with self.assertRaises(ValueError):
            self.decide(approved)

    def test_cancel_while_decoding_does_not_send_frames(self):
        first = self.submit()

        def stop(*args):
            jobs.cancel_job(first["id"])
            return [Image.new("RGB", (4, 4))] * 3

        self.sample.side_effect = stop
        stopped = self.poll(first)
        self.assertEqual(stopped["status"], "cancelled")
        self.llm.assert_not_called()
        self.remote.queue_prompt.assert_called_once()

    def test_revoking_credentials_while_sampling_stops_before_send(self):
        def revoke(*args):
            config.save_config({"rewriter": {"openai": {"api_key": "__CLEAR__"}}})
            return [Image.new("RGB", (4, 4))] * 3

        self.sample.side_effect = revoke
        stopped = self.poll(self.submit())
        self.assertEqual(stopped["status"], "review")
        self.assertIn("已改变", stopped["review_message"])
        self.llm.assert_not_called()
        self.remote.queue_prompt.assert_called_once()

    def test_restoring_a_failed_retake_does_not_force_review_of_the_next_clean_shot(self):
        self.inspect.side_effect = [WARNING, CLEAN]
        first = self.poll(self.submit(review_on_warning=True))
        original = first["segments"][0]["file"]
        self.remote.get_history.return_value = {"status": {"status_str": "error"}}
        failed = self.poll(self.decide(first, "retake", prompt="changed"))
        self.assertEqual(failed["status"], "error")
        self.remote.get_history.return_value = SUCCESS
        restored = self.decide(failed, "restore", file=original)
        self.assertNotIn("pause_after_retake", restored)
        third = self.poll(self.decide(restored))
        self.assertEqual((third["segment_index"], third["status"]), (2, "queued"))

    def test_cancel_in_flight_prevents_submission_and_resume_returns_to_review(self):
        entered, release = threading.Event(), threading.Event()

        def reply(*a, **kw):
            entered.set()
            release.wait(5)
            return answer("late response")

        self.llm.side_effect = reply
        first = self.submit()
        thread = threading.Thread(target=jobs.refresh_jobs, args=(first["id"],))
        thread.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(jobs.list_jobs()[0]["progress"]["stage"], "directing")
            jobs.recover_jobs()
            jobs.cancel_job(first["id"])
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.llm.assert_called_once()
        self.remote.queue_prompt.assert_called_once()
        jobs.retry_job(first["id"])
        record = jobs._get_job(first["id"])
        self.assertEqual(record["status"], "review")
        self.assertEqual(record["segments"][1]["prompt"], "step two")
