"""Purely synthetic local fixtures for soundtrack measurement and lossless picture remux."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from h3_studio import media, soundtrack


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestSoundtrack(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="h3-audio-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    @staticmethod
    def ffmpeg(*args):
        return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args],
                              capture_output=True, timeout=20, check=True).stdout

    def source(self, audio=None, duration=1):
        path = self.root / "source.mp4"
        inputs = ["-f", "lavfi", "-i", audio, "-c:a", "aac", "-b:a", "192k"] if audio else []
        self.ffmpeg("-f", "lavfi", "-i", f"color=s=96x80:r=24:d={duration}",
                    *inputs, "-c:v", "libx264", path)
        return path

    def digest(self, path, stream="v"):
        return self.ffmpeg("-i", path, "-map", f"0:{stream}:0", "-c", "copy", "-f", "hash", "-")

    def test_low_frequency_reduction_keeps_picture_and_original(self):
        src = self.source("aevalsrc=0.4*sin(2*PI*90*t)+0.12*sin(2*PI*2500*t):s=32000:d=1")
        untouched = src.read_bytes()
        base = soundtrack.analyze(src)
        self.assertTrue(base["has_audio"])
        self.assertGreater(base["low_percent"], 88)
        self.assertGreater(base["sub_percent"], 75)
        self.assertEqual(base["recommended"], "clean")
        self.assertIn("低频", "".join(base["warnings"]))
        self.assertLess(base["loudness_lufs"], 0)
        video_hash = self.digest(src)
        for mode in soundtrack.MODES:
            path = self.root / f"{mode}.mp4"
            self.assertEqual(soundtrack.render(src, path, mode), path)
            self.assertEqual(self.digest(path), video_hash)
            self.assertEqual(media.probe_media(path, "video")["duration"], 1)
            report = soundtrack.analyze(path)
            self.assertEqual(report["has_audio"], mode != "mute")
            if mode in ("clean", "speech"):
                self.assertLess(report["sub_dbfs"], base["sub_dbfs"] - (7 if mode == "clean" else 12))
                self.assertLess(report["low_percent"], 65 if mode == "clean" else 25)
                self.assertEqual(report["warnings"], [])
            if mode == "original":
                self.assertEqual(self.digest(src, "a"), self.digest(path, "a"))
        self.assertEqual(src.read_bytes(), untouched)

    def test_silence_is_distinct_from_no_track_and_json_safe(self):
        src = self.source("anullsrc=cl=stereo:r=32000:d=1")
        silent = soundtrack.analyze(src)
        self.assertTrue(silent["has_audio"])
        self.assertIn("静音", silent["summary"])
        src.unlink()
        no_track = self.source()
        result = soundtrack.render(no_track, self.root / "no-track.mp4", "clean")
        missing = soundtrack.analyze(result)
        self.assertFalse(missing["has_audio"])
        for report in (silent, missing):
            json.dumps(report, allow_nan=False)
            for key in ("sub_percent", "low_percent", "low_dbfs", "peak_dbfs", "loudness_lufs"):
                self.assertIsNone(report[key])
            self.assertFalse(report["warnings"])

    def test_dont_count_the_discarded_tail_or_flag_normal_low_notes(self):
        src = self.source(r"aevalsrc=if(lt(t\,1)\,0.1*sin(2*PI*260*t)\,0.5*sin(2*PI*80*t)):s=48000:d=2", 2)
        start = soundtrack.analyze(src, duration=0.8)
        self.assertGreater(start["low_percent"], 95)
        self.assertLess(start["sub_percent"], 3)
        self.assertEqual(start["warnings"], [])
        self.assertEqual(start["recommended"], "original")
        self.assertTrue(soundtrack.analyze(src)["warnings"])
        for bad in (0, True, "10", float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                soundtrack.analyze(src, duration=bad)

    def test_measure_stereo_without_cancelling_opposite_polarity(self):
        path = self.source("aevalsrc=0.2*sin(2*PI*90*t)|-0.2*sin(2*PI*90*t):s=32000:d=1")
        self.assertGreater(soundtrack.analyze(path)["sub_percent"], 90)

    def test_peak_warning_and_limiter(self):
        src = self.source("aevalsrc=sin(2*PI*1200*t):s=48000:d=1")
        before = soundtrack.analyze(src)
        self.assertGreaterEqual(before["peak_dbfs"], -1)
        self.assertIn("峰值", "".join(before["warnings"]))
        dst = soundtrack.render(src, self.root / "limited.mp4", "clean")
        self.assertLess(soundtrack.analyze(dst)["peak_dbfs"], 0)

    def test_preview_filters_preserve_sample_count_and_do_not_amplify_quiet_tracks(self):
        for mode in soundtrack.MODES:
            pcm = self.ffmpeg("-f", "lavfi", "-i", "sine=f=2500:r=48000:d=0.25",
                              "-af", soundtrack.filter_chain(mode), "-f", "s16le", "-")
            self.assertEqual(len(pcm), 12000 * 2)
            if mode == "mute":
                self.assertFalse(any(pcm))
            else:
                peak = max(memoryview(pcm).cast("h"))
                self.assertTrue(3800 < peak < 5600, peak)

    def test_no_overwrite_even_on_validation_failure_or_concurrent_export(self):
        src = self.source()
        dst = self.root / "output.mp4"
        with self.assertRaises(ValueError):
            soundtrack.render(src, src, "mute")
        with self.assertRaises(ValueError):
            soundtrack.render(src, dst, "volume=3")
        with patch.object(media, "validate_video_output", side_effect=ValueError("bad output")):
            with self.assertRaises(ValueError):
                soundtrack.render(src, dst, "mute")
        self.assertEqual(list(self.root.iterdir()), [src])
        with patch.object(media, "validate_video_output", side_effect=lambda _: dst.write_bytes(b"newer")):
            with self.assertRaises(ValueError):
                soundtrack.render(src, dst, "mute")
        self.assertEqual(dst.read_bytes(), b"newer")
        with self.assertRaises(ValueError):
            soundtrack.analyze(dst)
