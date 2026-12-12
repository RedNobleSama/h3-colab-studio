"""Exercise local continuity checks on synthetic, generated test patterns only."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from h3_studio import continuity
from h3_studio.continuity import inspect_segment


class TestContinuityFallback(unittest.TestCase):
    def test_unreadable_short_or_failed_decode_is_nonfatal(self) -> None:
        unavailable = {"available": False, "warning": "", "kind": ""}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.mp4"
            self.assertEqual(inspect_segment(path, 96, []), unavailable)
            path.write_bytes(b"broken")
            with patch.object(continuity.media, "ffmpeg_exe", return_value="ffmpeg"), \
                    patch.object(subprocess, "run") as run:
                self.assertEqual(inspect_segment(path, 42, []), unavailable)
                run.assert_not_called()
                for exc in (OSError(), subprocess.TimeoutExpired("ffmpeg", 8), subprocess.CalledProcessError(1, "ffmpeg")):
                    run.side_effect = exc
                    self.assertEqual(inspect_segment(path, 96, []), unavailable)


@unittest.skipUnless(shutil.which("ffmpeg"), "requires ffmpeg")
class TestContinuity(unittest.TestCase):
    pattern = "testsrc2=size=256x192:r=24:d=8"

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(continuity._sample.cache_clear)
        self.root = Path(temp.name)

    def _clip(self, name: str, graph: str) -> Path:
        path = self.root / f"{name}.mp4"
        subprocess.run([
            "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", graph,
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-crf", "24", str(path),
        ], check=True, timeout=12)
        return path

    def test_repeated_motion_with_shift_and_brightness_change(self) -> None:
        original = self._clip("original", self.pattern)
        shifted = self._clip("shifted", self.pattern + ",trim=start_frame=11,setpts=PTS-STARTPTS,eq=brightness=0.012")
        other = self._clip("other", "testsrc=size=256x192:r=24:d=8")
        prior = [(other, 192), (original, 192), (self.root / "missing.mp4", 192)]
        report = inspect_segment(shifted, 181, prior)
        self.assertTrue(report["available"])
        self.assertEqual(report["kind"], "repeat")
        self.assertIn("第 2 段", report["warning"])
        self.assertEqual(report["previous_segment"], 2)
        self.assertAlmostEqual(report["seconds"], 181 / 24, delta=0.1)
        self.assertEqual(inspect_segment(original, 192, [(other, 192)])["warning"], "")

    def test_loop_and_freeze_only_in_retained_frames(self) -> None:
        loop = self._clip("loop", "testsrc2=size=256x192:r=24:d=2,loop=loop=3:size=48:start=0")
        cycle = inspect_segment(loop, 192, [])
        self.assertEqual(cycle["kind"], "loop")
        self.assertAlmostEqual(cycle["period_seconds"], 2)
        hold = self._clip("hold", "testsrc2=size=256x192:r=24:d=3,tpad=stop_mode=clone:stop_duration=5")
        frozen = inspect_segment(hold, 192, [])
        self.assertEqual(frozen["kind"], "freeze")
        self.assertAlmostEqual(frozen["start_seconds"], 3, delta=0.25)
        self.assertAlmostEqual(frozen["seconds"], 5, delta=0.3)
        self.assertEqual(inspect_segment(hold, 72, [])["warning"], "")
        self.assertEqual(inspect_segment(hold, 96, [])["warning"], "")

    def test_stills_are_quiet_and_replacement_invalidates_samples(self) -> None:
        path = self._clip("scene", self.pattern)
        static = self._clip("still", "color=red:size=256x192:r=24:d=8")
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            self.assertEqual(inspect_segment(path, 192, [])["warning"], "")
            self.assertEqual(inspect_segment(path, 192, [(path, 192)])["kind"], "repeat")
            self.assertEqual(run.call_count, 1)
            static.replace(path)
            report = inspect_segment(path, 192, [(path, 192)])
            self.assertEqual(report, {"available": True, "warning": "", "kind": ""})
            self.assertEqual(run.call_count, 2)

    def test_recent_history_only(self) -> None:
        current = self._clip("original", self.pattern)
        history = [(current, 192)] + [(self.root / "missing.mp4", 192)] * 12
        self.assertEqual(inspect_segment(current, 192, history)["warning"], "")
