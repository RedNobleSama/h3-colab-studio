"""Local mix alignment, queued post production and publishing boundaries."""
import io
import os
import shutil
import subprocess
import time
import unittest
import wave
from unittest.mock import patch

from h3_studio import config, edit_queue, edit_usage, jobs, postprocess as post
from tests.studio_test_case import StudioTestCase


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestPostQueue(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(edit_queue.shutdown)
        self.path = config.OUTPUTS_DIR / "source.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "color=s=160x96:r=24:d=7", "-f", "lavfi", "-i", "sine=f=523:d=7",
                    "-c:v", "libx264", "-threads", "1", "-c:a", "aac", self.path)
        jobs._record_job(dict(id="source", status="done", mode="edit", edit_title="初剪", project_id="demo",
                              local_file=self.path.name))
        song = self.data_dir / "song.wav"
        self.ffmpeg("-f", "lavfi", "-i", "sine=f=881:d=0.287:r=48000", song)
        self.track = jobs.add_asset_file(song)
        self.settings = dict(music_id=self.track["id"], voice_id=self.track["id"],
                             music_volume=55, voice_volume=130, original_volume=43)
        self.req = dict(settings=self.settings)

    @staticmethod
    def ffmpeg(*args):
        return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], capture_output=True,
                              check=True, timeout=15).stdout

    def wait(self, task, status):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            current = next(t for t in edit_queue.list_tasks() if t["id"] == task["id"])
            if current["status"] == status:
                return current
            if current["status"] in {"done", "error", "cancelled"}:
                break
            time.sleep(.02)
        self.fail(f"Expected {status} got {current}")

    def preview(self, start=1.125, duration=5):
        wav, stamp = post.preview_mix("source", dict(self.req, start=start, duration=duration))
        with wave.open(io.BytesIO(wav)) as stream:
            self.assertEqual((stream.getnchannels(), stream.getsampwidth(), stream.getframerate()), (2, 2, 48000))
            self.assertEqual(stream.getnframes(), round(min(7 - start, duration) * 48000))
            return stream.readframes(stream.getnframes()), stamp

    def test_preview_slices_the_whole_mix_and_matches_the_queued_render(self):
        segment, stamp = self.preview()
        whole, other = self.preview(0, 10)
        self.assertEqual(stamp, other)
        first = 4 * round(1.125 * 48000)
        self.assertEqual(segment, whole[first:first + len(segment)])
        tail, _ = self.preview(6.875)
        self.assertEqual(tail, whole[-len(tail):])
        self.assertFalse(list(config.TMP_DIR.iterdir()))
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.path])
        with patch.object(edit_queue, "start"):
            item = edit_queue.submit_post("source", dict(self.req, preview_stamp=stamp))
            self.assertEqual(item, edit_queue.submit_post("source", self.req))
            self.assertFalse(set(item) & {"settings", "stamp", "source_id", "recipe"})
            self.assertEqual(item["kind"], "post")
            self.assertEqual(item["project_id"], "demo")
            usage = edit_usage.inspect(dict(source="job", id="source"))
            self.assertEqual(usage["active_exports"], 1)
            self.assertFalse(usage["incomplete"])
            self.assertFalse(edit_usage.inspect(dict(source="asset", id="source"))["active_exports"])
        edit_queue.start()
        saved = self.wait(item, "done")
        output = jobs._get_job(saved["job_id"])
        self.assertEqual((output["seconds"], output["mode"], output["source_job_id"]), (7, "post", "source"))
        self.assertEqual(output["postprocess"]["voice_id"], self.track["id"])
        self.assertEqual(saved["percent"], 100)
        self.assertNotIn("recipe", edit_queue._load()[0])
        pcm = self.ffmpeg("-i", config.OUTPUTS_DIR / output["local_file"], "-vn", "-f", "s16le", "-")
        # The MP4 uses lossy AAC. Compare its decoded signal at the same samples, including many music loops.
        actual = memoryview(pcm[first:first + len(segment)]).cast("h")[::8]
        expected = memoryview(segment).cast("h")[::8]
        self.assertEqual(len(actual), len(expected))
        self.assertLess(sum((a - b) ** 2 for a, b in zip(actual, expected)), sum(b*b for b in expected) * .02)

    def test_preview_rejects_muted_invalid_and_out_of_bounds_requests(self):
        request = dict(self.req, start=0, duration=5)
        for update in ({"start": -1}, {"start": 7}, {"start": float("nan")}, {"start": True}, {"start": 10**500},
                       {"duration": 11}, {"duration": 0}, {"duration": 5.0}, {"path": self.path.name},
                       {"settings": {"music_id": "../song.wav"}}, {"settings": {"original_volume": 0}}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                post.preview_mix("source", dict(request, **update))
        for data in (None, {}, dict(self.req, path="/tmp"), {"settings": {"srt": "bad timecode"}},
                     dict(self.req, preview_stamp="wrong")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                edit_queue.submit_post("source", data)
        self.assertFalse(edit_queue.list_tasks())
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.path])

    def test_queue_rejects_stale_mix_or_media_before_and_during_export(self):
        _, stamp = self.preview()
        with self.assertRaisesRegex(ValueError, "重新试听"):
            edit_queue.submit_post("source", dict(settings=dict(self.settings, voice_volume=129), preview_stamp=stamp))
        with patch.object(edit_queue, "start"):
            queued = edit_queue.submit_post("source", self.req)
            edit_queue.cancel(queued["id"])
            self.assertEqual(edit_queue.list_tasks()[0]["status"], "cancelled")
        track = config.LIBRARY_DIR / self.track["file"]
        os.utime(track, (1, 1))
        with self.assertRaisesRegex(ValueError, "重新试听"):
            edit_queue.submit_post("source", dict(self.req, preview_stamp=stamp))
        edit_queue.retry(queued["id"])
        self.assertIn("已变化", self.wait(queued, "error")["error"])
        run = post._run

        def replace_after_encode(*args, **kwargs):
            run(*args, **kwargs)
            os.utime(self.path, (2, 2))

        with patch.object(post, "_run", side_effect=replace_after_encode):
            task = edit_queue.submit_post("source", self.req)
            self.assertIn("已变化", self.wait(task, "error")["error"])
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.path])
        self.assertEqual([j["id"] for j in jobs.list_jobs()], ["source"])

    def test_running_cancel_reaps_ffmpeg_and_retry_commits_once_after_restart(self):
        children, popen = [], subprocess.Popen

        def launch(cmd, *args, **kwargs):
            process = popen(cmd, *args, **kwargs)
            if "-progress" in cmd:
                children.append(process)
                edit_queue.cancel(edit_queue.list_tasks()[0]["id"])
            return process

        with patch.object(subprocess, "Popen", side_effect=launch):
            task = edit_queue.submit_post("source", self.req)
            self.wait(task, "cancelled")
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].poll())
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.path])
        edit_queue.retry(task["id"])
        saved = self.wait(task, "done")
        edit_queue.shutdown()
        self.assertRegex(saved["job_id"], r"^post_[0-9a-f]{32}$")
        # Recreate the short gap between saving jobs.json and updating edit_queue.json.
        interrupted = dict(task, status="running", percent=99, output_id=saved["job_id"])
        edit_queue._write([interrupted])
        with patch.object(post, "export_video") as encode:
            edit_queue.start()
            self.assertEqual(self.wait(task, "done")["job_id"], saved["job_id"])
            encode.assert_not_called()
        self.assertEqual(len(jobs.list_jobs()), 2)
