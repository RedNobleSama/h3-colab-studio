"""Offline HTTP and background polling checks for the jobs list."""
import json
import os
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from h3_studio import config, jobs, server
from tests.studio_test_case import StudioTestCase


class TestJobUpdates(StudioTestCase):
    def setUp(self):
        super().setUp()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        self.conn = HTTPConnection(*httpd.server_address, timeout=3)
        self.addCleanup(self.conn.close)

    def get_jobs(self, previous="", expected=200):
        headers = {"If-None-Match": previous} if previous else {}
        self.conn.request("GET", "/api/jobs", headers=headers)
        response = self.conn.getresponse()
        raw = response.read()
        self.assertEqual(response.status, expected, raw[:200])
        tag = response.getheader("ETag")
        self.assertTrue(tag)
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        if expected == 304:
            self.assertEqual(raw, b"")
            return tag, None
        body = json.loads(raw)
        self.assertEqual(set(body), {"ok", "jobs", "ws_connected"})
        self.assertTrue(body["ok"])
        return tag, body

    def test_idle_polls_skip_history_and_manual_refresh_still_returns_the_list(self):
        config.save_json(config.JOBS_PATH, [{"id": "a", "status": "done"}])
        tag, data = self.get_jobs()
        jobs.refresh_jobs(background=True)
        with patch.object(jobs, "load_json", side_effect=AssertionError("redundant disk read")) as read:
            self.assertEqual(self.get_jobs(tag, 304), (tag, None))
            self.assertEqual(self.get_jobs('"old", W/' + tag, 304), (tag, None))
            jobs.refresh_jobs(background=True)
            read.assert_not_called()
        self.assertEqual(self.get_jobs(), (tag, data))
        self.assertEqual(self.get_jobs('"stale"'), (tag, data))
        self.get_jobs("*", 304)

    def test_detect_atomic_replacement_even_with_same_mtime_and_length(self):
        empty, body = self.get_jobs()
        self.assertFalse(body["jobs"])
        config.save_json(config.JOBS_PATH, [{"id": "a", "status": "done"}])
        tag, _ = self.get_jobs(empty)
        mtime = config.JOBS_PATH.stat().st_mtime_ns
        config.save_json(config.JOBS_PATH, [{"id": "b", "status": "done"}])
        os.utime(config.JOBS_PATH, ns=(mtime, mtime))
        new_tag, body = self.get_jobs(tag)
        self.assertEqual(body["jobs"][0]["id"], "b")
        self.assertNotEqual(tag, new_tag)
        config.JOBS_PATH.unlink()
        self.assertEqual(self.get_jobs(new_tag)[0], empty)

    def test_websocket_connection_and_live_progress_can_change_without_job_writes(self):
        with patch.object(jobs.MONITOR, "connected", False):
            disconnected, _ = self.get_jobs()
            jobs.MONITOR.connected = True
            connected, body = self.get_jobs(disconnected)
            self.assertTrue(body["ws_connected"])
            self.assertNotEqual(disconnected, connected)
            config.save_json(config.JOBS_PATH, [{"id": "a", "status": "running", "mode": "image", "steps": 10}])
            snapshot = {"started": 100, "steps": [[102, 2]]}
            with patch.object(jobs.MONITOR, "snapshot", return_value=snapshot), patch.object(jobs, "time") as clock:
                clock.time.return_value = 103
                tag, before = self.get_jobs(connected)
                self.get_jobs(tag, 304)
                clock.time.return_value = 109
                later, after = self.get_jobs(tag)
                self.assertNotEqual(before["jobs"][0]["progress"], after["jobs"][0]["progress"])
                snapshot["steps"].append([109, 5])
                _, body = self.get_jobs(later)
                self.assertEqual(body["jobs"][0]["progress"]["step"], 5)

    def test_background_poll_wakes_for_new_work_and_keeps_polling_until_idle(self):
        jobs.refresh_jobs(background=True)
        config.save_json(config.JOBS_PATH, [{"id": "a", "status": "downloading"}])
        with patch.object(jobs, "_start_transfer") as start:
            jobs.refresh_jobs(background=True)
            jobs.refresh_jobs(background=True)
            self.assertEqual(start.call_count, 2)
            config.save_json(config.JOBS_PATH, [{"id": "a", "status": "done"}])
            jobs.refresh_jobs(background=True)
            self.assertEqual(start.call_count, 2)
