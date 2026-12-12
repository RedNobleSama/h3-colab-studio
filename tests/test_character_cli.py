"""Character references remain the first image from rewrite through video submission."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from PIL import Image

from h3_studio import cli, jobs
from tests.studio_test_case import StudioTestCase


class TestCharacterCLI(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.data_dir / "actor.png"
        Image.new("RGB", (48, 72), "blue").save(self.path)
        for name in ("run_rewrite", "submit_video_job", "add_asset_file", "_finish"):
            mock = patch.object(cli, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        save = patch.object(jobs, "save_output_to_library", return_value={"id": "portrait", "kind": "image"})
        self.save = save.start()
        self.addCleanup(save.stop)
        self._finish.return_value = 0
        self.add_asset_file.side_effect = lambda path: {"id": path.stem}
        self.submit_video_job.return_value = {
            "id": "video", "task": "Ref2VA", "width": 960, "height": 544, "seed": 17, "seconds": 10,
        }
        self.segments = ["On the platform.", "Inside the train.", "At the pier."]
        self.run_rewrite.return_value = {
            "prompt": "A traveler arrives.", "provider": "gemini", "seconds_used": 1,
            "segments": [{"prompt": text} for text in self.segments],
        }

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(list(args))
        self.assertEqual(status, expected, err.getvalue())
        return err.getvalue() if status else out.getvalue()

    def test_file_is_an_identity_reference_even_if_image_flags_come_first(self):
        self.invoke("video", "--image", "station.jpg", "--audio", "voice.wav", "--character", str(self.path),
                    "--video", "motion.mp4", "--image", "train.png", "--prompt", "@图片1 走进 @图片2 的车站")
        req = self.submit_video_job.call_args.args[0]
        self.assertEqual(req["mode"], "ref")
        self.assertEqual(req["character_id"], "actor")
        self.assertEqual(req["tray"], [{"id": name} for name in ("actor", "station", "train", "motion", "voice")])
        self.assertNotIn("first_id", req)
        self.assertNotIn("last_id", req)
        self.assertEqual(req["prompt"], "@图片1 走进 @图片2 的车站")
        self.save.assert_not_called()
        self.run_rewrite.assert_not_called()

    def test_job_uses_the_same_portrait_in_segment_rewrite_and_video(self):
        self.invoke("video", "--mode", "ref", "--character-job", "sd-job", "--segmented", "--seconds", "30",
                    "--rewrite", "--image", "sky.png", "--extend", "previous.mp4", "--prompt", "她抬头看向 @图片2")
        self.save.assert_called_once_with("sd-job", character=True)
        self.run_rewrite.assert_called_once()
        self.submit_video_job.assert_called_once()
        for call in (self.run_rewrite, self.submit_video_job):
            req = call.call_args.args[0]
            self.assertEqual(req["character_id"], "portrait")
            self.assertTrue(req["segmented"])
            self.assertEqual(req["tray"], [{"id": "portrait"}, {"id": "sky"}, {"id": "previous", "extend": True}])
        self.assertEqual(self.submit_video_job.call_args.args[0]["segment_prompts"], self.segments)

    def test_rewrite_only_handles_both_file_and_job(self):
        command = ("rewrite", "--mode", "ref", "--prompt", "听 @音频1", "--audio", "voice.wav")
        out = self.invoke(*command, "--character", str(self.path))
        self.assertEqual(out.strip(), "A traveler arrives.")
        self.assertEqual(self.run_rewrite.call_args.args[0]["character_id"], "actor")
        out = self.invoke(*command, "--character-job", "sd-job", "--segmented", "--seconds", "30")
        self.save.assert_called_once_with("sd-job", character=True)
        self.assertEqual(json.loads(out), self.segments)
        req = self.run_rewrite.call_args.args[0]
        self.assertEqual(req["character_id"], "portrait")
        self.assertEqual(req["tray"], [{"id": "portrait"}, {"id": "voice"}])
        self.submit_video_job.assert_not_called()

    def test_invalid_flags_fail_before_import_or_rewrite(self):
        bad = self.data_dir / "bad.png"
        bad.write_bytes(b"not an image")
        for command in ("video", "rewrite"):
            for flags in (("--mode", "text", "--character", str(self.path)),
                          ("--mode", "frames", "--character-job", "sd-job"),
                          ("--character", "motion.mp4"), ("--character", str(bad)),
                          ("--character-job", " "), ("--character-job", "sd-job", "--first", "a.jpg"),
                          ("--character", str(self.path), "--last", "b.jpg"),
                          ("--character-job", "sd-job", "--image", "voice.wav")):
                with self.subTest(command=command, flags=flags):
                    self.invoke(command, "--image", "sky.jpg", *flags, expected=1)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                cli.main([command, "--character", str(self.path), "--character-job", "sd-job"])
            self.assertEqual(ctx.exception.code, 2)
        self.invoke("rewrite", "--mode", "image", "--character-job", "sd-job", expected=1)
        self.save.assert_not_called()
        self.add_asset_file.assert_not_called()
        self.run_rewrite.assert_not_called()
        self.submit_video_job.assert_not_called()

    def test_incomplete_job_does_not_import_other_media_or_submit(self):
        self.save.side_effect = ValueError("该任务还没有已下载的本地成品。")
        message = self.invoke("video", "--character-job", "pending", "--audio", "voice.wav", "--rewrite", expected=1)
        self.assertIn("本地成品", message)
        self.add_asset_file.assert_not_called()
        self.run_rewrite.assert_not_called()
        self.submit_video_job.assert_not_called()

    def test_legacy_references_are_not_marked_as_characters(self):
        self.invoke("video", "--image", "first.png", "--prompt", "A house")
        req = self.submit_video_job.call_args.args[0]
        self.assertNotIn("character_id", req)
        self.assertEqual(req["tray"], [{"id": "first"}])
        self.save.assert_not_called()
