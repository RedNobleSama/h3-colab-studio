"""Change only the middle shot over HTTP with local media and a fake Colab."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
import shutil
import subprocess
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from PIL import Image

from h3_studio import config, jobs, media, sequence, server
from tests.studio_test_case import StudioTestCase


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestSingleRetakePipeline(StudioTestCase):
    worker = "https://worker.invalid"

    def _clip(self, path, color, extra=""):
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
            f"color={color}:s=96x64:r=24:d=10.25{extra}", "-c:v", "libx264",
            "-threads", "1", "-preset", "ultrafast", str(path),
        ], check=True, timeout=12)

    def _completed_film(self):
        job = sequence.create_job(
            {"mode": "text", "prompt": "colors", "long_take": True, "seed": 17},
            config.load_config(), self.worker, "colors", {"image": [], "video": [], "audio": []},
            "T2VA", None, 30, (96, 64),
        )
        for i, color in enumerate(("red", "black", "blue")):
            part = job["segments"][i]
            part.update(file=f"shot{i}.mp4", prompt_id=f"original{i}")
            # The third shot starts blue and ends white. The first has six
            # surplus white frames after its cut, which must be discarded.
            limit = 24 if i == 2 else 240
            self._clip(config.OUTPUTS_DIR / part["file"], color, f",drawbox=c=white:t=fill:enable='gte(n,{limit})'")
        job.update(status="done", segment_index=2, local_file=sequence.assemble(job, {}).name)
        config.save_json(config.JOBS_PATH, [job])
        return job

    def _wait(self, job_id, status):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with config.STORAGE_LOCK:
                if job_id not in jobs._TRANSFERRING:
                    job = jobs._get_job(job_id)
                    self.assertEqual(job["status"], status, job.get("error") or job.get("sync_error"))
                    return job
            time.sleep(.02)
        self.fail(f"Timed out waiting for {status}")

    def _review(self, job, action, **options):
        request = dict(action=action, segment_index=1, revision=job["review_revision"], **options)
        self.conn.request("POST", f"/api/jobs/{job['id']}/review", json.dumps(request))
        response = self.conn.getresponse()
        reply = json.load(response)
        self.assertEqual(response.status, 200, reply)
        return reply["job"]

    def _colors(self, path):
        # Decode the entire published timeline, one RGB triplet per frame.
        raw = subprocess.check_output([
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an", "-vf", "scale=1:1",
            "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
        ], timeout=15)
        return bytes(int(channel > 128) for channel in raw)

    def test_review_middle_once_then_join_locally(self):
        parent = self._completed_film()
        original = config.OUTPUTS_DIR / parent["local_file"]
        before = {p: p.read_bytes() for p in config.OUTPUTS_DIR.iterdir()}
        replacement = self.data_dir / "new.mp4"
        self._clip(replacement, "lime", ",drawbox=c=red:t=fill:enable='gte(n,240)'")
        uploads = {}

        def upload(url, path, remote_name, **kwargs):
            self.assertEqual(url, self.worker)
            uploads[remote_name] = path.read_bytes()
            return remote_name

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        thread = threading.Thread(target=httpd.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        self.conn = HTTPConnection(*httpd.server_address, timeout=10)
        self.addCleanup(self.conn.close)
        with patch.object(jobs, "COMFY", spec=jobs.COMFY) as remote:
            remote.upload_file.side_effect = upload
            remote.queue_prompt.return_value = "replacement"
            remote.get_queue.return_value = {"queue_running": [], "queue_pending": []}
            remote.get_history.return_value = {"outputs": {"sv": {"videos": [
                {"filename": replacement.name, "type": "output"},
            ]}}}
            remote.download_view.side_effect = lambda url, info, dest: shutil.copyfile(replacement, dest)
            fork = self._review(parent, "retake", retake_only=True, match_next=True, prompt="green", seed=42)
            self._wait(fork["id"], "queued")
            jobs.refresh_jobs(fork["id"])
            waiting = self._wait(fork["id"], "review")
            self.assertEqual(waiting["segment_index"], 1)
            self.assertNotIn("local_file", waiting)
            shot = waiting["segments"][1]
            self.assertEqual(shot["versions"][-1]["file"], parent["segments"][1]["file"])
            self.assertEqual(shot["continuity"]["following"]["kind"], "cut")

            query = urlencode(dict(index=1, file=shot["file"], slot="next"))
            self.conn.request("GET", f"/api/jobs/{fork['id']}/cut-preview?{query}")
            response = self.conn.getresponse()
            preview = response.read()
            self.assertEqual((response.status, response.getheader("Content-Type")), (200, "image/jpeg"))
            graph = remote.queue_prompt.call_args.args[1]
            self.assertEqual(graph["end_guide"]["inputs"]["positive"], ["mc", 0])
            self.assertEqual(len(uploads), 3)  # previous motion, previous end, next start
            for data, channel in ((uploads[graph["ri0"]["inputs"]["image"]], 0),
                                  (uploads[graph["end_image"]["inputs"]["image"]], 2), (preview, 2)):
                with Image.open(io.BytesIO(data)) as frame:
                    rgb = frame.convert("RGB").getpixel((48, 32))
                    self.assertGreater(rgb[channel], 200)
                    self.assertLess(sum(rgb) - rgb[channel], 40)
            self._review(waiting, "approve", file=shot["file"])
            result = self._wait(fork["id"], "done")
            remote.queue_prompt.assert_called_once()
            remote.download_view.assert_called_once()
            remote.get_history.assert_called_once_with(self.worker, "replacement")

        for i in (0, 2):
            self.assertEqual(result["segments"][i], parent["segments"][i])
        for path, contents in before.items():
            self.assertEqual(path.read_bytes(), contents)
        output = config.OUTPUTS_DIR / result["local_file"]
        self.assertNotEqual(output, original)
        self.assertAlmostEqual(media.probe_media(output, "video")["duration"], 30, delta=.001)
        old, new = self._colors(original), self._colors(output)
        self.assertEqual(len(new), 720 * 3)
        self.assertEqual(new[:240*3], old[:240*3])
        self.assertEqual(new[480*3:], old[480*3:])
        self.assertEqual(old[240*3:480*3], bytes(240 * 3))
        self.assertEqual(new[240*3:480*3], bytes((0, 1, 0)) * 240)
