"""Offline CLI checks for choosing finished videos in a portable project."""
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
import wave
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from h3_studio import cli, config, jobs, portable_videos, postprocess, project_package, projects
from tests.studio_test_case import StudioTestCase


class TestVideoPackageCLI(StudioTestCase):
    def setUp(self):
        super().setUp()
        record = projects.save({"name": "车站", "draft": {"version": 1, "mode": "text", "prompt": "清晨"}})
        self.pid = record["id"]
        self.output = self.data_dir / "迁移.zip"
        self.export = ("export", self.pid, str(self.output))
        self.videos = [
            dict(id="second", title="本地后期", size=100, has_draft=False, has_subtitles=True),
            dict(id="first", title="参考视频", size=80, has_draft=True, has_subtitles=False),
        ]

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                status = cli.main(["projects", *args])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, expected, err.getvalue())
        return err.getvalue() if status else json.loads(out.getvalue())

    def test_videos_lists_only_after_checking_the_project_exists(self):
        with patch.object(portable_videos, "choices", return_value=self.videos) as choices:
            self.assertEqual(self.invoke("videos", self.pid), self.videos)
            self.assertIn("项目不存在", self.invoke("videos", "0" * 16, expected=1))
            choices.assert_called_once_with(self.pid)

    def test_export_defaults_to_no_videos_and_does_not_scan_jobs(self):
        with (patch.object(portable_videos, "choices") as choices,
              patch.object(project_package, "export") as export):
            self.invoke(*self.export)
            choices.assert_not_called()
            body = export.call_args.args[0]
            self.assertEqual(body["project_id"], self.pid)
            self.assertEqual(body["video_ids"], [])
            self.assertNotIn("include", body)

    def test_select_videos_in_the_requested_order_with_drafts_by_default(self):
        with (patch.object(portable_videos, "choices") as choices,
              patch.object(project_package, "export") as export):
            self.invoke(*self.export, "--video", "first", "--video", "second", "--omit-sd-recipes")
            choices.assert_not_called()
            body = export.call_args.args[0]
            self.assertEqual(body["video_ids"], ["first", "second"])
            self.assertTrue(body["include_drafts"])
            self.assertTrue(body["omit_sd_recipes"])
            self.assertNotIn("video_ids", projects.read(self.pid))

    def test_all_videos_uses_project_choices_and_allows_omitting_drafts(self):
        with (patch.object(portable_videos, "choices", return_value=self.videos) as choices,
              patch.object(project_package, "export") as export):
            summary = self.invoke(*self.export, "--all-videos", "--without-post-drafts")
            self.assertEqual(summary["video_count"], 2)
            choices.assert_called_once_with(self.pid)
            body = export.call_args.args[0]
            self.assertEqual(body["video_ids"], ["second", "first"])
            self.assertFalse(body["include_drafts"])

    def test_conflicting_choices_fail_before_creating_the_zip(self):
        with (patch.object(portable_videos, "choices") as choices,
              patch.object(project_package, "export") as export):
            for flags in (("--video", "first", "--all-videos"), ("--manifest-only", "--video", "first"),
                          ("--all-videos", "--manifest-only")):
                with self.subTest(flags=flags):
                    self.invoke(*self.export, *flags, expected=2)
                    self.assertFalse(self.output.exists())
            choices.assert_not_called()
            export.assert_not_called()

    def test_failed_selection_leaves_no_partial_export(self):
        with patch.object(project_package, "export", side_effect=ValueError("成片缺失")):
            self.assertIn("成片缺失", self.invoke(*self.export, "--video", "lost", expected=1))
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_cli_transfers_selected_video_to_an_empty_studio_with_or_without_post_draft(self):
        clip = config.OUTPUTS_DIR / "source.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=128x96:r=24:d=2",
                        "-threads", "1", str(clip)], check=True, timeout=10)
        song = self.data_dir / "背景音乐.wav"
        with wave.open(str(song), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "pcm"))
            wav.writeframes(b"\0\0" * 32000)
        track = jobs.add_asset_file(song)
        job = dict(id="cut", project_id=self.pid, mode="post", status="done", local_file=clip.name,
                   postprocess={"srt": "1\n00:00:00,000 --> 00:00:01,000\n成片字幕\n", "burn": False})
        config.save_json(config.JOBS_PATH, [job, dict(job, id="outside", project_id="other")])
        draft = postprocess._settings({"srt": "尚在编辑的台词", "music_id": track["id"]})
        postprocess.update_draft("cut", {"revision": 0, "draft": draft})

        def destination(*args):
            env = dict(os.environ, H3_STUDIO_DATA=str(self.data_dir / "destination"),
                       H3_STUDIO_SECRETS=str(self.data_dir / "destination-secrets.json"))
            run = subprocess.run([sys.executable, "-B", "-m", "h3_studio", "projects", *args],
                                 env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(run.returncode, 0, run.stderr)
            return json.loads(run.stdout)

        self.assertEqual([v["id"] for v in self.invoke("videos", self.pid)], ["cut"])
        for name, options, count, with_draft in (
            ("仅项目", [], 0, False),
            ("保留后期", ["--video", "cut"], 1, True),
            ("仅成片", ["--all-videos", "--without-post-drafts"], 1, False),
        ):
            with self.subTest(name=name):
                path = str(self.data_dir / (name + ".zip"))
                self.invoke("export", self.pid, path, *options)
                report = destination("inspect", path)
                self.assertTrue(report["ready"])
                self.assertEqual(len(report.get("videos", [])), count)
                self.assertEqual([a["name"] for a in report["assets"]], [song.name] if with_draft else [])
                project = destination("import", path, "--name", name)
                videos = destination("videos", project["id"])
                self.assertEqual(len(videos), count)
                if videos:
                    self.assertNotEqual(videos[0]["id"], job["id"])
                    self.assertEqual(videos[0]["size"], clip.stat().st_size)
                    self.assertTrue(videos[0]["has_subtitles"])
                    self.assertEqual(videos[0]["has_draft"], with_draft)
