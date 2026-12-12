"""Offline character profiles belong to a real library image, not its generation job."""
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


class TestCharacterProfile(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.source = config.OUTPUTS_DIR / "portrait.png"
        Image.new("RGB", (30, 45), "orange").save(self.source)
        job = dict(id="sd-portrait", status="done", mode="image", engine="sdxl",
                   task="T2I", local_file=self.source.name)
        config.save_json(config.JOBS_PATH, [job])
        self.asset = jobs.save_output_to_library(job["id"], character=True)
        self.aid = self.asset["id"]
        self.path = config.LIBRARY_DIR / self.asset["file"]

    def test_profile_survives_reuse_and_source_deletion_and_is_optional(self):
        self.assertNotIn("character_profile", self.asset)
        self.assertEqual(jobs.save_output_to_library("sd-portrait"), self.asset)
        named = jobs.set_character_profile(self.aid, "  小夏  ", "  黑色短发，浅蓝围巾  ")
        expected = dict(self.asset, character_profile={"name": "小夏", "description": "黑色短发，浅蓝围巾"})
        self.assertEqual(named, expected)
        self.assertEqual(jobs.save_output_to_library("sd-portrait", character=True), named)
        original = self.source.read_bytes()
        jobs.delete_job("sd-portrait")
        self.assertEqual(jobs.get_asset(self.aid), named)
        renamed = jobs.set_character_profile(self.aid, "夏")
        self.assertEqual(renamed["character_profile"], {"name": "夏", "description": ""})
        for _ in range(2):
            self.assertEqual(jobs.remove_character_profile(self.aid), self.asset)
        self.assertEqual(jobs.list_assets(), [self.asset])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue((config.THUMBS_DIR / self.asset["thumb"]).is_file())

    def test_rejected_changes_leave_the_original_profile_intact(self):
        saved = jobs.set_character_profile(self.aid, " 人" + "物" * 39 + " ", "蓝" * 300 + " ")
        self.assertEqual(len(saved["character_profile"]["name"]), 40)
        self.assertEqual(len(saved["character_profile"]["description"]), 300)
        for name, description in (("", ""), ("　 ", ""), (None, ""), (1, ""), ("名" * 41, ""),
                                  ("小蓝", "蓝" * 301), ("小蓝", None), ("小蓝", ["短发"])):
            with self.subTest(name=name, description=description), self.assertRaises(ValueError):
                jobs.set_character_profile(self.aid, name, description)
        for marker in ("@图片1", "@圖片 1", "@视频2", "@音訊3", "@imAGE 10", "<Picture 2>", "<Audio 3>",
                       "<VIDEO 1>", "<Subject 4>", "＠图片１", "\r\n", "\n", "\u2028", "\x00"):
            injected = f"小蓝{marker}短发"
            with self.subTest(marker=marker):
                with self.assertRaises(ValueError):
                    jobs.set_character_profile(self.aid, "小蓝", injected)
                with self.assertRaises(ValueError):
                    jobs.set_character_profile(self.aid, injected)
        self.assertEqual(jobs.get_asset(self.aid), saved)

    def test_only_decodable_library_images_can_hold_profiles(self):
        (config.LIBRARY_DIR / "damaged.png").write_bytes(b"damaged image")
        for fields in (dict(kind="video"), dict(kind="audio"), dict(file="missing.png"),
                       dict(file="../outputs/portrait.png"), dict(file="damaged.png")):
            asset = dict(self.asset, **fields)
            config.save_json(config.ASSETS_PATH, [asset])
            with self.subTest(**fields):
                with self.assertRaises(ValueError):
                    jobs.set_character_profile(self.aid, "小夏")
                with self.assertRaises(ValueError):
                    jobs.remove_character_profile(self.aid)
            self.assertEqual(jobs.list_assets(), [asset])

    def test_concurrent_updates_preserve_other_assets(self):
        ids = [jobs.add_asset_file(self.source)["id"] for _ in range(8)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            saved = list(pool.map(jobs.set_character_profile, ids, ids))
        self.assertEqual(jobs.list_assets(), [*reversed(saved), self.asset])

    def test_image_removed_during_validation_is_not_restored(self):
        def remove_during_probe(path, kind):
            config.save_json(config.ASSETS_PATH, [])
            path.unlink()

        with patch.object(jobs, "probe_media", side_effect=remove_during_probe), self.assertRaises(ValueError):
            jobs.set_character_profile(self.aid, "小夏")
        self.assertEqual(jobs.list_assets(), [])

    def test_http_profile_crud_is_separate_from_image_deletion(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        connection = HTTPConnection(*httpd.server_address, timeout=3)
        self.addCleanup(connection.close)

        def request(method, path, body=None, status=200):
            connection.request(method, path, None if body is None else json.dumps(body))
            response = connection.getresponse()
            payload = json.load(response)
            self.assertEqual(response.status, status, payload)
            self.assertEqual(payload["ok"], status == 200, payload)
            return payload

        asset_url = f"/api/assets/{self.aid}"
        url = f"{asset_url}/character"
        first = request("POST", url, {"name": " 小雨 "})["asset"]
        self.assertEqual(first["character_profile"], {"name": "小雨", "description": ""})
        updated = request("POST", url, {"name": "小雨", "description": "扎双马尾 "})["asset"]
        self.assertEqual(updated["character_profile"]["description"], "扎双马尾")
        for bad in ([], {}, {"name": " "}, {"name": "雨", "description": "同 @图片2"}):
            request("POST", url, bad, status=400)
        request("POST", "/api/assets/unknown/character", {"name": "雨"}, status=400)
        self.assertEqual(request("GET", "/api/assets")["assets"], [updated])
        for _ in range(2):
            self.assertEqual(request("DELETE", url)["asset"], self.asset)
        self.assertEqual(request("GET", "/api/assets")["assets"], [self.asset])
        self.assertTrue(self.path.is_file())
        request("DELETE", asset_url)
        self.assertFalse(self.path.exists())
        request("DELETE", url, status=400)
