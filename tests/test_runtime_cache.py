"""Checks for private Drive snapshots using offline, disposable local directories."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from colab import runtime_cache as cache, studio_runtime as runtime


class TestEnvironmentArchive(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "installer"
        self.source.mkdir()
        self.archive = self.root / "drive/worker.tar.gz"
        self.dest = self.root / "runtime"

    def test_venv_executes_after_restore_and_private_files_are_excluded(self):
        env = self.source / "env"
        exe = env / "bin/python"
        subprocess.run([sys.executable, "-m", "venv", "--copies", "--without-pip", "--system-site-packages", env],
                       check=True)
        (self.source / "link").symlink_to(exe)
        for path in ("source/input/image.png", ".git/config", "env/__pycache__/local.pyc"):
            f = self.source / path
            f.parent.mkdir(exist_ok=True, parents=True)
            f.write_bytes(b"PRIVATE")
        cache.save_tree(self.source, self.archive, "python-a", exclude=["source/input"])
        self.assertFalse(cache.restore_tree(self.archive, self.dest, "python-b"))
        self.assertFalse(self.dest.exists())
        shutil.rmtree(self.source)
        self.assertTrue(cache.restore_tree(self.archive, self.source, "python-a"))
        self.assertTrue((self.source / "link").samefile(exe))
        self.assertFalse((self.source / "source/input").exists())
        self.assertFalse((self.source / ".git").exists())
        self.assertFalse((env / "__pycache__").exists())
        prefix = subprocess.check_output([exe, "-c", "import sys; print(sys.prefix)"], text=True).strip()
        self.assertEqual(Path(prefix), env)
        with self.assertRaises(ValueError):
            cache.restore_tree(self.archive, self.source, "python-a")

    def test_modified_and_interrupted_snapshots_are_never_published(self):
        (self.source / "tool").write_text("working")
        cache.save_tree(self.source, self.archive, "a")
        original = self.archive.read_bytes()
        with patch("tarfile.TarFile.addfile", side_effect=OSError("full")), self.assertRaises(OSError):
            cache.save_tree(self.source, self.archive, "a")
        self.assertEqual(original, self.archive.read_bytes())
        self.assertFalse(list(self.archive.parent.glob("*.part")))
        self.archive.write_bytes(original[:-5])
        self.assertFalse(cache.restore_tree(self.archive, self.dest, "a"))
        # Changing mtime bytes in the gzip header leaves the tar readable.
        self.archive.write_bytes(original[:4] + bytes([original[4] ^ 1]) + original[5:])
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            cache.restore_tree(self.archive, self.dest, "a")
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".h3-restore-*")))

    def test_invalid_members_and_links_rejected_before_install(self):
        (self.source / "link").symlink_to(self.root / "external")
        with self.assertRaises(ValueError):
            cache.save_tree(self.source, self.archive, "a")
        for name, link in (("../escape", ""), ("/tmp/escape", ""), ("link", "../escape")):
            with self.subTest(name=name, link=link), tarfile.open(self.archive, "w:gz") as tar:
                info = tarfile.TarInfo(name)
                if link:
                    info.type = tarfile.SYMTYPE
                    info.linkname = link
                tar.addfile(info, io.BytesIO())
            self.archive.with_name(self.archive.name + ".json").write_text(json.dumps({
                "version": 1, "key": "a", "size": self.archive.stat().st_size,
                "sha256": hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            }))
            with self.assertRaises(ValueError):
                cache.restore_tree(self.archive, self.dest, "a")
            self.assertFalse(self.dest.exists())
            self.assertFalse((self.root / "escape").exists())

    def test_compatibility_key_includes_base_environment_pins_and_installer(self):
        with patch("importlib.metadata.distributions", return_value=[]):
            key = runtime.environment_key(self.root, {}, "a")
            self.assertNotEqual(key, runtime.environment_key(self.root, {"ComfyUI": "f"*40}, "a"))
            self.assertNotEqual(key, runtime.environment_key(self.root, {}, "b"))
            with patch("platform.machine", return_value="different"):
                self.assertNotEqual(key, runtime.environment_key(self.root, {}, "a"))
        for bad in ['{"unknown":"%s"}' % ("a"*40), "[]", '{"ComfyUI":"main"}']:
            with self.assertRaises(ValueError):
                runtime.parse_pins(bad)

    def test_unmanaged_directories_are_not_replaced(self):
        home = self.root / "h3-studio-runtime"
        home.mkdir()
        (home / "file").write_text("user")
        with patch.dict(sys.modules, {"h3_runtime_cache":cache}), patch("importlib.metadata.distributions", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "占用"):
                runtime.prepare(self.root, self.root / "drive", {}, "13.0", True, "a")
        self.assertEqual((home / "file").read_text(), "user")
