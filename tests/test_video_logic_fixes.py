"""Tests for H3 video prompt placement, LoRA hygiene, seam loudness matching, T2VA anchor, and first-segment review."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from colab import ai_enhance
from h3_studio import config, direction, drafts, enhance_graph, jobs, media, rewriter, sequence, storyboard, workflows


class TestVideoLogicFixes(unittest.TestCase):
    def test_plan_frames_aligned_minimizes_h3_grid_waste_across_durations(self):
        def waste(frames_list, ctx=22):
            out = []
            for i, f in enumerate(frames_list):
                n = f + (ctx if i > 0 else 0)
                g = max(5, n) + (5 - (max(5, n) % 17)) % 17
                out.append(g - n)
            return out

        for sec in (20, 30, 40, 45, 60, 90, 120, 150):
            orig = storyboard.plan_frames(sec)
            aligned = storyboard.plan_frames_aligned(sec, context_length=22)
            self.assertEqual(sum(aligned), round(sec * config.FPS))
            self.assertEqual(len(aligned), len(orig))
            self.assertTrue(all(1 <= f <= 14 * config.FPS for f in aligned))
            self.assertLessEqual(max(waste(aligned)), max(waste(orig)))
        self.assertEqual(storyboard.plan_frames_aligned(20, context_length=22), [242, 238])
        self.assertLessEqual(max(waste(storyboard.plan_frames_aligned(30, context_length=22))), 6)
        self.assertLessEqual(max(waste(storyboard.plan_frames_aligned(90, context_length=22))), 1)

    def test_tail_image_ref_false_skips_redundant_ref_image_when_portrait_exists(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_dir, lib_dir, tmp_dir = root / "outputs", root / "library", root / "tmp"
            out_dir.mkdir()
            lib_dir.mkdir()
            tmp_dir.mkdir()
            (out_dir / "s_01.mp4").write_bytes(b"clip1")
            (lib_dir / "hero.png").write_bytes(b"png")
            cfg = config.load_config()
            assets = {"a1": {"id": "a1", "kind": "image", "file": "hero.png", "remote_name": "hero.png"}}
            job = {
                "id": "series_notail",
                "colab_url": "https://example.trycloudflare.com",
                "mode": "ref",
                "task": "Ref2VA",
                "engine": "enhanced",
                "width": 960,
                "height": 544,
                "fast": True,
                "intensity": "off",
                "stylized_lora": False,
                "tail_image_ref": False,
                "references": [{"id": "a1", "use_audio": True}],
                "settings": {k: cfg[k] for k in ("steps", "loras", "extend", "intensity_multipliers")},
                "segmented": True,
                "segment_index": 1,
                "segments": [
                    {"frames": 240, "seconds": 10.0, "prompt": "p1", "seed": 1, "file": "s_01.mp4"},
                    {"frames": 240, "seconds": 10.0, "prompt": "p2", "seed": 2},
                ],
            }
            remote = Mock()
            remote.upload_file.side_effect = lambda url, path, remote_name, **kw: remote_name
            with patch.object(config, "OUTPUTS_DIR", out_dir), \
                    patch.object(config, "LIBRARY_DIR", lib_dir), \
                    patch.object(config, "TMP_DIR", tmp_dir), \
                    patch.object(media, "make_segment_tail"), \
                    patch.object(media, "extract_last_frame"):
                wf, *_ = sequence.build_workflow(job, assets, remote)
            cond_in = wf[workflows.N_COND]["inputs"]
            self.assertIn("ref_images.ref_image_0", cond_in)
            self.assertNotIn("ref_images.ref_image_1", cond_in)
            self.assertIn("mc", wf)
            self.assertNotIn("400", wf)
    def test_validate_directed_allows_subject_count_edits_but_blocks_media_reordering(self):
        draft = (
            "summary:\n<Subject 1> from <Picture 1> enters <Picture 2>.\n"
            "detailed_description:\n<Subject 1> walks, <Subject 1> turns.\n"
            "<d>[Chinese] 你好。</d>"
        )
        # Mentioning <Subject 1> one fewer time during natural bridging should succeed.
        edited = (
            "summary:\n<Subject 1> from <Picture 1> continues toward <Picture 2>.\n"
            "detailed_description:\nShe keeps walking and turns smoothly.\n"
            "<d>[Chinese] 你好。</d>"
        )
        self.assertEqual(direction.validate_directed(edited, draft), edited)
        # Reordering <Picture 1> and <Picture 2> must still fail.
        swapped = edited.replace("<Picture 1>", "<TMP>").replace("<Picture 2>", "<Picture 1>").replace("<TMP>", "<Picture 2>")
        with self.assertRaisesRegex(ValueError, "引用顺序"):
            direction.validate_directed(swapped, draft)

    def test_shift_continuation_timestamps_offsets_visual_beats_only(self):
        prompt = (
            "detailed_description:\n"
            "0.0-12.0s: Riding forward. At 1.5s he grabs the pole. At 00:05.000 he raises it, "
            'saying <d>[English] At 2.0s hold!</d>.\n\n'
            "overall_soundscape:\nAt 1.0s wind blows."
        )
        shifted = rewriter.shift_continuation_timestamps(prompt, 22 / 24)
        self.assertIn("0.9-12.9s:", shifted)
        self.assertIn("At 2.4s he grabs the pole.", shifted)
        self.assertIn("At 00:05.917 he raises it", shifted)
        self.assertIn("<d>[English] At 2.0s hold!</d>", shifted)
        self.assertIn("overall_soundscape:\nAt 1.0s wind blows.", shifted)

    def test_continuation_prompt_inserts_before_soundscape_not_inside_music(self):
        structured = (
            "subject_definitions:\n<Subject 1> rider.\n\n"
            "detailed_description:\n0.0-10.0s: He rides forward.\n\n"
            "overall_soundscape:\nClear voices.\n\n"
            "non_diegetic_music:\nN/A"
        )
        out = rewriter.continuation_prompt(structured, 2)
        self.assertIn("<Picture 2> is the last frame", out)
        self.assertLess(out.index("<Picture 2> is the last frame"), out.index("overall_soundscape:"))
        self.assertTrue(out.rstrip().endswith("non_diegetic_music:\nN/A"))

    def test_enhanced_workflow_bypasses_mystic_by_default_and_scopes_ref2va_lora(self):
        cfg = config.load_config()
        wf_ref, *_ = workflows.build_enhanced_video_workflow(
            cfg, "prompt", "Ref2VA", {"image": [{"remote_name": "a.png"}], "video": [], "audio": []},
            seconds=10, size=(960, 544), intensity="off", seed=1,
        )
        self.assertNotIn("400", wf_ref)
        self.assertIn("53", wf_ref)
        self.assertFalse(wf_ref["332"]["inputs"]["verbose"])

        wf_stylized, *_ = workflows.build_enhanced_video_workflow(
            cfg, "prompt", "Ref2VA", {"image": [{"remote_name": "a.png"}], "video": [], "audio": []},
            seconds=10, size=(960, 544), intensity="off", seed=1, stylized_lora=True,
        )
        self.assertIn("400", wf_stylized)

        wf_t2v, *_ = workflows.build_enhanced_video_workflow(
            cfg, "prompt", "T2VA", {"image": [], "video": [], "audio": []},
            seconds=10, size=(960, 544), intensity="high", seed=1,
        )
        self.assertNotIn("53", wf_t2v)
        self.assertNotIn("400", wf_t2v)
        self.assertLessEqual(wf_t2v["343"]["inputs"]["strength_model"], 1.3)

    def test_t2va_third_segment_attaches_opening_anchor_frame(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out_dir = root / "outputs"
            tmp_dir = root / "tmp"
            out_dir.mkdir()
            tmp_dir.mkdir()
            (out_dir / "s_01.mp4").write_bytes(b"clip1")
            (out_dir / "s_02.mp4").write_bytes(b"clip2")
            cfg = config.load_config()
            job = {
                "id": "series_anchor",
                "colab_url": "https://example.trycloudflare.com",
                "mode": "text",
                "task": "T2VA",
                "engine": "enhanced",
                "width": 960,
                "height": 544,
                "fast": True,
                "intensity": "off",
                "references": [],
                "settings": {k: cfg[k] for k in ("steps", "loras", "extend", "intensity_multipliers")},
                "segmented": True,
                "segment_index": 2,
                "segments": [
                    {"frames": 240, "seconds": 10.0, "prompt": "p1", "seed": 1, "file": "s_01.mp4"},
                    {"frames": 240, "seconds": 10.0, "prompt": "p2", "seed": 2, "file": "s_02.mp4"},
                    {"frames": 240, "seconds": 10.0, "prompt": "p3\n\noverall_soundscape:\nquiet", "seed": 3},
                ],
            }
            remote = Mock()
            remote.upload_file.side_effect = lambda url, path, remote_name, **kw: remote_name

            def fake_extract(src, dst):
                Path(dst).write_bytes(b"png")
                return Path(dst)

            with patch.object(config, "OUTPUTS_DIR", out_dir), \
                    patch.object(config, "TMP_DIR", tmp_dir), \
                    patch.object(media, "make_segment_tail"), \
                    patch.object(media, "extract_last_frame", side_effect=fake_extract):
                wf, *_ = sequence.build_workflow(job, {}, remote)

            cond_in = wf[workflows.N_COND]["inputs"]
            self.assertIn("ref_images.ref_image_0", cond_in)
            self.assertIn("ref_images.ref_image_1", cond_in)
            self.assertEqual(wf["ri1"]["inputs"]["image"], "h3s_series_anchor_anchor.png")
            self.assertIn("anchored to <Picture 2>", cond_in["prompt"])
            self.assertLess(cond_in["prompt"].index("<Picture 1> is the last frame"), cond_in["prompt"].index("overall_soundscape:"))

    def test_first_segment_review_pauses_only_after_segment_one(self):
        parts = [
            {"frames": 240, "seconds": 10.0, "prompt": "p1", "file": "a_01.mp4"},
            {"frames": 240, "seconds": 10.0, "prompt": "p2", "file": "a_02.mp4"},
            {"frames": 240, "seconds": 10.0, "prompt": "p3"},
        ]
        job0 = {"segment_index": 0, "review_first": True, "review": False}
        res0 = jobs._after_clip(job0, parts)
        self.assertEqual(res0["status"], "review")
        self.assertEqual(res0["review_reason"], "first_segment")

        job1 = {"segment_index": 1, "review_first": True, "review": False}
        res1 = jobs._after_clip(job1, parts)
        self.assertEqual(res1["status"], "preparing")
        self.assertEqual(res1["segment_index"], 2)

    def test_join_segments_balances_loudness_and_keeps_exact_frame_count(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p1, p2, out = root / "p1.mp4", root / "p2.mp4", root / "joined.mp4"
            for path, vol in ((p1, "0.05"), (p2, "0.60")):
                subprocess.run([
                    media.ffmpeg_exe(), "-nostdin", "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=24:d=1",
                    "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration=1",
                    "-af", f"volume={vol}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path),
                ], check=True)
            joined = media.join_segments([p1, p2], [24, 24], out, 320, 240)
            self.assertEqual(joined, out)
            info = media.probe_media(out, "video", local_only=True)
            self.assertEqual(info["width"], 320)
            self.assertTrue(info["has_audio"])
            nb = subprocess.check_output([
                media.ffprobe_exe(), "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=nb_frames", "-of", "default=nw=1:nk=1", str(out),
            ], text=True).strip()
            self.assertEqual(nb, "48")

    def test_native_1080p_enables_highres_tiling_and_enhance_supports_2k_4k(self):
        cfg = config.load_config()
        w1080, h1080 = workflows.video_dims("16:9", "1080p")
        self.assertEqual((w1080, h1080), (1920, 1088))
        wf_1080, *_ = workflows.build_enhanced_video_workflow(
            cfg, "prompt", "T2VA", {"image": [], "video": [], "audio": []},
            seconds=6, size=(w1080, h1080), seed=1,
        )
        self.assertTrue(wf_1080[workflows.N_SAMPLER]["inputs"]["highres_tiling"])

        wf_720, *_ = workflows.build_enhanced_video_workflow(
            cfg, "prompt", "T2VA", {"image": [], "video": [], "audio": []},
            seconds=6, size=workflows.video_dims("16:9", "720p"), seed=1,
        )
        self.assertFalse(wf_720[workflows.N_SAMPLER]["inputs"]["highres_tiling"])

        for res in (720, 1080, 1440, 2160):
            g = enhance_graph.build_workflow("clip.mp4", seedvr2=True, rife=False, latentsync=False, resolution=res)
            self.assertEqual(g["enhance"]["inputs"]["resolution"], res)

        # Verify 2160p (4K) runs two-stage (SeedVR2 1080p -> 2160p upscale) and 1440p falls back on OOM.
        calls = []
        with patch.object(ai_enhance, "_seedvr2_pass", side_effect=lambda imgs, r, *a, **kw: (calls.append((r, kw.get("tiled"))), imgs)[1]), \
                patch.object(ai_enhance, "_upscale_sharpen", side_effect=lambda imgs, r: (calls.append(("up", r)), imgs)[1]):
            ai_enhance._restore("img", 2160, None, None)
        self.assertEqual(calls, [(1080, False), ("up", 2160)])

        calls.clear()
        def oom_then_ok(imgs, r, *a, **kw):
            calls.append((r, kw.get("tiled")))
            if r == 1440:
                raise RuntimeError("CUDA out of memory")
            return imgs

        fake_torch = Mock()
        fake_torch.cuda.is_available.return_value = False
        with patch.dict("sys.modules", {"torch": fake_torch}), \
                patch.object(ai_enhance, "_seedvr2_pass", side_effect=oom_then_ok), \
                patch.object(ai_enhance, "_upscale_sharpen", side_effect=lambda imgs, r: (calls.append(("up", r)), imgs)[1]):
            ai_enhance._restore("img", 1440, None, None)
        self.assertEqual(calls, [(1440, True), (1080, False), ("up", 1440)])

    def test_rich_story_and_storyboard_detail_and_styles(self):
        self.assertEqual(rewriter.validate_story_style(None), "cinematic")
        self.assertEqual(rewriter.validate_story_style("suspense"), "suspense")
        with self.assertRaises(ValueError):
            rewriter.validate_story_style("unknown-style")

        cfg = config.load_config()
        cfg["rewriter"]["gemini"]["api_key"] = "test-key"
        base_seg = {
            "integrated_multimodal_description": "[Shot 1, 0.0-6.0s] Morning mist curls over the dock.",
            "overall_soundscape": "Soft ripples against wooden pilings.",
            "non_diegetic_music": "N/A",
        }
        ref_seg = {
            "subject_definitions": "<Subject 1> wears a weathered wool coat from <Picture 1>.",
            "summary": "Atmospheric continuation across the pier.",
            "retention_analysis": "Keep coat weave, lantern brass, and warm amber rim light.",
            "detailed_description": "[Shot 1, 0.0-6.0s] Slow push-in as fog drifts past the lamp.",
            "overall_soundscape": "Distant foghorn and wet footsteps on timber.",
            "non_diegetic_music": "N/A",
        }
        # 5 segments (60s) on Gemini should scale maxOutputTokens > 8192 and include rich 240-360 word + style cues.
        five = json.dumps({"shot_states": ["s"] * 6, "shot_actions": [""] * 5, "segments": [base_seg, *([ref_seg] * 4)]})
        with patch.object(rewriter, "_http_json", return_value={"candidates": [{"content": {"parts": [{"text": five}]}}]}) as http:
            res = storyboard.rewrite_storyboard(cfg, "清晨码头", {}, "T2VA", 60, story_style="suspense")
        self.assertEqual(len(res["segments"]), 5)
        payload = http.call_args.args[1]
        sys_text = payload["system_instruction"]["parts"][0]["text"]
        self.assertIn("240–360 words", sys_text)
        self.assertIn("chiaroscuro", sys_text)
        self.assertGreaterEqual(payload["generationConfig"]["maxOutputTokens"], 8500)

        # Drafts should inject style guidance and use 4096 max_tokens for rich story expansion.
        lines = json.dumps({"lines": ["第一段清晨雾气弥漫的码头细节", "第二段推门回望的微表情细节", "第三段灯火渐亮的收尾细节"]}, ensure_ascii=False)
        with patch.object(config, "load_config", return_value=cfg), \
                patch.object(rewriter, "_http_json", return_value={"candidates": [{"content": {"parts": [{"text": lines}]}}]}) as http:
            out = drafts.generate({
                "consent": True, "expected_provider": "gemini", "kind": "description",
                "mode": "text", "segmented": True, "seconds": 30, "prompt": "码头晨雾",
                "story_style": "atmosphere",
            })
        self.assertEqual(len(out["prompt"].splitlines()), 3)
        draft_payload = http.call_args.args[1]
        self.assertEqual(draft_payload["generationConfig"]["maxOutputTokens"], 4096)
        draft_sys = draft_payload["system_instruction"]["parts"][0]["text"]
        self.assertIn("120–240 Simplified Chinese characters", draft_sys)
        self.assertIn("unhurried atmospheric cinema", draft_sys)


if __name__ == "__main__":
    unittest.main()
