"""Only approved frames from the selected take may leave the local reviewer."""
from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import unittest
from unittest.mock import patch

from PIL import Image

from h3_studio import action_review as review, config, rewriter
from tests.studio_test_case import StudioTestCase

REPORT = dict(verdict="mismatch", frames=[2, 4], evidence="球已落地，手仍空着。", fix="双手在胸前接住球并托稳。")


def synthetic(path, width, height, positions):
    return [Image.new("RGB", (16, 16), (i, 20, 30)) for i in positions]


class TestActionReview(StudioTestCase):
    def setUp(self):
        super().setUp()
        config.save_config({"rewriter": {"gemini": {"api_key": "fixture", "model": "vision"}}})
        self.job = dict(id="series", mode="ref", status="review", segmented=True, review_revision=3, segment_index=1,
                        action_notes="只有一个球", width=64, height=64, shot_states=["场外", "球在空中", "乙抱球"],
                        segments=[
                            dict(file="first.mp4", frames=24, prompt="不要发送上一段"),
                            dict(file="current.mp4", frames=24, prompt="乙接球", action_note="双手接球",
                                 versions=[dict(file="old.mp4", prompt="乙跳起接球", action_note="右手接球")]),
                        ], local_file="film.mp4", colab_url="https://worker.invalid")
        self.save()
        self.req = dict(status="review", revision=3, segment_index=1, file="current.mp4")
        for filename in ("first.mp4", "current.mp4", "old.mp4", "film.mp4"):
            (config.OUTPUTS_DIR / filename).write_bytes(b"fixture")

    def save(self):
        config.save_json(config.JOBS_PATH, [self.job])

    def consent(self, **changes):
        sample = review.preview(self.job["id"], self.req)
        return dict(self.req, consent=True, expected_provider="gemini", expected_model="vision",
                    preview_id=sample["preview_id"]) | changes

    def test_positions_always_include_the_requested_frame_even_near_the_edges(self):
        for length in (1, 2, 4, 24, 120, 360, 3600):
            whole = review._positions(length, None)
            self.assertEqual((len(whole), whole[0], whole[-1]), (min(length, 6), 0, length - 1))
            for center in range(length):
                selected = review._positions(length, center)
                self.assertEqual(selected, sorted(set(selected)))
                self.assertLessEqual(len(selected), 5)
                self.assertIn(center, selected)
                self.assertTrue(all(0 <= i < length and abs(i - center) <= 24 for i in selected))
        for bad in (-1, True, 2.5, 100):
            with self.assertRaises(ValueError):
                review._positions(100, bad)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_real_decode_crops_and_trims_selected_versions_and_never_sends_extension_source(self):
        for name, color in (("current.mp4", "red"), ("old.mp4", "lime")):
            source = f"color={color}:s=96x64:r=24:d=2,drawbox=color=blue:t=fill:enable='gte(n,24)'"
            subprocess.run(["ffmpeg", "-y", "-nostdin", "-v", "error", "-f", "lavfi", "-i", source,
                            "-c:v", "libx264", "-threads", "1", str(config.OUTPUTS_DIR / name)],
                           check=True, timeout=10)

        def channel(frame):
            with Image.open(io.BytesIO(base64.b64decode(frame["jpeg"]))) as im:
                self.assertEqual((im.size, im.format), ((64, 64), "JPEG"))
                pixel = im.getpixel((32, 32))
                return pixel.index(max(pixel))

        with patch.object(rewriter, "_http_json") as send:
            current = review.preview("series", self.req)
            self.assertEqual([frame["frame"] for frame in current["frames"]], [0, 5, 9, 14, 18, 23])
            self.assertEqual([channel(f) for f in current["frames"]], [0] * 6)
            old = review.preview("series", dict(self.req, file="old.mp4", center_frame=4))
            self.assertEqual([channel(f) for f in old["frames"]], [1] * 5)
            self.assertEqual(old["context"], dict(prompt="乙跳起接球", action_note="右手接球", action_notes="只有一个球",
                                                  start_state="球在空中", end_state="乙抱球"))
            self.assertNotEqual(current["preview_id"], old["preview_id"])
            self.job = dict(id="single", mode="ref", status="done", extend={"source_id": "private"},
                            local_file="film.mp4", clip_file="current.mp4", prompt="story", final_prompt="effective",
                            width=64, height=64)
            self.save()
            req = dict(revision=0, status="done", file="current.mp4")
            short = review.preview("single", req)
            self.assertEqual(short["count"], 48)
            self.assertEqual(channel(short["frames"][-1]), 2)
            self.assertEqual(short["context"], {"prompt": "effective"})
            with self.assertRaises(ValueError):
                review.preview("single", dict(req, file="film.mp4"))
            send.assert_not_called()

    def test_wrong_phase_non_h3_file_path_or_segment_never_decodes(self):
        (config.OUTPUTS_DIR / "link.mp4").symlink_to(config.OUTPUTS_DIR / "current.mp4")
        for name in ("link.mp4", "../current.mp4"):
            self.job["segments"][1]["versions"].append(dict(file=name, prompt="no"))
        self.save()
        with patch.object(review, "_decode") as decode:
            for change in (dict(file="link.mp4"), dict(file="../current.mp4"), dict(file="film.mp4"),
                           dict(file="first.mp4", segment_index=0), dict(file="first.mp4"), dict(status="done"),
                           dict(segment_index=True), dict(segment_index=-1), dict(revision=2), dict(revision=3.0)):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    review.preview("series", self.req | change)
            for mode, status in (("ref", "preparing"), ("edit", "done"), ("image", "done"), ("training", "review")):
                self.job.update(mode=mode, status=status)
                self.save()
                with self.assertRaises(ValueError):
                    review.preview("series", dict(self.req, status=status))
            decode.assert_not_called()

    @patch.object(review, "_decode", synthetic)
    def test_exact_frames_and_one_shot_only_via_selected_vision_route(self):
        url = "https://vision.invalid/v1"
        config.save_config({"rewriter": {"vision_provider": "openai", "vision_model": "vision-test",
                                         "openai": {"api_key": "mock-secret", "base_url": url, "model": "text"}}})
        self.job.update(status="done")
        self.save()
        before = config.JOBS_PATH.read_bytes()
        self.req.update(status="done", file="old.mp4", center_frame=6)
        preview = review.preview("series", self.req)
        req = self.consent(expected_provider="openai", expected_url=url, expected_model="vision-test",
                           prompt="client-side replacement", frames=[{"jpeg": "untrusted"}])
        answer = {"choices": [{"message": {"content": json.dumps(REPORT)}, "finish_reason": "stop"}]}
        with patch.object(rewriter, "_http_json", return_value=answer) as send:
            for bad in (dict(expected_url="https://other.invalid"), dict(expected_model="text"),
                        dict(expected_provider="gemini")):
                with self.assertRaises(ValueError):
                    review.check("series", req | bad)
            send.assert_not_called()
            self.assertEqual(review.check("series", req), REPORT)
            send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["retries"], 0)
        address, payload = send.call_args.args[:2]
        self.assertEqual(address, url + "/chat/completions")
        self.assertEqual(payload["model"], "vision-test")
        items = payload["messages"][1]["content"]
        self.assertEqual([part["image_url"]["url"].split(",")[1] for part in items[1:]],
                         [sample["jpeg"] for sample in preview["frames"]])
        data = json.loads(items[0]["text"])
        self.assertEqual(data["sample_times"], [sample["seconds"] for sample in preview["frames"]])
        self.assertEqual(data["plan"], preview["context"])
        for private in ("不要发送上一段", "双手接球", "worker.invalid", "mock-secret", "client-side replacement"):
            self.assertNotIn(private, str(payload))
        self.assertEqual(config.JOBS_PATH.read_bytes(), before)

    @patch.object(review, "_decode", synthetic)
    def test_inspection_requires_exact_consent_and_previously_seen_images_and_plan(self):
        req = self.consent()
        before = config.JOBS_PATH.read_bytes()
        with patch.object(rewriter, "_http_json") as send:
            for change in (dict(consent=False), dict(consent=1), dict(expected_model=""), dict(preview_id=""),
                           dict(preview_id="0" * 64), dict(file="old.mp4"), dict(center_frame=5), dict(revision=4)):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    review.check("series", req | change)
            self.assertEqual(config.JOBS_PATH.read_bytes(), before)
            self.job["action_notes"] = "内容已改变"
            self.save()
            with self.assertRaisesRegex(ValueError, "改变"):
                review.check("series", req)
            req = self.consent()
            (config.OUTPUTS_DIR / "current.mp4").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "改变"):
                review.check("series", req)
            send.assert_not_called()

    def test_decode_races_and_late_results_do_not_apply_to_a_new_plan(self):
        with patch.object(review, "_decode", synthetic):
            req = self.consent()

        def update_key(*args):
            config.save_config({"rewriter": {"gemini": {"api_key": "replaced"}}})
            return synthetic(*args)

        def advance(*args, **kwargs):
            self.job["review_revision"] += 1
            self.save()
            return json.dumps(REPORT)

        with patch.object(rewriter, "_call_gemini", side_effect=advance) as call:
            with patch.object(review, "_decode", update_key), self.assertRaisesRegex(ValueError, "服务已改变"):
                review.check("series", req)
            call.assert_not_called()
            with patch.object(review, "_decode", synthetic), self.assertRaisesRegex(ValueError, "已改变"):
                review.check("series", req)
            call.assert_called_once()

    @patch.object(review, "_decode", synthetic)
    def test_service_failure_is_redacted_and_not_retried(self):
        req = self.consent()
        for error in (RuntimeError("provider echoed a private key"), {"candidates": [None]},
                      {"candidates": [{"content": {"parts": [{"text": "not JSON"}]}}]}):
            with patch.object(rewriter, "_http_json", side_effect=[error]) as send:
                with self.assertRaises(ValueError) as caught:
                    review.check("series", req)
                self.assertNotIn("private", str(caught.exception))
                send.assert_called_once()
                self.assertEqual(send.call_args.kwargs["retries"], 0)
                self.assertEqual(len(send.call_args.args[1]["contents"][0]["parts"]), 7)

    def test_invalid_or_invented_observations_never_become_retake_advice(self):
        for change in (dict(frames=[0]), dict(frames=[1, 7]), dict(frames=[True]), dict(frames=[2, 2]),
                       dict(frames=[]), dict(verdict="ok"), dict(verdict="no_conflict", fix="", frames=[1]),
                       dict(verdict="uncertain"), dict(evidence=""), dict(fix=""), dict(fix="@图片1"),
                       dict(fix="<d>hello</d>"), dict(fix=123), dict(debug="no"), dict(fix="x" * 181)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                review._parse(json.dumps(REPORT | change), 6)
        for verdict, frames in (("uncertain", []), ("no_conflict", [1, 2])):
            valid = dict(verdict=verdict, frames=frames, evidence="画面中未见球。", fix="")
            self.assertEqual(review._parse(json.dumps(valid), 6), valid)
