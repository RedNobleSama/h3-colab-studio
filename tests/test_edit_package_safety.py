"""Safety checks for exporting and restoring a project's saved local edit."""
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from h3_studio import config, edit_drafts, editing, jobs, post_drafts, project_package as package, projects
from tests.studio_test_case import StudioTestCase
from tests.test_project_package import archive, create_project_video, photo, rebuild


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class EditPackageSafetyTests(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.body, self.job, self.post = create_project_video()
        self.body["include_edit"] = True
        self.pid = self.body["project_id"]
        ref = dict(source="job", id=self.job["id"])
        self.clip = dict(ref, stamp=editing.prepare(ref)["stamp"], start=3, end=21, muted=False)
        self.edit = dict(title="剪辑", canvas="original", fit="contain", subtitles=True, clips=[self.clip])
        edit_drafts.save(dict(project_id=self.pid, revision=0, draft=self.edit))

    def snapshot(self):
        return {p: p.read_bytes() for p in self.data_dir.rglob("*") if p.is_file()}

    def test_export_requires_a_new_preview_even_after_reverting_a_cut(self):
        req = dict(self.body, stamp=package.plan(self.body)["stamp"])
        changed = dict(self.edit, clips=[dict(self.clip, start=5)])
        for revision, draft in enumerate((changed, self.edit), 1):
            edit_drafts.save(dict(project_id=self.pid, revision=revision, draft=draft))
            with self.assertRaisesRegex(ValueError, "重新核对"):
                archive(req)

    def test_stale_and_missing_sources_only_block_exports_including_the_edit(self):
        body = dict(self.body, video_ids=[])
        req = dict(body, stamp=package.plan(body)["stamp"])
        original = dict(body, include_edit=False)
        stamp = package.plan(original)["stamp"]
        post = dict(self.job["postprocess"], srt=self.job["postprocess"]["srt"].replace("成片字幕", "新字幕"))
        config.save_json(config.JOBS_PATH, [dict(self.job, postprocess=post)])
        def check(reason):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(ValueError, reason):
                    archive(req)
                plan = package.plan(original)
                self.assertIn(reason, plan["available_edit"]["error"])
                self.assertNotIn("edit", plan)
                report = package.inspect(archive(dict(original, stamp=stamp)))
                self.assertTrue(report["ready"])
                self.assertNotIn("edit", report)
                self.assertFalse(report.get("videos"))

        check("字幕已变化")
        (config.OUTPUTS_DIR / self.job["local_file"]).unlink()
        check("原视频缺失")

    def test_malformed_timeline_is_rejected_by_both_preview_and_import(self):
        saved = archive(self.body)
        cases = {
            "wrong version": lambda m: m.update(version=2),
            "no edit": lambda m: m.pop("edit"),
            "no clips": lambda m: m["edit"].update(clips=[]),
            "too many clips": lambda m: m["edit"].update(clips=m["edit"]["clips"] * 17),
            "extra field": lambda m: m["edit"].update(project_id=self.pid),
        }
        for fields in (dict(source="asset", ref=self.post["music_id"]), dict(source="job"),
                       dict(ref=True), dict(ref="1"), dict(ref=0), dict(ref=2), dict(id=self.job["id"]),
                       dict(stamp=self.clip["stamp"]), dict(start=21), dict(end=3.5), dict(muted=0)):
            cases[str(fields)] = lambda m, values=fields: m["edit"]["clips"][0].update(values)
        before = self.snapshot()
        for label, change in cases.items():
            bad = rebuild(saved, lambda m, files: change(m))
            for operation in (package.inspect, package.restore):
                with self.subTest(case=label, operation=operation.__name__), self.assertRaises(ValueError):
                    operation(bad)
        self.assertEqual(self.snapshot(), before)

    def test_cut_past_the_actual_24_frames_is_rejected_on_export_and_import(self):
        bad = rebuild(archive(self.body), lambda m, files: m["edit"]["clips"][0].update(end=25))
        draft = dict(self.edit, clips=[dict(self.clip, end=25)])
        edit_drafts.save(dict(project_id=self.pid, revision=1, draft=draft))
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "超出原视频时长"):
            archive(self.body)
        with self.assertRaisesRegex(ValueError, "超出原视频时长"):
            package.restore(bad)
        self.assertEqual(self.snapshot(), before)

    def test_later_write_failure_removes_the_new_edit_and_restores_all_files(self):
        saved = archive(self.body)
        jobs.delete_job(self.job["id"])
        jobs.delete_asset(self.post["music_id"])
        projects.remove(self.pid, 1)
        photo("保留的素材")
        jobs._record_job(dict(id="keep", mode="text", status="error"))
        before = self.snapshot()
        replace = Path.replace

        def fail_history(path, target):
            if target == config.JOBS_PATH:
                self.assertNotEqual(config.ASSETS_PATH.read_bytes(), before[config.ASSETS_PATH])
                raise OSError("history full")
            return replace(path, target)

        failures = [
            ("post full", patch.object(post_drafts, "create_locked", side_effect=OSError("post full"))),
            ("history full", patch.object(Path, "replace", fail_history)),
        ]
        for label, failure in failures:
            with self.subTest(failure=label), patch.object(edit_drafts, "create_locked",
                                                         wraps=edit_drafts.create_locked) as created:
                with failure, self.assertRaisesRegex(OSError, label):
                    package.restore(saved)
                created.assert_called_once()
                self.assertEqual(self.snapshot(), before)
