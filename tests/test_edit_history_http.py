"""Exercise local timeline history across requests, project deletion and portable backups."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import shutil
import threading
import unittest
import zipfile

from h3_studio import edit_drafts, editing, project_package, projects, server
from tests.studio_test_case import StudioTestCase
from tests.test_project_package import archive, create_project_video, record


class EditHistoryHTTPTests(StudioTestCase):
    def setUp(self):
        super().setUp()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        worker = threading.Thread(target=httpd.serve_forever, args=(.01,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(httpd.shutdown)
        self.conn = HTTPConnection(*httpd.server_address, timeout=5)
        self.addCleanup(self.conn.close)
        clip = dict(source="job", id="unavailable", stamp="a" * 64, start=12, end=39, muted=True)
        self.edit = dict(title="rough-cut", canvas="portrait", fit="cover", subtitles=False, clips=[clip])

    def post(self, action, data, status=200):
        self.conn.request("POST", "/api/editing/draft/" + action, json.dumps(data))
        response = self.conn.getresponse()
        result = json.load(response)
        self.assertEqual(response.status, status, result)
        self.assertEqual(result["ok"], status == 200)
        return result

    def test_restore_after_clear_keeps_both_revisions_and_rejects_stale_writes(self):
        scope = dict(project_id=None)
        empty = self.post("history", scope)
        self.assertEqual((empty["revision"], empty["versions"]), (0, []))
        self.post("save", dict(scope, revision=0, draft=self.edit))
        clear = dict(self.edit, clips=[], title="")
        self.post("save", dict(scope, revision=1, draft=clear))
        request = dict(scope, revision=2, target=1)
        change = dict(request, previous="", label="清空前")
        marked = self.post("label", change)
        self.assertEqual(marked["revision"], 2)
        self.assertEqual([v["label"] for v in marked["versions"]], ["", "清空前"])
        self.post("label", dict(change, label="另一标签"), 400)

        restored = self.post("restore", request)
        self.assertTrue(restored["saved"])
        self.assertEqual((restored["revision"], restored["draft"]), (3, self.edit))
        history = self.post("history", scope)
        versions = history["versions"]
        self.assertEqual([v["revision"] for v in versions], [3, 2, 1])
        self.assertEqual([v["draft"] for v in versions], [self.edit, clear, self.edit])
        self.assertEqual(versions[-1]["label"], "清空前")
        self.assertTrue(all(v["saved_at"] > 0 for v in versions))
        current = self.post("read", scope)
        self.assertNotIn("versions", current)
        self.assertEqual((current["revision"], current["draft"]), (3, self.edit))
        self.post("save", dict(scope, revision=3, draft=dict(self.edit, title="另一窗口")))
        conflict = self.post("restore", dict(scope, revision=3, target=2))
        self.assertFalse(conflict["saved"])
        self.assertEqual((conflict["revision"], conflict["draft"]["title"]), (4, "另一窗口"))
        self.assertEqual(self.post("history", scope)["revision"], 4)

    def test_project_deletion_clears_only_that_projects_versions(self):
        first, second = (projects.save(record())["id"] for _ in range(2))
        for pid, name in ((first, "项目甲"), (second, "项目乙"), (None, "未关联")):
            scope = dict(project_id=pid)
            self.post("save", dict(scope, revision=0, draft=dict(self.edit, title=name)))
            self.post("label", dict(scope, revision=1, target=1, label=name, previous=""))
            self.post("save", dict(scope, revision=1, draft=dict(self.edit, clips=[])))
        self.conn.request("DELETE", "/api/projects/" + first + "?revision=1")
        reply = self.conn.getresponse()
        self.assertTrue(json.load(reply)["ok"])
        self.assertFalse(edit_drafts._path(first).exists())
        self.post("history", dict(project_id=first), 400)
        self.post("restore", dict(project_id=first, revision=2, target=1), 400)
        for pid, name in ((second, "项目乙"), (None, "未关联")):
            versions = self.post("history", dict(project_id=pid))["versions"]
            self.assertEqual([v["label"] for v in versions], ["", name])
            self.assertEqual(versions[-1]["draft"]["title"], name)

    def test_invalid_history_requests_cannot_replace_local_drafts(self):
        scope = dict(project_id=None)
        self.post("save", dict(scope, revision=0, draft=self.edit))
        before = self.post("history", scope)
        target = dict(scope, revision=1, target=1)
        for action, body in (
            ("history", {}), ("history", dict(project_id="../projects")),
            ("label", dict(target, label="缺少原标签")), ("label", dict(target, previous="", label="跨\n行")),
            ("restore", dict(target, target=False)), ("restore", dict(target, target=99)),
            ("restore", dict(target, draft=dict(self.edit, title="客户端内容"))),
        ):
            with self.subTest(action=action, body=body):
                self.post(action, body, 400)
        self.assertEqual(self.post("history", scope), before)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_zip_excludes_older_missing_sources_and_labels_and_starts_new_history(self):
        body, video, _ = create_project_video()
        scope = dict(project_id=body["project_id"])
        self.post("save", dict(scope, revision=0, draft=self.edit))
        self.post("label", dict(scope, revision=1, target=1, previous="", label="private-old"))
        ref = dict(source="job", id=video["id"])
        clip = dict(ref, stamp=editing.prepare(ref)["stamp"], start=5, end=21, muted=False)
        final = dict(self.edit, title="交付版", clips=[clip])
        self.post("save", dict(scope, revision=1, draft=final))
        self.post("label", dict(scope, revision=2, target=2, previous="", label="private-current"))
        saved = archive(dict(body, video_ids=[], include_edit=True))
        with zipfile.ZipFile(saved) as bundle:
            self.assertEqual(len(bundle.namelist()), 2)
            manifest = bundle.read("manifest.json").decode()
            for text in ("private-old", "private-current", "rough-cut", "unavailable"):
                self.assertNotIn(text, manifest)
            self.assertEqual(json.loads(manifest)["edit"]["title"], final["title"])
        new = project_package.restore(saved)
        fresh = self.post("history", dict(project_id=new["id"]))
        self.assertEqual(fresh["revision"], 1)
        [version] = fresh["versions"]
        self.assertEqual((version["revision"], version["label"]), (1, ""))
        [restored] = version["draft"]["clips"]
        self.assertNotEqual(restored["id"], clip["id"])
        self.assertEqual((restored["start"], restored["end"]), (5, 21))
        self.assertEqual([v["label"] for v in self.post("history", scope)["versions"]],
                         ["private-current", "private-old"])
