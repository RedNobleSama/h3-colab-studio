"""Exercise the CLI against a temporary cast and local assets only."""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from PIL import Image

from h3_studio import cli, config, jobs
from tests.studio_test_case import StudioTestCase


class TestCastCLI(StudioTestCase):
    def setUp(self):
        super().setUp()
        assets = []
        for name in ("lead", "a", "b", "left", "right", "full", "outfit"):
            image = config.LIBRARY_DIR / (name + ".png")
            Image.new("RGB", (32, 32), "purple").save(image)
            assets.append(dict(id=name, name=image.name, kind="image", file=image.name))
        assets.append(dict(id="voice", name="sample.wav", kind="audio", file="sample.wav"))
        (config.LIBRARY_DIR / "sample.wav").write_bytes(b"audio")
        config.save_json(config.ASSETS_PATH, assets)

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(list(args))
        self.assertEqual(status, expected, err.getvalue())
        return err.getvalue() if status else out.getvalue()

    def test_save_patch_list_and_clear_individual_links(self):
        self.invoke("characters", "save", "lead", "--name", "旅人", "--description", "短发",
                    "--left-id", "left", "--right-id", "right", "--full-id", "full", "--voice-id", "voice")
        self.invoke("characters", "links", "lead", "--outfit-id", "outfit", "--right-id", "-")
        row = json.loads(self.invoke("characters", "--json"))[0]
        self.assertEqual(row["views"], {"left": "left", "full": "full", "outfit": "outfit"})
        self.assertEqual((row["voice_id"], row["description"]), ("voice", "短发"))
        self.assertEqual(json.loads(self.invoke("characters", "--voices", "--json")),
                         [{"id": "voice", "filename": "sample.wav"}])
        self.invoke("characters", "links", "lead", "--voice-id", "-")
        profile = jobs.get_asset("lead")["character_profile"]
        self.assertNotIn("voice_id", profile)
        self.assertEqual(profile["views"], row["views"])
        for flags in (("--voice-id", "left"), ("--left-id", "lead"), ("--left-id", "full"), ("--left-id", "")):
            self.invoke("characters", "links", "lead", *flags, expected=1)
            self.assertEqual(jobs.get_asset("lead")["character_profile"], profile)
        self.invoke("characters", "links", "lead", "--clear-links")
        self.assertEqual(jobs.get_asset("lead")["character_profile"], {"name": "旅人", "description": "短发"})

    def test_both_commands_send_ordered_characters_and_reject_invalid_cast_before_import(self):
        for actor in ("a", "b"):
            self.invoke("characters", "save", actor, "--name", actor)
        options = ("--character-id", "lead", "--co-star-id", " a ", "--co-star-id", "b", "--prompt", "@图片3")
        video = dict(id="clip", width=480, height=480, seconds=8, task="Ref2VA", seed=1)
        with (
            patch.object(cli, "run_rewrite", return_value={"prompt": "hello"}) as rewrite,
            patch.object(cli, "submit_video_job", return_value=video) as submit,
            patch.object(cli, "_finish", return_value=0),
            patch.object(cli, "add_asset_file") as add,
        ):
            self.invoke("rewrite", *options)
            self.invoke("video", *options)
            for call in (rewrite.call_args, submit.call_args):
                req = call.args[0]
                self.assertEqual(req["co_star_ids"], ["a", "b"])
                text, chosen, _, _ = jobs.resolve_video_inputs(req)
                self.assertEqual(text, "<Picture 3>")
                self.assertEqual([a["id"] for a in chosen["image"]], ["lead", "a", "b"])
            for bad in (("--co-star-id", "a"), ("--character-id", "lead", "--co-star-id", "left"),
                        ("--character-id", "a", "--co-star-id", "a"), (*options, "--co-star-id", "lead"),
                        ("--character", "new.png", "--co-star-id", "b", "--co-star-id", "b")):
                self.invoke("video", *bad, "--image", "scene.png", expected=1)
            self.assertEqual(submit.call_count, 1)
            add.assert_not_called()

    def test_co_lead_picture_before_support_and_unprofiled_picture_allowed(self):
        self.invoke("characters", "save", "a", "--name", "店员")
        with patch.object(cli, "run_rewrite", return_value={"prompt": "hello"}) as rewrite:
            self.invoke("rewrite", "--character-id", "lead", "--co-star-id", "a",
                        "--co-lead-id", "left", "--prompt", "一起出发")
            req = rewrite.call_args.args[0]
            self.assertEqual(req["co_star_ids"], ["left", "a"])
            self.assertEqual([r["role"] for r in req["cast_roles"]], ["lead", "lead", "support"])
            self.assertEqual([a["id"] for a in jobs.resolve_video_inputs(req)[1]["image"]], ["lead", "left", "a"])
            self.invoke("rewrite", "--character-id", "lead", "--co-lead-id", "lead", "--prompt", "test", expected=1)
            self.assertEqual(rewrite.call_count, 1)

    def test_short_and_segmented_performer_preflight_and_ai_storyboard(self):
        path, board = config.DATA_DIR / "roles.json", config.DATA_DIR / "story.json"
        base = ("video", "--mode", "ref", "--character-id", "lead", "--co-lead-id", "a")
        path.write_text('[[{"subject": 2}]]', encoding="utf-8")
        opts = ("--shot-cast", str(path), "--check-only")
        take = json.loads(self.invoke(*base, *opts, "--prompt", "读信"))["takes"][0]
        self.assertEqual(take["shot_references"], [["<Picture 2>"]])
        board.write_text('["one", "two"]', encoding="utf-8")
        long = (*base, "--seconds", "20")
        self.invoke(*long, *opts, "--segment-prompts", str(board), expected=1)
        shots = [[dict(subject=1), dict(subject=2)], []]
        path.write_text(json.dumps(shots), encoding="utf-8")
        take = json.loads(self.invoke(*long, *opts, "--segment-prompts", str(board)))["takes"][0]
        self.assertEqual(take["shot_references"], [["<Picture 1>", "<Picture 2>"], []])
        response = dict(provider="gemini", seconds_used=1, shot_cast=shots, segments=[{"prompt":"a"}, {"prompt":"b"}])
        video = dict(id="clip", width=480, height=480, seconds=20, task="Ref2VA", seed=1)
        with (patch.object(cli, "run_rewrite", return_value=response),
              patch.object(cli, "submit_video_job", return_value=video) as submit,
              patch.object(cli, "_finish", return_value=0)):
            self.invoke(*long, "--segmented", "--rewrite", "--prompt", "走进书店")
            self.assertEqual(submit.call_args.args[0]["shot_cast"], shots)

    def test_portrait_consent_is_opt_in_and_follows_the_finalized_ai_shots(self):
        config.save_config({"rewriter":{"gemini":{"api_key":"fixture"}}})
        opts = ("video", "--mode", "ref", "--character-id", "lead", "--co-lead-id", "a",
                "--prompt", "等候，空镜", "--seconds", "20", "--segmented", "--rewrite")
        shots = [[dict(subject=2)], []]
        result = dict(provider="gemini", seconds_used=1, shot_cast=shots, segments=[{"prompt":"a"}, {"prompt":"b"}])
        video = dict(id="clip", width=480, height=480, seconds=20, task="Ref2VA", seed=1)
        with (patch.object(cli, "run_rewrite", return_value=result) as rewrite,
              patch.object(cli, "submit_video_job", return_value=video) as submit,
              patch.object(cli, "_finish", return_value=0)):
            self.invoke(*opts, "--compare-cast", expected=1)
            self.invoke("video", "--mode", "text", "--prompt", "云", "--compare-cast", "--auto-check-actions", expected=1)
            rewrite.assert_not_called()
            submit.assert_not_called()
            self.invoke(*opts, "--auto-check-actions")
            self.assertNotIn("portraits", submit.call_args.args[0]["action_review_consent"])
            notice = self.invoke(*opts, "--compare-cast", "--auto-repair-actions", "1")
            self.assertIn("第 1 段另附人物 2", notice)
            rows = submit.call_args.args[0]["action_review_consent"]["portraits"]
            self.assertEqual([[p["id"] for p in row] for row in rows], [["a"], []])
            self.assertNotIn("jpeg", str(rows))

    def test_extract_dialogue_local_preflight_and_submit_preserve_order(self):
        base = ("video", "--mode", "ref", "--character-id", "lead", "--co-lead-id", "a",
                "--prompt", "@图片1 问「伞呢？」 @图片2 回答「门边。」 @图片1 追问「哪边？」", "--extract-dialogue")
        with (patch.object(cli, "run_rewrite") as rewrite,
              patch.object(cli, "submit_video_job", return_value=dict(id="clip", width=480, height=480,
                                                                      seconds=10, task="Ref2VA", seed=1)) as submit,
              patch.object(cli, "_finish", return_value=0)):
            report = json.loads(self.invoke(*base, "--check-only"))
            self.assertEqual([p["subject"] for p in report["shot_cast"][0]], [1,2,1])
            self.assertEqual(report["takes"][0]["shot_references"], [["<Picture 1>", "<Picture 2>"]])
            self.invoke(*base, "--segmented", "--seconds", "30", expected=1)
            self.invoke(*base, "--check-actions", expected=1)
            self.invoke("video", "--mode", "text", "--extract-dialogue", expected=1)
            self.invoke("video", "--mode", "ref", "--character-id", "a", "--prompt", "他说「你好」",
                        "--extract-dialogue", expected=1)
            submit.assert_not_called()
            self.invoke(*base)
            self.assertEqual(submit.call_args.args[0]["shot_cast"], report["shot_cast"])
            rewrite.assert_not_called()

    def test_resume_stops_at_review_without_monitoring_or_queueing(self):
        job = dict(id="series", segmented=True, status="review", segment_index=1, segments=[{}, {}])
        config.save_json(config.JOBS_PATH, [job])
        with patch.object(cli, "_monitor") as monitor, patch.object(cli.time, "sleep") as sleep:
            text = self.invoke("resume", "series", expected=1)
        self.assertIn("第 2 段", text)
        self.assertIn("Web", text)
        self.assertIn("./h3 serve", text)
        monitor.assert_not_called()
        sleep.assert_not_called()
