"""Multi-person references stay aligned from story edits to the worker graph."""
from __future__ import annotations

from unittest.mock import Mock, patch

from PIL import Image

from h3_studio import cast, config, jobs, media, rewriter, sequence, workflows
from tests.studio_test_case import StudioTestCase


class TestCast(StudioTestCase):
    def setUp(self):
        super().setUp()
        assets = []
        for name in ("lead", "second", "third", "left", "full", "outfit", "scene", "other", "extra", "more"):
            filename = name + ".png"
            Image.new("RGB", (20, 28), "blue").save(config.LIBRARY_DIR / filename)
            assets.append(dict(id=name, kind="image", file=filename, remote_name=filename))
        for name in ("lead_voice", "other_voice", "music", "extra_audio"):
            filename = name + ".wav"
            (config.LIBRARY_DIR / filename).write_bytes(b"local audio reference")
            assets.append(dict(id=name, kind="audio", file=filename, remote_name=filename))
        config.save_json(config.ASSETS_PATH, assets)
        jobs.set_character_profile("lead", "本地主角", "黑色短发",
                                   views={"full": "full", "left": "left"}, voice_id="lead_voice")
        jobs.set_character_profile("second", "本地配角", "红色围巾", views={"outfit": "outfit"}, voice_id="other_voice")
        jobs.set_character_profile("third", "本地朋友", "绿色手提包")
        jobs.set_scene("scene", "  本地咖啡馆  ")
        self.request = dict(mode="ref", character_id="lead", co_star_ids=["second", "third"],
                            tray=["other", "third", "lead", "scene", "extra_audio", "music", "second"],
                            prompt="她们走进 @图片5，听到 @音频2。")

    def test_portraits_are_pinned_and_views_follow_explicit_references(self):
        text, chosen, task, _ = jobs.resolve_video_inputs(self.request)
        self.assertEqual(task, "Ref2VA")
        self.assertEqual(text, "她们走进 <Picture 4>，听到 <Audio 1>。")
        self.assertEqual([p["id"] for p in chosen["image"]],
                         ["lead", "second", "third", "scene", "left", "full", "outfit"])
        self.assertEqual([p["id"] for p in chosen["audio"]], ["music", "lead_voice", "other_voice"])
        self.assertEqual([p["subject"] for p in chosen["image"][:3]], [1, 2, 3])
        self.assertEqual(chosen["image"][0]["supplements"],
                         ["<Picture 5> for the left profile", "<Picture 6> for the full body", "<Audio 2> for the voice"])
        self.assertEqual(chosen["image"][1]["supplements"], ["<Picture 7> for the outfit", "<Audio 3> for the voice"])
        self.assertEqual(cast.job_metadata(chosen), dict(character_id="lead", co_star_ids=["second", "third"],
                                                         character_name="本地主角 · 本地配角 · 本地朋友"))
        prompt = rewriter.with_character_reference(text, chosen)
        self.assertEqual(prompt, rewriter.with_character_reference(prompt, chosen))
        parts = rewriter.video_reference_parts({"image_side": 32}, text, chosen)
        self.assertEqual(sum(kind == "image" for kind, _ in parts), 7)
        rewritten = "".join(value for kind, value in parts if kind == "text")
        for content in (prompt, rewritten):
            for marker in ("黑色短发", "红色围巾", "绿色手提包", "<Picture 7> for the outfit", "<Audio 2> for the voice",
                           "<Subject 3>"):
                self.assertIn(marker, content)
            self.assertNotIn("本地", content)  # Library labels stay local.

    def test_reuse_existing_slots_and_keep_views_bound_on_rename(self):
        changed = jobs.set_character_profile("lead", "新名称", "金色短发")
        self.assertEqual(changed["character_profile"]["views"], {"left": "left", "full": "full"})
        self.assertEqual(changed["character_profile"]["voice_id"], "lead_voice")
        _, chosen, _, _ = jobs.resolve_video_inputs(dict(self.request, tray=["full", "lead_voice"], prompt="说话"))
        self.assertEqual([i["id"] for i in chosen["image"]], ["lead", "second", "third", "full", "left", "outfit"])
        self.assertEqual([a["id"] for a in chosen["audio"]], ["lead_voice", "other_voice"])
        self.assertIn("<Picture 4> for the full body", chosen["image"][0]["supplements"])
        self.assertIn("<Audio 1> for the voice", chosen["image"][0]["supplements"])

    def test_explicit_leads_keep_picture_and_voice_numbers_through_prompt_changes_and_retake(self):
        roles = [dict(role="support"), dict(role="lead", appearance="棕色短发", outfit="白色短袖",
                                          voice="低音", personality="沉稳", action="负责送信"), dict(role="lead")]
        req = dict(self.request, cast_roles=roles, segmented=True)
        tagged, chosen, task, source = jobs.resolve_video_inputs(req)
        legacy = rewriter.with_character_reference(tagged, jobs.resolve_video_inputs(self.request)[1])
        text = rewriter.with_character_reference(legacy, chosen)
        self.assertEqual(text.count("equal co-lead"), 2)
        self.assertIn("Story role: supporting character", text.splitlines()[0])
        self.assertNotIn("main character", text)
        self.assertNotIn("红色围巾", text)
        self.assertEqual(text, rewriter.with_character_reference(text, chosen))
        self.assertEqual(legacy, rewriter.with_character_reference(text, jobs.resolve_video_inputs(self.request)[1]))
        parts = rewriter.video_reference_parts({"image_side": 32}, tagged, chosen)
        instructions = "".join(t for k, t in parts if k == "text")
        self.assertIn("equal protagonists", instructions)
        for value in ("棕色短发", "白色短袖", "低音", "沉稳", "负责送信", "<Audio 3> for the voice"):
            self.assertIn(value, instructions)
            self.assertIn(value, text.splitlines()[1])
        job = sequence.create_job(req, config.load_config(), "https://worker.invalid", tagged,
                                  chosen, task, source, 20, (848, 480))
        self.assertEqual(sequence.fork_plan(job)["cast_roles"], roles)
        jobs.set_character_profile("second", "本地配角", "不应出现")
        assets = {item["id"]: item for item in jobs.list_assets()}
        for prompt in [sequence._render_prompt(job, 1), sequence.validate_part_prompt(job, 0, "递信", assets)]:
            self.assertIn("棕色短发", prompt)
            self.assertEqual(prompt.count("equal co-lead"), 2)
            self.assertNotIn("不应出现", prompt)

    def test_explicit_cast_works_without_profiles_and_rejects_unbound_or_unsafe_traits(self):
        roles = [dict(role="lead")] * 3
        req = dict(self.request, co_star_ids=["other", "extra"], cast_roles=roles)
        tagged, chosen, *_ = jobs.resolve_video_inputs(req)
        self.assertEqual(rewriter.with_character_reference(tagged, chosen).count("equal co-lead"), 3)
        self.assertNotIn("cast_role", jobs.get_asset("other"))
        for raw in (None, False, {}, [], roles[:1], [dict(role="support")] * 3,
                    *([roles[0], roles[1], value] for value in (
                        None, {}, dict(role="extra"), dict(role="support", api_key="unsafe"),
                        dict(role="lead", appearance="x" * 121), dict(role="lead", voice="<Audio 1>"),
                        dict(role="lead", action="Ａ＠图片１"), dict(role="lead", outfit="a\nb")))):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                jobs.resolve_video_inputs(dict(req, cast_roles=raw))
        for opts in (dict(mode="text"), dict(mode="frames"), dict(character_id=None, co_star_ids=[])):
            with self.assertRaises(ValueError):
                jobs.resolve_video_inputs(dict(req, **opts))

    def test_invalid_links_duplicate_cast_and_stale_cast_are_rejected(self):
        for opts in ({"views": {"other": "scene"}}, {"views": {"left": "lead"}}, {"views": {"left": "music"}},
                     {"views": {"left": "scene", "right": "scene"}}, {"voice_id": "missing"}, {"voice_id": "scene"}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                jobs.set_character_profile("lead", "主角", **opts)
        for extras in (dict(co_star_ids=["lead"]), dict(co_star_ids=["third", "third"]),
                       dict(co_star_ids=["scene"]), dict(co_star_ids=["second", "third", "lead"]),
                       dict(co_star_ids="second"), dict(character_id=None), dict(expected_cast=[]),
                       dict(mode="frames"), dict(mode="text"), dict(co_star_ids=["missing"])):
            with self.subTest(extras=extras), self.assertRaises(ValueError):
                jobs.resolve_video_inputs(dict(self.request, **extras))
        jobs.set_character_profile("third", "三号", views={"right": "left"})
        with self.assertRaisesRegex(ValueError, "绑定"):
            jobs.resolve_video_inputs(self.request)
        jobs.set_character_profile("third", "三号", views={}, voice_id="lead_voice")
        with self.assertRaisesRegex(ValueError, "绑定"):
            jobs.resolve_video_inputs(self.request)

    def test_supplements_count_towards_audio_and_image_limits(self):
        for tray in (["music", "extra_audio"], ["scene", "other", "extra", "more"]):
            with self.subTest(tray=tray), self.assertRaises(ValueError):
                jobs.resolve_video_inputs(dict(self.request, tray=tray, prompt="一同出现"))
        (config.LIBRARY_DIR / "full.png").unlink()
        with self.assertRaisesRegex(ValueError, "缺失"):
            jobs.resolve_video_inputs(self.request)

    def test_scene_metadata_and_deletion_protection(self):
        self.assertEqual(jobs.get_asset("scene")["scene_name"], "本地咖啡馆")
        for aid, value in (("scene", "x" * 41), ("scene", "a\nb"), ("music", "公园"), ("missing", "公园")):
            with self.assertRaises(ValueError):
                jobs.set_scene(aid, value)
        self.assertNotIn("scene_name", jobs.set_scene("scene", " "))
        self.assertTrue((config.LIBRARY_DIR / "scene.png").is_file())
        for aid in ("left", "full", "lead_voice"):
            with self.assertRaisesRegex(ValueError, "绑定"):
                jobs.delete_asset(aid)
            self.assertTrue((config.LIBRARY_DIR / jobs.get_asset(aid)["file"]).is_file())
        jobs.remove_character_profile("lead")
        for aid in ("left", "full", "lead_voice"):
            jobs.delete_asset(aid)
        self.assertTrue((config.LIBRARY_DIR / "lead.png").is_file())

    def test_sd_recipe_survives_job_deletion_without_worker_or_tray_secrets(self):
        recipe = dict(engine="sdxl", checkpoint="portrait.safetensors", lora_name="sdxl/eyes.safetensors",
                      lora_strength=0.65, sampler="dpmpp_2m", scheduler="karras", steps=28, cfg=6.0,
                      denoise=0.55, task="I2I", aspect="9:16", seed=123, negative_prompt="blur",
                      final_prompt="A traveler", prompt="旅行者", tray=[{"id": "scene"}], width=768, height=1344)
        job = dict(recipe, id="portrait", mode="image", status="done", local_file="portrait.png",
                   tray=[{"id": "scene", "api_key": "hidden", "local_path": "/private"}],
                   colab_url="https://worker.invalid", api_key="hidden", settings={"token": "hidden"},
                   remote_output={"filename": "remote.png"})
        (config.OUTPUTS_DIR / job["local_file"]).write_bytes((config.LIBRARY_DIR / "lead.png").read_bytes())
        config.save_json(config.JOBS_PATH, [job])
        asset = jobs.save_output_to_library(job["id"], character=True)
        self.assertEqual(asset["sd_recipe"], recipe)
        self.assertEqual(jobs.save_output_to_library(job["id"]), asset)
        jobs.set_character_profile(asset["id"], "旅行者")
        jobs.delete_job(job["id"])
        self.assertEqual(jobs.get_asset(asset["id"])["sd_recipe"], recipe)
        self.assertNotIn("hidden", config.ASSETS_PATH.read_text(encoding="utf-8"))

    def test_only_sd_with_checkpoint_adds_recipe_on_reimport(self):
        job = dict(id="older", mode="image", task="T2I", status="done", local_file="older.png",
                   seed=0, engine="sd15", tray=[])
        (config.OUTPUTS_DIR / job["local_file"]).write_bytes((config.LIBRARY_DIR / "lead.png").read_bytes())
        config.save_json(config.JOBS_PATH, [job])
        asset = jobs.save_output_to_library(job["id"])
        self.assertNotIn("sd_recipe", asset)
        profile = jobs.set_character_profile(asset["id"], "旅人", views={"right": "scene"})
        for fields in (dict(engine="h3_image", checkpoint="other.safetensors"), dict(checkpoint="   ")):
            config.save_json(config.JOBS_PATH, [dict(job, **fields)])
            self.assertEqual(jobs.save_output_to_library(job["id"]), profile)
        job["checkpoint"] = "v1-5-pruned-emaonly.safetensors"
        config.save_json(config.JOBS_PATH, [job])
        current = jobs.save_output_to_library(job["id"], character=True)
        self.assertEqual(current["id"], asset["id"])
        self.assertEqual(current["character_profile"], profile["character_profile"])
        self.assertEqual(current["sd_recipe"]["seed"], 0)
        self.assertEqual(jobs.get_asset(asset["id"]), current)

    def test_next_segment_appends_continuity_after_all_cast_images(self):
        tagged, chosen, task, source = jobs.resolve_video_inputs(self.request)
        req = dict(self.request, segment_prompts=["Look towards <Picture 4>.", "Continue at <Picture 8>."])
        with patch.object(media, "ffmpeg_exe"), patch.object(media, "ffprobe_exe"):
            job = sequence.create_job(req, config.load_config(), "https://worker.invalid", tagged, chosen,
                                      task, source, 20, (848, 480))
        for part in job["segments"]:
            self.assertIn("<Picture 7> for the outfit", part["prompt"])
            self.assertIn("<Audio 3> for the voice", part["prompt"])
        job["segment_index"] = 1
        job["segments"][0]["file"] = "prior.mp4"
        (config.OUTPUTS_DIR / "prior.mp4").write_bytes(b"prior")
        client = Mock()
        client.upload_file.side_effect = lambda *args, **kwargs: kwargs["remote_name"]
        assets = {a["id"]: a for a in jobs.list_assets()}
        with patch.object(media, "make_segment_tail"), patch.object(media, "extract_last_frame"):
            graph, *_ = sequence.build_workflow(job, assets, client)
        self.assertEqual(graph["ri6"]["inputs"]["image"], "outfit.png")
        self.assertEqual(graph["ra2"]["inputs"]["audio"], "other_voice.wav")
        self.assertTrue(graph["ri7"]["inputs"]["image"].endswith("_1.png"))
        prompt = graph[workflows.N_COND]["inputs"]["prompt"]
        self.assertIn("<Picture 8> is the last frame", prompt)
        self.assertIn("Continue at <Picture 8>.", prompt)
