"""SD adapter wiring, model switches, and offline smoke cost boundaries."""
import io
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from colab import smoke_worker
from h3_studio import cli, config, jobs, sd, workflows
from h3_studio.comfy_client import COMFY, ComfyError, _capabilities
from tests.studio_test_case import StudioTestCase
from tests.test_sd_workflow import MODELS, catalog

URL = "https://worker.invalid"
ADAPTER = "sdxl/水彩.safetensors"


class TestSDAdapter(StudioTestCase):
    def test_filter_catalog_and_connect_both_clip_branches(self):
        cfg = config.load_config()
        inventory = catalog(MODELS)
        names = [ADAPTER, ADAPTER, "../outside.safetensors", "bad.ckpt", "p-h3-image_lora_bf16.safetensors", "Motion_Repair.safetensors"]
        for spec in ([names], ["COMBO", {"options": names}]):
            inventory["LoraLoader"] = {"input": {"required": {"lora_name": spec}}}
            self.assertEqual(_capabilities(inventory, cfg)["sd_loras"], [ADAPTER])
            with patch.object(COMFY, "request_json", return_value=inventory):
                COMFY.ensure_sd_lora(URL, ADAPTER)
                with self.assertRaises(ComfyError):
                    COMFY.ensure_sd_lora(URL, "missing.safetensors")
        for source in (None, "source.png"):
            params = sd.options({"engine": "sdxl", "lora_name": ADAPTER, "lora_strength": -0.4}, bool(source))
            graph, _ = workflows.build_sd_image_workflow("art", (512, 512), params, source_image=source)
            self.assertEqual(graph["sd_lora"]["inputs"], {
                "model": ["ckpt", 0], "clip": ["ckpt", 1], "lora_name": ADAPTER,
                "strength_model": -0.4, "strength_clip": -0.4,
            })
            self.assertEqual(graph[workflows.N_IMG_SAMPLER]["inputs"]["model"], ["sd_lora", 0])
            for key in ("pos", "neg"):
                self.assertEqual(graph[key]["inputs"]["clip"], ["sd_lora", 1])
            self.assertEqual(graph["decode"]["inputs"]["vae"], ["ckpt", 2])

    def test_bad_lora_rejected_before_upload_or_queue(self):
        req = dict(mode="image", engine="sdxl", prompt="art", colab_url=URL, lora_name=ADAPTER)
        with patch.object(jobs, "COMFY") as client:
            for bad in (dict(lora_strength=float("nan")), dict(lora_strength=3), dict(lora_strength=True),
                        dict(lora_name=""), dict(lora_name=["x"]), dict(lora_name="../outside.safetensors"),
                        dict(lora_name="Motion_Repair.safetensors"), dict(engine="sd15"), dict(engine="h3_image")):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    jobs.submit_image_job({**req, "lora_strength": 1, **bad})
            self.assertFalse(client.mock_calls)
            client.ensure_sd_lora.side_effect = ComfyError("missing")
            with self.assertRaises(ComfyError):
                jobs.submit_image_job(req)
            client.upload_file.assert_not_called()
            client.queue_prompt.assert_not_called()

    def test_cli_lora_is_verified_and_recorded(self):
        config.save_config({"colab_url": URL})
        with (patch.object(jobs, "COMFY") as client, patch.object(cli, "_monitor"),
              patch.object(cli, "_finish", return_value=0), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            client.queue_prompt.return_value = "candidate"
            cmd = ["image", "--engine", "sdxl", "--prompt", "art", "--lora-name", ADAPTER]
            self.assertEqual(cli.main([*cmd, "--lora-strength", "2.01"]), 1)
            self.assertEqual(cli.main([*cmd, "--lora-strength", "0.7"]), 0)
            client.ensure_sd_lora.assert_called_once_with(URL, ADAPTER)
            client.queue_prompt.assert_called_once()
            job = jobs._get_job("candidate")
            self.assertEqual((job["lora_name"], job["lora_strength"]), (ADAPTER, 0.7))


class TestGPUPreparation(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.req = {"mode": "image", "prompt": "art", "engine": "sd15", "colab_url": URL}
        config.save_json(config.JOBS_PATH, [{"id": "old", "engine": "enhanced", "colab_url": URL}])
        mock = patch.object(jobs, "COMFY")
        self.remote = mock.start()
        self.addCleanup(mock.stop)
        self.remote.queue_prompt.side_effect = ["img", "img2", "vid", "other"]
        self.remote.get_queue.return_value = {"queue_running": [], "queue_pending": []}

    def test_opt_in_switch_frees_only_an_idle_worker(self):
        config.save_config({"auto_free_on_switch": True})
        jobs.submit_image_job(self.req)
        jobs.submit_image_job(self.req)
        self.remote.free_memory.assert_called_once_with(URL)
        self.remote.get_queue.assert_called_once_with(URL)
        jobs.submit_video_job({"mode": "text", "prompt": "dawn", "colab_url": URL})
        self.assertEqual(self.remote.free_memory.call_count, 2)
        jobs.submit_image_job(dict(self.req, colab_url="https://other.invalid"))
        self.assertEqual(self.remote.free_memory.call_count, 2)

    def test_unknown_busy_and_disabled_never_free(self):
        jobs.submit_image_job(self.req)
        self.remote.get_queue.assert_not_called()
        config.save_config({"auto_free_on_switch": True})
        for queue in ({}, {"queue_running": [], "queue_pending": [[0, "a"]]},
                      {"queue_running": [[0, "a"]], "queue_pending": []}):
            self.remote.get_queue.return_value = queue
            jobs._prepare_gpu(config.load_config(), URL, "enhanced")
        self.remote.free_memory.assert_not_called()
        with self.assertRaises(ValueError):
            config.save_config({"auto_free_on_switch": "true"})

    def test_oom_has_actionable_message(self):
        msg = ["execution_error", {"exception_type": "torch.OutOfMemoryError", "exception_message": "allocation failed"}]
        self.assertIn("释放显存", workflows.execution_error({"status": {"messages": [msg]}}))


class TestGenerateSmoke(StudioTestCase):
    def test_long_take_checks_capabilities_and_explicit_vision_consent_before_generation(self):
        caps = dict(sd15=True, sdxl=True, lite=True, enhanced=True, motion_context=False,
                    sd_checkpoints=MODELS, sd_loras=[])
        info = dict(url=URL, gpu="fake", vram_total_gb=24, comfyui_version="", queue={"running": 0},
                    advice=[], capabilities=caps)
        with (patch.object(COMFY, "check_connection", return_value=info) as check, patch.object(smoke_worker, "WebSocketMonitor"),
              patch.object(COMFY, "get_queue", return_value={"queue_running": [], "queue_pending": []}),
              patch.object(jobs, "submit_image_job", return_value={"engine": "sd15", "id": "sd"}) as image,
              patch.object(jobs, "submit_video_job", return_value={"engine": "enhanced", "id": "h3"}) as video,
              patch.object(jobs, "save_output_to_library", return_value={"id": "face"}),
              patch.object(smoke_worker, "_wait_job", side_effect=lambda pid, **kw: {"id": pid, "local_file": "ok"}),
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            self.assertEqual(smoke_worker.main(["--long-take"]), 1)
            self.assertEqual(smoke_worker.main(["--generate", "--auto-direct"]), 1)
            check.assert_not_called()
            flags = ["--generate", "--long-take", "--url", URL]
            self.assertEqual(smoke_worker.main(flags), 1)
            caps["motion_context"] = True
            self.assertEqual(smoke_worker.main(flags + ["--auto-direct"]), 1)
            image.assert_not_called()
            self.assertEqual(smoke_worker.main(flags), 0)
            req = video.call_args.args[0]
            self.assertEqual((req["seconds"], req["engine"], len(req["segment_prompts"])), (30, "enhanced", 3))
            self.assertTrue(req["review_on_warning"])
            self.assertNotIn("auto_direct", req)
            config.save_config({"rewriter": {"gemini": {"api_key": "offline", "model": "vision"}}})
            self.assertEqual(smoke_worker.main(flags + ["--auto-direct"]), 0)
            self.assertEqual(video.call_args.args[0]["director_consent"], dict(provider="gemini", model="vision"))

    def test_two_explicit_jobs_use_one_ephemeral_token_and_same_worker(self):
        info = {"url": URL, "gpu": "fake", "vram_total_gb": 24, "comfyui_version": "", "queue": {"running": 0},
                "advice": [], "capabilities": {"sd15": True, "sdxl": True, "lite": True, "enhanced": True,
                                               "sd_checkpoints": MODELS, "sd_loras": []}}

        def submit(req):
            self.assertEqual(config.worker_token(req["colab_url"]), "ephemeral")
            return {"id": req["mode"], "engine": req["engine"]}

        with (patch.object(COMFY, "check_connection", return_value=info), patch.object(smoke_worker, "WebSocketMonitor"),
              patch.object(COMFY, "get_queue", return_value={"queue_running": [], "queue_pending": []}),
              patch.object(jobs, "submit_image_job", side_effect=submit) as image,
              patch.object(jobs, "submit_video_job", side_effect=submit) as video,
              patch.object(jobs, "save_output_to_library", return_value={"id": "face"}) as reuse,
              patch.object(smoke_worker, "_wait_job", side_effect=lambda pid, **kw: {"id": pid, "local_file": "ok"}),
              patch("getpass.getpass", return_value="ephemeral"), redirect_stdout(io.StringIO()),
              redirect_stderr(io.StringIO())):
            args = ["--url", URL, "--ask-token", "--require", "sdxl", "--require", "enhanced"]
            self.assertEqual(smoke_worker.main(args), 0)
            image.assert_not_called()
            video.assert_not_called()
            self.assertEqual(smoke_worker.main([*args, "--generate"]), 0)
            image.assert_called_once()
            self.assertEqual(image.call_args.args[0]["engine"], "sdxl")
            reuse.assert_called_once_with("image", character=True)
            video.assert_called_once()
            req = video.call_args.args[0]
            self.assertEqual((req["mode"], req["engine"], req["character_id"]), ("ref", "enhanced", "face"))
            self.assertEqual((req["seconds"], req["resolution"]), (4, "480p"))
            self.assertEqual(config.worker_token(URL), "")
            image.side_effect = TimeoutError("unknown")
            self.assertEqual(smoke_worker.main([*args, "--generate"]), 1)
            self.assertEqual(image.call_count, 2)
            video.assert_called_once()
            self.assertEqual(config.worker_token(URL), "")
