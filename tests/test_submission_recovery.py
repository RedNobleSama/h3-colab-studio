"""Durability across unacknowledged POSTs, lost tunnels and local restarts."""
import json
import uuid
from unittest.mock import patch

from h3_studio import config, jobs
from h3_studio.comfy_client import COMFY, ComfyError, PromptRejected
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import OTHER, OUTPUT, SUCCESS, URL, job, queue
from tests.test_sd_workflow import h3_catalog


class TestSubmissionRecovery(StudioTestCase):
    request = dict(mode="text", colab_url=URL, prompt="Walk slowly", seconds=8)

    def test_lost_reply_is_journaled_before_post_and_auto_recovers_without_replay(self):
        def post(url, path, payload, **kw):
            record, = jobs._read_jobs()
            self.assertEqual((url, path), (URL, "/prompt"))
            self.assertEqual(record["status"], "submitting")
            self.assertEqual(uuid.UUID(record["id"]).version, 4)
            self.assertEqual(record["submission_id"], payload["prompt_id"])
            self.assertEqual(record["id"], payload["extra_data"]["h3_request_id"])
            # A concurrent recovery loop cannot race the actual POST.
            jobs._download_worker(record["id"])
            self.assertEqual(jobs._get_job(record["id"]), record)
            raise TimeoutError("private-worker-error")

        with patch.object(COMFY, "request_json", side_effect=post) as send, self.assertRaisesRegex(
                ComfyError, "待确认") as caught:
            jobs.submit_video_job(self.request)
        send.assert_called_once()
        waiting, = jobs.list_jobs()
        self.assertEqual(waiting["status"], "unconfirmed")
        self.assertNotIn("private-worker-error", str(caught.exception) + json.dumps(waiting))
        with self.assertRaises(ValueError):
            jobs.cancel_job(waiting["id"])
        with self.assertRaises(ValueError):
            jobs.retry_job(waiting["id"])
        with patch.object(COMFY, "request_json", return_value=queue(running=[waiting["id"]])) as read:
            running, = jobs.refresh_jobs()
        read.assert_called_once_with(URL, "/queue", timeout=20)
        self.assertEqual(running["status"], "running")
        self.assertNotIn("submission_id", running)
        self.assertNotIn("submission_uncertain", running)
        self.assertNotIn("sync_error", running)

    def test_abrupt_exit_and_finished_remote_starts_download_only(self):
        with patch.object(COMFY, "request_json", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            jobs.submit_video_job(self.request)
        record, = jobs._read_jobs()
        self.assertEqual(record["status"], "submitting")
        with patch.object(jobs, "_start_transfer", side_effect=lambda j: jobs._download_worker(j["id"])):
            jobs.recover_jobs()
        self.assertEqual(jobs._get_job(record["id"])["status"], "unconfirmed")
        replies = [queue(), {record["id"]: SUCCESS}]
        with patch.object(COMFY, "request_json", side_effect=replies) as read, patch.object(jobs, "_start_transfer") as start:
            result, = jobs.refresh_jobs()
        self.assertEqual(result["status"], "downloading")
        self.assertEqual(result["remote_output"], OUTPUT)
        self.assertEqual([call.args[1] for call in read.call_args_list], ["/queue", "/history/" + record["id"]])
        start.assert_called_once()

    def test_explicit_rejection_and_local_storage_failure_are_distinct(self):
        with patch.object(jobs, "_record_job", side_effect=OSError), patch.object(COMFY, "queue_prompt") as send:
            with self.assertRaises(OSError):
                jobs.submit_video_job(self.request)
            send.assert_not_called()
        with patch.object(COMFY, "request_json", side_effect=ComfyError("invalid graph", status=400)):
            with self.assertRaises(PromptRejected):
                jobs.submit_video_job(self.request)
        rejected, = jobs._read_jobs()
        self.assertEqual(rejected["status"], "error")
        self.assertNotIn("submission_uncertain", rejected)
        self.assertNotIn("submission_id", rejected)
        self.assertIn("invalid graph", rejected["error"])

    def test_legacy_marker_finds_exact_queue_or_history_id_and_cancel_uses_remote_id(self):
        original = job("client", "unconfirmed", submission_id="client", submission_uncertain=True)
        marked = [0, "worker", {}, {"h3_request_id": "client"}]
        with patch.object(COMFY, "request_json", side_effect=[dict(queue(), queue_running=[marked]), {}, {}]):
            self.assertEqual(COMFY.find_prompt(OTHER, "client", unconfirmed=True), "worker")
        jobs._record_job(original)
        history = {"worker": {"prompt": marked}}
        with patch.object(COMFY, "request_json", side_effect=[queue(), {}, history]) as read:
            found = jobs.locate_job("client", colab_url=OTHER + "/")
        self.assertTrue(all(len(c.args) == 2 and c.args[0] == OTHER for c in read.call_args_list))
        self.assertEqual(found["id"], "client")
        self.assertEqual(jobs._remote_id(found), "worker")
        self.assertEqual(found["colab_url"], OTHER)
        with patch.object(COMFY, "get_queue", return_value=queue(running=["worker"])), patch.object(COMFY, "interrupt") as stop:
            jobs.cancel_job("client")
        stop.assert_called_once_with(OTHER, "worker")

    def test_lookup_failure_leaves_address_and_existing_record_intact(self):
        original = job("client", "unconfirmed", submission_id="client", submission_uncertain=True)
        jobs._record_job(original)
        def entry(pid, marker):
            return {"prompt": [1, pid, {}, {"h3_request_id": marker}]}
        for history in ({}, {"a": entry("a", "unrelated")}, {"a": entry("b", "client")},
                        {"a": entry("a", "client"), "b": entry("b", "client")}):
            with self.subTest(history=history), patch.object(COMFY, "request_json", side_effect=[queue(), {}, history]), \
                    patch.object(COMFY, "get_drive_output", return_value=None):
                with self.assertRaises(ComfyError):
                    jobs.locate_job("client", colab_url=OTHER)
                self.assertEqual(jobs._read_jobs(), [original])

    def test_download_lookup_requires_the_original_successful_result(self):
        failed = job(status="error", remote_output=OUTPUT, request_marker="mine")
        jobs._record_job(failed)
        wrong_file = {"outputs": {"sv": {"videos": [dict(OUTPUT, filename="other.mp4")]}}}
        for entry in (None, wrong_file, dict(SUCCESS, status={"status_str": "error"}),
                      dict(SUCCESS, prompt=[0, "a", {}, {"h3_request_id": "other"}])):
            with self.subTest(entry=entry), patch.object(COMFY, "get_history", return_value=entry), \
                    patch.object(jobs, "_start_transfer") as start, self.assertRaises(ComfyError):
                jobs.locate_job("a", colab_url=OTHER)
            start.assert_not_called()
            self.assertEqual(jobs._read_jobs(), [failed])

    def test_legacy_marker_must_not_bind_to_an_existing_remote_job(self):
        jobs._record_job(job("first", remote_prompt_id="worker"))
        waiting = job("second", "unconfirmed", submission_id="second", submission_uncertain=True)
        jobs._record_job(waiting)
        with patch.object(COMFY, "find_prompt", return_value="worker"), self.assertRaisesRegex(ValueError, "另一条"):
            jobs.locate_job("second")
        self.assertEqual(jobs._get_job("second"), waiting)

    def test_conflicting_queue_marker_cannot_attach_automatically_or_manually(self):
        waiting = job("second", "unconfirmed", submission_id="second", request_marker="second")
        jobs._record_job(waiting)
        mismatch = [0, "second", {}, {"h3_request_id": "first"}]
        with patch.object(COMFY, "get_queue", return_value=dict(queue(), queue_pending=[mismatch])):
            found, = jobs.refresh_jobs()
            self.assertEqual(found["status"], "unconfirmed")
            self.assertIn("标记", found["sync_error"])
            with self.assertRaisesRegex(ComfyError, "标记"):
                jobs.locate_job("second")

    def test_failed_poll_during_lookup_does_not_invalidate_a_match(self):
        original = job(sync_error="lost")
        jobs._record_job(original)
        def poll(*args, **kw):
            jobs._sync_failed(original, "offline again")
            return "a"
        with patch.object(COMFY, "find_prompt", side_effect=poll):
            found = jobs.locate_job("a", colab_url=OTHER)
        self.assertEqual(found["colab_url"], OTHER)
        self.assertNotIn("retry_after", found)

    def test_reconnect_cannot_overwrite_a_newer_status_or_charge_twice_for_download(self):
        original = job(sync_error="lost")
        jobs._record_job(original)
        def advance(*args, **kw):
            jobs._transition(original, status="running", sync_error=None)
            return "a"
        with patch.object(COMFY, "find_prompt", side_effect=advance), self.assertRaisesRegex(ValueError, "更新"):
            jobs.locate_job("a", colab_url=OTHER)
        self.assertEqual(jobs._get_job("a")["colab_url"], URL)
        jobs._transition(jobs._get_job("a"), status="error", remote_output=OUTPUT, worker_seconds=16)
        with patch.object(COMFY, "request_json", side_effect=[{"a": SUCCESS}]), patch.object(jobs, "_start_transfer") as start:
            found = jobs.locate_job("a", colab_url=OTHER)
        self.assertEqual((found["status"], found["worker_seconds"]), ("downloading", 16))
        start.assert_called_once_with(found)


class TestWorkerPreflight(StudioTestCase):
    def test_missing_motion_node_or_model_blocks_even_text_first_clip_before_post(self):
        for name in ("MiniMaxH3MotionContext", "MiniMaxH3MotionContextTrim", "UNETLoader", "MiniMaxH3ImageToVideo"):
            catalog = h3_catalog()
            if name == "UNETLoader":
                catalog[name]["input"]["required"] = {}
                expected = "safetensors"
            else:
                del catalog[name]
                expected = name
            with self.subTest(name=name), patch.object(COMFY, "request_json", return_value=catalog) as read:
                with self.assertRaisesRegex(ComfyError, expected):
                    jobs.submit_video_job(dict(mode="text", segmented=True, colab_url=URL, prompt="walk", seconds=16))
                paths = [call.args[1] for call in read.call_args_list]
                self.assertNotIn("/object_info", paths)
                self.assertIn("/object_info/MiniMaxH3ImageToVideo", paths)
                self.assertEqual(jobs._read_jobs(), [])

    def test_incompatible_context_or_guide_input_stops_submission(self):
        catalog = h3_catalog()
        catalog["MiniMaxH3MotionContext"]["input"]["required"]["context_length"] = [["999"]]
        catalog["MiniMaxH3AddGuide"]["input"]["required"]["new_setting"] = ["INT"]
        with patch.object(COMFY, "request_json", return_value=catalog):
            with self.assertRaisesRegex(ComfyError, r"MiniMaxH3AddGuide.new_setting.*context_length="):
                COMFY.ensure_video_support(URL, config.DEFAULT_CONFIG, end_guide=True)

    def test_only_required_guides_and_audio_are_checked(self):
        catalog = h3_catalog()
        for name in ("MiniMaxH3AddGuide", "LoadAudio"):
            del catalog[name]
        with patch.object(COMFY, "request_json", return_value=catalog):
            COMFY.ensure_video_support(URL, config.DEFAULT_CONFIG)
            with self.assertRaisesRegex(ComfyError, "MiniMaxH3AddGuide"):
                COMFY.ensure_video_support(URL, config.DEFAULT_CONFIG, end_guide=True)
            with self.assertRaisesRegex(ComfyError, "LoadAudio"):
                COMFY.ensure_video_support(URL, config.DEFAULT_CONFIG, audio=True)
