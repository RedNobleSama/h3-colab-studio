"""Exercise the SD graphs and their handoff to H3 without a GPU or an external service."""
from __future__ import annotations

import io
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from PIL import Image

from h3_studio import config, jobs, sd, workflows
from h3_studio.comfy_client import COMFY, MONITOR, ComfyError, _capabilities
from tests.studio_test_case import StudioTestCase

CUSTOM = "illustration/水彩 XL.safetensors"
MODELS = [*sd.DEFAULT_CHECKPOINTS.values(), CUSTOM]


def catalog(models, *, combo=False):
    node_types = ("KSampler", "VAEDecode", "VAEEncode", "CLIPTextEncode", "LoadImage", "ImageScale",
                  "SaveImage", "EmptyLatentImage")
    inventory = {name: {} for name in node_types}
    choices = ["COMBO", {"options": list(models)}] if combo else [list(models)]
    inventory["CheckpointLoaderSimple"] = {"input": {"required": {"ckpt_name": choices}}}
    return inventory


def h3_catalog():
    """Inventory for the local HTTP worker's enhanced reference and continuation paths."""
    inventory = {"MiniMaxH3ImageToVideo": {}, "ImageScale": {}}
    ref = {"remote_name": "frame.png"}
    graph, *_ = workflows.build_enhanced_video_workflow(
        config.DEFAULT_CONFIG, "", "Ref2VA", {"image": [ref], "audio": [{"remote_name": "voice.wav"}]},
        seconds=10, size=(960, 544), seed=0, intensity="mid", extend_tail_remote="tail.mp4",
        last_frame_remote="end.png",
    )
    for node in graph.values():
        spec = inventory.setdefault(node["class_type"], {"input": {"required": {}}})
        for key, value in node["inputs"].items():
            if isinstance(value, str) and (value.endswith(".safetensors") or key == "hold"):
                spec["input"]["required"].setdefault(key, [[]])[0].append(value)
    return inventory


class TestSDWorkflow(StudioTestCase):
    def test_checkpoint_discovery_supports_both_catalog_formats(self):
        cfg = config.load_config()
        for combo in (False, True):
            models = [CUSTOM, *MODELS, "unsafe.ckpt", "../outside.safetensors"]
            caps = _capabilities(catalog(models, combo=combo), cfg)
            self.assertTrue(caps["sdxl"] and caps["sd15"] and caps["sd_image"])
            self.assertCountEqual(caps["sd_checkpoints"], MODELS)
            self.assertFalse(caps["ph3_image"])
        custom = catalog([CUSTOM])
        caps = _capabilities(custom, cfg)
        self.assertTrue(caps["sd_image"])
        self.assertFalse(caps["sdxl"] or caps["sd15"])
        self.assertIn(sd.DEFAULT_CHECKPOINTS["sdxl"], caps["missing"]["sdxl"])
        del custom["VAEEncode"]
        self.assertEqual(_capabilities(custom, cfg)["missing"]["sd_image"], ["VAEEncode"])
        self.assertFalse(_capabilities(catalog([]), cfg)["sd_image"])

    def test_dimensions_keep_latent_sizes_bounded(self):
        self.assertEqual(sd.image_dims("sdxl", "auto"), (1024, 1024))
        self.assertEqual(sd.image_dims("sdxl", "auto", (900, 1600)), (768, 1344))
        self.assertEqual(sd.image_dims("sd15", "16:9", (900, 1600)), (672, 384))
        self.assertEqual(sd.image_dims("sd15", "auto"), (512, 512))
        for engine in sd.SD_ENGINES:
            for ratio in ["auto", *workflows.ASPECTS]:
                width, height = sd.image_dims(engine, ratio, (20, 10000))
                self.assertEqual((width % 32, height % 32), (0, 0))
                self.assertLessEqual(max(width, height), 1536 if engine == "sdxl" else 768)

    def test_invalid_inputs_do_not_upload_or_consume_gpu(self):
        config.save_json(config.ASSETS_PATH, [
            {"id": name, "kind": kind, "file": name} for name, kind in (("a", "image"), ("b", "image"), ("v", "video"))
        ])
        request = dict(mode="image", engine="sdxl", colab_url="https://test.invalid", prompt="city")
        with patch.object(jobs, "COMFY") as client:
            for bad in (dict(engine="invalid"), dict(tray=["v"]), dict(tray=["a", "b"], prompt="@图片1"),
                        dict(steps=0), dict(steps=True), dict(steps=4.5), dict(steps=101), dict(cfg=float("nan")),
                        dict(cfg=31), dict(negative_prompt=8), dict(seed=-2), dict(aspect="huge"),
                        dict(denoise=0.6), dict(tray=["a"], denoise=0), dict(tray=["a"], denoise=1.1),
                        dict(tray=["a"], prompt="@图片1"), dict(checkpoint=sd.DEFAULT_CHECKPOINTS["sd15"]),
                        dict(checkpoint="https://test.invalid/model.safetensors"), dict(checkpoint="/file.safetensors"),
                        dict(checkpoint="../bad.safetensors"), dict(checkpoint="not-a-checkpoint.bin")):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    jobs.submit_image_job(dict(request, **bad))
            self.assertFalse(client.mock_calls)
            self.assertFalse(jobs.list_jobs())

    def test_sd_rewrite_routes_by_engine_and_keeps_main_image(self):
        config.save_json(config.ASSETS_PATH, [{"id": "a", "kind": "image", "file": "a.png"}])
        with patch.object(jobs, "rewrite_sd_prompt") as rewrite:
            jobs.run_rewrite(dict(mode="image", engine="sd15", tray=["a"], prompt="@图片1 换成水彩"))
            _, prompt, refs, engine = rewrite.call_args.args
            self.assertEqual((prompt, refs[0]["id"], engine), ("<Picture 1> 换成水彩", "a", "sd15"))

    def test_sampler_progress_and_disconnected_input(self):
        params = sd.options({"engine": "sdxl"}, True)
        graph, _ = workflows.build_sd_image_workflow("test", (1024, 1024), params, source_image="input.png")
        entry = {"prompt": [1, "pid", graph]}
        self.assertIsNone(workflows.check_image_wiring(entry, ["input.png"], "sdxl"))
        self.assertIsNotNone(workflows.check_image_wiring(entry, ["wrong.png"], "sdxl"))
        graph["latent"]["inputs"]["pixels"] = ["source", 0]
        self.assertIn("ImageScale", workflows.check_image_wiring(entry, ["input.png"], "sdxl"))
        job = dict(mode="image", engine="sdxl", status="running", steps=25)
        st = dict(started=time.time() - 1, steps=[])
        self.assertIn("SDXL", jobs._estimate_job(job, st, {})["label"])
        st["steps"].append((time.time(), 16))
        self.assertIn("16/25", jobs._estimate_job(job, st, {})["label"])


class LocalComfyHandler(BaseHTTPRequestHandler):
    """Local HTTP double. Keep the real client, file uploads and download path in use."""
    def log_message(self, *args):
        pass

    def respond(self, payload):
        binary = isinstance(payload, bytes)
        body = payload if binary else json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "image/png" if binary else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path.startswith("/object_info"):
            info = {**h3_catalog(), **catalog(self.server.models, combo=True)}
            if getattr(self.server, "loras", None):
                info["LoraLoader"] = {"input": {"required": {"lora_name": [self.server.loras]}}}
            self.respond(info)
        elif url.path == "/system_stats":
            self.respond({"devices": [{"name": "Offline test"}]})
        elif url.path == "/queue":
            self.respond({"queue_pending": [], "queue_running": []})
        elif url.path.startswith("/history/"):
            pid = url.path.split("/")[-1]
            graph = self.server.prompts[pid]["prompt"]
            output = {"filename": f"{pid}.png", "type": "output", "subfolder": "H3ColabStudio"}
            self.respond({pid: {"prompt": [1, pid, graph], "outputs": {"isave": {"images": [output]}}}})
        elif url.path == "/view":
            args = urllib.parse.parse_qs(url.query)
            pid = args["filename"][0].split(".")[0]
            graph = self.server.prompts[pid]["prompt"]
            dim = (graph.get("scale") or graph["latent"])["inputs"]
            buf = io.BytesIO()
            Image.new("RGB", (dim["width"], dim["height"]), "teal").save(buf, "PNG")
            self.respond(buf.getvalue())
        else:
            self.send_error(404)

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/upload/image":
            self.server.uploads.append(data)
            self.respond({"name": f"source{len(self.server.uploads)}.png", "subfolder": "inputs"})
        elif self.path == "/prompt":
            pid = f"test-{len(self.server.prompts)}"
            self.server.prompts[pid] = json.loads(data)
            self.respond({"prompt_id": pid})
        else:
            self.send_error(404)


def local_worker():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), LocalComfyHandler)
    httpd.prompts, httpd.uploads, httpd.models = {}, [], list(MODELS)
    return httpd


class TestSDPipeline(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.worker = local_worker()
        self.addCleanup(self.worker.server_close)
        thread = threading.Thread(target=self.worker.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.worker.shutdown)
        self.url = f"http://127.0.0.1:{self.worker.server_port}"
        config.save_config({"colab_url": self.url})

    def complete(self, job):
        jobs.refresh_jobs(job["id"])
        deadline = time.monotonic() + 4
        while job["id"] in jobs._TRANSFERRING and time.monotonic() < deadline:
            time.sleep(0.01)
        job = jobs._get_job(job["id"])
        self.assertEqual(job["status"], "done", job.get("error"))
        with Image.open(config.OUTPUTS_DIR / job["local_file"]) as out:
            self.assertEqual(out.size, (job["width"], job["height"]))
        return jobs.save_output_to_library(job["id"])

    def test_sdxl_to_sd15_to_h3_on_one_worker(self):
        self.assertTrue(COMFY.check_connection(self.url)["capabilities"]["sdxl"])
        job = jobs.submit_image_job(dict(mode="image", engine="sdxl", prompt="sky", negative_prompt="rain",
                                         checkpoint=CUSTOM, aspect="16:9", seed=0, steps=30, cfg=5.5))
        self.assertFalse(self.worker.uploads)
        wf = self.worker.prompts[job["id"]]["prompt"]
        self.assertEqual(wf["ckpt"]["inputs"]["ckpt_name"], CUSTOM)
        self.assertEqual(wf["pos"]["inputs"], {"text": "sky", "clip": ["ckpt", 1]})
        self.assertEqual(wf["neg"]["inputs"]["text"], "rain")
        self.assertEqual(wf["latent"]["class_type"], "EmptyLatentImage")
        self.assertEqual(wf["decode"]["inputs"]["vae"], ["ckpt", 2])
        self.assertEqual(wf["isave"]["inputs"]["images"], ["decode", 0])
        sample = wf["isamp"]["inputs"]
        self.assertEqual((sample["seed"], sample["steps"], sample["cfg"], sample["denoise"]), (0, 30, 5.5, 1.0))
        self.assertEqual((job["task"], job["engine"], job["steps"]), ("T2I", "sdxl", 30))
        source = self.complete(job)
        self.assertTrue(source["name"].startswith("sdxl_t2i_"))

        edit = jobs.submit_image_job(dict(mode="image", engine="sd15", tray=[source["id"]],
                                          prompt="@图片1 moonlight", denoise=0.45))
        graph = self.worker.prompts[edit["id"]]["prompt"]
        self.assertEqual(graph["source"]["inputs"]["image"], "inputs/source1.png")
        self.assertEqual(graph["ckpt"]["inputs"]["ckpt_name"], sd.DEFAULT_CHECKPOINTS["sd15"])
        self.assertEqual(graph["pos"]["inputs"]["text"], "moonlight")
        self.assertEqual(graph["isamp"]["inputs"]["denoise"], 0.45)
        self.assertEqual((edit["width"], edit["height"], edit["task"]), (672, 384, "I2I"))
        self.assertIn(b"image/png", self.worker.uploads[0])
        asset = self.complete(edit)
        self.assertTrue(asset["name"].startswith("sd15_i2i_"))

        video = jobs.submit_video_job(dict(mode="frames", first_id=asset["id"], prompt="a slow pan",
                                           resolution="540p", aspect="auto"))
        self.assertEqual(video["task"], "I2VA")
        self.assertEqual(self.worker.prompts[video["id"]]["prompt"]["kf0"]["inputs"]["image"], "inputs/source2.png")
        self.assertEqual([p["client_id"] for p in self.worker.prompts.values()], [MONITOR.client_id] * 3)
        self.assertEqual([j["engine"] for j in jobs.list_jobs()], ["enhanced", "sd15", "sdxl"])

    def test_missing_checkpoint_rejected_before_upload(self):
        config.save_json(config.ASSETS_PATH, [{"id": "a", "kind": "image", "file": "input.png", "remote_name": "a.png"}])
        self.worker.models = []
        with self.assertRaisesRegex(ComfyError, "sd_xl_base"):
            jobs.submit_image_job(dict(engine="sdxl", prompt="watercolor", tray=["a"]))
        self.assertFalse(self.worker.uploads or self.worker.prompts)
        self.assertFalse(jobs.list_jobs())
