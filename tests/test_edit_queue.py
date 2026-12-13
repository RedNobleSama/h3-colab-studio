"""Exercise the persisted editor queue with isolated storage and local encoders."""
import shutil
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

from h3_studio import config, edit_queue, editing, edit_render, jobs, media, projects
from tests.studio_test_case import StudioTestCase


class EditQueueTests(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(edit_queue.shutdown)
        self.asset = config.LIBRARY_DIR / "video.mp4"
        self.asset.write_bytes(b"sample")
        config.save_json(config.ASSETS_PATH, [dict(id="video", file=self.asset.name, kind="video", name="视频")])
        ref = dict(source="asset", id="video")
        self.clip = dict(**ref, stamp=editing.sources()[0]["stamp"], start=0, end=24, muted=False)
        self.req = dict(title="测试", clips=[self.clip])
        self.queue_file = config.DATA_DIR / "edit_queue.json"

    def wait(self, task, status):
        for _ in range(600):
            current = next(t for t in edit_queue.list_tasks() if t["id"] == task["id"])
            if current["status"] == status:
                return current
            time.sleep(.02)
        self.fail(f"Waiting for {status} got {current}")

    def test_preflight_rejects_unsafe_or_stale_requests_without_decoding(self):
        with patch.object(media, "probe_media") as probe:
            for req in [None, dict(self.req, private="secret"), dict(self.req, project_id="bad"),
                        dict(self.req, clips=[]), dict(self.req, clips=[dict(self.clip, path="/tmp")]),
                        dict(self.req, clips=[dict(self.clip, end=0)]),
                        dict(self.req, clips=[dict(self.clip, end=14401)]),
                        dict(self.req, clips=[dict(self.clip, stamp="old")])]:
                with self.subTest(req=req), self.assertRaises(ValueError):
                    edit_queue.submit(req)
            probe.assert_not_called()
        self.assertEqual(edit_queue.list_tasks(), [])
        self.assertFalse(self.queue_file.exists())

    def test_single_worker_deduplicates_and_cancels_queued_items(self):
        started, proceed = threading.Event(), threading.Event()
        project = projects.save(dict(name="项目", draft=dict(version=1, mode="ref")))
        request = dict(self.req, project_id=project["id"])
        order = []

        def work(req, *, progress, output_id):
            order.append(req["title"])
            progress(30)
            started.set()
            if not proceed.wait(timeout=5):
                raise AssertionError("blocked worker")
            progress(99)
            return {"id": output_id}

        with patch.object(editing, "export_video", side_effect=work):
            try:
                first = edit_queue.submit(request)
                self.assertTrue(started.wait(3))
                same = edit_queue.submit(request)
                self.assertEqual((same["id"], same["percent"]), (first["id"], 30))
                self.assertEqual(same["project_id"], project["id"])
                second = edit_queue.submit(dict(request, title="后续"))
                third = edit_queue.submit(dict(request, title="取消"))
                self.assertEqual(order, ["测试"])
                self.assertEqual(edit_queue.cancel(third["id"])["status"], "cancelled")
                self.assertEqual([t["id"] for t in edit_queue.list_tasks()],
                                 [third["id"], second["id"], first["id"]])
                for public in edit_queue.list_tasks():
                    self.assertFalse({"recipe", "clips", "output_id", "path", "stamp"} & public.keys())
                with self.assertRaises(ValueError):
                    edit_queue.retry(second["id"])
            finally:
                proceed.set()
            self.wait(second, "done")
            self.assertEqual(self.wait(first, "done")["percent"], 100)
            self.assertEqual(order, ["测试", "后续"])
        with self.assertRaises(ValueError):
            edit_queue.cancel(first["id"])
        with self.assertRaises(ValueError):
            edit_queue.retry(first["id"])
        with self.assertRaises(ValueError):
            edit_queue.cancel("missing")

    def test_shutdown_interrupts_running_and_next_start_drains_queue(self):
        started = threading.Event()

        def work(req, *, progress, output_id):
            if req["title"] == "测试":
                started.set()
                while True:
                    progress(40)
                    time.sleep(.01)
            return {"id": output_id}

        with patch.object(editing, "export_video", side_effect=work):
            first = edit_queue.submit(self.req)
            self.assertTrue(started.wait(3))
            second = edit_queue.submit(dict(self.req, title="排队"))
            edit_queue.shutdown()
            self.assertRegex(self.wait(first, "error")["error"], "中断")
            self.wait(second, "queued")
            edit_queue.start()
            self.wait(second, "done")

    def test_crash_recovery_distinguishes_committed_and_interrupted_jobs(self):
        with patch.object(edit_queue, "start"):
            stale = edit_queue.submit(self.req)
            committed = edit_queue.submit(dict(self.req, title="已有成片"))
        records = config.load_json(self.queue_file, [])
        for task in records:
            task.update(status="running", output_id="edit_" + task["id"], percent=99)
        config.save_json(self.queue_file, records)
        job_id = "edit_" + committed["id"]
        jobs._record_job(dict(id=job_id, status="done", mode="edit"))
        with patch.object(editing, "export_video") as export:
            edit_queue.start()
            self.assertEqual(self.wait(committed, "done")["job_id"], job_id)
            self.assertRegex(self.wait(stale, "error")["error"], "中断")
            export.assert_not_called()

    def test_cancel_after_link_rolls_back_before_saving_job(self):
        def cancel_after_publish(clips, dest, width, height, fit, *, progress):
            dest.write_bytes(b"result")
            target, = edit_queue.list_tasks()
            self.assertTrue(edit_queue.cancel(target["id"])["cancel_requested"])

        with patch.object(media, "probe_media", return_value={"width": 32, "height": 32,
                                                            "duration": 1, "has_audio": False}), \
                patch.object(edit_render, "render", side_effect=cancel_after_publish):
            task = edit_queue.submit(self.req)
            self.wait(task, "cancelled")
            self.assertFalse(list(config.OUTPUTS_DIR.iterdir()))
            self.assertFalse(jobs.list_jobs())
            self.assertEqual(self.asset.read_bytes(), b"sample")
            self.asset.write_bytes(b"changed")
            retried = edit_queue.retry(task["id"])
            self.assertEqual(retried["id"], task["id"])
            self.assertRegex(self.wait(retried, "error")["error"], "源视频已变化")
            self.assertFalse(jobs.list_jobs())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_real_encode_cancel_and_retry_with_audio(self):
        original = self.data_dir / "original.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x96:r=24:d=2",
                        "-f", "lavfi", "-i", "sine=d=2", "-c:v", "libx264", "-threads", "1", "-c:a", "aac",
                        original], timeout=15, check=True)
        asset = jobs.add_asset_file(original)
        ref = dict(source="asset", id=asset["id"])
        req = dict(self.req, clips=[dict(ref, stamp=editing.prepare(ref)["stamp"], start=2, end=33, muted=False)])
        # Cancel just after the FFmpeg process starts, independent of the host's encoding speed.
        popen = subprocess.Popen
        child = []

        def launch(cmd, *args, **kwargs):
            process = popen(cmd, *args, **kwargs)
            if "-progress" in cmd:
                child.append(process)
                edit_queue.cancel(edit_queue.list_tasks()[0]["id"])
            return process

        with patch.object(subprocess, "Popen", side_effect=launch):
            task = edit_queue.submit(req)
            self.wait(task, "cancelled")
        self.assertEqual(len(child), 1)
        self.assertIsNotNone(child[0].poll())
        self.assertFalse(jobs.list_jobs())
        self.assertFalse(list(config.OUTPUTS_DIR.iterdir()))
        edit_queue.retry(task["id"])
        result = self.wait(task, "done")
        job, = jobs.list_jobs()
        self.assertEqual(job["id"], result["job_id"])
        self.assertEqual(job["edit_recipe"]["clips"], req["clips"])
        path = config.OUTPUTS_DIR / job["local_file"]
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [path])
        info = media.probe_media(path, "video", local_only=True)
        self.assertAlmostEqual(info["duration"], 31 / config.FPS)
        self.assertTrue(info["has_audio"])
