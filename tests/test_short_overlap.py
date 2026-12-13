"""Short, unambiguous suffix/prefix matches on a 24 fps editing timeline."""
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from h3_studio import continuity as checks


def _frames(n: int) -> tuple[bytes, ...]:
    # No recurring motion, so the only matches are the ones placed at the seam.
    rng = random.Random(37)
    return tuple(bytes(rng.randrange(16, 230) for _ in range(checks._SIZE)) for _ in range(n))


def _clip(images):
    return checks._Clip(images, tuple(checks._motion(a, b) for a, b in zip(images, images[checks._STEP:])))


class TestShortOverlap(unittest.TestCase):
    def test_finds_short_seams_down_to_half_a_second_and_retains_broad_match(self):
        frames = _frames(480)
        first = _clip(frames[:240])
        for overlap in (0, 11, 12, 13, 24, 47, 48, 120, 143, 144, 240):
            with self.subTest(overlap=overlap):
                current = _clip(frames[240 - overlap:480 - overlap])
                with patch.object(checks, "_read", side_effect=[current, first]):
                    report = checks.inspect_segment(Path("second"), 240, [(Path("first"), 240)])
                if overlap < 12:
                    self.assertEqual(report["kind"], "")
                elif overlap < 144:
                    self.assertEqual(report["kind"], "overlap")
                    self.assertEqual(report["overlap_frames"], overlap)
                    self.assertAlmostEqual(report["seconds"], overlap / 24, places=3)
                    self.assertEqual(report["previous_segment"], 1)
                    self.assertIn("接缝", report["warning"])
                else:
                    self.assertEqual(report["kind"], "repeat")

    def test_does_not_compare_a_non_neighbor_or_a_truncated_tail(self):
        frames = _frames(720)
        first = _clip(frames[:240])
        current = _clip(frames[216:456])
        for history, prior in [
            ([(Path("first"), 240), (Path("other"), 240)], [_clip(frames[480:]), first]),
            ([(Path("first"), 250)], [first]),
        ]:
            with patch.object(checks, "_read", side_effect=[current, *prior]):
                report = checks.inspect_segment(Path("second"), 240, history)
            self.assertEqual(report["kind"], "")

    def test_low_frame_rate_does_not_shift_the_cut_by_one_frame(self):
        images = tuple(image for image in _frames(240) for _ in range(2))
        first = _clip(images[:240])
        for overlap in (12, 47, 48, 143, 144):
            current = _clip(images[240 - overlap:480 - overlap])
            self.assertEqual(checks._boundary(first, current), overlap)

    def test_rejects_stills_gradual_pans_and_multiple_periodic_matches(self):
        still = (bytes([128] * checks._SIZE),) * 96
        self.assertEqual(checks._boundary(_clip(still), _clip(still)), 0)
        pan = tuple(bytes((i + x) // 3 for x in range(checks._SIZE)) for i in range(192))
        self.assertEqual(checks._boundary(_clip(pan[:96]), _clip(pan[96:])), 0)
        cycle = _clip(_frames(24) * 4)
        self.assertEqual(checks._boundary(cycle, cycle), 0)

    def test_unavailable_is_distinct_from_no_match(self):
        missing = Path("missing.mp4")
        self.assertIsNone(checks.boundary_overlap(missing, 42, missing, 0, 42))
        self.assertIsNone(checks.boundary_overlap(missing, 42, missing, -1, 42))
        with patch.object(checks, "_read") as read:
            self.assertEqual(checks.boundary_overlap(missing, 42, missing, 0, 11), 0)
            read.assert_not_called()


@unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
class TestBoundaryMedia(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(checks._sample.cache_clear)
        self.root = Path(temp.name)

    def video(self, name, graph):
        path = self.root / name
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", graph,
                        "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-crf", "22", path],
                       check=True, timeout=15)
        return path

    def test_overlap_in_selected_ranges_not_unused_extra_frames(self):
        pattern = "testsrc2=size=256x192:r=24:d=13"
        left = self.video("left.mp4", pattern + ",trim=end_frame=250")
        right = self.video("right.mp4", pattern + ",trim=start_frame=187,setpts=PTS-STARTPTS")
        self.assertEqual(checks.boundary_overlap(left, 240, right, 0, 120), 53)
        report = checks.inspect_segment(right, 120, [(left, 240)])
        self.assertEqual(report["kind"], "overlap")
        self.assertEqual(report["overlap_frames"], 53)
        self.assertEqual(checks.boundary_overlap(left, 240, right, 41, 12), 12)
        self.assertEqual(checks.boundary_overlap(left, 240, right, 53, 40), 0)
        self.assertIsNone(checks.boundary_overlap(left, 260, right, 0, 35))

    def test_small_reset_after_distinct_motion(self):
        # Movements can return close to their starting positions at the seam.
        frames = list(_frames(192))
        start = frames[72]
        frames[95] = bytes(v + 1 for v in start)
        frames[96:120] = frames[72:96]
        self.assertEqual(checks._boundary(_clip(frames[:96]), _clip(frames[96:])), 24)

    def test_long_same_file_offsets_cache_and_local_only_demuxing(self):
        path = self.video("trailer.mp4", "testsrc2=size=192x144:r=30:d=46")
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            for _ in range(2):
                self.assertEqual(checks.boundary_overlap(path, 827, path, 790, 300), 37)
            self.assertEqual(run.call_count, 2)
            for call in run.call_args_list:
                cmd = call.args[0]
                self.assertGreater(int(cmd[cmd.index("-ss") + 1]), 0)
                self.assertEqual(cmd[cmd.index("-frames:v") + 1], "240")
                self.assertEqual(cmd[cmd.index("-protocol_whitelist") + 1], "file")
        fake = self.root / "fake.mp4"
        fake.write_text("ffconcat version 1.0\nfile trailer.mp4\n")
        self.assertIsNone(checks.boundary_overlap(fake, 827, path, 790, 300))
