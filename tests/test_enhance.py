"""Exercise AI video enhancements offline, including media probing and automatic transfer."""
import io
import json
import re
import shutil
import subprocess
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlparse

from h3_studio import cli, config, enhance, jobs, media, postprocess, projects, server
from h3_studio.comfy_client import COMFY, ComfyError, WebSocketMonitor
from tests.studio_test_case import StudioTestCase
from tests.test_enhance_graph import catalog
from tests.test_sd_workflow import LocalComfyHandler, local_worker


class EnhancementWorker(LocalComfyHandler):
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/object_info" or path.startswith("/object_info/"):
            self.respond(self.server.catalog)
        elif path.startswith("/history/"):
            pid = path.split("/")[-1]
            file = {"filename": "finished.mp4", "type": "output"}
            self.respond({pid: {"outputs": {"sv": {"images": [file]}}, "status": {"messages": [
                ["execution_start", {"timestamp": 123}], ["execution_success", {"timestamp": 2123}]]}}})
        elif path == "/view":
            self.respond(self.server.output)
        else:
            super().do_GET()

    def do_POST(self):
        if self.path == "/upload/image":
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.server.uploads.append(body)
            name = re.search(b'filename="([^"]+)"', body).group(1).decode()
            self.respond({"name": name})
        else:
            super().do_POST()


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class EnhancementPipeline(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.worker = local_worker()
        self.worker.RequestHandlerClass = EnhancementWorker
        self.worker.catalog = catalog()
        self.start(self.worker)
        self.url = f"http://127.0.0.1:{self.worker.server_port}"
        config.save_config({"colab_url": self.url})
        self.source = config.OUTPUTS_DIR / "source.mp4"
        self.clip(self.source)
        self.job = dict(id="original", mode="text", status="done", task="T2VA", local_file=self.source.name,
                        width=192, height=108, project_id="original-project", seconds=99, prompt="她说“早安”",
                        worker_seconds=500, seed=42, character_id="cast", character_name="小宁")
        config.save_json(config.JOBS_PATH, [self.job])

    def start(self, httpd):
        self.addCleanup(httpd.server_close)
        t = threading.Thread(target=httpd.serve_forever, args=(.01,), daemon=True)
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(httpd.shutdown)

    @staticmethod
    def clip(path, rate="24", size="192x108", *, sound=True):
        audio = ["-f", "lavfi", "-i", "sine=f=440:d=1", "-c:a", "aac"] if sound else []
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        f"testsrc2=s={size}:r={rate}:d=1", *audio, "-c:v", "libx264", "-preset", "ultrafast",
                        str(path)], check=True, timeout=20)
        return path.read_bytes()

    def wait_transfer(self, job):
        limit = time.monotonic() + 5
        while job["id"] in jobs._TRANSFERRING and time.monotonic() < limit:
            time.sleep(.01)
        return jobs._get_job(job["id"])

    def test_web_job_all_effects_preserve_original_and_enable_post(self):
        audio = self.data_dir / "配音.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=600:d=1", audio], check=True)
        voice = jobs.add_asset_file(audio)
        original = self.source.read_bytes()
        self.worker.output = self.clip(self.data_dir / "result.mp4", "48", "1280x720")
        self.assertTrue(COMFY.check_connection(self.url)["capabilities"]["seedvr2"])
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.start(httpd)
        client = HTTPConnection(*httpd.server_address, timeout=8)
        self.addCleanup(client.close)
        payload = dict(source_job_id="original", seedvr2=True, rife=True, latentsync=True,
                       audio_id=voice["id"], resolution=720, colab_url=self.url)
        client.request("POST", "/api/enhance", json.dumps(payload))
        response = client.getresponse()
        result = json.load(response)
        self.assertEqual(response.status, 200, result)
        job = result["job"]
        self.assertEqual((job["project_id"], job["character_id"]), ("original-project", "cast"))
        self.assertEqual((job["width"], job["height"], job["fps"], job["seconds"]), (1280, 720, 48, 1))
        self.assertEqual(job["enhancement"]["source_file"], "source.mp4")
        self.assertEqual(len(self.worker.uploads), 2)
        self.assertIn(original, self.worker.uploads[0])
        self.assertIn(audio.read_bytes(), self.worker.uploads[1])
        prompt = self.worker.prompts[job["id"]]["prompt"]
        self.assertNotIn(self.job["prompt"], json.dumps(prompt, ensure_ascii=False))
        self.assertEqual(prompt["enhance"]["inputs"]["video"], ["latentsync", 0])
        self.assertEqual(prompt["sv"]["inputs"]["video"], ["enhance", 0])
        for key in ("video", "audio"):
            self.assertIn(prompt["latentsync"]["inputs"][key].encode(), b"".join(self.worker.uploads))
        with self.assertRaisesRegex(ValueError, "增强"):
            jobs.delete_job("original")
        with self.assertRaisesRegex(ValueError, "增强"):
            jobs.delete_asset(voice["id"])
        jobs.refresh_jobs(job["id"])
        done = self.wait_transfer(job)
        self.assertEqual(done["status"], "done", done)
        self.assertEqual(done["worker_seconds"], 2)
        prepared = postprocess.prepare(job["id"], {})
        self.assertTrue(prepared["has_audio"])
        self.assertEqual(prepared["srt"], "")
        self.assertEqual((config.OUTPUTS_DIR / done["local_file"]).read_bytes(), self.worker.output)
        jobs.delete_job(job["id"])
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(jobs._get_job("original"), self.job)
        jobs.delete_asset(voice["id"])

    def test_silent_library_input_fractional_fps_and_retry_without_regeneration(self):
        file = self.data_dir / "phone.mp4"
        self.clip(file, "30000/1001", sound=False)
        asset = jobs.add_asset_file(file)
        project = projects.save(dict(name="测试", draft={"version": 1, "mode": "text"}))
        with self.assertRaisesRegex(ValueError, "音轨"):
            enhance.submit(dict(video_id=asset["id"], latentsync=True))
        self.assertFalse(self.worker.uploads)
        self.worker.catalog.pop("UNETLoader")
        req = dict(video_id=asset["id"], rife=True, project_id=project["id"])
        job = enhance.submit(req)
        self.assertEqual(job["project_name"], "测试")
        self.assertAlmostEqual(job["fps"], 60000 / 1001)
        self.assertLess(abs(job["seconds"] - 1.001), .001)
        self.assertNotIn("model", self.worker.prompts[job["id"]]["prompt"])
        with self.assertRaisesRegex(ValueError, "增强"):
            jobs.delete_asset(asset["id"])
        self.worker.output = file.read_bytes()  # valid MP4 but wrong fps
        jobs.refresh_jobs(job["id"])
        failed = self.wait_transfer(job)
        self.assertEqual(failed["status"], "error")
        self.assertIn("帧率", failed["error"])
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.source])
        self.worker.output = self.clip(self.data_dir / "final.mp4", "60000/1001", sound=False)
        jobs.retry_job(job["id"])
        done = self.wait_transfer(job)
        self.assertEqual(done["status"], "done", done)
        self.assertEqual((len(self.worker.uploads), len(self.worker.prompts)), (1, 1))
        jobs.delete_asset(asset["id"])
        self.assertTrue((config.OUTPUTS_DIR / done["local_file"]).is_file())

    def test_missing_dependency_before_upload_and_malformed_inputs(self):
        source = {"source_job_id": "original"}
        req = dict(source, seedvr2=True)
        for bad in (source, dict(req, rife="false"), dict(req, audio_id="a"), dict(req, video_id="b"),
                    dict(req, resolution=800), dict(req, resolution=True), dict(req, filename="/etc/hosts"),
                    dict(req, colab_url=""), dict(req, source_job_id="../file"), dict(req, source_job_id=None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                enhance.submit(bad)
        del self.worker.catalog["VAELoader"]
        with self.assertRaisesRegex(ValueError, "INSTALL_SEEDVR2"):
            enhance.submit(req)
        config.save_json(config.JOBS_PATH, [dict(self.job, local_file="../outside.mp4")])
        with self.assertRaises(ValueError):
            enhance.submit(req)
        self.assertFalse(self.worker.uploads or self.worker.prompts)

    def test_cancelling_targets_only_the_enhancement_and_releases_source(self):
        job = enhance.submit(dict(source_job_id="original", rife=True))
        pending = {"queue_running": [], "queue_pending": [[1, job["id"]]]}
        clear = {"queue_running": [], "queue_pending": []}
        with (patch.object(COMFY, "get_queue", side_effect=[pending, clear]),
              patch.object(COMFY, "get_history", return_value=None),
              patch.object(COMFY, "delete_queued") as remove, patch.object(COMFY, "interrupt") as stop):
            jobs.cancel_job(job["id"])
        remove.assert_called_once_with(self.url, job["id"])
        stop.assert_not_called()
        self.assertEqual(jobs._get_job(job["id"])["status"], "cancelled")
        self.assertEqual(jobs._get_job("original"), self.job)
        self.assertTrue(self.source.is_file())
        jobs.delete_job("original")

    def test_original_soundtrack_required_on_result_and_only_sv_is_accepted(self):
        job = enhance.submit(dict(source_job_id="original", latentsync=True))
        node = self.worker.prompts[job["id"]]["prompt"]["latentsync"]["inputs"]
        self.assertEqual(node["video"], node["audio"])
        self.assertEqual(len(self.worker.uploads), 1)
        self.worker.output = self.clip(self.data_dir / "muted.mp4", sound=False)
        jobs.refresh_jobs(job["id"])
        self.assertIn("音轨", self.wait_transfer(job)["error"])
        other = enhance.submit(dict(source_job_id="original", rife=True))
        fake = {"outputs": {"preview": {"videos": [{"filename": "preview.mp4"}]}}}
        with patch.object(COMFY, "get_history", return_value=fake):
            jobs.refresh_jobs(other["id"])
        self.assertIn("MP4", jobs._get_job(other["id"])["error"])

    def test_cli_no_wait_submits_video_rejects_overwrite_and_wrong_name(self):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            args = ["enhance", "--video", str(self.source)]
            self.assertEqual(cli.main(args), 1)
            self.assertEqual(cli.main([*args, "--rife", "--out", str(self.source)]), 1)
            self.assertFalse(jobs.list_assets())
            self.assertEqual(cli.main([*args, "--rife", "--no-wait"]), 0)
            self.assertIn("./h3 resume test-0", out.getvalue())
        self.assertEqual(len(self.worker.prompts), 1)
        with patch.object(COMFY, "upload_file", return_value="../changed.mp4"), self.assertRaises(ComfyError):
            enhance.submit(dict(source_job_id="original", rife=True))
        self.assertEqual(len(self.worker.prompts), 1)

    def test_rotated_input_normalizes_in_temp_and_locks_during_upload(self):
        rotated = self.data_dir / "rotate.mp4"
        # FFmpeg 6+ uses -display_rotation, older releases use a stream tag.
        options = subprocess.check_output(["ffmpeg", "-hide_banner", "-h", "full"], stderr=subprocess.STDOUT)
        args = (["-display_rotation:v:0", "90", "-i", self.source] if b"-display_rotation" in options
                else ["-i", self.source, "-metadata:s:v:0", "rotate=90"])
        subprocess.run(["ffmpeg", "-v", "error", *args, "-c", "copy", rotated], check=True)
        asset = jobs.add_asset_file(rotated)
        def inspect(url, path, remote_name, force):
            with self.assertRaisesRegex(ValueError, "增强"):
                jobs.delete_asset(asset["id"])
            self.assertEqual(path.parent.parent, config.TMP_DIR)
            self.assertEqual(media.probe_media(path, "video", timing=True)["rotation"], 0)
            return remote_name
        with patch.object(COMFY, "upload_file", side_effect=inspect):
            job = enhance.submit(dict(video_id=asset["id"], seedvr2=True))
        self.assertEqual((job["width"], job["height"]), (1080, 1920))
        self.assertFalse(list(config.TMP_DIR.glob("enhance-*")))


class EnhancementProgress(unittest.TestCase):
    def test_inner_window_does_not_replace_whole_video_progress(self):
        monitor = WebSocketMonitor()
        for kind, extra in (("executing", {}), ("progress", {"value": 0, "max": 96}),
                            ("progress", {"value": 36, "max": 96}), ("progress", {"value": 1, "max": 1})):
            monitor._handle(dict(type=kind, data=dict(prompt_id="a", node="enhance", **extra)))
        progress = enhance.progress(dict(status="running", enhancement=dict(rife=True, seedvr2=True, latentsync=False)),
                                    monitor.snapshot("a"))
        self.assertIn("36/96", progress["label"])
        self.assertIsNone(progress["eta"])
