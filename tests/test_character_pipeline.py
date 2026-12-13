"""Pass an SD portrait to H3 on the same local ComfyUI worker."""
import json
import shutil
import subprocess
import threading
import time
import unittest
import urllib.parse
from unittest.mock import patch

from PIL import Image

from h3_studio import config, jobs, media, postprocess, projects, workflows
from h3_studio.rewriter import CHARACTER_DIRECTION
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import SUCCESS
from tests.test_sd_workflow import LocalComfyHandler, local_worker


class LocalVideoHandler(LocalComfyHandler):
    """Return synthetic video for H3 graphs, leaving the SD routes unchanged."""

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path.startswith("/history/"):
            pid = url.path.split("/")[-1]
            graph = self.server.prompts[pid]["prompt"]
            if workflows.N_COND in graph:
                output = {"filename": f"{pid}.mp4", "type": "output"}
                status = {"messages": [["execution_start", {"timestamp": 1000}],
                                       ["execution_success", {"timestamp": 3500}]]}
                self.respond({pid: {"status": status, "outputs": {"sv": {"videos": [output]}}}})
                return
        if url.path == "/view" and urllib.parse.parse_qs(url.query)["filename"][0].endswith(".mp4"):
            data = self.server.video
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()


class TestCharacterPipeline(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.worker = local_worker()
        self.addCleanup(self.worker.server_close)
        thread = threading.Thread(target=self.worker.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.worker.shutdown)
        config.save_config({"colab_url": f"http://127.0.0.1:{self.worker.server_port}"})

    def poll(self, job, timeout=4):
        jobs.refresh_jobs(job["id"])
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with config.STORAGE_LOCK:
                if job["id"] not in jobs._TRANSFERRING:
                    return jobs._get_job(job["id"])
            time.sleep(0.01)
        self.fail("Timed out waiting for the local transfer")

    def portrait(self, **kwargs):
        image = jobs.submit_image_job(dict(mode="image", engine="sdxl", prompt="portrait", seed=7, **kwargs))
        self.assertEqual(image["task"], "T2I")
        done = self.poll(image)
        self.assertEqual(done["status"], "done", done.get("error"))
        asset = jobs.save_output_to_library(done["id"], character=True)
        self.assertEqual(asset["kind"], "image")
        return done, asset

    def assert_character(self, pid, *, second_image=None):
        graph = self.worker.prompts[pid]["prompt"]
        node = graph[workflows.N_COND]
        self.assertEqual(node["class_type"], "MiniMaxH3ReferenceToVideo")
        inputs = node["inputs"]
        self.assertNotIn("first_frame", inputs)
        self.assertNotIn("kf0", graph)
        self.assertEqual(inputs["prompt"].count(CHARACTER_DIRECTION), 1)
        self.assertIn("<Picture 1>", inputs["prompt"])
        self.assertEqual(inputs["ref_images.ref_image_0"], ["ri0", 0])
        self.assertEqual(graph["ri0"]["inputs"]["image"], "inputs/source1.png")
        if second_image:
            self.assertIn("<Picture 2>", inputs["prompt"])
            self.assertEqual(inputs["ref_images.ref_image_1"], ["ri1", 0])
            self.assertEqual(graph["ri1"]["inputs"]["image"], second_image)
        else:
            self.assertNotIn("ref_images.ref_image_1", inputs)
            self.assertNotIn("<Picture 2>", inputs["prompt"])
        return inputs["prompt"]

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_30s_sd_portrait_director_pause_duplicate_retake_and_finish(self):
        calls = []

        class DirectorHandler(LocalVideoHandler):
            def do_POST(self):
                if self.path != "/v1/chat/completions":
                    return super().do_POST()
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                parts = body["messages"][1]["content"]
                context = json.loads(parts[0]["text"])
                calls.append((context, [p["type"] for p in parts]))
                prompt = context["next_draft"] + "\n按当前画面继续。"
                self.respond({"choices": [{"finish_reason": "stop", "message": {"content": prompt}}]})

        self.worker.RequestHandlerClass = DirectorHandler
        target = dict(provider="openai", base_url=f"http://127.0.0.1:{self.worker.server_port}/v1", model="local")
        config.save_config({"rewriter": {"provider": "openai", "image_side": 64,
                                          "openai": {"base_url": target["base_url"], "model": "local"}}})

        def footage(source):
            path = self.data_dir / "offline.mp4"
            subprocess.run(["ffmpeg", "-y", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                            source + ":r=24:d=10.25", "-c:v", "libx264", "-threads", "1",
                            "-preset", "ultrafast", str(path)], check=True, timeout=15)
            self.worker.video = path.read_bytes()

        def decide(job, action, **extra):
            jobs.review_segment(job["id"], dict(action=action, revision=job["review_revision"],
                                                segment_index=job["segment_index"], **extra))
            deadline = time.monotonic() + 20
            while job["id"] in jobs._TRANSFERRING and time.monotonic() < deadline:
                time.sleep(.01)
            result = jobs._get_job(job["id"])
            self.assertEqual(result["status"], "queued", result.get("error"))
            return result

        _, asset = self.portrait()
        jobs.set_character_profile(asset["id"], "岚", "绿色围裙")
        footage("testsrc2=size=256x192")
        series = jobs.submit_video_job(dict(
            mode="ref", character_id=asset["id"], seconds=30, resolution="480p", aspect="1:1",
            segmented=True, seed=11, auto_direct=True, director_consent=target, review_on_warning=True,
            long_take=True, continuity_notes="白瓷杯", segment_prompts=["进店", "取杯子", "端上咖啡"],
        ))
        second = self.poll(series, timeout=20)
        self.assertEqual(second["status"], "queued", second.get("review_message"))
        self.assertIn("按当前画面继续", self.assert_character("test-2", second_image="inputs/source3.png"))
        # The server deliberately returns the exact same moving clip a second time.
        paused = self.poll(second, timeout=20)
        self.assertEqual((paused["status"], paused["review_reason"]), ("review", "warning"))
        self.assertEqual(paused["segments"][1]["continuity"]["kind"], "repeat")
        self.assertEqual((len(calls), len(self.worker.prompts)), (1, 3))
        footage("color=teal:s=256x192")
        replacement = self.poll(decide(paused, "retake", prompt="换成右手取杯"), timeout=20)
        self.assertEqual(replacement["review_reason"], "retake")
        self.assertEqual(len(calls), 1)
        footage("color=green:s=256x192")
        done = self.poll(decide(replacement, "approve"), timeout=25)
        self.assertEqual(done["status"], "done", done.get("error"))
        self.assertEqual((len(calls), len(self.worker.prompts)), (2, 5))
        self.assertIn("换成右手取杯", calls[1][0]["preceding_prompt"])
        self.assertTrue(calls[1][0]["final_clip"])
        for context, kinds in calls:
            self.assertEqual(kinds, ["text", "image_url", "image_url", "image_url"])
            self.assertEqual(context["continuity_notes"], "白瓷杯")
            self.assertIn("绿色围裙", context["next_draft"])
        self.assertEqual(media.validate_video_output(config.OUTPUTS_DIR / done["local_file"], 720, exact=True), 720)

    def test_reuse_sd_character_across_independent_videos(self):
        done, asset = self.portrait()
        for action in ("走进咖啡馆", "坐在窗边"):
            saved = jobs.save_output_to_library(done["id"], character=True)
            self.assertEqual(saved["id"], asset["id"])
            job = jobs.submit_video_job(dict(mode="ref", character_id=saved["id"],
                                             tray=[{"id": saved["id"]}], prompt=action))
            self.assertEqual(job["task"], "Ref2VA")
            self.assertEqual(job["character_id"], asset["id"])
            self.assertIn(action, self.assert_character(job["id"]))
        self.assertEqual(len(self.worker.prompts), 3)
        self.assertEqual([a["id"] for a in jobs.list_assets()], [asset["id"]])
        self.assertEqual(len(self.worker.uploads), 1)
        self.assertIn((config.OUTPUTS_DIR / done["local_file"]).read_bytes(), self.worker.uploads[0])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
    def test_sd_to_review_retake_continuation_and_local_export(self):
        self.worker.RequestHandlerClass = LocalVideoHandler
        clip = self.data_dir / "mock.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "color=teal:s=480x480:r=24:d=8.25",
            "-f", "lavfi", "-i", "sine=f=440:d=8.25", "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac", str(clip),
        ], check=True, timeout=15)
        self.worker.video = clip.read_bytes()
        project = projects.save({"name": "花店", "draft": {"mode": "ref", "version": 1}})
        image, asset = self.portrait(project_id=project["id"])
        jobs.set_character_profile(asset["id"], "小岚", "绿色围裙")
        series = jobs.submit_video_job(dict(
            mode="ref", project_id=project["id"], character_id=asset["id"], seconds=16,
            resolution="480p", aspect="1:1", segmented=True, review=True, seed=11,
            segment_prompts=["她说「早上好」", "她说「再见」"],
        ))

        def wait(status):
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                job = jobs.refresh_jobs(series["id"])[0]
                self.assertNotIn(job["status"], ("error", "cancelled"), job)
                if job["status"] == status and job["id"] not in jobs._TRANSFERRING:
                    return job
                time.sleep(.02)
            self.fail(f"Timed out waiting for {status}: {job}")

        def decide(job, action, **kw):
            jobs.review_segment(job["id"], dict(action=action, segment_index=job["segment_index"],
                                                revision=job["review_revision"], **kw))

        first = wait("review")
        self.assertEqual(len(self.worker.prompts), 2)
        self.assert_character(first["segments"][0]["prompt_id"])
        decide(first, "retake", prompt="她说「欢迎光临」", seed=19)
        revised = wait("review")
        self.assertEqual(revised["segments"][0]["versions"][0]["file"], first["segments"][0]["file"])
        decide(revised, "approve")
        last = wait("review")
        self.assertEqual(last["segment_index"], 1)
        graph = self.worker.prompts[last["segments"][1]["prompt_id"]]["prompt"]
        self.assertIn("mc", graph)
        self.assertIn("绿色围裙", graph[workflows.N_COND]["inputs"]["prompt"])
        self.assertIn("<Picture 2>", graph[workflows.N_COND]["inputs"]["prompt"])
        self.assertIn((config.OUTPUTS_DIR / image["local_file"]).read_bytes(), self.worker.uploads[0])
        decide(last, "approve")
        film = wait("done")
        self.assertEqual((film["worker_runs"], film["worker_seconds"]), (3, 7.5))
        info = postprocess.prepare(film["id"], {})
        self.assertIn("欢迎光临", info["srt"])
        self.assertNotIn("早上好", info["srt"])
        self.assertIn("00:00:08,000 --> 00:00:16,000\n再见", info["srt"])
        exported = postprocess.export_video(film["id"], {"srt": info["srt"], "sharpen": True})
        self.assertEqual((exported["project_id"], exported["project_name"]), (project["id"], "花店"))
        self.assertEqual(exported["character_id"], asset["id"])
        self.assertAlmostEqual(exported["seconds"], 16, delta=.05)
        self.assertEqual(len(self.worker.prompts), 4)

    def test_deleted_character_rejected_before_video_submission(self):
        done, asset = self.portrait()
        jobs.delete_asset(asset["id"])
        with self.assertRaisesRegex(ValueError, "人物参考"):
            jobs.submit_video_job(dict(mode="ref", character_id=asset["id"], prompt="走进咖啡馆"))
        self.assertFalse(self.worker.uploads)
        self.assertEqual(list(self.worker.prompts), [done["id"]])
        self.assertEqual([j["id"] for j in jobs.list_jobs()], [done["id"]])

    def test_mentioning_only_the_scene_keeps_the_character_first(self):
        _, character = self.portrait()
        scene = self.data_dir / "scene.png"
        Image.new("RGB", (32, 32), "gold").save(scene)
        background = jobs.add_asset_file(scene)
        job = jobs.submit_video_job(dict(mode="ref", character_id=character["id"],
                                         tray=[character["id"], background["id"]], prompt="走进 @图片2"))
        self.assert_character(job["id"], second_image="inputs/source2.png")
        self.assertIn(scene.read_bytes(), self.worker.uploads[1])

    def test_continuation_adds_tail_after_character(self):
        _, asset = self.portrait()
        # Keep uploads and workflow submissions on HTTP. Only the video output
        # and the two continuity files are placeholders, so no FFmpeg is needed.
        with (
            patch.object(jobs.COMFY, "get_history", return_value=SUCCESS),
            patch.object(jobs.COMFY, "download_view", side_effect=lambda url, info, dst: dst.write_bytes(b"clip")),
            patch.object(media, "validate_video_output", return_value=192),
            patch.object(media, "ffmpeg_exe"),
            patch.object(media, "ffprobe_exe"),
            patch.object(media, "make_segment_tail", side_effect=lambda src, dst, *args: dst.write_bytes(b"tail")),
            patch.object(media, "extract_last_frame", side_effect=lambda src, dst: dst.write_bytes(b"last-frame")),
        ):
            series = jobs.submit_video_job(dict(mode="ref", character_id=asset["id"], tray=[{"id": asset["id"]}],
                                                prompt="走进咖啡馆", seconds=16, segmented=True, resolution="480p"))
            self.assertEqual(series["task"], "Ref2VA")
            self.assert_character(series["segments"][0]["prompt_id"])
            advanced = self.poll(series)
        self.assertEqual(advanced["status"], "queued", advanced.get("error"))
        self.assertEqual(advanced["segment_index"], 1)
        self.assertEqual(advanced["character_id"], asset["id"])
        self.assert_character(advanced["segments"][1]["prompt_id"], second_image="inputs/source3.png")
        self.assertEqual(len(self.worker.uploads), 3)
        self.assertIn(b"last-frame", self.worker.uploads[2])
        self.assertEqual([a["id"] for a in jobs.list_assets()], [asset["id"]])
