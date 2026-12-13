"""Deterministic tests for cancellation, concurrent polling, and recovery."""
import subprocess
import sys
import threading
import time
from unittest.mock import patch

from h3_studio import config, jobs, media
from tests.studio_test_case import StudioTestCase

URL = "https://worker-a.invalid"
OTHER = "https://worker-b.invalid"
OUTPUT = {"filename": "out.mp4", "type": "output"}
SUCCESS = {"outputs": {"sv": {"videos": [OUTPUT]}}}


def queue(running=(), pending=()):
    return {"queue_running": list(enumerate(running)), "queue_pending": list(enumerate(pending))}


def job(name="a", status="queued", **extra):
    return dict(id=name, status=status, colab_url=URL, mode="text", **extra)


class TestLifecycle(StudioTestCase):
    def setUp(self):
        super().setUp()
        client = patch.object(jobs, "COMFY", spec=jobs.COMFY)
        self.remote = client.start()
        self.addCleanup(client.stop)
        # The byte markers below model successful media files without codecs.
        validator = patch.object(media, "validate_video_output", return_value=24)
        self.validate = validator.start()
        self.addCleanup(validator.stop)
        self.addCleanup(self.wait_for_idle)
        self.remote.get_queue.return_value = queue()
        self.remote.get_history.return_value = None
        self.remote.download_view.side_effect = lambda url, info, dest: dest.write_bytes(b"complete")
        self.store(job())

    def store(self, *records):
        config.save_json(config.JOBS_PATH, list(records))

    def wait_for_idle(self):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with config.STORAGE_LOCK:
                if not jobs._SYNCING and not jobs._TRANSFERRING:
                    return
            time.sleep(0.005)
        self.fail("Background work did not finish")

    def test_fast_transfer_during_second_history_lookup_is_not_overwritten(self):
        self.store(job(), job("b"))
        seen = []

        def lookup(url, name):
            if name == "b":
                deadline = time.monotonic() + 2
                while jobs._get_job("a")["status"] != "done" and time.monotonic() < deadline:
                    time.sleep(0.005)
                seen.append(jobs._get_job("a")["status"])
            return SUCCESS

        self.remote.get_history.side_effect = lookup
        jobs.refresh_jobs()
        self.wait_for_idle()
        self.assertEqual(seen, ["done"])
        self.assertEqual([j["status"] for j in jobs.refresh_jobs()], ["done", "done"])
        self.assertEqual(self.remote.download_view.call_count, 2)
        self.assertTrue((config.OUTPUTS_DIR / "a.mp4").is_file())

    def test_failed_download_is_atomic_and_retry_does_not_requeue(self):
        def broken(url, info, dest):
            dest.write_bytes(b"incomplete")
            raise TimeoutError("network lost")

        self.remote.get_history.return_value = SUCCESS
        self.remote.download_view.side_effect = broken
        with self.assertLogs("h3_studio.jobs", "WARNING"):
            jobs.refresh_jobs()
            self.wait_for_idle()
        self.assertEqual(jobs._get_job("a")["status"], "error")
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [])
        self.remote.download_view.side_effect = lambda url, info, dest: dest.write_bytes(b"complete")
        jobs.retry_job("a")
        self.wait_for_idle()
        self.assertEqual((config.OUTPUTS_DIR / "a.mp4").read_bytes(), b"complete")
        self.assertNotIn("error", jobs._get_job("a"))
        self.remote.queue_prompt.assert_not_called()
        with self.assertRaises(ValueError):
            jobs.retry_job("a")

    def test_restart_recovers_published_output_and_deduplicates_transfers(self):
        self.store(job(status="downloading", remote_output=OUTPUT, atomic_output=True),
                   job("b", "downloading", remote_output=OUTPUT))
        (config.OUTPUTS_DIR / "a.mp4").write_bytes(b"saved")
        started = threading.Event()
        release = threading.Event()

        def download(url, info, dest):
            started.set()
            release.wait(2)
            dest.write_bytes(b"complete")

        self.remote.download_view.side_effect = download
        try:
            jobs.recover_jobs()
            self.assertTrue(started.wait(2))
            jobs.recover_jobs()
            jobs.refresh_jobs()
        finally:
            release.set()
        self.wait_for_idle()
        self.assertEqual([j["status"] for j in jobs.list_jobs()], ["done", "done"])
        self.assertEqual((config.OUTPUTS_DIR / "a.mp4").read_bytes(), b"saved")
        self.validate.assert_any_call(config.OUTPUTS_DIR / "a.mp4", None)
        self.remote.download_view.assert_called_once()
        self.remote.queue_prompt.assert_not_called()

    def test_restart_and_join_retry_reuse_the_downloaded_clip(self):
        self.store(job(status="joining", extend={"source_id": "src"}, remote_output=OUTPUT,
                       width=480, height=480, atomic_output=True))
        (config.OUTPUTS_DIR / "a_clip.mp4").write_bytes(b"clip")
        config.save_json(config.ASSETS_PATH, [{"id": "src", "kind": "video", "file": "src.mp4"}])
        with patch.object(jobs, "conform_video"), patch.object(jobs, "join_clips") as merge:
            merge.side_effect = RuntimeError("ffmpeg failed")
            with self.assertLogs("h3_studio.jobs", "WARNING"):
                jobs.recover_jobs()
                self.wait_for_idle()
            self.assertEqual(jobs._get_job("a")["clip_file"], "a_clip.mp4")
            merge.side_effect = lambda src, clip, dest: dest.write_bytes(b"final")
            jobs.retry_job("a")
            self.wait_for_idle()
        self.assertEqual(jobs._get_job("a")["status"], "done")
        self.assertEqual((config.OUTPUTS_DIR / "a_full.mp4").read_bytes(), b"final")
        self.remote.download_view.assert_not_called()

    def test_cancel_queued_job_uses_its_original_worker_and_only_its_id(self):
        config.save_config({"colab_url": OTHER})
        self.remote.get_queue.side_effect = [queue(["b"], ["a"]), queue(["b"])]
        jobs.cancel_job("a")
        self.remote.delete_queued.assert_called_once_with(URL, "a")
        self.remote.interrupt.assert_not_called()
        self.assertEqual(jobs._get_job("a")["status"], "cancelled")

    def test_poll_can_observe_queue_removal_before_delete_request_returns(self):
        self.remote.get_queue.side_effect = [queue(pending=["a"]), queue(), queue()]
        self.remote.delete_queued.side_effect = lambda *_: jobs.refresh_jobs()
        jobs.cancel_job("a")
        result = jobs._get_job("a")
        self.assertEqual(result["status"], "cancelled")
        self.assertNotIn("sync_error", result)

    def test_unconfirmed_cancel_does_not_disable_the_button_permanently(self):
        self.remote.get_queue.return_value = queue(["a"])
        jobs.cancel_job("a")
        deadline = jobs._get_job("a")["cancel_until"]
        with patch.object(jobs.time, "time", return_value=deadline + 1):
            result = jobs.refresh_jobs()[0]
        self.assertEqual(result["status"], "running")
        self.assertNotIn("cancel_requested", result)

    def test_already_joined_outputs_require_neither_network_nor_local_reencoding(self):
        self.store(job(status="joining", extend={"source_id": "src"}, remote_output=OUTPUT, atomic_output=True))
        for filename in ("a_full.mp4", "a_clip.mp4"):
            (config.OUTPUTS_DIR / filename).write_bytes(b"published")
        with patch.object(jobs, "join_clips") as join:
            jobs.recover_jobs()
            self.wait_for_idle()
        self.assertEqual(jobs._get_job("a")["local_file"], "a_full.mp4")
        self.validate.assert_any_call(config.OUTPUTS_DIR / "a_clip.mp4", None)
        self.validate.assert_any_call(config.OUTPUTS_DIR / "a_full.mp4", 24)
        self.remote.download_view.assert_not_called()
        join.assert_not_called()

    def test_background_poll_does_not_wait_for_another_worker(self):
        blocked = threading.Event()
        release = threading.Event()
        self.store(job(), dict(job("b"), colab_url=OTHER))

        def get_queue(url):
            if url == URL:
                blocked.set()
                release.wait(3)
            return queue(["a", "b"])

        self.remote.get_queue.side_effect = get_queue
        try:
            jobs.refresh_jobs(background=True)
            self.assertTrue(blocked.wait(2))
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and jobs._get_job("b")["status"] != "running":
                time.sleep(0.005)
            self.assertEqual([j["status"] for j in jobs.list_jobs()], ["queued", "running"])
        finally:
            release.set()
        self.wait_for_idle()

    def test_cancel_follows_remote_state_and_waits_for_confirmation(self):
        self.remote.get_queue.return_value = queue(["a"])
        jobs.cancel_job("a")  # local job was still queued
        self.remote.interrupt.assert_called_once_with(URL, "a")
        self.assertTrue(jobs._get_job("a")["cancel_requested"])
        self.remote.get_queue.return_value = queue()
        self.remote.get_history.return_value = {"status": {"messages": [["execution_interrupted", {}]]}}
        self.assertEqual(jobs.refresh_jobs()[0]["status"], "cancelled")

    def test_cancel_failure_never_marks_done_or_interrupts_unrelated_work(self):
        self.remote.get_queue.return_value = queue(["b"])
        with self.assertRaises(ValueError):
            jobs.cancel_job("a")
        self.remote.interrupt.assert_not_called()
        self.remote.get_queue.return_value = queue(["a"])
        self.remote.interrupt.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            jobs.cancel_job("a")
        self.assertEqual(jobs._get_job("a"), job())

    def test_pending_job_started_during_cancel_can_still_be_stopped(self):
        self.remote.get_queue.side_effect = [queue(pending=["a"]), queue(["a"])]
        with self.assertRaisesRegex(ValueError, "已经开始"):
            jobs.cancel_job("a")
        self.assertNotIn("cancel_requested", jobs._get_job("a"))
        self.remote.get_queue.side_effect = [queue(["a"]), queue()]
        jobs.cancel_job("a")
        self.remote.interrupt.assert_called_once_with(URL, "a")

    def test_completed_result_wins_over_late_cancellation(self):
        self.remote.get_queue.side_effect = [queue(["a"]), queue()]
        self.remote.get_history.return_value = SUCCESS
        jobs.cancel_job("a")
        self.wait_for_idle()
        self.assertEqual(jobs._get_job("a")["status"], "done")

    def test_offline_backoff_does_not_block_live_jobs_or_resurrect_forgotten_record(self):
        other = dict(job("b"), colab_url=OTHER)
        self.store(job(), other)
        self.remote.get_queue.side_effect = [TimeoutError("timeout"), queue(["b"]), queue(["b"])]
        result = jobs.refresh_jobs()
        self.assertIn("timeout", result[0]["sync_error"])
        self.assertEqual(result[1]["progress"]["stage"], "running")
        jobs.refresh_jobs()
        self.assertEqual(self.remote.get_queue.call_count, 3)
        stale = jobs._get_job("a")
        jobs.delete_job("a", forget=True)
        self.assertIsNone(jobs._transition(stale, status="running"))
        self.assertEqual([j["id"] for j in jobs.list_jobs()], ["b"])

    def test_active_job_and_extension_source_are_protected(self):
        self.store(job(extend={"source_id": "src"}))
        config.save_json(config.ASSETS_PATH, [{"id": "src", "kind": "video", "file": "src.mp4"}])
        with self.assertRaises(ValueError):
            jobs.delete_asset("src")
        with self.assertRaises(ValueError):
            jobs.delete_job("a")
        with self.assertRaises(ValueError):
            jobs.delete_job("a", forget=True)
        self.assertEqual(jobs.get_asset("src")["id"], "src")

    def test_cli_and_web_processes_do_not_lose_each_others_records(self):
        code = """
import sys
from h3_studio.jobs import _record_job
for i in range(10):
    _record_job({'id': sys.argv[1] + str(i), 'status': 'done'})
"""
        workers = [subprocess.Popen([sys.executable, "-B", "-c", code, prefix], cwd=config.PROJECT_ROOT)
                   for prefix in ("b", "c", "d")]
        for process in workers:
            self.assertEqual(process.wait(timeout=10), 0)
        self.assertEqual(len({j["id"] for j in jobs.list_jobs()}), 31)
