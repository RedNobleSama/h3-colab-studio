"""Native ComfyUI trainer schema, pairing, and input-file constraints, without a GPU."""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

from colab.lora_export import H3SaveCharacterLoRA
from h3_studio import sd, training


RUN = "ab" * 16
EXTRA = "custom/portrait.safetensors"


def request(**overrides):
    return {"engine": "sdxl", "name": "Flower-1", "trigger": "fl0r_one",
            "images": [{"id": "a"}, {"id": "b", "caption": "  in the greenhouse  "}], **overrides}


def catalog(*, drive=True, combo=False):
    def menu(*values):
        return ["COMBO", {"options": list(values)}] if combo else [list(values)]

    with patch("colab.lora_export.drive_root", return_value="drive" if drive else None):
        save = json.loads(json.dumps(H3SaveCharacterLoRA.INPUT_TYPES()))
    fields = {
        "model": ["MODEL"], "latents": ["LATENT"], "positive": ["CONDITIONING"],
        "batch_size": ["INT"], "grad_accumulation_steps": ["INT"], "rank": ["INT", {"min": 1, "max": 128}],
        "steps": ["INT", {"min": 1, "max": 100000}], "seed": ["INT"], "learning_rate": ["FLOAT"],
        "optimizer": menu("AdamW", "SGD"), "loss_function": menu("MSE", "L1"),
        "training_dtype": menu("bf16", "fp32", "none"), "lora_dtype": menu("bf16", "fp32"),
        "quantized_backward": ["BOOLEAN"], "algorithm": menu("LoHa", "LoRA"),
        "gradient_checkpointing": ["BOOLEAN"], "checkpoint_depth": ["INT"],
        "offloading": ["BOOLEAN"], "existing_lora": menu("test.safetensors", "[None]"),
        "bucket_mode": ["BOOLEAN"], "bypass_mode": ["BOOLEAN"],
    }
    return {
        "CheckpointLoaderSimple": {"input": {"required": {
            "ckpt_name": menu(*sd.DEFAULT_CHECKPOINTS.values(), EXTRA, "../reject.safetensors", "old.ckpt")
        }}, "output": ["MODEL", "CLIP", "VAE"]},
        "H3LoRAInputs": {"input": {"required": {"clip": ["CLIP"], "vae": ["VAE"], "dataset": ["STRING"]}},
                         "output": ["LATENT", "CONDITIONING"], "output_is_list": [True, True]},
        "TrainLoraNode": {"input": {"required": fields}, "is_input_list": True,
                          "output": ["LORA_MODEL", "LOSS_MAP", "INT"]},
        "H3SaveCharacterLoRA": {"input": save, "output_node": True, "output": []},
    }


def graph(inventory, **overrides):
    req = request(**overrides)
    return training.build(training.options(req), RUN, training.filenames(RUN, len(req["images"])), inventory)


class TestTrainingGraph(unittest.TestCase):
    def test_defaults_custom_models_and_explicit_lora_training(self):
        for engine, side, combo in (("sdxl", 768, True), ("sd15", 512, False)):
            inventory = catalog(combo=combo)
            caps = training.capabilities(inventory)
            self.assertTrue(caps["drive_available"])
            self.assertCountEqual(caps["checkpoints"], [*sd.DEFAULT_CHECKPOINTS.values(), EXTRA])
            workflow = graph(inventory, engine=engine, backup=True, seed=0)
            self.assertEqual(workflow["ckpt"]["inputs"]["ckpt_name"], sd.DEFAULT_CHECKPOINTS[engine])
            train = workflow["train"]["inputs"]
            self.assertEqual(set(train), set(inventory["TrainLoraNode"]["input"]["required"]))
            self.assertEqual((train["steps"], train["rank"], train["learning_rate"], train["seed"]),
                             (300, 8, 0.0001, 0))
            self.assertEqual(train["algorithm"], "LoRA")
            self.assertEqual(train["existing_lora"], "[None]")
            self.assertEqual(train["model"], ["ckpt", 0])
            self.assertEqual(train["latents"], ["dataset", 0])
            self.assertEqual(train["positive"], ["dataset", 1])
            dataset = workflow["dataset"]["inputs"]
            self.assertEqual((dataset["clip"], dataset["vae"]), (["ckpt", 1], ["ckpt", 2]))
            manifest = json.loads(dataset["dataset"])
            self.assertEqual(manifest["side"], side)
            self.assertEqual(manifest["images"], [
                {"file": f"h3train_{RUN}_0.png", "caption": "fl0r_one person"},
                {"file": f"h3train_{RUN}_1.png", "caption": "fl0r_one person, in the greenhouse"},
            ])
            saved = workflow["save_lora"]["inputs"]
            self.assertEqual(saved["run_id"], RUN)
            self.assertEqual(saved["lora"], ["train", 0])
            self.assertTrue(saved["backup"])
        result = graph(catalog(drive=False), checkpoint=EXTRA, rank=32, learning_rate=0.000001,
                       steps=2000, colab_token="secret", project_id="private-id")
        self.assertNotIn("secret", json.dumps(result))
        self.assertNotIn("private-id", json.dumps(result))
        self.assertEqual(result["save_lora"]["inputs"]["checkpoint"], EXTRA)
        self.assertIn(result["train"]["inputs"]["seed"], range(2**53))

    def test_malformed_parameters_and_duplicate_assets(self):
        invalid = [
            dict(name=""), dict(name="a/.."), dict(name="c"*49), dict(name=None),
            dict(trigger="x"), dict(trigger="9am"), dict(trigger="a+b"), dict(trigger="ab"*17),
            dict(steps=10.0), dict(steps=9), dict(steps=2001), dict(rank=64), dict(rank=4.0),
            dict(learning_rate="0.0001"), dict(learning_rate=float("nan")), dict(learning_rate=0.002),
            dict(backup=1), dict(seed=True), dict(seed=-2), dict(seed=2**53),
            dict(engine="h3_image"), dict(checkpoint="../outside.safetensors"),
            dict(checkpoint=sd.DEFAULT_CHECKPOINTS["sd15"]),
            dict(images=None), dict(images=[{}]), dict(images=[{"id": str(i)} for i in range(33)]),
            dict(images=[{"id": "1"}, {"id": "1"}]), dict(images=[None, None]),
            dict(images=[{"id": "1"}, {"id": []}]), dict(images=[{"id": ""}, {"id": "b"}]),
            dict(images=[{"id": "a", "caption": "x"*301}, {"id": "b"}]),
            dict(images=[{"id": "a", "caption": "x\ny"}, {"id": "b"}]),
        ]
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(ValueError):
                training.options(request(**values))
        for names in ([], ["a.png", "../b.png"], training.filenames(RUN, 2)[::-1]):
            with self.assertRaises(ValueError):
                training.build(request(), RUN, names, catalog())
        with self.assertRaises(ValueError):
            training.filenames("../" + RUN, 2)

    def test_worker_compatibility_checks_before_upload(self):
        for name in catalog():
            inventory = catalog()
            del inventory[name]
            with self.assertRaisesRegex(ValueError, name):
                training.capabilities(inventory)
        with self.assertRaisesRegex(ValueError, "Google Drive"):
            graph(catalog(drive=False), backup=True)
        with self.assertRaisesRegex(ValueError, "底模"):
            graph(catalog(), checkpoint="missing.safetensors")
        for field, invalid in (("algorithm", [["LoHa"]]), ("optimizer", [["Adam"]]), ("seed", ["FLOAT"]),
                               ("new_required_input", ["MODEL"]), ("existing_lora", [["unexpected"]])):
            inventory = catalog()
            inventory["TrainLoraNode"]["input"]["required"][field] = invalid
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                training.capabilities(inventory)
        inventory = catalog()
        train_fields = inventory["TrainLoraNode"]["input"]["required"]
        del train_fields["bypass_mode"]
        self.assertNotIn("bypass_mode", graph(inventory)["train"]["inputs"])
        train_fields["rank"][1]["max"] = 8
        with self.assertRaisesRegex(ValueError, "rank"):
            graph(inventory, rank=16)
        inventory["TrainLoraNode"]["output"] = ["MODEL"]
        with self.assertRaisesRegex(ValueError, "输出"):
            training.capabilities(inventory)
        for node, metadata in (("TrainLoraNode", dict(is_input_list=False)),
                               ("TrainLoraNode", dict(output=None)),
                               ("H3LoRAInputs", dict(output_is_list=[True, False])),
                               ("H3SaveCharacterLoRA", dict(output_node=False))):
            inventory = catalog()
            inventory[node].update(metadata)
            with self.assertRaises(ValueError):
                graph(inventory)
        inventory = catalog()
        inventory["H3SaveCharacterLoRA"]["input"]["required"]["steps"][1]["min"] = 30
        with self.assertRaisesRegex(ValueError, "steps"):
            graph(inventory, steps=10)


class TestTrainingInputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        spec = importlib.util.spec_from_file_location("test_inputs", Path(__file__).parents[1] / "colab/lora_inputs.py")
        module = importlib.util.module_from_spec(spec)
        # Preserve the pixel identity across the numpy / torch conversion without
        # installing either GPU-side package in the workstation environment.
        self.pixels = []

        def array(image, dtype):
            self.pixels.append(image.getpixel((0, 0)))
            return MagicMock()

        fake = {"folder_paths": SimpleNamespace(get_input_directory=lambda: tmp.name),
                "numpy": SimpleNamespace(float32=float, array=array), "torch": MagicMock()}
        with patch.dict(sys.modules, fake):
            spec.loader.exec_module(module)
        self.node = module.NODE_CLASS_MAPPINGS["H3LoRAInputs"]()
        self.dataset = graph(catalog())["dataset"]["inputs"]["dataset"]
        self.paths = [self.root / f for f in training.filenames(RUN, 2)]
        for path, color in zip(self.paths, ("red", "blue")):
            Image.new("RGB", (768, 768), color).save(path)
        self.vae = MagicMock()
        self.vae.encode.side_effect = lambda _: self.pixels[-1]
        self.clip = SimpleNamespace(tokenize=lambda s: s, encode_from_tokens_scheduled=lambda s: [[s, {}]])

    def test_independent_latent_and_conditioning_per_image(self):
        result = self.node.encode(self.vae, self.clip, self.dataset)
        self.assertEqual(self.node.OUTPUT_IS_LIST, (True, True))
        self.assertEqual(result[0], [{"samples": (255, 0, 0)}, {"samples": (0, 0, 255)}])
        self.assertEqual(result[1], [[["fl0r_one person", {}]], [["fl0r_one person, in the greenhouse", {}]]])

    def test_only_this_runs_ordered_rgb_png_files_in_the_input_directory(self):
        for bad in ("[]", "{", self.dataset.replace(RUN, ".."), self.dataset.replace("_1.png", "_0.png"),
                    self.dataset.replace("h3train_", "../h3train_"), self.dataset.replace("768", "512")):
            with self.assertRaises(ValueError):
                self.node.encode(self.vae, self.clip, bad)
        first, second = self.paths
        first.unlink()
        first.symlink_to(second)
        with self.assertRaises(ValueError):
            self.node.encode(self.vae, self.clip, self.dataset)
        first.unlink()
        Image.new("RGBA", (768, 768)).save(first)
        with self.assertRaises(ValueError):
            self.node.encode(self.vae, self.clip, self.dataset)
        self.vae.encode.assert_not_called()
