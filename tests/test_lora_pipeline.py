"""Drive the Studio API against a loopback-only ComfyUI double, with real HTTP file transfers."""
import hashlib
import io
import json
import re
import threading
import time
import urllib.parse
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from PIL import Image, PngImagePlugin

from colab import lora_export, lora_install
from h3_studio import config, jobs, lora_jobs, projects, server
from h3_studio.comfy_client import MONITOR
from tests.studio_test_case import StudioTestCase
from tests.test_sd_workflow import LocalComfyHandler
from tests.test_training_graph import catalog

TOKEN = "offline-only-test-token"


def adapter_bytes(save):
    """A tiny safetensors container, with matched low-rank projection shapes."""
    fields = ("engine", "name", "run_id", "trigger", "checkpoint", "steps", "rank")
    rank = save["rank"]
    half = rank * 2
    header = {
        "__metadata__": lora_export.metadata(*(save[key] for key in fields)),
        "block.lora_down.weight": {"dtype": "BF16", "shape": [rank, 1], "data_offsets": [0, half]},
        "block.lora_up.weight": {"dtype": "BF16", "shape": [1, rank], "data_offsets": [half, 2 * half]},
    }
    raw = json.dumps(header).encode()
    raw += b" " * (-len(raw) % 8)
    return len(raw).to_bytes(8, "little") + raw + bytes(half * 2)


class TrainingWorker(LocalComfyHandler):
    def accepted(self):
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            self.send_error(401)
            return False
        return True

    def do_POST(self):
        if not self.accepted():
            return
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/upload/image":
            data = self.rfile.read(int(self.headers["Content-Length"]))
            self.server.uploads.append(data)
            name = re.search(br'filename="([^"]+)"', data)[1].decode()
            self.respond({"name": name})
        elif url.path == "/h3/lora/install":
            args = lora_install.parse_chunk(dict(urllib.parse.parse_qsl(url.query)))
            data = self.rfile.read(int(self.headers["Content-Length"]))
            self.server.chunks.append((args, data))
            if args[-2] + len(data) == args[-1]:
                self.respond({"ok": True, "lora_name": f"{args[0]}/{args[1]}_{args[2]}.safetensors"})
            else:
                self.respond({"ok": True, "received": args[-2] + len(data)})
        else:
            super().do_POST()

    def do_GET(self):
        if not self.accepted():
            return
        url = urllib.parse.urlsplit(self.path)
        if url.path.startswith("/object_info"):
            self.respond(self.server.inventory)
            return
        if url.path.startswith("/history/"):
            pid = url.path.split("/")[-1]
            graph = self.server.prompts[pid]["prompt"]
            if "save_lora" in graph:
                params = graph["save_lora"]["inputs"]
                file = lora_export.filename(params["engine"], params["name"], params["run_id"])
                relative = params["engine"] + "/" + file
                data = self.server.files[file] = adapter_bytes(params)
                self.server.inventory["LoraLoader"]["input"]["required"]["lora_name"][0].append(relative)
                out = {"filename": file, "type": "output", "subfolder": self.server.subfolder}
                ui = {"files": [out], "lora_name": [relative], "drive_saved": [self.server.backed_up],
                      "sha256": [hashlib.sha256(data).hexdigest()]}
                timing = [["execution_start", {"timestamp": 1000}], ["execution_success", {"timestamp": 3500}]]
                self.respond({pid: {"outputs": {"save_lora": ui}, "status": {"messages": timing}}})
                return
        if url.path == "/view":
            name = urllib.parse.parse_qs(url.query)["filename"][0]
            if name in self.server.files:
                data = self.server.files[name]
                self.respond(data[:-1] + b"\xff" if self.server.corrupt else data)
                return
        super().do_GET()


def local_trainer():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), TrainingWorker)
    httpd.inventory = catalog(combo=True)
    httpd.inventory["LoraLoader"] = {"input": {"required": {"lora_name": [[]]}}}
    httpd.prompts, httpd.uploads, httpd.chunks, httpd.files = {}, [], [], {}
    httpd.corrupt = httpd.backed_up = False
    httpd.subfolder = "H3LoRA"
    return httpd


class TestLoraPipeline(StudioTestCase):
    def serve(self, httpd):
        thread = threading.Thread(target=httpd.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        return httpd

    def setUp(self):
        super().setUp()
        self.remote = self.serve(local_trainer())
        self.api = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler))
        self.url = f"http://127.0.0.1:{self.remote.server_port}"
        config.save_config({"colab_url": self.url, "colab_token": TOKEN})
        self.items = []
        for i, color in enumerate(("navy", "gold")):
            buf = io.BytesIO()
            meta = PngImagePlugin.PngInfo()
            meta.add_text("Description", "PRIVATE-TEST-METADATA")
            Image.new("RGB", (128, 192), color).save(buf, "PNG", pnginfo=meta)
            item = jobs.add_asset_bytes(f"unused-name-{i}.png", buf.getvalue())
            self.items.append({"id": item["id"], "caption": "side profile" if i else ""})
        self.lead = self.items[0]["id"]
        jobs.set_character_profile(self.lead, "小岚")
        self.request = dict(engine="sd15", name="florist", trigger="lan00", images=self.items, consent=True,
                            character_id=self.lead, seed=0, backup=True, steps=30, rank=4)

    def post(self, action, body, code=200):
        conn = HTTPConnection(*self.api.server_address, timeout=6)
        try:
            conn.request("POST", "/api/training/" + action, json.dumps({"colab_url": self.url, **body}))
            response = conn.getresponse()
            data = json.load(response)
            self.assertEqual(response.status, code, data)
            self.assertNotIn(TOKEN, json.dumps(data))
            return data
        finally:
            conn.close()

    def poll(self, job):
        jobs.refresh_jobs(job["id"])
        until = time.monotonic() + 4
        while time.monotonic() < until:
            if job["id"] not in jobs._TRANSFERRING:
                return jobs._get_job(job["id"])
            time.sleep(.01)
        self.fail("Timed out waiting for local download")

    def test_training_to_download_install_and_generation(self):
        self.remote.backed_up = True
        project = projects.save({"name": "花店", "draft": {"version": 1, "mode": "ref"}})
        self.assertTrue(self.post("check", {})["drive_available"])
        job = self.post("start", dict(self.request, project_id=project["id"]))["job"]
        self.assertEqual(job["character_name"], "小岚")
        self.assertEqual(job["project_name"], "花店")
        graph = self.remote.prompts[job["id"]]["prompt"]
        self.assertEqual(graph["train"]["inputs"]["seed"], 0)
        pairs = json.loads(graph["dataset"]["inputs"]["dataset"])["images"]
        self.assertEqual([p["caption"] for p in pairs], ["lan00 person", "lan00 person, side profile"])
        self.assertEqual(len(self.remote.uploads), 2)
        for data, pair in zip(self.remote.uploads, pairs):
            self.assertIn(pair["file"].encode(), data)
            for private in (b"PRIVATE-TEST-METADATA", b"unused-name", self.lead.encode()):
                self.assertNotIn(private, data)
            with Image.open(io.BytesIO(data[data.index(b"\x89PNG"):])) as im:
                self.assertEqual((im.size, im.mode), ((512, 512), "RGB"))
        self.assertFalse(list(config.TMP_DIR.glob("lora-*")))
        self.post("start", self.request, 400)
        self.assertEqual(len(self.remote.prompts), 1)
        job = self.poll(job)
        self.assertEqual(job["status"], "done", job)
        self.assertTrue(job["drive_saved"])
        self.assertEqual(job["worker_seconds"], 2.5)
        path = config.OUTPUTS_DIR / job["local_file"]
        self.assertEqual(path.read_bytes(), self.remote.files[path.name])
        with self.assertRaises(ValueError):
            jobs.save_output_to_library(job["id"])
        installed = self.post("install", {"job_id": job["id"]})
        self.assertEqual(installed["lora_name"], job["lora_name"])
        self.assertEqual(self.remote.chunks[0][1], path.read_bytes())
        picture = jobs.submit_image_job(dict(engine=job["engine"], lora_name=job["lora_name"], prompt="lan00 person"))
        workflow = self.remote.prompts[picture["id"]]["prompt"]
        adapter = next(node for node in workflow.values() if node["class_type"] == "LoraLoader")
        self.assertEqual(adapter["inputs"]["lora_name"], job["lora_name"])
        self.assertEqual(self.poll(picture)["status"], "done")

    def test_fail_before_upload_for_missing_consent_assets_auth_and_incompatible_workers(self):
        invalid = [
            dict(consent=False), dict(consent=1), dict(colab_url=""), dict(character_id="missing"),
            dict(images=[self.items[0], {"id": "missing"}]), dict(checkpoint="absent.safetensors"),
        ]
        dup = jobs.add_asset_bytes("another.png", (config.LIBRARY_DIR / jobs.get_asset(self.lead)["file"]).read_bytes())
        invalid.append(dict(images=[self.items[0], {"id": dup["id"]}]))
        for change in invalid:
            self.post("start", dict(self.request, **change), 400)
        self.remote.inventory = catalog(drive=False)
        self.post("start", self.request, 400)
        self.remote.inventory.pop("TrainLoraNode")
        self.post("start", dict(self.request, backup=False), 400)
        config.save_config({"colab_token": "__CLEAR__", "colab_url": self.url})
        self.post("check", {}, 400)
        self.assertFalse(self.remote.uploads or self.remote.prompts or jobs.list_jobs())

    def test_failed_transfer_can_be_retried_without_training_twice(self):
        self.remote.corrupt = True
        with self.assertLogs("h3_studio.jobs", level="WARNING"):
            failed = self.poll(self.post("start", self.request)["job"])
        self.assertEqual(failed["status"], "error")
        self.assertIn("校验失败", failed["error"])
        self.assertFalse(list(config.OUTPUTS_DIR.iterdir()))
        self.remote.corrupt = False
        jobs.retry_job(failed["id"])
        done = self.poll(failed)
        self.assertEqual(done["status"], "done")
        self.assertFalse(done["drive_saved"])
        self.assertIn("备份未确认", done["warning"])
        self.assertEqual(len(self.remote.prompts), 1)
        path = config.OUTPUTS_DIR / done["local_file"]
        path.write_bytes(b"bad weights")
        self.post("install", {"job_id": done["id"]}, 400)
        self.assertFalse(self.remote.chunks)

    def test_history_cannot_select_different_artifacts(self):
        self.remote.subfolder = "../other"
        job = self.poll(self.post("start", self.request)["job"])
        self.assertEqual(job["status"], "error")
        self.assertNotIn("remote_output", job)
        self.assertFalse(list(config.OUTPUTS_DIR.iterdir()))

    def test_progress_is_linked_to_training_node(self):
        pid = "training-demo"
        self.addCleanup(MONITOR.state.pop, pid, None)
        for value in (1, 5):
            MONITOR._handle({"type": "progress", "data": dict(node="train", prompt_id=pid, value=value, max=10)})
        p = lora_jobs.progress(dict(steps=10, status="running"), MONITOR.snapshot(pid))
        self.assertIn("5/10", p["label"])
        self.assertGreater(p["percent"], 40)

    def test_chunked_install_uses_authenticated_offset_protocol(self):
        path = self.data_dir / "fixture"
        with path.open("wb") as stream:
            stream.truncate(lora_install.CHUNK + 9)
        job = dict(run_id="a"*32, engine="sdxl", name="demo", sha256="f"*64,
                   lora_name="sdxl/demo_" + "a"*32 + ".safetensors")
        self.assertEqual(jobs.COMFY.install_lora(self.url, path, job), job["lora_name"])
        self.assertEqual([args[-2] for args, _ in self.remote.chunks], [0, lora_install.CHUNK])

    def test_angle_candidates_have_separate_captions_and_one_reference(self):
        params = dict(engine="sdxl", views=["left", "right", "three_quarter", "full"], prompt="short hair",
                      character_id=self.lead, seed=2)
        self.post("views", dict(params, views=["left", "left"]), 400)
        self.post("views", dict(params, views=["sideways"]), 400)
        self.assertFalse(self.remote.prompts)
        group = self.post("views", params)["jobs"]
        self.assertEqual(len(group), 4)
        self.assertEqual(len({j["batch_id"] for j in group}), 1)
        self.assertEqual(len({j["view_caption"] for j in group}), 4)
        self.assertEqual([j["view_label"] for j in group], ["左侧脸", "右侧脸", "斜侧半身", "全身"])
        self.assertEqual(len(self.remote.uploads), 1)
        for i, item in enumerate(group):
            self.assertEqual(item["task"], "I2I")
            self.assertEqual(item["seed"], i + 2)
            self.assertEqual(item["tray"], [{"id": self.lead}])
            self.assertIn(item["view_caption"], item["final_prompt"])
        done = self.poll(group[0])
        asset = jobs.save_output_to_library(done["id"])
        self.assertEqual(asset["sd_recipe"]["view_caption"], group[0]["view_caption"])
        self.assertNotIn("character_profile", asset)
