"""An unusable candidate must remain downloadable without another GPU job."""
import io
from unittest.mock import patch

from PIL import Image

from h3_studio import config, jobs
from tests.studio_test_case import StudioTestCase


def image_bytes(fmt="PNG"):
    data = io.BytesIO()
    Image.new("RGB", (12, 18), "teal").save(data, format=fmt)
    return data.getvalue()


class TestImageDownload(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.job = {
            "id": "portrait", "status": "downloading", "engine": "sdxl", "mode": "image", "task": "T2I",
            "remote_output": {"filename": "original.png", "type": "output", "subfolder": "H3ColabStudio"},
            "batch_id": "batch", "batch_index": 2, "batch_count": 3, "atomic_output": True,
            "colab_url": "https://worker.invalid",
        }
        config.save_json(config.JOBS_PATH, [self.job])
        self.output = config.OUTPUTS_DIR / "portrait.png"
        self.partial = config.OUTPUTS_DIR / "portrait.png.part"
        self.payload = image_bytes()
        mock = patch.object(jobs, "COMFY", spec=jobs.COMFY)
        self.remote = mock.start()
        self.addCleanup(mock.stop)
        self.remote.download_view.side_effect = lambda url, info, dest: dest.write_bytes(self.payload)
        # Keep actual transitions and file locking while completing each download synchronously.
        transfer = patch.object(jobs, "_start_transfer", side_effect=lambda job: jobs._download_worker(job["id"]))
        transfer.start()
        self.addCleanup(transfer.stop)

    def test_late_worker_after_job_deleted_does_not_download_or_recreate_it(self):
        config.save_json(config.JOBS_PATH, [])
        jobs._download_worker(self.job["id"])
        self.remote.download_view.assert_not_called()
        self.assertFalse(jobs.list_jobs())

    def test_invalid_success_response_then_retry_downloads_same_candidate(self):
        self.payload = b"<html>temporary worker error</html>"
        with self.assertLogs(jobs.logger, level="WARNING"):
            jobs.recover_jobs()
        failed = jobs._get_job("portrait")
        self.assertEqual(failed["status"], "error")
        self.assertIn("重试下载", failed["error"])
        self.assertEqual(failed["remote_output"], self.job["remote_output"])
        self.assertNotIn("local_file", failed)
        self.assertFalse(self.output.exists() or self.partial.exists())

        self.payload = image_bytes()
        jobs.retry_job("portrait")
        done, = jobs.list_jobs()
        self.assertEqual((done["id"], done["batch_id"], done["batch_index"]), ("portrait", "batch", 2))
        self.assertEqual(done["status"], "done")
        self.assertNotIn("error", done)
        self.assertEqual(self.output.read_bytes(), self.payload)
        self.assertFalse(self.partial.exists())
        self.assertEqual(self.remote.download_view.call_count, 2)
        self.remote.download_view.assert_called_with(self.job["colab_url"], self.job["remote_output"], self.partial)
        self.remote.queue_prompt.assert_not_called()
        asset = jobs.save_output_to_library(done["id"], character=True)
        self.assertEqual((asset["width"], asset["height"]), (12, 18))

    def test_image_headers_alone_cannot_publish_truncated_png_or_jpeg(self):
        for data in (image_bytes()[:-12], image_bytes("JPEG")[:-2]):
            with self.subTest(length=len(data)):
                with Image.open(io.BytesIO(data)) as photo:
                    self.assertEqual(photo.size, (12, 18))
                self.payload = data
                with self.assertRaisesRegex(ValueError, "重试下载"):
                    jobs._download_file(self.job, self.output)
                self.assertFalse(self.output.exists() or self.partial.exists())

    def test_restart_redownloads_damaged_image_even_if_previously_renamed(self):
        self.output.write_bytes(b"not a picture")
        with self.assertLogs(jobs.logger, level="WARNING"):
            jobs.recover_jobs()
        self.assertEqual(jobs._get_job("portrait")["status"], "done")
        self.assertEqual(self.output.read_bytes(), self.payload)
        self.remote.download_view.assert_called_once()
        self.remote.queue_prompt.assert_not_called()

    def test_restart_reuses_decodable_image(self):
        self.output.write_bytes(self.payload)
        jobs.recover_jobs()
        self.assertEqual(jobs._get_job("portrait")["status"], "done")
        self.remote.download_view.assert_not_called()
        self.remote.queue_prompt.assert_not_called()
