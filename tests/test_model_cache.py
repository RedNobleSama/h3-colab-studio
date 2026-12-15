"""Exercise the generated model cell with temporary weights, no Google services or network."""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from colab import build_notebook
from tests import test_sd_notebook


class TestPersistentModels(unittest.TestCase):
    def setUp(self):
        self.fx = test_sd_notebook.TestSDNotebook()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.local = self.fx.checkpoints / test_sd_notebook.XL
        self.cached = self.fx.cache / self.local.name
        self.content = self.local.name.encode()

    def install(self, **kwargs):
        flags = {"INSTALL_H3": False, "INSTALL_IMAGE": False, "USE_DRIVE_CACHE": True, "DRIVE_DIRECT": True}
        return self.fx.install(**{**flags, **kwargs})

    def test_direct_first_install_warm_reuse_and_force_verify(self):
        self.install()
        self.assertTrue(self.local.is_symlink())
        self.assertEqual(self.local.readlink(), self.cached)
        self.assertEqual(self.cached.read_bytes(), self.content)
        self.local.unlink()  # new runtime, no files on its ephemeral disk
        self.fx.downloads.clear()
        reads = []
        original = Path.open

        def track(path, *args, **kwargs):
            if path == self.cached:
                reads.append(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", track), patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            self.assertEqual(self.install()["needed"], 0)
            self.assertFalse(reads)
            self.assertTrue(self.local.is_symlink())
            self.install(VERIFY_DRIVE_MODELS=True)
            self.assertEqual(reads, [self.cached])
        self.assertFalse(self.fx.downloads)

    def test_legacy_cache_and_changed_content(self):
        self.fx.cache.mkdir(parents=True)
        self.cached.write_bytes(self.content)
        self.install()
        self.assertFalse(self.fx.downloads)
        stamp = self.cached.stat()
        self.cached.write_bytes(b"?" * len(self.content))
        os.utime(self.cached, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000))
        self.install()
        self.assertEqual(len(self.fx.downloads), 1)
        self.assertEqual(self.local.read_bytes(), self.content)
        self.assertTrue(self.local.is_symlink())
        self.assertEqual(len(list(self.fx.cache.glob("*.previous"))), 1)
        self.cached.unlink()
        self.install()
        self.assertEqual(len(self.fx.downloads), 2)
        self.assertEqual(self.local.read_bytes(), self.content)

    def test_switch_away_from_direct_cache_never_writes_through_link(self):
        self.install()
        self.fx.downloads.clear()
        self.install(DRIVE_DIRECT=False)
        self.assertFalse(self.local.is_symlink())
        self.assertFalse(self.fx.downloads)
        self.local.write_bytes(b"invalid")
        self.assertEqual(self.cached.read_bytes(), self.content)
        self.install()
        self.assertTrue(self.local.is_symlink())
        self.install(USE_DRIVE_CACHE=False, DRIVE_DIRECT=False)
        self.assertFalse(self.local.is_symlink())
        self.assertEqual(self.cached.read_bytes(), self.content)

    def test_drive_error_or_untrusted_link_preserves_existing_data(self):
        self.fx.cache.mkdir(parents=True)
        other = self.fx.root / "other"
        other.write_bytes(b"private")
        self.cached.symlink_to(other)
        self.install()
        self.assertEqual(other.read_bytes(), b"private")
        self.assertTrue(self.cached.is_symlink())
        self.assertFalse(self.local.is_symlink())
        self.cached.unlink()
        self.local.unlink()
        with patch("shutil.copyfile", side_effect=OSError("Drive quota")):
            self.install()
        self.assertFalse(self.cached.exists())
        self.assertEqual(self.local.read_bytes(), self.content)
        self.assertFalse(self.local.is_symlink())
        self.assertFalse(list(self.fx.cache.iterdir()))

    def test_direct_falls_back_to_local_copy_if_linking_fails(self):
        self.fx.cache.mkdir(parents=True)
        self.cached.write_bytes(self.content)
        with patch.object(Path, "symlink_to", side_effect=OSError("not supported")):
            self.install()
        self.assertFalse(self.fx.downloads)
        self.assertFalse(self.local.is_symlink())
        self.assertEqual(self.local.read_bytes(), self.content)

    def test_persistent_environment_uses_drive_and_passes_lipsync_cache(self):
        cell = build_notebook.CELLS[2]
        with patch.dict(cell, source="_H3_DRIVE_ACTIVE = True\n" + cell["source"]), patch("subprocess.run") as run:
            state = self.install(USE_DRIVE_CACHE=False, INSTALL_LATENTSYNC=True)
        self.assertTrue(state["USE_DRIVE_CACHE"])
        self.assertTrue(self.local.is_symlink())
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["H3_LATENTSYNC_CACHE"], str(self.fx.cache.parent / "latentsync"))
