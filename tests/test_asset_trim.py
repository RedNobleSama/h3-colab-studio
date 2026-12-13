"""Local reference trimming, using isolated library paths and synthetic inputs."""
import json
import shutil
import subprocess
import unittest
import wave
from unittest.mock import patch

from PIL import Image

from h3_studio import clips, config, jobs, media
from tests.studio_test_case import StudioTestCase


class TestTrimValidation(StudioTestCase):
    def test_reject_invalid_intervals_before_probing(self):
        with patch.object(media, "probe_media") as probe:
            for req in (None, {}, {"start": 1}, {"start": 1, "end": 3, "output": "/a"},
                        {"start": -1, "end": 2}, {"start": 0, "end": 1.999},
                        {"start": 2, "end": 17.001}, {"start": 4, "end": 1},
                        {"start": True, "end": 3}, {"start": "0", "end": 2},
                        {"start": 0, "end": float("nan")}, {"start": 0, "end": float("inf")},
                        {"start": 0.5, "end": 10**500}):
                with self.subTest(req=req), self.assertRaisesRegex(ValueError, "截取"):
                    clips.trim("not-used", req)
            probe.assert_not_called()

    def test_only_registered_audio_and_video_files_can_be_read(self):
        outside = self.data_dir / "outside.mp4"
        outside.write_bytes(b"protected")
        link = config.LIBRARY_DIR / "linked.mp4"
        link.symlink_to(outside)
        config.save_json(config.ASSETS_PATH, [
            {"id": "portrait", "kind": "image", "file": "p.png"},
            {"id": "symbolic", "kind": "video", "file": link.name},
            {"id": "escape", "kind": "video", "file": "../outside.mp4"},
            {"id": "abs", "kind": "video", "file": str(outside)},
            {"id": "missing", "kind": "audio", "file": "missing.wav"},
            {"id": "mismatch", "kind": "audio", "file": "video.mp4"},
        ])
        with patch.object(media, "probe_media") as probe:
            for aid in ("portrait", "symbolic", "escape", "abs", "missing", "mismatch", str(outside)):
                with self.subTest(aid=aid), self.assertRaises(ValueError):
                    clips.trim(aid, {"start": 0, "end": 2})
            probe.assert_not_called()
        self.assertEqual(outside.read_bytes(), b"protected")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestTrim(StudioTestCase):
    def _make(self, name, *inputs):
        source = self.data_dir / name
        args = [element for spec in inputs for element in ("-f", "lavfi", "-i", spec)]
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args, "-threads", "1", str(source)],
                       timeout=10, check=True)
        return jobs.add_asset_file(source)

    def test_clip_uses_selected_pictures_and_keeps_audio(self):
        original = self._make("示例.mp4", "color=red:s=96x64:r=30:d=4,"
                              "drawbox=color=blue:t=fill:enable='between(t,1,2.99)'", "sine=d=4")
        clip = clips.trim(original["id"], {"start": 1, "end": 3})
        self.assertEqual(jobs.list_assets(), [clip, original])
        self.assertTrue(clip["name"].endswith(".mp4"))
        self.assertTrue((config.THUMBS_DIR / clip["thumb"]).is_file())
        self.assertEqual((clip["duration"], clip["fps"], clip["has_audio"]), (2, 24, True))
        path = config.LIBRARY_DIR / clip["file"]
        streams = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_streams", "-of", "json", path], timeout=10))["streams"]
        self.assertEqual([s["codec_name"] for s in streams], ["h264", "aac"])
        for stream in streams:
            self.assertAlmostEqual(float(stream["duration"]), 2, delta=0.001)
        rgb = subprocess.check_output([
            "ffmpeg", "-v", "error", "-i", path, "-vf", "scale=1:1", "-pix_fmt", "rgb24",
            "-f", "rawvideo", "-"], timeout=10)
        self.assertEqual(len(rgb), 48 * 3)
        self.assertGreater(min(rgb[2::3]), 200)
        self.assertEqual(list(config.TMP_DIR.iterdir()), [])

    def test_audio_uses_pcm_and_leaves_original_voice_link_intact(self):
        audio = self._make("配音.flac", "sine=r=44100:d=16")
        portrait = self.data_dir / "actor.png"
        Image.new("RGB", (40, 40)).save(portrait)
        actor = jobs.add_asset_file(portrait)
        profile = jobs.set_character_profile(actor["id"], "演员", voice_id=audio["id"])
        result = clips.trim(audio["id"], {"start": 1, "end": 16})
        self.assertEqual(jobs.list_assets(), [result, profile, audio])
        self.assertEqual((config.LIBRARY_DIR / audio["file"]).read_bytes(), (self.data_dir / "配音.flac").read_bytes())
        self.assertTrue(result["name"].endswith(".wav"))
        self.assertEqual(result["duration"], 15)
        with wave.open(str(config.LIBRARY_DIR / result["file"]), "rb") as wav:
            self.assertEqual((wav.getsampwidth(), wav.getframerate(), wav.getnframes()), (2, 48000, 15 * 48000))
            self.assertTrue(any(wav.readframes(1024)))

    def test_silent_video_fractional_cut_stays_within_budget(self):
        original = self._make("silent.mp4", "testsrc2=s=96x64:r=30000/1001:d=16")
        clip = clips.trim(original["id"], {"start": 0.77, "end": 15.77})
        self.assertFalse(clip["has_audio"])
        self.assertEqual(clip["duration"], 15)
        clip = clips.trim(original["id"], {"start": 0.3, "end": 3.91})
        self.assertEqual(clip["duration"], 86 / 24)

    def test_fresh_picture_duration_wins_over_stale_metadata_and_long_audio(self):
        source = self._make("short.mkv", "testsrc2=s=96x64:r=24:d=3", "sine=d=7")
        source["duration"] = 8
        config.save_json(config.ASSETS_PATH, [source])
        with self.assertRaisesRegex(ValueError, "超出"):
            clips.trim(source["id"], {"start": 2, "end": 5})
        self.assertEqual(jobs.list_assets(), [source])

    def test_portrait_thumbnail_is_bounded_on_both_axes(self):
        source = self._make("portrait.mp4", "color=red:s=240x640:r=24:d=2")
        with Image.open(config.THUMBS_DIR / source["thumb"]) as image:
            self.assertLessEqual(max(image.size), 360)
            self.assertAlmostEqual(image.width / image.height, 240 / 640, delta=0.01)

    def test_bad_media_and_interrupted_encoding_never_publish_partial_files(self):
        source = self._make("voice.wav", "sine=d=3")
        with patch.object(clips, "_encode", side_effect=subprocess.TimeoutExpired("ffmpeg", 600)):
            with self.assertRaisesRegex(ValueError, "超时"):
                clips.trim(source["id"], {"start": 0, "end": 2})
        (config.LIBRARY_DIR / source["file"]).write_bytes(b"not a recording")
        with self.assertRaisesRegex(ValueError, "截取失败"):
            clips.trim(source["id"], {"start": 0, "end": 2})
        self.assertEqual(jobs.list_assets(), [source])
        self.assertEqual(list(config.TMP_DIR.iterdir()), [])
