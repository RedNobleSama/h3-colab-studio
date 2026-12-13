"""Exercise local extension processing with real media and no remote GPU."""
import shutil
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from h3_studio import jobs, media
from tests.studio_test_case import StudioTestCase


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
class TestVideoRecovery(StudioTestCase):
    @staticmethod
    def _make_clip(path: Path, color: str, size: int, *, audio: bool, seconds: int = 1) -> None:
        command = [
            "ffmpeg", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}x{size}:r=24:d={seconds}",
        ]
        if audio:
            command += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}", "-c:a", "aac"]
        command += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
        subprocess.run(command, check=True, timeout=10)

    def test_silent_source_and_generated_extension_keep_both_outputs(self) -> None:
        source = self.data_dir / "source.mp4"
        extension = self.data_dir / "extension.mp4"
        self._make_clip(source, "blue", 96, audio=False)
        self._make_clip(extension, "green", 480, audio=True, seconds=4)
        asset = jobs.add_asset_file(source)
        self.assertFalse(asset["has_audio"])

        def upload(url, path, remote_name, **kwargs):
            self.assertTrue(path.is_file())
            self.assertGreater(path.stat().st_size, 0)
            return remote_name

        with patch.object(jobs, "COMFY", spec=jobs.COMFY) as remote:
            remote.upload_file.side_effect = upload
            remote.queue_prompt.return_value = "test-extension"
            remote.get_queue.return_value = {"queue_running": [], "queue_pending": []}
            remote.get_history.return_value = {
                "outputs": {"sv": {"videos": [{"filename": extension.name, "type": "output"}]}},
            }
            remote.download_view.side_effect = lambda url, info, dest: shutil.copyfile(extension, dest)

            job = jobs.submit_video_job({
                "colab_url": "https://worker.invalid",
                "mode": "ref",
                "prompt": "Continue the scene.",
                "seconds": 4,
                "tray": [{"id": asset["id"], "extend": True}],
                "aspect": "auto",
                "resolution": "480p",
            })
            self.assertEqual(job["status"], "queued")
            self.assertEqual(remote.upload_file.call_count, 2)  # last frame and motion context
            jobs.refresh_jobs(job["id"])
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                result = jobs.list_jobs()[0]
                if result["status"] not in jobs.ACTIVE_STATES:
                    break
                time.sleep(0.01)
            else:
                self.fail(f"Extension worker did not finish: {jobs.list_jobs()}")
            self.assertEqual(result["status"], "done", result.get("error"))
            remote.queue_prompt.assert_called_once()
            remote.download_view.assert_called_once()

        clip = jobs.OUTPUTS_DIR / result["clip_file"]
        full = jobs.OUTPUTS_DIR / result["local_file"]
        self.assertNotEqual(full, clip)
        self.assertEqual(clip.read_bytes(), extension.read_bytes())
        for path, expected_seconds in ((clip, 4.0), (full, 5.0)):
            with self.subTest(output=path.name):
                metadata = media.probe_media(path, "video")
                self.assertEqual((metadata["width"], metadata["height"]), (480, 480))
                self.assertTrue(metadata["has_audio"])
                self.assertAlmostEqual(metadata["duration"], expected_seconds, delta=0.1)
