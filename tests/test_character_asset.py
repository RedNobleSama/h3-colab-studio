"""Generated images are reusable, independent references in the local library."""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from PIL import Image

from h3_studio import config, jobs, server
from tests.studio_test_case import StudioTestCase


class TestCharacterAsset(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.job = dict(id="abcdef-portrait", status="done", mode="image", engine="sdxl",
                        task="T2I", local_file="portrait.png")
        self.job_id = self.job["id"]
        self.source = config.OUTPUTS_DIR / self.job["local_file"]
        Image.new("RGB", (32, 48), "blue").save(self.source)
        config.save_json(config.JOBS_PATH, [self.job])

    def test_ordinary_and_character_imports_share_a_standalone_copy(self):
        original = self.source.read_bytes()
        asset = jobs.save_output_to_library(self.job_id)
        self.assertEqual(asset["source_job_id"], self.job_id)
        self.assertEqual(asset["name"], "sdxl_t2i_abcdef.png")
        self.assertEqual(asset, jobs.save_output_to_library(self.job_id, character=True))
        self.assertEqual(asset, jobs.save_output_to_library(self.job_id))
        self.assertEqual(jobs.list_assets(), [asset])
        jobs.delete_job(self.job_id)
        self.assertFalse(self.source.exists())
        self.assertEqual(jobs.get_asset(asset["id"]), asset)
        self.assertEqual((config.LIBRARY_DIR / asset["file"]).read_bytes(), original)
        self.assertTrue((config.THUMBS_DIR / asset["thumb"]).is_file())
        _, chosen, task, _ = jobs.resolve_video_inputs(
            {"mode": "ref", "character_id": asset["id"], "prompt": "转身看向窗外"}
        )
        self.assertEqual(task, "Ref2VA")
        self.assertTrue(chosen["image"][0]["character"])
        self.assertEqual(chosen["image"][0]["local_path"], str(config.LIBRARY_DIR / asset["file"]))

    def test_deleted_or_missing_copy_is_recreated(self):
        first = jobs.save_output_to_library(self.job_id, character=True)
        jobs.delete_asset(first["id"])
        second = jobs.save_output_to_library(self.job_id, character=True)
        self.assertNotEqual(first["id"], second["id"])
        (config.LIBRARY_DIR / second["file"]).unlink()
        third = jobs.save_output_to_library(self.job_id, character=True)
        self.assertNotEqual(second["id"], third["id"])
        self.assertEqual((config.LIBRARY_DIR / third["file"]).read_bytes(), self.source.read_bytes())
        self.assertEqual(jobs.save_output_to_library(self.job_id), third)

    def test_legacy_import_requires_matching_bytes_and_name(self):
        label = "sdxl_t2i_abcdef.png"
        prior = jobs.add_asset_bytes(label, self.source.read_bytes())
        unrelated = jobs.add_asset_bytes("other.png", self.source.read_bytes())
        other_file = self.data_dir / "different.png"
        Image.new("RGB", (32, 48), "red").save(other_file)
        collision = jobs.add_asset_bytes(label, other_file.read_bytes())
        expected = dict(prior, source_job_id=self.job_id)
        self.assertEqual(jobs.save_output_to_library(self.job_id, character=True), expected)
        self.assertEqual(jobs.list_assets(), [collision, unrelated, expected])
        other_job = dict(self.job, id="abcdef-other")
        config.save_json(config.JOBS_PATH, [self.job, other_job])
        other_asset = jobs.save_output_to_library(other_job["id"], character=True)
        self.assertEqual(other_asset["source_job_id"], other_job["id"])
        self.assertNotEqual(expected["id"], other_asset["id"])
        uploaded = jobs.add_asset_bytes(label, self.source.read_bytes())
        self.assertEqual(jobs.save_output_to_library(self.job_id), expected)
        self.assertEqual(jobs.get_asset(uploaded["id"]), uploaded)

    def test_remote_id_cannot_change_the_lock_path(self):
        remote_id = "bad/../../unexpected"
        config.save_json(config.JOBS_PATH, [dict(self.job, id=remote_id)])
        asset = jobs.save_output_to_library(remote_id, character=True)
        self.assertEqual(asset["source_job_id"], remote_id)
        self.assertEqual(asset, jobs.save_output_to_library(remote_id))
        self.assertFalse(any(path.is_dir() for path in config.TMP_DIR.iterdir()))
        self.assertFalse((self.data_dir / "unexpected.lock").exists())

    def test_simultaneous_imports_create_one_image_and_thumbnail(self):
        def save(index):
            return jobs.save_output_to_library(self.job_id, character=bool(index % 2))

        with ThreadPoolExecutor(max_workers=6) as pool:
            assets = list(pool.map(save, range(12)))
        self.assertEqual(assets, [assets[0]] * len(assets))
        self.assertEqual(jobs.list_assets(), [assets[0]])
        self.assertEqual(len(list(config.LIBRARY_DIR.glob("*.png"))), 1)
        self.assertEqual(len(list(config.THUMBS_DIR.glob("*.jpg"))), 1)

    def test_character_needs_completed_local_image(self):
        other = self.data_dir / "outside.png"
        other.write_bytes(self.source.read_bytes())
        (config.OUTPUTS_DIR / "video.mp4").write_bytes(b"clip")
        for changes in (dict(status="running"), dict(status="error"), dict(status="cancelled"),
                        dict(mode="ref"), dict(local_file="video.mp4"), dict(local_file=None),
                        dict(local_file="missing.png"), dict(local_file="../outside.png")):
            with self.subTest(**changes):
                config.save_json(config.JOBS_PATH, [dict(self.job, **changes)])
                with self.assertRaises(ValueError):
                    jobs.save_output_to_library(self.job_id, character=True)
        self.assertFalse(jobs.list_assets())

    def test_route_accepts_empty_body_and_validates_character(self):
        video = dict(id="video", mode="text", task="T2V", status="done", local_file="out.mp4")
        (config.OUTPUTS_DIR / video["local_file"]).write_bytes(b"clip")
        config.save_json(config.JOBS_PATH, [self.job, video])
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        connection = HTTPConnection(*httpd.server_address, timeout=3)
        self.addCleanup(connection.close)

        def post(job_id, body=None, status=200):
            connection.request("POST", f"/api/jobs/{job_id}/to-library", json.dumps(body) if body else None)
            response = connection.getresponse()
            content = json.load(response)
            self.assertEqual(response.status, status, content)
            self.assertEqual(content["ok"], status == 200)
            return content.get("asset")

        asset = post(self.job_id, {"character": True})
        self.assertEqual(asset, post(self.job_id))
        post(self.job_id, {"character": "false"}, status=400)
        post("unknown", {"character": True}, status=400)
        post("video", {"character": True}, status=400)
        with patch.object(jobs, "probe_media", return_value={"width": 64, "height": 64}), \
                patch.object(jobs, "make_thumbnail", return_value=False):
            self.assertEqual(post("video")["kind"], "video")
