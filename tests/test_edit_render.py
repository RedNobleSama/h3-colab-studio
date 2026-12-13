"""Exercise the editor against generated media in an isolated studio."""
import json
import shutil
import subprocess
import unittest
from array import array
from pathlib import Path

from h3_studio.edit_render import render
from tests.studio_test_case import StudioTestCase


def _ffmpeg(*args: str) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-filter_threads", "1", *args],
        check=True, capture_output=True, timeout=20,
    ).stdout


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class EditRenderTests(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.dest = self.data_dir / "edited.mp4"

    def _clip(self, name: str, video: str, *, audio: str = "", frames: int = 24) -> dict:
        path = self.data_dir / name
        extra = ["-f", "lavfi", "-i", audio, "-c:a", "aac"] if audio else []
        _ffmpeg("-f", "lavfi", "-i", video, *extra, "-c:v", "libx264", "-threads", "1", str(path))
        return dict(path=path, start=0, end=frames, frames=frames, has_audio=bool(audio), muted=False)

    def _streams(self) -> dict:
        data = subprocess.check_output([
            "ffprobe", "-v", "error", "-show_streams", "-of", "json", str(self.dest),
        ], timeout=20)
        return {s["codec_type"]: s for s in json.loads(data)["streams"]}

    @staticmethod
    def _video(path: Path) -> bytes:
        return _ffmpeg("-i", str(path), "-an", "-threads", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")

    def test_cuts_repeat_mixed_rates_and_sound(self):
        # First half red, second blue. Source audio ends before the blue half.
        first = self._clip(
            "剪辑 '1'.mp4",
            "color=red:s=96x64:r=12:d=1,drawbox=w=iw:h=ih:color=blue:t=fill:enable='gte(t,0.5)'",
            audio="sine=frequency=500:sample_rate=44100:duration=0.35",
        )
        second = self._clip("green.mp4", "color=lime:s=64x96:r=30:d=1", audio="sine=duration=3")
        third = self._clip("white.mp4", "color=white:s=64x64:r=24:d=1")
        clips = [
            dict(first, start=12), dict(first, end=12), dict(second, start=12),
            dict(second, end=12, muted=True), dict(third, end=12), dict(first, end=1),
        ]
        render(clips, self.dest, 64, 64, "cover")
        tracks = self._streams()
        video, audio = tracks["video"], tracks["audio"]
        self.assertEqual((video["codec_name"], video["pix_fmt"], video["avg_frame_rate"]),
                         ("h264", "yuv420p", "24/1"))
        self.assertEqual((audio["codec_name"], audio["sample_rate"], audio["channels"], audio["duration_ts"]),
                         ("aac", "48000", 2, 61 * 2000))
        pixels = self._video(self.dest)
        self.assertEqual(len(pixels), 61 * 64 * 64 * 3)
        for index, expected in enumerate(["B"] * 12 + ["R"] * 12 + ["G"] * 24 + ["RGB"] * 12 + ["R"]):
            offset = index * 64 * 64 * 3
            color = "".join(k for k, v in zip("RGB", pixels[offset:offset + 3]) if v > 180)
            self.assertEqual(color, expected, f"frame {index}")
        samples = array("h", _ffmpeg("-i", str(self.dest), "-vn", "-ac", "1", "-f", "s16le", "-"))
        for frame, audible in [(4, False), (16, True), (22, False), (30, True), (44, False), (52, False)]:
            peak = max(map(abs, samples[frame * 2000:(frame + 1) * 2000]))
            self.assertEqual(peak > 100, audible, f"frame {frame}, peak {peak}")

    def test_rotation_letterbox_and_muting(self):
        source = self._clip("landscape.mp4", "color=white:s=128x64:r=24:d=1", audio="sine=duration=1")
        rotated = self.data_dir / "portrait.mp4"
        options = _ffmpeg("-h", "full")
        args = (["-display_rotation:v:0", "90", "-i", str(source["path"])] if b"-display_rotation" in options
                else ["-i", str(source["path"]), "-metadata:s:v:0", "rotate=90"])
        _ffmpeg(*args, "-c", "copy", str(rotated))
        render([dict(source, path=rotated, start=23, muted=True)], self.dest, 64, 64, "contain")
        self.assertNotIn("audio", self._streams())
        pixels = self._video(self.dest)
        self.assertEqual(len(pixels), 64 * 64 * 3)
        # The 1:2 portrait fills the height with equal black pillars on each side.
        for y in (0, 32, 63):
            row = pixels[64 * y * 3:64 * (y + 1) * 3:3]
            self.assertEqual([v > 128 for v in row], [False] * 16 + [True] * 32 + [False] * 16)

    def test_anamorphic_display_aspect_and_center_crop(self):
        source = self._clip(
            "wide.mp4", "color=black:s=64x64:r=24:d=1,drawbox=x=16:w=32:h=ih:color=white:t=fill,setsar=2",
        )
        render([dict(source, end=1)], self.dest, 64, 64, "cover")
        self.assertEqual(self._streams()["video"]["sample_aspect_ratio"], "1:1")
        self.assertGreater(min(self._video(self.dest)), 200)

    def test_short_or_invalid_input_leaves_no_output(self):
        source = self._clip("short.mp4", "color=white:s=64x64:r=24:d=0.25")
        with self.assertRaisesRegex(ValueError, "帧"):
            render([source], self.dest, 64, 64, "cover")
        source["path"].write_text("invalid video")
        with self.assertRaises(ValueError):
            render([source], self.dest, 64, 64, "cover")
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.data_dir.glob(".h3-edit-*")))
        self.dest.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            render([source], self.dest, 64, 64, "cover")
        self.assertEqual(self.dest.read_bytes(), b"keep")

    def test_disguised_playlist_cannot_open_other_files(self):
        source = self._clip("other.mp4", "color=red:s=64x64:r=24:d=1")
        playlist = self.data_dir / "playlist.mp4"
        playlist.write_text("ffconcat version 1.0\nfile other.mp4\n")
        with self.assertRaises(ValueError) as error:
            render([dict(source, path=playlist)], self.dest, 64, 64, "cover")
        self.assertNotIn(str(self.data_dir), str(error.exception))
        self.assertFalse(self.dest.exists())
