"""Build or restore a private, versioned Colab worker installation."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import sysconfig

REPOS = {
    "ComfyUI": "https://github.com/Comfy-Org/ComfyUI.git",
    "minimax-h3-audio-t8": "https://github.com/T8mars/comfyui-minimax-h3-audio-T8",
    "comfyui-SelfLift": "https://github.com/facok/comfyui-SelfLift",
    "ComfyUI-H3-Motion-Context": "https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context",
}
CLOUDFLARED = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"


def parse_pins(text):
    pins = json.loads(text or "{}")
    if (not isinstance(pins, dict) or set(pins) - REPOS.keys() or
            any(not isinstance(v, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", v) for v in pins.values())):
        raise ValueError("请填写已知仓库名称和完整 commit SHA 组成的 JSON 对象。")
    return {k: v.lower() for k, v in pins.items()}


def resolve_drive_root(drive_base, drive_dir="h3-colab"):
    """Validate and resolve a private relative folder under Google Drive MyDrive."""
    raw = str(drive_dir or "").strip()
    if not raw or raw.startswith("/") or "\\" in raw:
        raise ValueError("Google Drive 目录请填写相对路径，例如 h3-colab。")
    raw = raw.strip("/")
    parts = Path(raw).parts
    if not parts or any(p in ("", ".", "..") or ":" in p for p in parts):
        raise ValueError("Google Drive 目录不能包含绝对路径或 ..。")
    base = Path(drive_base)
    if base.is_symlink():
        raise OSError("Google Drive 根目录不可为软链接。")
    target = base
    for part in parts:
        target = target / part
        if target.is_symlink():
            raise OSError(f"Google Drive 目录不可为软链接：{target}")
    target.mkdir(parents=True, exist_ok=True)
    return target


def environment_key(home, pins, installer):
    # Key only on Python/ABI/architecture invariants, install path, pinned repos,
    # and installer id so routine Colab bumps to unrelated preinstalled packages
    # do not force a full reinstall. probe() still verifies CUDA 13 & core deps.
    py_abi = f"{sys.version_info.major}.{sys.version_info.minor}"
    libc = (platform.libc_ver()[0] or "")
    base = [py_abi, sys.executable, sysconfig.get_config_var("SOABI"), platform.machine(),
            libc, str(home.resolve()), pins, installer]
    return hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()


def clone_sources(comfy, pins):
    revisions = {}
    for name, url in REPOS.items():
        dest = comfy if name == "ComfyUI" else comfy / "custom_nodes" / name
        git = ["git", "-C", str(dest)]
        revision = pins.get(name)
        if not dest.exists():
            subprocess.run(["git", "clone", "--depth", "1", url, str(dest)], check=True)
        elif not revision:
            subprocess.run([*git, "pull", "--ff-only"], check=False)
        if revision:
            subprocess.run([*git, "fetch", "--depth", "1", "origin", revision], check=True)
            subprocess.run([*git, "checkout", "--detach", revision], check=True)
        revisions[name] = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    return revisions


def install_deps(python, comfy, cuda):
    pip = [str(python), "-m", "pip", "install", "-q", "--no-cache-dir"]
    if not (cuda or "").startswith("13"):
        print("安装 CUDA 13 版 PyTorch…")
        subprocess.run([*pip, "--upgrade", "torch", "torchvision", "torchaudio",
                        "--index-url", "https://download.pytorch.org/whl/cu130"], check=True)
    subprocess.run([*pip, "-r", str(comfy / "requirements.txt"), "huggingface_hub", "hf_xet"], check=True)


def probe(python, comfy):
    result = subprocess.run([str(python), "-E", "-s", "-c", """
import torch, torchvision, torchaudio, huggingface_hub, safetensors, comfy, aiohttp
if not (torch.version.cuda or '').startswith('13') or not torch.cuda.is_available():
    raise RuntimeError('需要可用的 CUDA 13 PyTorch 和 GPU')
print(torch.__version__, torch.version.cuda, torch.cuda.get_device_name(0))
"""], cwd=comfy, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("ComfyUI 环境自检失败，请检查 GPU 和依赖。\n" + result.stderr[-600:])
    print("ComfyUI PyTorch:", result.stdout.strip())


def _valid(home, key, pins):
    try:
        if not (home / "ready.json").is_file():
            return False
        info = json.loads((home / "ready.json").read_text())
        if not isinstance(info, dict) or info.get("key") != key:
            return False
        revisions = parse_pins(json.dumps(info.get("revisions")))
        if set(revisions) != REPOS.keys() or not pins.items() <= revisions.items():
            return False
        source = home / "source"
        nodes = (source / "custom_nodes" / n for n in REPOS if n != "ComfyUI")
        if not (source / "main.py").is_file() or not all(node.is_dir() for node in nodes):
            return False
        if not os.access(home / "cloudflared", os.X_OK):
            return False
        probe(home / "env/bin/python", source)
        return True
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"⚠️ 已缓存的环境未通过检查，将重新准备。{exc}")
        return False


def _create(home, key, pins, cuda):
    # This is a clean installation area, not the live server directory.
    source = home / "source"
    revisions = clone_sources(source, pins)
    subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--copies",
                    "--without-pip", str(home / "env")], check=True)
    python = home / "env/bin/python"
    install_deps(python, source, cuda)
    subprocess.run(["wget", "-q", "-O", str(home / "cloudflared"), CLOUDFLARED], check=True)
    (home / "cloudflared").chmod(0o755)
    probe(python, source)
    (home / "ready.json").write_text(json.dumps(dict(key=key, revisions=revisions)))


def _activate(root, home, revisions, key, force):
    # A separate runnable copy keeps inputs, generated files, custom nodes and
    # authentication data completely outside of the cached source tree.
    target = root / "ComfyUI"
    marker = ".h3-managed-source"
    if target.exists() and not (target / marker).is_file():
        target = root / "H3-Persistent-ComfyUI"
    if target.is_symlink() or (target.exists() and not (target / marker).is_file()):
        raise RuntimeError("ComfyUI 目录已被其他安装占用，请检查 /content 中的目录。")
    stamp = json.dumps([key, revisions], sort_keys=True)
    if force or not (target / "main.py").is_file() or (target / marker).read_text() != stamp:
        target.mkdir(exist_ok=True)
        (target / marker).write_text("")
        shutil.copytree(home / "source", target, dirs_exist_ok=True, symlinks=True,
                        ignore=_source_ignore(home / "source"))
        (target / marker).write_text(stamp)
    # The notebook's own lightweight model helpers may need packages from the
    # overlay. ComfyUI itself always starts via the isolated interpreter.
    site = home / "env/lib" / ("python%d.%d" % sys.version_info[:2]) / "site-packages"
    if str(site) not in sys.path:
        sys.path.append(str(site))
    return target, home / "env/bin/python", home / "cloudflared", revisions


def _source_ignore(source):
    def ignore(directory, names):
        skip = {".git", "__pycache__"}
        if Path(directory) == source:
            skip.update({"models", "input", "output", "user", "temp"})
        return skip
    return ignore


def _cache_miss(archive, key):
    """Give a hint only. Restore always performs its own full validation."""
    if not archive.is_file():
        return "Drive 上没有环境备份，首次使用或备份已移走"
    index = archive.with_name(archive.name + ".json")
    try:
        if not index.is_symlink() and index.stat().st_size <= 32768:
            meta = json.loads(index.read_text(encoding="utf8"))
            if isinstance(meta, dict) and meta.get("key") and meta["key"] != key:
                return "Colab 基础环境、节点固定版本、安装路径或安装程序已变化"
    except (OSError, ValueError):
        pass
    return "Drive 环境索引缺失、损坏或与备份大小不符"


def prepare(root, cache, pins, cuda, rebuild, installer, *, report=None):
    report = {} if report is None else report
    if cache is None:
        report.update(action="install", reason="未启用环境持久化，下次可开启 PERSIST_STUDIO")
        comfy = root / "ComfyUI"
        if (comfy / ".h3-managed-source").exists():
            comfy = root / "H3-Classic-ComfyUI"
        revisions = clone_sources(comfy, pins)
        install_deps(sys.executable, comfy, cuda)
        probe(sys.executable, comfy)
        return comfy, Path(sys.executable), root / "cloudflared", revisions

    # Avoid pickling the notebook or copying Colab's entire system Python.
    from h3_runtime_cache import restore_tree, save_tree, snapshot_info
    home = root / "h3-studio-runtime"
    key = environment_key(home, pins, installer)
    archive = cache / "worker.tar.gz"
    marker = ".h3-install"
    if home.is_symlink() or (home.exists() and not (home / marker).is_file()):
        raise RuntimeError("本机环境目录被占用，未覆盖已有文件。")
    local = not rebuild and _valid(home, key, pins)
    created = False
    if local:
        report.update(action="local", reason="当前实例环境自检通过")
        print("✅ 沿用当前实例的 Python 环境和节点，跳过安装。")
    else:
        # Only replace the disposable installer-owned directory. The user's
        # images, model directory, running workspace and Drive are separate.
        if home.exists():
            shutil.rmtree(home)
        hit = False
        reason = "已勾选 REBUILD_ENV，完成后请取消勾选"
        if not rebuild:
            try:
                print("正在检查 Drive 环境缓存…")
                if restore_tree(archive, home, key):
                    hit = (home / marker).is_file() and _valid(home, key, pins)
                    reason = "备份恢复后未通过运行检查"
                else:
                    reason = _cache_miss(archive, key)
            except (OSError, ValueError) as exc:
                reason = "备份读取或完整性校验失败，请检查 Drive 挂载和剩余空间"
                print(f"⚠️ 环境缓存不可用，将重新安装。{exc}")
        if hit:
            report.update(action="restore", reason="Drive 环境匹配并通过自检")
            print("✅ 已从 Drive 恢复环境、ComfyUI 节点和隧道程序，跳过 Git 和 pip。")
        else:
            report.update(action="install", reason=reason)
            print(f"[环境] {reason}")
            if home.exists():
                shutil.rmtree(home)
            home.mkdir()
            (home / marker).touch()
            print("正在创建环境，首次运行或 Colab 基础环境变化时需要安装。")
            _create(home, key, pins, cuda)
            created = True
    try:
        if created or (local and not snapshot_info(archive, key)):
            print("正在将环境写入私人 Drive，模型缓存单独保存…")
            save_tree(home, archive, key, exclude=("source/models", "source/input", "source/output",
                                                   "source/user", "source/temp"))
            report["backup"] = "saved"
            print(f"✅ 已保存环境 {archive.stat().st_size / 2**30:.2f} GiB。")
    except (OSError, ValueError) as exc:
        report["backup"] = "failed"
        print(f"⚠️ 环境未能备份到 Drive，当前实例仍可使用。请检查空间和挂载。{exc}")
    revisions = json.loads((home / "ready.json").read_text())["revisions"]
    return _activate(root, home, revisions, key, force=not local)
