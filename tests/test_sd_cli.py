"""Check image CLI requests before they reach Colab or an external rewriter."""
from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from h3_studio import cli, config, sd
from tests.studio_test_case import StudioTestCase


class TestSDCLI(StudioTestCase):
    def setUp(self):
        super().setUp()
        for name in ("run_rewrite", "submit_image_job", "_monitor", "add_asset_file"):
            mock = patch.object(cli, name)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.run_rewrite.return_value = {"prompt": "snowy sky", "provider": "openai", "seconds_used": 1}
        self.add_asset_file.side_effect = lambda path: {"id": path.name}
        self.submit_image_job.return_value = {
            "id": "local", "status": "done", "task": "T2I", "mode": "image", "seed": 42,
            "width": 1024, "height": 1024, "local_file": "result.png",
        }
        (config.OUTPUTS_DIR / "result.png").write_bytes(b"image")

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(list(args))
        self.assertEqual(status, expected, err.getvalue())
        return err.getvalue() if status else out.getvalue()

    def test_default_h3_image_multi_image_and_size(self):
        self.invoke("image", "--image", "first.png", "--image", "style.png", "--prompt", "改为蓝色")
        req = self.submit_image_job.call_args.args[0]
        self.assertEqual(req["engine"], "h3_image")
        self.assertEqual(req["image_size"], "1.3K")
        self.assertEqual(req["tray"], [{"id": "first.png"}, {"id": "style.png"}])
        self.invoke("image", "--engine", "h3_image", "--size", "4K", "--prompt", "oil painting")
        self.assertEqual(self.submit_image_job.call_args.args[0]["image_size"], "4K")
        self.run_rewrite.assert_not_called()

    def test_compare_two_loras_rewrites_once_and_finishes_both(self):
        args = ("image", "--engine", "sdxl", "--compare-loras", "--rewrite", "--prompt", "旅人",
                "--lora-name", "lead.safetensors", "--style-lora-name", "ink.safetensors", "--seed", "123")
        first, second = [dict(self.submit_image_job.return_value, id=v, lora_variant=v, seed=123)
                         for v in ("primary", "stack")]
        with patch.object(cli.batch, "submit_images", return_value={"jobs": [first, second], "job": first}) as group:
            for extras in [("--style-lora-strength", "0"), ("--out", "result.png"), ("--seed", str(2**53))]:
                self.invoke(*args, *extras, expected=1)
            self.run_rewrite.assert_not_called()
            group.assert_not_called()
            output = self.invoke(*args)
            self.assertEqual(output.count("[DONE]"), 2)
            self.run_rewrite.assert_called_once()
            self.submit_image_job.assert_not_called()
            self.assertEqual(group.call_args.args[0], dict(mode="image", engine="sdxl", count=2, compare_loras=True,
                             prompt="旅人", final_prompt="snowy sky", aspect="auto", seed=123, tray=[],
                             lora_name="lead.safetensors", style_lora_name="ink.safetensors"))

    def test_sd_defaults_are_shared_with_backend_and_skip_llm(self):
        for engine in ("sdxl", "sd15"):
            with self.subTest(engine=engine):
                self.invoke("image", "--engine", engine, "--prompt", "A blue forest")
                req = self.submit_image_job.call_args.args[0]
                self.assertEqual(req, {"mode": "image", "engine": engine, "prompt": "A blue forest",
                                       "aspect": "auto", "seed": -1, "tray": []})
                defaults = sd.options(req, has_image=False)
                self.assertEqual(defaults["checkpoint"], sd.DEFAULT_CHECKPOINTS[engine])
                self.assertEqual((defaults["steps"], defaults["cfg"]), (25, 7))
                self.assertEqual(sd.options(req, has_image=True)["denoise"], 0.7)
        self.run_rewrite.assert_not_called()

    def test_sd_image_to_image_with_rewrite_and_custom_export(self):
        prompt = self.data_dir / "prompt.txt"
        prompt.write_text("@图片1 下雪", encoding="utf-8")
        export = self.data_dir / "export" / "result"
        self.invoke("image", "--engine", "sd15", "--image", "input.png", "--prompt-file", str(prompt),
                    "--rewrite", "--negative-prompt", "blur", "--cfg", "0", "--steps", "100",
                    "--checkpoint", "portraits/custom.safetensors", "--aspect", "9:16", "--seed", "0",
                    "--denoise", "0.01", "--out", str(export))
        self.run_rewrite.assert_called_once()
        self.assertEqual(self.run_rewrite.call_args.args[0]["engine"], "sd15")
        self.assertEqual(self.submit_image_job.call_args.args[0], {
            "mode": "image", "engine": "sd15", "prompt": "@图片1 下雪", "final_prompt": "snowy sky",
            "negative_prompt": "blur", "steps": 100, "cfg": 0.0, "denoise": 0.01, "aspect": "9:16",
            "checkpoint": "portraits/custom.safetensors", "seed": 0, "tray": [{"id": "input.png"}],
        })
        self.assertEqual(export.read_bytes(), b"image")

    def test_rewrite_only_prints_prompt_and_uses_selected_engine(self):
        for engine in ("sd15", "sdxl", "h3_image"):
            option = ["--engine", engine] if engine != "h3_image" else []
            result = self.invoke("rewrite", "--mode", "image", *option, "--image", "input.png", "--prompt", "下雪")
            req = self.run_rewrite.call_args.args[0]
            self.assertEqual(req["engine"], engine)
            self.assertEqual(req["tray"], [{"id": "input.png"}])
            self.assertEqual(result, "snowy sky\n")
        self.submit_image_job.assert_not_called()

    def test_invalid_requests_fail_before_import_rewrite_or_submission(self):
        for invalid in (("--size", "2K"), ("--image", "other.png"), ("--cfg", "nan"), ("--cfg", "31"),
                        ("--steps", "0"), ("--steps", "101"), ("--denoise", "0.001"), ("--denoise", "1.1"),
                        ("--seed", "-2"), ("--checkpoint", "../custom.safetensors")):
            with self.subTest(flags=invalid):
                self.invoke("image", "--engine", "sdxl", "--rewrite", "--image", "input.png", *invalid, expected=1)
        self.invoke("image", "--engine", "sdxl", "--denoise", "0.5", expected=1)
        self.invoke("image", "--engine", "sdxl", "--image", "clip.mp4", expected=1)
        self.invoke("image", "--engine", "h3_image", "--cfg", "0", expected=1)
        self.invoke("rewrite", "--engine", "sd15", "--mode", "text", expected=1)
        self.invoke("rewrite", "--engine", "sdxl", "--mode", "image", "--video", "a.mp4", expected=1)
        self.invoke("rewrite", "--engine", "sd15", "--mode", "image", "--image", "a.png",
                    "--image", "b.png", expected=1)
        self.add_asset_file.assert_not_called()
        self.run_rewrite.assert_not_called()
        self.submit_image_job.assert_not_called()
