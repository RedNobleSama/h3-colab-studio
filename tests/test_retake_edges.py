"""The outgoing end of a single retake must meet the next retained shot."""
import io
import shutil
import subprocess
import unittest
from unittest.mock import patch

from PIL import Image

from h3_studio import config, continuity, cut_preview
from tests.studio_test_case import StudioTestCase


class TestRetakeEdges(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(cut_preview._jpeg.cache_clear)
        self.addCleanup(continuity._sample.cache_clear)
        self.take = dict(file="new.mp4", frames=96, versions=[dict(file="original.mp4")])
        self.following = dict(file="kept.mp4", frames=96, versions=[dict(file="unused.mp4")])
        self.job = dict(status="review", segmented=True, retake_only=True, segment_index=0,
                        width=96, height=64, segments=[self.take, self.following])
        for name in ("new.mp4", "original.mp4", "kept.mp4", "unused.mp4"):
            (config.OUTPUTS_DIR / name).write_bytes(b"fixture")

    def test_next_requires_a_current_review_and_a_retained_segment(self):
        (config.OUTPUTS_DIR / "link.mp4").symlink_to(config.OUTPUTS_DIR / "kept.mp4")
        with patch.object(cut_preview, "_jpeg") as decode:
            for changes in (dict(status="done"), dict(retake_only=False), dict(retake_only="true"),
                            dict(segments=[self.take]), dict(segment_index=1)):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    cut_preview.render(dict(self.job, **changes), 0, "new.mp4", "next")
            for version in ("kept.mp4", "unused.mp4", "../new.mp4"):
                with self.subTest(version=version), self.assertRaises(ValueError):
                    cut_preview.render(self.job, 0, version, "next")
            for other in (None, {}, dict(self.following, frames=0), dict(file="link.mp4", frames=96),
                          dict(file="../kept.mp4", frames=96), dict(file="missing.mp4", frames=96)):
                with self.subTest(other=other), self.assertRaises(ValueError):
                    cut_preview.render(dict(self.job, segments=[self.take, other]), 0, "new.mp4", "next")
            decode.assert_not_called()

    def _clip(self, name, pattern):
        path = config.OUTPUTS_DIR / name
        subprocess.run([
            "ffmpeg", "-y", "-nostdin", "-v", "error", "-f", "lavfi", "-i", pattern,
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-crf", "22", str(path),
        ], check=True, timeout=12)
        return path

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_next_preview_reads_first_visible_frame_for_every_selected_version(self):
        self._clip("kept.mp4", "color=red:s=96x64:r=24:d=4,drawbox=c=lime:t=fill:enable='eq(n,0)'")
        for name in ("new.mp4", "original.mp4"):
            with Image.open(io.BytesIO(cut_preview.render(self.job, 0, name, "next"))) as still:
                self.assertEqual((still.format, still.size), ("JPEG", (96, 64)))
                self.assertGreater(still.getpixel((48, 32))[1], 200)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_outgoing_repeat_uses_the_cut_and_reuses_incoming_decode(self):
        graph = "testsrc2=size=256x192:r=24:d=8"
        take = self._clip("new.mp4", graph + ",trim=end_frame=106")
        following = self._clip("kept.mp4", graph + ",trim=start_frame=72,setpts=PTS-STARTPTS")
        normal = self._clip("normal.mp4", graph + ",trim=start_frame=96,setpts=PTS-STARTPTS")
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            continuity.inspect_segment(take, 96, [])
            result = continuity.inspect_following(take, 96, following, 96, long_take=True)
            self.assertEqual(run.call_count, 2)
        self.assertEqual(result["kind"], "overlap")
        self.assertEqual((result["overlap_frames"], result["seconds"]), (24, 1))
        self.assertIn("下一段", result["warning"])
        self.assertEqual(continuity.inspect_following(take, 96, normal, 96, long_take=True),
                         {"available": True, "kind": "", "warning": ""})

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_outgoing_cut_only_for_long_takes_and_within_padding_limit(self):
        left = self._clip("new.mp4", "color=red:s=96x64:r=24:d=4.5,drawbox=c=blue:t=fill:enable='gte(n,96)'")
        right = self._clip("kept.mp4", "color=blue:s=96x64:r=24:d=4")
        check = continuity.inspect_following
        self.assertEqual(check(left, 96, right, 96)["warning"], "")
        result = check(left, 96, right, 96, long_take=True)
        self.assertEqual(result["kind"], "cut")
        self.assertIn("下一段", result["warning"])
        self.assertEqual(check(left, 108, right, 96, long_take=True)["warning"], "")
        self.assertEqual(check(right, 102, left, 96, long_take=True)["kind"], "cut")
        for path, frames in ((right, 103), (config.OUTPUTS_DIR / "missing.mp4", 96)):
            self.assertEqual(check(path, frames, left, 96, long_take=True),
                             {"available": False, "kind": "", "warning": ""})
