"""Check which media and dimensions are passed to the model without contacting Colab."""
from itertools import count
from unittest.mock import patch

from h3_studio import config, jobs, rewriter
from tests.studio_test_case import StudioTestCase


class TestMediaInputs(StudioTestCase):
    def setUp(self) -> None:
        super().setUp()
        config.save_config({"colab_url": "https://worker.invalid"})
        assets = [
            ("portrait.png", "image", 900, 1600),
            ("style.png", "image", 1600, 900),
            ("square.mp4", "video", 800, 800),
        ]
        config.save_json(config.ASSETS_PATH, [
            {"id": name, "name": name, "file": name, "remote_name": name,
             "kind": kind, "width": width, "height": height}
            for name, kind, width, height in assets
        ])
        client = patch.object(jobs, "COMFY")
        self.remote = client.start()
        self.addCleanup(client.stop)
        self.remote.upload_file.side_effect = lambda _url, _path, remote_name, **kw: remote_name
        self.remote.queue_prompt.side_effect = (f"job-{i}" for i in count())

    def test_image_edit_keeps_main_image_for_rewrite_and_generation(self) -> None:
        req = {"mode": "image", "tray": ["portrait.png", "style.png"], "prompt": "按 @图片2 的风格修图"}
        with patch.object(jobs, "rewrite_image_prompt") as rewrite:
            jobs.run_rewrite(req)
            _, text, refs = rewrite.call_args.args
            self.assertEqual(text, "按 <Picture 2> 的风格修图")
            self.assertEqual([r["id"] for r in refs], req["tray"])

        job = jobs.submit_image_job(req)
        self.assertEqual(job["refs"], req["tray"])
        self.assertGreater(job["height"], job["width"])
        graph = self.remote.queue_prompt.call_args.args[1]
        self.assertEqual(graph["ir1"]["inputs"]["image"], "portrait.png")
        self.assertEqual(graph["ir2"]["inputs"]["image"], "style.png")

    def test_image_and_video_mentions_use_their_own_order(self) -> None:
        req = {"tray": ["portrait.png", "style.png"], "prompt": "@图片2 @图片1 @图片2"}
        text, refs = jobs.resolve_image_inputs(req)
        self.assertEqual(text, "<Picture 2> <Picture 1> <Picture 2>")
        self.assertEqual([r["id"] for r in refs], req["tray"])
        text, chosen, _, _ = jobs.resolve_video_inputs(req)
        self.assertEqual(text, "<Picture 1> <Picture 2> <Picture 1>")
        self.assertEqual([r["id"] for r in chosen["image"]], req["tray"][::-1])

    def test_missing_main_image_cannot_silently_promote_another_reference(self) -> None:
        with self.assertRaisesRegex(ValueError, r"missing\.png"):
            jobs.submit_image_job({"tray": ["missing.png", "style.png"], "prompt": "edit"})
        self.remote.upload_file.assert_not_called()

    def test_auto_aspect_uses_selected_media_and_respects_overrides(self) -> None:
        portrait, square, landscape = (544, 960), (544, 544), (960, 544)
        cases = [
            ({"tray": ["portrait.png"]}, portrait),
            ({"tray": ["square.mp4"]}, square),
            ({"tray": ["square.mp4", "portrait.png"]}, portrait),
            ({"tray": ["portrait.png", "square.mp4"], "prompt": "@视频1"}, square),
            ({"tray": ["portrait.png", {"id": "square.mp4", "extend": True}]}, square),
            ({"tray": ["portrait.png"], "aspect": "16:9"}, landscape),
            ({"mode": "frames", "first_id": "portrait.png", "last_id": "style.png"}, portrait),
            ({"mode": "text"}, landscape),
        ]
        with patch.object(jobs, "extract_last_frame"), patch.object(jobs, "conform_video"):
            for params, expected in cases:
                with self.subTest(params=params):
                    req = {"mode": "ref", "aspect": "auto", "prompt": "test", **params}
                    job = jobs.submit_video_job(req)
                    self.assertEqual((job["width"], job["height"]), expected)

    def test_timed_shot_labels_align_the_last_frame(self) -> None:
        prompt = "integrated_multimodal_description: [Shot 1, 0-4s] Pan. [Shot 2, 4-8s] Hold."
        self.assertIn("Picture 2 (from Shot 2)", rewriter.normalize_base(prompt, "FL2VA", 8))
