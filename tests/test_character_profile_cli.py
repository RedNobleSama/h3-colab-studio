"""Offline profile management and character selection from the local library."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from PIL import Image

from h3_studio import cli, config, jobs
from tests.studio_test_case import StudioTestCase


class TestCharacterProfileCLI(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.image = self.data_dir / "人物.png"
        Image.new("RGB", (60, 90), "blue").save(self.image)
        self.asset = jobs.add_asset_file(self.image)
        self.aid = self.asset["id"]
        self.stored = config.LIBRARY_DIR / self.asset["file"]
        self.profile = {"name": "小岚", "description": "黑色短发，银色圆框眼镜"}
        for name in ("submit_video_job", "run_rewrite", "_finish"):
            mock = patch.object(cli, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self._finish.return_value = 0
        self.run_rewrite.return_value = {"prompt": "A traveler arrives.", "provider": "gemini", "seconds_used": 1}
        self.submit_video_job.return_value = {
            "id": "video", "task": "Ref2VA", "width": 960, "height": 544, "seed": 17, "seconds": 10,
        }

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(list(args))
        self.assertEqual(status, expected, err.getvalue())
        return err.getvalue() if status else out.getvalue()

    def save_profile(self):
        self.invoke("characters", "save", self.aid, "--name", self.profile["name"],
                    "--description", self.profile["description"])

    def test_save_list_update_and_remove_profile_keep_the_original_image(self):
        original = self.stored.read_bytes()
        self.assertEqual(json.loads(self.invoke("characters", "--json")), [])
        self.assertIn("--all", self.invoke("characters"))
        self.save_profile()
        text = self.invoke("characters")
        for value in (self.aid, self.image.name, *self.profile.values()):
            self.assertIn(value, text)
        self.assertEqual(json.loads(self.invoke("characters", "--json")),
                         [{"id": self.aid, **self.profile, "filename": self.image.name}])
        self.invoke("characters", "save", self.aid, "--name", "旅人")
        self.assertEqual(jobs.get_asset(self.aid)["character_profile"], {"name": "旅人", "description": ""})
        self.invoke("characters", "remove", self.aid)
        self.assertNotIn("character_profile", jobs.get_asset(self.aid))
        self.assertEqual(self.stored.read_bytes(), original)
        self.assertEqual(json.loads(self.invoke("characters", "--json")), [])

    def test_all_includes_unprofiled_images_and_excludes_audio(self):
        self.save_profile()
        second = jobs.add_asset_file(self.image)
        config.save_json(config.ASSETS_PATH, [*jobs.list_assets(), {"kind": "audio", "id": "voice"}])
        self.assertNotIn(second["id"], self.invoke("characters"))
        self.assertIn(second["id"], self.invoke("characters", "--all"))
        rows = json.loads(self.invoke("characters", "--json", "--all"))
        self.assertEqual({row["id"] for row in rows}, {self.aid, second["id"]})
        unprofiled = next(row for row in rows if row["id"] == second["id"])
        self.assertEqual((unprofiled["name"], unprofiled["description"]), ("", ""))
        self.assertNotIn("file", unprofiled)

    def test_existing_image_does_not_require_a_profile_or_a_second_import(self):
        with patch.object(cli, "add_asset_file") as add, patch.object(jobs, "save_output_to_library") as save:
            self.invoke("video", "--character-id", self.aid, "--prompt", "她走进车站")
            self.save_profile()
            result = self.invoke("rewrite", "--mode", "ref", "--character-id", self.aid, "--prompt", "她走进车站")
            self.assertEqual(result.strip(), "A traveler arrives.")
            add.assert_not_called()
            save.assert_not_called()
        for call in (self.submit_video_job, self.run_rewrite):
            req = call.call_args.args[0]
            self.assertEqual(req["mode"], "ref")
            self.assertEqual(req["character_id"], self.aid)
            self.assertEqual(req["tray"], [{"id": self.aid}])
            self.assertNotIn("character_profile", req)
            self.assertNotIn("first_id", req)
        self.assertEqual(len(jobs.list_assets()), 1)

    def test_segmented_rewrite_and_generation_keep_first_slot_reserved(self):
        self.save_profile()
        self.run_rewrite.return_value.update(segments=[{"prompt": p} for p in ("one", "two", "three")])
        self.invoke("video", "--mode", "ref", "--character-id", self.aid, "--image", str(self.image),
                    "--prompt", "她走进 @图片2", "--segmented", "--seconds", "30", "--rewrite")
        req = self.submit_video_job.call_args.args[0]
        self.assertEqual(req["segment_prompts"], ["one", "two", "three"])
        self.assertEqual(req["tray"][0]["id"], self.aid)
        self.assertNotEqual(req["tray"][1]["id"], self.aid)
        self.assertEqual(self.run_rewrite.call_args.args[0]["character_id"], self.aid)

    def test_invalid_id_mode_or_source_fails_before_import(self):
        config.save_json(config.ASSETS_PATH, [self.asset, {"id": "clip", "kind": "video"}])
        with patch.object(cli, "add_asset_file") as add, patch.object(jobs, "save_output_to_library") as save:
            for command in ("rewrite", "video"):
                for flags in (("--character-id", " "), ("--character-id", "clip"), ("--character-id", "missing"),
                              ("--mode", "text", "--character-id", self.aid),
                              ("--mode", "frames", "--character-id", self.aid),
                              ("--character-id", self.aid, "--first", "start.jpg")):
                    with self.subTest(command=command, flags=flags):
                        self.invoke(command, "--image", "scene.jpg", *flags, expected=1)
                for other in ("--character", "--character-job"):
                    with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                        cli.main([command, "--character-id", self.aid, other, "other.png"])
                    self.assertEqual(ctx.exception.code, 2)
            self.stored.unlink()
            self.invoke("video", "--character-id", self.aid, "--image", "scene.jpg", expected=1)
            add.assert_not_called()
            save.assert_not_called()
        self.run_rewrite.assert_not_called()
        self.submit_video_job.assert_not_called()

    def test_failed_profile_changes_do_not_overwrite_existing_data(self):
        self.save_profile()
        self.invoke("characters", "save", self.aid, "--name", "  ", expected=1)
        self.invoke("characters", "save", self.aid, "--name", "x", "--description", "@图片2", expected=1)
        self.invoke("characters", "--all", "remove", self.aid, expected=1)
        self.invoke("characters", "remove", "missing", expected=1)
        self.assertEqual(jobs.get_asset(self.aid)["character_profile"], self.profile)
