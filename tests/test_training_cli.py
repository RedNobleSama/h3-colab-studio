"""Exercise LoRA CLI parsing and local result handling without GPU or network."""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from h3_studio import cli, config, lora_jobs
from tests.studio_test_case import StudioTestCase


class TestTrainingCLI(StudioTestCase):
    def setUp(self):
        super().setUp()
        self.url = "https://worker.invalid"
        config.save_config({"colab_url": self.url})
        self.dataset = self.data_dir / "dataset.json"
        self.images = [{"id": "lead", "caption": "blue coat"}, {"id": "face"}]
        config.save_json(self.dataset, self.images)
        self.train = ("lora", "train", "--dataset", str(self.dataset), "--engine", "sdxl",
                      "--name", "test_lora", "--trigger", "lanx")
        self.job = {"id": "train-1", "status": "queued", "mode": "training", "colab_url": self.url}

    def invoke(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                status = cli.main(list(args))
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, expected, err.getvalue())
        return err.getvalue() if status else out.getvalue()

    def test_uses_stored_or_explicit_url_for_check_and_install(self):
        support = {"drive_available": False, "checkpoints": ["base.safetensors"]}
        with (patch.object(lora_jobs, "check", return_value=support) as check,
              patch.object(lora_jobs, "install", return_value="sdxl/test.safetensors") as install):
            self.assertEqual(json.loads(self.invoke("lora", "check")), support)
            check.assert_called_once_with({"colab_url": self.url})
            override = "https://other.invalid"
            output = self.invoke("lora", "install", "train-1", "--url", override)
            self.assertIn("--lora-name sdxl/test.safetensors", output)
            install.assert_called_once_with({"colab_url": override, "job_id": "train-1"})
            self.assertEqual(config.load_config()["colab_url"], self.url)
            self.invoke("lora", "check", "--url", " ", expected=1)
            self.assertEqual(check.call_count, 1)

    def test_requires_full_consent_and_never_reads_image_paths_from_dataset(self):
        with patch.object(lora_jobs, "submit") as submit, patch.object(cli, "add_asset_file") as add:
            for flags in ([], ["--con"], ["--consen"], ["--consent", "--out", "a", "--no-wait"]):
                self.invoke(*self.train, *flags, expected=2)
            for malformed in ({}, ["a", "b"], [], [{"id": "a"}, {"id": "b", "caption": 1}],
                              [{"id": "one"}, {"id": "two", "file": "photo.png"}],
                              [{"id": "../photo.png"}, {"id": "two"}]):
                config.save_json(self.dataset, malformed)
                self.invoke(*self.train, "--consent", expected=1)
            self.dataset.write_bytes(b"not json")
            self.invoke(*self.train, "--consent", expected=1)
            self.invoke(*self.train, "--consent", "--url", "", expected=1)
            submit.assert_not_called()
            add.assert_not_called()

    def test_no_wait_preserves_request_and_prints_resume_command(self):
        with (patch.object(lora_jobs, "submit", return_value=self.job) as submit,
              patch.object(cli, "_monitor") as monitor, patch.object(cli, "_finish") as finish):
            result = self.invoke(*self.train, "--consent", "--no-wait", "--character-id", "lead",
                                 "--checkpoint", "art.safetensors", "--steps", "60", "--rank", "4",
                                 "--learning-rate", "0.0002", "--seed", "5", "--backup")
            submit.assert_called_once_with(dict(colab_url=self.url, images=self.images, name="test_lora", trigger="lanx",
                                                engine="sdxl", consent=True, character_id="lead", seed=5, steps=60,
                                                rank=4, learning_rate=0.0002, backup=True, checkpoint="art.safetensors"))
            self.assertIn("./h3 resume train-1", result)
            monitor.assert_not_called()
            finish.assert_not_called()

    def test_wait_for_training_and_resume_download_report_trigger_and_drive(self):
        name = "test.safetensors"
        result = dict(self.job, local_file=name, lora_name="sdxl/" + name,
                      trigger="lanx", status="done", drive_saved=True)
        (config.OUTPUTS_DIR / name).write_bytes(b"local-copy")
        dest = self.data_dir / "another" / name
        with (patch.object(lora_jobs, "submit", return_value=self.job) as submit,
              patch.object(cli, "_monitor") as monitor, patch.object(cli, "_wait_job", return_value=result) as wait):
            output = self.invoke(*self.train, "--consent", "--out", str(dest))
            self.assertIn("sdxl/test.safetensors", output)
            self.assertIn("lanx", output)
            self.assertIn("Google Drive", output)
            self.assertEqual(dest.read_bytes(), b"local-copy")
            monitor.assert_called_once_with(self.job)
            wait.assert_called_once_with("train-1", timeout_min=120)
            params = submit.call_args.args[0]
            self.assertFalse(params["backup"])
            self.assertNotIn("checkpoint", params)
            config.save_json(config.JOBS_PATH, [self.job])
            self.invoke("resume", "train-1", "--timeout-min", "125")
            wait.assert_called_with("train-1", timeout_min=125)
            submit.assert_called_once()

    def test_missing_auth_rejected_before_reading_any_library_media(self):
        with patch.object(lora_jobs, "_dataset") as dataset, patch.object(lora_jobs, "_catalog") as catalog:
            output = self.invoke(*self.train, "--consent", expected=1)
            self.assertIn("口令", output)
            dataset.assert_not_called()
            catalog.assert_not_called()
