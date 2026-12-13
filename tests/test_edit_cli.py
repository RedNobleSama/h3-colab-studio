"""Offline command-line checks for the local video editor."""
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, call, patch

import h3_studio
from h3_studio import cli


class TestEditCLI(unittest.TestCase):
    def setUp(self):
        self.editor = Mock(spec=["sources", "prepare", "export_video"])
        editor = patch.object(h3_studio, "editing", self.editor, create=True)
        editor.start()
        self.addCleanup(editor.stop)
        self.editor.prepare.side_effect = lambda ref: {
            **ref, "frames": 137, "duration": 5.71, "stamp": ref["source"] + "-stamp",
        }
        self.job = {"id": "local", "title": "山海", "status": "done"}
        self.editor.export_video.return_value = self.job

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                status = cli.main(["edit", *args])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, expected, err.getvalue())
        if status:
            self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        return json.loads(out.getvalue())

    def test_version_does_not_require_a_command_or_remote_worker(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as exit_status:
            cli.main(["--version"])
        self.assertEqual(exit_status.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), "h3-studio " + h3_studio.__version__)

    def test_list_exposes_copyable_refs_without_probing(self):
        items = [{"source": "asset", "id": "one", "title": "山"},
                 {"source": "job", "id": "two", "title": "海"}]
        self.editor.sources.return_value = items
        self.assertEqual(self.invoke("list"), [dict(items[0], ref="asset:one"), dict(items[1], ref="job:two")])
        self.editor.prepare.assert_not_called()
        self.editor.export_video.assert_not_called()

    def test_full_clip_defaults_and_no_implicit_project(self):
        self.assertEqual(self.invoke("export", "--clip", "job:abc-123"), self.job)
        self.editor.export_video.assert_called_once_with({
            "clips": [dict(source="job", id="abc-123", start=0, end=137, muted=False, stamp="job-stamp")],
            "canvas": "original", "fit": "contain", "subtitles": True, "title": "",
        })

    def test_order_repeated_sources_and_one_based_mute(self):
        project_id = "0123456789abcdef"
        self.invoke("export", "--clip", "job:x:1.5:5", "--clip", "asset:x", "--clip", "job:x:0:1.4",
                    "--mute", "2", "--mute", "3", "--canvas", "portrait_hd", "--fit", "cover",
                    "--no-subtitles", "--title", "山海", "--project-id", project_id)
        self.assertEqual(self.editor.prepare.call_args_list,
                         [call({"source": "job", "id": "x"}), call({"source": "asset", "id": "x"})])
        self.editor.export_video.assert_called_once_with({
            "clips": [
                dict(source="job", id="x", start=36, end=120, muted=False, stamp="job-stamp"),
                dict(source="asset", id="x", start=0, end=137, muted=True, stamp="asset-stamp"),
                dict(source="job", id="x", start=0, end=34, muted=True, stamp="job-stamp"),
            ],
            "canvas": "portrait_hd", "fit": "cover", "subtitles": False, "title": "山海", "project_id": project_id,
        })

    def test_invalid_clips_rejected_before_probing(self):
        self.assertEqual(cli._edit_clip("asset:quarter:0.1875:1")[2:], (5, 24))
        for clip in ("job", "job:", "file:x", "asset:../x", "job:x:1", "job:x:-0.01:1", "job:x:1:0",
                     "job:x:0:0.01", "job:x:NaN:1", "job:x:0:inf", "asset:x:0:1e308"):
            with self.subTest(clip=clip):
                self.assertIn("--clip", self.invoke("export", "--clip", clip, expected=2))
        self.editor.prepare.assert_not_called()
        self.editor.export_video.assert_not_called()

    def test_invalid_mute_or_out_of_bounds_trim(self):
        for index in ("0", "2", "1.5"):
            with self.subTest(index=index):
                self.assertIn("片段序号", self.invoke("export", "--clip", "job:x", "--mute", index, expected=1))
        self.editor.prepare.assert_not_called()
        self.assertIn("第 2 段", self.invoke("export", "--clip", "job:x", "--clip", "asset:y:0:6", expected=1))
        self.editor.export_video.assert_not_called()

    def test_export_requires_a_clip_and_valid_options(self):
        self.assertIn("--clip", self.invoke("export", expected=2))
        for option in ("--canvas", "--fit"):
            with self.subTest(option=option):
                self.assertIn(option, self.invoke("export", "--clip", "job:x", option, "bad", expected=2))
        self.assertIn("不能为空", self.invoke("export", "--clip", "job:x", "--project-id", "", expected=1))
        self.editor.prepare.assert_not_called()
        self.editor.export_video.assert_not_called()
