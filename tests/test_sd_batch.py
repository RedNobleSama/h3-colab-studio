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
        for params in ({}, {"count": 1}, {"engine": "h3_image", "count": 1}):
            with self.subTest(params=params):
                body = self.generate(**params)
                self.assertEqual(set(body), {"ok", "job"})
                self.assertFalse(any(key.startswith("batch") for key in body["job"]))

    def test_comparison_holds_seed_prompt_and_optional_image_constant(self):
        primary, style = self.worker.loras = ["sdxl/lead.safetensors", "ink.safetensors"]
        source = self.data_dir / "portrait.png"
        Image.new("RGB", (32, 64), "red").save(source)
        asset = jobs.add_asset_file(source)
        body = self.generate(count=2, compare_loras=True, seed=-1, tray=[asset["id"]], denoise=0.55,
                             lora_name=primary, lora_strength=.75, style_lora_name=style, style_lora_strength=-.4,
                             final_prompt="blue jacket", negative_prompt="blurry")
        a, b = body["jobs"]
        self.assertEqual((a["lora_variant"], b["lora_variant"]), ("primary", "stack"))
        self.assertNotIn("style_lora_name", a)
        self.assertNotIn("style_lora_strength", a)
        self.assertEqual(a["seed"], b["seed"])
        self.assertTrue(0 <= a["seed"] < 2**53)
        self.assertEqual(len(self.worker.uploads), 1)
        first, second = [self.worker.prompts[j["id"]]["prompt"] for j in (a, b)]
        self.assertNotIn("sd_style_lora", first)
        self.assertEqual(second["sd_style_lora"]["inputs"], dict(model=["sd_lora", 0], clip=["sd_lora", 1],
                         lora_name=style, strength_model=-.4, strength_clip=-.4))
        for key in ("ckpt", "source", "scale", "latent", "sd_lora", "decode"):
            self.assertEqual(first[key], second[key])
        for graph, last in ((first, "sd_lora"), (second, "sd_style_lora")):
            self.assertEqual(graph["isamp"]["inputs"]["seed"], a["seed"])
            self.assertEqual(graph["isamp"]["inputs"]["model"], [last, 0])
            self.assertEqual(graph["pos"]["inputs"], {"text": "blue jacket", "clip": [last, 1]})
            self.assertEqual(graph["neg"]["inputs"], {"text": "blurry", "clip": [last, 1]})
            self.assertEqual(graph["decode"]["inputs"]["vae"], ["ckpt", 2])
        self.assertEqual(config.load_json(config.JOBS_PATH, []), [b, a])

    def test_single_lora_vs_base_and_ordinary_stacking(self):
        lead, ink = self.worker.loras = ["sd15/lead.safetensors", "ink.safetensors"]
        pair = self.generate(engine="sd15", seed=0, lora_name=lead, compare_loras=True, count=2)["jobs"]
        self.assertEqual([(j["lora_variant"], j["seed"]) for j in pair], [("base", 0), ("primary", 0)])
        self.assertNotIn("lora_name", pair[0])
        self.assertNotIn("sd_lora", self.worker.prompts[pair[0]["id"]]["prompt"])
        normal = self.generate(engine="sd15", lora_name=lead, style_lora_name=ink)["job"]
        self.assertNotIn("lora_variant", normal)
        self.assertEqual(normal["style_lora_strength"], .5)
        self.assertEqual(normal["lora_strength"], 1)

    def test_invalid_or_unavailable_stack_cannot_submit_even_the_baseline(self):
        primary, style = "sdxl/lead.safetensors", "sdxl/sketch.safetensors"
        self.worker.loras = [primary]
        source = self.data_dir / "portrait.png"
        Image.new("RGB", (32, 64), "teal").save(source)
        item = jobs.add_asset_file(source)
        params = dict(count=2, compare_loras=True, lora_name=primary, style_lora_name=style, tray=[item["id"]])
        for delta in [dict(compare_loras=1), dict(count=1), dict(count=3), dict(engine="h3_image"),
                      dict(style_lora_name=primary), dict(lora_name=""), dict(style_lora_name="sd15/x.safetensors"),
                      dict(style_lora_name="../ink.safetensors"), dict(style_lora_strength=2.1),
                      dict(style_lora_strength=True), dict(style_lora_strength=0), dict(seed=2**53),
                      dict(style_lora_name="", lora_strength=0)]:
            with self.subTest(delta=delta):
                self.generate(expected=400, **dict(params, **delta))
        self.assertIn(style, self.generate(expected=502, **params)["error"])
        self.assertFalse(self.worker.uploads or self.worker.prompts or jobs.list_jobs())

    def test_invalid_batch_does_not_contact_worker(self):
        with patch.object(COMFY, "request_json") as remote:
            for count in [None, True, False, 0, 5, 1.0, 2.5, "2", [], {}]:
                with self.subTest(count=count):
                    self.generate(expected=400, count=count)
            for seed in (-2, 2**53, None, True, 1.5, "1"):
                with self.subTest(seed=seed):
                    self.generate(expected=400, seed=seed, count=2)
            self.generate(expected=400, count=2, engine="h3_image")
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
