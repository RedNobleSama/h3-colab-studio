"""Machine-independent timeline metadata and rebinding to staged local videos."""
from copy import deepcopy
import json
import shutil
import subprocess
import unittest
from unittest.mock import patch

from h3_studio import config, edit_drafts, editing, jobs, media, portable_edit
from tests.studio_test_case import StudioTestCase


class TestPortableEdit(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.ids = ["unrelated", "private_job"]
        shot = dict(source="job", id="private_job", stamp="1" * 64, start=6, end=24, muted=True)
        asset = dict(shot, source="asset", id="2", stamp="2" * 64, start=0, end=6, muted=False)
        self.draft = dict(title="清晨", canvas="portrait", fit="contain", subtitles=True,
                          clips=[shot, asset, dict(shot, start=1, muted=False), dict(asset, id="first"), asset])
        self.assets = {
            "2": dict(id="new", kind="video", file="staged.mp4"),
            "first": dict(id="reused", kind="video", file="reused.mp4"),
        }
        self.videos = [
            dict(id="not_used"),
            dict(id="restored", status="done", mode="restored", local_file="staged.mp4",
                 postprocess={"srt": "SUBTITLE", "burn": False}),
        ]
        self.edit = portable_edit.pack(self.draft, self.ids)

    def test_ordered_references_preserve_repeated_cuts_without_host_identifiers(self):
        self.assertEqual([c["ref"] for c in self.edit["clips"]], [2, "2", 2, "first", "2"])
        self.assertEqual([c["source"] for c in self.edit["clips"]], ["video", "asset", "video", "asset", "asset"])
        self.assertEqual(portable_edit.validate(self.edit, self.assets, 2), ["2", "first"])
        self.assertEqual(self.draft["clips"][0]["id"], "private_job")
        for private in ("private_job", "unrelated", "stamp", "1" * 64, "2" * 64):
            self.assertNotIn(private, json.dumps(self.edit))
        # Timeline drafts can be longer than the export budget while being edited.
        long = dict(self.edit, title="", clips=[dict(self.edit["clips"][0], end=24 * 900)])
        self.assertEqual(portable_edit.validate(long, {}, 2), [])

    def test_pack_rejects_omitted_sources_duplicate_jobs_and_unexpected_fields(self):
        for ids in ([], ["unrelated"], self.ids * 2, [False], ["../file"], None):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                portable_edit.pack(self.draft, ids)
        for change in (dict(clips=[]), dict(url="secret"),
                       dict(clips=[dict(self.draft["clips"][1], id="__proto__")])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                portable_edit.pack(dict(self.draft, **change), self.ids)

    def test_reject_invalid_schema_and_references_before_probe(self):
        item = self.edit["clips"][0]
        invalid = [None, {}, dict(self.edit, title="one\ntwo"), dict(self.edit, canvas=[]), dict(self.edit, fit=""),
                   dict(self.edit, subtitles=1), dict(self.edit, clips=[item] * 17), dict(self.edit, clips=[]),
                   dict(self.edit, clips=[None]), dict(self.edit, clips=[{}]), dict(self.edit, url="private")]
        for change in (dict(source="job"), dict(source="asset"), dict(ref=False), dict(ref=0), dict(ref=3),
                       dict(ref=2.0), dict(ref="2"), dict(start=-1), dict(start=True), dict(start=24), dict(end=2**53),
                       dict(muted=1), dict(stamp="0" * 64), dict(path="private"), dict(source="asset", ref="missing"),
                       dict(source="asset", ref=["2"]), dict(source="asset", ref="../2")):
            invalid.append(dict(self.edit, clips=[item, dict(item, **change)]))
        with patch.object(media, "probe_media") as probe:
            for bad in invalid:
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    portable_edit.unpack(bad, self.assets, self.videos)
            with self.assertRaises(ValueError):
                portable_edit.validate(self.edit, {**self.assets, "2": {"kind": "image"}}, len(self.videos))
            probe.assert_not_called()

    def _files(self):
        return [config.LIBRARY_DIR / a["file"] for a in self.assets.values()] + [
            config.OUTPUTS_DIR / self.videos[1]["local_file"]]

    def test_unpublished_records_use_local_ids_and_fresh_stamps_without_registry_reads(self):
        for path in self._files():
            path.write_bytes(b"clip")
        initial = deepcopy(self.edit)
        info = dict(width=32, height=16, duration=1, has_audio=True, rotation=90)
        with patch.object(media, "probe_media", return_value=info) as probe, \
                patch.object(jobs, "_get_job", side_effect=AssertionError), \
                patch.object(jobs, "get_asset", side_effect=AssertionError):
            draft = portable_edit.unpack(self.edit, self.assets, self.videos)
        self.assertEqual(self.edit, initial)
        edit_drafts._validate(draft)
        self.assertEqual(probe.call_count, 3)
        for call in probe.call_args_list:
            self.assertEqual(call.kwargs, dict(timing=True, local_only=True))
        for clip, ref in zip(draft["clips"], self.edit["clips"], strict=True):
            record = self.assets[ref["ref"]] if ref["source"] == "asset" else self.videos[ref["ref"] - 1]
            self.assertEqual(clip["id"], record["id"])
            self.assertEqual(clip["stamp"], editing._describe(clip["source"], record)["stamp"])
            for key in ("start", "end", "muted"):
                self.assertEqual(clip[key], ref[key])
        self.assertEqual(draft["clips"][0]["source"], "job")
        self.assertNotEqual(draft["clips"][0]["stamp"], draft["clips"][1]["stamp"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_actual_frame_limit_excludes_audio_tail_and_checks_every_reused_range(self):
        path, *others = self._files()
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=red:s=32x32:r=24:d=1",
                        "-f", "lavfi", "-i", "sine=d=2", "-c:v", "libx264", "-threads", "1", "-c:a", "aac", path],
                       timeout=15, check=True)
        for dest in others:
            shutil.copyfile(path, dest)
        portable_edit.check_ranges(self.edit, self.assets, self.videos)
        self.edit["clips"][2]["end"] = 25
        for action in (portable_edit.unpack, portable_edit.check_ranges):
            with self.assertRaisesRegex(ValueError, "第 3 段"):
                action(self.edit, self.assets, self.videos)

    def test_only_current_managed_videos_can_be_bound(self):
        for path in self._files():
            path.write_bytes(b"clip")
        with patch.object(media, "probe_media") as probe:
            for change in (dict(id="../secret"), dict(status="queued"), dict(local_file="../file.mp4"),
                           dict(local_file="missing.mp4"), dict(mode="image")):
                videos = [self.videos[0], dict(self.videos[1], **change)]
                with self.subTest(change=change), self.assertRaises(ValueError):
                    portable_edit.unpack(self.edit, self.assets, videos)
            probe.assert_not_called()
