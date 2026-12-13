"""Local HTTP workflow from a completed long take to a de-duplicated MP4."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import random
import shutil
import subprocess
import threading
import time
import unittest

from h3_studio import config, edit_queue, jobs, media, server
from tests.studio_test_case import StudioTestCase


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestEditTimeline(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(edit_queue.shutdown)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        worker = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(httpd.shutdown)
        self.conn = HTTPConnection(*httpd.server_address, timeout=20)
        self.addCleanup(self.conn.close)

        # Give each frame a distinct pattern. Repeat exactly the last second
        # of the original at the start of the first generated shot.
        rng = random.Random(72)
        images = [rng.randbytes(16 * 12) + bytes([128]) * 96 for _ in range(144)]
        self.path = config.OUTPUTS_DIR / "series_full.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "rawvideo", "-s", "16x12",
                        "-pix_fmt", "yuv420p", "-r", "24", "-i", "pipe:0",
                        "-vf", "scale=128:96:flags=neighbor", "-c:v", "libx264", "-crf", "0",
                        "-threads", "1", self.path], input=b"".join(images[:48] + images[24:]),
                       check=True, timeout=15)
        # The raw pieces and the original library item are no longer present.
        self.job = dict(id="series", mode="ref", status="done", segmented=True, references=[],
                        local_file=self.path.name, extend=dict(source_id="old", frames=48),
                        segments=[dict(frames=72, file="a.mp4"), dict(frames=48, file="b.mp4")],
                        postprocess=dict(srt="1\n00:00:03,000 --> 00:00:03,500\n第一段\n"))
        jobs._record_job(self.job)

    def request(self, endpoint, body=None, expected=200):
        self.conn.request("GET" if body is None else "POST", "/api/" + endpoint,
                          json.dumps(body) if body is not None else None)
        response = self.conn.getresponse()
        data = json.load(response)
        self.assertEqual(response.status, expected, data)
        self.assertEqual(data["ok"], expected == 200)
        return data

    def test_import_scan_trim_save_restore_and_export(self):
        opened = self.request("editing/storyboard", {"id": "series"})
        recipe, clip = opened["recipe"], opened["clip"]
        items = recipe["clips"]
        self.assertEqual(clip["frames"], 168)
        self.assertEqual([(c["start"], c["end"]) for c in items], [(0, 48), (48, 120), (120, 168)])
        for c in items:
            self.assertEqual((c["source"], c["id"], c["stamp"]), ("job", "series", clip["stamp"]))
        seams = self.request("editing/scan", {"clips": items})["seams"]
        self.assertEqual(seams, [dict(right=1, frames=24, can_trim=True), dict(right=2, frames=0, can_trim=False)])
        cut = seams[0]
        items[cut["right"]]["start"] += cut["frames"]
        self.assertEqual([s["frames"] for s in self.request("editing/scan", {"clips": items})["seams"]], [0, 0])

        saved = self.request("editing/draft/save", dict(project_id=None, revision=0, draft=recipe))
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["revision"], 1)
        restored = self.request("editing/draft/read", {"project_id": None})
        self.assertEqual((restored["draft"], restored["revision"]), (recipe, 1))

        submitted = self.request("editing/tasks", restored["draft"])["task"]
        self.assertNotIn("recipe", submitted)
        # Drop the original connection before checking the background result.
        self.conn.close()
        deadline = time.monotonic() + 20
        while True:
            task, = self.request("editing/tasks")["tasks"]
            self.assertEqual(task["id"], submitted["id"])
            if task["status"] not in ("queued", "running"):
                break
            self.assertLess(time.monotonic(), deadline, task)
            time.sleep(0.05)
        self.assertEqual((task["status"], task["percent"]), ("done", 100), task)
        result, original = self.request("jobs")["jobs"]
        self.assertEqual(original, self.job)
        self.assertEqual((result["id"], result["mode"], result["seconds"]), (task["job_id"], "edit", 6))
        self.assertEqual(result["edit_recipe"], recipe)
        self.assertEqual(result["postprocess"]["srt"], "1\n00:00:02,000 --> 00:00:02,500\n第一段\n")
        dest = config.OUTPUTS_DIR / result["local_file"]
        self.assertNotEqual(dest, self.path)
        self.assertEqual(media.validate_video_output(dest, 144, exact=True), 144)
        self.assertEqual(media.validate_video_output(self.path, 168, exact=True), 168)

    def test_first_generated_segment_checks_extension_tail_and_pauses_before_director(self):
        original = config.LIBRARY_DIR / "start.mp4"
        new = config.OUTPUTS_DIR / "first.mp4"
        for target, start, end in [(original, 0, 48), (new, 48, 120)]:
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", self.path,
                            "-vf", f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS",
                            "-c:v", "libx264", "-threads", "1", "-crf", "0", target], check=True, timeout=15)
        config.save_json(config.ASSETS_PATH, [dict(id="old", kind="video", file=original.name)])
        task = dict(self.job, segment_index=0, review_on_warning=True, auto_direct=True)
        parts = task["segments"]
        check = jobs._inspect_cut(task, parts, new)
        self.assertEqual((check["kind"], check["overlap_frames"]), ("overlap", 24))
        self.assertIn("延伸原片", check["warning"])
        parts[0]["continuity"] = check
        self.assertEqual(jobs._after_clip(task, parts)["status"], "review")

    def test_rejects_inconsistent_ranges_and_untrusted_sources(self):
        jobs._record_job(dict(self.job, id="other", segments=[dict(frames=70)]))
        self.request("editing/storyboard", {"id": "other"}, 400)
        self.request("editing/storyboard", {"id": "../series"}, 400)
        recipe = self.request("editing/storyboard", {"id": "series"})["recipe"]
        first, second, _ = recipe["clips"]
        self.request("editing/scan", {"clips": [first]}, 400)
        self.request("editing/scan", {"clips": [first, dict(second, end=169)]}, 400)
        self.request("editing/draft/read", {}, 400)
        self.request("editing/draft/save", dict(project_id=None, revision=0,
                                                 draft=dict(recipe, clips=[dict(first, path="other.mp4")])), 400)
        self.request("editing/tasks", dict(recipe, clips=[dict(first, stamp="0" * 64)]), 400)
        self.request("editing/tasks/unknown/retry", {}, 400)
        self.assertEqual(self.request("editing/tasks")["tasks"], [])
        self.assertIsNone(self.request("editing/draft/read", {"project_id": None})["draft"])
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.path])
