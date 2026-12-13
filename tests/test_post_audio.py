"""Post-production audio treatment on isolated local FFmpeg fixtures."""
import io
import json
import os
import shutil
import subprocess
import threading
import unittest
import wave
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from h3_studio import config, jobs, media, portable_videos, postprocess as post, presets, server, soundtrack
from tests.studio_test_case import StudioTestCase


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestPostAudio(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.source = config.OUTPUTS_DIR / "rumble.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "color=s=160x96:r=24:d=2", "-f", "lavfi", "-i", "sine=f=72:d=2",
                    "-c:v", "libx264", "-threads", "1", "-c:a", "aac", self.source)
        self.job = dict(id="film", status="done", mode="text", local_file=self.source.name)
        jobs._record_job(self.job)

    @staticmethod
    def ffmpeg(*args):
        return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], capture_output=True,
                              check=True, timeout=15).stdout

    def preview(self, **settings):
        return post.preview_mix("film", dict(start=0, duration=5, settings=settings))

    def energy(self, wav):
        with wave.open(io.BytesIO(wav)) as f:
            self.assertEqual((f.getnframes(), f.getframerate()), (96000, 48000))
            samples = memoryview(f.readframes(f.getnframes())).cast("h")
            return sum(x * x for x in samples)

    def test_report_bound_to_origin_and_unaffected_by_draft_or_replacement(self):
        opts = post._settings({"original_mode": "mute"})
        post.update_draft("film", {"draft": opts, "revision": 0})
        before = config.JOBS_PATH.read_bytes()
        info = post.prepare("film", {})
        report = post.analyze_audio("film")
        self.assertEqual(info["source_stamp"], report["source_stamp"])
        self.assertEqual(report["recommended"], "clean")
        self.assertGreater(report["low_percent"], 90)
        self.assertNotIn(self.source.name, json.dumps(report))
        self.assertEqual(config.JOBS_PATH.read_bytes(), before)
        self.assertEqual(post.prepare("film", {})["draft"], opts)

        def change(source):
            os.utime(source, (1, 1))
            return report

        with patch.object(soundtrack, "analyze", side_effect=change), self.assertRaisesRegex(ValueError, "已变化"):
            post.analyze_audio("film")

    def test_preview_filters_only_the_source_and_tracks_which_treatment_was_heard(self):
        before = self.source.read_bytes()
        baseline, stamp = self.preview()
        self.assertEqual(self.preview(original_mode="original"), (baseline, stamp))
        clean, clean_stamp = self.preview(original_mode="clean")
        speech, speech_stamp = self.preview(original_mode="speech")
        self.assertEqual(len({stamp, clean_stamp, speech_stamp}), 3)
        self.assertLess(self.energy(clean), self.energy(baseline) * .35)
        self.assertLess(self.energy(speech), self.energy(baseline) * .35)
        with self.assertRaisesRegex(ValueError, "重新试听"):
            post.queued_recipe("film", dict(settings={"original_mode": "clean"}, preview_stamp=stamp))
        recipe = post.queued_recipe("film", dict(settings={"original_mode": "clean"}, preview_stamp=clean_stamp))
        job = post.export_video("film", recipe["settings"], expected_stamp=recipe["stamp"])
        self.assertEqual(job["postprocess"]["original_mode"], "clean")
        clean_file = config.OUTPUTS_DIR / job["local_file"]
        self.assertEqual(job["seconds"], 2)
        self.assertLess(soundtrack.analyze(clean_file)["loudness_lufs"],
                        soundtrack.analyze(self.source)["loudness_lufs"] - 4)

        # A new music track must never be filtered or silenced with the original.
        track = self.data_dir / "bass.wav"
        self.ffmpeg("-f", "lavfi", "-i", "sine=f=72:d=0.25", track)
        added = {"music_id": jobs.add_asset_file(track)["id"], "music_volume": 100}
        mix, _ = self.preview(original_mode="mute", **added)
        self.assertEqual(mix, self.preview(original_volume=0, **added)[0])
        self.assertEqual(mix, self.preview(original_volume=0, original_mode="speech", **added)[0])
        self.assertGreater(self.energy(mix), 0)
        with self.assertRaisesRegex(ValueError, "没有可试听"):
            self.preview(original_mode="mute")
        silent = post.export_video("film", {"original_mode": "mute"})
        self.assertFalse(media.probe_media(config.OUTPUTS_DIR / silent["local_file"], "video")["has_audio"])
        self.assertEqual(self.source.read_bytes(), before)

    def test_validated_mode_survives_presets_and_portable_drafts(self):
        opts = post._settings({"original_mode": "speech"})
        selection = {key: value for key, value in opts.items() if key not in ("burn", "music_id", "voice_id", "srt")}
        preset = presets.save("post", dict(name="对话", selection=selection))
        request = {key: preset[key] for key in ("id", "revision", "stamp")}
        self.assertEqual(presets.resolve("post", request)["selection"], selection)
        post.update_draft("film", {"revision": 0, "draft": opts})
        item = portable_videos.describe(self.job, self.source, include_drafts=True)
        path = config.OUTPUTS_DIR / ("restored_" + "7" * 32 + ".mp4")
        shutil.copyfile(self.source, path)
        _, draft = portable_videos.stage(item, path, {})
        self.assertEqual(draft, opts)
        for bad in ("", "speech,volume=20", None, False, ["clean"]):
            with self.subTest(mode=bad):
                with self.assertRaises(ValueError):
                    self.preview(original_mode=bad)
                with self.assertRaises(ValueError):
                    presets.save("post", dict(name="无效", selection=dict(selection, original_mode=bad)))
                with self.assertRaises(ValueError):
                    portable_videos.validate([dict(item, draft=dict(opts, original_mode=bad))])

    def test_http_analyzes_only_a_managed_local_video(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(.01,), daemon=True)
            thread.start()
            conn = HTTPConnection(*httpd.server_address, timeout=10)
            try:
                for data in ({}, {"job_id": " "}, {"job_id": ["film"]}, {"job_id": str(self.source)},
                             {"job_id": "film", "path": str(self.source)}, {"job_id": "film"}):
                    conn.request("POST", "/api/post/audio-check", json.dumps(data))
                    response = conn.getresponse()
                    body = json.load(response)
                    if data == {"job_id": "film"}:
                        self.assertEqual(response.status, 200, body)
                        self.assertEqual(body["report"]["recommended"], "clean")
                    else:
                        self.assertEqual(response.status, 400, data)
            finally:
                conn.close()
                httpd.shutdown()
                thread.join()
