"""Media-bearing v2 packs across local libraries, without contacting a worker."""
import hashlib
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
import zipfile

from h3_studio import config, jobs, media, post_drafts, postprocess, project_package as package, projects
from tests.studio_test_case import StudioTestCase
from tests.test_project_package import archive, create_project_video, photo, rebuild, record


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class ProjectVideoTests(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.body, self.job, self.draft = create_project_video()
        self.jid = self.job["id"]
        self.audio = self.draft["music_id"]

    def clear_originals(self):
        jobs.delete_job(self.jid)
        jobs.delete_asset(self.audio)
        projects.remove(self.body["project_id"], 1)

    def test_default_stays_v1_and_available_list_does_not_disclose_private_text(self):
        body = dict(self.body, video_ids=[])
        report = package.plan(body)
        self.assertEqual(report["videos"], [])
        self.assertEqual(report["assets"], [])
        self.assertEqual([item["id"] for item in report["available_videos"]], [self.jid])
        metadata = json.dumps(report, ensure_ascii=False)
        for value in ("private-job-prompt", "private-filename", "secret.invalid", "编辑中"):
            self.assertNotIn(value, metadata)
        with zipfile.ZipFile(archive(body)) as z:
            self.assertEqual(z.namelist(), ["manifest.json"])
            self.assertEqual(json.loads(z.read("manifest.json"))["version"], 1)
        projects.remove(self.body["project_id"], 1)
        self.assertEqual(package.plan(body)["available_videos"], [])
        with self.assertRaises(ValueError):
            archive(self.body)

    def test_cross_machine_edited_video_can_render_and_pack_again(self):
        orig = (config.OUTPUTS_DIR / self.job["local_file"]).read_bytes()
        report = package.plan(self.body)
        self.assertEqual([r["id"] for r in report["assets"]], [self.audio])
        saved = archive(dict(self.body, stamp=report["stamp"]))
        with zipfile.ZipFile(saved) as z:
            meta = z.read("manifest.json").decode()
            self.assertEqual(json.loads(meta)["version"], 2)
            for value in ("private-", "secret.invalid", self.body["project_id"], "worker_seconds", "local_file"):
                self.assertNotIn(value, meta)
            self.assertEqual(len(z.namelist()), 3)
        self.clear_originals()
        before = package.inspect(saved)
        self.assertTrue(before["ready"])
        self.assertTrue(before["videos"][0]["has_draft"])
        self.assertTrue(before["videos"][0]["has_subtitles"])
        self.assertEqual(jobs.list_jobs(), [])
        with patch.object(jobs, "COMFY") as client:
            new = package.restore(saved, expected=before, name="在另一台电脑剪辑")
            self.assertFalse(client.mock_calls)
        [restored] = jobs.list_jobs()
        self.assertEqual(restored["project_id"], new["id"])
        self.assertEqual(restored["project_name"], new["name"])
        self.assertEqual(restored["mode"], "restored")
        self.assertEqual(restored["restored_title"], report["videos"][0]["title"])
        self.assertNotIn("prompt", restored)
        self.assertEqual(restored["status"], "done")
        dest = config.OUTPUTS_DIR / restored["local_file"]
        self.assertEqual(dest.read_bytes(), orig)
        edit = postprocess.prepare(restored["id"], {})
        self.assertEqual(edit["srt"], self.job["postprocess"]["srt"])
        self.assertEqual(edit["draft_revision"], 1)
        [track] = jobs.list_assets()
        self.assertNotEqual(track["id"], self.audio)
        self.assertEqual(edit["draft"], dict(self.draft, music_id=track["id"], voice_id=track["id"]))
        changes = dict(edit["draft"], srt=edit["srt"])
        self.assertTrue(postprocess.update_draft(restored["id"], {"revision": 1, "draft": changes})["saved"])
        new_job = postprocess.export_video(restored["id"], changes)
        self.assertNotIn("seed", new_job)
        self.assertNotIn("prompt", new_job)
        self.assertEqual(new_job["project_id"], new["id"])
        self.assertTrue(media.probe_media(config.OUTPUTS_DIR / new_job["local_file"], "video")["has_audio"])
        again = archive(dict(new, project_id=new["id"], video_ids=[new_job["id"], restored["id"]]))
        check = package.inspect(again)
        self.assertEqual([r["has_draft"] for r in check["videos"]], [False, True])
        self.assertEqual([r["status"] for r in check["assets"]], ["reuse"])
        second = package.restore(again)
        self.assertEqual(len(jobs.list_assets()), 1)
        duplicate = next(j for j in jobs.list_jobs() if j["project_id"] == second["id"] and
                         post_drafts.read(j["id"])["draft"])
        self.assertNotEqual(duplicate["local_file"], restored["local_file"])
        jobs.delete_job(duplicate["id"])
        self.assertTrue(dest.is_file())
        self.assertEqual(post_drafts.read(restored["id"])["revision"], 2)

    def test_deleted_or_excluded_audio_and_draft_changes_are_reported(self):
        plan = package.plan(self.body)
        postprocess.update_draft(self.jid, dict(revision=1, draft=dict(self.draft, srt="修改后")))
        with self.assertRaisesRegex(ValueError, "重新核对"):
            archive(dict(self.body, stamp=plan["stamp"]))
        partial = archive(dict(self.body, include=[]))
        self.assertTrue(package.inspect(partial)["ready"])
        jobs.delete_asset(self.audio)
        self.assertFalse(package.inspect(partial)["ready"])
        with self.assertRaisesRegex(ValueError, "原文件"):
            package.restore(partial)
        with self.assertRaisesRegex(ValueError, "配乐|配音"):
            package.plan(self.body)
        simple = archive(dict(self.body, include_drafts=False))
        report = package.inspect(simple)
        self.assertEqual(report["assets"], [])
        self.assertFalse(report["videos"][0]["has_draft"])
        self.assertTrue(report["videos"][0]["has_subtitles"])
        package.restore(simple)
        restored = jobs.list_jobs()[0]
        self.assertIsNone(post_drafts.read(restored["id"])["draft"])
        self.assertIn("成片字幕", restored["postprocess"]["srt"])

    def test_new_project_cannot_claim_outputs_from_another_project(self):
        other = projects.save(record())
        for value in (other["id"], "", None, "unknown"):
            with self.subTest(project_id=value), self.assertRaises(ValueError):
                archive(dict(self.body, project_id=value))

    def test_linked_draft_cannot_include_private_edits_from_another_video(self):
        path = post_drafts._path(self.jid)
        other = post_drafts._path("unrelated")
        path.rename(other)
        path.symlink_to(other)
        with self.assertRaisesRegex(ValueError, "后期草稿"):
            archive(self.body)
        saved = archive(dict(self.body, include_drafts=False))
        self.assertNotIn("编辑中".encode(), saved.getvalue())

    def test_bad_video_never_exports_even_when_still_marked_done(self):
        path = config.OUTPUTS_DIR / self.job["local_file"]
        path.write_bytes(path.read_bytes()[:200])
        with self.assertRaisesRegex(ValueError, "视频|画面"):
            archive(self.body)

    def test_schema_rejects_malicious_or_unlinked_rows_and_damaged_video(self):
        saved = archive(self.body)
        cases = [
            lambda m, f: m.update(version=1),
            lambda m, f: m.update(videos=[]),
            lambda m, f: m.update(videos="film"),
            lambda m, f: m["videos"][0].update(embedded=False),
            lambda m, f: m["videos"][0].update(sha256="b"*64),
            lambda m, f: m["videos"][0].update(size=True),
            lambda m, f: m["videos"][0]["video"].update(ext="../../../hidden.mp4"),
            lambda m, f: m["videos"][0]["video"].update(source_job_id="original"),
            lambda m, f: m["videos"][0]["video"]["draft"].update(voice_id="missing"),
            lambda m, f: m["videos"][0]["video"]["draft"].update(music_id="", voice_id=""),
            lambda m, f: f.pop("videos/0001.mp4"),
        ]
        for i, change in enumerate(cases):
            with self.subTest(change=i):
                altered = rebuild(saved, change)
                with self.assertRaises(ValueError):
                    package.inspect(altered)
                with self.assertRaises(ValueError):
                    package.restore(altered)
        self.assertEqual(len(jobs.list_jobs()), 1)
        self.assertEqual(len(projects.summaries()), 1)
        self.assertEqual(len(list(config.OUTPUTS_DIR.iterdir())), 1)

    def test_failed_commit_keeps_prior_indexes_and_removes_files_and_sidecars(self):
        saved = archive(self.body)
        self.clear_originals()
        photo("保留原库")
        jobs._record_job(dict(id="keep", mode="text", status="error"))
        original_replace = Path.replace
        def disk_full(path, target):
            if target == config.JOBS_PATH:
                raise OSError("disk full")
            return original_replace(path, target)
        def undecodable(manifest, files):
            name = "videos/0001.mp4"
            files[name] = b"x" * len(files[name])
            manifest["videos"][0]["sha256"] = hashlib.sha256(files[name]).hexdigest()
        def snapshot():
            return {p: p.read_bytes() for p in self.data_dir.rglob("*") if p.is_file()}
        before = snapshot()
        with patch.object(Path, "replace", disk_full), self.assertRaisesRegex(OSError, "disk full"):
            package.restore(saved)
        self.assertEqual(before, snapshot())
        with self.assertRaisesRegex(ValueError, "视频|画面"):
            package.restore(rebuild(saved, undecodable))
        self.assertEqual(before, snapshot())
        with patch.object(post_drafts, "save", side_effect=OSError("sidecar")), self.assertRaises(OSError):
            package.restore(saved)
        self.assertEqual(before, snapshot())
