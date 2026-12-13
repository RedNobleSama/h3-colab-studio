"""Pre-deletion impact checks run on isolated project files without any decoders."""
import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from h3_studio import config, edit_drafts, edit_usage, projects, server
from tests.studio_test_case import StudioTestCase


class TestEditUsage(StudioTestCase):
    source = {"source": "job", "id": "film"}

    def project(self, name):
        return projects.save(dict(name=name, draft=dict(version=1, mode="text", prompt="私有内容")))["id"]

    def draft(self, *sources):
        clips = [dict(source=k, id="film", start=0, end=24, stamp="b" * 64, muted=True) for k in sources]
        return dict(title="草稿标题", canvas="original", fit="contain", subtitles=True, clips=clips)

    def save(self, pid, version, *sources):
        edit_drafts.save(dict(project_id=pid, revision=version, draft=self.draft(*sources)))

    def test_count_live_clips_old_versions_named_and_active_exports_in_separate_scopes(self):
        pid = self.project("短片")
        self.save(pid, 0, "job", "job")
        self.save(pid, 1, "job", "asset")
        self.save(pid, 2, "asset")
        edit_drafts.label(dict(project_id=pid, revision=3, target=1, previous="", label="命名内容"))
        self.save(None, 0, "job", "job")
        config.save_json(config.DATA_DIR / "edit_queue.json", [
            dict(status="running", recipe=self.draft("job", "job")),
            dict(status="queued", recipe=self.draft("job")),
            dict(status="queued", recipe=self.draft("asset")),
            dict(status="cancelled", recipe=self.draft("job")),
            dict(status="done"),
        ])
        with patch.object(config, "save_json", side_effect=AssertionError("read-only")):
            report = edit_usage.inspect(self.source)
            other = edit_usage.inspect(dict(source="asset", id="film"))
        self.assertEqual(report, dict(total=2, active_exports=2, incomplete=False, drafts=[
            dict(name="未关联项目的剪辑", current=2, history=0, named=0),
            dict(name="短片", current=0, history=2, named=1),
        ]))
        self.assertEqual(other, dict(total=1, active_exports=1, incomplete=False, drafts=[
            dict(name="短片", current=1, history=1, named=0),
        ]))

    def test_unreadable_scope_and_queue_do_not_discard_other_matches_or_expose_paths(self):
        for number in range(6):
            self.save(self.project(f"项目{number}"), 0, "job")
        for path in (edit_drafts._path(None), config.DATA_DIR / "edit_queue.json"):
            path.write_text("broken", encoding="utf-8")
        report = edit_usage.inspect(self.source)
        self.assertTrue(report["incomplete"])
        self.assertEqual(report["total"], 6)
        self.assertEqual([d["name"] for d in report["drafts"]], ["项目0", "项目1", "项目2", "项目3"])
        self.assertNotIn(str(self.data_dir), str(report))

    def test_skips_projects_without_timelines_and_invalid_requests(self):
        self.project("未剪辑")
        with patch.object(projects, "read", side_effect=AssertionError):
            self.assertEqual(edit_usage.inspect(self.source), dict(total=0, active_exports=0, incomplete=False, drafts=[]))
            for request in (None, [], {}, dict(self.source, id="../file"), dict(self.source, name="test"),
                            dict(self.source, source="local")):
                with self.subTest(request=request), self.assertRaises(ValueError):
                    edit_usage.inspect(request)

    def test_http_check_never_needs_an_exported_file(self):
        self.save(None, 0, "job")
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            client = HTTPConnection(*httpd.server_address, timeout=5)
            try:
                client.request("POST", "/api/editing/usage", json.dumps(self.source))
                response = client.getresponse()
                data = json.load(response)
                self.assertEqual(response.status, 200)
                self.assertTrue(data["ok"])
                self.assertEqual(data["total"], 1)
                self.assertEqual(data["drafts"][0]["current"], 1)
            finally:
                client.close()
                httpd.shutdown()
                thread.join()
