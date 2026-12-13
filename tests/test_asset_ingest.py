"""Stream local Web and CLI imports without buffering entire video files."""
import filecmp
import io
import json
import shutil
import socket
import subprocess
import threading
import tracemalloc
import unittest
import wave
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from h3_studio import config, jobs, server
from tests.studio_test_case import StudioTestCase


class TestLibraryIngest(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.image = self.data_dir / "portrait.png"
        Image.new("RGB", (64, 64), "green").save(self.image)

    def _client(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(httpd.server_close)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)
        conn = HTTPConnection(*httpd.server_address, timeout=10)
        self.addCleanup(conn.close)
        return conn

    def test_local_file_and_stream_leave_next_body_alone(self):
        with patch.object(Path, "read_bytes", side_effect=AssertionError("buffered entire file")):
            original = jobs.add_asset_file(self.image)
        data = self.image.read_bytes()
        body = io.BytesIO(data + b"next")
        copy = jobs.add_asset_stream("copy.png", body, len(data))
        self.assertEqual(body.read(), b"next")
        self.assertEqual(jobs.list_assets(), [copy, original])
        self.assertEqual(copy["size_bytes"], len(data))
        self.assertEqual((config.LIBRARY_DIR / copy["file"]).read_bytes(), data)

    def test_short_body_and_index_failure_do_not_leave_partial_files(self):
        original = jobs.add_asset_file(self.image)
        before = set(config.LIBRARY_DIR.rglob("*"))
        with self.assertRaisesRegex(ValueError, "不完整"):
            jobs.add_asset_stream("cut.mp4", io.BytesIO(b"partial"), 1024)
        with patch.object(jobs, "save_json", side_effect=OSError("disk full")), self.assertRaises(OSError):
            jobs.add_asset_file(self.image)
        self.assertEqual(jobs.list_assets(), [original])
        self.assertEqual(set(config.LIBRARY_DIR.rglob("*")), before)

    def test_track_checks_for_existing_and_legacy_library_records(self):
        with patch.object(jobs, "probe_media") as probe:
            for asset in (dict(kind="image"), dict(kind="video", width=64, has_audio=False),
                          dict(kind="audio", has_audio=True)):
                jobs.validate_media_tracks(asset)
            for asset in (dict(kind="audio", has_audio=False), dict(kind="video", width=None),
                          dict(kind="video", width=0), dict(kind="video", file="../other.mp4")):
                with self.subTest(asset=asset), self.assertRaises(ValueError):
                    jobs.validate_media_tracks(asset)
            probe.assert_not_called()
            clip = config.LIBRARY_DIR / "legacy.mp4"
            clip.touch()
            probe.return_value = {"width": 64}
            jobs.validate_media_tracks({"kind": "video", "file": clip.name})
            probe.assert_called_once_with(clip, "video", local_only=True)

    @unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg")
    def test_reject_audio_only_video_and_silent_audio_before_creating_thumbnails(self):
        clip = self.data_dir / "silent.mp4"
        voice = self.data_dir / "voice.m4a"
        for path, spec in ((clip, "color=green:s=64x64:d=1"), (voice, "sine=d=1")):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", spec,
                            "-threads", "1", str(path)], check=True, timeout=10)
        video = jobs.add_asset_file(clip)
        audio = jobs.add_asset_file(voice)
        self.assertFalse(video["has_audio"])
        self.assertTrue(audio["has_audio"])
        before = set(config.LIBRARY_DIR.rglob("*"))
        with patch.object(jobs, "make_thumbnail") as thumbnail:
            with self.assertRaisesRegex(ValueError, "视频轨道"):
                jobs.add_asset_file(voice, filename="voice.mp4")
            with self.assertRaisesRegex(ValueError, "音轨"):
                jobs.add_asset_file(clip, filename="silent.m4a")
            thumbnail.assert_not_called()
        self.assertEqual(jobs.list_assets(), [audio, video])
        self.assertEqual(set(config.LIBRARY_DIR.rglob("*")), before)

    def test_invalid_lengths_and_interrupted_http_upload(self):
        conn = self._client()
        for headers in ({"Content-Length": "-1"}, {"Content-Length": "0"},
                        {"Transfer-Encoding": "chunked", "Content-Length": "2"},
                        {"Content-Length": "1024"}):
            with self.subTest(headers=headers):
                conn.request("POST", "/api/assets/upload", b"ab", headers)
                if headers.get("Content-Length") == "1024":
                    conn.sock.shutdown(socket.SHUT_WR)
                response = conn.getresponse()
                self.assertEqual(response.status, 400, json.load(response))
                conn.close()
        self.assertEqual(jobs.list_assets(), [])
        self.assertEqual(list(config.LIBRARY_DIR.glob("*.png")), [])
        conn.request("POST", "/api/assets/upload", b"broken image", {"X-Filename": "portrait.png"})
        response = conn.getresponse()
        result = json.load(response)
        self.assertEqual(response.status, 400, result)
        self.assertIn("无法读取素材", result["error"])
        self.assertNotIn(str(config.LIBRARY_DIR), result["error"])
        self.assertEqual(list(config.LIBRARY_DIR.glob("*.png")), [])

    @unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg")
    def test_http_trim_returns_new_asset_and_rejects_out_of_range(self):
        body = io.BytesIO()
        with wave.open(body, "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", ""))
            wav.writeframes(b"\0\0" * (3 * 8000))
        original = jobs.add_asset_bytes("voice.wav", body.getvalue())
        conn = self._client()
        endpoint = f"/api/assets/{original['id']}/trim"
        for end, status in [(4, 400), (3, 200)]:
            conn.request("POST", endpoint, json.dumps({"start": 1, "end": end}))
            response = conn.getresponse()
            result = json.load(response)
            self.assertEqual(response.status, status, result)
            self.assertEqual(result["ok"], status == 200)
        self.assertEqual(result["asset"]["duration"], 2)
        self.assertEqual(jobs.list_assets(), [result["asset"], original])

    @unittest.skipUnless(shutil.which("ffprobe"), "requires ffprobe")
    def test_real_http_upload_has_bounded_peak_and_preserves_all_samples(self):
        path = self.data_dir / "large.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", ""))
            block = bytes(range(256)) * 1024
            for _ in range(64):
                wav.writeframesraw(block)
        size = path.stat().st_size
        self.assertGreater(size, 16 * 2**20)
        conn = self._client()
        conn.connect()
        own_trace = not tracemalloc.is_tracing()
        if own_trace:
            tracemalloc.start()
        try:
            baseline = tracemalloc.get_traced_memory()[0]
            with path.open("rb") as stream:
                conn.request("POST", "/api/assets/upload", stream,
                             {"Content-Length": str(size), "X-Filename": path.name})
                response = conn.getresponse()
                result = json.load(response)
            peak = tracemalloc.get_traced_memory()[1] - baseline
        finally:
            if own_trace:
                tracemalloc.stop()
        if own_trace:
            self.assertLess(peak, 8 * 2**20)
        self.assertEqual(response.status, 200, result)
        item = result["asset"]
        self.assertEqual(item["size_bytes"], size)
        self.assertTrue(filecmp.cmp(path, config.LIBRARY_DIR / item["file"], shallow=False))
        conn.request("GET", "/api/assets")
        self.assertEqual(json.load(conn.getresponse())["assets"], [item])
