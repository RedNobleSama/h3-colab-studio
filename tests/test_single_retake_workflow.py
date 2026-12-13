"""Reusable footage, motion context and optional ending guide for a single-shot fork."""
import copy
import shutil
import subprocess
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from h3_studio import config, media, sequence, workflows
from tests.studio_test_case import StudioTestCase


class TestSingleRetakeWorkflow(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.client = Mock()
        self.client.upload_file.side_effect = lambda url, path, remote_name, **kw: remote_name
        self.assets = {}
        parts = []
        for i in range(3):
            filename = f"shot{i}.mp4"
            (config.OUTPUTS_DIR / filename).write_bytes(b"shot")
            parts.append(dict(file=filename, frames=240, seconds=10, seed=i, prompt=f"shot {i}",
                              director_applied=True, original_prompt=f"draft {i}", prompt_id=f"pid{i}"))
        self.job = dict(id="original", segmented=True, status="done", segment_index=2, segments=parts,
                        width=64, height=64, colab_url="https://worker.invalid", mode="text", task="T2VA",
                        settings=config.load_config(), fast=True, intensity="off", references=[],
                        seed=0, seconds=30, review_revision=7, local_file="old.mp4", auto_direct=True)

    def fork(self, index=1, **options):
        return sequence.retake(self.job, index, dict(retake_only=True, seed=77, **options), self.assets)

    def test_keeps_all_other_shots_and_original_take_through_repeated_retake(self):
        old = dict(file="older.mp4", prompt="earlier", seed=88)
        self.job["segments"][1]["versions"] = [old]
        parent = copy.deepcopy(self.job)
        branch = self.fork(prompt="changed", match_next=True)
        self.assertEqual(self.job, parent)
        self.assertEqual((branch["retake_only"], branch["match_next"], branch["review"]), (True, True, True))
        self.assertEqual((branch["segment_index"], branch["retake_from"], branch["review_revision"]), (1, 1, 0))
        self.assertNotIn("local_file", branch)
        self.assertNotIn("auto_direct", branch)
        for i in (0, 2):
            self.assertEqual(branch["segments"][i], parent["segments"][i])
        shot = branch["segments"][1]
        self.assertNotIn("file", shot)
        self.assertNotIn("prompt_id", shot)
        self.assertEqual((shot["prompt"], shot["seed"]), ("changed", 77))
        self.assertEqual(shot["versions"][0], old)
        self.assertEqual(branch["original_take_file"], "shot1.mp4")
        self.assertEqual(sequence.segment_files(branch), sequence.segment_files(parent))
        shot.update(file="new.mp4", prompt_id="pid4")
        again = sequence.retake(dict(branch, status="review"), 1, {"seed": 78}, self.assets)
        self.assertTrue(again["match_next"])
        self.assertNotEqual(again["segments"][1]["take_id"], shot["take_id"])
        original = sequence.select_take(again["segments"][1], again["original_take_file"])
        self.assertEqual(original["original_prompt"], "draft 1")
        self.assertEqual([v["file"] for v in original["versions"]], ["older.mp4", "new.mp4"])

        # A subsequent full fork must not require the old suffix or reuse an earlier upload choice.
        (config.OUTPUTS_DIR / "shot2.mp4").unlink()
        rerun = sequence.retake(dict(branch, status="done"), 1, {}, self.assets)
        for flag in ("retake_only", "match_next", "original_take_file"):
            self.assertNotIn(flag, rerun)
        self.assertNotIn("file", rerun["segments"][2])
        self.assertEqual(rerun["segments"][2]["prompt"], "draft 2")

    def test_rejects_missing_empty_linked_and_invalid_segments_before_upload(self):
        for i in range(3):
            path = config.OUTPUTS_DIR / self.job["segments"][i]["file"]
            path.unlink()
            with self.subTest(i=i), self.assertRaisesRegex(ValueError, f"第 {i + 1} 段"):
                self.fork()
            path.touch()
            with self.assertRaises(ValueError):
                self.fork()
            path.unlink()
            path.symlink_to(self.data_dir / "outside.mp4")
            (self.data_dir / "outside.mp4").write_bytes(b"other")
            with self.assertRaises(ValueError):
                self.fork()
            path.unlink()
            path.write_bytes(b"shot")
        with self.assertRaisesRegex(ValueError, "首帧"):
            self.fork(2, match_next=True)
        branch = self.fork()
        branch["segments"][2]["frames"] = -1
        with self.assertRaisesRegex(ValueError, "帧数"):
            sequence.build_workflow(branch, self.assets, self.client)
        self.client.upload_file.assert_not_called()

    @patch.object(media, "validate_video_output")
    @patch.object(media, "extract_segment_start")
    def test_guide_upload_requires_opt_in_and_retained_footage_must_decode(self, extract, validate):
        branch = self.fork(0)
        graph, *_ = sequence.build_workflow(branch, self.assets, self.client)
        self.assertNotIn("end_guide", graph)
        self.assertNotIn("ending image", graph[workflows.N_COND]["inputs"]["prompt"])
        self.client.upload_file.assert_not_called()
        self.assertEqual([c.args[0].name for c in validate.call_args_list], ["shot1.mp4", "shot2.mp4"])
        validate.side_effect = [240, media.InvalidVideoOutput("bad clip")]
        with self.assertRaisesRegex(ValueError, "第 3 段"):
            sequence.build_workflow(self.fork(0, match_next=True), self.assets, self.client)
        extract.assert_not_called()
        self.client.upload_file.assert_not_called()

    @patch.object(media, "validate_video_output")
    @patch.object(media, "make_segment_tail")
    @patch.object(media, "extract_last_frame")
    @patch.object(media, "extract_segment_start")
    def test_endpoint_guide_respects_keyframes_and_extension(self, extract, last, tail, validate):
        for key in ("opening", "ending"):
            name = key + ".png"
            self.assets[key] = dict(id=key, kind="image", file=name, remote_name=name)
            Image.new("RGB", (64, 64)).save(config.LIBRARY_DIR / name)
        self.job.update(mode="frames", task="FL2VA", first_id="opening", last_id="ending",
                        references=[dict(id=k, use_audio=True) for k in self.assets])
        graph, *_ = sequence.build_workflow(self.fork(0, match_next=True), self.assets, self.client)
        self.assertEqual(graph["kf0"]["inputs"]["image"], "opening.png")
        self.assertEqual(extract.call_args.args[0].name, "shot1.mp4")
        self.assertTrue(graph["end_image"]["inputs"]["image"].endswith("_next.png"))
        self.assertEqual(graph["end_guide"]["inputs"]["frame_idx"], 239)
        tail.assert_not_called()
        graph, *_ = sequence.build_workflow(self.fork(2), self.assets, self.client)
        self.assertEqual(graph["end_image"]["inputs"]["image"], "ending.png")
        self.assertEqual(graph["end_guide"]["inputs"]["positive"], ["mc", 0])
        extract.assert_called_once()

        self.job.pop("first_id")
        self.job.pop("last_id")
        self.job.update(mode="ref", task="Ref2VA", extend={"source_id": "base", "frames": 24}, references=[])
        self.assets["base"] = dict(file="base.mp4", kind="video")
        (config.LIBRARY_DIR / "base.mp4").write_bytes(b"base")
        graph, *_ = sequence.build_workflow(self.fork(0, match_next=True), self.assets, self.client)
        self.assertEqual(tail.call_args.args[0].name, "base.mp4")
        self.assertEqual(graph["end_guide"]["inputs"]["positive"], ["mc", 0])
        self.assertIn("<Picture 1> is the last frame", graph[workflows.N_COND]["inputs"]["prompt"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg and ffprobe")
    def test_real_first_frame_uses_assembly_crop_and_last_visible_target_frame(self):
        # Only the first frame of the following clip has a red center. Its sides
        # and the rest of the clip are blue and should never appear in the guide.
        path = config.OUTPUTS_DIR / "shot2.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=blue:s=128x64:r=24:d=10,drawbox=x=32:w=64:h=64:c=red:t=fill:enable='eq(n,0)'",
                        "-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True, timeout=10)
        shutil.copyfile(path, config.OUTPUTS_DIR / "shot0.mp4")
        uploads = {}

        def upload(url, src, *, remote_name, force):
            self.assertTrue(force)
            uploads[remote_name] = shutil.copyfile(src, self.data_dir / remote_name)
            return remote_name

        self.client.upload_file.side_effect = upload
        branch = self.fork(prompt="enter\n\noverall_soundscape: bell", match_next=True)
        graph, *_ = sequence.build_workflow(branch, self.assets, self.client)
        self.assertEqual(len(uploads), 3)
        for slot, channel in (("ri0", 2), ("end_image", 0)):
            with Image.open(uploads[graph[slot]["inputs"]["image"]]) as frame:
                self.assertEqual(frame.size, (64, 64))
                self.assertGreater(frame.convert("RGB").getextrema()[channel][0], 200)
        guide = graph["end_guide"]["inputs"]
        self.assertEqual(guide["positive"], ["mc", 0])
        self.assertEqual(guide["frame_idx"], 239 + int(branch["settings"]["extend"]["context_length"]))
        self.assertEqual(graph[workflows.N_SAMPLER]["inputs"]["positive"], ["end_guide", 0])
        prompt = graph[workflows.N_COND]["inputs"]["prompt"]
        self.assertLess(prompt.index("ending image"), prompt.index("overall_soundscape:"))
        self.assertNotIn("<Picture 2>", prompt)
        self.assertEqual(list(config.TMP_DIR.iterdir()), [])
