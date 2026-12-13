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

    def clip(self, duration):
        path = config.DATA_DIR / "synthetic.mp4"
        subprocess.run(["ffmpeg", "-y", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        f"testsrc2=s=240x240:r=24:d={duration}", "-c:v", "libx264", "-threads", "1",
                        "-preset", "ultrafast", str(path)], check=True, timeout=15)
        self.worker.video = path.read_bytes()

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
        expect(get("#reviewPlan")).to_contain_text("12 秒")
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
        self.clip(10.25)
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
