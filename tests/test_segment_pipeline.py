"""Exercise sequential H3 submission and local rendering with a fake remote worker."""
import json
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from h3_studio import jobs, media
from tests.studio_test_case import StudioTestCase

WORKER = "https://worker.invalid"


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
class TestSegmentPipeline(StudioTestCase):
    def _clip(self, name: str, video: str, tone: float = 0) -> Path:
        path = self.data_dir / name
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", video]
        if tone:
            cmd += ["-f", "lavfi", "-i", f"sine=f=440:r=44100:d={tone}", "-c:a", "aac"]
        subprocess.run(cmd + ["-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True, timeout=10)
        return path

    def _generate(self, *, extend: bool) -> None:
        # Only frames beyond the planned eight seconds are blue. They must
        # appear in neither the next segment's reference nor the final cut.
        self._clip("part1.mp4", "color=red:s=480x480:r=24:d=8.25,"
                   "drawbox=color=blue:t=fill:enable='gte(t,8)'", tone=8.25)
        self._clip("part2.mp4", "color=lime:s=480x480:r=24:d=7.95", tone=7.95)
        req = {"mode": "text", "prompt": "demo", "seconds": 16, "resolution": "480p",
               "aspect": "1:1", "segmented": True, "colab_url": WORKER}
        if extend:
            src = self._clip("original.mp4", "color=blue:s=96x96:r=24:d=1")
            asset = jobs.add_asset_file(src)
            req.update(mode="ref", tray=[{"id": asset["id"], "extend": True}])

        uploads = {}

        def upload(url, path, remote_name, **kw):
            self.assertEqual(url, WORKER)
            name = f"uploaded-{len(uploads)}{path.suffix}"
            uploads[name] = shutil.copyfile(path, self.data_dir / name)
            return name

        def history(url, prompt_id):
            self.assertEqual(url, WORKER)
            output = {"filename": f"{prompt_id}.mp4", "type": "output"}
            return {"outputs": {"sv": {"videos": [output]}}}

        with patch.object(jobs, "COMFY", spec=jobs.COMFY) as remote:
            remote.get_queue.return_value = {"queue_running": [], "queue_pending": []}
            remote.queue_prompt.side_effect = ["part1", "part2"]
            remote.get_history.side_effect = history
            remote.upload_file.side_effect = upload
            remote.download_view.side_effect = lambda url, info, dest: shutil.copyfile(
                self.data_dir / info["filename"], dest
            )
            job = jobs.submit_video_job(req)
            self.assertEqual(job["segment_index"], 0)
            self.assertEqual([s["frames"] for s in job["segments"]], [192, 192])
            self.assertEqual(remote.queue_prompt.call_count, 1)

            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                records = jobs.refresh_jobs(job_id=job["id"])
                self.assertEqual([j["id"] for j in records], [job["id"]])
                result = records[0]
                if result["status"] in ("error", "done", "cancelled") or result.get("sync_error"):
                    break
                time.sleep(0.02)
            else:
                self.fail(f"Timed out waiting for the pipeline: {jobs.list_jobs()}")

            self.assertEqual(result["status"], "done", result)
            self.assertEqual(result["segment_index"], 1)
            self.assertEqual([s["prompt_id"] for s in result["segments"]], ["part1", "part2"])
            self.assertEqual(remote.queue_prompt.call_count, 2)
            self.assertEqual(remote.download_view.call_count, 2)
            first, second = (call.args[1] for call in remote.queue_prompt.call_args_list)
            self.assertEqual("mc" in first, extend)
            self.assertIn("mc", second)
            self.assertIn("mt", second)
            self.assertEqual(len(uploads), 4 if extend else 2)
            tail = uploads[second["ev"]["inputs"]["file"]]
            frame = uploads[second["ri0"]["inputs"]["image"]]

        self.assertAlmostEqual(media.probe_media(tail, "video")["duration"], 3, delta=0.05)
        with Image.open(frame) as image:
            red, _, blue = image.convert("RGB").getpixel((0, 0))
        self.assertGreater(red, blue)

        output = jobs.OUTPUTS_DIR / result["local_file"]
        streams = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_streams", "-of", "json", str(output),
        ], timeout=10))["streams"]
        video, audio = streams
        duration = 17 if extend else 16
        self.assertEqual((video["width"], video["height"]), (480, 480))
        self.assertEqual(int(video["nb_frames"]), duration * 24)
        self.assertEqual((audio["sample_rate"], audio["channels"]), ("48000", 2))
        for stream in streams:
            self.assertAlmostEqual(float(stream["duration"]), duration, delta=0.001)

    def test_segmented_text(self) -> None:
        self._generate(extend=False)

    def test_segmented_extension_includes_source_once(self) -> None:
        self._generate(extend=True)
