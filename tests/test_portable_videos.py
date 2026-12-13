"""Local-only tests for finished video and editable subtitle migration."""
import copy
import json
import shutil
import subprocess
import unittest
import uuid
from unittest.mock import patch

from h3_studio import config, jobs, media, portable_videos as videos, post_drafts, postprocess
from tests.studio_test_case import StudioTestCase


SRT = "1\n00:00:00,000 --> 00:00:00,800\n正式字幕\n"
UNFINISHED = "  1\n00:00:00,000 --> \n尚未校对的字幕\n\n"


def settings(**changes):
    return dict(postprocess._settings({}), srt=UNFINISHED, music_id="bg", voice_id="speech") | changes


def item(**changes):
    return dict(title="本地后期", ext=".mp4", srt=SRT, burn=True, draft=settings()) | changes


class TestSelectedVideos(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.src = config.OUTPUTS_DIR / "private-file.MP4"
        self.src.write_bytes(b"preview only")
        self.job = dict(id="original", project_id="tea", mode="ref", status="done",
                        width=320, height=240, seconds=8, finished=1_789_000_000,
                        prompt="private-idea", final_prompt="private-final", task="private-id",
                        colab_url="https://private.invalid", worker_token="private-key",
                        segments=[{"prompt": "private-episode"}], local_file=self.src.name)
        self.cut = dict(self.job, id="cut", mode="post", local_file="cut.mp4",
                        postprocess=dict(srt=SRT, burn=True, music_id="private-mixed"))
        (config.OUTPUTS_DIR / self.cut["local_file"]).write_bytes(b"another clip")
        config.save_json(config.JOBS_PATH, [self.cut, self.job])
        post_drafts.save("original", 3, settings())

    def test_choices_and_snapshot_are_scoped_ordered_and_private(self):
        records = [self.cut, self.job]
        hidden = [dict(status="queued"), dict(status="error"), dict(project_id="other"),
                  dict(project_id=None), dict(mode="image"), dict(mode="training"),
                  dict(local_file="empty.mp4"), dict(local_file="missing.mp4"),
                  dict(local_file="unsafe.mp4"), dict(local_file="../bad.mp4"), dict(local_file="audio.mp3")]
        (config.OUTPUTS_DIR / "unsafe.mp4").symlink_to(self.src)
        (config.OUTPUTS_DIR / "empty.mp4").touch()
        records.extend(dict(self.job, id=f"hidden{i}", **change) for i, change in enumerate(hidden))
        config.save_json(config.JOBS_PATH, records)
        with patch.object(jobs, "COMFY") as remote, patch.object(media, "probe_media") as probe:
            self.assertEqual(videos.choices(None), [])
            options = videos.choices("tea")
            self.assertEqual([choice["id"] for choice in options], ["cut", "original"])
            self.assertEqual(set(options[0]), {"id", "title", "size", "has_draft", "has_subtitles"})
            self.assertTrue(options[0]["has_subtitles"])
            self.assertFalse(options[0]["has_draft"])
            self.assertTrue(options[1]["has_draft"])
            self.assertFalse(options[1]["has_subtitles"])
            self.assertEqual(options[1]["size"], self.src.stat().st_size)
            self.assertIn("320×240", options[1]["title"])
            items, paths = videos.snapshot("tea", ["original", "cut"])
            self.assertEqual(paths, [self.src, config.OUTPUTS_DIR / self.cut["local_file"]])
            self.assertEqual(items[0], item(title=options[1]["title"], srt="", burn=False))
            self.assertEqual(items[1], item(title=options[0]["title"], draft=None))
            self.assertEqual(videos.validate(items), ["bg", "speech"])
            self.assertNotIn("private", json.dumps([options, items]))
            self.assertNotIn("original", json.dumps(items[0] | {"draft": None}))
            probe.assert_not_called()
            self.assertFalse(remote.mock_calls)
        for job in records[2:]:
            with self.subTest(job=job["id"]), self.assertRaises(ValueError):
                videos.snapshot("tea", [job["id"]])

    def test_only_explicit_drafts_and_no_mixed_audio_dependencies(self):
        self.assertEqual(videos.snapshot(None, []), ([], []))
        before = post_drafts.read("original")
        with patch.object(post_drafts, "read", side_effect=ValueError("bad draft")):
            self.assertEqual(len(videos.choices("tea")), 2)
            with self.assertRaisesRegex(ValueError, "后期草稿"):
                videos.snapshot("tea", ["original"])
            items, _ = videos.snapshot("tea", ["original", "cut"], include_drafts=False)
        self.assertEqual(videos.validate(items), [])
        self.assertTrue(all(x["draft"] is None for x in items))
        self.assertEqual(items[1]["srt"], SRT)
        self.assertNotIn(UNFINISHED, json.dumps(items, ensure_ascii=False))
        self.assertEqual(post_drafts.read("original"), before)

    def test_selection_errors_are_atomic_and_ids_are_not_paths(self):
        for selection in (["original", "original"], ["cut", "other"], [False], [None], [[]],
                          "original", ["../unsafe"], [""]):
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                videos.snapshot("tea", selection)
        for project in (None, "elsewhere", "", [], False):
            with self.subTest(project=project), self.assertRaises(ValueError):
                videos.snapshot(project, ["cut"])
        with self.assertRaises(ValueError):
            videos.snapshot("tea", ["cut"], include_drafts="true")
        self.src.unlink()
        with self.assertRaises(ValueError):
            videos.snapshot("tea", ["cut", "original"])

    def test_schema_rejects_unknown_fields_and_invalid_tracks_without_rewriting_text(self):
        valid = [item(), item(draft=settings(voice_id="bg", music_id="voice")), item(draft=None)]
        original = copy.deepcopy(valid)
        self.assertEqual(videos.validate(valid), ["bg", "speech", "voice"])
        self.assertEqual(valid, original)
        for invalid in (item(id="remote"), item(local_file="bad.mp4"), item(title=""), item(title="\n"),
                        item(title="https://example.com"), item(title="x" * 200), item(ext=".MP4"),
                        item(ext=".wav"), item(ext=[]), item(srt="unfinished"), item(burn=1),
                        item(srt="\ud800"), item(draft={}), item(draft=settings(srt="bad\x00")),
                        item(draft=settings(music_id="../../background.wav")), item(draft=settings(voice_id=4)),
                        item(draft=settings(token="bad")), item(draft=settings(voice_volume=900)), [], {}):
            with self.subTest(invalid=repr(invalid)[:120]), self.assertRaises(ValueError):
                videos.validate([invalid])
        with self.assertRaises(ValueError):
            videos.validate({})


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class TestStagedVideos(StudioTestCase):
    @staticmethod
    def render(path, *args):
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", *args,
                        "-movflags", "+faststart", str(path)], check=True, timeout=15)

    @staticmethod
    def dest():
        return config.OUTPUTS_DIR / f"restored_{uuid.uuid4().hex}.mp4"

    def test_video_track_controls_duration_and_imported_draft_can_be_reopened(self):
        path = self.dest()
        self.render(path, "testsrc2=s=96x64:r=24:d=1", "-f", "lavfi", "-i", "sine=d=2",
                    "-c:v", "libx264", "-threads", "1", "-c:a", "aac")
        original = item()
        mapping = {"bg": "music2", "speech": "voice2"}
        with patch.object(media, "probe_media", wraps=media.probe_media) as probe:
            job, draft = videos.stage(original, path, mapping)
            probe.assert_called_once_with(path, "video", local_only=True)
        self.assertEqual(original, item())
        self.assertEqual(job["id"], path.stem)
        self.assertEqual(job["mode"], "restored")
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["local_file"], path.name)
        self.assertEqual((job["width"], job["height"], job["seconds"]), (96, 64, 1))
        self.assertEqual(job["postprocess"], {"srt": SRT, "burn": True})
        self.assertEqual(draft, settings(music_id="music2", voice_id="voice2"))
        self.assertEqual(jobs.list_jobs(), [])
        self.assertIsNone(post_drafts.read(job["id"])["draft"])
        config.save_json(config.JOBS_PATH, [dict(job, project_id="new", project_name="副本")])
        post_drafts.save(job["id"], 1, draft)
        reopened = postprocess.prepare(job["id"], {})
        self.assertEqual(reopened["draft"], draft)
        self.assertEqual(reopened["srt"], SRT)
        reexport, files = videos.snapshot("new", [job["id"]])
        self.assertEqual(files, [path])
        self.assertEqual(reexport[0]["srt"], SRT)
        self.assertEqual(reexport[0]["draft"], draft)
        self.assertEqual(videos.validate(reexport), ["music2", "voice2"])
        with self.assertRaisesRegex(ValueError, "超出视频时长"):
            videos.stage(item(srt=SRT.replace("00,800", "01,800")), path, mapping)

    def test_reject_shortened_invalid_and_audio_only_clips(self):
        path = self.dest()
        self.render(path, "testsrc2=s=96x64:r=24:d=1", "-c:v", "libx264", "-threads", "1")
        plain = item(draft=None, srt="", burn=False)
        job, draft = videos.stage(plain, path, {})
        self.assertIsNone(draft)
        self.assertNotIn("postprocess", job)
        with self.assertRaisesRegex(ValueError, "配乐"):
            videos.stage(item(), path, {})
        path.write_bytes(path.read_bytes()[:path.stat().st_size * 2 // 3])
        self.assertEqual(media.probe_media(path, "video")["width"], 96)
        audio = self.dest()
        self.render(audio, "sine=d=1", "-c:a", "aac")
        invalid = self.dest()
        invalid.write_bytes(b"bad video")
        link = self.dest()
        link.symlink_to(path)
        for broken in (path, audio, invalid, link, self.data_dir / path.name):
            with self.subTest(file=broken), self.assertRaises(ValueError):
                videos.stage(plain, broken, {})
        self.assertFalse(jobs.list_jobs())

    def test_legacy_end_captions_follow_the_actual_interpolated_final_frame(self):
        # Earlier post jobs kept the source SRT when the 48 fps muxer rounded the
        # last frame down a few milliseconds. Such backups must still be editable.
        for index, rate in enumerate(("30", "60", "24000/1001", "30000/1001")):
            with self.subTest(rate=rate):
                source = config.OUTPUTS_DIR / f"source{index}.mp4"
                self.render(source, f"testsrc2=s=96x64:r={rate}:d=1.05", "-c:v", "libx264", "-threads", "1")
                job = dict(id=f"clip{index}", mode="text", status="done", prompt="「结尾」", local_file=source.name)
                jobs._record_job(job)
                old_srt = postprocess.prepare(job["id"], {})["srt"]
                rendered = postprocess.export_video(job["id"], {"interpolate": True, "srt": old_srt})
                path = config.OUTPUTS_DIR / rendered["local_file"]
                legacy = item(draft=None, burn=False, srt=old_srt)
                info, corrected = videos.check_video(legacy, path)
                self.assertEqual(legacy["srt"], old_srt)
                self.assertEqual(corrected, postprocess.normalize_srt(old_srt, info["duration"], from_whisper=True))
                self.assertEqual(corrected, rendered["postprocess"]["srt"])
                self.assertEqual(corrected, postprocess.normalize_srt(corrected, info["duration"]))
                dest = self.dest()
                shutil.copyfile(path, dest)
                restored, _ = videos.stage(legacy, dest, {})
                self.assertEqual(restored["postprocess"]["srt"], corrected)
