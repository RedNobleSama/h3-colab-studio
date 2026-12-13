"""Check segment boundaries, audio timing and motion context using small local clips."""
import json
import shutil
import subprocess
import tempfile
import unittest
from array import array
from pathlib import Path

from PIL import Image

from h3_studio.media import conform_video, extract_last_frame, join_segments, make_segment_tail, probe_media


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
class TestSegmentMedia(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _clip(self, name: str, video: str, tone: float = 0) -> Path:
        path = self.root / name
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", video]
        if tone:
            cmd += ["-f", "lavfi", "-i", f"sine=f=440:r=44100:d={tone}", "-c:a", "aac"]
        subprocess.run(cmd + ["-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True, timeout=10)
        return path

    def _check_streams(self, path: Path, frames: int) -> None:
        probe = subprocess.check_output([
            "ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path),
        ], timeout=10)
        video, audio = json.loads(probe)["streams"]
        self.assertEqual((video["width"], video["height"], video["avg_frame_rate"]), (128, 72, "24/1"))
        self.assertEqual(int(video["nb_frames"]), frames)
        self.assertEqual((audio["sample_rate"], audio["channels"]), ("48000", 2))
        for stream in (video, audio):
            self.assertAlmostEqual(float(stream["duration"]), frames / 24, delta=0.001)

    @staticmethod
    def _colors(path: Path) -> list[int]:
        rgb = subprocess.check_output([
            "ffmpeg", "-loglevel", "error", "-i", str(path), "-vf", "scale=1:1",
            "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
        ], timeout=10)
        return [pixel.index(max(pixel)) for pixel in zip(rgb[::3], rgb[1::3], rgb[2::3])]

    @staticmethod
    def _audio(path: Path) -> array:
        pcm = subprocess.check_output([
            "ffmpeg", "-loglevel", "error", "-i", str(path), "-ac", "1", "-f", "s16le", "-",
        ], timeout=10)
        return array("h", pcm)

    def test_mixed_tracks_trim_padding_and_order(self) -> None:
        paths = [
            self._clip("silent.mp4", "color=red:s=96x160:r=30:d=1"),
            self._clip("short.mp4", "color=lime:s=64x64:r=24:d=0.375", tone=0.125),
            self._clip("long.mp4", "color=blue:s=160x96:r=24:d=1", tone=1),
        ]
        joined = join_segments(paths, [11, 15, 13], self.root / "outputs" / "joined.mp4", 128, 72)
        self._check_streams(joined, 39)
        self.assertEqual(self._colors(joined), [0] * 11 + [1] * 15 + [2] * 13)
        audio = self._audio(joined)
        # At 48 kHz and 24 fps each frame corresponds to 2000 samples.
        self.assertLess(max(map(abs, audio[:19000])), 80)
        self.assertGreater(max(map(abs, audio[23000:27000])), 500)
        self.assertLess(max(map(abs, audio[33000:51000])), 80)
        self.assertGreater(max(map(abs, audio[53000:77000])), 500)

    def test_motion_context_ends_on_planned_frame(self) -> None:
        source = self._clip(
            "source.mp4",
            "color=red:s=96x96:r=24:d=1,drawbox=color=blue:t=fill:enable='gte(t,0.5)'",
            tone=0.4,
        )
        tail = make_segment_tail(source, self.root / "tail.mp4", 14, 128, 72, 0.25)
        self._check_streams(tail, 6)
        self.assertEqual(self._colors(tail), [0] * 4 + [2] * 2)
        audio = self._audio(tail)
        self.assertGreater(max(map(abs, audio[:2000])), 500)
        self.assertLess(max(map(abs, audio[-3000:])), 80)

    def test_long_audio_neither_extends_video_nor_hides_its_last_frame(self) -> None:
        source = self._clip(
            "source.mp4",
            "color=red:s=96x96:r=46:d=1.021,drawbox=color=blue:t=fill:enable='gte(t,1)'",
            tone=2,
        )
        duration = probe_media(source, "video")["duration"]
        self.assertAlmostEqual(duration, 47 / 46)
        self.assertEqual(round(duration * 24), 25)  # Rounding to 1.02 seconds loses a frame.
        frame = self.root / "last.png"
        frame.write_bytes(b"stale frame")
        self.assertEqual(extract_last_frame(source, frame), frame)
        with Image.open(frame) as image:
            red, _, blue = image.convert("RGB").getpixel((0, 0))
        self.assertGreater(blue, red)

    def test_single_extension_uses_the_video_end_with_unequal_audio(self) -> None:
        for tone in (0.5, 2.5):
            with self.subTest(tone=tone):
                src = self._clip(f"source-{tone}.mp4", "color=blue:s=96x96:r=24:d=2", tone=tone)
                full = conform_video(src, self.root / "full.mp4", 128, 72, True)
                tail = conform_video(src, self.root / "tail.mp4", 128, 72, True, tail=1)
                self.assertEqual(probe_media(full, "video")["duration"], 2)
                self.assertEqual(probe_media(tail, "video")["duration"], 1)
                peak = max(map(abs, self._audio(tail)))
                if tone < 1:
                    self.assertEqual(peak, 0)
                else:
                    self.assertGreater(peak, 500)

    def test_long_timeline_does_not_accumulate_extra_frames(self) -> None:
        # A 150-second timeline splits into eleven slightly different cuts.
        source = self._clip("source.mp4", "color=red:s=128x72:r=24:d=14")
        counts = [328] * 3 + [327] * 8
        out = join_segments([source] * len(counts), counts, self.root / "150s.mp4", 128, 72)
        self._check_streams(out, 3600)

    def test_tail_shorter_than_requested_context_keeps_silence(self) -> None:
        source = self._clip("source.mp4", "color=lime:s=96x96:r=24:d=0.25")
        tail = make_segment_tail(source, self.root / "tail.mp4", 9, 128, 72, 3)
        self._check_streams(tail, 9)
        self.assertEqual(self._colors(tail), [1] * 9)
        self.assertEqual(max(map(abs, self._audio(tail))), 0)

    def test_invalid_inputs_preserve_existing_output(self) -> None:
        broken = self.root / "broken.mp4"
        broken.write_bytes(b"not video")
        dest = self.root / "output.mp4"
        dest.write_bytes(b"saved")
        with self.assertRaisesRegex(ValueError, "第 1 段"):
            join_segments([broken], [10], dest, 128, 72)
        for counts in ([], [0], [-1], [2.5], [1, 2]):
            with self.subTest(counts=counts), self.assertRaises(ValueError):
                join_segments([broken], counts, dest, 128, 72)
        self.assertEqual(dest.read_bytes(), b"saved")
        self.assertEqual(set(self.root.iterdir()), {broken, dest})
