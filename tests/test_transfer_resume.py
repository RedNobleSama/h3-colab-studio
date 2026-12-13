"""An actual loopback worker drops a connection mid-file. No GPU or network is needed."""
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from h3_studio import config, jobs, transfers
from h3_studio.comfy_client import COMFY, ComfyError
from tests.studio_test_case import StudioTestCase
from tests.test_image_download import image_bytes


class PartialWorker(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        worker = self.server
        want = self.headers.get("Range")
        worker.calls.append((want, self.headers.get("If-Range")))
        data, tag = worker.payload, worker.tag
        partial = want and worker.mode not in ("ignore", "reject")
        if want and worker.mode == "reject":
            self.send_error(416)
            return
        start = int(want[6:-1]) if partial else 0
        self.send_response(206 if partial else 200)
        self.send_header("Content-Length", str(len(data) - start))
        if tag:
            self.send_header("ETag", tag)
        if worker.mode != "unsupported":
            self.send_header("Accept-Ranges", "bytes")
        if partial:
            origin = start + int(worker.mode == "invalid")
            self.send_header("Content-Range", f"bytes {origin}-{len(data) - 1}/{len(data)}")
        self.end_headers()
        if worker.mode == "short":
            self.wfile.write(data[start:worker.split])
            return
        try:
            self.wfile.write(data[start:])
        except (BrokenPipeError, ConnectionResetError):
            # The client deliberately rejects a malformed range or oversize
            # body as soon as the headers arrive, without reading the body.
            if worker.mode not in ("invalid", "changed", "oversize"):
                raise


class TestResumedDownload(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.worker = w = ThreadingHTTPServer(("127.0.0.1", 0), PartialWorker)
        w.calls, w.tag, w.mode = [], '"revision-1"', "short"
        w.payload = bytes(range(256)) * 3000
        w.split = 300121
        self.url = "http://127.0.0.1:%d" % w.server_port
        self.out = self.data_dir / "result.mp4"
        thread = threading.Thread(target=w.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(w.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(w.shutdown)

    def download(self, filename="file.mp4", limit=None):
        with transfers.track(config.TMP_DIR, "movie"):
            COMFY.download_view(self.url, {"filename": filename}, self.out, max_bytes=limit)
            return transfers.snapshot("movie")

    def interrupt(self):
        self.worker.mode = "short"
        self.worker.calls.clear()
        self.out.unlink(missing_ok=True)
        with self.assertRaisesRegex(ComfyError, "保留部分文件"):
            self.download()
        self.assertFalse(self.out.exists())
        self.assertIsNone(transfers.snapshot("movie"))
        data, meta = transfers._paths(config.TMP_DIR, "movie")
        self.assertEqual(data.read_bytes(), self.worker.payload[:self.worker.split])
        self.assertNotIn(self.url, meta.read_text())
        return data, meta

    def test_same_etag_resumes_exact_missing_suffix(self):
        data, meta = self.interrupt()
        self.worker.mode = "ok"
        info = self.download()
        self.assertEqual(self.out.read_bytes(), self.worker.payload)
        self.assertEqual(info["received"], len(self.worker.payload))
        self.assertEqual(info["resumed_from"], self.worker.split)
        self.assertEqual(self.worker.calls, [(None, None), ("bytes=300121-", '"revision-1"')])
        self.assertFalse(data.exists() or meta.exists())

    def test_changed_identity_or_bad_reply_never_splices(self):
        for mode in ("ignore", "reject", "invalid", "changed", "other_name", "tampered"):
            with self.subTest(mode=mode):
                self.worker.tag = '"revision-A"'
                data, _ = self.interrupt()
                if mode == "tampered":
                    with data.open("r+b") as fh:
                        fh.write(b"corrupt")
                self.worker.mode = mode
                self.worker.payload = bytes((self.worker.payload[0] ^ 1,)) * len(self.worker.payload)
                if mode == "changed":
                    self.worker.tag = '"revision-B"'
                info = self.download("other.mp4" if mode == "other_name" else "file.mp4")
                self.assertEqual(info["resumed_from"], 0)
                self.assertEqual(self.out.read_bytes(), self.worker.payload)
                self.assertEqual(len(self.worker.calls), 3 if mode in ("changed", "reject", "invalid") else 2)
                self.assertEqual(bool(self.worker.calls[1][0]), mode not in ("other_name", "tampered"))

    def test_weak_etag_unsupported_ranges_and_limits_do_not_keep_files(self):
        for tag in (None, 'W/"weak"', "invalid"):
            self.worker.tag = tag
            with self.assertRaisesRegex(ComfyError, "重新获取"):
                self.download()
            self.assertFalse(self.out.exists() or list(config.TMP_DIR.glob("download-*")))
        self.worker.tag = '"valid"'
        self.worker.mode = "oversize"
        with self.assertRaisesRegex(ComfyError, "超过"):
            self.download(limit=128)
        with transfers.track(config.TMP_DIR, "movie"):
            short = io.BytesIO(b"short")
            short.headers = {"Content-Length": "100", "ETag": '"valid"'}
            with self.assertRaises(ValueError):
                transfers.download("mock", self.out, lambda _: short)
        self.assertFalse(self.out.exists() or list(config.TMP_DIR.glob("download-*")))

    def test_partial_checkpoint_survives_restart_and_is_removed_on_deletion(self):
        with patch.object(transfers, "_CHECKPOINT", 1024):
            data, meta = self.interrupt()
        self.assertEqual(json.loads(meta.read_text())["offset"], self.worker.split)
        config.save_json(config.JOBS_PATH, [dict(id="movie", status="error", mode="text")])
        jobs.delete_job("movie")
        self.assertFalse(data.exists() or meta.exists())

    def test_job_retry_reuses_generated_png_and_never_requeues(self):
        self.worker.payload = image_bytes()
        self.worker.split = 32
        job = dict(id="portrait", status="downloading", mode="image", engine="sdxl", task="T2I",
                   colab_url=self.url, remote_output={"filename": "portrait.png"}, atomic_output=True)
        config.save_json(config.JOBS_PATH, [job])
        with patch.object(COMFY, "queue_prompt") as queue:
            jobs._download_worker(job["id"])
            failed = jobs._get_job(job["id"])
            self.assertEqual(failed["status"], "error")
            self.assertIn("尝试续传", failed["error"])
            self.assertFalse((config.OUTPUTS_DIR / "portrait.png").exists())
            self.worker.mode = "ok"
            with patch.object(jobs, "_start_transfer", side_effect=lambda j: jobs._download_worker(j["id"])):
                jobs.retry_job(job["id"])
            done = jobs._get_job(job["id"])
            self.assertEqual(done["status"], "done")
            self.assertEqual((config.OUTPUTS_DIR / done["local_file"]).read_bytes(), self.worker.payload)
            self.assertEqual(self.worker.calls[-1][0], "bytes=32-")
            queue.assert_not_called()

    def test_progress_is_ephemeral_even_without_content_length(self):
        job = dict(id="movie", status="downloading", mode="text", task="T2VA", seconds=8)
        config.save_json(config.JOBS_PATH, [job])
        seen = []

        class Response(io.BytesIO):
            headers = {}

            def read(self, size):
                seen.append(jobs.list_jobs()[0]["progress"]["download"])
                return super().read(size)

        with transfers.track(config.TMP_DIR, "movie"):
            transfers.download("mock", self.out, lambda _: Response(self.worker.payload))
        self.assertEqual(seen[-1]["received"], len(self.worker.payload))
        self.assertIsNone(seen[-1]["total"])
        self.assertNotIn("download", jobs.list_jobs()[0]["progress"])
        self.assertEqual(jobs._get_job("movie"), job)
