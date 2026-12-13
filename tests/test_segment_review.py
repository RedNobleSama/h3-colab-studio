"""Segment approvals, alternate takes, stale tabs and independent edits of completed films."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from h3_studio import config, jobs, media, server, workflows
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import OTHER, SUCCESS, URL, queue


class TestSegmentReview(StudioTestCase):
    def setUp(self):
        super().setUp()

        def mock(module, name, **kw):
            p = patch.object(module, name, **kw)
            self.addCleanup(p.stop)
            return p.start()

        self.remote = mock(jobs, "COMFY", spec=jobs.COMFY)
        self.remote.get_queue.return_value = queue()
        self.remote.get_history.return_value = SUCCESS
        self.remote.queue_prompt.side_effect = [f"pid{i}" for i in range(10)]
        self.remote.upload_file.side_effect = lambda url, path, remote_name, **kw: remote_name
        self.remote.download_view.side_effect = lambda url, info, dest: dest.write_bytes(dest.name.encode())
        mock(jobs, "probe_media", return_value={"width": 480})
        mock(media, "validate_video_output")
        mock(media, "ffmpeg_exe")
        mock(media, "ffprobe_exe")
        mock(media, "extract_last_frame")
        self.tail = mock(media, "make_segment_tail")
        self.join = mock(media, "join_segments", side_effect=self.assemble)
        self.addCleanup(self.wait)

    @staticmethod
    def assemble(paths, frames, dest, width, height):
        dest.write_bytes(b"".join(p.read_bytes() for p in paths))
        return dest

    def wait(self):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            with config.STORAGE_LOCK:
                if not jobs._TRANSFERRING:
                    return
            time.sleep(.005)
        self.fail("Transfer did not finish")

    def submit(self, **kw):
        req = dict(colab_url=URL, mode="text", prompt="a journey", seconds=16, segmented=True, review=True)
        return jobs.submit_video_job(dict(req, **kw))

    def poll(self, job):
        jobs.refresh_jobs(job["id"])
        self.wait()
        return jobs._get_job(job["id"])

    @staticmethod
    def request(job, action="approve", **kw):
        return {"action": action, "segment_index": job["segment_index"], "revision": job.get("review_revision", 0),
                **kw}

    def decide(self, job, action="approve", **kw):
        updated = jobs.review_segment(job["id"], self.request(job, action, **kw))
        self.wait()
        return jobs._get_job(updated["id"])

    def test_unchecked_policy_pauses_before_spending_on_next_shot(self):
        for data in (dict(segmented=True, review=True, review_on_unchecked=True),
                     dict(review_on_unchecked=True), dict(segmented=True, review_on_unchecked="yes")):
            with self.assertRaises(ValueError):
                jobs._segmented(data)
        with patch.object(jobs.continuity, "inspect_segment", side_effect=[
                RuntimeError("no decode"), dict(available=False, kind="", warning="")]):
            first = self.poll(self.submit(review=False, review_on_unchecked=True))
            self.assertEqual(first["review_reason"], "unchecked")
            self.assertFalse(first["segments"][0]["continuity"]["available"])
            self.assertEqual(self.remote.queue_prompt.call_count, 1)
            last = self.poll(self.decide(first))
            self.assertEqual(last["review_reason"], "unchecked")
            self.assertEqual(self.decide(last)["status"], "done")
            self.assertEqual(self.remote.queue_prompt.call_count, 2)

    def test_warning_mode_records_unknown_but_does_not_pause(self):
        with patch.object(jobs.continuity, "inspect_segment", return_value={"available": False}):
            second = self.poll(self.submit(review=False, review_on_warning=True))
            self.assertEqual(second["segment_index"], 1)
            self.assertFalse(second["segments"][0]["continuity"]["available"])
            self.assertEqual(self.remote.queue_prompt.call_count, 2)

    def test_waits_after_every_download_including_last_and_survives_restart(self):
        first = self.poll(self.submit())
        self.assertEqual(first["status"], "review")
        jobs.recover_jobs()
        self.poll(first)
        self.assertEqual(self.remote.queue_prompt.call_count, 1)
        self.assertEqual(jobs.list_jobs()[0]["progress"]["stage"], "review")
        with self.assertRaises(ValueError):
            jobs.delete_job(first["id"])
        jobs.cancel_job(first["id"])
        jobs.retry_job(first["id"])
        restored = jobs._get_job(first["id"])
        self.assertEqual(restored["status"], "review")
        with self.assertRaises(ValueError):
            self.decide(first)  # A stale tab after cancellation.
        second = self.poll(self.decide(restored, colab_url=OTHER))
        self.assertEqual(self.remote.queue_prompt.call_args.args[0], OTHER)
        self.assertEqual((second["status"], second["segment_index"]), ("review", 1))
        self.join.assert_not_called()
        self.assertEqual(self.decide(second)["status"], "done")
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
        self.join.assert_called_once()

    def test_retake_restores_its_own_action_and_replans_the_next_shot(self):
        first = self.poll(self.submit(segment_prompts=["端起杯子", "把杯子放下"], action_notes="只有一只杯子",
                                      shot_actions=["握住杯柄", "留在桌面上"]))
        original = first["segments"][0]
        revised = self.poll(self.decide(first, "retake", prompt="把杯子递给旁人", action_note="先托稳"))
        part = revised["segments"][0]
        self.assertEqual(part["action_note"], "先托稳")
        self.assertIn("handoff", part["action_cue"])
        self.assertNotIn("握住杯柄", part["action_cue"])
        self.assertEqual(part["versions"][0]["action_cue"], original["action_cue"])
        next_shot = self.poll(self.decide(revised, file=original["file"], next_prompt="放在托盘上",
                                          next_action_note="托盘接住杯底"))
        selected, following = next_shot["segments"]
        self.assertEqual(selected["action_note"], "握住杯柄")
        self.assertEqual(selected["action_cue"], original["action_cue"])
        self.assertIn("托盘接住杯底", following["action_cue"])
        self.assertNotIn("留在桌面上", following["action_cue"])
        self.assertNotIn("握住杯柄", following["action_cue"])
        done = self.decide(next_shot)
        fork = self.decide(done, "retake", segment_index=0, action_note="")
        self.assertNotIn("action_note", fork["segments"][0])
        self.assertIn("只有一只杯子", fork["segments"][0]["action_cue"])
        self.assertEqual(fork["segments"][1]["action_note"], "托盘接住杯底")
        self.assertEqual(jobs._get_job(done["id"])["segments"], done["segments"])

    def test_retake_preserves_original_and_approval_drives_continuation(self):
        first = self.poll(self.submit(seed=41))
        original = first["segments"][0]["file"]
        revised = self.poll(self.decide(first, "retake", prompt="slow turn", seed=0))
        self.assertEqual(revised["review_reason"], "retake")
        graph = self.remote.queue_prompt.call_args.args[1]
        self.assertEqual(graph[workflows.N_SAMPLER]["inputs"]["seed"], 0)
        part = revised["segments"][0]
        self.assertEqual(part["prompt"], "slow turn")
        self.assertTrue(part["action_cue"])
        self.assertEqual(graph[workflows.N_COND]["inputs"]["prompt"], "slow turn\n" + part["action_cue"])
        self.assertNotEqual(part["file"], original)
        self.assertEqual(part["versions"][0]["file"], original)
        self.assertNotEqual((config.OUTPUTS_DIR / original).read_bytes(),
                            (config.OUTPUTS_DIR / part["file"]).read_bytes())
        second = self.decide(revised, file=original)
        self.assertEqual(self.tail.call_args.args[0].name, original)
        self.assertEqual(second["seed"], 41)
        self.assertEqual(second["segments"][0]["versions"][0]["file"], part["file"])
        done = self.decide(self.poll(second))
        self.assertEqual(self.join.call_args.args[0][0].name, original)
        jobs.delete_job(done["id"])
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [])

    def test_completed_fork_shares_prefix_but_preserves_original_and_owns_new_output(self):
        old = self.poll(self.poll(self.submit(review=False)))
        self.assertEqual(old["status"], "done")
        old = jobs._transition(old, project_id="project", worker_seconds=90, worker_runs=2)
        old_path = config.OUTPUTS_DIR / old["local_file"]
        original = old_path.read_bytes()
        new = self.decide(old, "retake", segment_index=1, prompt="new ending", seed=123)
        self.assertEqual((new["parent_id"], new["project_id"]), (old["id"], "project"))
        self.assertNotIn("worker_seconds", new)
        self.assertNotIn("worker_runs", new)
        self.assertNotIn("local_file", new)
        self.assertEqual(new["segments"][0], old["segments"][0])
        with self.assertRaises(ValueError):
            self.decide(old, "retake", segment_index=1)
        done = self.decide(self.poll(new))
        self.assertEqual(self.remote.queue_prompt.call_count, 3)
        self.assertEqual(old_path.read_bytes(), original)
        self.assertNotEqual((config.OUTPUTS_DIR / done["local_file"]).read_bytes(), original)
        jobs.delete_job(old["id"])
        self.assertTrue((config.OUTPUTS_DIR / done["segments"][0]["file"]).exists())
        jobs.delete_job(done["id"])
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [])

    def completed_story(self):
        job = self.submit(seconds=30, seed=80, review=False, segment_prompts=["arrive", "wave", "leave"])
        for _ in range(3):
            job = self.poll(job)
        self.assertEqual(job["status"], "done")
        return job

    def test_single_retake_keeps_both_sides_and_joins_after_one_review(self):
        old = self.completed_story()
        old = jobs._transition(old, auto_direct=True, director_target={"provider": "example"}, worker_seconds=90)
        old_parts = old["segments"]
        with patch.object(media, "extract_segment_start") as guide:
            child = self.decide(old, "retake", segment_index=1, retake_only=True, match_next=True,
                                prompt="raise the cup", seed=312)
        self.assertEqual(child["status"], "queued")
        self.assertTrue(self.remote.ensure_video_support.call_args.kwargs["end_guide"])
        self.assertEqual(guide.call_args.args[0].name, old_parts[2]["file"])
        self.assertEqual(self.tail.call_args.args[0].name, old_parts[0]["file"])
        self.assertEqual(child["original_take_file"], old_parts[1]["file"])
        self.assertEqual(child["segments"][1]["versions"][-1]["file"], old_parts[1]["file"])
        for key in ("auto_direct", "director_target", "worker_seconds", "local_file"):
            self.assertNotIn(key, child)
        self.assertEqual(jobs._progress(dict(child, status="preparing"), {})["percent"], 0)
        with self.assertRaisesRegex(ValueError, "任务已更新"):
            self.decide(old, "retake", segment_index=1, retake_only=True)
        with patch.object(jobs.continuity, "inspect_segment", return_value=dict(
                available=True, kind="repeat", warning="前段重复")), patch.object(
                jobs.continuity, "inspect_following", return_value=dict(
                    available=True, kind="cut", warning="下一段跳切")):
            waiting = self.poll(child)
        self.assertEqual((waiting["status"], waiting["review_reason"]), ("review", "retake"))
        self.assertEqual(jobs._progress(waiting, {})["percent"], 97)
        self.assertEqual(waiting["segments"][1]["continuity"]["warning"], "前段重复 下一段跳切")
        self.assertEqual(waiting["segments"][::2], old_parts[::2])
        self.assertEqual(self.remote.queue_prompt.call_count, 4)
        jobs.recover_jobs()
        self.assertEqual(self.poll(waiting), waiting)
        with patch.object(jobs.direction, "suggest_next") as suggest:
            with self.assertRaises(ValueError):
                jobs.suggest_segment(waiting["id"], dict(self.suggestion_request(waiting), consent=True))
            suggest.assert_not_called()
        for extra in (dict(next_prompt="changed"), dict(keep_next_prompt=True), dict(disable_director=True),
                      dict(action="retake", retake_only=False), dict(match_next=True)):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.decide(waiting, **extra)
        with patch.object(jobs, "COMFY") as offline:
            done = self.decide(waiting)
            self.assertEqual(offline.mock_calls, [])
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["segments"][::2], old_parts[::2])
        self.assertEqual(jobs._get_job(old["id"])["segments"], old_parts)
        self.assertEqual([p.name for p in self.join.call_args.args[0]], [s["file"] for s in done["segments"]])
        self.assertEqual(self.remote.queue_prompt.call_count, 4)
        self.assertNotEqual(old["local_file"], done["local_file"])
        jobs.delete_job(old["id"])
        for file in (old_parts[0]["file"], old_parts[1]["file"], old_parts[2]["file"]):
            self.assertTrue((config.OUTPUTS_DIR / file).is_file())
        jobs.delete_job(done["id"])
        self.assertFalse(list(config.OUTPUTS_DIR.iterdir()))

    def test_single_retake_failure_can_restore_original_and_refork_normally(self):
        old = self.completed_story()
        child = self.decide(old, "retake", segment_index=0, retake_only=True, seed=91)
        self.assertFalse(self.remote.ensure_video_support.call_args.kwargs["end_guide"])
        self.remote.get_history.return_value = {"status": {"status_str": "error"}}
        failed = self.poll(child)
        self.assertEqual(failed["status"], "error")
        restored = self.decide(failed, "restore", file=old["segments"][0]["file"])
        self.assertEqual(restored["status"], "review")
        self.assertEqual(restored["seed"], 80)
        done = self.decide(restored)
        self.assertEqual(done["status"], "done")
        self.assertEqual((config.OUTPUTS_DIR / done["local_file"]).read_bytes(),
                         (config.OUTPUTS_DIR / old["local_file"]).read_bytes())
        self.assertEqual(self.remote.queue_prompt.call_count, 4)
        normal = self.decide(done, "retake", segment_index=1)
        for key in ("retake_only", "match_next", "original_take_file"):
            self.assertNotIn(key, normal)
        self.assertNotIn("file", normal["segments"][2])

    def test_single_retake_approval_can_use_original_after_more_attempts_or_failed_check(self):
        old = self.completed_story()
        queued = self.decide(old, "retake", segment_index=1, retake_only=True)
        with patch.object(jobs.continuity, "inspect_following", side_effect=RuntimeError):
            first = self.poll(queued)
        self.assertEqual(first["status"], "review")
        again = self.poll(self.decide(first, "retake", prompt="another try"))
        self.assertEqual(again["status"], "review")
        self.assertTrue(again["retake_only"])
        self.assertEqual(len(again["segments"][1]["versions"]), 2)
        original = old["segments"][1]["file"]
        done = self.decide(again, file=original)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["segments"][1]["file"], original)
        self.assertEqual(self.remote.queue_prompt.call_count, 5)

    def test_single_retake_rejects_invalid_scope_and_missing_suffix_before_submission(self):
        old = self.completed_story()
        for bad in (dict(retake_only=1), dict(retake_only="false"), dict(match_next=True),
                    dict(retake_only=True, match_next="yes"), dict(retake_only=True, match_next=True, segment_index=2),
                    dict(retake_only=False, match_next=True)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.decide(old, "retake", **dict({"segment_index": 1}, **bad))
        (config.OUTPUTS_DIR / old["segments"][2]["file"]).unlink()
        with self.assertRaisesRegex(ValueError, "第 3 段"):
            self.decide(old, "retake", segment_index=0, retake_only=True)
        self.assertEqual(self.remote.queue_prompt.call_count, 3)
        self.assertEqual(jobs._read_jobs(), [old])

    def test_replacing_neighbor_clears_only_checks_that_used_its_old_footage(self):
        old = self.completed_story()
        parts = [dict(s) for s in old["segments"]]
        unrelated = dict(available=True, kind="loop", warning="片内循环")
        incoming = dict(available=True, kind="cut", previous_segment=2, warning="原第 2 段接缝")
        outgoing = dict(available=True, kind="overlap", warning="与原第 2 段重叠")
        parts[0]["continuity"] = jobs.sequence.cut_checks(unrelated, outgoing)
        parts[2]["continuity"] = incoming
        old = jobs._transition(old, segments=parts)
        pending = self.poll(self.decide(old, "retake", segment_index=1, retake_only=True))
        new = self.decide(pending)
        self.assertEqual(new["segments"][0]["continuity"], unrelated)
        self.assertNotIn("continuity", new["segments"][2])
        self.assertEqual(jobs._get_job(old["id"])["segments"], parts)

    def test_invalid_decisions_cannot_spend_gpu_or_change_the_cut(self):
        for bad in [dict(review=1), dict(review="false"), dict(segmented=False)]:
            with self.assertRaises(ValueError):
                self.submit(**bad)
        waiting = self.poll(self.submit())
        for bad in [dict(action="other"), dict(segment_index=1), dict(revision=True), dict(file="../oops"),
                    dict(action="retake", seed=True), dict(action="retake", seed=2**64),
                    dict(action="retake", prompt=" "), dict(action="retake", prompt="<Picture 1>"),
                    dict(action="retake", prompt="@图片1"), dict(colab_url="")]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.decide(waiting, **bad)
        self.assertEqual(jobs._get_job(waiting["id"]), waiting)
        self.assertEqual(self.remote.queue_prompt.call_count, 1)

    def test_editing_next_clip_requires_approval_and_valid_continuation_labels(self):
        first = self.poll(self.submit(seed=15, segment_prompts=["Beginning", "Old ending"]))
        for bad in ({"next_prompt": " "}, {"next_prompt": 5}, {"next_prompt": "@图片1"},
                    {"next_prompt": "<Picture 2>"}, {"action": "retake", "next_prompt": "Wait."},
                    {"file": "../invalid.mp4", "next_prompt": "Must not persist."},
                    {"next_action_note": "@图片2"}, {"action": "retake", "action_note": "<d>落地</d>"},
                    {"action": "retake", "next_action_note": "Only when approving"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.decide(first, **bad)
        self.assertEqual(jobs._get_job(first["id"]), first)
        self.assertEqual(self.remote.queue_prompt.call_count, 1)

        edited = "Continue from <Picture 1> and cross the bridge."
        second = self.decide(first, next_prompt=f"  {edited}  ")
        self.assertEqual(second["segments"][0]["prompt"], "Beginning")
        self.assertEqual(second["segments"][1]["prompt"], edited)
        graph = self.remote.queue_prompt.call_args.args[1]
        self.assertEqual(graph[workflows.N_SAMPLER]["inputs"]["seed"], 16)
        self.assertIn(edited, graph[workflows.N_COND]["inputs"]["prompt"])
        self.assertNotIn("Old ending", graph[workflows.N_COND]["inputs"]["prompt"])
        final = self.poll(second)
        with self.assertRaises(ValueError):
            self.decide(final, next_prompt="Extra clip")
        self.assertEqual(jobs._get_job(final["id"]), final)
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
        self.join.assert_not_called()

    @staticmethod
    def suggestion_request(job):
        index = job["segment_index"]
        return dict(segment_index=index, revision=job["review_revision"], file=job["segments"][index]["file"],
                    next_prompt="Cross the bridge.", provider=config.load_config()["rewriter"]["provider"])

    @patch.object(jobs.direction, "suggest_next")
    def test_suggestion_rejects_missing_consent_stale_tabs_and_invalid_takes_before_call(self, suggest):
        first = self.poll(self.submit())
        revised = self.poll(self.decide(first, "retake", prompt="Different take"))
        req = self.suggestion_request(revised)
        for consent in ({}, {"consent": False}, {"consent": 1}, {"consent": "true"}):
            with self.subTest(consent=consent), self.assertRaisesRegex(ValueError, "确认"):
                jobs.suggest_segment(first["id"], dict(req, **consent))
        req["consent"] = True
        cfg = config.load_config()
        cfg["rewriter"]["provider"] = "openai"
        with patch.object(jobs, "load_config", return_value=cfg), self.assertRaisesRegex(ValueError, "服务已改变"):
            jobs.suggest_segment(first["id"], dict(req, provider="openai", base_url="https://other.invalid"))
        for bad in (dict(revision=first["review_revision"]), dict(revision=True), dict(segment_index=1),
                    dict(segment_index=False), dict(provider="other"), dict(file=None), dict(file="../outside.mp4"),
                    dict(next_prompt=" "), dict(next_prompt="<Picture 2>")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                jobs.suggest_segment(first["id"], dict(req, **bad))
        self.assertEqual(jobs._get_job(first["id"]), revised)
        final = self.poll(self.decide(revised))
        with self.assertRaises(ValueError):
            jobs.suggest_segment(final["id"], dict(self.suggestion_request(final), consent=True))
        suggest.assert_not_called()

    @patch.object(jobs.direction, "suggest_next")
    def test_suggestion_uses_selected_take_and_edited_draft_without_changing_job(self, suggest):
        first = self.poll(self.submit(segment_prompts=["Original opening", "Old ending"]))
        revised = self.poll(self.decide(first, "retake", prompt="New opening"))
        original = first["segments"][0]["file"]
        req = dict(self.suggestion_request(revised), consent=True, file=original, next_prompt="  Edited ending  ")
        suggest.return_value = {"prompt": "Continue <Picture 1> across the river.", "provider": req["provider"]}
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(.01,), daemon=True)
            thread.start()
            conn = HTTPConnection(*httpd.server_address, timeout=3)
            try:
                conn.request("POST", f"/api/jobs/{first['id']}/suggest-next", json.dumps(req))
                response = conn.getresponse()
                self.assertEqual((response.status, json.load(response)), (200, {"ok": True, **suggest.return_value}))
            finally:
                conn.close()
                httpd.shutdown()
                thread.join()
        suggest.assert_called_once()
        parts = suggest.call_args.args[0]["segments"]
        self.assertEqual(parts[0]["file"], original)
        self.assertEqual(parts[0]["prompt"], "Original opening")
        self.assertEqual(parts[1]["prompt"], "Edited ending")
        suggest.return_value = {"prompt": "<Picture 2>", "provider": req["provider"]}
        with self.assertRaises(ValueError):
            jobs.suggest_segment(first["id"], req)
        self.assertEqual(jobs._get_job(first["id"]), revised)
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
        self.join.assert_not_called()

    def test_character_is_protected_and_failed_retake_can_restore_prior_take_locally(self):
        asset = dict(id="hero", kind="image", file="p.png", remote_name="p.png",
                     character_profile={"name": "hero", "description": "green scarf"})
        config.save_json(config.ASSETS_PATH, [asset])
        (config.LIBRARY_DIR / "p.png").write_bytes(b"file")
        first = self.poll(self.submit(mode="ref", character_id="hero"))
        with self.assertRaises(ValueError):
            jobs.delete_asset("hero")
        jobs.remove_character_profile("hero")
        attempt = self.decide(first, "retake", prompt="come in")
        self.assertIn("green scarf", attempt["segments"][0]["prompt"])
        self.remote.get_history.return_value = {"status": {"status_str": "error"}}
        failed = self.poll(attempt)
        self.assertEqual(failed["status"], "error")
        original = first["segments"][0]["file"]
        restored = self.decide(failed, "restore", file=original)
        self.assertEqual(restored["status"], "review")
        self.assertEqual(restored["segments"][0]["file"], original)
        self.assertEqual(self.remote.queue_prompt.call_count, 2)

    def test_revised_film_keeps_original_cast_views_and_voice_assignments(self):
        assets = [dict(id=name, kind=kind, file=name, remote_name=name)
                  for name, kind in (("a", "image"), ("b", "image"), ("profile", "image"), ("voice", "audio"))]
        assets[0]["character_profile"] = dict(name="lead", description="purple", views={"left": "profile"})
        assets[1]["character_profile"] = dict(name="guest", description="black", voice_id="voice")
        config.save_json(config.ASSETS_PATH, assets)
        for asset in assets:
            (config.LIBRARY_DIR / asset["file"]).write_bytes(b"mock")
        first = self.submit(mode="ref", character_id="a", co_star_ids=["b"], review=False)
        done = self.poll(self.poll(first))
        jobs.remove_character_profile("a")
        jobs.remove_character_profile("b")
        revised = self.decide(done, "retake", segment_index=1, prompt="a new ending")
        self.assertEqual(revised["co_star_ids"], ["b"])
        wf = self.remote.queue_prompt.call_args.args[1]
        prompt = wf[workflows.N_COND]["inputs"]["prompt"]
        for expected in ("purple", "black", "<Picture 3> for the left profile", "<Audio 1> for the voice",
                         "<Subject 2>", "<Picture 4>", "a new ending"):
            self.assertIn(expected, prompt)
        self.assertEqual(wf["ri2"]["inputs"]["image"], "profile")
        self.assertEqual(wf["ra0"]["inputs"]["audio"], "voice")

    def test_concurrent_approvals_over_http_submit_just_once(self):
        first = self.poll(self.submit())
        with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(.01,), daemon=True)
            thread.start()

            def post(_):
                conn = HTTPConnection(*httpd.server_address, timeout=3)
                try:
                    conn.request("POST", f"/api/jobs/{first['id']}/review", json.dumps(self.request(first)))
                    response = conn.getresponse()
                    return response.status, json.load(response)["ok"]
                finally:
                    conn.close()

            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(post, range(2)))
            finally:
                httpd.shutdown()
                thread.join()
        self.wait()
        self.assertCountEqual(results, [(200, True), (400, False)])
        self.assertEqual(self.remote.queue_prompt.call_count, 2)
