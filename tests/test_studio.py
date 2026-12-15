"""Unit and integration tests for H3 Colab Studio."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from tests.studio_test_case import StudioTestCase


class TestStudio(StudioTestCase):
    def test_notebook_builds_and_compiles(self) -> None:
        sys.path.insert(0, str(PROJECT_ROOT / "colab"))
        import build_notebook  # type: ignore

        out = build_notebook.build(self.data_dir / "test_worker.ipynb")
        self.assertTrue(out.is_file())
        nb = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(nb["metadata"]["colab"]["gpuType"], "L4")
        code_cells = [c for c in nb["cells"] if c["cell_type"] == "code"]
        self.assertEqual(len(code_cells), 4)

    def test_config_secrets_isolation(self) -> None:
        from h3_studio.config import load_config, public_config, save_config

        cfg = save_config({
            "colab_url": "demo-123.trycloudflare.com/",
            "rewriter": {
                "provider": "gemini",
                "gemini": {"api_key": "AIza-test-secret", "model": "gemini-2.5-flash"},
            },
        })
        self.assertEqual(cfg["colab_url"], "https://demo-123.trycloudflare.com")
        self.assertEqual(cfg["rewriter"]["gemini"]["api_key"], "AIza-test-secret")

        pub = public_config(cfg)
        self.assertEqual(pub["rewriter"]["gemini"]["api_key"], "")
        self.assertTrue(pub["rewriter"]["gemini"]["has_key"])

        # Empty string preserves stored key
        save_config({"rewriter": {"gemini": {"api_key": "", "model": "gemini-2.5-pro"}}})
        reloaded = load_config()
        self.assertEqual(reloaded["rewriter"]["gemini"]["api_key"], "AIza-test-secret")
        self.assertEqual(reloaded["rewriter"]["gemini"]["model"], "gemini-2.5-pro")

        # __CLEAR__ deletes stored key
        save_config({"rewriter": {"gemini": {"api_key": "__CLEAR__"}}})
        cleared = load_config()
        self.assertEqual(cleared["rewriter"]["gemini"]["api_key"], "")

    def test_workflows_enhanced_lite_and_h3_image(self) -> None:
        from h3_studio.config import load_config
        from h3_studio.workflows import (
            N_COND,
            N_IMG_ENC,
            N_IMG_SAMPLER,
            N_SAMPLER,
            build_enhanced_video_workflow,
            build_h3_image_workflow,
            build_lite_video_workflow,
            check_image_wiring,
            image_dims,
            video_dims,
        )

        cfg = load_config()
        self.assertEqual(video_dims("16:9", "540p"), (960, 544))
        self.assertEqual(image_dims("16:9", "2K"), (2048, 1152))
        self.assertEqual(image_dims("16:9", "4K"), (4096, 2304))

        chosen = {
            "image": [{"remote_name": "h3s_p1.png"}],
            "video": [{"remote_name": "h3s_v1.mp4", "has_audio": True, "use_audio": True}],
            "audio": [{"remote_name": "h3s_a1.wav"}],
        }
        wf, seed, steps, low = build_enhanced_video_workflow(
            cfg,
            "A cinematic scene with <Picture 1>",
            "Ref2VA",
            chosen,
            seconds=10,
            size=(960, 544),
            fast=True,
            intensity="off",
            seed=42,
            extend_tail_remote="h3s_tail.mp4",
        )
        self.assertEqual(seed, 42)
        self.assertEqual((steps, low), (8, 4))
        self.assertEqual(wf[N_COND]["inputs"]["ref_images.ref_image_0"], ["ri0", 0])
        self.assertEqual(wf[N_COND]["inputs"]["ref_videos.ref_video_0"], ["rc0", 0])
        self.assertEqual(wf[N_COND]["inputs"]["ref_audios.ref_audio_0"], ["ra0", 0])
        self.assertEqual(wf[N_SAMPLER]["inputs"]["positive"], ["mc", 0])
        self.assertEqual(wf["mc"]["inputs"]["hold"], "pinned")
        self.assertFalse(wf["mc"]["inputs"]["geiru_drop"])
        self.assertEqual(wf["mc"]["inputs"]["sound_release"], 12)
        self.assertIn("mt", wf)
        # Action LoRAs bypassed when intensity == "off"
        for aid in cfg["loras"]["action"]:
            self.assertNotIn(aid, wf)

        # FL2VA frames mode with intensity="high"
        wf_fl, _, steps_q, low_q = build_enhanced_video_workflow(
            cfg,
            "Transition",
            "FL2VA",
            {"image": [{"remote_name": "a.png"}, {"remote_name": "b.png"}], "video": [], "audio": []},
            seconds=8,
            size=(960, 544),
            fast=False,
            intensity="high",
            seed=7,
        )
        self.assertEqual((steps_q, low_q), (12, 6))
        self.assertEqual(wf_fl[N_COND]["class_type"], "MiniMaxH3ImageToVideo")
        self.assertIn("first_frame", wf_fl[N_COND]["inputs"])
        self.assertIn("last_frame", wf_fl[N_COND]["inputs"])
        self.assertIn("342", wf_fl)

        # Lite 6-step native workflow
        wf_lite, _, l_steps, _ = build_lite_video_workflow(
            "Lite test", "Ref2VA", chosen, seconds=10, size=(832, 480), seed=99
        )
        self.assertEqual(l_steps, 6)
        self.assertEqual(wf_lite["54"]["class_type"], "KSampler")
        self.assertEqual(wf_lite["59"]["class_type"], "BlockSparseAttention")

        # Duration clamping & frame-grid upper bound (ComfyUI max 3600 frames, 17k + 5)
        from h3_studio.config import MAX_VIDEO_FRAMES, MAX_VIDEO_SECONDS, MIN_VIDEO_SECONDS
        from h3_studio.jobs import clamp_video_seconds
        from h3_studio.workflows import N_LEN, N_SECONDS

        self.assertEqual(clamp_video_seconds(1), MIN_VIDEO_SECONDS)
        self.assertEqual(clamp_video_seconds(60), 60.0)
        self.assertEqual(clamp_video_seconds(150), MAX_VIDEO_SECONDS)
        self.assertEqual(clamp_video_seconds(300), MAX_VIDEO_SECONDS)
        self.assertEqual(clamp_video_seconds("invalid"), 10.0)

        wf_long, _, _, _ = build_enhanced_video_workflow(
            cfg, "Long scene", "Ref2VA", chosen, seconds=150, size=(832, 480), seed=1
        )
        self.assertEqual(wf_long[N_SECONDS]["inputs"]["value"], 150.0)
        expr_enh = wf_long[N_LEN]["inputs"]["expression"]
        expr_lite = wf_lite["58"]["inputs"]["expression"]
        for expr in (expr_enh, expr_lite):
            for sec in (4, 10, 15, 30, 60, 120, 149, 150):
                frames = eval(expr, {"__builtins__": {"min": min, "max": max, "round": round}}, {"a": float(sec)})
                self.assertLessEqual(frames, 3600)
                self.assertLessEqual(frames, MAX_VIDEO_FRAMES)
                self.assertEqual(frames % 17, 5)

        # MiniMax-H3-Image editing workflow & wiring check (up to 16 references)
        refs = [{"remote_name": "img1.png"}, {"remote_name": "img2.png"}]
        g_img, img_seed = build_h3_image_workflow(cfg, "Edit <Picture 1> with <Picture 2>", (2048, 2048), refs, seed=123)
        self.assertEqual(img_seed, 123)
        self.assertEqual(g_img[N_IMG_ENC]["class_type"], "MiniMaxH3ImageConditioning")
        self.assertEqual(g_img[N_IMG_ENC]["inputs"]["images.image_1"], ["ir1", 0])
        self.assertEqual(g_img[N_IMG_ENC]["inputs"]["images.image_2"], ["ir2", 0])
        self.assertEqual(g_img[N_IMG_SAMPLER]["class_type"], "KSampler")
        self.assertEqual(g_img[N_IMG_SAMPLER]["inputs"]["steps"], 6)
        self.assertEqual(g_img[N_IMG_SAMPLER]["inputs"]["cfg"], 1.0)
        self.assertEqual(g_img[N_IMG_SAMPLER]["inputs"]["sampler_name"], "euler")
        self.assertEqual(g_img[N_IMG_SAMPLER]["inputs"]["scheduler"], "simple")
        self.assertEqual(g_img["iu"]["inputs"]["unet_name"], cfg["h3_image"]["unet"])
        self.assertEqual(g_img["il"]["inputs"]["clip_name"], cfg["h3_image"]["clip"])
        self.assertEqual(g_img["iv"]["inputs"]["vae_name"], cfg["h3_image"]["vae"])
        self.assertIsNone(check_image_wiring({"prompt": [0, "pid", g_img]}, ["img1.png", "img2.png"]))
        self.assertIsNotNone(check_image_wiring({"prompt": [0, "pid", g_img]}, ["img1.png", "wrong.png"]))
        # 16 references allowed, 17 rejected
        many = [{"remote_name": f"r{i}.png"} for i in range(16)]
        g_16, _ = build_h3_image_workflow(cfg, "Combine refs", (1344, 1344), many, seed=1)
        self.assertEqual(g_16[N_IMG_ENC]["inputs"]["images.image_16"], ["ir16", 0])
        with self.assertRaises(ValueError):
            build_h3_image_workflow(cfg, "Too many", (1344, 1344), many + [{"remote_name": "r17.png"}], seed=1)

    def test_mentions_and_normalize_base(self) -> None:
        from h3_studio.rewriter import normalize_base, replace_mentions

        tray = {
            "image": [{"id": "i1"}, {"id": "i2"}],
            "video": [{"id": "v1"}],
            "audio": [{"id": "a1"}],
        }
        tagged, chosen = replace_mentions("让 @图片2 和 @图片1 一起跳舞，配 @音频1", tray)
        self.assertEqual(tagged, "让 <Picture 1> 和 <Picture 2> 一起跳舞，配 <Audio 1>")
        self.assertEqual([x["id"] for x in chosen["image"]], ["i2", "i1"])
        self.assertEqual([x["id"] for x in chosen["audio"]], ["a1"])

        norm = normalize_base(
            "subject_definitions:\n<Subject 1> is a smiling woman.\n"
            "detailed_description:\n[Shot 1] <Subject 1> waves.\n[Shot 2] Camera pulls back.\n"
            "overall_soundscape:\nSoft breeze.\nnon_diegetic_music:\nPiano.",
            "FL2VA",
            10.0,
        )
        self.assertIn("Picture 2 (from Shot 2) aligns with the 10.00-second mark", norm)
        self.assertIn("integrated_multimodal_description:", norm)
        self.assertIn("a smiling woman waves.", norm)

    def test_http_server_endpoints(self) -> None:
        from h3_studio.server import StudioHandler

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), StudioHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # Index page
            with urllib.request.urlopen(base + "/") as r:
                html = r.read().decode("utf-8")
                self.assertIn("H3 Colab Studio", html)
                self.assertIn('id="secondsNumberInput"', html)
                self.assertIn('max="150"', html)

            # Config endpoint
            with urllib.request.urlopen(base + "/api/config") as r:
                cfg_res = json.loads(r.read().decode("utf-8"))
                self.assertTrue(cfg_res["ok"])

            # Upload a real PNG image
            buf = io.BytesIO()
            Image.new("RGB", (128, 96), (60, 120, 200)).save(buf, format="PNG")
            req = urllib.request.Request(
                base + "/api/assets/upload",
                data=buf.getvalue(),
                method="POST",
                headers={"X-Filename": "sample_portrait.png"},
            )
            with urllib.request.urlopen(req) as r:
                up_res = json.loads(r.read().decode("utf-8"))
                self.assertTrue(up_res["ok"])
                asset = up_res["asset"]
                self.assertEqual(asset["kind"], "image")
                self.assertEqual((asset["width"], asset["height"]), (128, 96))

            # Fetch thumbnail
            with urllib.request.urlopen(base + "/media/thumbs/" + asset["thumb"]) as r:
                self.assertGreater(len(r.read()), 100)

            # Delete asset
            del_req = urllib.request.Request(base + "/api/assets/" + asset["id"], method="DELETE")
            with urllib.request.urlopen(del_req) as r:
                self.assertTrue(json.loads(r.read().decode("utf-8"))["ok"])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_cli_help(self) -> None:
        res = subprocess.run(
            [sys.executable, "-m", "h3_studio", "--help"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("serve", res.stdout)
        self.assertIn("video", res.stdout)
        self.assertIn("image", res.stdout)


if __name__ == "__main__":
    unittest.main()
