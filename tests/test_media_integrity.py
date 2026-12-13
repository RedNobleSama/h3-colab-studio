"""Offline publication and recovery checks using small locally synthesized clips."""
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from h3_studio import config, jobs, media, sequence
from tests.studio_test_case import StudioTestCase


def transfer(**extra):
    return {"id": "worker", "mode": "text", "status": "downloading", "atomic_output": True,
            "colab_url": "https://worker.invalid", "remote_output": {"filename": "part.mp4"}, **extra}


class TestDownloadTargets(StudioTestCase):
    def test_single_shot_allows_grid_cap_and_trims_only_known_motion_context(self):
        dest = config.OUTPUTS_DIR / "output.mp4"
        dest.write_bytes(b"already published")
        with patch.object(media, "validate_video_output") as validate:
            for options, target in [
                ({"seconds": 150}, 3592),
                ({"seconds": 10}, 240),
                ({"seconds": 10, "extend": {"source_id": "a", "context_length": 22}}, 218),
                ({"seconds": 10, "extend": {"source_id": "a"}}, None),
            ]:
                with self.subTest(options=options):
                    jobs._download_file(transfer(**options), dest)
                    validate.assert_called_with(dest, target)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
class TestMediaIntegrity(StudioTestCase):
    def setUp(self):
        super().setUp()
        worker = patch.object(jobs, "COMFY", spec=jobs.COMFY)
        self.remote = worker.start()
        self.addCleanup(worker.stop)

    def _clip(self, name: str, seconds: int = 1, *, audio: int = 0) -> Path:
        path = self.data_dir / name
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
               f"testsrc2=s=96x64:r=24:d={seconds}"]
        if audio:
            cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={audio}",
                    "-c:a", "pcm_s16le" if path.suffix == ".mkv" else "aac"]
        subprocess.run([*cmd, "-c:v", "libx264", "-threads", "1", "-movflags", "+faststart", str(path)],
                       check=True, timeout=10)
        return path

    def _download(self, path: Path):
        self.remote.download_view.side_effect = lambda url, info, dest: shutil.copyfile(path, dest)

    def test_bad_download_cannot_publish_or_destroy_prior_output(self):
        valid = self._clip("valid.mp4")
        broken = self.data_dir / "truncated.mp4"
        broken.write_bytes(valid.read_bytes()[:valid.stat().st_size * 2 // 3])
        # A fast-start container still advertises dimensions after truncation.
        self.assertEqual(media.probe_media(broken, "video")["width"], 96)
        audio = self.data_dir / "audio.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=d=1",
                        "-c:a", "aac", str(audio)], check=True, timeout=10)
        dest = config.OUTPUTS_DIR / "worker.mp4"
        dest.write_bytes(b"invalid cache")
        for failure in (broken, audio, dest):
            with self.subTest(name=failure.name), self.assertLogs("h3_studio.jobs"):
                self._download(failure)
                with self.assertRaisesRegex(ValueError, "重试下载"):
                    jobs._download_file(transfer(), dest)
                self.assertEqual(dest.read_bytes(), b"invalid cache")
                self.assertFalse(dest.with_suffix(".mp4.part").exists())
        self._download(valid)
        with self.assertLogs("h3_studio.jobs"):
            jobs._download_file(transfer(), dest)
        self.assertEqual(dest.read_bytes(), valid.read_bytes())
        self.remote.download_view.reset_mock()
        jobs._download_file(transfer(), dest)
        self.remote.download_view.assert_not_called()

    def test_short_segment_stops_series_before_next_submission_and_retries_download(self):
        job = transfer(segmented=True, segment_index=0, segments=[{"frames": 192}, {"frames": 192}])
        config.save_json(config.JOBS_PATH, [job])
        self._download(self._clip("short.mp4"))
        with self.assertLogs("h3_studio.jobs"):
            jobs._download_worker(job["id"])
        failed = jobs._get_job(job["id"])
        self.assertEqual((failed["status"], failed["retry_stage"], failed["segment_index"]), ("error", "download", 0))
        self.assertRegex(failed["error"], "24 帧.*192 帧.*重试下载")
        self.assertTrue(failed["invalid_video"])
        self.assertEqual(failed["remote_output"], job["remote_output"])
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [])
        self.remote.queue_prompt.assert_not_called()
        self._download(self._clip("valid.mp4", 8))
        with patch.object(jobs, "_start_transfer"), patch.object(sequence, "build_workflow", return_value=({}, 0, 8, 4)):
            self.remote.queue_prompt.return_value = "second"
            jobs.retry_job(job["id"])
            jobs._download_worker(job["id"])
        resumed = jobs._get_job(job["id"])
        self.assertEqual((resumed["segment_index"], resumed["status"]), (1, "queued"))
        self.assertEqual(self.remote.download_view.call_count, 2)
        self.remote.queue_prompt.assert_called_once()

    def test_shortfall_tolerance_and_local_rebuild_are_bounded(self):
        clip = self._clip("small.mp4")
        self.assertEqual(media.validate_video_output(clip, 30), 24)
        self.assertEqual(media.validate_video_output(clip, 20), 24)
        with self.assertRaisesRegex(ValueError, "24 帧.*31 帧"):
            media.validate_video_output(clip, 31)
        dest = config.OUTPUTS_DIR / "worker_full.mp4"
        with self.assertRaisesRegex(RuntimeError, "帧数不符"):
            media.join_segments([clip], [192], dest, 96, 64)
        self.assertFalse(dest.exists())
        shutil.copyfile(clip, dest)
        shutil.copyfile(clip, config.OUTPUTS_DIR / "one.mp4")
        job = transfer(segments=[{"frames": 24, "file": "one.mp4"}] * 2, width=96, height=64)
        self.assertEqual(sequence.assemble(job, {}), dest)
        self.assertEqual(media.validate_video_output(dest), 48)
        with patch.object(media, "join_segments") as join:
            self.assertEqual(sequence.assemble(job, {}), dest)
            join.assert_not_called()

    def test_extension_recovers_bad_clip_and_rebuilds_broken_full_movie(self):
        source = self._clip("original.mp4")
        asset = jobs.add_asset_file(source)
        job = transfer(status="joining", extend={"source_id": asset["id"]}, width=96, height=64)
        config.save_json(config.JOBS_PATH, [job])
        clip, full = (config.OUTPUTS_DIR / f"worker_{part}.mp4" for part in ("clip", "full"))
        clip.write_bytes(b"broken")
        full.write_bytes(b"broken")
        self._download(self._clip("continuation.mp4", audio=1))
        with self.assertLogs("h3_studio.jobs"):
            jobs._download_worker(job["id"])
        self.assertEqual(jobs._get_job(job["id"])["status"], "done")
        self.remote.download_view.assert_called_once()
        self.assertEqual(media.validate_video_output(clip), 24)
        self.assertGreaterEqual(media.validate_video_output(full), 48)
        # A playable file containing just the continuation is still incomplete.
        shutil.copyfile(clip, full)
        config.save_json(config.JOBS_PATH, [job])
        with self.assertLogs("h3_studio.jobs"):
            jobs._download_worker(job["id"])
        self.assertGreaterEqual(media.validate_video_output(full), 48)
        config.save_json(config.JOBS_PATH, [job])
        with patch.object(jobs, "join_clips") as merge:
            jobs._download_worker(job["id"])
            merge.assert_not_called()
        self.remote.download_view.assert_called_once()

    def test_matroska_longer_audio_does_not_extend_the_picture_track(self):
        path = self._clip("source.mkv", 2, audio=6)
        metadata = media.probe_media(path, "video")
        self.assertAlmostEqual(metadata["duration"], 2, delta=0.001)
        # Simulate a muxer that omitted the optional per-track DURATION tag.
        self.assertAlmostEqual(media._video_duration(path, {"avg_frame_rate": "24/1"}), 2, delta=0.001)
        job = sequence.create_job(dict(mode="ref"), config.DEFAULT_CONFIG, "https://worker.invalid",
                                  "Continue", {"image": [], "video": [], "audio": []}, "Ref2VA",
                                  {"local_path": str(path), "id": "src", "name": path.name}, 16, (96, 64))
        self.assertEqual(job["extend"]["frames"], 48)
        tail = media.make_segment_tail(path, self.data_dir / "tail.mp4", job["extend"]["frames"], 96, 64, 3)
        self.assertEqual(media.validate_video_output(tail), 48)
