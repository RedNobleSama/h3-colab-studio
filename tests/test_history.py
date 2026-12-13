"""HTTP wire-size limits and consistency of the history projection."""
import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlencode

from h3_studio import config, history, jobs, server
from tests.studio_test_case import StudioTestCase


class TestPagedHistory(StudioTestCase):
    def setUp(self):
        super().setUp()
        http = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(http.server_close)
        th = threading.Thread(target=http.serve_forever, args=(.01,), daemon=True)
        th.start()
        self.addCleanup(th.join)
        self.addCleanup(http.shutdown)
        self.conn = HTTPConnection(*http.server_address, timeout=10)
        self.addCleanup(self.conn.close)

    def request(self, query="", token="", *, body=None, code=200):
        headers = {"If-None-Match": token} if token else {}
        if body is None:
            self.conn.request("GET", "/api/jobs/page?" + query, headers=headers)
        else:
            self.conn.request("POST", "/api/jobs/details", json.dumps(body), {"Content-Type": "application/json"})
        res = self.conn.getresponse()
        raw = res.read()
        self.assertEqual(res.status, code, raw[:200])
        return res.getheader("ETag"), len(raw), json.loads(raw) if raw else None

    @staticmethod
    def rows(count):
        return [dict(id="series_" + str(10001 + i), mode="ref", engine="enhanced", segmented=True,
                     status="done", seconds=30, worker_seconds=i, project_id="demo" if i % 2 else "other",
                     segments=[dict(prompt="剧情" + "x" * 1000, frames=240, seconds=10) for _ in range(3)])
                for i in range(count)]

    def test_payload_budget_live_deltas_immutable_disk_snapshot_and_idle(self):
        for count in (1000, 3000):
            rows = self.rows(count)
            config.save_json(config.JOBS_PATH, rows)
            tag, size, initial = self.request()
            self.assertLess(size, 200_000)
            self.assertEqual(initial["total"], count)
            self.assertEqual(len(initial["jobs"]), 50)
            self.assertNotIn("prompt", initial["jobs"][0]["segments"][0])
            self.assertNotIn("x" * 500, str(initial))
            with patch.object(jobs, "_read_jobs", side_effect=AssertionError("reread")):
                self.assertEqual(self.request(token=tag, code=304), (tag, 0, None))
            rows[-1] = dict(id="running", status="running", mode="image", steps=100)
            config.save_json(config.JOBS_PATH, rows)
            live = dict(started=100, steps=[[102, 2]])
            with patch.object(jobs.MONITOR, "snapshot", return_value=live), patch.object(jobs, "time") as clock:
                clock.time.return_value = 103
                before, _, delta = self.request(token=tag)
                self.assertTrue(delta["delta"])
                self.assertEqual(delta["order"][0], "running")
                self.assertNotIn(rows[49]["id"], delta["order"])
                live["steps"].append([107, 5])
                clock.time.return_value = 108
                current, size, update = self.request(token=before)
                self.assertLess(size, 32_000)
                self.assertEqual([j["id"] for j in update["jobs"]], ["running"])
                self.assertNotEqual(current, before)
                self.assertEqual(self.request(token=current, code=304), (current, 0, None))
                self.assertNotIn("progress", self.request(body={"ids":["running"]})[2]["jobs"][0])
                self.assertNotIn("progress", jobs._get_job("running"))

    def test_scope_stats_pagination_filter_and_stale_validator(self):
        rows = self.rows(105)
        rows[101].update(character_name="小岚")
        rows[100]["segments"][1].update(prompt="Only this Shot includes the bridge")
        config.save_json(config.JOBS_PATH, rows)
        tag, _, data = self.request("page=2&project=demo")
        self.assertEqual((data["page"], data["pages"], data["timed"], data["total"]), (2, 2, 52, 52))
        self.assertEqual(data["worker_seconds"], sum(range(1, 105, 2)))
        self.assertEqual([j["id"] for j in data["jobs"]], [rows[i]["id"] for i in (101, 103)])
        _, _, match = self.request(urlencode(dict(kind="video", q="小岚")), tag)
        self.assertNotIn("delta", match)
        self.assertEqual(match["jobs"][0]["id"], rows[101]["id"])
        found = self.request(urlencode(dict(q="SHOT includes")))[2]
        self.assertEqual([r["id"] for r in found["jobs"]], [rows[100]["id"]])
        self.assertNotIn("bridge", str(found))
        self.assertEqual(self.request("kind=active")[2]["jobs"], [])
        config.save_json(config.JOBS_PATH, rows[:3])
        _, _, short = self.request("page=2&project=demo", tag)
        self.assertEqual(short["page"], 1)
        self.assertNotIn("delta", short)
        self.assertNotIn("delta", self.request("page=1", '"expired"')[2])
        for query in ("limit=51", "page=0", "page=1&page=2", "kind=x", "project=../private", "x=1", "limit=-1"):
            self.request(query, code=400)

    def test_cross_page_batch_retakes_and_details_without_summary_mutation(self):
        rows = self.rows(56)
        rows[0].update(batch_id="candidates", mode="image", settings={"foo":"private"}, local_file="one.png")
        rows[51].update(batch_id="candidates", mode="image", local_file="two.png")
        rows[52].update(local_file="cut.mp4", edit_recipe={"clips":[{"source":"job"}]}, postprocess={"srt":"字幕"})
        rows[54].update(retake_only=True, retake_from=1, parent_id=rows[52]["id"], local_file="take.mp4")
        config.save_json(config.JOBS_PATH, rows)
        related = self.request(body={"ids":[rows[52]["id"]], "retakes":True})[2]["jobs"]
        self.assertEqual(related, [rows[52], rows[54]])
        batch = self.request(body={"batch":"candidates"})[2]["jobs"]
        self.assertEqual(len(batch), 2)
        self.assertNotIn("settings", batch[0])
        videos = self.request(body={"catalog":"videos"})[2]["jobs"]
        self.assertEqual([j["local_file"] for j in videos], ["cut.mp4", "take.mp4"])
        self.assertNotIn("segments", videos[0])
        short = self.request("page=2")[2]["jobs"][2]
        self.assertEqual(short["edit_count"], 1)
        self.assertIs(short["postprocess"]["srt"], True)
        self.assertNotIn("edit_recipe", short)
        for req in ({"ids":["../"]}, {"ids":["x"] * 17}, {"ids":[]}, {"batch":None}, {"ids":["x"], "retakes":"true"}):
            self.request(body=req, code=400)

    def test_bounded_validators_and_no_deltas_across_unrelated_scopes(self):
        config.save_json(config.JOBS_PATH, self.rows(2))
        old, _ = history.page("", None, False)
        for i in range(70):
            history.page(f"q=search{i}", None, False)
        self.assertLessEqual(len(history._validators), 64)
        _, updated = history.page("", old, True)
        self.assertNotIn("delta", updated)
