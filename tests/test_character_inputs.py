"""The same portrait has a stable role in every video prompt path."""
import json
from unittest.mock import patch

from PIL import Image

from h3_studio import config, jobs, media, rewriter, sequence
from tests.studio_test_case import StudioTestCase
from tests.test_storyboard import REF


class TestCharacterInputs(StudioTestCase):
    def setUp(self):
        super().setUp()
        photo = self.data_dir / "character.png"
        Image.new("RGB", (16, 20), "red").save(photo)
        self.character = jobs.add_asset_file(photo)
        self.request = dict(mode="ref", character_id=self.character["id"],
                            prompt="走进花店", colab_url="https://worker.invalid")

    def test_invalid_roles_do_not_submit_or_rewrite(self):
        config.save_json(config.ASSETS_PATH, [self.character, {"id": "voice", "kind": "audio"}])
        with patch.object(jobs, "COMFY") as client, patch.object(rewriter, "_http_json") as llm:
            for options in ({"mode": "text"}, {"mode": "frames", "first_id": self.character["id"]},
                            {"mode": "image"}, {"character_id": "voice"}, {"character_id": ""},
                            {"character_id": 34}, {"character_id": []}, {"prompt": "  "}):
                request = dict(self.request, **options)
                submit = jobs.submit_image_job if request["mode"] == "image" else jobs.submit_video_job
                for func in (jobs.run_rewrite, submit):
                    with self.subTest(options=options, func=func.__name__), self.assertRaises(ValueError):
                        func(request)
            (config.LIBRARY_DIR / self.character["file"]).unlink()
            with self.assertRaisesRegex(ValueError, "人物参考"):
                jobs.submit_video_job(self.request)
            self.assertFalse(client.mock_calls)
            llm.assert_not_called()

    def test_mentioning_voice_alone_keeps_only_designated_character(self):
        other = dict(self.character, id="other")
        config.save_json(config.ASSETS_PATH, [self.character, other, {"id": "voice", "kind": "audio", "file": "v.wav"}])
        req = dict(self.request, tray=["other", self.character["id"], "voice"], prompt="用 @音频1 的声音说话")
        text, chosen, task, _ = jobs.resolve_video_inputs(req)
        self.assertEqual((task, text), ("Ref2VA", "用 <Audio 1> 的声音说话"))
        self.assertEqual([item["id"] for item in chosen["image"]], [self.character["id"]])
        self.assertTrue(chosen["image"][0]["character"])
        del req["character_id"]
        self.assertEqual(jobs.resolve_video_inputs(req)[1]["image"], [])

    def test_both_rewriters_send_the_portrait_and_its_role(self):
        jobs.set_character_profile(self.character["id"], "私有别名", "银色圆框眼镜")
        for segmented in (False, True):
            output = json.dumps({"segments": [REF, REF]}) if segmented else "A cyclist."
            with self.subTest(segmented=segmented), patch.object(rewriter, "get_guide_text", return_value="guide"), \
                    patch.object(rewriter, "_call_gemini", return_value=output) as call:
                jobs.run_rewrite(dict(self.request, seconds=18, segmented=segmented))
                parts = call.call_args.args[3]
                self.assertEqual([p[0] for p in parts], ["text", "image"])
                self.assertIn(rewriter.CHARACTER_DIRECTION, parts[0][1])
                self.assertIn("银色圆框眼镜", parts[0][1])
                self.assertNotIn("私有别名", parts[0][1])
                self.assertIn("<Subject 1>", parts[0][1])
                if segmented:
                    self.assertIn('"continuation_frame": "<Picture 2>"', parts[0][1])

    def test_profile_edits_do_not_change_queued_shots_or_send_unseen_notes(self):
        hero = self.character["id"]
        jobs.set_character_profile(hero, "本地角色", "一颗泪痣")
        req = dict(self.request, expected_character_description="一颗泪痣")
        tagged, chosen, task, source = jobs.resolve_video_inputs(req)
        with patch.object(media, "ffmpeg_exe"), patch.object(media, "ffprobe_exe"):
            series = sequence.create_job(req, config.load_config(), req["colab_url"], tagged, chosen, task,
                                         source, 20, (848, 480))
        jobs.set_character_profile(hero, "新名称", "黑色卷发")
        self.assertEqual(series["character_name"], "本地角色")
        for part in series["segments"]:
            self.assertEqual(part["prompt"].count("一颗泪痣"), 1)
            self.assertNotIn("本地角色", part["prompt"])
            self.assertNotIn("黑色卷发", part["prompt"])
        with patch.object(jobs, "COMFY") as client, patch.object(rewriter, "_http_json") as llm:
            for func in (jobs.run_rewrite, jobs.submit_video_job):
                with self.assertRaisesRegex(ValueError, "外观要点"):
                    func(req)
            self.assertFalse(client.mock_calls)
            llm.assert_not_called()
            client.upload_file.return_value = "hero.png"
            client.queue_prompt.return_value = "new-video"
            job = jobs.submit_video_job(dict(self.request, final_prompt=series["segments"][0]["prompt"]))
            self.assertEqual(job["character_name"], "新名称")
            graph = json.dumps(client.queue_prompt.call_args.args[1], ensure_ascii=False)
            self.assertEqual(graph.count("黑色卷发"), 1)
            self.assertNotIn("一颗泪痣", graph)
            self.assertNotIn("新名称", graph)
            self.assertIn("走进花店", graph)

    def test_regular_scene_reference_ignores_profile(self):
        hero = self.character["id"]
        jobs.set_character_profile(hero, "本地角色", "黑色卷发")
        _, chosen, _, _ = jobs.resolve_video_inputs(dict(mode="ref", tray=[hero], prompt="取景"))
        self.assertEqual(rewriter.with_character_reference("取景", chosen), "取景")
        self.assertNotIn("黑色卷发", rewriter.video_reference_parts({}, "取景", chosen)[0][1])

    def test_hand_edited_lite_and_segment_prompts_keep_identity_in_retention_section(self):
        structured = "\n\n".join(f"{key}:\n{value}" for key, value in REF.items())
        with patch.object(jobs, "COMFY") as client:
            client.upload_file.return_value = "portrait.png"
            client.queue_prompt.return_value = "test"
            job = jobs.submit_video_job(dict(self.request, engine="lite", final_prompt=structured))
            wf = client.queue_prompt.call_args.args[1]
        node = next(n for n in wf.values() if n["class_type"] == "MiniMaxH3ReferenceToVideo")
        final = node["inputs"]["prompt"]
        self.assertEqual(final, job["final_prompt"])
        self.assertIn("retention_analysis:\n" + rewriter.CHARACTER_DIRECTION, final)
        self.assertTrue(final.startswith("subject_definitions:"))
        self.assertTrue(final.endswith("non_diegetic_music:\nN/A"))
        tagged, chosen, task, source = jobs.resolve_video_inputs(self.request)
        req = dict(self.request, segment_prompts=[final, "Turn to the camera."])
        with patch.object(media, "ffmpeg_exe"), patch.object(media, "ffprobe_exe"):
            series = sequence.create_job(req, config.load_config(), req["colab_url"], tagged, chosen, task,
                                         source, 16, (848, 480))
        for part in series["segments"]:
            self.assertEqual(part["prompt"].count(rewriter.CHARACTER_DIRECTION), 1)
