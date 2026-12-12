"""Isolate paths even when studio modules have already been imported."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from h3_studio import cli, config, jobs, rewriter, server


class StudioTestCase(unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory(prefix="h3_studio_test_")
        self.addCleanup(tmp.cleanup)
        self.data_dir = root = Path(tmp.name)
        paths = {
            "DATA_DIR": root,
            "LIBRARY_DIR": root / "library",
            "THUMBS_DIR": root / "library" / "thumbs",
            "OUTPUTS_DIR": root / "outputs",
            "GUIDES_CACHE_DIR": root / "guides_cache",
            "TMP_DIR": root / "tmp",
            "CONFIG_PATH": root / "config.json",
            "SECRETS_PATH": root / "secrets.json",
            "JOBS_PATH": root / "jobs.json",
            "ASSETS_PATH": root / "library" / "assets.json",
            "STATS_PATH": root / "stats.json",
        }
        env = patch.dict(os.environ, H3_STUDIO_DATA=str(root), H3_STUDIO_SECRETS=str(paths["SECRETS_PATH"]))
        env.start()
        self.addCleanup(env.stop)
        for module in (config, jobs, rewriter, cli, server):
            overrides = {k: v for k, v in paths.items() if hasattr(module, k)}
            if overrides:
                patched = patch.multiple(module, **overrides)
                patched.start()
                self.addCleanup(patched.stop)
        config.ensure_dirs()
