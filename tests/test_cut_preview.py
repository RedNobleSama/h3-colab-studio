"""Local cut previews use only the approved timeline and the selected saved take."""
import copy
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import shutil
import subprocess
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from PIL import Image

from h3_studio import config, cut_preview, server
from tests.studio_test_case import StudioTestCase


class TestCutPreview(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(cut_preview._jpeg.cache_clear)
        self.job = dict(status="review", segmented=True, segment_index=1, width=64, height=64, segments=[
            dict(file="earlier.mp4", frames=12),
            dict(file="take.mp4", frames=24, versions=[dict(file="older.mp4")]),
        ])
        for name in ("earlier.mp4", "take.mp4", "older.mp4", "other.mp4"):
            (config.OUTPUTS_DIR / name).write_bytes(b"fixture")

    def test_only_active_review_and_its_own_saved_takes_are_allowed(self):
        with patch.object(cut_preview, "_jpeg") as decode:
            for case in (dict(status="done"), dict(status="cancelled"), dict(segmented=False),
                         dict(segment_index=0), dict(segments=[]), dict(width=-1)):
                with self.subTest(case=case), self.assertRaises(ValueError):
                    cut_preview.render(dict(self.job, **case), 1, "take.mp4", "end")
            for index, name, slot in ((True, "take.mp4", "start"), (0, "earlier.mp4", "start"),
                                      (1, "other.mp4", "end"), (1, "earlier.mp4", "previous"),
                                      (1, "../take.mp4", "end"), (1, "take.mp4", "raw"), (1, None, "end")):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    cut_preview.render(self.job, index, name, slot)
            (config.OUTPUTS_DIR / "link.mp4").symlink_to(config.OUTPUTS_DIR / "other.mp4")
            self.job["segments"][1]["versions"] += [dict(file="link.mp4"), dict(file="../take.mp4")]
            for name in ("link.mp4", "../take.mp4"):
                with self.assertRaises(ValueError):
                    cut_preview.render(self.job, 1, name, "start")
            decode.assert_not_called()

    def test_first_clip_can_only_read_an_existing_extension_source(self):
        job = dict(self.job, segment_index=0)
        with self.assertRaises(ValueError):
            cut_preview.render(job, 0, "earlier.mp4", "previous")
        job["extend"] = {"source_id": "source", "frames": 89}
        with self.assertRaises(ValueError):
            cut_preview.render(job, 0, "earlier.mp4", "previous")
        config.save_json(config.ASSETS_PATH, [dict(id="source", file="source.mp4", kind="video")])
        path = config.LIBRARY_DIR / "source.mp4"
        path.write_bytes(b"original")
        with patch.object(cut_preview, "_jpeg", return_value=b"preview") as decode:
            self.assertEqual(cut_preview.render(job, 0, "earlier.mp4", "previous"), b"preview")
            self.assertEqual(decode.call_args.args[:4], (path, 88, 64, 64))

    def test_http_routes_only_return_local_jpegs_in_the_right_phase(self):
        name = "旧版 & 1.mp4"
        (config.OUTPUTS_DIR / name).write_bytes(b"take")
        self.job["segments"][1]["versions"].append(dict(file=name))
        config.save_json(config.JOBS_PATH, [dict(self.job, id="series")])
        query = urlencode(dict(index=1, file=name, slot="end"))
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
            thread.start()
            conn = HTTPConnection(*httpd.server_address, timeout=3)

            def fetch(params, endpoint="cut-preview?"):
                conn.request("GET", "/api/jobs/series/" + endpoint + params)
                res = conn.getresponse()
                return res, res.read()

            try:
                with patch.object(cut_preview, "_jpeg", return_value=b"jpeg") as decode:
                    res, body = fetch(query)
                    self.assertEqual((res.status, body), (200, b"jpeg"))
                    self.assertEqual(res.getheader("Content-Type"), "image/jpeg")
                    self.assertEqual(res.getheader("Cache-Control"), "no-store")
                    self.assertEqual(decode.call_args.args[:2], (config.OUTPUTS_DIR / name, 23))
                    for invalid in ("", query + "&slot=start", query.replace("index=1", "index=-1"),
                                    "index=1&file=other.mp4&slot=end"):
                        self.assertEqual(fetch(invalid)[0].status, 400)
                    self.assertEqual(fetch("", "seams.jpg")[0].status, 400)
                    config.save_json(config.JOBS_PATH, [dict(self.job, id="series", status="done")])
                    self.assertEqual(fetch(query)[0].status, 400)
                    decode.assert_called_once()
                    sample = io.BytesIO()
                    Image.new("RGB", (64, 64)).save(sample, "JPEG")
                    decode.return_value = sample.getvalue()
                    res, body = fetch("", "seams.jpg")
                    self.assertEqual(res.status, 200)
                    self.assertEqual(res.getheader("Content-Type"), "image/jpeg")
                    self.assertEqual(res.getheader("Cache-Control"), "no-store")
                    with Image.open(io.BytesIO(body)) as sheet:
                        self.assertEqual(sheet.format, "JPEG")
                    self.assertEqual(fetch("", "seamsXjpg")[0].status, 404)
            finally:
                conn.close()
                httpd.shutdown()
                thread.join()

    def _make(self, name, color):
        source = (f"color={color}:s=96x64:r=24:d=2,drawbox=color=lime:t=fill:enable='eq(n,11)',"
                  "drawbox=color=blue:t=fill:enable='gte(n,24)'")
        subprocess.run(["ffmpeg", "-y", "-nostdin", "-v", "error", "-f", "lavfi", "-i", source,
                        "-c:v", "libx264", "-threads", "1", str(config.OUTPUTS_DIR / name)],
                       check=True, timeout=10)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_local_stills_match_visible_cuts_not_surplus_frames(self):
        self._make("earlier.mp4", "red")
        self._make("take.mp4", "red")
        self._make("older.mp4", "blue")
        original = copy.deepcopy(self.job)

        def channel(name, slot):
            with Image.open(io.BytesIO(cut_preview.render(self.job, 1, name, slot))) as frame:
                self.assertEqual(frame.format, "JPEG")
                self.assertEqual(frame.size, (64, 64))
                color = frame.getpixel((32, 32))
                return color.index(max(color))

        self.assertEqual(channel("take.mp4", "previous"), 1)
        self.assertEqual(channel("take.mp4", "start"), 0)
        self.assertEqual(channel("take.mp4", "end"), 0)
        self.assertEqual(channel("older.mp4", "start"), 2)
        self.assertEqual(channel("older.mp4", "previous"), 1)
        self.assertEqual(self.job, original)
        # Replacement invalidates the in-memory preview even at the same path.
        self._make("take.mp4", "blue")
        self.assertEqual(channel("take.mp4", "start"), 2)
        self.job.update(width=1280, height=720)
        with Image.open(io.BytesIO(cut_preview.render(self.job, 1, "take.mp4", "end"))) as frame:
            self.assertEqual(frame.size, (640, 360))
        self.job["segments"][1]["frames"] = 55
        with self.assertRaises(ValueError):
            cut_preview.render(self.job, 1, "take.mp4", "end")

    def test_sheet_validates_all_current_segments_before_decoding(self):
        job = dict(self.job, status="done")
        first, second = job["segments"]
        (config.OUTPUTS_DIR / "link.mp4").symlink_to(config.OUTPUTS_DIR / "other.mp4")
        with patch.object(cut_preview, "_jpeg") as decode:
            for case in (dict(status="review"), dict(status="queued"), dict(segmented=False),
                         dict(segments=[first]), dict(segments=[first] * 100), dict(extend={"frames": False}),
                         dict(width=0), dict(width=2**24), dict(height=123), dict(height="256")):
                with self.subTest(case=case), self.assertRaises(ValueError):
                    cut_preview.sheet(dict(job, **case))
            for item in (None, {}, dict(second, frames=0), dict(second, frames=2**24),
                         dict(second, file="missing.mp4"), dict(second, file="../take.mp4"),
                         dict(second, file="link.mp4")):
                with self.subTest(item=item), self.assertRaises(ValueError):
                    cut_preview.sheet(dict(job, segments=[first, item]))
            decode.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_sheet_matches_selected_cuts_and_includes_extension_in_clock(self):
        self._make("earlier.mp4", "red")
        self._make("take.mp4", "red")
        self._make("other.mp4", "blue")
        # The old version is unreadable. The extension has already been deleted.
        job = dict(self.job, status="done", extend={"frames": 89, "source_id": "deleted"})
        job["segments"].append(dict(file="other.mp4", frames=24))
        original = copy.deepcopy(job)
        files = set(config.OUTPUTS_DIR.iterdir())
        for width, height in ((160, 90), (90, 160)):
            request = dict(job, width=width, height=height)
            draw = cut_preview.ImageDraw.ImageDraw
            with patch.object(draw, "text", autospec=True, side_effect=draw.text) as text, \
                    patch.object(subprocess, "run", wraps=subprocess.run) as run:
                data = cut_preview.sheet(request)
                self.assertEqual(cut_preview.sheet(request), data)
                self.assertEqual(run.call_count, 4)
                labels = [call.args[2] for call in text.call_args_list]
                self.assertIn("00:04.208", labels)
                self.assertIn("00:05.208", labels)
            with Image.open(io.BytesIO(data)) as sheet:
                self.assertEqual(sheet.format, "JPEG")
                left, right = sheet.width // 4, sheet.width * 3 // 4
                top, bottom = sheet.height // 3, sheet.height * 4 // 5
                for x, y, channel in ((left, top, 1), (right, top, 0), (left, bottom, 0), (right, bottom, 2)):
                    pixel = sheet.getpixel((x, y))
                    self.assertGreater(pixel[channel], 200)
                    self.assertEqual(pixel.index(max(pixel)), channel)
        self.assertEqual(job, original)
        self.assertEqual(set(config.OUTPUTS_DIR.iterdir()), files)
