"""Optional real-browser regression: python -m tests.browser_workflow.

Only a private temporary workspace and loopback worker are used. The fixtures
provide media for the real HTTP client, review decisions and FFmpeg exporter.
"""
import os
import shutil
import subprocess
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

from h3_studio import config, edit_queue, jobs, media, recovery, server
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
        page.get_by_role("button", name="按分镜剪辑").click()
        get("#editTitle").fill("离线测试")
        get("#editExport").click()
        expect(get(".job-card").first).to_contain_text("重新剪辑")
        self.assertEqual(len(self.worker.prompts), 7)
        output = next(job for job in jobs.list_jobs() if job["mode"] == "edit")
        self.assertEqual(media.validate_video_output(config.OUTPUTS_DIR / output["local_file"], 720, exact=True), 720)
        self.assertFalse(self.errors + self.outside)

    def test_desktop(self):
        self.workflow(1366)

    def test_mobile(self):
        self.workflow(390)


if __name__ == "__main__":
    unittest.main(verbosity=2)
