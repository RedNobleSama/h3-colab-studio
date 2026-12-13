"""Exercise local edits through the HTTP API, post-production and portable projects."""
import array
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import shutil
import subprocess
import threading
import unittest
import zipfile

from h3_studio import config, jobs, media, project_package, server
from tests.studio_test_case import StudioTestCase
from tests.test_project_package import archive, create_project_video


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestEditingFlow(StudioTestCase):
    def setUp(self):
        super().setUp()
        # The job has both exported subtitles and a separate, unfinished post draft.
        self.project, self.original, _ = create_project_video()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        self.conn = HTTPConnection(*httpd.server_address, timeout=30)
        self.addCleanup(self.conn.close)

    def request(self, path, body=None, expected=200):
        self.conn.request("GET" if body is None else "POST", "/api/" + path,
                          json.dumps(body) if body is not None else None)
        response = self.conn.getresponse()
        data = json.load(response)
        self.assertEqual(response.status, expected, data)
        self.assertEqual(data["ok"], expected == 200)
        return data

    def clip(self, source, item_id, start, end):
        ref = dict(source=source, id=item_id)
        prepared = self.request("editing/prepare", ref)["clip"]
        self.assertEqual((prepared["source"], prepared["id"]), (source, item_id))
        self.assertEqual(prepared["frames"], 24)
        self.assertTrue(prepared["stamp"])
        self.assertNotIn("path", prepared)
        return dict(ref, stamp=prepared["stamp"], start=start, end=end, muted=False)

    def test_mix_asset_with_job_then_post_and_transfer_without_source_files(self):
        path = self.data_dir / "private-asset.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "color=red:s=128x96:r=24:d=1", "-f", "lavfi", "-i", "sine=f=440:d=1",
                        "-c:v", "libx264", "-threads", "1", "-c:a", "aac", path], check=True, timeout=20)
        asset = jobs.add_asset_file(path)
        sources = self.request("editing/sources")["sources"]
        self.assertEqual({(s["source"], s["id"]) for s in sources},
                         {("job", self.original["id"]), ("asset", asset["id"])})
        self.assertTrue(all(s["url"] and s["title"] for s in sources))
        opening = self.clip("asset", asset["id"], 0, 12)
        middle = self.clip("job", self.original["id"], 6, 24)
        timeline = [dict(opening, muted=True), middle, dict(opening, start=12, end=24)]
        job = self.request("editing/export", dict(clips=timeline, title="混剪片段",
                                                  project_id=self.project["project_id"]))["job"]
        self.assertEqual((job["mode"], job["status"], job["edit_title"]), ("edit", "done", "混剪片段"))
        self.assertEqual(job["project_id"], self.project["project_id"])
        self.assertTrue(job["edit_recipe"])
        self.assertNotIn(str(self.data_dir), json.dumps(job))
        self.assertNotIn("worker_seconds", job)
        self.assertEqual(jobs._get_job(job["id"]), job)
        srt = "1\n00:00:00,500 --> 00:00:01,000\n成片字幕\n"
        self.assertEqual(job["postprocess"], {"srt": srt, "burn": False})
        output = config.OUTPUTS_DIR / job["local_file"]
        self.assertAlmostEqual(media.probe_media(output, "video")["duration"], 1.75, places=2)
        pcm = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", output, "-vn",
                                       "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], timeout=20)
        samples = array.array("h", pcm)
        self.assertLess(max(map(abs, samples[400:9600])), 50)
        self.assertGreater(max(map(abs, samples[10400:13600])), 500)

        # Removing the source records cannot break post-production or package export.
        jobs.delete_asset(asset["id"])
        jobs.delete_job(self.original["id"])
        post = f"jobs/{job['id']}/post/"
        info = self.request(post + "prepare", {})
        self.assertEqual((info["source"], info["srt"], info["draft"]), ("saved", srt, None))
        processed = self.request(post + "export", {"srt": info["srt"], "sharpen": True})["job"]
        self.assertEqual(processed["source_job_id"], job["id"])
        self.assertEqual(processed["project_id"], job["project_id"])
        self.assertEqual(processed["postprocess"]["srt"], srt)

        saved = archive(dict(self.project, video_ids=[job["id"]]))
        with zipfile.ZipFile(saved) as package:
            self.assertEqual(len(package.namelist()), 2)
            manifest = package.read("manifest.json").decode()
            for private in ("private-", "secret.invalid", "edit_recipe", "local_file", "编辑中",
                            str(self.data_dir), asset["id"], job["id"], opening["stamp"], middle["stamp"]):
                self.assertNotIn(private, manifest)
            self.assertEqual(json.loads(manifest)["videos"][0]["video"]["srt"], srt)
        imported = project_package.restore(saved)
        restored, = [j for j in jobs.list_jobs() if j["project_id"] == imported["id"]]
        self.assertNotIn("edit_recipe", restored)
        self.assertEqual(self.request(f"jobs/{restored['id']}/post/prepare", {})["srt"], srt)

    def test_invalid_requests_do_not_publish_jobs_or_files(self):
        before = list(config.OUTPUTS_DIR.iterdir())
        self.request("editing/prepare", {"source": "job", "id": "../private-filename.mp4"}, 400)
        clip = self.clip("job", self.original["id"], 0, 24)
        for change in (dict(stamp="stale"), dict(start=True), dict(end=25), dict(muted=1),
                       dict(start=24), dict(path=str(before[0]))):
            with self.subTest(change=change):
                self.request("editing/export", {"clips": [dict(clip, **change)]}, 400)
        self.request("editing/export", {"clips": []}, 400)
        self.request("editing/export", {"clips": [clip], "subtitles": "false"}, 400)
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), before)
        self.assertEqual(jobs.list_jobs(), [self.original])
