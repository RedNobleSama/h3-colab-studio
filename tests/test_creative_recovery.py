"""Local draft recovery, conflict handling and HTTP round trips."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import threading
from unittest.mock import patch

from h3_studio import config, jobs, projects, recovery, server
from tests.studio_test_case import StudioTestCase


class TestCreativeDrafts(StudioTestCase):
    def entry(self, prompt="第一段", **options):
        body = dict(id="f" * 32, revision=0, name="", project_id=None, project_revision=None,
                    draft=dict(version=1, mode="text", media=dict(video=dict(prompt=prompt, tray=[]))))
        return {**body, **options}

    def test_retry_and_fork_do_not_overwrite_project(self):
        project = projects.save(dict(name="短片", draft=self.entry()["draft"]))
        extra = dict(project_id=project["id"], project_revision=1)
        first = recovery.save(self.entry(**extra))
        self.assertEqual(recovery.save(self.entry(**extra)), first)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda text: recovery.save(self.entry(text, revision=1, **extra)), ("大海", "山间")))
        self.assertCountEqual([row["forked"] for row in results], [False, True])
        self.assertEqual({row["name"] for row in recovery.summaries()}, {"大海", "山间"})
        with self.assertRaises(ValueError):
            recovery.discard(first["id"], 1)
        self.assertEqual(projects.read(project["id"]), project)
        self.assertNotIn("draft", recovery.summaries()[0])

    def test_no_settings_tokens_or_malformed_keys(self):
        for field in ("colab_url", "api_key", "director_consent", "password", "__proto__"):
            body = self.entry()
            body["draft"]["values"] = {field: "secret"}
            with self.assertRaises(ValueError):
                recovery.save(body)
        for options in (dict(revision=False), dict(id="../config"), dict(project_id="wrong"),
                        dict(project_revision=3), dict(name=None), dict(draft="x"), dict(unknown="")):
            with self.assertRaises(ValueError):
                recovery.save(self.entry(**options))
        self.assertFalse(recovery.summaries())

    def test_retention_partial_failure_and_corrupt_file(self):
        with patch.object(recovery, "LIMIT", 2):
            for i in range(4):
                recovery.save(self.entry(str(i), id=str(i)*32))
        self.assertEqual(len(recovery.summaries()), 2)
        before = recovery.read("3"*32)
        with patch.object(config, "save_json", side_effect=OSError("disk full")), self.assertRaises(OSError):
            recovery.save(self.entry("修改", revision=1, id="3"*32))
        self.assertEqual(recovery.read("3"*32), before)
        recovery._path("1"*32).write_text("{", encoding="utf-8")
        self.assertEqual(len(recovery.summaries()), 2)
        with self.assertRaises(ValueError):
            recovery.save(self.entry(id="1"*32))

    def test_http_recover_without_submitting(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            conn = HTTPConnection(*httpd.server_address, timeout=4)

            def request(method, suffix="", body=None, expected=200):
                conn.request(method, "/api/creative-drafts" + suffix, json.dumps(body) if body else None)
                result = conn.getresponse()
                payload = json.load(result)
                self.assertEqual(result.status, expected, payload)
                return payload

            try:
                item = self.entry()
                request("POST", body=item)
                self.assertEqual(request("GET")["drafts"][0]["revision"], 1)
                path = "/" + item["id"]
                self.assertEqual(request("GET", path)["record"]["draft"], item["draft"])
                request("DELETE", path + "?revision=0", expected=400)
                request("DELETE", path + "?revision=1")
                request("GET", path, expected=400)
                self.assertEqual(request("GET")["drafts"], [])
                self.assertFalse(jobs.list_jobs())
            finally:
                conn.close()
                httpd.shutdown()
                thread.join()
