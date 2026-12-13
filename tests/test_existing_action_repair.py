"""Repairing existing films can spend the explicitly approved budget only on selected files."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from PIL import Image

from h3_studio import action_review, config, continuity, history, jobs, media, sequence, workflows
from tests import test_auto_director as fixture
from tests.test_action_repair import APPROVED, BAD, OK, UNSURE, reply
from tests.test_job_lifecycle import URL, OTHER


class TestExistingActionRepair(unittest.TestCase):
    def setUp(self):
        case = fixture.TestAutoDirector()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        self.remote, self.model, self.poll, self.decide = case.remote, case.llm, case.poll, case.decide
        self.decode = case.mock(action_review, "_decode", return_value=[Image.new("RGB", (16,16))] * 10)
        self.follow = case.mock(continuity, "inspect_following", return_value=fixture.CLEAN)
        self.model.return_value = reply(OK)
        media.validate_video_output.return_value = 243

        def publish(paths, lengths, dest, w, h):
            dest.write_bytes(b"movie")
            return dest

        case.join.side_effect = publish

    def old(self, single=False, **kw):
        req = dict(mode="text", colab_url=URL, seed=18, prompt="hand over")
        if not single:
            req.update(segmented=True, seconds=30, segment_prompts=["one", "two", "three"])
        item = jobs.submit_video_job(dict(req, **kw))
        for _ in range(1 if single else 3):
            item = self.poll(item)
        self.assertEqual(item["status"], "done", item)
        for mock in (self.remote, self.model, self.decode, self.case.join, self.follow):
            mock.reset_mock()
        return item

    @staticmethod
    def request(parent, indices=None, limit=1):
        files = ([s["file"] for s in parent["segments"]] if parent.get("segmented") else
                 [parent.get("clip_file") or parent["local_file"]])
        chosen = list(range(len(files))) if indices is None else indices
        return dict(revision=parent.get("review_revision", 0), colab_url=OTHER,
                    action_review_consent=dict(APPROVED, shots=len(chosen), limit=limit),
                    selection=[dict(index=i, file=files[i]) for i in chosen])

    def start(self, parent, indices=None, limit=1, **kw):
        result = jobs.repair_existing(parent["id"], dict(self.request(parent, indices, limit), **kw))
        return jobs._get_job(result["id"])

    def test_scan_replaces_only_bad_middle_and_rechecks_with_original_anchors(self):
        original = self.old(action_notes="手托盒底", long_take=True)
        self.model.side_effect = [reply(item) for item in (OK, BAD, OK, OK)]
        replacing = self.start(original, focus="查看最后谁拿着盒子")
        self.assertEqual((replacing["status"], replacing["segment_index"]), ("queued", 1))
        self.assertEqual(replacing["parent_id"], original["id"])
        self.assertEqual(replacing["colab_url"], OTHER)
        self.assertEqual(self.remote.queue_prompt.call_args.args[0], OTHER)
        graph = self.remote.queue_prompt.call_args.args[1]
        self.assertIn(BAD["fix"], graph[workflows.N_COND]["inputs"]["prompt"])
        self.assertEqual(media.make_segment_tail.call_args.args[0].name, original["segments"][0]["file"])
        done = self.poll(replacing)
        self.assertEqual(done["status"], "done")
        self.assertNotEqual(done["local_file"], original["local_file"])
        self.assertEqual(done["action_review"]["checks"], [1, 2, 1])
        self.assertEqual(done["action_review"]["retakes"], [0, 1, 0])
        self.assertEqual(self.remote.queue_prompt.call_count, 1)
        self.assertEqual(self.model.call_count, 4)
        for call in self.model.call_args_list:
            plan = json.loads(call.args[1]["messages"][1]["content"][0]["text"])["plan"]
            self.assertEqual(plan["review_focus"], "查看最后谁拿着盒子")
        before = [s["file"] for s in original["segments"]]
        after = [s["file"] for s in done["segments"]]
        self.assertEqual([x == y for x,y in zip(before,after)], [True,False,True])
        self.assertEqual([p.name for p in self.case.join.call_args.args[0]], after)
        self.assertEqual([c.args[0].name for c in self.decode.call_args_list],
                         [before[0], before[1], after[1], before[2]])
        self.follow.assert_called_once()
        self.assertEqual(self.follow.call_args.args[2].name, before[2])
        self.assertEqual(jobs._get_job(original["id"]), dict(original, review_revision=1))
        self.assertEqual(history.summary(done)["repair_existing"], [0,1,2])
        self.assertNotIn("查看最后谁拿着盒子", str(history.summary(done)))
        self.assertNotIn("private-test-key", str(done))
        jobs.delete_job(original["id"])
        self.assertTrue(all((config.OUTPUTS_DIR / f).exists() for f in before + after))
        jobs.delete_job(done["id"])
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [])

    def test_non_adjacent_only_no_regeneration_no_reencode_either_deletion_order(self):
        for parent_first in (True, False):
            parent = self.old()
            copy = self.start(parent, [0,2])
            self.assertEqual(copy["status"], "done")
            self.assertTrue(copy["reused_output"])
            self.assertEqual(copy["local_file"], parent["local_file"])
            self.assertEqual(copy["action_review"]["checks"], [1,0,1])
            self.assertNotIn("action_report", copy["segments"][1])
            self.assertEqual(self.model.call_count, 2)
            self.case.join.assert_not_called()
            self.remote.queue_prompt.assert_not_called()
            self.remote.upload_file.assert_not_called()
            self.remote.ensure_video_support.assert_not_called()
            first, second = (parent, copy) if parent_first else (copy, parent)
            jobs.delete_job(first["id"])
            self.assertTrue(all((config.OUTPUTS_DIR / n).exists() for n in sequence.output_files(second)))
            jobs.delete_job(second["id"])
            self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [])

    def test_only_selected_issues_can_spend_budget_and_replacement_becomes_context(self):
        original = self.old()
        self.model.side_effect = [reply(x) for x in (BAD, OK, BAD, OK)]
        first = self.start(original, [1,2])
        second = self.poll(first)
        self.assertEqual(second["segment_index"], 2)
        self.assertEqual(media.make_segment_tail.call_args.args[0].name, second["segments"][1]["file"])
        final = self.poll(second)
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["action_review"]["checks"], [0,2,2])
        self.assertEqual(final["action_review"]["retakes"], [0,1,1])
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
        self.assertNotIn("following", final["segments"][1].get("continuity", {}))

    def test_uncertain_approve_no_auto_draft_no_generation_only_next_selected_checked(self):
        parent = self.old()
        self.model.side_effect = [reply(UNSURE),reply(OK)]
        paused = self.start(parent, [0,2])
        self.assertEqual(paused["status"], "review")
        with self.assertRaises(ValueError):
            self.decide(paused, next_prompt="replace everything")
        with self.assertRaises(ValueError):
            jobs.suggest_segment(paused["id"], dict(consent=True, revision=0, segment_index=0))
        done = self.decide(paused)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["action_review"]["checks"], [1,0,1])
        self.remote.queue_prompt.assert_not_called()
        self.assertEqual(done["local_file"], parent["local_file"])

    def test_stop_remaining_or_restore_old_on_limit_no_unselected_submission(self):
        parent = self.old()
        self.model.side_effect = [reply(BAD), reply(BAD)]
        paused = self.poll(self.start(parent,[0,1]))
        self.assertEqual(paused["status"], "review")
        self.assertIn("上限", paused["review_message"])
        result = self.decide(paused, file=parent["segments"][0]["file"], disable_action_review=True)
        self.assertEqual(result["status"], "done")
        self.assertTrue(result["reused_output"])
        self.assertEqual(result["action_review"]["checks"], [2,0,0])
        self.assertEqual(self.remote.queue_prompt.call_count, 1)
        self.assertEqual(self.model.call_count, 2)

    def test_scan_only_without_worker_manual_retake_is_always_explicit(self):
        parent = self.old()
        self.model.side_effect = [reply(BAD), reply(OK)]
        paused = self.start(parent, [0,2], limit=0, colab_url="")
        self.assertEqual(paused["colab_url"], "")
        self.assertEqual(paused["status"], "review")
        self.remote.queue_prompt.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Colab"):
            self.decide(paused, "retake")
        manual = self.decide(paused, "retake", prompt="手托稳包裹。", colab_url=OTHER)
        review = self.poll(manual)
        self.assertEqual((review["status"], review["review_reason"]), ("review", "retake"))
        self.assertEqual(self.model.call_count, 1)
        done = self.decide(review)
        self.assertEqual(done["status"], "done")
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.remote.queue_prompt.call_count, 1)
        self.assertEqual(done["action_review"]["retakes"], [0,0,0])

    def test_legacy_lite_and_frames_inputs_preserved_and_shared_with_single_output(self):
        item = dict(id="key", file="key.png", name="key", kind="image", remote_name="key.png")
        Image.new("RGB", (32,32)).save(config.LIBRARY_DIR / item["file"])
        config.save_json(config.ASSETS_PATH, [item])
        for extra in ({"engine":"lite"}, {"mode":"frames","first_id":"key"},
                      {"mode":"ref","tray":["key"],"character_id":"key"}):
            parent = self.old(single=True, **extra)
            self.model.side_effect = [reply(BAD),reply(OK)]
            active = self.start(parent)
            self.assertTrue(active["single_take"])
            self.assertEqual(active["engine"], parent["engine"])
            self.assertEqual(active["task"], parent["task"])
            self.assertEqual(active["segments"][0]["seed"], 18)
            updated = self.poll(active)
            self.assertEqual(updated["status"], "done")
            self.assertNotEqual(updated["local_file"], parent["local_file"])
            self.assertIn(BAD["fix"], updated["final_prompt"])
            self.assertEqual(updated["segments"][0]["versions"][0]["file"], parent["local_file"])
            jobs.delete_job(updated["id"])
            self.assertTrue((config.OUTPUTS_DIR / parent["local_file"]).is_file())
            jobs.delete_job(parent["id"])

    def test_stale_wrong_or_duplicate_selection_budget_and_worker_rejected_without_cost(self):
        original = self.old()
        req = self.request(original)
        a,b,c = req["selection"]
        for changes in (dict(revision=True), dict(revision=1), dict(colab_url=""), dict(selection=[]),
                        dict(selection=[a,a,c]), dict(selection=[c,b,a]), dict(selection=[dict(a,index=False),b,c]),
                        dict(selection=[dict(a,file="elsewhere.mp4"),b,c]), dict(selection=[a,b]),
                        dict(focus="x\nbad"), dict(action_review_consent=dict(APPROVED,approved=False)),
                        dict(action_review_consent=dict(APPROVED,target={})), dict(unexpected={}),
                        dict(selection=None), dict(action_review_consent={})):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                jobs.repair_existing(original["id"], dict(req,**changes))
        with self.assertRaises(ValueError):
            jobs.repair_existing(original["id"], {k:v for k,v in req.items() if k!="colab_url"})
        self.model.assert_not_called()
        self.remote.queue_prompt.assert_not_called()
        self.assertEqual(jobs._read_jobs(), [original])
        self.start(original)
        with self.assertRaises(ValueError):
            self.start(original)
        self.assertEqual(self.model.call_count, 3)

    def test_legacy_extension_never_checks_the_assembled_movie_or_reinserts_a_second_source(self):
        original = self.old(single=True, mode="ref")
        video = dict(id="src", kind="video", name="private-source", file="private.mp4", has_audio=True)
        (config.LIBRARY_DIR / video["file"]).write_bytes(b"original")
        config.save_json(config.ASSETS_PATH, [video])
        (config.OUTPUTS_DIR / "tail.mp4").write_bytes(b"clip")
        original.update(tray=[dict(id="src",extend=True)], clip_file="tail.mp4",
                        extend=dict(source_id="src", context_length=22, source_name=video["name"]))
        config.save_json(config.JOBS_PATH, [original])
        with self.assertRaises(ValueError):
            self.start(original,selection=[dict(index=0,file=original["local_file"])])
        self.model.assert_not_called()
        self.model.side_effect = [reply(BAD), reply(OK)]
        with patch.object(media,"source_video_frames",return_value=70), patch.object(media,"conform_video"):
            result = self.poll(self.start(original))
        self.assertEqual(result["status"],"done")
        self.assertEqual(result["settings"]["extend"]["context_length"],22)
        self.assertEqual([call.args[0].name for call in self.decode.call_args_list],
                         ["tail.mp4",result["clip_file"]])
        self.assertNotIn("private-source",str(self.model.call_args_list))
        self.assertEqual(self.case.join.call_args.args[1],[70,243])
        self.assertEqual(len(self.case.join.call_args.args[0]),2)
        jobs.delete_job(original["id"])
        self.assertTrue((config.OUTPUTS_DIR / "tail.mp4").exists())
        jobs.delete_job(result["id"])
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()),[])

    def test_new_scan_never_inherits_previous_service_approval_or_counters(self):
        base = self.old()
        reviewed = self.start(base,[1],limit=0,focus="核对动作")
        self.assertEqual(reviewed["action_review"]["checks"],[0,1,0])
        self.model.side_effect = [reply(BAD),reply(OK)]
        redo = self.poll(self.start(reviewed,[1]))
        self.assertEqual(redo["action_review"]["checks"],[0,2,0])
        self.assertNotIn("focus",redo["action_review"])
        self.assertEqual(redo["action_review"]["retakes"],[0,1,0])
        self.assertEqual(self.remote.queue_prompt.call_count,1)
        fork = self.decide(redo,"retake",retake_only=True)
        self.assertNotIn("action_review",fork)
        self.assertNotIn("repair_existing",fork)
        self.assertEqual(self.poll(fork)["status"],"review")
        self.assertEqual(self.model.call_count,3)

    def test_trials_damaged_references_missing_takes_cannot_be_repaired(self):
        parent = self.old(single=True,trial_for=30,seconds=4)
        with self.assertRaises(ValueError):
            self.start(parent)
        film = self.old()
        (config.OUTPUTS_DIR / film["segments"][1]["file"]).unlink()
        with self.assertRaises(ValueError):
            self.start(film,[2])
        self.model.assert_not_called()
        self.remote.queue_prompt.assert_not_called()
        self.assertEqual(jobs._get_job(film["id"]),film)

    def test_cancel_restart_or_changed_file_cannot_resend_or_resume_other_shots_unattended(self):
        for action in ("cancel", "restart", "change"):
            original = self.old()
            with patch.object(jobs, "_start_transfer"):
                waiting = self.start(original)
            self.assertEqual(waiting["status"], "checking_actions")
            if action == "cancel":
                jobs.cancel_job(waiting["id"])
                jobs.retry_job(waiting["id"])
            elif action == "restart":
                jobs._transition(waiting, action_check_started=True)
                jobs.recover_jobs()
            else:
                (config.OUTPUTS_DIR / original["segments"][0]["file"]).write_bytes(b"new movie")
                jobs.recover_jobs()
            state = jobs._get_job(waiting["id"])
            self.assertEqual(state["status"], "review")
            self.model.assert_not_called()
            self.remote.queue_prompt.assert_not_called()
            self.assertEqual(jobs._get_job(original["id"])["status"], "done")
            jobs.cancel_job(waiting["id"])
