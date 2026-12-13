"""Local project storage, job attribution, worker timings and independent video queues."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from PIL import Image

from h3_studio import batch, config, jobs, media, projects, server, workflows
from h3_studio.comfy_client import COMFY, ComfyError
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import SUCCESS
from tests.test_sd_workflow import local_worker


def draft(**params):
    return {"name": "  花店  ", "draft": {"version": 1, "mode": "ref", "prompt": "走进花店", **params}}


class TestProjects(StudioTestCase):
    def test_concurrent_edits_reject_stale_revision(self):
        first = projects.save(draft())

        def save_copy(name):
            try:
                return projects.save(dict(first, name=name))
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            saved = [p for p in pool.map(save_copy, ["morning", "evening"]) if p]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["revision"], 2)
        with self.assertRaises(ValueError):
            projects.remove(first["id"], 1)
        self.assertEqual(projects.read(first["id"]), saved[0])

    def test_rejects_invalid_names_drafts_sensitive_nested_fields_and_unsafe_ids(self):
        cases = [dict(draft(), name=name) for name in ("", "a\nb", "a" * 81, None)]
        cases += [draft(mode="unsupported"), draft(version=2), draft(version=True), draft(version=1.0),
                  draft(seed=float("inf")),
                  draft(prompt="字" * 700_000)]
        for key in ("colab_url", "workerToken", "api_key", "Secret", "password", "__proto__", "constructor"):
            cases.append(draft(segments=[{"settings": {key: "test-only-value"}}]))
        for i, body in enumerate(cases):
            with self.subTest(case=i), self.assertRaises(ValueError):
                projects.save(body)
        for project_id in ("../config", "f" * 17, "g" * 16, False, "a" * 16):
            with self.subTest(project_id=project_id), self.assertRaises(ValueError):
                projects.read(project_id)
        self.assertEqual(projects.summaries(), [])

    def test_usage_counts_only_complete_worker_intervals(self):
        job = {"worker_seconds": 1.25, "worker_runs": 2}
        start = ["execution_start", {"timestamp": 1000}]
        for event in ("execution_success", "execution_error", "execution_interrupted"):
            messages = [start, ["execution_cached", {"timestamp": 1500}], [event, {"timestamp": 2234}]]
            self.assertEqual(projects.usage(job, {"messages": messages}), {"worker_seconds": 2.484, "worker_runs": 3})
        for incomplete in ([], [start], [["execution_success", {"timestamp": 2000}]],
                           [start, ["execution_success", {"timestamp": 999}]],
                           [None, [], [1, False], start, ["execution_success", {"timestamp": float("nan")}]]):
            self.assertEqual(projects.usage(job, {"messages": incomplete}), {})


class TestProjectAPI(StudioTestCase):
    def serve(self, httpd):
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        return httpd

    def setUp(self):
        super().setUp()
        self.worker = self.serve(local_worker())
        self.url = f"http://127.0.0.1:{self.worker.server_port}"
        self.api = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler))
        self.batch = dict(mode="text", prompts=[" sunrise ", "noon", "sunset"], colab_url=self.url, seed=17)

    def request(self, path, body=None, *, method="POST", expected=200):
        conn = HTTPConnection(*self.api.server_address, timeout=4)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None)
            response = conn.getresponse()
            data = json.load(response)
            self.assertEqual(response.status, expected, data)
            self.assertEqual(data["ok"], expected == 200, data)
            return data
        finally:
            conn.close()

    def test_crud_conflicts_and_sensitive_fields_over_http(self):
        path = "/api/projects"
        self.request(path, [], expected=400)
        self.request("/api/generate/videos", [], expected=400)
        self.request(path, draft(nested={"colabToken": "never-store-this"}), expected=400)
        item = self.request(path, draft())["project"]
        self.assertEqual((item["name"], item["revision"]), ("花店", 1))
        resource = path + "/" + item["id"]
        for revision in (True, 1.0, "1", None):
            self.request(path, dict(item, revision=revision), expected=400)
            with self.assertRaises(ValueError):
                projects.remove(item["id"], revision)
        nested = path + "/extra/" + item["id"]
        self.request(nested, method="GET", expected=400)
        self.request(nested + "?revision=1", method="DELETE", expected=400)
        self.assertEqual(self.request(resource, method="GET")["project"], item)
        edited = self.request(path, dict(item, name="书店"))["project"]
        self.request(path, item, expected=400)
        self.request(resource + "?revision=1", method="DELETE", expected=400)
        self.assertEqual(self.request(path, method="GET")["projects"],
                         [{k: edited[k] for k in ("id", "name", "revision", "updated")}])
        self.request(resource + "?revision=2", method="DELETE")
        self.request(resource, method="GET", expected=400)
        self.assertFalse(self.request(path, method="GET")["projects"])

    def test_jobs_record_project_without_copying_draft_and_survive_project_removal(self):
        item = projects.save(draft(extra="private-project-note"))
        common = dict(project_id=item["id"], colab_url=self.url, prompt="test")
        image = jobs.submit_image_job(dict(common, engine="sdxl"))
        video = jobs.submit_video_job(dict(common, mode="text"))
        with patch.object(media, "ffprobe_exe"), patch.object(media, "ffmpeg_exe"):
            series = jobs.submit_video_job(dict(common, mode="text", segmented=True, seconds=16))
        for job in (image, video, series):
            self.assertEqual((job["project_id"], job["project_name"]), (item["id"], item["name"]))
            self.assertNotIn("private-project-note", json.dumps(job))
        projects.remove(item["id"], item["revision"])
        with self.assertRaises(ValueError):
            jobs.submit_video_job(dict(common, mode="text"))
        self.assertEqual(len(self.worker.prompts), 3)
        self.assertEqual(len(jobs.list_jobs()), 3)

    def test_worker_success_counted_exactly_once_after_download(self):
        job = jobs.submit_video_job(dict(mode="text", colab_url=self.url, prompt="walk"))
        history = dict(SUCCESS, status={"messages": [
            ["execution_start", {"timestamp": 15000}], ["execution_success", {"timestamp": 21890}]]})
        with patch.object(media, "validate_video_output", return_value=240), patch.object(
            COMFY, "get_history", return_value=history
        ), patch.object(
            COMFY, "download_view", side_effect=lambda url, info, dest: dest.write_bytes(b"clip")
        ):
            jobs.refresh_jobs(job["id"])
            deadline = time.monotonic() + 4
            while job["id"] in jobs._TRANSFERRING and time.monotonic() < deadline:
                time.sleep(.01)
            finished = jobs.refresh_jobs(job["id"])[0]
        self.assertEqual((finished["status"], finished["worker_runs"], finished["worker_seconds"]), ("done", 1, 6.89))

    def test_video_batch_sends_individual_ordered_graphs_with_one_cast_and_project(self):
        item = projects.save(draft())
        path = self.data_dir / "person.png"
        Image.new("RGB", (32, 32), "red").save(path)
        character = jobs.add_asset_file(path)
        req = dict(self.batch, mode="ref", character_id=character["id"], project_id=item["id"])
        body = self.request("/api/generate/videos", req)
        entries = body["jobs"]
        self.assertEqual(body["job"], entries[0])
        self.assertEqual([j["id"] for j in entries], list(self.worker.prompts))
        self.assertEqual(len(entries), 3)
        for i, job in enumerate(entries):
            self.assertEqual(job["video_batch_id"], entries[0]["video_batch_id"])
            self.assertEqual((job["video_index"], job["video_count"]), (i + 1, 3))
            self.assertEqual((job["project_id"], job["character_id"]), (item["id"], character["id"]))
            self.assertEqual((job["seed"], job["colab_url"]), (17 + i, self.url))
            graph = self.worker.prompts[job["id"]]["prompt"]
            self.assertEqual(graph[workflows.N_SAMPLER]["inputs"]["seed"], 17 + i)
            self.assertIn(req["prompts"][i].strip(), graph[workflows.N_COND]["inputs"]["prompt"])
            self.assertEqual(graph["ri0"]["inputs"]["image"], "inputs/source1.png")
        self.assertEqual(len(self.worker.uploads), 1)
        self.assertEqual(config.load_json(config.JOBS_PATH, []), entries[::-1])

    def test_invalid_video_batches_fail_before_first_submission(self):
        for params in (dict(prompts=["one"]), dict(prompts=["a"] * 9), dict(prompts=["x", " "]),
                       dict(prompts=["x", 123]), dict(mode="frames"), dict(mode="image"), dict(review=True),
                       dict(segmented=True), dict(segment_prompts=[]), dict(final_prompt="overrides"),
                       dict(colab_url=""), dict(mode="ref", prompts=["first", "@图片2"])):
            with self.subTest(params=params), self.assertRaises(ValueError):
                batch.submit_videos(dict(self.batch, **params))
        self.assertFalse(self.worker.prompts or self.worker.uploads or jobs.list_jobs())

    def test_locate_requires_existing_job_and_returns_a_reconnected_record(self):
        old = jobs.submit_video_job(dict(mode="text", colab_url=self.url, prompt="walk"))
        jobs._transition(old, sync_error="offline")
        path = f"/api/jobs/{old['id']}/locate"
        self.request(path, {"colab_url": ""}, expected=400)
        self.request(path, {"colab_url": None}, expected=400)
        found = self.request(path, {"colab_url": self.url})["job"]
        self.assertEqual(found["id"], old["id"])
        self.assertNotIn("sync_error", found)
        self.request(path, {}, expected=400)
        self.assertEqual(len(self.worker.prompts), 1)

    def test_failure_preserves_confirmed_only_and_never_replays_uncertain_video(self):
        with patch.object(COMFY, "queue_prompt", side_effect=ComfyError("offline")):
            self.request("/api/generate/videos", self.batch, expected=502)
        waiting, = jobs.list_jobs()
        self.assertEqual(waiting["status"], "unconfirmed")
        jobs.delete_job(waiting["id"], forget=True)
        queue = COMFY.queue_prompt

        def lose_second_response(*args):
            pid = queue(*args)
            if len(self.worker.prompts) == 2:
                raise ComfyError("private-diagnostic")
            return pid

        with patch.object(COMFY, "queue_prompt", side_effect=lose_second_response):
            body = self.request("/api/generate/videos", self.batch)
        self.assertEqual(body["jobs"], [body["job"]])
        self.assertEqual(len(self.worker.prompts), 2)
        self.assertIn("第 2 条", body["batch_error"])
        self.assertNotIn("private-diagnostic", json.dumps(body))
        pending, *confirmed = config.load_json(config.JOBS_PATH, [])
        self.assertEqual(confirmed, body["jobs"])
        self.assertEqual(pending["status"], "unconfirmed")
        self.assertEqual(pending["id"], self.worker.prompts["test-1"]["prompt_id"])
