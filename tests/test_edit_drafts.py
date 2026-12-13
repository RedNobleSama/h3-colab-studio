"""Project-scoped edit drafts using disposable storage only."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from h3_studio import config, edit_drafts, media, projects, server
from tests.studio_test_case import StudioTestCase


class TestEditDrafts(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.project = projects.save(dict(name="剧场", draft=dict(version=1, mode="text", prompt="人物")))
        self.pid = self.project["id"]
        self.clip = dict(source="job", id="series_000", start=12, end=96, stamp="a" * 64, muted=False)
        self.draft = dict(title="开场", canvas="landscape_hd", fit="cover", subtitles=True,
                          clips=[self.clip, dict(self.clip, source="asset", muted=True)])

    def save(self, revision=0, **changes):
        return edit_drafts.save(dict(project_id=self.pid, revision=revision, draft=dict(self.draft, **changes)))

    def test_save_as_new_project_keeps_original_and_unassigned_drafts(self):
        self.save(title="旧稿")
        edit_drafts.save(dict(project_id=None, revision=0, draft=dict(self.draft, title="未关联")))
        body = dict(name="剪辑副本", draft=self.project["draft"], edit=self.draft)
        created = projects.save(body)
        self.assertNotEqual(created["id"], self.pid)
        self.assertNotIn("edit", projects.read(created["id"]))
        self.assertEqual(edit_drafts.read(created["id"]), {"revision": 1, "draft": self.draft})
        with self.assertRaisesRegex(ValueError, "新项目"):
            projects.save(dict(body, id=self.pid, revision=1))
        self.assertEqual(edit_drafts.read(self.pid)["draft"]["title"], "旧稿")
        self.assertEqual(edit_drafts.read(None)["draft"]["title"], "未关联")
        self.assertEqual(projects.read(self.pid), self.project)

    def test_save_as_rolls_back_new_project_if_edit_cannot_be_written(self):
        original = projects.summaries()
        body = dict(name="剪辑副本", draft=self.project["draft"], edit=self.draft)
        with self.assertRaises(ValueError):
            projects.save(dict(body, edit=dict(self.draft, clips=[dict(self.clip, start=-1)])))
        with patch.object(edit_drafts, "create_locked", side_effect=OSError("disk full")), self.assertRaises(OSError):
            projects.save(body)
        self.assertEqual(projects.summaries(), original)

    def test_save_unfinished_timeline_without_probing_and_separate_unassigned_scope(self):
        unassigned = dict(self.draft, title="", clips=[])
        with patch.object(media, "probe_media") as probe:
            self.assertEqual(edit_drafts.read(self.pid), {"revision": 0, "draft": None})
            local = edit_drafts.save(dict(project_id=None, revision=0, draft=unassigned))
            self.assertTrue(local["saved"])
            self.assertTrue(self.save()["saved"])
            self.assertEqual(edit_drafts.read(self.pid), {"revision": 1, "draft": self.draft})
            # Long untrimmed sources and unavailable media must not prevent a draft save.
            self.assertTrue(self.save(1, clips=[dict(self.clip, end=24 * 1000)])["saved"])
            probe.assert_not_called()
        self.assertEqual(projects.read(self.pid), self.project)
        self.assertEqual(edit_drafts.read(None)["draft"], unassigned)
        self.assertFalse(config.JOBS_PATH.exists())

    def test_concurrent_updates_retry_after_lost_response_and_clear(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda title: self.save(title=title), ("第一版", "第二版")))
        self.assertCountEqual([r["saved"] for r in replies], [True, False])
        self.assertEqual(replies[0]["draft"], replies[1]["draft"])
        retry = self.save(title=replies[0]["draft"]["title"])
        self.assertTrue(retry["saved"])
        self.assertEqual(retry["revision"], 1)
        self.assertTrue(self.save(1, clips=[])["saved"])
        self.assertFalse(self.save(1)["saved"])
        self.assertEqual(edit_drafts.read(self.pid)["draft"]["clips"], [])

    def test_reject_unknown_fields_paths_and_bad_types(self):
        good = dict(revision=0, project_id=self.pid, draft=self.draft)
        for bad in ({}, dict(good, revision=True), dict(good, revision=-1), dict(good, draft=None),
                    dict(good, project_id="../test"), dict(good, project_id="a" * 16), dict(good, token="secret")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                edit_drafts.save(bad)
        for field in (dict(title="x" * 81), dict(title="a\nb"), dict(canvas=[]), dict(fit="none"),
                      dict(clips=[self.clip] * 17), dict(subtitles=0), dict(url="https://example.invalid/")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.save(**field)
        for change in (dict(id="../outside.mp4"), dict(stamp="/file"), dict(source="file"), dict(start=False),
                       dict(end=True), dict(start=97), dict(end=2**53), dict(muted=1), dict(path="/tmp/video")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.save(clips=[dict(self.clip, **change)])
        self.assertIsNone(edit_drafts.read(self.pid)["draft"])

    def test_corruption_and_write_errors_preserve_existing_copy(self):
        self.save()
        path = edit_drafts._path(self.pid)
        with patch.object(config, "save_json", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.save(1, title="第二版")
        self.assertEqual(edit_drafts.read(self.pid)["draft"], self.draft)
        for broken in ("{", "null", '{"draft":null,"revision":1}', '{"revision":true}'):
            path.write_text(broken, encoding="utf-8")
            with self.assertRaises(ValueError):
                self.save(1)
            self.assertEqual(path.read_text(encoding="utf-8"), broken)
        path.unlink()
        path.symlink_to(projects._path(self.pid))
        with self.assertRaises(ValueError):
            self.save()
        self.assertEqual(projects.read(self.pid), self.project)

    def test_project_removal_rejects_late_writes_and_preserves_other_scopes(self):
        self.save()
        edit_drafts.save(dict(project_id=None, revision=0, draft=self.draft))
        with self.assertRaises(ValueError):
            projects.remove(self.pid, 0)
        self.assertEqual(edit_drafts.read(self.pid)["draft"], self.draft)
        projects.remove(self.pid, 1)
        self.assertFalse(edit_drafts._path(self.pid).exists())
        with self.assertRaises(ValueError):
            self.save(1)
        self.assertEqual(edit_drafts.read(None)["draft"], self.draft)

    def test_failed_draft_removal_keeps_project(self):
        self.save()
        with patch.object(edit_drafts, "remove", side_effect=OSError("read-only")), self.assertRaises(OSError):
            projects.remove(self.pid, 1)
        self.assertEqual(projects.read(self.pid), self.project)
        self.assertEqual(edit_drafts.read(self.pid)["draft"], self.draft)

    def test_http_read_save_conflict_and_invalid_scope(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            client = HTTPConnection(*httpd.server_address, timeout=5)

            def request(action, body, status=200):
                client.request("POST", "/api/editing/draft/" + action, json.dumps(body))
                response = client.getresponse()
                data = json.load(response)
                self.assertEqual(response.status, status, data)
                return data

            try:
                scope = dict(project_id=self.pid)
                self.assertIsNone(request("read", scope)["draft"])
                body = dict(scope, revision=0, draft=self.draft)
                self.assertTrue(request("save", body)["saved"])
                self.assertEqual(request("read", scope)["draft"], self.draft)
                conflict = request("save", dict(body, draft=dict(self.draft, title="其他版本")))
                self.assertFalse(conflict["saved"])
                self.assertEqual(conflict["revision"], 1)
                self.assertEqual(conflict["draft"], self.draft)
                request("read", {}, 400)
                request("save", dict(body, project_id=""), 400)
            finally:
                client.close()
                httpd.shutdown()
                thread.join()
