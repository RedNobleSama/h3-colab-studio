"""Offline tests for the notebook's adapter node, Drive backup and chunked reinstallation."""
import asyncio
from contextlib import nullcontext
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from colab import build_notebook, lora_export as export, lora_install as install
from tests import test_sd_notebook


class Tensor:
    def __init__(self, shape):
        self.shape = shape

    def detach(self):
        return self

    def to(self, *, device, copy):
        assert device == "cpu" and copy
        return self

    def contiguous(self):
        return self

    def get_shape(self):
        return self.shape


class HeaderError(Exception):
    pass


def save_file(tensors, path, *, metadata):
    body = {"metadata": metadata, "weights": {name: t.shape for name, t in tensors.items()}}
    Path(path).write_text(json.dumps(body))


def safe_open(path, **kwargs):
    try:
        data = json.loads(Path(path).read_bytes())
        meta, weights = data["metadata"], data["weights"]
    except (KeyError, ValueError) as exc:
        raise HeaderError() from exc
    return nullcontext(SimpleNamespace(
        keys=weights.keys, metadata=lambda: meta, get_slice=lambda name: Tensor(weights[name])))


class TestLoRAExport(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = self.root = Path(temp.name)
        self.models = root / "models"
        self.outputs = root / "output"
        self.drive = root / "drive"
        for engine in export.ENGINES:
            (self.drive / engine).mkdir(parents=True)
        modules = {
            "folder_paths": SimpleNamespace(models_dir=str(self.models), get_output_directory=lambda: str(self.outputs),
                                            get_input_directory=lambda: str(self.root / "input")),
            "safetensors": SimpleNamespace(SafetensorError=HeaderError, safe_open=safe_open),
            "safetensors.torch": SimpleNamespace(save_file=save_file),
        }
        for factory in (patch.dict(sys.modules, modules), patch.dict(os.environ, H3_CHARACTER_LORA_DRIVE=str(self.drive))):
            factory.start()
            self.addCleanup(factory.stop)
        self.opts = dict(name="Xiao_Lan", engine="sdxl", run_id="abc1" * 8, trigger="lan7x",
                         checkpoint="test/base.safetensors", steps=150, rank=8)
        self.filename = f"Xiao_Lan_{self.opts['run_id']}.safetensors"
        self.output = self.outputs / "H3LoRA" / self.filename
        self.model = self.models / "loras" / "sdxl" / self.filename
        self.copy = self.drive / "sdxl" / self.filename
        self.weights = {"adapter.lora_down.weight": Tensor([8, 12]), "adapter.lora_up.weight": Tensor([16, 8]),
                        "adapter.alpha": Tensor([]), "layer.diff_b": Tensor([4])}
        self.node = export.H3SaveCharacterLoRA()

    def save(self, backup=True, **kw):
        return self.node.save(self.weights, backup=backup, **dict(self.opts, **kw))["ui"]

    def test_local_output_metadata_and_drive_restore(self):
        self.assertTrue(self.node.INPUT_TYPES()["required"]["backup"][1]["default"])
        info = self.save()
        self.assertEqual(info["files"], [{"filename": self.filename, "subfolder": "H3LoRA", "type": "output"}])
        self.assertEqual(info["lora_name"], ["sdxl/" + self.filename])
        self.assertEqual(info["drive_saved"], [True])
        self.assertEqual(info["warning"], [""])
        checksum = hashlib.sha256(self.model.read_bytes()).hexdigest()
        self.assertEqual(info["sha256"], [checksum])
        self.assertEqual(self.output.read_bytes(), self.model.read_bytes())
        self.assertEqual(self.output.read_bytes(), self.copy.read_bytes())
        meta = json.loads(self.model.read_bytes())["metadata"]
        self.assertEqual(meta, {"h3_" + key: str(value) for key, value in self.opts.items()})
        with self.assertRaises(FileExistsError):
            self.save()
        self.model.unlink()
        (self.drive / "sd15" / self.filename).write_bytes(self.copy.read_bytes())  # wrong base
        (self.drive / "sdxl" / "bad.safetensors").write_bytes(b"invalid")
        (self.drive / "sdxl" / "unfinished.part").write_bytes(b"a")
        self.assertEqual(export.restore_from_drive(self.drive, self.models), (1, 2))
        self.assertEqual(self.output.read_bytes(), self.model.read_bytes())
        self.assertEqual(export.restore_from_drive(self.drive, self.models), (0, 3))

    def test_drive_is_optional_and_cannot_replace_existing_backups(self):
        self.copy.write_bytes(b"other")
        info = self.save()
        self.assertEqual(self.copy.read_bytes(), b"other")
        self.assertTrue(self.model.is_file())
        self.assertFalse(list(self.drive.rglob("*.part")))
        self.assertEqual(info["drive_saved"], [False])
        self.assertIn("Drive", info["warning"][0])
        os.environ.pop("H3_CHARACTER_LORA_DRIVE")
        self.assertFalse(self.node.INPUT_TYPES()["required"]["backup"][1]["default"])
        self.assertIn("Drive", self.save(name="second")["warning"][0])
        self.assertEqual(self.save(name="third", backup=False)["warning"], [""])

    def test_invalid_input_and_partial_model_never_published(self):
        for key, value in (("engine", "../sdxl"), ("name", "../name"), ("run_id", "0" * 31),
                           ("checkpoint", "folder/../x.safetensors"), ("trigger", "bad word"), ("rank", 7)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.save(**{key: value})
        with patch("os.link", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.save()
        self.weights["adapter.lora_up.weight"] = Tensor([16, 12])
        with self.assertRaises(ValueError):
            self.save()
        del self.weights["adapter.lora_up.weight"]
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse(list(self.root.rglob("*.safetensors")))
        self.assertFalse(list(self.root.rglob("*.part")))

    def params(self, data, **overrides):
        query = {k: self.opts[k] for k in ("engine", "name", "run_id")}
        return dict(query, total=str(len(data)), sha256=hashlib.sha256(data).hexdigest(), offset="0") | overrides

    def test_ordered_chunks_replace_stale_upload_but_not_finished_model(self):
        info = self.save(backup=False)
        data = self.output.read_bytes()
        query = self.params(data)
        target = self.root / "new_runtime"
        model = target / "loras" / "sdxl" / self.filename
        with patch.object(install, "CHUNK", 128):
            def part(offset, content):
                query["offset"] = str(offset)
                return install.store_chunk(target, install.parse_chunk(query), content)
            with self.assertRaises(install.Conflict):
                part(128, data[128:256])
            part(0, b"x" * 128)
            for offset in range(0, len(data), 128):
                self.assertFalse(model.exists())
                result = part(offset, data[offset:offset + 128])
                if offset + 128 < len(data):
                    self.assertEqual(result, {"ok": True, "received": offset + 128})
            self.assertEqual(result, {"ok": True, "lora_name": info["lora_name"][0]})
            self.assertEqual(model.read_bytes(), data)
            self.assertEqual(part(0, data[:128]), result)
            query["sha256"] = "0" * 64
            with self.assertRaises(install.Conflict):
                part(0, data[:128])
            self.assertEqual(model.read_bytes(), data)
            self.assertFalse(list(target.rglob("*.part")))

    def test_refuse_corrupt_chunks_and_invalid_targets(self):
        self.save(backup=False)
        data = self.output.read_bytes()
        for bad in ({"offset": "2"}, {"name": "a/b"}, {"engine": "."}, {"extra": "bad"},
                    {"run_id": "x"}, {"total": str(1024**3 + 1)}, {"sha256": "wrong"}):
            with self.assertRaises(ValueError):
                install.parse_chunk(self.params(data, **bad))
        target = self.root / "new_runtime"
        for bad, overrides in [(data, {"sha256": "0" * 64}), (data, {"engine": "sd15"}),
                               (data, {"name": "incorrect"}), (b"some-other-file", {})]:
            args = install.parse_chunk(self.params(bad, **overrides))
            with self.assertRaises(ValueError):
                install.store_chunk(target, args, bad)
        self.assertFalse(list(target.rglob("*.part")))
        self.assertFalse(list(target.rglob("*.safetensors")))

    def test_packaged_nodes_and_route_only_enabled_when_protected(self):
        self.save(backup=False)
        data = self.output.read_bytes()
        self.model.unlink()
        for file, source in build_notebook.WORKER_FILES.items():
            (self.root / file).write_text(source)
        handlers, readers = {}, {}
        routes = SimpleNamespace(post=lambda route: lambda fn: handlers.setdefault(route, fn),
                                 get=lambda route: lambda fn: readers.setdefault(route, fn))
        server = SimpleNamespace(routes=routes, app=SimpleNamespace(middlewares=[]))
        modules = {
            "server": SimpleNamespace(PromptServer=SimpleNamespace(instance=server)),
            "aiohttp": SimpleNamespace(web=SimpleNamespace(middleware=lambda fn: fn,
                                                           json_response=lambda d, status=200: (status, d))),
            "torch": SimpleNamespace(), "numpy": SimpleNamespace(),
        }
        for protected in (False, True):
            spec = importlib.util.spec_from_file_location("test_worker", self.root / "__init__.py")
            mod = importlib.util.module_from_spec(spec)
            with patch.dict(sys.modules, modules | {"test_worker": mod}), patch.dict(
                    os.environ, H3_AUTH_SHA256="a" * 64 if protected else ""):
                spec.loader.exec_module(mod)
                if not protected:
                    self.assertFalse(handlers)
                    self.assertFalse(readers)
                    self.assertFalse(mod.NODE_CLASS_MAPPINGS)
                    continue
                self.assertIn("/h3/cloud/series", handlers)
                self.assertIn("/h3/cloud/series", readers)
                self.assertEqual(set(mod.NODE_CLASS_MAPPINGS), {"H3SaveCharacterLoRA", "H3LoRAInputs"})
                self.assertEqual(len(server.app.middlewares), 1)

                async def blocks(size):
                    yield data[:10]
                    yield data[10:]

                req = SimpleNamespace(query=self.params(data), content=SimpleNamespace(iter_chunked=blocks),
                                      headers={}, content_length=len(data), content_type="application/octet-stream")
                route = handlers["/h3/lora/install"]
                status, result = asyncio.run(route(req))
                self.assertEqual((status, result["ok"]), (200, True))
                self.assertEqual(self.model.read_bytes(), data)
                req.content_type = "text/plain"
                self.assertEqual(asyncio.run(route(req))[0], 400)

    def test_drive_checkbox_is_independent_of_base_cache(self):
        fixture = test_sd_notebook.TestSDNotebook()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.assertIsNone(fixture.install(USE_DRIVE_CACHE=False, USE_DRIVE_LORAS=False, BACKUP_OUTPUTS_TO_DRIVE=False)["LORA_DRIVE"])
        state = fixture.install(USE_DRIVE_CACHE=False, USE_DRIVE_LORAS=True, BACKUP_OUTPUTS_TO_DRIVE=False)
        self.assertIsNone(state["CACHE"])
        self.assertTrue(export.drive_ready(state["LORA_DRIVE"]))
        self.assertEqual(state["LORA_DRIVE"].name, "loras")
        self.assertEqual(state["LORA_DRIVE"].parent.name, "h3-colab")
