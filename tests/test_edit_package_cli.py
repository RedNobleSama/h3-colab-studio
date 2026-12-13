"""Opt-in editable timelines for project ZIPs via the offline CLI."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import shutil
import unittest
from unittest.mock import patch

from h3_studio import cli, config, edit_drafts, editing, jobs, project_package, projects
from tests.studio_test_case import StudioTestCase
from tests.test_project_package import create_project_video, record


class TestEditPackageCLI(StudioTestCase):
    def invoke(self, *args, status=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli.main(["projects", *args])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, status, err.getvalue())
        return err.getvalue() if status else json.loads(out.getvalue())

    def test_edit_conflicts_with_manifest_only_in_either_order_before_read_or_write(self):
        path = self.data_dir / "conflict.zip"
        with patch.object(projects, "read") as read, patch.object(project_package, "plan") as plan:
            flags = ("--with-edit", "--manifest-only")
            for options in (flags, flags[::-1]):
                error = self.invoke("export", "missing", str(path), *options, status=2)
                self.assertIn("--with-edit", error)
                self.assertIn("--manifest-only", error)
            read.assert_not_called()
            plan.assert_not_called()
        self.assertFalse(path.exists())

    def test_opt_in_requires_a_saved_timeline_without_changing_default_export(self):
        pid = projects.save(record())["id"]
        path = self.data_dir / "first.zip"
        error = self.invoke("export", pid, str(path), "--with-edit", status=1)
        self.assertIn("剪辑", error)
        self.assertFalse(path.exists())
        with patch.object(project_package, "plan") as plan:
            summary = self.invoke("export", pid, str(path))
            plan.assert_not_called()
        self.assertEqual(set(summary), {"path", "size"})
        self.assertNotIn("edit", self.invoke("inspect", str(path)))

    def test_cli_list_select_and_all_named_versions(self):
        pid = projects.save(record())["id"]
        path = self.data_dir / "versions.zip"
        self.assertIn("没有", self.invoke("export", pid, str(path), "--with-edit-versions", status=1))
        self.assertFalse(path.exists())
        draft = dict(title="空时间轴", canvas="original", fit="contain", subtitles=True, clips=[])
        for i in range(3):
            edit_drafts.save(dict(project_id=pid, revision=i, draft=dict(draft, title="草稿" + str(i))))
            if i != 1:
                edit_drafts.label(dict(project_id=pid, revision=i+1, target=i+1, previous="", label="版本" + str(i+1)))
        self.assertEqual([i["revision"] for i in self.invoke("edit-versions", pid)], [3, 1])
        self.invoke("export", pid, str(path), "--edit-version", "2", status=1)
        for flags in [("--with-edit-versions", "--manifest-only"), ("--with-edit-versions", "--edit-version", "3"),
                      ("--edit-version", "1", "--manifest-only")]:
            self.invoke("export", pid, str(path), *flags, status=2)
            self.assertFalse(path.exists())
        for i, (flags, labels) in enumerate([(["--edit-version", "1"], ["版本1"]),
                                             (["--edit-version", "1", "--edit-version", "3"], ["版本3", "版本1"]),
                                             (["--with-edit-versions"], ["版本3", "版本1"])]):
            path = str(self.data_dir / f"named{i}.zip")
            report = self.invoke("export", pid, path, *flags)
            self.assertEqual([r["label"] for r in report["edit_versions"]], labels)
            self.assertEqual(report["edit_versions"], self.invoke("inspect", path)["edit_versions"])
            new = self.invoke("import", path)
            self.assertEqual([r["label"] for r in self.invoke("edit-versions", new["id"])], labels)

    def test_changed_edit_after_planning_does_not_leave_a_partial_archive(self):
        pid = projects.save(record())["id"]
        filename = "clip.mp4"
        (config.OUTPUTS_DIR / filename).write_bytes(b"placeholder")
        job = dict(id="saved", status="done", project_id=pid, mode="text", local_file=filename)
        jobs._record_job(job)
        cut = dict(source="job", id=job["id"], start=0, end=24, muted=False,
                   stamp=editing._describe("job", job)["stamp"])
        draft = dict(title="一", canvas="original", fit="cover", subtitles=False, clips=[cut])
        edit_drafts.save(dict(project_id=pid, revision=0, draft=draft))
        original_plan = project_package.plan

        def changed(body):
            before = original_plan(body)
            edit_drafts.save(dict(project_id=pid, revision=1, draft=dict(draft, title="二")))
            return before

        path = self.data_dir / "stale.zip"
        with patch.object(project_package, "plan", side_effect=changed):
            error = self.invoke("export", pid, str(path), "--with-edit", status=1)
        self.assertIn("重新核对", error)
        self.assertFalse(path.exists())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_explicit_and_implicit_originals_are_counted_once_and_reopen_after_import(self):
        body, job, _ = create_project_video()
        pid = body["project_id"]
        foreign = dict(job, id="foreign", project_id=projects.save(record())["id"], local_file="other.mp4")
        shutil.copyfile(config.OUTPUTS_DIR / job["local_file"], config.OUTPUTS_DIR / foreign["local_file"])
        jobs._record_job(foreign)
        clips = [dict(source="job", id=item["id"], start=2, end=14, muted=item is foreign,
                      stamp=editing._describe("job", item)["stamp"]) for item in (foreign, job, foreign)]
        draft = dict(title="站台", canvas="square", fit="cover", subtitles=True, clips=clips)
        edit_drafts.save(dict(project_id=pid, revision=0, draft=draft))
        for index, options in enumerate(([], ["--video", job["id"]], ["--all-videos", "--without-post-drafts"])):
            path = str(self.data_dir / f"cut{index}.zip")
            summary = self.invoke("export", pid, path, "--with-edit", *options)
            self.assertEqual(summary["video_count"], 2)
            self.assertEqual(summary["edit"], dict(title="站台", clips=3, frames=36, sources=2, external=1))
            report = self.invoke("inspect", path)
            self.assertTrue(report["ready"])
            self.assertEqual(report["edit"]["frames"], 36)
            self.assertTrue(all(v["edit_source"] for v in report["videos"]))
            self.assertEqual(sum(v["has_draft"] for v in report["videos"]), int(index == 1))
        restored = self.invoke("import", path, "--name", "剪辑副本")
        cuts = edit_drafts.read(restored["id"])["draft"]["clips"]
        self.assertEqual([c["muted"] for c in cuts], [True, False, True])
        self.assertEqual(cuts[0], cuts[2])
        self.assertEqual({c["id"] for c in cuts}, {v["id"] for v in self.invoke("videos", restored["id"])})
        self.assertEqual(editing._timeline(cuts)[1], 36)
