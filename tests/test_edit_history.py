"""Offline storage compatibility and retention for saved edits."""
import shutil
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from h3_studio import config, edit_drafts
from tests.studio_test_case import StudioTestCase


class EditHistoryTests(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.path = edit_drafts._path(None)
        self.draft = dict(title="片头", canvas="original", fit="contain", subtitles=False,
                          clips=[dict(source="job", id="missing", stamp="b" * 64, start=1, end=71, muted=True)])

    def save(self, revision, title):
        return edit_drafts.save(dict(project_id=None, revision=revision, draft=dict(self.draft, title=title)))

    def label(self, revision, target, label, previous=""):
        return edit_drafts.label(dict(project_id=None, revision=revision, target=target,
                                      previous=previous, label=label))

    def versions(self):
        return edit_drafts.history({"project_id": None})["versions"]

    def test_legacy_file_read_is_non_mutating_and_first_change_retains_previous_revision(self):
        old = dict(revision=56, draft=self.draft)
        config.save_json(self.path, old)
        stamp, raw = self.path.stat().st_mtime, self.path.read_bytes()
        self.assertEqual(edit_drafts.read(None), old)
        self.assertEqual(self.versions(), [dict(old, saved_at=stamp, label="")])
        self.assertTrue(self.save(55, "片头")["saved"])
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(self.save(56, "新标题")["revision"], 57)
        self.assertEqual([v["revision"] for v in self.versions()], [57, 56])
        self.assertEqual(self.versions()[1]["draft"], self.draft)
        self.assertEqual(self.versions()[1]["saved_at"], stamp)
        self.assertNotIn("versions", edit_drafts.read(None))

    def test_upgrade_copy_can_be_rolled_back_without_rewriting_backup(self):
        old = dict(revision=11, draft=self.draft)
        config.save_json(self.path, old)
        raw = self.path.read_bytes()
        backup = self.data_dir / "backup"
        shutil.copytree(self.path.parent, backup)
        self.label(11, 11, "升级前的镜头")
        self.assertTrue(self.save(11, "新镜头")["saved"])
        self.assertEqual(len(self.versions()), 2)
        self.assertEqual((backup / self.path.name).read_bytes(), raw)
        self.path.parent.rename(self.data_dir / "upgraded")
        shutil.copytree(backup, self.path.parent)
        self.assertEqual(edit_drafts.read(None), old)
        self.assertEqual(self.path.read_bytes(), raw)

    def test_retention_and_unpin_do_not_change_the_current_revision(self):
        self.save(0, "开头")
        self.label(1, 1, "保留开场")
        for n in range(1, 45):
            self.save(n, str(n))
        versions = self.versions()
        self.assertEqual([v["revision"] for v in versions], [*range(45, 14, -1), 1])
        self.assertEqual(versions[-1]["label"], "保留开场")
        renamed = self.label(45, 1, "开头原版", "保留开场")
        self.assertEqual(renamed["revision"], 45)
        self.assertEqual(renamed["versions"][-1]["saved_at"], versions[-1]["saved_at"])
        self.label(45, 1, "", "开头原版")
        self.assertEqual([v["revision"] for v in self.versions()], list(range(45, 14, -1)))
        with self.assertRaises(ValueError):
            edit_drafts.restore(dict(project_id=None, revision=45, target=1))
        self.assertEqual(self.versions()[0], versions[0])

    def test_limit_rename_conflicts_and_noop_do_not_write(self):
        for i in range(10):
            self.save(i, str(i))
            self.label(i+1, i+1, "镜头" + str(i))
        self.save(10, "新剪辑")
        before = self.path.read_bytes()
        for name in ("超过上限", 0, False, "   ", "x" * 41, "\n换行", "多余空白 "):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.label(11, 11, name)
        with self.assertRaises(ValueError):
            self.label(11, 1, "冲突")
        with self.assertRaises(ValueError):
            self.label(10, 1, "过期", "镜头0")
        with patch.object(config, "save_json") as write:
            self.label(11, 1, "镜头0", "镜头0")
            self.assertEqual(edit_drafts.restore(dict(project_id=None, revision=11, target=11))["revision"], 11)
            self.assertTrue(self.save(10, "新剪辑")["saved"])
            write.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)
        self.label(11, 1, "重命名", "镜头0")
        self.label(11, 1, "", "重命名")
        self.label(11, 11, "最终")
        self.assertEqual(self.versions()[0]["label"], "最终")

    def test_simultaneous_restore_and_new_edit_have_exactly_one_winner(self):
        self.save(0, "原稿")
        self.save(1, "第二版")
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(edit_drafts.restore, dict(project_id=None, revision=2, target=1))
            second = pool.submit(self.save, 2, "第三版")
            results = [first.result(), second.result()]
        self.assertCountEqual([r["saved"] for r in results], [False, True])
        self.assertEqual(results[0]["draft"], results[1]["draft"])
        self.assertEqual([v["revision"] for v in self.versions()], [3, 2, 1])

    def test_failed_atomic_replacement_preserves_current_and_pinned_edits(self):
        self.save(0, "原稿")
        self.label(1, 1, "保留")
        self.save(1, "第二版")
        before = self.path.read_bytes()
        with patch.object(type(self.path), "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.save(2, "不能写入")
            with self.assertRaises(OSError):
                self.label(2, 1, "名字", "保留")
            with self.assertRaises(OSError):
                edit_drafts.restore(dict(project_id=None, revision=2, target=1))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_bad_history_does_not_get_overwritten_by_next_autosave(self):
        self.save(0, "原稿")
        self.save(1, "编辑")
        head, older = self.versions()
        for entry in (None, head, dict(older, label=" "), dict(older, revision=True),
                      dict(older, saved_at=float("nan")), dict(older, extra="x"),
                      dict(older, draft=dict(self.draft, path="file"))):
            config.save_json(self.path, {"versions": [head, entry]})
            before = self.path.read_bytes()
            with self.subTest(item=entry), self.assertRaises(ValueError):
                self.save(2, "下一版")
            self.assertEqual(self.path.read_bytes(), before)
