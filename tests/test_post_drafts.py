"""Durable, source-scoped post-production drafts with no real user data."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from h3_studio import config, jobs, media, post_drafts, postprocess as post, server
from tests.studio_test_case import StudioTestCase


class TestPostDrafts(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.job = dict(id="film", mode="ref", status="done", local_file="source.mp4",
                        prompt="「开场」", colab_url="https://private.invalid", colab_token="secret")
        self.other = dict(self.job, id="film2", local_file="second.mp4")
        for item in (self.job, self.other):
            (config.OUTPUTS_DIR / item["local_file"]).touch()
        config.save_json(config.JOBS_PATH, [self.job, self.other])
        self.audio = dict(id="sound", kind="audio", name="对白", file="sound.wav")
        (config.LIBRARY_DIR / self.audio["file"]).touch()
        config.save_json(config.ASSETS_PATH, [self.audio])
        self.settings = dict(canvas="portrait_hd", fit="cover", sharpen=True, burn=True, interpolate=True,
                             music_id="sound", voice_id="sound", original_volume=0, voice_volume=200,
                             music_volume=22, srt="  1\n00:00:00,0\n草稿\n\n")
        probe = patch.object(media, "probe_media", return_value=dict(width=640, height=360, duration=2, has_audio=True))
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def save(self, revision=0, **overrides):
        return post.update_draft("film", {"revision": revision, "draft": dict(self.settings, **overrides)})

    def test_preserve_unfinished_subtitles_and_all_options_without_touching_job_history(self):
        before = config.JOBS_PATH.read_bytes()
        self.assertEqual(self.save(), {"saved": True, "revision": 1})
        self.probe.assert_not_called()
        self.assertEqual(config.JOBS_PATH.read_bytes(), before)
        raw = post_drafts._path("film").read_text(encoding="utf-8")
        for private in ("secret", "private.invalid", "source.mp4", "sound.wav", str(config.DATA_DIR)):
            self.assertNotIn(private, raw)
        prepared = post.prepare("film", {})
        self.assertEqual(prepared["draft"], self.settings)
        self.assertEqual(prepared["draft_revision"], 1)
        self.assertIn("开场", prepared["srt"])
        self.assertIsNone(post.prepare("film2", {})["draft"])
        self.assertNotIn("draft", post.prepare("film", {"source": "lines", "text": "新台词"}))
        with self.assertRaisesRegex(ValueError, "字幕"):
            post.export_video("film", self.settings)
        self.assertEqual(post_drafts.read("film")["draft"], self.settings)

    def test_concurrent_writers_lost_reply_and_clear_do_not_allow_stale_overwrite(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda text: self.save(srt=text), ("第一版", "第二版")))
        self.assertCountEqual([r["saved"] for r in results], [True, False])
        winner = post_drafts.read("film")["draft"]["srt"]
        self.assertEqual(self.save(srt=winner), {"saved": True, "revision": 1})
        self.assertFalse(post.update_draft("film", {"revision": 0, "draft": None})["saved"])
        self.assertEqual(post.update_draft("film", {"revision": 1, "draft": None}), {"saved": True, "revision": 2})
        self.assertFalse(self.save(0)["saved"])
        self.assertFalse(self.save(1)["saved"])
        self.assertNotIn(winner, post_drafts._path("film").read_text(encoding="utf-8"))
        self.assertIsNone(post_drafts.read("film")["draft"])
        self.assertEqual(self.save(2, srt="")["revision"], 3)

    def test_missing_track_keeps_draft_editable_until_replaced(self):
        self.save()
        (config.LIBRARY_DIR / self.audio["file"]).unlink()
        response = post.prepare("film", {})
        self.assertEqual(response["audio"], [])
        self.assertEqual(response["draft"]["music_id"], "sound")
        self.assertTrue(self.save(1, srt="改过的台词")["saved"])
        self.assertTrue(self.save(2, music_id="", voice_id="")["saved"])
        with self.assertRaisesRegex(ValueError, "配乐"):
            self.save(3)

    def test_reject_unsupported_drafts_and_deleted_or_unavailable_sources(self):
        for revision in (None, True, -1, 1.1):
            with self.assertRaises(ValueError):
                self.save(revision)
        for bad in ({"url": "secret"}, {"voice_id": "https://private.invalid"}, {"music_id": "/path/example.wav"},
                    {"srt": "x" * 100001}, {"srt": "x\x00"}, {"burn": 1}, {"fit": "unknown"},
                    {"canvas": "free"}, {"original_volume": False}, {"voice_volume": 203}):
            with self.subTest(bad=list(bad)), self.assertRaises(ValueError):
                self.save(**bad)
        for bad in ({}, {"revision": 0}, {"revision": 0, "draft": {}},
                    {"revision": 0, "draft": self.settings, "token": "x"}):
            with self.assertRaises(ValueError):
                post.update_draft("film", bad)
        for options in (dict(status="running"), dict(mode="image"), dict(mode="training"),
                        dict(local_file="../outside.mp4"), dict(local_file="absent.mp4")):
            config.save_json(config.JOBS_PATH, [dict(self.job, **options)])
            with self.assertRaises(ValueError):
                self.save()
        self.assertFalse(post_drafts._path("film").exists())
        self.assertEqual(post_drafts._path("../../outside").parent, config.DATA_DIR / "post_drafts")

    def test_failed_write_keeps_last_version_and_job_removal_cleans_only_own_draft(self):
        self.save()
        post.update_draft("film2", {"revision": 0, "draft": self.settings})
        with patch.object(config, "save_json", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.save(1, srt="尚未保存")
        self.assertEqual(post_drafts.read("film"), {"revision": 1, "draft": self.settings})
        jobs.delete_job("film")
        with self.assertRaises(ValueError):
            self.save(1)
        self.assertFalse(post_drafts._path("film").exists())
        self.assertEqual(post_drafts.read("film2")["draft"], self.settings)

    def test_http_prepare_save_conflict_and_discard(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            conn = HTTPConnection(*httpd.server_address, timeout=5)

            def request(action, payload, code=200):
                conn.request("POST", "/api/jobs/film/post/" + action, json.dumps(payload))
                res = conn.getresponse()
                response = json.load(res)
                self.assertEqual(res.status, code, response)
                return response

            try:
                self.assertEqual(request("prepare", {})["draft_revision"], 0)
                self.assertEqual(request("draft", {"revision": 0, "draft": self.settings})["revision"], 1)
                self.assertEqual(request("prepare", {})["draft"], self.settings)
                self.assertFalse(request("draft", {"revision": 0, "draft": None})["saved"])
                request("draft", {"draft": None}, 400)
                self.assertTrue(request("draft", {"revision": 1, "draft": None})["saved"])
                self.assertIsNone(request("prepare", {})["draft"])
            finally:
                conn.close()
                httpd.shutdown()
                thread.join()
