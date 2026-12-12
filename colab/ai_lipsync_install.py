"""Opt-in Colab installer for ByteDance LatentSync 1.6. Run before starting ComfyUI."""
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path("/content/h3-latentsync-1.6")
REPO = ROOT / "repo"
PYTHON = ROOT / ".venv/bin/python"
REVISION = "a229c3948406bc2cf6eaf4873e662e70c6a04746"
UV = "uv==0.8.22"
PY_VERSION = "3.10"
CONSTRAINTS = "numpy==1.26.4\nsetuptools<80\ncython<3.1\n"
# Inference subset of the pinned upstream requirements. The PyPI torch 2.5.1
# Linux wheels bring their own CUDA 12 libraries, separate from ComfyUI.
REQUIREMENTS = """
torch==2.5.1 torchvision==0.20.1 diffusers==0.32.2 transformers==4.48.0
decord==0.6.0 accelerate==0.26.1 einops==0.7.0 omegaconf==2.3.0
opencv-python-headless==4.9.0.80 librosa==0.10.1 ffmpeg-python==0.2.0
imageio==2.31.1 imageio-ffmpeg==0.5.1 huggingface-hub==0.30.2
numpy==1.26.4 kornia==0.8.0 insightface==0.7.3 onnxruntime-gpu==1.21.0
DeepCache==0.1.1 albumentations==1.4.3 more-itertools setuptools<80
""".split()
FACE_DIR = "checkpoints/auxiliary/models/buffalo_l"
FACE_WEIGHTS = {
    "det_10g.onnx": "5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91",
    "2d106det.onnx": "f001b856447c413801ef5c42091ed0cd516fcd21f2d6b79635b1e733a7109dbf",
}
MODELS = [
    ("ByteDance/LatentSync-1.6", "c42c7e6c8e9c213626389fa7d9a3c444b8536353", "checkpoints", {
        "latentsync_unet.pt": "0a478e89eb660f82da4c35dbdde8a5adfb27f99d1b4e50edd03729e1e98316d3",
        "whisper/tiny.pt": "65147644a518d12f04e32d6f3b26facc3f8dd46e5390956a9424a650c0ce22b9",
    }),
    ("stabilityai/sd-vae-ft-mse", "31f26fdeee1355a5c34592e401dd41e45d25a493", "stabilityai/sd-vae-ft-mse", {
        "config.json": "92d3dfb746fca211a2c9e019e285f8597412211728dce3c5bcf4eda0f2d62e7e",
        "diffusion_pytorch_model.safetensors": "a1d993488569e928462932c8c38a0760b874d166399b14414135bd9c42df5815",
    }),
]


def _verified(path, checksum):
    if path.is_symlink() or not path.is_file() or not path.stat().st_size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024**2), b""):
            digest.update(block)
    return digest.hexdigest() == checksum


def _cache():
    raw = os.environ.get("H3_LATENTSYNC_CACHE")
    if not raw:
        return None
    path = Path(raw)
    try:
        if not path.is_absolute() or path.is_symlink():
            raise ValueError("缓存目录无效")
        path.mkdir(parents=True, exist_ok=True)
        return path
    except (OSError, ValueError):
        print("⚠️ LatentSync 缓存目录不可用，继续使用本机安装。")
        return None


def _copy_verified(src, dst, checksum):
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, suffix=".part", delete=False) as f:
        tmp = Path(f.name)
    try:
        shutil.copyfile(src, tmp)
        if not _verified(tmp, checksum):
            raise ValueError("权重校验失败")
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)


def _sync_weight(cache, path, checksum, *, backup=False):
    """Only fixed paths from the model manifests can be copied to or from Drive."""
    if cache is None:
        return False
    try:
        cached = cache / "models" / path.relative_to(REPO)
        if cached.is_symlink() or not cached.resolve().is_relative_to(cache.resolve()):
            raise ValueError("缓存路径无效")
        if backup:
            if not _verified(cached, checksum):
                _copy_verified(path, cached, checksum)
        elif cached.is_file():
            _copy_verified(cached, path, checksum)
        else:
            return False
        return True
    except (OSError, ValueError):
        print(f"⚠️ LatentSync 权重缓存不可用，将使用已校验的原始模型。文件 {path.name}")
        return False


def _install_models():
    cache = _cache()
    restored = set()

    def available(path, checksum):
        if _verified(path, checksum):
            return True
        if _sync_weight(cache, path, checksum):
            restored.add(path)
            return True
        return False

    def record(path, checksum):
        if path not in restored:
            _sync_weight(cache, path, checksum, backup=True)
        manifest[path.relative_to(REPO).as_posix()] = path.stat().st_size

    manifest = {}
    for source, revision, folder, files in MODELS:
        for name, checksum in files.items():
            path = REPO / folder / name
            if not available(path, checksum):
                from huggingface_hub import hf_hub_download
                hf_hub_download(source, name, revision=revision, local_dir=REPO / folder,
                                force_download=path.exists())
                if not _verified(path, checksum):
                    raise RuntimeError(f"LatentSync 权重校验失败，请重跑 ②。文件 {name}")
            record(path, checksum)

    # Only detection and 106-point landmarks are used. Keep unrelated models
    # out of the worker. InsightFace pretrained weights are for research only.
    destination = REPO / FACE_DIR
    destination.mkdir(parents=True, exist_ok=True)
    missing = {name: sha for name, sha in FACE_WEIGHTS.items() if not available(destination / name, sha)}
    if missing:
        url = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
        with tempfile.TemporaryFile() as data:
            with urllib.request.urlopen(url, timeout=120) as response:
                shutil.copyfileobj(response, data)
            with zipfile.ZipFile(data) as archive:
                for name, sha in missing.items():
                    weight = archive.read(name)
                    if hashlib.sha256(weight).hexdigest() != sha:
                        raise RuntimeError(f"InsightFace 权重校验失败，请重跑 ②。文件 {name}")
                    (destination / name).write_bytes(weight)
    for name, checksum in FACE_WEIGHTS.items():
        record(destination / name, checksum)
    if restored:
        print(f"[Drive] 恢复 {len(restored)} 个 LatentSync 权重文件。")
    return manifest


def _environment_key():
    # The venv contains absolute script shebangs pointing to the fixed Colab root.
    spec = [1, str(ROOT), platform.system(), platform.machine(), platform.libc_ver(),
            REVISION, UV, PY_VERSION, CONSTRAINTS, REQUIREMENTS]
    return hashlib.sha256(json.dumps(spec).encode()).hexdigest()


def _valid_environment(root, key):
    try:
        exe = root / ".venv/bin/python"
        return ((root / "environment.key").read_text() == key and os.access(exe, os.X_OK)
                and exe.resolve(strict=True).is_relative_to(root / "python")
                and (root / "repo/scripts/inference.py").is_file()
                and (root / "repo/configs/unet/stage2_512.yaml").is_file()
                and (root / "repo/latentsync/utils/face_detector.py").is_file())
    except (OSError, ValueError):
        return False


def _restore_environment(cache, key):
    if not cache or any(ROOT.iterdir()):
        return False
    try:
        from h3_runtime_cache import restore_tree
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as folder:
            staging = Path(folder) / "env"
            if not restore_tree(cache / "env.tar.gz", staging, key):
                return False
            if not _valid_environment(staging, key):
                raise ValueError("环境不完整")
            staging.replace(ROOT)
            try:
                subprocess.run([PYTHON, "-I", "-c",
                                "import sys, torch, onnxruntime; assert sys.version_info[:2] == (3, 10)"],
                               check=True, timeout=90)
            except (OSError, subprocess.SubprocessError):
                ROOT.rename(staging)
                ROOT.mkdir()
                raise
        print("[Drive] 已恢复 LatentSync 推理代码、Python 3.10 和依赖。")
        return True
    except (ImportError, OSError, ValueError, subprocess.SubprocessError):
        print("⚠️ LatentSync 缓存环境不可用，将安装新环境。")
        return False


def _save_environment(cache, key):
    try:
        from h3_runtime_cache import save_tree
        # No weights, Git metadata, user media, download caches or credentials.
        dirs = ("scripts", "configs", "latentsync")
        exclude = [p.name for p in ROOT.iterdir() if p.name not in ("python", ".venv", "environment.key", "repo")]
        exclude.extend("repo/" + p.name for p in REPO.iterdir() if p.name not in dirs)
        if (REPO / ".git").exists():
            git = ["git", "-C", REPO]
            subprocess.run([*git, "diff", "--quiet", REVISION, "--", *dirs], check=True)
            others = subprocess.check_output([*git, "ls-files", "--others", "-z", "--", *dirs], text=True)
            exclude.extend("repo/" + name for name in others.split("\0") if name)
        save_tree(ROOT, cache / "env.tar.gz", key, exclude=exclude)
        print("[Drive] 已备份 LatentSync 推理环境。")
    except (ImportError, OSError, ValueError, subprocess.SubprocessError):
        print("⚠️ LatentSync 推理环境未备份，本次运行可继续使用。")


def _install_environment():
    if not (REPO / ".git").exists():
        subprocess.run(["git", "init", "-q", REPO], check=True)
    git = ["git", "-C", REPO]
    if subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip() != REVISION:
        subprocess.run([*git, "fetch", "--depth", "1", "https://github.com/bytedance/LatentSync.git",
                        REVISION], check=True)
        subprocess.run([*git, "checkout", "--detach", REVISION], check=True)

    uv = ROOT / "tools/bin/uv"
    if not uv.exists():
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", ROOT / "tools",
                        UV], check=True)
    env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(ROOT / "python"), UV_LINK_MODE="copy")
    if not PYTHON.exists() or not PYTHON.resolve().is_relative_to(ROOT / "python"):
        subprocess.run([uv, "venv", "--managed-python", "--python", PY_VERSION, ROOT / ".venv"],
                       check=True, env=env)
    # Build the InsightFace extension against the NumPy version used at runtime.
    constraints = ROOT / "build.txt"
    constraints.write_text(CONSTRAINTS, encoding="utf-8")
    subprocess.run([uv, "pip", "install", "--python", PYTHON, "--no-cache",
                    "--build-constraints", constraints, *REQUIREMENTS], check=True, env=env)


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    ready = ROOT / "ready.json"
    ready.unlink(missing_ok=True)
    if not all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "git", "g++")):
        raise RuntimeError("安装 LatentSync 需要 ffmpeg、ffprobe、git 和 g++。")
    print("正在安装独立的 LatentSync 1.6 环境及模型，InsightFace 预训练权重仅供非商业研究。", flush=True)
    cache, key = _cache(), _environment_key()
    local = _valid_environment(ROOT, key)
    restored = not local and _restore_environment(cache, key)
    if not local and not restored:
        _install_environment()
    manifest = _install_models()
    subprocess.run([PYTHON, "-E", "-s", "-c", """
from scripts import inference
from latentsync.utils.face_detector import FaceDetector
import torch
if not torch.cuda.is_available() or torch.cuda.get_device_properties(0).total_memory < 18_000_000_000:
    raise RuntimeError("LatentSync 1.6 需要至少 18 GB 显存")
if "landmark_2d_106" not in FaceDetector().app.models:
    raise RuntimeError("未能加载 InsightFace 人脸关键点模型")
inference.AutoencoderKL.from_pretrained("stabilityai/sd-vae-ft-mse", local_files_only=True)
"""], cwd=REPO, check=True, env=dict(os.environ, HF_HUB_OFFLINE="1"))
    ready.write_text(json.dumps(manifest), encoding="utf-8")
    (ROOT / "environment.key").write_text(key)
    if cache and not restored and (not local or not (cache / "env.tar.gz").is_file()):
        _save_environment(cache, key)
    print("LatentSync 1.6 安装完成。")


if __name__ == "__main__":
    main()
