"""Optional real-browser regression: python -m tests.browser_workflow.

Only a private temporary workspace and loopback worker are used. The fixtures
provide media for the real HTTP client, review decisions and FFmpeg exporter.
"""
import json
import os
import shutil
import subprocess
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright
from PIL import Image

from h3_studio import config, edit_drafts, edit_queue, editing, jobs, media, projects, recovery, rewriter, server
from tests import test_character_pipeline as fixture


# Default 30-second plan uses 254, 233, 233 frames. Supply enough footage even for the longest shot.
ALIGNED_SHOT_SECONDS = 11


class BrowserWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        engine = sync_playwright().start()
        cls.addClassCleanup(engine.stop)
        executable = os.environ.get("H3_CHROME") or shutil.which("google-chrome") or shutil.which("google-chrome-stable")
        cls.browser = engine.chromium.launch(executable_path=executable, headless=True)
        cls.addClassCleanup(cls.browser.close)
        expect.set_options(timeout=18000)

    def setUp(self):
        case = fixture.TestCharacterPipeline()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.worker = case.worker
        self.worker.RequestHandlerClass = fixture.LocalVideoHandler
        self.addCleanup(edit_queue.shutdown)
        self.service = ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler)
        self.addCleanup(self.service.server_close)
        thread = threading.Thread(target=self.service.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.service.shutdown)
        stop = threading.Event()

        def poll():
            while not stop.wait(.1):
                jobs.refresh_jobs(background=True)

        loop = threading.Thread(target=poll, daemon=True)
        loop.start()
        self.addCleanup(loop.join)
        self.addCleanup(stop.set)
        self.url = f"http://127.0.0.1:{self.service.server_port}"
        self.errors, self.outside = [], []

    def open(self, width=1366):
        page = self.browser.new_page(viewport={"width": width, "height": 850})
        self.addCleanup(page.context.close)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.set_default_timeout(18000)
        page.on("dialog", lambda dialog: dialog.accept())

        def route(req):
            if urlparse(req.request.url).hostname == "127.0.0.1":
                req.continue_()
            else:
                self.outside.append(req.request.url)
                req.abort()

        page.route("**/*", route)
        page.goto(self.url)
        expect(page.locator("#workerLabel")).to_have_text("Colab 已连接")
        return page

    def clip(self, duration, *, mirror=False):
        path = config.DATA_DIR / "synthetic.mp4"
        subprocess.run(["ffmpeg", "-y", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        f"testsrc2=s=240x240:r=24:d={duration}" + (",hflip" if mirror else ""),
                        "-c:v", "libx264", "-threads", "1",
                        "-preset", "ultrafast", str(path)], check=True, timeout=15)
        self.worker.video = path.read_bytes()

    def reports(self, duration, *reports):
        sequence = iter(reports)
        def answer(*args,**kwargs):
            report = next(sequence)
            if report["verdict"] == "mismatch":
                self.clip(duration,mirror=True)
            return json.dumps(report)
        return answer

    def test_mobile_cancel_stalled_inventory_and_retry_while_worker_still_busy(self):
        release = threading.Event()
        class SlowWorker(fixture.LocalVideoHandler):
            def do_GET(self):
                if self.path.startswith("/object_info") and self.server.stall:
                    self.server.stall = False
                    release.wait(20)
                super().do_GET()

        page = self.open(360)
        get = page.locator
        self.worker.RequestHandlerClass = SlowWorker
        self.worker.stall = True
        get("#workerOpen").click()
        try:
            get("#btnCheckColab").click()
            expect(get("#colabCheckProgress")).to_have_text("节点清单")
            expect(get("#btnCancelColab")).to_be_visible()
            self.assertFalse(get("#workerDialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
            with page.expect_response("**/api/colab/check/cancel") as cancelled:
                get("#btnCancelColab").click()
            self.assertTrue(cancelled.value.json()["cancelled"])
            expect(get("#btnCheckColab")).to_be_enabled()
            get("#btnCheckColab").click()
            expect(get("#workerLabel")).to_have_text("Colab 已连接")
            expect(get("#colabCheckRow")).to_be_hidden()
            self.assertFalse(self.worker.prompts)
            self.assertFalse(self.errors + self.outside)
        finally:
            release.set()

    def test_mobile_follows_paired_worker_without_reloading_or_submitting(self):
        import hashlib
        import hmac
        from h3_studio import tunnel_sync
        token = "test-token-isolated-worker"
        original = config.load_config()["colab_url"]
        backup = original.replace("127.0.0.1", "localhost")
        key = hashlib.sha256(token.encode()).digest()

        class PairedWorker(fixture.LocalVideoHandler):
            def do_GET(self):
                if self.path == "/h3/tunnel":
                    if self.server.lost and self.headers["Host"].startswith("127."):
                        return self.send_error(502)
                    body = json.dumps(["a"*32, original, backup])
                    message = "h3-response:" + self.headers["X-H3-Nonce"] + ":" + body
                    return self.respond({"route": body, "proof": hmac.new(key, message.encode(), "sha256").hexdigest()})
                return super().do_GET()

        sync = tunnel_sync.TunnelSync()
        self.worker.RequestHandlerClass = PairedWorker
        self.worker.lost = False
        config.save_config({"colab_token": token})
        with patch.object(server, "SYNC", sync), patch.object(tunnel_sync, "_temporary",
                                                             side_effect=lambda u:u in (original, backup)):
            sync.tick(server._save_config)
            page = self.open(360)
            get = page.locator
            get("#workerOpen").click()
            expect(get("#tunnelStatus")).to_contain_text("备用通道就绪")
            self.worker.lost = True
            sync.tick(server._save_config)
            sync.tick(server._save_config)
            expect(get("#colabUrlInput")).to_have_value(backup)
            expect(get("#workerLabel")).to_have_text("Colab 已连接")
            expect(get("#tunnelStatus")).to_contain_text("已切换")
            self.assertFalse(get("#workerDialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
            get("#autoTunnelSync").uncheck()
            expect(get("#tunnelStatus")).to_contain_text("已关闭")
            self.assertFalse(config.load_config()["auto_tunnel_sync"])
            self.assertFalse(self.worker.prompts)
            self.assertFalse(self.errors + self.outside)

    def test_worker_recovery_mobile_recovers_original_queue_without_new_submission(self):
        class NetworkWorker(fixture.LocalVideoHandler):
            def do_GET(self):
                if self.path != "/queue":
                    return super().do_GET()
                if self.server.offline:
                    self.send_error(502, "test tunnel outage")
                else:
                    self.respond({"queue_running": [[1, "working"]], "queue_pending": []})

        self.worker.offline = False
        self.worker.RequestHandlerClass = NetworkWorker
        page = self.open(360)
        get = page.locator
        get('button[data-pane="jobs"]').click()
        self.worker.offline = True
        jobs._record_job(dict(id="working", status="running", mode="text", seconds=8, prompt="回到原队列",
                              colab_url=config.load_config()["colab_url"]))
        card = get(".job-card").first
        expect(card).to_contain_text("进度延迟")
        expect(card).to_contain_text("HTTP 502")
        expect(card).not_to_contain_text("仅移除本地记录")
        expect(get("#workerLabel")).to_have_text("进度延迟")
        expect(card).to_contain_text("同步中断", timeout=24000)
        expect(get("#workerLabel")).to_have_text("同步中断")
        expect(card).to_contain_text("查找原任务")
        expect(card).to_contain_text("连续 3 次")
        get("#workerOpen").click()
        get("#workerRecovery summary").click()
        expect(get("#workerRecovery")).to_contain_text("RECONNECT_TUNNEL")
        get("#btnCheckColab").click()
        expect(get("#workerSync")).to_contain_text("任务队列")
        expect(get("#workerLabel")).to_have_text("队列异常")
        self.assertFalse(get("#workerDialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        self.worker.offline = False
        get("#btnCheckColab").click()
        expect(get("#workerLabel")).to_have_text("Colab 已连接")
        expect(get("#workerSync")).to_be_hidden()
        get("#workerDone").click()
        expect(card).not_to_contain_text("查找原任务")
        self.assertEqual(jobs._get_job("working")["status"], "running")
        self.assertNotIn("sync_error", jobs._get_job("working"))
        self.assertFalse(self.worker.prompts)
        self.assertFalse(self.errors + self.outside)

    def sound_example(self):
        path = config.DATA_DIR / "rumble.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=s=160x96:d=4:r=24",
                        "-f", "lavfi", "-i", "sine=f=80:r=32000:d=4", "-c:v", "libx264", "-threads", "1",
                        "-c:a", "aac", str(path)], check=True, timeout=15)
        self.worker.video = path.read_bytes()
        return path

    def test_reference_audio_opt_out_survives_reload_and_mute_removes_sound(self):
        jobs.add_asset_file(self.sound_example())
        page = self.open(360)
        get = page.locator
        get('[data-mode="ref"]').click()
        get('button[data-pane="library"]').click()
        get(".asset-card").filter(has_text="rumble").locator(".asset-thumb").click()
        get("#trayItems .ref-audio").uncheck()
        get("#soundMode").select_option("mute")
        get("#secondsNumberInput").fill("4")
        get("#promptInput").fill("参考视频中的构图。")
        expect(get("#creativeStatus")).to_contain_text("已存到本机")
        page.reload()
        expect(get("#soundMode")).to_have_value("mute")
        expect(get("#trayItems .ref-audio")).to_be_visible()
        expect(get("#trayItems .ref-audio")).not_to_be_checked()
        expect(get("#trayItems .ref-extend")).not_to_be_checked()
        get("#btnGenerate").click()
        with page.expect_request("**/generate/video") as sent:
            get("#planSubmit").click()
        self.assertIs(sent.value.post_data_json["tray"][0]["use_audio"], False)
        card = get(".job-card").first
        expect(card.get_by_text("后期成片", exact=True)).to_be_visible()
        done = config.load_json(config.JOBS_PATH, [])[0]
        self.assertFalse(media.probe_media(config.OUTPUTS_DIR / done["local_file"], "video")["has_audio"])
        self.assertNotIn("ref_video_audios.ref_video_audio_0", json.dumps(self.worker.prompts))
        self.assertIn("ref_videos.ref_video_0", json.dumps(self.worker.prompts))
        self.assertFalse(self.errors + self.outside)

    def test_sound_modes_generation_and_local_mix_on_mobile(self):
        self.sound_example()
        page = self.open(360)
        get = page.locator
        get('[data-mode="image"]').click()
        expect(get("#soundMode")).to_be_hidden()
        get('[data-mode="text"]').click()
        expect(get("#soundMode")).to_have_value("clean")
        get("#soundMode").select_option("speech")
        expect(get("#soundHint")).to_contain_text("无法完全分离")
        get("#secondsNumberInput").fill("4")
        get("#promptInput").fill("两人面对面说话。")
        expect(get("#creativeStatus")).to_contain_text("已存到本机")
        page.reload()
        expect(get("#soundMode")).to_have_value("speech")
        get("#soundMode").select_option("original")
        get("#btnGenerate").click()
        expect(get("#planShots")).to_contain_text("声音 · 保留原声")
        get("#planSubmit").click()
        card = get(".job-card").first
        card.get_by_text("后期成片", exact=True).click()
        get("#post-audio-check").click()
        expect(get("#post-audio-report")).to_contain_text("轰鸣")
        expect(get("#post-audio-report")).to_contain_text("LUFS")
        get("#post-audio-apply").click()
        expect(get("#post-original-mode")).to_have_value("clean")
        self.assertFalse(get(".post-dialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        get("#post-listen").click()
        expect(get("#post-mix")).to_be_visible()
        with page.expect_request("**/post/queue") as sent:
            get("#post-render").click()
        self.assertEqual(sent.value.post_data_json["settings"]["original_mode"], "clean")
        expect(get("#editQueueList .edit-task").first).to_contain_text("已完成", timeout=30000)
        self.assertEqual(len(self.worker.prompts), 1)
        get('button[data-pane="composer"]').click()
        get("#soundMode").select_option("clean")
        get("#btnGenerate").click()
        expect(get("#planShots")).to_contain_text("声音 · 轻环境声")
        get("#planSubmit").click()
        expect(card.locator(".sound-check")).to_be_visible()
        card.locator(".sound-check summary").click()
        expect(card.locator(".sound-check")).to_contain_text("LUFS")
        self.assertEqual(len(self.worker.prompts), 2)
        self.assertFalse(self.errors + self.outside)

    def test_action_logic_mobile_offline_preflight_ai_and_trial(self):
        config.save_config({"rewriter": {"gemini": {"api_key": "offline-only"}}})
        page = self.open(360)
        get = page.locator
        get('[data-mode="image"]').click()
        expect(get("#actionOptions")).not_to_be_visible()
        get('[data-mode="text"]').click()
        get("#promptInput").fill("他倒出咖啡粉。")
        get('[data-mode="image"]').click()
        get("#guideOpen").click()
        get("#guideActions").click()
        expect(get("#promptInput")).to_have_value("他倒出咖啡粉。")
        expect(get("#checkActions")).to_be_focused()
        get("#btnGenerate").click()
        expect(get("#planShots")).to_contain_text("接收容器")
        get("#planFix").click()
        expect(get("#actionNotes")).to_be_focused()
        get("#checkActions").click()
        expect(get("#actionReport")).to_contain_text("物料去向")
        self.assertFalse(get("#editorBody").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        requirement = "滤纸放入滤杯，纸袋对准中心后倾斜，粉只落入滤纸。"
        with patch.object(rewriter, "_call_gemini", return_value=requirement) as text:
            get("#writeActions").click()
            expect(get("#actionNotes")).to_have_value(requirement)
            text.assert_called_once()
            self.assertEqual([item[0] for item in text.call_args.args[3]], ["text"])
        expect(get("#promptInput")).to_have_value("他倒出咖啡粉。")
        get("#actionLogic").uncheck()
        get("#btnGenerate").click()
        expect(get("#planShots")).to_contain_text("已关闭")
        expect(get("#planShots")).not_to_contain_text(requirement)
        get("#planBack").click()
        get("#actionLogic").check()
        get("#actionNotes").fill("只有一只玻璃瓶")
        get("#promptInput").fill("握住瓶子\n倒出颜料\n盖上瓶盖")
        get('[data-duration="30"]').click()
        get("#btnManualStoryboard").click()
        get("#shotInteraction0").fill("右手持瓶")
        get("#btnGenerate").click()
        expect(get("#planWarning")).to_contain_text("第 2 段")
        get("#planFix").click()
        expect(get("#shotInteraction1")).to_be_focused()
        get("#shotInteraction1").fill("对准调色盘的圆槽")
        expect(get("#creativeStatus")).to_contain_text("已存到本机")
        page.reload()
        expect(get("#shotInteraction1")).to_have_value("对准调色盘的圆槽")
        expect(get("#actionNotes")).to_have_value("只有一只玻璃瓶")
        self.assertFalse(self.worker.prompts)
        self.clip(4.25)
        get("#btnGenerate").click()
        expect(get("#planShots")).to_contain_text("对准调色盘的圆槽")
        expect(get("#planWarning")).not_to_contain_text("待核对")
        get("#planPreview").click()
        get(".job-card").first.get_by_text("返回创作台").click()
        self.assertEqual(len(self.worker.prompts), 1)
        prompt = next(iter(self.worker.prompts.values()))["prompt"][fixture.workflows.N_COND]["inputs"]["prompt"]
        self.assertIn("只有一只玻璃瓶", prompt)
        self.assertIn("右手持瓶", prompt)
        self.assertNotIn("圆槽", prompt)
        self.assertFalse(self.errors + self.outside)

    def test_action_plan_fills_only_blanks_and_undo_keeps_later_edits(self):
        config.save_config({"rewriter": {"gemini": {"api_key": "offline-only"}}})
        page = self.open(360)
        get = page.locator
        get('[data-mode="text"]').click()
        story = "甲拿起包裹\n甲把包裹递给乙\n乙抱着包裹走远"
        get("#promptInput").fill(story)
        get('[data-duration="30"]').click()
        get("#btnManualStoryboard").click()
        get("#shotState0").fill("包裹在门口")
        get("#shotInteraction1").fill("两人短暂同时托住")
        get("#actionOptions summary").click()
        get("#actionLogic").uncheck()
        expect(get("#fillActionPlan")).not_to_be_visible()
        get("#actionLogic").check()
        report = dict(shot_actions=["双手从底部托起", "不应覆盖", "保持紧抱纸箱"],
                      shot_states=["不应覆盖", "甲双手托住包裹", "乙接稳包裹，甲空手", "乙抱着包裹离开"])
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(report)) as call:
            get("#fillActionPlan").click()
            expect(get("#shotState2")).to_have_value(report["shot_states"][2])
            expect(get(".shot-start").last).to_contain_text(report["shot_states"][2])
            expect(get("#shotState0")).to_have_value("包裹在门口")
            expect(get("#shotInteraction1")).to_have_value("两人短暂同时托住")
            expect(get("#storyboardList [data-action-fill]")).to_have_count(5)
            expect(get("#promptInput")).to_have_value(story)
            expect(get("#storyboardWarning")).not_to_be_visible()
            self.assertFalse(get("#editorBody").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
            get("#fillActionPlan").click()
            expect(get("#rewriteStatus")).to_contain_text("已填满")
            call.assert_called_once()
            self.assertEqual([part[0] for part in call.call_args.args[3]], ["text"])
            get("#shotState2").fill("乙托稳纸箱")
            get("#undoActionPlan").click()
            expect(get("#shotState2")).to_have_value("乙托稳纸箱")
            expect(get("#shotInteraction1")).to_have_value("两人短暂同时托住")
            expect(get("#shotState0")).to_have_value("包裹在门口")
            expect(get("#shotInteraction0")).to_have_value("")
            expect(get("#shotState3")).to_have_value("")
            expect(get("#undoActionPlan")).not_to_be_visible()
            call.return_value = json.dumps(dict(report, shot_actions=["无效"]))
            get("#fillActionPlan").click()
            expect(get("#rewriteStatus")).to_contain_text("已保留原稿")
            expect(get("#shotState1")).to_have_value("")
            expect(get("#shotInteraction0")).to_have_value("")
            release = threading.Event()

            def delayed(*args, **kwargs):
                release.wait(8)
                return json.dumps(report)

            call.side_effect = delayed
            try:
                get("#fillActionPlan").click()
                expect(get("#fillActionPlan")).to_be_disabled()
                get("#shotInteraction2").fill("我的新修改")
            finally:
                release.set()
            expect(get("#rewriteStatus")).to_contain_text("内容或服务已变化")
            expect(get("#shotInteraction2")).to_have_value("我的新修改")
            expect(get("#shotState1")).to_have_value("")
            self.assertEqual(call.call_count, 3)
        self.assertFalse(self.worker.prompts)
        self.assertFalse(self.errors + self.outside)

    def test_action_plan_to_director_pause_frame_review_retake_and_assembly(self):
        config.save_config({"rewriter": {"gemini": {"api_key": "offline-only"}}})
        self.clip(10.25)
        page = self.open()
        get = page.locator
        get('[data-start="story"]').click()
        get("#secondsNumberInput").fill("20")
        get("#promptInput").fill("小岚将颜料倒入调色盘\n小岚用画笔蘸取颜料")
        get("#btnManualStoryboard").click()
        get("#autoReviewInput").check()
        get("#continuityOptions summary").click()
        get("#autoDirectInput").check()
        expect(get("#reviewHint")).to_contain_text("动作冲突")
        plan = dict(shot_actions=["瓶口贴近圆槽", "笔尖蘸取少量颜料"],
                    shot_states=["圆槽为空", "颜料留在圆槽里", "笔尖沾有颜料"])
        conflict = {"action_conflict": "颜料出现在托盘外，圆槽为空。"}
        feedback = dict(verdict="mismatch", frames=[4, 5], evidence="颜料落在调色盘旁。",
                        fix="瓶口停在圆槽正上方再倾斜，颜料只流入槽中。")
        with patch.object(rewriter, "_call_gemini", side_effect=[json.dumps(r) for r in (plan, conflict, feedback)]) as ai:
            get("#fillActionPlan").click()
            expect(get("#shotState1")).to_have_value("颜料留在圆槽里")
            get("#btnGenerate").click()
            expect(get("#planShots")).to_contain_text("瓶口贴近圆槽")
            get("#planSubmit").click()
            expect(get(".job-card").first).to_contain_text("动作待核对")
            self.assertEqual(len(self.worker.prompts), 1)
            self.assertEqual(ai.call_count, 2)
            review = page.get_by_role("button", name="审核第 1 段")
            review.click()
            expect(get('[data-review="reason"]')).to_contain_text(conflict["action_conflict"])
            expect(get('[data-review="skip"]')).to_be_checked()
            get('[data-review="inspect"]').click()
            expect(get("#interactionFrames img")).to_have_count(6)
            get("#interactionCheck").click()
            expect(get("#interactionFix")).to_have_value(feedback["fix"])
            get("#interactionApply").click()
            expect(get('[data-review="interaction"]')).to_have_value(feedback["fix"])
            self.assertEqual(len(self.worker.prompts), 1)
            get('[data-review="retake"]').click()
            expect(get(".job-card").first).to_contain_text("重拍待审核")
            self.assertEqual(len(self.worker.prompts), 2)
            review.click()
            expect(get('[data-review="skip"]')).to_be_visible()
            expect(get('[data-review="skip"]')).not_to_be_checked()
            get('[data-review="skip"]').check()
            expect(get('[data-review="directorNote"]')).to_contain_text("沿用原稿")
            with page.expect_request("**/review") as submitted:
                get('[data-review="approve"]').click()
            self.assertIs(submitted.value.post_data_json.get("keep_next_prompt"), True)
            expect(page.get_by_role("button", name="衔接总览")).to_be_visible(timeout=30000)
            self.assertEqual([len(call.args[3]) - 1 for call in ai.call_args_list], [0, 3, 6])
        prompts = [row["prompt"][fixture.workflows.N_COND]["inputs"]["prompt"] for row in self.worker.prompts.values()]
        self.assertEqual(len(prompts), 3)
        self.assertIn("瓶口贴近圆槽", prompts[0])
        self.assertIn(feedback["fix"], prompts[1])
        self.assertIn("笔尖蘸取少量颜料", prompts[2])
        self.assertNotIn("笔尖蘸取少量颜料", prompts[1])
        self.assertNotIn(feedback["fix"], prompts[2])
        done = jobs.list_jobs()[0]
        self.assertEqual(done["segments"][0]["versions"][0]["action_note"], "瓶口贴近圆槽")
        self.assertEqual(media.validate_video_output(config.OUTPUTS_DIR / done["local_file"], 480, exact=True), 480)
        self.assertFalse(self.errors + self.outside)

    def test_auto_action_repair_only_replaces_bad_middle_clip_and_joins_after_last_check(self):
        config.save_config({"rewriter": {"gemini": {"api_key": "offline-only"}}})
        self.clip(ALIGNED_SHOT_SECONDS)
        page = self.open()
        get = page.locator
        get('[data-start="story"]').click()
        get("#autoReviewInput").check()
        get("#promptInput").fill("拿起一本书\n把书递给同伴\n同伴翻页")
        get("#btnManualStoryboard").click()
        get("#actionOptions summary").click()
        get("#autoActionMode").select_option("1")
        expect(get("#autoActionHint")).to_contain_text("最多 6 次")
        good = dict(verdict="no_conflict", frames=[1,10], evidence="动作和物体一致。", fix="")
        issue = dict(verdict="mismatch", frames=[4,7], evidence="书落在地板上。",
                     fix="接收者双手托稳书本后，交出者才收回空手。")
        with patch.object(rewriter, "_call_gemini", side_effect=self.reports(ALIGNED_SHOT_SECONDS,good,issue,good,good)) as ai:
            get("#btnGenerate").click()
            expect(get("#planBudget")).to_contain_text("最多新增 3 次 GPU")
            expect(get("#planPreviewHint")).to_contain_text("自动检查")
            with page.expect_request("**/generate/video") as submitted:
                get("#planSubmit").click()
            consent = submitted.value.post_data_json["action_review_consent"]
            self.assertEqual((consent["shots"], consent["limit"], consent["approved"]), (3,1,True))
            expect(page.get_by_role("button", name="衔接总览")).to_be_visible(timeout=45000)
            expect(get(".job-card").first).to_contain_text("AI 动作检查 4 次 · 自动重拍 1 次")
            self.assertEqual(len(ai.call_args_list), 4)
            for call in ai.call_args_list:
                self.assertEqual([k for k,v in call.args[3]], ["text"] + ["image"] * 10)
                self.assertTrue(call.kwargs["automatic"])
            get(".check-report-link").click()
            expect(get("#checkReportPlayers video")).to_have_count(2)
            expect(get("#checkReportPlayers")).to_contain_text(issue["evidence"])
            expect(get("#checkReportPlayers")).to_contain_text(issue["fix"])
            # Fourth of ten samples across the aligned middle shot (233 frames).
            target = get("#checkReportPlayers .check-times button").first
            expect(target).to_have_text("3.21 秒")
            target.click()
            page.wait_for_function("""() => [...document.querySelectorAll('#checkReportPlayers video')]
                .every(v => Math.floor(v.currentTime * 24) === 77 && v.paused && !v.controls)""")
            get("#checkReportPlayers .check-heading button").first.click()
            expect(get("#checkReportPlayers video[controls]")).to_have_count(2)
            get("#checkReportShots button").first.click()
            expect(get("#checkReportPlayers video")).to_have_count(1)
            expect(get("#checkReportPlayers")).not_to_contain_text(issue["evidence"])
            get("#checkReportClose").click()
            expect(get("#checkReportPlayers video")).to_have_count(0)
            self.assertEqual(ai.call_count,4)
        prompts = [row["prompt"][fixture.workflows.N_COND]["inputs"]["prompt"] for row in self.worker.prompts.values()]
        self.assertEqual([issue["fix"] in p for p in prompts], [False,False,True,False])
        done = jobs.list_jobs()[0]
        self.assertEqual(media.validate_video_output(config.OUTPUTS_DIR / done["local_file"], 720, exact=True), 720)
        page.get_by_role("button", name="分段重拍").click()
        get('[data-review="segment"]').select_option("1")
        expect(get('[data-review="observation"]')).to_contain_text(issue["fix"])
        get('[data-review="version"]').select_option("1")
        expect(get('[data-review="observation"]')).to_contain_text(issue["evidence"])
        expect(get('[data-review="prompt"]')).to_have_value("把书递给同伴")
        get('[data-review="close"]').click()
        self.assertFalse(self.errors + self.outside)

    def test_auto_action_ambiguous_mobile_pauses_and_allows_disabling_further_checks(self):
        config.save_config({"rewriter": {"gemini": {"api_key": "offline-only"}}})
        self.clip(8.25)
        page = self.open(360)
        get = page.locator
        get('[data-start="story"]').click()
        get("#secondsNumberInput").fill("16")
        get("#promptInput").fill("把球抛向上方\n双手接住球")
        get("#autoReviewInput").check()
        get("#actionOptions summary").click()
        get("#autoActionMode").select_option("2")
        self.assertFalse(get("#editorBody").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        report = dict(verdict="uncertain", evidence="球暂时被遮住。", frames=[], fix="")
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(report)) as ai:
            get("#btnGenerate").click()
            get("#planSubmit").click()
            page.get_by_role("button", name="审核第 1 段").click()
            expect(get('[data-review="reason"]')).to_contain_text("证据不足")
            expect(get('[data-review="observation"]')).to_contain_text("球暂时被遮住")
            self.assertEqual(len(self.worker.prompts), 1)
            get('[data-review="disableChecks"]').check()
            with page.expect_request("**/review") as submitted:
                get('[data-review="approve"]').click()
            self.assertTrue(submitted.value.post_data_json["disable_action_review"])
            expect(page.get_by_role("button", name="衔接总览")).to_be_visible(timeout=30000)
            ai.assert_called_once()
        self.assertEqual(len(self.worker.prompts), 2)
        self.assertFalse(self.errors + self.outside)

    def test_auto_action_short_review_limit_old_take_and_batch_without_cross_talk(self):
        config.save_config({"rewriter":{"gemini":{"api_key":"offline-only"}}})
        self.clip(4.25)
        page = self.open(390)
        get = page.locator
        get('[data-mode="text"]').click()
        get("#secondsNumberInput").fill("4")
        get("#promptInput").fill("双手接球")
        get("#actionOptions summary").click()
        get("#autoActionMode").select_option("1")
        expect(get("#autoActionHint")).to_contain_text("未分段")
        issue = dict(verdict="mismatch", evidence="球留在地板上。", fix="双手向前托稳来球，顺势收回胸前。", frames=[7,10])
        before = self.worker.video
        with patch.object(rewriter, "_call_gemini", side_effect=self.reports(4.25,issue,issue)) as ai:
            get("#btnGenerate").click()
            expect(get("#planBudget")).to_contain_text("最多新增 1 次 GPU")
            get("#planSubmit").click()
            page.get_by_role("button", name="审核视频").click()
            expect(get('[data-review="reason"]')).to_contain_text("重拍上限")
            expect(get('[data-review="observation"]')).to_contain_text(issue["fix"])
            get('[data-review="version"]').select_option("1")
            expect(get('[data-review="prompt"]')).to_have_value("双手接球")
            get('[data-review="approve"]').click()
            expect(page.get_by_role("button", name="比较版本与重拍")).to_be_visible()
            self.assertEqual(ai.call_count, 2)
        self.assertEqual(len(self.worker.prompts), 2)
        done = jobs.list_jobs()[0]
        self.assertNotIn(issue["fix"], done["final_prompt"])
        self.assertEqual((config.OUTPUTS_DIR / done["local_file"]).read_bytes(), before)
        page.get_by_role("button", name="复核动作", exact=True).click()
        expect(get("#interactionFrames img")).to_have_count(6)
        get("#interactionClose").click()
        page.locator('.compact-nav [data-pane="composer"]').click()
        get("#autoActionMode").select_option("0")
        get("#videoBatch summary").click()
        get("#videoTakes").fill("小猫跳起\n小狗叼起球")
        good = dict(verdict="no_conflict", frames=[3,8], evidence="动作合理。", fix="")
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(good)) as ai:
            with page.expect_request("**/generate/videos") as submitted:
                get("#queueVideos").click()
            consent = submitted.value.post_data_json["action_review_consent"]
            self.assertEqual((consent["limit"],consent["shots"]), (0,2))
            expect(get("#videoBatchStatus")).to_contain_text("已提交 2 条")
            page.locator('.compact-nav [data-pane="jobs"]').click()
            expect(page.get_by_role("button", name="比较版本与重拍")).to_have_count(3)
            self.assertEqual(ai.call_count, 2)
        self.assertEqual(len(self.worker.prompts), 4)
        self.assertFalse(self.errors + self.outside)

    def test_repeat_pixels_report_does_not_resend_and_links_back_to_review(self):
        config.save_config({"rewriter":{"gemini":{"api_key":"offline-only"}}})
        self.clip(4.25)
        page = self.open(360)
        get = page.locator
        get('[data-mode="text"]').click()
        get("#secondsNumberInput").fill("4")
        get("#promptInput").fill("把书放入书包")
        get("#actionOptions summary").click()
        get("#autoActionMode").select_option("2")
        issue = dict(verdict="mismatch", evidence="书掉在地面上。", fix="双手握住书脊，移到书包开口上方后放入。", frames=[5,8])
        with patch.object(rewriter,"_call_gemini",return_value=json.dumps(issue)) as ai:
            get("#btnGenerate").click()
            get("#planSubmit").click()
            expect(get(".job-card").first).to_contain_text("未重复送检")
            expect(get(".check-report-link")).to_contain_text("AI 动作检查 1 次")
            get(".check-report-link").click()
            expect(get("#checkReportPlayers")).to_contain_text("抽样未变化")
            get("#checkReportReview").click()
            expect(get('[data-review="observation"]')).to_contain_text("本机画面对比")
            get('[data-review="version"]').select_option("1")
            get('[data-review="observation"] .check-times button').first.click()
            page.wait_for_function("""document.querySelector('[data-review="video"]').currentTime > 1""")
            get('[data-review="approve"]').click()
            expect(page.get_by_role("button",name="比较版本与重拍")).to_be_visible()
            ai.assert_called_once()
        self.assertEqual(len(self.worker.prompts),2)
        self.assertFalse(self.errors + self.outside)

    def saved_action_films(self):
        config.save_config({"rewriter": {"gemini": {"api_key": "offline-only"}}})
        self.clip(10.25)
        for name in ("left","center","right","old"):
            (config.OUTPUTS_DIR / (name + ".mp4")).write_bytes(self.worker.video)
        cfg = config.load_config()
        job = dict(id="old", status="done", created=1234, mode="text", engine="enhanced", width=240,
                   height=240, seconds=10, task="T2VA", local_file="old.mp4", prompt="稳稳接球",
                   final_prompt="稳稳接球", seed=2, colab_url="https://old.invalid")
        parts = [dict(file=name + ".mp4", frames=240, seconds=10, seed=i+1, prompt=prompt) for i,(name,prompt)
                 in enumerate(zip(("left","center","right"), ("拿起包裹","递给同伴","同伴放进箱子")))]
        media.join_segments([config.OUTPUTS_DIR / part["file"] for part in parts],[240]*3,
                            config.OUTPUTS_DIR / "whole.mp4",240,240)
        series = dict(job, id="long", created=1220, segmented=True, review_revision=1, segment_index=2,
                      seconds=30, local_file="whole.mp4", settings={key:cfg[key] for key in
                      ("steps","loras","extend","intensity_multipliers")}, fast=True, intensity="off",
                      segments=parts, references=[], action_logic=False)
        config.save_json(config.JOBS_PATH, [job,series])
        return series

    def test_existing_film_auto_repairs_selected_middle_without_replaying_neighbors(self):
        original = self.saved_action_films()
        old = (config.OUTPUTS_DIR / "whole.mp4").read_bytes()
        page = self.open(360)
        get = page.locator
        get('.compact-nav [data-pane="jobs"]').click()
        card = get('[data-job-id="long"]')
        button = card.get_by_role("button", name="AI 检查与修复")
        button.click()
        get("#repairBack").click()
        self.assertEqual(jobs._get_job("long"), original)
        button.click()
        expect(get("#repairBudget")).to_contain_text("最多新增 3 次 GPU")
        get("#repairToggle").click()
        expect(get("#repairStart")).to_be_disabled()
        page.get_by_label("检查第 2 段").check()
        get("#repairFocus").fill("核对盒子被接稳。")
        expect(get("#repairBudget")).to_contain_text("最多新增 1 次 GPU")
        self.assertFalse(get("#repairDialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        issue = dict(verdict="mismatch", evidence="包裹掉在地上。", fix="接过盒子的人先用双手托稳盒底。", frames=[5,8])
        good = dict(verdict="no_conflict", evidence="物品留在手里。", fix="", frames=[6,10])
        with patch.object(rewriter, "_call_gemini", side_effect=self.reports(10.25,issue,good)) as ai:
            with page.expect_request("**/long/action-repair") as submitted:
                get("#repairStart").click()
            payload = submitted.value.post_data_json
            self.assertEqual(payload["revision"],1)
            self.assertIn("127.0.0.1",payload["colab_url"])
            self.assertEqual(payload["selection"],[{"index":1,"file":"center.mp4"}])
            self.assertEqual(payload["action_review_consent"]["shots"],1)
            expect(get("#repairDialog")).not_to_be_visible()
            expect(page.get_by_role("button", name="衔接总览")).to_have_count(2, timeout=40000)
            expect(get(".job-card").first).to_contain_text("AI 动作检查 2 次 · 自动重拍 1 次")
            get(".check-report-link").click()
            expect(get("#checkReportShots button").first).to_contain_text("本次未选")
            expect(get("#checkReportFocus")).to_contain_text("核对盒子被接稳")
            expect(get("#checkReportPlayers")).to_contain_text(issue["fix"])
            self.assertFalse(get("#checkReportDialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
            get("#checkReportDone").click()
            self.assertEqual(ai.call_count,2)
            for call in ai.call_args_list:
                plan = json.loads(call.args[3][0][1])["plan"]
                self.assertIn("递给同伴",plan["prompt"])
                self.assertEqual(plan["review_focus"],"核对盒子被接稳。")
        self.assertEqual(len(self.worker.prompts),1)
        done = jobs.list_jobs()[0]
        self.assertEqual(media.validate_video_output(config.OUTPUTS_DIR / done["local_file"],720,exact=True),720)
        self.assertEqual(done["segments"][0]["file"],"left.mp4")
        self.assertEqual(done["segments"][2]["file"],"right.mp4")
        self.assertEqual(done["segments"][1]["versions"][0]["file"],"center.mp4")
        self.assertEqual((config.OUTPUTS_DIR / "whole.mp4").read_bytes(),old)
        self.assertFalse(self.errors + self.outside)

    def test_existing_check_only_review_skip_remaining_and_old_unsegmented(self):
        self.saved_action_films()
        page = self.open()
        get = page.locator
        get('[data-job-id="long"]').get_by_role("button",name="AI 检查与修复").click()
        get("#repairLimit").select_option("0")
        expect(get("#repairWorker")).not_to_be_visible()
        uncertain = dict(verdict="uncertain", evidence="手部被遮挡。", fix="", frames=[])
        good = dict(verdict="no_conflict", evidence="动作一致。", fix="", frames=[7,10])
        with patch.object(rewriter, "_call_gemini", side_effect=[json.dumps(r) for r in (uncertain,good)]) as ai:
            with page.expect_request("**/long/action-repair") as submitted:
                get("#repairStart").click()
            self.assertNotIn("colab_url", submitted.value.post_data_json)
            page.get_by_role("button",name="审核第 1 段").click()
            expect(get('[data-review="nextBox"]')).not_to_be_visible()
            get('[data-review="disableChecks"]').check()
            expect(get('[data-review="approve"]')).to_have_text("通过并结束检查")
            get('[data-review="approve"]').click()
            expect(get(".job-card").first).to_contain_text("成片检查 · 沿用原片")
            ai.assert_called_once()
            get('[data-job-id="old"]').get_by_role("button",name="AI 检查与修复").click()
            expect(get("#repairScope")).to_contain_text("整个镜头")
            expect(get("#repairScope")).to_contain_text("当前生成配置")
            get("#repairLimit").select_option("0")
            get("#repairStart").click()
            expect(page.get_by_text("成片检查 · 沿用原片",exact=True)).to_have_count(2)
            self.assertEqual(ai.call_count,2)
        self.assertFalse(self.worker.prompts)
        self.assertFalse(self.errors + self.outside)

    def test_review_selected_frames_suggestions_and_old_takes_without_submitting(self):
        config.save_config({"rewriter": {"gemini": {"api_key": "offline-only"}}})
        self.clip(4.25)
        for name in ("first", "second", "old", "whole"):
            (config.OUTPUTS_DIR / (name + ".mp4")).write_bytes(self.worker.video)
        job = dict(id="short", status="done", created=1234, mode="text", engine="enhanced", width=240, height=240,
                   seconds=4, task="T2VA", local_file="whole.mp4", prompt="倒粉", final_prompt="倒粉",
                   seed=2, action_logic=True)
        series = dict(job, id="long", created=1220, segmented=True, review_revision=1, segment_index=1, seconds=8,
                      segments=[dict(file="first.mp4", frames=96, seconds=4, prompt="转身", seed=1),
                                dict(file="second.mp4", frames=96, seconds=4, prompt="倒粉", seed=2,
                                     versions=[dict(file="old.mp4", prompt="开门", seed=3)])])
        config.save_json(config.JOBS_PATH, [job, series])
        before = config.JOBS_PATH.read_bytes()
        page = self.open(360)
        get = page.locator
        get('[data-mode="text"]').click()
        get("#promptInput").fill("倒粉")
        get('.compact-nav [data-pane="jobs"]').click()
        report = dict(verdict="mismatch", evidence="模拟观察，粉末未落入容器。", fix="袋口先对准滤杯再倾斜。", frames=[2, 3])
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(report)) as call:
            get('[data-job-id="short"]').get_by_role("button", name="复核动作").click()
            expect(get("#interactionFrames img")).to_have_count(6)
            get("#interactionFrames button").nth(2).click()
            get("#interactionFocus").click()
            expect(get("#interactionFrames img")).to_have_count(5)
            page.evaluate("window.confirm = text => { window.notice = text; return false; }")
            get("#interactionCheck").click()
            self.assertIn("5 张抽帧", page.evaluate("window.notice"))
            call.assert_not_called()
            page.evaluate("window.confirm = () => true")
            get("#interactionCheck").click()
            expect(get("#interactionFix")).to_have_value(report["fix"])
            expect(get("#interactionFrames button.cited")).to_have_count(2)
            self.assertEqual(len(call.call_args.args[3]), 6)
            self.assertFalse(get("#interactionDialog .modal-body").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
            get("#interactionReset").click()
            expect(get("#interactionFrames img")).to_have_count(6)
            expect(get("#interactionResult")).not_to_be_visible()
            expect(get("#interactionFix")).to_have_value("")
            expect(get("#interactionApply")).to_be_disabled()
            get("#interactionFix").fill("保留我的草稿")
            get("#interactionCheck").click()
            expect(get("#interactionResult")).to_contain_text(report["fix"])
            expect(get("#interactionFix")).to_have_value("保留我的草稿")
            get("#interactionResult button").click()
            get("#interactionApply").click()
            expect(get("#actionNotes")).to_have_value(report["fix"])
            get('.compact-nav [data-pane="jobs"]').click()
            get('[data-job-id="long"]').get_by_role("button", name="复核动作").click()
            expect(get("#interactionFrames img")).to_have_count(6)
            get("#interactionSegment").select_option("1")
            expect(get("#interactionSource")).to_contain_text("第 2 段")
            get("#interactionFix").fill("对准杯口")
            get("#interactionApply").click()
            expect(get('[data-review="interaction"]')).to_have_value("对准杯口")
            expect(get('[data-review="only"]')).to_be_checked()
            get('[data-review="version"]').select_option("1")
            get('[data-review="inspect"]').click()
            expect(get("#interactionSource")).to_contain_text("所选旧版")
            expect(get("#interactionText")).to_contain_text("开门")
            get("#interactionFix").fill("先转动门把手")
            get("#interactionApply").click()
            expect(get('[data-review="interaction"]')).to_have_value("先转动门把手")
            get('[data-review="version"]').select_option("0")
            expect(get('[data-review="interaction"]')).to_have_value("对准杯口")
            self.assertEqual(call.call_count, 2)
        self.assertEqual(config.JOBS_PATH.read_bytes(), before)
        self.assertFalse(self.worker.prompts)
        self.assertFalse(self.errors + self.outside)

    def test_independent_ai_routes_and_preserved_draft(self):
        page = self.open(390)
        get = page.locator
        get("#btnOpenSettings").click()
        get("#useDeepSeek").click()
        get("#setOpenaiKey").fill("offline-only-text")
        get("#setVisionProvider").select_option("gemini")
        get("#setGeminiKey").fill("offline-only-photo")
        get("#setVisionModel").fill("vision-model")
        expect(get("#visionTarget")).to_contain_text("vision-model")
        self.assertFalse(get("#settingsModal .modal-body").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        with patch.object(rewriter, "_call_gemini", return_value="OK") as visual, \
                patch.object(rewriter, "_call_openai", side_effect=RuntimeError(rewriter.BILLING_ERROR)) as text:
            get("#btnTestVision").click()
            expect(get("#visionTestMsg")).to_contain_text("未能正确识别")
            visual.assert_called_once()
            self.assertEqual(visual.call_args.args[0]["model"], "vision-model")
            self.assertEqual(visual.call_args.args[3][1][0], "image")
            get("#btnSaveSettings").click()
            expect(get("#settingsModal")).not_to_be_visible()
            get('[data-start="story"]').click()
            get("#promptInput").fill("留在本机的初稿")
            get("#writeIdea").click()
            expect(get("#rewriteStatus")).to_contain_text("402")
            expect(get("#promptInput")).to_have_value("留在本机的初稿")
            text.assert_called_once()
            self.assertEqual(text.call_args.args[0]["api_key"], "offline-only-text")
            self.assertEqual(text.call_args.args[0]["base_url"], "https://api.deepseek.com")
            self.assertEqual(text.call_args.args[3][0][0], "text")
            text.side_effect = None
            text.return_value = '{"lines":["开门","进屋","落座"]}'
            get("#writeIdea").click()
            expect(get("#promptInput")).to_have_value("开门\n进屋\n落座")
            visual.assert_called_once()
            self.assertEqual(text.call_count, 2)
        self.assertFalse(self.worker.prompts)
        self.assertFalse(self.errors + self.outside)

    def test_history_on_mobile_loads_details_only_on_request(self):
        rows = [dict(id=f"clip_{i}", status="done", mode="text", task="T2VA", engine="enhanced",
                     prompt="旅人 " + str(i), seconds=30, segmented=True, segment_index=2, worker_seconds=4,
                     segments=[dict(seconds=10, frames=240, prompt=f"第 {i} 条的动作 {n}", seed=n) for n in range(3)])
                for i in range(53)]
        rows[-1]["character_name"] = "小岚"
        self.clip(1)
        for i, row in enumerate(rows[:50]):
            row.update(local_file=f"preview_{i}.mp4", width=240, height=240)
            (config.OUTPUTS_DIR / row["local_file"]).write_bytes(self.worker.video)
        config.save_json(config.JOBS_PATH, rows)
        page = self.open(390)
        get = page.locator
        page.locator('button[data-pane="jobs"]').click()
        expect(get("#jobsCount")).to_have_text("53 条记录")
        expect(get("#usageNotes")).to_contain_text("53/53")
        self.assertFalse(get(".history-controls").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        expect(get(".job-card")).to_have_count(50)
        expect(get("video.job-media").first).to_have_attribute("preload", "metadata")
        expect(get("video.job-media").last).to_have_attribute("preload", "none")
        calls = []
        page.on("request", lambda req: calls.append(urlparse(req.url).path))
        get("video.job-media").last.scroll_into_view_if_needed()
        expect(get("video.job-media").last).to_have_attribute("preload", "metadata")
        self.assertNotIn("/media/outputs/preview_27.mp4", calls)
        get("#historyNext").click()
        expect(get(".job-card")).to_have_count(3)
        expect(get("#historyPage")).to_have_text("2 / 2")
        self.assertNotIn("/api/jobs/details", calls)
        get(".job-card").last.get_by_text("查看分镜").click()
        expect(get("#promptModalBody")).to_contain_text("第 52 条的动作 2")
        self.assertEqual(calls.count("/api/jobs/details"), 1)
        # Plain HTTP on a LAN can lack the clipboard API. Keep manual copy usable.
        page.evaluate("Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true})")
        get("#btnCopyPromptModal").click()
        expect(get(".toast")).to_contain_text(["已选中全文，请手动复制。"])
        self.assertEqual(page.evaluate("getSelection().toString()"), get("#promptModalBody").text_content())
        page.evaluate("""Object.defineProperty(navigator, 'clipboard', {
            value: { writeText: async text => { window.copiedPrompt = text; } }
        })""")
        get("#btnCopyPromptModal").click()
        self.assertEqual(page.evaluate("window.copiedPrompt"), get("#promptModalBody").text_content())
        get("#btnOkPromptModal").click()
        get("#historySearch").fill("小岚")
        expect(get(".job-card")).to_have_count(1)
        expect(get(".job-card").first).to_contain_text("旅人 52")
        get("#historyReset").click()
        expect(get(".job-card")).to_have_count(50)
        self.assertNotIn("/api/jobs", calls)
        self.assertFalse(self.errors + self.outside)

    def test_select_export_import_and_restore_named_cuts_on_mobile(self):
        self.clip(1)
        asset = jobs.add_asset_file(config.DATA_DIR / "synthetic.mp4")
        self.worker.loras = ["sdxl/lead.safetensors", "sdxl/ink.safetensors"]
        page = self.open(390)
        get = page.locator
        get('[data-start="person"]').click()
        get("#imageAdvanced summary").first.click()
        get("#sdLora").select_option(self.worker.loras[0])
        get("#sdStyleLora").select_option(self.worker.loras[1])
        get("#sdStyleLoraWeight").fill("0.45")
        get("#projectOpen").click()
        get("#projectName").fill("剪辑原项目")
        get("#saveProject").click()
        expect(get("#projectStatus")).to_contain_text("已保存")
        pid = projects.summaries()[0]["id"]
        ref = dict(source="asset", id=asset["id"])
        clip = dict(ref, start=0, end=12, muted=True, stamp=editing.prepare(ref)["stamp"])
        (config.OUTPUTS_DIR / "shot.mp4").write_bytes(self.worker.video)
        jobs._record_job(dict(id="shot", project_id=pid, mode="text", task="T2VA", engine="enhanced", status="done",
                              width=240, height=240, seconds=1, prompt="旅行", local_file="shot.mp4"))
        head = dict(source="job", id="shot", start=0, end=24, muted=False,
                    stamp=editing.prepare(dict(source="job", id="shot"))["stamp"])
        for i, (cut, title) in enumerate([(clip, "清晨版"), (dict(clip, id="missing"), "缺失版"), (head, "交付版")]):
            draft = dict(title=title, canvas="original", fit="contain", subtitles=True, clips=[cut])
            edit_drafts.save(dict(project_id=pid, revision=i, draft=draft))
            edit_drafts.label(dict(project_id=pid, revision=i + 1, target=i + 1, previous="", label=title))
        get("#packageExport").click()
        expect(get("#packageIncludeEdit")).not_to_be_checked()
        expect(get("#packageVersions")).to_be_hidden()
        get("#packageIncludeEdit").check()
        expect(get("#packageVersionTitle")).to_contain_text("0 / 3")
        get("#packageVersionAll").check()
        expect(get("#packageStatus")).to_contain_text("缺失版")
        expect(get("#packageAction")).to_be_hidden()
        get("#packageVersionItems label").filter(has_text="缺失版").get_by_role("checkbox").uncheck()
        expect(get("#packageVersionTitle")).to_contain_text("2 / 3")
        expect(get("#packageItems")).to_contain_text("历史版本原片")
        self.assertFalse(get("#packageDialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        with page.expect_download() as download:
            get("#packageAction").click()
        backup = config.DATA_DIR / "archive.zip"
        download.value.save_as(backup)
        get("#packageCancel").click()
        get("#packageFile").set_input_files(backup)
        expect(get("#packageVersionTitle")).to_contain_text("含 2 个命名版本")
        expect(get("#packageVersionItems")).not_to_contain_text("缺失版")
        expect(get("#packageVersionItems")).to_contain_text("清晨版")
        get("#packageName").fill("剪辑副本")
        get("#packageAction").click()
        get("#packageOpenEdit").click()
        expect(get("#editTitle")).to_have_value("交付版")
        expect(get("#sdStyleLora")).to_have_value(self.worker.loras[1])
        expect(get("#sdStyleLoraWeight")).to_have_value("0.45")
        get("#editHistory").click()
        expect(get("#editHistoryList button")).to_have_count(2)
        get("#editHistoryList button").filter(has_text="清晨版").click()
        expect(get("#editHistoryWarning")).to_be_empty()
        get("#editHistoryRestore").click()
        expect(get("#editTitle")).to_have_value("清晨版")
        expect(get("#editExport")).to_be_enabled()
        self.assertFalse(self.worker.prompts)
        self.assertFalse(self.errors + self.outside)

    def test_post_timing_and_preset_between_videos(self):
        audio = config.DATA_DIR / "tone.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1",
                        str(audio)], check=True, timeout=5)
        track = jobs.add_asset_file(audio)
        source = config.OUTPUTS_DIR / "source.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=192x108:r=12:d=32",
                        "-f", "lavfi", "-i", "sine=f=600:d=32", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", str(source)], check=True, timeout=15)
        rows = [dict(id=name, mode="text", task="T2VA", engine="enhanced", status="done", prompt=name,
                     width=192, height=108, seconds=32, local_file=name + ".mp4") for name in ["source", "other"]]
        shutil.copyfile(source, config.OUTPUTS_DIR / "other.mp4")
        config.save_json(config.JOBS_PATH, rows)
        page = self.open(390)
        get = page.locator
        get('button[data-pane="jobs"]').click()
        buttons = get(".job-card").get_by_text("后期成片", exact=True)
        buttons.first.click()
        raw = "1\n00:00:00,000 --> 00:00:01,000\n第一句\n\n2\n00:00:30,000 --> 00:00:31,500\n第二句"
        get("#post-srt").fill(raw)
        get("#post-timing summary").click()
        expect(get("#post-wave-hint")).to_contain_text("原声波形")
        expect(get("#post-window")).to_contain_text("0.000 – 30.000")
        get("#post-cue").select_option("1")
        expect(get("#post-window")).to_contain_text("30.000 – 32.000")
        expect(get("#post-wave-hint")).to_contain_text("原声波形")
        get("#post-forward").click()
        get("#post-mark-start").click()
        expect(get("#post-srt")).to_have_value(raw.replace("30,000", "30,050"))
        get("#post-undo-time").click()
        expect(get("#post-srt")).to_have_value(raw)
        get("#post-prev").click()
        get("#post-mark-start").click()
        expect(get("#post-timing-hint")).to_contain_text("重叠")
        expect(get("#post-srt")).to_have_value(raw)
        get("#post-cue").select_option("0")
        get("#post-forward").click()
        get("#post-mark-start").click()
        edited = raw.replace("00,000", "00,050")
        expect(get("#post-srt")).to_have_value(edited)
        get("#post-play-cue").click()
        page.wait_for_function("() => { const v = document.querySelector('#post-video');"
                               "return v.paused && Math.abs(v.currentTime - 1) < 0.05 }")
        get("#post-canvas").select_option("portrait")
        get("#post-fit").select_option("cover")
        get("#post-sharpen").check()
        get("#post-original-volume").press("ArrowLeft")
        get("#post-presets summary").click()
        get("#post-preset-name").fill("竖屏配音")
        get("#post-create").click()
        expect(get("#post-preset-status")).to_contain_text("已保存")
        expect(get("#post-preset-preview")).to_contain_text("原声 99%")
        self.assertFalse(get(".post-dialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        get("#post-close").click()
        buttons.nth(1).click()
        get("#post-srt").fill("另一条片的未完成字幕")
        get("#post-voice").select_option(track["id"])
        get("#post-burn").check()
        get("#post-presets summary").click()
        get("#post-preset").select_option(label="竖屏配音")
        get("#post-apply").click()
        expect(get("#post-preset-status")).to_contain_text("已应用")
        expect(get("#post-voice")).to_have_value(track["id"])
        expect(get("#post-srt")).to_have_value("另一条片的未完成字幕")
        expect(get("#post-burn")).to_be_checked()
        expect(get("#post-fit")).to_have_value("cover")
        expect(get("#post-original-volume")).to_have_value("99")
        expect(get("#post-sharpen")).to_be_checked()
        get("#post-delete").click()
        expect(get("#post-preset-status")).to_contain_text("已删除")
        get("#post-close").click()
        buttons.first.click()
        expect(get("#post-srt")).to_have_value(edited)
        self.assertFalse(self.errors + self.outside)
        self.assertFalse(self.worker.prompts)

    def test_dual_loras_same_seed_and_reuse_on_mobile(self):
        lead, style = self.worker.loras = ["sdxl/lead.safetensors", "sdxl/ink.safetensors"]
        page = self.open(390)
        get = page.locator
        get('[data-start="person"]').click()
        get("#promptInput").fill("adult traveler, forest, blue jacket")
        get("#sdCountInput").select_option("compare")
        expect(get("#sdCountHint")).to_contain_text("选一项")
        get("#imageAdvanced summary").first.click()
        get("#sdLora").select_option(lead)
        get("#sdLoraWeight").fill("0.7")
        get("#sdStyleLora").select_option(style)
        get("#sdStyleLoraWeight").fill("0.35")
        expect(get("#sdCountHint")).to_contain_text("叠加风格")
        get("#btnGenerate").click()
        expect(get("#planBudget")).to_contain_text("GPU 生成 2 次")
        expect(get("#planShots")).to_contain_text(style + " × 0.35")
        expect(get("#planShots")).to_contain_text("同种子对照")
        self.assertEqual(len(self.worker.prompts), 0)
        get("#planSubmit").click()
        get(".job-card").first.get_by_text("对比本组").click()
        expect(get("#batchTitle")).to_contain_text("2/2")
        cards = get("#batchCandidates .candidate")
        expect(cards.first).to_contain_text("仅第一项")
        expect(cards.nth(1)).to_contain_text(style + " × 0.35")
        cards.nth(1).get_by_role("button").click()
        expect(get("#characterReference")).to_be_visible()
        get("#btnEditCharacter").click()
        get("#reuseRecipe").click()
        expect(get("#sdLora")).to_have_value(lead)
        expect(get("#sdStyleLora")).to_have_value(style)
        expect(get("#sdStyleLoraWeight")).to_have_value("0.35")
        expect(get("#sdCountInput")).to_have_value("1")
        self.assertEqual(len(self.worker.prompts), 2)
        self.assertEqual(len({p["prompt"]["isamp"]["inputs"]["seed"] for p in self.worker.prompts.values()}), 1)
        self.assertFalse(self.errors or self.outside, (self.errors, self.outside))

    def add_cast(self):
        ids = []
        for name, color in (("阿青", "teal"), ("阿蓝", "royalblue"), ("阿橙", "orange"), ("场景", "beige")):
            path = config.DATA_DIR / (name + ".png")
            Image.new("RGB", (96, 120), color).save(path)
            ids.append(jobs.add_asset_file(path)["id"])
        jobs.set_character_profile(ids[0], "阿青", "齐耳短发")
        return ids

    def test_equal_leads_select_raw_images_edit_copy_and_render(self):
        ids = self.add_cast()
        self.clip(10)
        page = self.open(390)
        get = page.locator
        get("#openCast").click()
        gallery = get("#castingGallery")
        get("#castSearch").fill("阿蓝")
        expect(gallery.locator("button:visible")).to_have_count(1)
        get("#castSearch").fill("")
        for aid in ids[:3]:
            gallery.locator(f'[data-id="{aid}"]').click()
        expect(gallery.locator(f'[data-id="{ids[3]}"]')).to_be_disabled()
        expect(get("#castingStatus")).to_contain_text("3 位主角")
        controls = get(".casting-head select")
        for control in controls.all():
            control.select_option("support")
        expect(get("#applyCast")).to_be_disabled()
        controls.nth(1).select_option("lead")
        controls.nth(2).select_option("lead")
        second = get(".casting-card").nth(1)
        second.locator("summary").click()
        second.locator('[data-trait="voice"]').fill("轻声慢语")
        second.locator('[data-trait="outfit"]').fill("蓝色长外套")
        second.locator('[data-trait="action"]').fill("观察 @图片2")
        expect(get("#applyCast")).to_be_disabled()
        second.locator('[data-trait="action"]').fill("主动递书")
        self.assertFalse(get("#castDialog").evaluate("d => d.scrollWidth > d.clientWidth + 2"))
        get("#applyCast").click()
        expect(get("#firstCastRole")).to_have_text("配角")
        expect(get("#castExtras .role-label")).to_have_text(["主角", "主角"])
        get("#castExtras").get_by_text("保存人物档案").first.click()
        get("#profileName").fill("蓝衣")
        get("#btnSaveProfile").click()
        expect(get("#castExtras")).to_contain_text("蓝衣")
        get("#openCast").click()
        controls.first.select_option("lead")
        get("#cancelCast").click()
        expect(get("#firstCastRole")).to_have_text("配角")
        get("#openCastPresets").click()
        get("#castPresetName").fill("双主角")
        get("#castPresetSave").click()
        expect(get("#castPresetPreview")).to_contain_text("蓝色长外套")
        get('#castPresets [data-dismiss]').click()
        other = self.open()
        get = other.locator
        get("#openCastPresets").click()
        expect(get("#castPresetPreview")).to_contain_text("主角 1 · 蓝衣")
        get("#castPresetApply").click()
        expect(get("#castPresets")).not_to_be_visible()
        get("#promptInput").fill("@图片2 把书递给 @图片3，@图片1 看向两人。")
        expect(get("#promptInput")).to_have_value("@图片2 把书递给 @图片3，@图片1 看向两人。")
        get("#btnGenerate").click()
        expect(get("#planMaterials")).to_contain_text("主角 2")
        with other.expect_request("**/generate/video") as submitted:
            get("#planSubmit").click()
        self.assertTrue(submitted.value.post_data_json["prompt"])
        sent = submitted.value.post_data_json["cast_roles"]
        self.assertEqual([row["role"] for row in sent], ["support", "lead", "lead"])
        self.assertEqual(sent[1]["voice"], "轻声慢语")
        expect(get(".job-card").first).to_contain_text("2 位主角")
        expect(get(".job-card").first).to_contain_text("已完成")
        get("#btnClearTray").click()
        get(".job-card").first.get_by_text("沿用人物").click()
        expect(get("#firstCastRole")).to_have_text("配角")
        get("#openCast").click()
        get(".casting-card").nth(1).locator("summary").click()
        expect(get(".casting-card").nth(1).locator('[data-trait="action"]')).to_have_value("主动递书")
        self.assertEqual(len(self.worker.prompts), 1)
        graph = next(iter(self.worker.prompts.values()))["prompt"]
        prompt = graph[fixture.workflows.N_COND]["inputs"]["prompt"]
        self.assertEqual(prompt.count("equal co-lead"), 2)
        self.assertIn("蓝色长外套", prompt)
        self.assertNotIn("蓝衣", prompt)
        self.assertFalse(self.errors + self.outside)

    def test_assign_and_protect_shot_cast_then_trial_only_the_first_performer(self):
        config.save_config({"rewriter":{"gemini":{"api_key":"offline-only"}}})
        ids = self.add_cast()
        page = self.open(390)
        get = page.locator
        get("#openCast").click()
        for aid in ids[:2]:
            get(f'#castingGallery [data-id="{aid}"]').click()
        get("#applyCast").click()
        get("#promptInput").fill("@图片2 向店内说「来啦！」\n两人在柜台交换礼物\n桌上放着打开的盒子")
        get("#secondsNumberInput").fill("30")
        get("#btnManualStoryboard").click()
        get("#shotPerformance2 select").select_option("empty")
        assign = get("#shotCastTools").get_by_text("AI 分配戏份")
        result = dict(shot_cast=[[dict(subject=2, action="推开店门", dialogue="来啦！")],
                                 [dict(subject=1, action="双手递出盒子"),dict(subject=2, action="接住盒子")],
                                 [dict(subject=1, action="不应改变空镜")]])
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(result)) as model:
            assign.click()
            expect(get('#shotPerformance0 [data-part="dialogue"]')).to_have_value("来啦！")
            self.assertEqual(model.call_count, 1)
            self.assertEqual([k for k, _ in model.call_args.args[3]], ["text"])
            expect(get("#shotPerformance2 select")).to_have_value("empty")
            get('#shotPerformance1 [data-part="action"]').last.fill("双手托住礼盒")
            get("#shotCastTools").get_by_text("撤销未改动的分配").click()
            expect(get("#shotPerformance0 select")).to_have_value("auto")
            expect(get('#shotPerformance1 [data-part="action"]').last).to_have_value("双手托住礼盒")
            assign.click()
            expect(get('#shotPerformance0 [data-part="dialogue"]')).to_have_value("来啦！")
            expect(get('#shotPerformance1 [data-part="action"]').last).to_have_value("双手托住礼盒")
            self.assertEqual(model.call_count, 2)
        get("#shotPerformance1").get_by_text("下移").click()
        expect(get('#shotPerformance1 [data-part="action"]').first).to_have_value("双手托住礼盒")
        get("#shotPerformance1").get_by_text("上移").click()
        self.assertFalse(get("#shotPerformance1").evaluate("el => el.scrollWidth > el.clientWidth + 1"))
        expect(get("#creativeStatus")).to_contain_text("已存到本机")
        page.reload()
        expect(get("#shotPerformance2 select")).to_have_value("empty")
        expect(get('#shotPerformance1 [data-part="action"]').last).to_have_value("双手托住礼盒")
        get("#shotPerformance0 input[type=checkbox]").first.check()
        get("#shotPerformance0 input[type=checkbox]").last.uncheck()
        get("#btnGenerate").click()
        expect(get("#toasts")).to_contain_text("未出场")
        self.assertFalse(self.worker.prompts)
        get("#shotPerformance0 input[type=checkbox]").last.check()
        get("#shotPerformance0 input[type=checkbox]").first.uncheck()
        get('#shotPerformance0 [data-part="dialogue"]').fill("来啦！")
        get("#shotInteraction0").fill("握稳把手再开门")
        self.clip(4.25)
        get("#btnGenerate").click()
        expect(get("#planShots")).to_contain_text("空镜")
        expect(get("#planShots")).to_contain_text("双手托住礼盒")
        expect(get("#planPreviewHint")).to_contain_text("首段出场安排")
        with page.expect_request("**/generate/video") as submission:
            get("#planPreview").click()
        req = submission.value.post_data_json
        self.assertEqual(req["shot_cast"], [[dict(subject=2, dialogue="来啦！")]])
        self.assertNotIn("segment_prompts", req)
        self.assertNotIn("action_review_consent", req)
        get(".job-card").first.get_by_text("返回创作台").click()
        graph = next(iter(self.worker.prompts.values()))["prompt"]
        self.assertIn("ri0", graph)
        self.assertNotIn("ri1", graph)
        text = graph[fixture.workflows.N_COND]["inputs"]["prompt"]
        self.assertIn("Match <Subject 2> to <Picture 1>", text)
        self.assertEqual(text.count("来啦！"), 1)
        self.assertIn("握稳把手再开门", text)
        self.assertNotIn("双手托住礼盒", text)
        self.assertFalse(self.errors + self.outside)

    def test_single_shot_performance_rebinds_by_asset_and_does_not_shift_dialogue(self):
        ids = self.add_cast()
        page = self.open()
        get = page.locator
        get("#openCast").click()
        for aid in ids[:3]:
            get(f'#castingGallery [data-id="{aid}"]').click()
        get("#applyCast").click()
        get("#promptInput").fill("在街角停下，转向镜头。")
        get("#singleCasting summary").click()
        get("#singlePerformance select").select_option("select")
        get('#singlePerformance [data-part="dialogue"]').nth(1).fill("欢迎。")
        get("#btnRemoveCharacter").click()
        expect(get("#singleCastTools")).to_contain_text("人物已变化")
        get("#btnGenerate").click()
        expect(get("#planDialog")).not_to_be_visible()
        get("#singleCastTools").get_by_text("按原图核对").click()
        expect(get('#singlePerformance [data-part="dialogue"]').first).to_have_value("欢迎。")
        get("#singlePerformance input[type=checkbox]").last.uncheck()
        self.clip(10.25)
        get("#btnGenerate").click()
        expect(get("#planShots")).to_contain_text("欢迎。")
        get("#planSubmit").click()
        expect(get(".job-card").first).to_contain_text("已完成")
        self.assertEqual(len(self.worker.prompts), 1)
        graph = next(iter(self.worker.prompts.values()))["prompt"]
        self.assertNotIn("ri1", graph)
        self.assertEqual(graph[fixture.workflows.N_COND]["inputs"]["prompt"].count("欢迎。"), 1)
        self.assertFalse(self.errors + self.outside)

    def test_one_storyboard_call_to_assembled_duet_solo_and_empty_cutaway(self):
        config.save_config({"rewriter":{"gemini":{"api_key":"offline-only"}}})
        ids = self.add_cast()
        self.clip(ALIGNED_SHOT_SECONDS)
        page = self.open()
        get = page.locator
        get("#openCast").click()
        for aid in ids[:2]:
            get(f'#castingGallery [data-id="{aid}"]').click()
        get("#applyCast").click()
        get("#promptInput").fill("@图片1 交给 @图片2 一封信。@图片2 说「收到。」随后切到信件。")
        get("#secondsNumberInput").fill("30")
        get("#autoReviewInput").check()

        def clip(people, action):
            return dict(subject_definitions=people, summary="The letter.", retention_analysis="Keep the same envelope.",
                        detailed_description=action, overall_soundscape="Room ambience.", non_diegetic_music="N/A")

        shots = [[dict(subject=1, action="递信"),dict(subject=2, action="接稳")],
                 [dict(subject=2, action="打开信封", dialogue="收到。")], []]
        response = dict(shot_cast=shots, segments=[
            clip("<Subject 1> and <Subject 2>", "<Subject 1> hands a letter to <Subject 2>."),
            clip("<Subject 2> from <Picture 2>", "(S2) speaks: <d>[Chinese] 收到。</d>"),
            clip("The envelope.", "Only the open envelope is visible on the table.")])
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(response)) as model:
            get("#btnRewrite").click()
            expect(get("#rewriteStatus")).to_contain_text("已按段分配戏份")
            expect(get("#shotPerformance2 select")).to_have_value("empty")
            expect(get("#shotPerformance1 input[type=checkbox]").first).not_to_be_checked()
            get("#btnGenerate").click()
            expect(get("#planShots")).to_contain_text("打开信封")
            get("#planSubmit").click()
            expect(page.get_by_role("button", name="衔接总览")).to_be_visible(timeout=45000)
            self.assertEqual(model.call_count, 1)
        graphs = [v["prompt"] for v in self.worker.prompts.values()]
        self.assertEqual(len(graphs), 3)
        prompts = [graph[fixture.workflows.N_COND]["inputs"]["prompt"] for graph in graphs]
        self.assertEqual([sum(k.startswith("ri") for k in g) for g in graphs], [2,2,1])
        self.assertIn("Match <Subject 2> to <Picture 1>", prompts[1])
        self.assertNotIn("齐耳短发", prompts[1])
        self.assertEqual("".join(prompts).count("收到。"), 1)
        self.assertIn("Empty cutaway", prompts[2])
        self.assertIn("<Picture 1> is the last frame", prompts[2])
        done = jobs.list_jobs()[0]
        self.assertEqual(done["shot_cast"], shots)
        self.assertEqual(media.validate_video_output(config.OUTPUTS_DIR / done["local_file"], 720, exact=True), 720)
        self.assertFalse(self.errors + self.outside)

    def test_multilead_check_confirms_thumbnails_and_repairs_only_swapped_roles(self):
        config.save_config({"rewriter": {"gemini": {"api_key":"offline-only"}}})
        ids = self.add_cast()
        self.clip(ALIGNED_SHOT_SECONDS)
        page = self.open(390)
        get = page.locator
        get("#openCast").click()
        for aid in ids[:3]:
            get(f'#castingGallery [data-id="{aid}"]').click()
        get("#applyCast").click()
        get("#promptInput").fill("同伴在门边等待\n两人递交信封\n空镜，窗前的雨滴")
        get("#secondsNumberInput").fill("30")
        get("#autoReviewInput").check()
        get("#btnManualStoryboard").click()
        for index in (0, 1):
            get(f"#shotPerformance{index} select").select_option("select")
            get(f"#shotPerformance{index} input[type=checkbox]").last.uncheck()
        get("#shotPerformance0 input[type=checkbox]").first.uncheck()
        get('#shotPerformance1 [data-part="action"]').first.fill("递信")
        get('#shotPerformance1 [data-part="dialogue"]').nth(1).fill("谢谢。")
        get("#shotPerformance2 select").select_option("empty")
        get("#actionOptions summary").click()
        expect(get("#autoCastBox")).to_be_hidden()
        get("#autoActionMode").select_option("1")
        expect(get("#autoCastCompare")).not_to_be_checked()
        get("#autoCastCompare").check()
        good = dict(verdict="no_conflict", frames=[1, 10], fix="", evidence="动作符合要求。")
        checked = dict(good, issue="no_conflict", subjects=[])
        error = dict(verdict="mismatch", frames=[3, 8], issue="role_swap", subjects=[1, 2],
                     evidence="蓝衣人递信，青衣人接信。", fix="青衣人把信放到蓝衣人手里，蓝衣人接稳后青衣人才松开。")
        with patch.object(rewriter, "_call_gemini", side_effect=self.reports(ALIGNED_SHOT_SECONDS, checked, error, checked, good)) as ai:
            get("#btnGenerate").click()
            expect(get("#planBudget")).to_contain_text("当段人物主图")
            get("#planSubmit").click()
            expect(get("#castConsentOK")).to_be_enabled()
            expect(get("#castConsentPeople img")).to_have_count(2)
            expect(get("#castConsentShots")).to_contain_text("第 1 段 · 附人物 2 主图")
            expect(get("#castConsentShots")).to_contain_text("第 3 段 · 空镜")
            expect(get("#castConsentBudget")).to_contain_text("最多 6 次")
            self.assertFalse(get("#castConsentDialog").evaluate("d => d.scrollWidth > d.clientWidth + 2"))
            get("#castConsentBack").click()
            ai.assert_not_called()
            self.assertFalse(self.worker.prompts)
            get("#btnGenerate").click()
            get("#planSubmit").click()
            with page.expect_request("**/generate/video") as submit:
                get("#castConsentOK").click()
            rows = submit.value.post_data_json["action_review_consent"]["portraits"]
            self.assertEqual([[p["id"] for p in row] for row in rows], [[ids[1]], ids[:2], []])
            self.assertNotIn("jpeg", str(rows))
            expect(page.get_by_role("button", name="衔接总览")).to_be_visible(timeout=45000)
            expect(get(".check-report-link")).to_contain_text("人物对照")
            get(".check-report-link").click()
            expect(get("#checkReportPlayers")).to_contain_text("角色互换")
            expect(get("#checkReportPlayers")).to_contain_text(error["fix"])
            get("#checkReportShots button").first.click()
            expect(get("#checkReportPlayers")).to_contain_text("已附人物 2 主图")
            get("#checkReportDone").click()
            self.assertEqual([len(c.args[3]) for c in ai.call_args_list], [13, 15, 15, 11])
        prompts = [v["prompt"][fixture.workflows.N_COND]["inputs"]["prompt"] for v in self.worker.prompts.values()]
        self.assertEqual([error["fix"] in p for p in prompts], [False,False,True,False])
        self.assertEqual([p.count("谢谢。") for p in prompts], [0,1,1,0])
        self.assertFalse(self.errors + self.outside)

    def test_existing_portrait_scope_cancel_and_manual_preview_on_mobile(self):
        ids = self.add_cast()
        film = self.saved_action_films()
        film.update(mode="ref", task="Ref2VA", character_id=ids[0], co_star_ids=ids[1:3],
                    cast_roles=[dict(role="lead")] * 3, references=[dict(id=i, use_audio=True) for i in ids[:3]],
                    shot_cast=[None, [dict(subject=2, action="接稳包裹", dialogue="谢谢。")], []],
                    cast_slots={"Picture":[1,2,3], "Audio":[]})
        config.save_json(config.JOBS_PATH, [film])
        page = self.open(360)
        get = page.locator
        get('.compact-nav [data-pane="jobs"]').click()
        card = get('[data-job-id="long"]')
        good = dict(verdict="no_conflict", frames=[2, 4], evidence="包裹留在蓝衣人手中。", fix="",
                    issue="no_conflict", subjects=[])
        with patch.object(rewriter, "_call_gemini", return_value=json.dumps(good)) as ai:
            card.get_by_role("button", name="复核动作").click()
            expect(get("#interactionFrames img")).to_have_count(6)
            expect(get("#interactionCastCompare")).not_to_be_checked()
            get("#interactionSegment").select_option("2")
            expect(get("#interactionCastBox")).to_be_hidden()
            get("#interactionSegment").select_option("1")
            get("#interactionCastCompare").check()
            expect(get("#interactionPeople img")).to_have_count(1)
            expect(get("#interactionPeople")).to_contain_text("人物 2")
            get("#interactionPlan summary").click()
            expect(get("#interactionText")).to_contain_text("接稳包裹")
            expect(get("#interactionText")).not_to_contain_text("[object Object]")
            ai.assert_not_called()
            with page.expect_request("**/long/action-check") as submit:
                get("#interactionCheck").click()
            self.assertTrue(submit.value.post_data_json["compare_cast"])
            expect(get("#interactionResult")).to_contain_text("已附人物 2 主图")
            self.assertEqual(len(ai.call_args.args[3]), 9)
            get("#interactionClose").click()
            expect(get("#interactionPeople img")).to_have_count(0)
            card.get_by_role("button", name="AI 检查与修复").click()
            get("#repairToggle").click()
            page.get_by_label("检查第 3 段").check()
            expect(get("#repairCastBox")).to_be_hidden()
            page.get_by_label("检查第 2 段").check()
            expect(get("#repairCastCompare")).not_to_be_checked()
            get("#repairCastCompare").check()
            get("#repairLimit").select_option("0")
            get("#repairStart").click()
            expect(get("#castConsentPeople img")).to_have_count(1)
            expect(get("#castConsentShots")).to_contain_text("第 2 段 · 附人物 2 主图")
            page.keyboard.press("Escape")
            expect(get("#repairStart")).to_be_enabled()
            self.assertEqual(jobs._get_job("long"), film)
            ai.assert_called_once()
            page.get_by_label("检查第 3 段").uncheck()
            get("#repairStart").click()
            with page.expect_request("**/long/action-repair") as submit:
                get("#castConsentOK").click()
            scoped = submit.value.post_data_json["action_review_consent"]["portraits"]
            self.assertEqual([[p["subject"] for p in row] for row in scoped], [[2]])
            expect(get(".check-report-link")).to_be_visible()
            self.assertEqual(ai.call_count, 2)
            self.assertEqual(len(ai.call_args.args[3]), 13)
        self.assertFalse(self.worker.prompts)
        self.assertFalse(self.errors + self.outside)

    def test_multiple_turns_same_speaker_local_extraction_and_short_render(self):
        ids = self.add_cast()
        page = self.open()
        get = page.locator
        get("#openCast").click()
        for aid in ids[:2]:
            get(f'#castingGallery [data-id="{aid}"]').click()
        get("#applyCast").click()
        original = "@图片1 问「伞呢？」 @图片2 回答「在门边。」 @图片1 说「找到了！」"
        get("#promptInput").fill(original)
        get("#singleCasting summary").click()
        local = get("#singleCastTools").get_by_text("本机提取台词")
        with patch.object(rewriter, "_http_json") as ai:
            local.click()
            inputs = get('#singlePerformance [data-part="dialogue"]')
            expect(inputs).to_have_count(3)
            expect(get("#singleCastTools")).to_contain_text("人物 1 出场 1 段，2 句")
            expect(get("#singlePerformance .performance-time")).to_contain_text("3 句")
            get("#singleCastTools").get_by_text("撤销未改动的分配").click()
            expect(inputs).to_have_count(0)
            local.click()
            expect(inputs.nth(2)).to_have_value("找到了！")
            get("#singlePerformance .turn-controls").first.get_by_text("下移").click()
            get("#btnGenerate").click()
            expect(get("#toasts")).to_contain_text("说话人")
            self.assertFalse(self.worker.prompts)
            get("#singlePerformance .turn-controls").first.get_by_text("下移").click()
            get('#singlePerformance [data-part="action"]').last.fill("提起雨伞")
            expect(get("#creativeStatus")).to_contain_text("已存到本机")
            page.reload()
            expect(inputs.nth(2)).to_have_value("找到了！")
            expect(get("#promptInput")).to_have_value(original)
            self.clip(10.25)
            get("#btnGenerate").click()
            expect(get("#planShots")).to_contain_text("3 句 · 试读约")
            expect(get("#planShots")).to_contain_text("提起雨伞")
            get("#planSubmit").click()
            expect(get(".job-card").first).to_contain_text("已完成")
            ai.assert_not_called()
        graph = next(iter(self.worker.prompts.values()))["prompt"]
        self.assertEqual([k for k in graph if k.startswith("ri")], ["ri0", "ri1"])
        prompt = graph[fixture.workflows.N_COND]["inputs"]["prompt"]
        for line in ("伞呢？","在门边。","找到了！"):
            self.assertEqual(prompt.count(line), 1)
        self.assertIn("Spoken line 3 belongs only to <Subject 1>", prompt)
        self.assertFalse(self.errors + self.outside)

    def test_cast_aware_examples_sample_three_leads_without_changing_mode_or_contacting_ai(self):
        ids = self.add_cast()
        page = self.open(390)
        get = page.locator
        get("#openCast").click()
        for aid in ids[:3]:
            get(f'#castingGallery [data-id="{aid}"]').click()
        get("#applyCast").click()
        expect(get("#useExample")).to_have_text("填入三人示例")
        get("#promptInput").fill("原来的草稿")
        page.evaluate("window.confirm = () => false")
        get("#useExample").click()
        expect(get("#promptInput")).to_have_value("原来的草稿")
        page.evaluate("window.confirm = () => true")
        with patch.object(rewriter, "_http_json") as ai:
            get("#useExample").click()
            expect(get('#singlePerformance [data-part="dialogue"]')).to_have_count(4)
            expect(get('#singlePerformance [data-part="dialogue"]').last).to_have_value("生日快乐！")
            get("#exampleStory").click()
            self.assertEqual(page.evaluate("studioPerformance.snapshot()"), {})
            expect(get("#shotPerformance2 select")).to_have_value("empty")
            expect(get("#shotPerformance1 input[type=checkbox]").nth(1)).to_be_checked()
            expect(get("#shotPerformance1 input[type=checkbox]").first).not_to_be_checked()
            expect(get("#shotPerformance1 input[type=checkbox]").last).not_to_be_checked()
            expect(get("#shotCastTools")).to_contain_text("人物 3 出场 1 段，1 句")
            self.assertEqual(page.evaluate("state.mode"), "ref")
            self.assertFalse(self.worker.prompts)
            get('#shotPerformance0 [data-part="dialogue"]').last.fill("恭喜你！")
            get("#btnGenerate").click()
            expect(get("#planShots")).to_contain_text("恭喜你！")
            expect(get("#planShots")).to_contain_text("空镜")
            self.clip(4.25)
            with page.expect_request("**/generate/video") as submission:
                get("#planPreview").click()
            request = submission.value.post_data_json
            self.assertEqual(request["trial_for"], 30)
            self.assertEqual([t["subject"] for t in request["shot_cast"][0]], [1,2,1,3])
            expect(get(".job-card").first).to_contain_text("已完成")
            ai.assert_not_called()
        graph = next(iter(self.worker.prompts.values()))["prompt"]
        self.assertEqual(sum(k.startswith("ri") for k in graph), 3)
        text = graph[fixture.workflows.N_COND]["inputs"]["prompt"]
        self.assertNotIn("生日快乐！", text)
        for line in ("喜欢吗？", "好香！", "送给你。", "恭喜你！"):
            self.assertEqual(text.count(line), 1)
        self.assertFalse(self.errors + self.outside)

    def test_offline_per_shot_manifest_and_absent_actor_guard_on_mobile(self):
        ids = self.add_cast()
        page = self.open(360)
        get = page.locator
        get("#openCast").click()
        for aid in ids[:3]:
            get(f'#castingGallery [data-id="{aid}"]').click()
        get("#applyCast").click()
        get("#exampleStory").click()
        page.evaluate('document.querySelector("#colabUrlInput").value=""')
        with page.expect_request("**/api/references/check") as local:
            get("#checkRefs").click()
        body = local.value.post_data_json
        self.assertEqual([t["subject"] for t in body["shot_cast"][0]], [1, 2, 1, 3])
        self.assertEqual(len(body["segment_prompts"]), 3)
        self.assertNotIn("colab_url", body)
        expect(get("#refsList")).to_contain_text("单段最多 3 / 12 份")
        shots = get("#refsList .ref-shot")
        expect(shots).to_have_count(3)
        expect(shots.first).to_contain_text("人物 1、2、3")
        expect(shots.nth(1)).to_contain_text("全片 <Picture 2> → 本段 <Picture 1>")
        expect(shots.nth(1)).to_contain_text("上一段末帧 → 本段 <Picture 2>")
        expect(shots.nth(1)).not_to_contain_text("阿橙")
        expect(shots.last).to_contain_text("空镜 · 1 份")
        expect(shots.last).to_contain_text("上一段末帧 → 本段 <Picture 1>")
        expect(shots.last.locator(".ref-row")).to_have_count(0)
        self.assertFalse(get("#refsDialog").evaluate("d=>d.scrollWidth>d.clientWidth+1"))
        get("#refsBack").click()
        get("#storyboardList .shot-draft").last.locator("textarea").first.fill("人物 2 放下花束")
        get("#checkRefs").click()
        expect(get("#toasts")).to_contain_text("第 3 段仍点名未出场的人物 2")
        expect(get("#refsDialog")).not_to_be_visible()
        self.assertFalse(self.worker.prompts or self.errors or self.outside)

    def test_single_cast_manifest_hides_unused_people_and_identifies_shot_slots(self):
        ids = self.add_cast()
        page = self.open()
        get = page.locator
        get("#openCast").click()
        for aid in ids[:2]:
            get(f'#castingGallery [data-id="{aid}"]').click()
        get("#applyCast").click()
        get("#promptInput").fill("@图片2 回头。")
        get("#singleCasting summary").click()
        get("#singlePerformance select").select_option("select")
        get("#singlePerformance input[type=checkbox]").first.uncheck()
        get("#checkRefs").click()
        cards = get("#refsList .ref-shot")
        expect(cards.first).to_contain_text("人物 2 · 1 份")
        expect(cards.first).to_contain_text("全片 <Picture 2> → 本段 <Picture 1>")
        expect(cards.first).not_to_contain_text("阿青")
        expect(cards.last).to_contain_text("不参与本次拍摄 · 1 份")
        cards.last.locator("summary").click()
        expect(cards.last).to_contain_text("阿青")
        get("#refsBack").click()
        get("#btnGenerate").click()
        expect(get("#planMaterials")).to_contain_text("阿蓝")
        expect(get("#planMaterials")).not_to_contain_text("阿青")
        get("#planBack").click()
        self.assertFalse(self.worker.prompts or self.errors or self.outside)

    def test_edit_dialogue_returns_reorder_or_remove_all_turns_on_mobile(self):
        ids = self.add_cast()
        page = self.open(360)
        get = page.locator
        get("#openCast").click()
        for aid in ids[:2]:
            get(f'#castingGallery [data-id="{aid}"]').click()
        get("#applyCast").click()
        get("#promptInput").fill("车站相遇\n并肩走向站台\n站牌特写")
        get("#secondsNumberInput").fill("30")
        get("#btnManualStoryboard").click()
        box = get("#shotPerformance0")
        box.locator("select").select_option("select")
        lines = box.locator('[data-part="dialogue"]')
        lines.first.fill("去哪儿？")
        lines.last.fill("上海。")
        add = page.get_by_label("第 1 段再加一轮人物 1")
        add.click()
        expect(lines).to_have_count(3)
        expect(lines.last).to_be_focused()
        lines.last.fill("赶得上吗？" * 12)
        expect(box.locator(".performance-time")).to_contain_text("建议精简")
        lines.last.fill("一起走吧。")
        expect(box.locator(".performance-time")).not_to_contain_text("建议精简")
        box.locator(".turn-controls").last.get_by_text("上移").click()
        expect(lines.nth(1)).to_have_value("一起走吧。")
        box.locator(".turn-controls").nth(1).get_by_text("删除").click()
        expect(lines).to_have_count(2)
        add.click()
        lines.last.fill("快走吧。")
        self.assertFalse(box.evaluate("el => el.scrollWidth > el.clientWidth + 1"))
        box.locator("input[type=checkbox]").first.uncheck()
        expect(lines).to_have_count(1)
        expect(lines).to_have_value("上海。")
        expect(get("#shotCastTools")).to_contain_text("人物 1 出场 0 段，0 句")
        self.assertFalse(self.worker.prompts or self.errors or self.outside)

    def test_reuse_cast_scene_across_projects_on_mobile(self):
        ids = {}
        for name, color in (("小岚", "blue"), ("店员", "white"), ("花店", "green")):
            path = config.DATA_DIR / (name + ".png")
            Image.new("RGB", (96, 120), color).save(path)
            ids[name] = jobs.add_asset_file(path)["id"]
        jobs.set_character_profile(ids["小岚"], "小岚", "蓝外套")
        jobs.set_character_profile(ids["店员"], "店员", "白围裙")
        jobs.set_scene(ids["花店"], "花店")
        page = self.open(390)
        get = page.locator
        get('button[data-pane="library"]').click()
        get(".asset-card").filter(has_text="小岚").locator(".asset-character").click()
        get("#costarSelect").select_option(ids["店员"])
        get("#addCostar").click()
        get('button[data-pane="library"]').click()
        get(".asset-card").filter(has_text="花店").locator(".asset-thumb").click()
        get("#openCastPresets").click()
        get("#castPresetName").fill("买花")
        get("#castPresetSave").click()
        expect(get("#castPresetPreview")).to_contain_text("主角 · 小岚")
        expect(get("#castPresetPreview")).to_contain_text("配角 1 · 店员")
        expect(get("#castPresetPreview")).to_contain_text("场景 · 花店")
        self.assertFalse(get("#castPresets").evaluate("d => d.scrollWidth > d.clientWidth + 2"))
        get('#castPresets [data-dismiss]').click()
        other = self.open(390)
        get = other.locator
        get('button[data-pane="library"]').click()
        get(".asset-card").filter(has_text="花店").locator(".asset-thumb").click()
        get("#promptInput").fill("推开 @图片1 的门。")
        get("#openCastPresets").click()
        expect(get("#castPresetPreview")).to_contain_text("配角 1")
        jobs.set_character_profile(ids["小岚"], "小岚", "蓝色长外套")
        get("#castPresetApply").click()
        expect(get("#castPresetStatus")).to_contain_text("预览后人物档案或素材已变化")
        get("#castPresetRefresh").click()
        expect(get("#castPresetStatus")).to_contain_text("最新内容")
        expect(get("#castPresetPreview")).to_contain_text("蓝色长外套")
        get("#castPresetApply").click()
        expect(get("#characterDescription")).to_have_text("蓝色长外套")
        expect(get("#promptInput")).to_have_value("推开 @图片3 的门。")
        get("#openCastPresets").click()
        get("#castPresetUpdate").click()
        expect(get("#castPresetStatus")).to_contain_text("已保存")
        get("#castPresetDelete").click()
        expect(get("#castPresetApply")).to_be_disabled()
        get('#castPresets [data-dismiss]').click()
        expect(get("#characterTitle")).to_have_text("小岚")
        get("#btnGenerate").click()
        expect(get("#planMaterials")).to_contain_text("配角 1")
        expect(get("#planMaterials")).to_contain_text("花店.png")
        get("#planBack").click()
        self.assertFalse(self.worker.prompts)
        self.assertFalse(self.errors + self.outside)

    def test_recovery_across_tabs(self):
        first = self.open(390)
        first.locator('[data-start="story"]').click()
        first.locator("#promptInput").fill("走进花店")
        expect(first.locator("#creativeStatus")).to_contain_text("已存到本机")
        first.reload()
        expect(first.locator("#promptInput")).to_have_value("走进花店")
        first.close()
        left = self.open()
        right = self.open(390)
        for page in (left, right):
            page.locator("#resumeDraft").click()
            expect(page.locator("#promptInput")).to_have_value("走进花店")
        for page, line in ((left, "第一次编辑"), (right, "第二次编辑")):
            page.locator("#promptInput").fill(line)
            expect(page.locator("#creativeStatus")).to_contain_text("已存到本机")
        self.assertEqual({entry["name"] for entry in recovery.summaries()}, {"第一次编辑", "第二次编辑"})
        self.assertFalse(self.worker.prompts)
        self.assertFalse(self.errors + self.outside)

    def test_four_cuts_and_only_one_retake(self):
        page = self.open()
        get = page.locator
        get('[data-start="story"]').click()
        get("#secondsNumberInput").fill("60")
        get("#promptInput").fill("走到邮筒前")
        get("#btnGenerate").click()
        expect(get("#planWarning")).to_contain_text("共用描述")
        get("#planFix").click()
        expect(get("#storyboardList textarea")).to_have_count(5)
        actions = ["走到邮筒前", "投出信件", "走到邮筒前。", "等候公车", "上车离开"]
        for i, text in enumerate(actions):
            get("#shotAction" + str(i)).fill(text)
        expect(get(".shot-risk:visible")).to_contain_text("第 1 段")
        get(".shot-risk:visible input").check()
        states = ["拿着信", "站在投递口前", "右手空着", "在车站旁", "公车到站", "车门关闭"]
        for i, text in enumerate(states):
            get("#shotState" + str(i)).fill(text)
        expect(get("#shotSummary")).to_contain_text("4 / 4")
        get("#reviewStrictInput").check()
        expect(get("#creativeStatus")).to_contain_text("已存到本机")
        page.reload()
        expect(get("#shotState2")).to_have_value("右手空着")
        expect(get(".shot-start").nth(1)).to_contain_text("右手空着")
        expect(get("#reviewStrictInput")).to_be_checked()
        expect(get(".shot-risk:visible input")).to_be_checked()
        self.assertFalse(self.worker.prompts)
        self.clip(12.25)
        get("#autoReviewInput").check()
        get("#btnGenerate").click()
        expect(get("#planShots")).to_contain_text("有意重复")
        expect(get("#planShots")).to_contain_text("右手空着")
        get("#planSubmit").click()
        page.get_by_role("button", name="衔接总览").click(timeout=45000)
        expect(get("#seamsNotes > div")).to_have_count(4)
        expect(get("#seamsImage img")).to_be_visible()
        old = jobs.list_jobs()[0]
        self.assertEqual(old["shot_states"], states)
        self.assertEqual(old["intentional_repeats"], [3])
        self.assertEqual(len(self.worker.prompts), 5)
        get("#seamsRetake").click()
        get('[data-review="segment"]').select_option("1")
        get('[data-review="only"]').check()
        self.assertEqual(old["segments"][1]["frames"], 287)
        expect(get("#reviewPlan")).to_contain_text("11.96 秒")
        get('[data-review="retake"]').click()
        page.get_by_role("button", name="审核第 2 段").click()
        expect(get('[data-review="warning"]')).to_contain_text("右手空着")
        get('[data-review="approve"]').click()
        expect(page.get_by_role("button", name="衔接总览")).to_have_count(2)
        new = jobs.list_jobs()[0]
        self.assertEqual(len(self.worker.prompts), 6)
        self.assertEqual(new["shot_states"], states)
        self.assertEqual([i for i, (a, b) in enumerate(zip(old["segments"], new["segments"]))
                          if a["file"] != b["file"]], [1])
        self.assertEqual(media.validate_video_output(config.OUTPUTS_DIR / new["local_file"], 1440, exact=True), 1440)
        self.assertFalse(self.errors + self.outside)

    def workflow(self, width):
        page = self.open(width)
        get = page.locator
        get('[data-start="person"]').click()
        expect(get("#imgEngineInput")).to_have_value("sdxl")
        get("#promptInput").fill("Adult traveler, blue jacket")
        get("#sdCountInput").select_option("2")
        get("#btnGenerate").click()
        expect(get("#planBudget")).to_contain_text("GPU 生成 2 次")
        get("#planBack").click()
        self.assertEqual(len(self.worker.prompts), 0)
        get("#btnGenerate").click()
        get("#planSubmit").click()
        get(".job-card").first.get_by_text("对比本组").click()
        expect(get("#batchTitle")).to_contain_text("2/2")
        get("#batchCandidates .candidate").nth(1).get_by_role("button").click()
        expect(get("#characterReference")).to_be_visible()
        expect(get("#secondsNumberInput")).to_have_value("30")
        get("#promptInput").fill("走到邮筒前\n投出信件\n空手离开")
        get("#btnManualStoryboard").click()
        expect(get("#storyboardList textarea")).to_have_count(3)
        get("#shotState1").fill("在邮筒边")
        get("#shotState2").fill("信封落入邮筒")
        expect(get("#shotSummary")).to_contain_text("2 / 2")
        self.clip(4.25)
        get("#btnGenerate").click()
        expect(get("#planMaterials")).to_contain_text("主角")
        expect(get("#planShots")).to_contain_text("空手离开")
        expect(get("#planBudget")).to_contain_text("GPU 生成 3 次")
        self.assertFalse(get("#planDialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        get("#planPreview").click()
        get(".job-card").first.get_by_text("返回创作台").click()
        self.assertEqual(len(self.worker.prompts), 3)
        expect(get("#storyboardList textarea").nth(1)).to_have_value("投出信件")
        self.clip(ALIGNED_SHOT_SECONDS)
        get("#reviewInput").check()
        get("#btnGenerate").click()
        get("#planSubmit").click()
        for index in (1, 2, 3):
            review = page.get_by_role("button", name=f"审核第 {index} 段")
            review.click()
            if index == 2:
                get('[data-review="retake"]').click()
                expect(get('[data-review="retake"]')).not_to_be_visible()
                expect(get(".job-card").first).to_contain_text("重拍待审核")
                review.click()
            get('[data-review="approve"]').click()
        page.get_by_role("button", name="衔接总览").click()
        expect(get("#seamsNotes > div")).to_have_count(2)
        expect(get("#seamsImage img")).to_be_visible()
        get("#seamsDialog [data-dismiss]").click()
        page.get_by_role("button", name="按分镜剪辑").click()
        get("#editTitle").fill("离线测试")
        get("#editExport").click()
        expect(get(".job-card").first).to_contain_text("重新剪辑")
        self.assertEqual(len(self.worker.prompts), 7)
        output = next(job for job in jobs.list_jobs() if job["mode"] == "edit")
        self.assertEqual(media.validate_video_output(config.OUTPUTS_DIR / output["local_file"], 720, exact=True), 720)
        music = config.DATA_DIR / "tone.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=0.5",
                        str(music)], check=True, timeout=5)
        track = jobs.add_asset_file(music)
        get(".job-card").first.get_by_text("后期成片", exact=True).click()
        get("#post-music").select_option(track["id"])
        get("#post-start").fill("11.125")
        get("#post-listen").click()
        expect(get("#post-mix")).to_be_visible()
        page.wait_for_function("document.querySelector('#post-mix').duration === 5")
        expect(get("#post-mix-result")).to_contain_text("11.125 至 16.125")
        get("#post-music-volume").press("ArrowRight")
        expect(get("#post-mix")).to_be_hidden()
        get("#post-span").select_option("10")
        get("#post-listen").click()
        page.wait_for_function("document.querySelector('#post-mix').duration === 10")
        self.assertFalse(get(".post-dialog").evaluate("el => el.scrollWidth > el.clientWidth + 2"))
        with page.expect_request("**/post/queue") as req:
            get("#post-render").click()
        self.assertEqual(len(req.value.post_data_json["preview_stamp"]), 64)
        expect(get(".post-dialog")).not_to_be_visible()
        expect(get("#editQueueList .edit-task").first).to_contain_text("后期 · 离线测试")
        expect(get("#editQueueList .edit-task").first).to_contain_text("已完成", timeout=45000)
        finished = next(j for j in jobs.list_jobs() if j["mode"] == "post")
        self.assertEqual(finished["source_job_id"], output["id"])
        self.assertEqual(finished["postprocess"]["music_volume"], 21)
        path = config.OUTPUTS_DIR / finished["local_file"]
        self.assertTrue(media.probe_media(path, "video")["has_audio"])
        self.assertEqual(media.validate_video_output(path, 720, exact=True), 720)
        self.assertEqual(len(self.worker.prompts), 7)
        self.assertFalse(self.errors + self.outside)

    def test_desktop(self):
        self.workflow(1366)

    def test_mobile(self):
        self.workflow(390)


if __name__ == "__main__":
    unittest.main(verbosity=2)
