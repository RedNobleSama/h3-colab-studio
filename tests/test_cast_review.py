"""Exercise exact JPEG consent, assignment scope and bounded visual repair without external calls."""
from __future__ import annotations

import base64
import io
import json
import unittest
from unittest.mock import patch

from PIL import Image

from h3_studio import (action_repair, action_review, batch, cast_review, config, continuity, history, jobs,
                       media, sequence, workflows)
from tests import test_auto_director as fixture
from tests.test_action_repair import APPROVED, BAD, OK, reply, samples
from tests import test_existing_action_repair as existing
from tests.test_job_lifecycle import URL

GOOD = dict(OK, issue="no_conflict", subjects=[])
SWAP = dict(BAD, issue="role_swap", subjects=[1, 2], evidence="蓝衣人拿出信封，红衣人接过。",
            fix="红衣人先伸出信封，蓝衣人接稳后红衣人才松手。")


class TestCastReview(unittest.TestCase):
    def setUp(self):
        case = fixture.TestAutoDirector()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case, self.model, self.remote, self.poll = case, case.llm, case.remote, case.poll
        case.mock(action_review, "_decode", side_effect=samples)
        case.mock(continuity, "inspect_following", return_value=fixture.CLEAN)
        self.model.return_value = reply(GOOD)
        media.validate_video_output.return_value = 240

        def publish(paths, lengths, dest, w, h):
            dest.write_bytes(b"movie")
            return dest

        self.case.join.side_effect = publish
        assets = []
        for aid, color in (("primary-red", "red"), ("primary-blue", "blue"), ("extra-yellow", "yellow"),
                           ("private-view", "purple"), ("private-scene", "teal")):
            file = aid + ".png"
            Image.new("RGB", (640, 320), color).save(config.LIBRARY_DIR / file)
            assets.append(dict(id=aid, name="local-" + aid, file=file, remote_name=file, kind="image"))
        (config.LIBRARY_DIR / "personal.wav").write_bytes(b"do not send")
        assets.append(dict(id="private-voice", kind="audio", name="speech", file="personal.wav", remote_name="sound.wav"))
        assets[1]["character_profile"] = dict(name="Private-Name", description="蓝色长衣",
                                              views={"left":"private-view"}, voice_id="private-voice")
        config.save_json(config.ASSETS_PATH, assets)
        self.req = dict(mode="ref", colab_url=URL, seed=18, seconds=30, segmented=True,
                        prompt="拿信，递信，空镜", segment_prompts=["等候", "递信", "街角"],
                        character_id="primary-red", co_star_ids=["primary-blue", "extra-yellow"],
                        cast_roles=[dict(role="lead", outfit="红衣"), dict(role="lead"), dict(role="support")],
                        tray=["private-scene"],
                        shot_cast=[[dict(subject=2, action="等待")],
                                   [dict(subject=2, action="接信", dialogue="谢谢。"), dict(subject=1, action="递信")], []])
        self.rows = cast_review.bindings(self.req, [0, 1, 2])
        self.approval = dict(APPROVED, portraits=self.rows)

    def shoot(self, policy=None):
        task = jobs.submit_video_job(dict(self.req, **({"action_review_consent":policy} if policy else {})))
        for _ in range(3):
            task = self.poll(task)
        self.assertEqual(task["status"], "done", task.get("review_message") or task.get("error"))
        return task

    def test_local_preview_only_accepts_ordered_library_images_and_strips_extra_data(self):
        people = cast_review.people(self.req, 1)
        self.assertEqual([p["subject"] for p in people], [1, 2])
        thumbs = cast_review.preview(dict(people=people))["portraits"]
        self.assertEqual([{k:v for k,v in p.items() if k != "jpeg"} for p in thumbs], self.rows[1])
        for item in thumbs:
            with Image.open(io.BytesIO(base64.b64decode(item["jpeg"]))) as im:
                self.assertEqual(im.size, (448, 224))
                self.assertEqual(im.format, "JPEG")
                self.assertFalse(im.getexif())
        for change in (None, [], [dict(people[0], subject=True)], [dict(people[0], path="file.png")],
                       [dict(people[0], id="private-voice")], [dict(people[0], id="../private-view")],
                       [dict(people[0], id=1)], people[::-1], [people[0]] * 2,
                       [dict(people[0], subject=4)], [people[0], dict(people[0], subject=2)]):
            with self.subTest(change=change), self.assertRaises(ValueError):
                cast_review.preview(dict(people=change))
        path = config.LIBRARY_DIR / "primary-blue.png"
        path.unlink()
        path.symlink_to(config.LIBRARY_DIR / "primary-red.png")
        with self.assertRaises(ValueError):
            cast_review.preview(dict(people=people))
        self.model.assert_not_called()
        self.remote.queue_prompt.assert_not_called()

    def test_binding_rejects_wrong_scope_weak_types_substitution_and_changed_pixels_before_gpu(self):
        one, both, empty = self.rows
        for rows in (None, False, [], [one, both], [one, both, one], [both, one, empty], [one, both[::-1], empty],
                     [one, [dict(both[0], subject=True), both[1]], empty],
                     [[dict(one[0], id="private-view")], both, empty],
                     [[dict(one[0], jpeg="malicious")], both, empty],
                     [[dict(one[0], digest="0"*64)], both, empty]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                jobs.submit_video_job(dict(self.req, action_review_consent=dict(APPROVED, portraits=rows)))
        Image.new("RGB", (640, 320), "green").save(config.LIBRARY_DIR / "primary-blue.png")
        with self.assertRaisesRegex(ValueError, "人物主图"):
            jobs.submit_video_job(dict(self.req, action_review_consent=self.approval))
        self.assertEqual(jobs.list_jobs(), [])
        self.remote.ensure_video_support.assert_not_called()
        self.remote.upload_file.assert_not_called()
        self.remote.queue_prompt.assert_not_called()
        self.model.assert_not_called()

    def test_only_authorized_portraits_follow_the_shot_across_a_role_swap_retake(self):
        self.model.side_effect = [reply(r) for r in (GOOD, SWAP, GOOD, OK)]
        task = jobs.submit_video_job(dict(self.req, action_review_consent=self.approval))
        for _ in range(4):
            task = self.poll(task)
        self.assertEqual(task["status"], "done", task.get("review_message") or task.get("error"))
        self.assertEqual(task["action_review"]["checks"], [1, 2, 1])
        self.assertEqual(task["action_review"]["retakes"], [0, 1, 0])
        self.assertNotIn("action_review", sequence.fork_plan(task))
        self.assertTrue(history.summary(task)["action_review"]["compare_cast"])
        self.assertNotIn("portraits", history.summary(task)["action_review"])
        self.assertNotIn("jpeg", str(task))
        middle = task["segments"][1]
        self.assertEqual(middle["action_report"]["compared"], [1, 2])
        first = middle["versions"][0]["action_report"]
        self.assertEqual((first["issue"], first["subjects"]), ("role_swap", [1, 2]))
        self.assertNotIn("compared", task["segments"][2]["action_report"])
        prompts = [c.args[1][workflows.N_COND]["inputs"]["prompt"] for c in self.remote.queue_prompt.call_args_list]
        self.assertEqual([SWAP["fix"] in p for p in prompts], [False, False, True, False])
        self.assertEqual([p.count("谢谢。") for p in prompts], [0,1,1,0])
        self.assertIn("Match <Subject 2> to <Picture 1>", prompts[0])
        for call, index in zip(self.model.call_args_list, [0, 1, 1, 2]):
            payload = call.args[1]
            content = payload["messages"][1]["content"]
            self.assertEqual(call.kwargs["retries"], 0)
            self.assertEqual(json.loads(content[0]["text"])["plan"]["on_camera"], task["shot_cast"][index])
            self.assertEqual([p["type"] for p in content[1:11]], ["image_url"] * 10)
            self.assertEqual(len(content), 11 + len(self.rows[index]) * 2)
            expected = cast_review.load(task, index)
            for i, portrait in enumerate(expected):
                self.assertIn(f"Subject {portrait.subject}", content[11+2*i]["text"])
                self.assertEqual(content[12+2*i]["image_url"]["url"].split(",")[1], portrait.preview()["jpeg"])
            for private in ("private-scene", "private-view", "personal.wav", "Private-Name", "primary-red",
                            "private-voice", "extra-yellow", "primary-blue", "private-test-key"):
                self.assertNotIn(private, str(payload))

    def test_default_and_old_authorizations_still_send_frames_only(self):
        self.model.return_value = reply(OK)
        with patch.object(cast_review, "load_people", side_effect=AssertionError("implicit portraits")):
            job = self.shoot(APPROVED)
        self.assertNotIn("portraits", job["action_review"])
        for call in self.model.call_args_list:
            self.assertEqual(len(call.args[1]["messages"][1]["content"]), 11)

    def test_changed_after_queue_pauses_before_billing_and_ignores_unchosen_images(self):
        task = jobs.submit_video_job(dict(self.req, action_review_consent=self.approval))
        Image.new("RGB", (640, 320), "black").save(config.LIBRARY_DIR / "primary-red.png")
        second = self.poll(task)
        self.assertEqual(second["status"], "queued")
        self.assertEqual(self.model.call_count, 1)
        result = self.poll(second)
        self.assertEqual(result["status"], "review")
        self.assertIn("人物主图", result["review_message"])
        self.assertEqual(result["action_review"]["checks"], [1,0,0])
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(self.remote.queue_prompt.call_count, 2)

    def test_changed_during_check_is_not_allowed_to_trigger_a_retake(self):
        def replace(*args, **kwargs):
            Image.new("RGB", (120, 32), "green").save(config.LIBRARY_DIR / "primary-blue.png")
            return reply(dict(SWAP, issue="appearance", subjects=[2]))

        self.model.side_effect = replace
        task = self.poll(jobs.submit_video_job(dict(self.req, action_review_consent=self.approval)))
        self.assertEqual(task["status"], "review")
        self.assertEqual(task["action_review"]["checks"], [1,0,0])
        self.assertIn("人物主图", task["review_message"])
        self.assertEqual(self.remote.queue_prompt.call_count, 1)

    def test_manual_preview_binds_cast_toggle_selected_stills_and_video_sample_numbers(self):
        job = self.shoot()
        args = dict(file=job["segments"][0]["file"], segment_index=0, status="done", revision=0)
        original = action_review.preview(job["id"], args)
        self.assertNotIn("portraits", original)
        with self.assertRaises(ValueError):
            action_review.preview(job["id"], dict(args, compare_cast=1))
        with self.assertRaises(ValueError):
            action_review.preview(job["id"], dict(args, segment_index=2, file=job["segments"][2]["file"], compare_cast=True))
        args["compare_cast"] = True
        preview = action_review.preview(job["id"], args)
        self.assertEqual([p["subject"] for p in preview["portraits"]], [2])
        permit = dict(args, preview_id=preview["preview_id"], expected_provider="openai", consent=True,
                      expected_model=fixture.TARGET["model"], expected_url=fixture.TARGET["base_url"])
        for invalid in (dict(permit, preview_id=original["preview_id"]), {k:v for k,v in permit.items() if k != "compare_cast"}):
            with self.assertRaises(ValueError):
                action_review.check(job["id"], invalid)
        self.model.assert_not_called()
        self.model.return_value = reply(dict(GOOD, frames=[1, 6]))
        result = action_review.check(job["id"], permit)
        self.assertEqual(result["compared"], [2])
        sent = self.model.call_args.args[1]["messages"][1]["content"]
        self.assertEqual(len(sent), 9)
        self.assertEqual(sent[-1]["image_url"]["url"].split(",")[1], preview["portraits"][0]["jpeg"])
        Image.new("RGB", (120, 32), "green").save(config.LIBRARY_DIR / "primary-blue.png")
        with self.assertRaises(ValueError):
            action_review.check(job["id"], permit)
        self.model.assert_called_once()

    def test_existing_film_only_selected_scope_can_supply_portraits(self):
        parent = self.shoot()
        self.remote.queue_prompt.reset_mock()
        params = existing.TestExistingActionRepair.request(parent, [0, 2], limit=0)
        params["action_review_consent"]["portraits"] = self.rows[:2]
        with self.assertRaises(ValueError):
            jobs.repair_existing(parent["id"], params)
        self.assertEqual(jobs._get_job(parent["id"]), parent)
        params["action_review_consent"]["portraits"] = self.rows[::2]
        self.model.side_effect = [reply(GOOD), reply(OK)]
        created = jobs.repair_existing(parent["id"], params)
        film = jobs._get_job(created["id"])
        self.assertEqual(film["status"], "done", film.get("review_message") or film.get("error"))
        self.assertEqual(film["action_review"]["portraits"], [self.rows[0], None, []])
        with self.assertRaises(ValueError):
            cast_review.approved(film, 1)
        self.assertEqual(film["action_review"]["checks"], [1, 0, 1])
        self.assertTrue(film["reused_output"])
        self.remote.queue_prompt.assert_not_called()

    def test_batch_binds_each_independent_job_and_never_confuses_order(self):
        req = {k:v for k,v in self.req.items() if k not in ("segmented", "segment_prompts", "shot_cast")}
        req.update(prompts=["桌前", "街边"], seconds=10)
        rows = cast_review.bindings(req, [0]) * 2
        self.assertEqual([item["subject"] for item in rows[0]], [1, 2, 3])
        approval = dict(APPROVED, shots=2, portraits=rows)
        with self.assertRaises(ValueError):
            batch.submit_videos(dict(req, action_review_consent=dict(approval, portraits=[*rows[:1], []])))
        self.remote.upload_file.assert_not_called()
        result = batch.submit_videos(dict(req, action_review_consent=approval))
        self.assertEqual(len(result["jobs"]), 2)
        for task in result["jobs"]:
            self.assertEqual(task["action_review"]["portraits"], rows[:1])
            self.assertEqual(self.poll(task)["status"], "done")
        self.assertEqual(self.model.call_count, 2)

    def test_invalid_subjects_citations_or_weak_evidence_never_drive_unattended_corrections(self):
        refs = cast_review.load(self.req, 1)
        for change in (dict(frames=[1,11]), dict(issue="bad"), dict(subjects=[1,3]), dict(subjects=[2]),
                       dict(subjects=[True,2]), dict(subjects=[1,1]), dict(issue="appearance", subjects=[]),
                       dict(issue="actor_target", subjects=[]), dict(extra=True), dict(subjects=None),
                       dict(issue="no_conflict"), dict(issue="uncertain")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                action_review._parse(json.dumps(dict(SWAP, **change)), 10, refs)
        for issue in cast_review.ISSUES:
            self.assertEqual(action_review._parse(json.dumps(dict(SWAP, issue=issue)), 10, refs)["issue"], issue)
        for text in ("人物 3 替换原来的收信人。", "Subject 2 exchanges roles with Subject 3.", "重新改写台词。"):
            with self.assertRaises(ValueError):
                action_repair.corrected_prompt({"prompt":"递信"}, text)
        self.model.return_value = reply(dict(SWAP, issue="appearance", subjects=[2], frames=[2]))
        task = self.poll(jobs.submit_video_job(dict(self.req, action_review_consent=self.approval)))
        self.assertEqual(task["status"], "review")
        report = task["segments"][0]["action_report"]
        self.assertEqual((report["verdict"], report["issue"], report["subjects"], report["fix"]),
                         ("uncertain", "uncertain", [], ""))
        self.assertEqual(self.remote.queue_prompt.call_count, 1)
