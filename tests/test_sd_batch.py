"""Exercise Studio and a local ComfyUI double over HTTP, with temporary storage."""
import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from PIL import Image

from h3_studio import batch, config, jobs, server
from h3_studio.comfy_client import COMFY, ComfyError
from tests.studio_test_case import StudioTestCase
from tests.test_sd_workflow import local_worker


class TestSDBatch(StudioTestCase):
    def serve(self, httpd):
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        return httpd

    def setUp(self):
        super().setUp()
        self.worker = self.serve(local_worker())
        self.url = f"http://127.0.0.1:{self.worker.server_port}"
        config.save_config({"colab_url": self.url})
        self.api = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler))

    def generate(self, expected=200, **kwargs):
        payload = {"mode": "image", "engine": "sdxl", "prompt": "portrait", **kwargs}
        conn = HTTPConnection(*self.api.server_address, timeout=4)
        try:
            conn.request("POST", "/api/generate/image", json.dumps(payload))
            response = conn.getresponse()
            body = json.load(response)
            self.assertEqual(response.status, expected, body)
            self.assertEqual(body["ok"], expected == 200, body)
            return body
        finally:
            conn.close()

    def test_single_response_is_unchanged(self):
        for params in ({}, {"count": 1}, {"engine": "ph3", "count": 1}):
            with self.subTest(params=params):
                body = self.generate(**params)
                self.assertEqual(set(body), {"ok", "job"})
                self.assertFalse(any(key.startswith("batch") for key in body["job"]))

    def test_invalid_batch_does_not_contact_worker(self):
        with patch.object(COMFY, "request_json") as remote:
            for count in [None, True, False, 0, 5, 1.0, 2.5, "2", [], {}]:
                with self.subTest(count=count):
                    self.generate(expected=400, count=count)
            for seed in (-2, 2**53, None, True, 1.5, "1"):
                with self.subTest(seed=seed):
                    self.generate(expected=400, seed=seed, count=2)
            self.generate(expected=400, count=2, engine="ph3")
            remote.assert_not_called()
        self.assertEqual(jobs.list_jobs(), [])

    def test_fixed_seed_batch_is_ordered_durable_and_safe_for_javascript(self):
        body = self.generate(count=4, seed=2**53 - 2)
        self.assertNotIn("batch_error", body)
        entries = body["jobs"]
        self.assertEqual(body["job"], entries[0])
        self.assertEqual([j["id"] for j in entries], list(self.worker.prompts))
        self.assertEqual([j["seed"] for j in entries], [2**53 - 2, 2**53 - 1, 0, 1])
        self.assertTrue(entries[0]["batch_id"])
        for i, job in enumerate(entries, 1):
            self.assertEqual(job["batch_id"], entries[0]["batch_id"])
            self.assertEqual((job["batch_index"], job["batch_count"]), (i, 4))
            graph = self.worker.prompts[job["id"]]["prompt"]
            self.assertEqual(graph["isamp"]["inputs"]["seed"], job["seed"])
            self.assertEqual(graph["latent"]["inputs"]["batch_size"], 1)
        self.assertEqual(config.load_json(config.JOBS_PATH, []), entries[::-1])
        next_batch = self.generate(count=2, seed=0)
        self.assertNotEqual(next_batch["job"]["batch_id"], entries[0]["batch_id"])
        self.assertEqual([j["seed"] for j in next_batch["jobs"]], [0, 1])

    def test_random_img2img_keeps_one_source_and_worker_when_default_changes(self):
        source = self.data_dir / "input.png"
        Image.new("RGB", (64, 64), "gold").save(source)
        item = jobs.add_asset_file(source)
        other = self.serve(local_worker())
        changed = f"http://127.0.0.1:{other.server_port}"
        queue = COMFY.queue_prompt

        def switch_default(*args):
            pid = queue(*args)
            if len(self.worker.prompts) == 1:
                config.save_config({"colab_url": changed})
            return pid

        with patch.object(COMFY, "queue_prompt", side_effect=switch_default), patch.object(batch, "random") as rng:
            rng.getrandbits.side_effect = [9, 9, 14, 5]
            body = self.generate(count=3, engine="sd15", tray=[item["id"]], denoise=0.4)
        self.assertEqual([j["seed"] for j in body["jobs"]], [9, 14, 5])
        for job in body["jobs"]:
            self.assertEqual((job["task"], job["colab_url"]), ("I2I", self.url))
            graph = self.worker.prompts[job["id"]]["prompt"]
            self.assertEqual(graph["source"]["inputs"]["image"], "inputs/source1.png")
            self.assertEqual(graph["isamp"]["inputs"]["denoise"], 0.4)
        self.assertEqual(len(self.worker.uploads), 1)
        self.assertFalse(other.prompts or other.uploads)
        self.assertEqual(config.load_config()["colab_url"], changed)

    def test_lost_second_reply_stops_without_retry_or_disclosing_diagnostics(self):
        queue = COMFY.queue_prompt

        def lose_reply(*args):
            pid = queue(*args)
            if len(self.worker.prompts) == 2:
                raise ComfyError("private-worker-diagnostic")
            return pid

        with patch.object(COMFY, "queue_prompt", side_effect=lose_reply):
            body = self.generate(count=4, seed=100)
        self.assertEqual(len(self.worker.prompts), 2)
        self.assertEqual(body["jobs"], [body["job"]])
        pending, *confirmed = config.load_json(config.JOBS_PATH, [])
        self.assertEqual(confirmed, body["jobs"])
        self.assertEqual(pending["status"], "unconfirmed")
        self.assertEqual(pending["id"], self.worker.prompts["test-1"]["prompt_id"])
        self.assertEqual(body["job"]["batch_count"], 4)
        self.assertIn("第 2 张", body["batch_error"])
        self.assertIn("后续 2 张未提交", body["batch_error"])
        self.assertNotIn("private-worker-diagnostic", json.dumps(body))

    def test_first_failure_preserves_error_and_previous_default(self):
        other = self.serve(local_worker())
        other.models = []
        body = self.generate(expected=502, count=3, colab_url=f"http://127.0.0.1:{other.server_port}")
        self.assertIn("sd_xl_base", body["error"])
        self.assertFalse(other.prompts or self.worker.prompts or jobs.list_jobs())
        self.assertEqual(config.load_config()["colab_url"], self.url)
