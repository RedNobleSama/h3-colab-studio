"""Timeline validation and publication with isolated indexes and stubbed media I/O."""
import subprocess
from unittest.mock import call, patch

from h3_studio import config, editing, jobs, media
from tests.studio_test_case import StudioTestCase


class TestEditing(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.output = config.OUTPUTS_DIR / "原片 #1.mp4"
        self.library = config.LIBRARY_DIR / "asset.webm"
        self.output.write_bytes(b"original")
        self.library.write_bytes(b"library")
        # Two namespaces can contain the same identifier.
        self.job = dict(id="same", mode="post", status="done", local_file=self.output.name,
                        prompt="private text", postprocess=dict(burn=True, srt="1\n00:00:00,000 --> 00:00:00,500\n台词\n"))
        self.asset = dict(id="same", name="素材", kind="video", file=self.library.name)
        config.save_json(config.JOBS_PATH, [self.job])
        config.save_json(config.ASSETS_PATH, [self.asset])
        probe = patch.object(media, "probe_media", return_value=dict(width=320, height=180, duration=2.0,
                                                                     has_audio=True, rotation=0))
        self.probe = probe.start()
        self.addCleanup(probe.stop)
        render = patch.object(editing.edit_render, "render", side_effect=self.publish)
        self.render = render.start()
        self.addCleanup(render.stop)

    @staticmethod
    def publish(clips, dest, width, height, fit):
        dest.write_bytes(b"edit")

    def clip(self, source="job", start=0, end=48):
        ref = dict(source=source, id="same")
        return dict(ref, stamp=editing.prepare(ref)["stamp"], start=start, end=end, muted=False)

    def test_list_local_videos_without_probing_or_disclosing_private_fields(self):
        others = [dict(self.job, id="live", status="running"), dict(self.job, id="picture", mode="image"),
                  dict(self.job, id="missing", local_file="gone.mp4"), dict(self.job, id="../outside")]
        config.save_json(config.JOBS_PATH, [self.job, *others])
        config.save_json(config.ASSETS_PATH, [self.asset, dict(self.asset, id="music", kind="audio")])
        sources = editing.sources()
        self.assertEqual(len(sources), 2)
        rows = {row["source"]: row for row in sources}
        self.probe.assert_not_called()
        self.assertEqual({key: row["id"] for key, row in rows.items()}, {"asset": "same", "job": "same"})
        self.assertIn("%20%231.mp4", rows["job"]["url"])
        self.assertTrue(rows["job"]["has_subtitles"])
        self.assertFalse(rows["asset"]["has_subtitles"])
        for row in rows.values():
            self.assertFalse({"srt", "path", "prompt", "local_file"} & row.keys())
            self.assertNotIn("private text", row["title"])

    def test_refuse_unmanaged_missing_empty_or_linked_sources_before_probing(self):
        outside = self.data_dir / "external.mp4"
        outside.write_bytes(b"not managed")
        for root in (config.LIBRARY_DIR, config.OUTPUTS_DIR):
            (root / "link.mp4").symlink_to(outside)
            (root / "empty.mp4").touch()
        for name in (str(outside), "../external.mp4", r"..\external.mp4", "link.mp4", "empty.mp4",
                     "missing.mp4", "file.m3u8", None):
            with self.subTest(name=name):
                config.save_json(config.JOBS_PATH, [dict(self.job, local_file=name)])
                config.save_json(config.ASSETS_PATH, [dict(self.asset, file=name)])
                self.assertEqual(editing.sources(), [])
                for source in ("job", "asset"):
                    with self.assertRaises(ValueError):
                        self.clip(source)
        self.probe.assert_not_called()

    def test_probe_once_per_unique_source_and_keep_order_and_recipe(self):
        self.probe.return_value.update(width=319, height=179, rotation=90)
        first, second = self.clip("asset", 24, 48), self.clip("job", 0, 12)
        sequence = [first, second, dict(first, start=0, end=1, muted=True)]
        self.probe.reset_mock()
        job = editing.export_video(dict(clips=sequence))
        self.assertEqual(self.probe.call_args_list, [
            call(path, "video", timing=True, local_only=True) for path in (self.library, self.output)])
        clips, dest, w, h, fit = self.render.call_args.args
        self.assertEqual([c["path"] for c in clips], [self.library, self.output, self.library])
        self.assertEqual((w, h, fit), (180, 320, "contain"))
        self.assertEqual(job["edit_recipe"]["clips"], sequence)
        self.assertEqual(job["seconds"], round(37 / 24, 3))
        self.assertEqual(job["postprocess"], dict(burn=True, srt="1\n00:00:01,000 --> 00:00:01,500\n台词\n"))
        self.assertEqual(dest.read_bytes(), b"edit")
        self.assertEqual(self.output.read_bytes(), b"original")

    def test_stale_file_and_edited_subtitles_require_new_selection(self):
        clip = self.clip()
        replacement = self.data_dir / "replacement.mp4"
        replacement.write_bytes(b"replaced")
        replacement.replace(self.output)
        with self.assertRaisesRegex(ValueError, "第 1 段.*变化"):
            editing.export_video(dict(clips=[clip]))
        current = self.clip()
        self.job["postprocess"]["srt"] = ""
        config.save_json(config.JOBS_PATH, [self.job])
        with self.assertRaisesRegex(ValueError, "第 2 段.*变化"):
            editing.export_video(dict(clips=[self.clip(), current]))
        self.render.assert_not_called()

    def test_change_during_render_discards_only_new_file(self):
        def replace_source(*args):
            self.publish(*args)
            self.library.write_bytes(b"new library video")

        self.render.side_effect = replace_source
        with self.assertRaisesRegex(ValueError, "变化"):
            editing.export_video(dict(clips=[self.clip(), self.clip("asset")]))
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.output])
        self.assertEqual(self.output.read_bytes(), b"original")
        self.assertEqual(self.library.read_bytes(), b"new library video")
        self.assertEqual(jobs.list_jobs(), [self.job])

    def test_failed_job_save_removes_export_and_preserves_original(self):
        with patch.object(jobs, "_record_job", side_effect=OSError("disk full")), self.assertRaises(OSError):
            editing.export_video(dict(clips=[self.clip()]))
        self.render.assert_called_once()
        self.assertEqual(list(config.OUTPUTS_DIR.iterdir()), [self.output])
        self.assertEqual(self.output.read_bytes(), b"original")
        self.assertEqual(jobs.list_jobs(), [self.job])

    def test_skip_invalid_srt_but_remember_already_burned_captions(self):
        self.job["postprocess"]["srt"] = "invalid"
        config.save_json(config.JOBS_PATH, [self.job])
        clips = [self.clip("asset"), self.clip()]
        with self.assertRaisesRegex(ValueError, "第 2 段.*关闭.*保留字幕"):
            editing.export_video(dict(clips=clips))
        self.render.assert_not_called()
        job = editing.export_video(dict(clips=clips, subtitles=False))
        self.assertEqual(job["postprocess"], {"srt": "", "burn": True})
        self.assertFalse(job["edit_recipe"]["subtitles"])

    def test_timeline_limits_are_inclusive(self):
        self.probe.return_value.update(duration=38.0)
        clip = self.clip("asset", end=900)
        for clips in ([clip] * 17, [clip] * 15 + [dict(clip, end=901)]):
            with self.assertRaises(ValueError):
                editing.export_video(dict(clips=clips))
        self.render.assert_not_called()
        job = editing.export_video(dict(clips=[clip] * 16, title="画" * 80))
        self.assertEqual(job["seconds"], 600)
        self.assertEqual(job["edit_title"], "画" * 80)

    def test_reject_invalid_probe_and_require_fixed_canvas_for_oversized_frames(self):
        valid = self.probe.return_value
        for change in (dict(duration=float("inf")), dict(duration=0), dict(rotation=45), dict(height=None)):
            self.probe.return_value = dict(valid, **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.clip()
        self.probe.side_effect = subprocess.CalledProcessError(1, "ffprobe")
        with self.assertRaises(ValueError):
            self.clip()
        self.probe.side_effect = None
        self.probe.return_value = dict(valid, width=8192)
        clip = self.clip()
        with self.assertRaises(ValueError):
            editing.export_video(dict(clips=[clip]))
        self.render.assert_not_called()
        job = editing.export_video(dict(clips=[clip], canvas="portrait", fit="cover"))
        self.assertEqual((job["width"], job["height"]), (720, 1280))

    def test_reject_invalid_options_and_clip_fields(self):
        for ref in (None, {}, dict(source="url", id="same"), dict(source="asset", id="same", path="a.mp4")):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                editing.prepare(ref)
        clip = self.clip()
        for change in (dict(project_id=3), dict(project_id="f" * 16), dict(title="行\n行"), dict(title="字" * 81),
                       dict(title=3), dict(output="a.mp4"), dict(canvas=[]), dict(fit="manual"), dict(subtitles=0)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                editing.export_video(dict(clips=[clip], **change))
        for item in (None, {}, dict(clip, start=-1), dict(clip, start=1.5), dict(clip, end=False),
                     dict(clip, id="unknown"), dict(clip, srt="injected"), dict(clip, muted="false")):
            with self.subTest(item=item), self.assertRaises(ValueError):
                editing.export_video(dict(clips=[item]))
        self.render.assert_not_called()
