"""Test exactly what will be committed, with an isolated install and no user data."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "h3-colab-studio"


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def smoke_installed() -> None:
    import http.client
    import importlib.metadata
    import re
    import threading
    from http.server import ThreadingHTTPServer
    import h3_studio
    from h3_studio import config, server

    if not Path(h3_studio.__file__).is_relative_to(Path.cwd() / "installed"):
        raise RuntimeError("Unexpected install path")
    if h3_studio.__version__ != importlib.metadata.version(PACKAGE):
        raise RuntimeError("The CLI and wheel versions differ")
    config.ensure_dirs()
    with ThreadingHTTPServer(("127.0.0.1", 0), server.StudioHandler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        client = http.client.HTTPConnection(*httpd.server_address, timeout=10)

        def read(path: str) -> bytes:
            client.request("GET", path)
            response = client.getresponse()
            data = response.read()
            if response.status != 200 or not data:
                raise RuntimeError(f"Cannot load {path}")
            return data

        try:
            paths = re.findall(r'(?:src|href)="(/static/[^"]+)"', read("/").decode())
            if "/static/app.js" not in paths:
                raise RuntimeError("Missing Studio entry point")
            for path in [*paths, "/api/config", "/api/jobs"]:
                read(path)
            print(f"Installed v{h3_studio.__version__} loaded {len(paths)} web resources")
        finally:
            client.close()
            httpd.shutdown()
            thread.join()


def verify(tmp: Path) -> None:
    revision = git("write-tree")
    files = git("ls-tree", "-r", "--name-only", revision).splitlines()
    allowed = {".github", ".gitignore", "h3", "colab", "h3_studio", "tests", "tools",
               "pyproject.toml", "README.md", "CHANGELOG.md", "ROADMAP.md"}
    for file in files:
        path = Path(file)
        if path.parts[0] not in allowed or path.name in ("secrets.json", ".env") or "data" in path.parts:
            raise RuntimeError(f"Review unexpected release file: {file}")
    extra = git("ls-files", "--others", "--exclude-standard", "--", "h3_studio", "tests", "colab", "tools")
    if extra:
        raise RuntimeError(f"Review untracked source or test files before packaging: {extra}")
    source, archive = tmp / PACKAGE, tmp / f"{PACKAGE}.zip"
    git("archive", "--format=zip", f"--prefix={PACKAGE}/", f"--output={archive}", revision)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(tmp)
    source.joinpath("h3").chmod(0o755)
    env = dict(os.environ, H3_STUDIO_DATA=str(tmp / "data"), H3_STUDIO_SECRETS=str(tmp / "keys.json"),
               PYTHONPATH="", PYTHONDONTWRITEBYTECODE="1", PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1")

    def run(*args, cwd=source):
        subprocess.run(args, cwd=cwd, env=env, check=True)

    print(f"Testing tree {revision} ({len(files)} files)", flush=True)
    run("./h3", "--version")
    for script in sorted(source.glob("h3_studio/static/*.js")):
        run("node", "--check", script)
    run("node", "--test", "--test-reporter=dot", *sorted(source.glob("tests/*.test.js")))
    notebooks = {p: p.read_bytes() for p in source.glob("colab/*.ipynb")}
    run(sys.executable, "colab/build_notebook.py")
    if not notebooks or any(p.read_bytes() != raw for p, raw in notebooks.items()):
        raise RuntimeError("Regenerate and stage the Colab notebooks")
    pip = [sys.executable, "-m", "pip"]
    run(*pip, "wheel", "--no-build-isolation", "--no-deps", "-q", "-w", tmp, ".")
    wheel, = tmp.glob("*.whl")
    with zipfile.ZipFile(wheel) as package:
        missing = {f for f in files if f.startswith("h3_studio/")} - set(package.namelist())
        if missing:
            raise RuntimeError(f"Missing wheel files: {sorted(missing)}")
    run(*pip, "install", "--no-deps", "-q", "--target", tmp / "installed", wheel, cwd=tmp)
    env["PYTHONPATH"] = str(tmp / "installed")
    run(sys.executable, source / "tools/verify_release.py", "--installed", cwd=tmp)
    env["PYTHONPATH"] = ""
    run(sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q")
    if git("write-tree") != revision:
        raise RuntimeError("The staged snapshot changed during verification")
    dest = ROOT / "dist" / archive.name
    dest.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
        staging = Path(out.name)
        try:
            with archive.open("rb") as stream:
                shutil.copyfileobj(stream, out)
            out.close()
            staging.replace(dest)
        finally:
            staging.unlink(missing_ok=True)
    print(f"Verified {dest.name}  SHA256 {hashlib.sha256(dest.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--installed"]:
        smoke_installed()
    else:
        with tempfile.TemporaryDirectory(prefix="h3-release-") as directory:
            verify(Path(directory))
