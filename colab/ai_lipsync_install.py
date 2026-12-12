"""Opt-in Colab installer for ByteDance LatentSync 1.6. Run before starting ComfyUI."""
import hashlib
import json
import os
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
    if not path.is_file() or not path.stat().st_size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024**2), b""):
            digest.update(block)
    return digest.hexdigest() == checksum


def _install_models():
    from huggingface_hub import hf_hub_download

    manifest = {}
    for source, revision, folder, files in MODELS:
        for name, checksum in files.items():
            path = REPO / folder / name
            if not _verified(path, checksum):
                hf_hub_download(source, name, revision=revision, local_dir=REPO / folder,
                                force_download=path.exists())
                if not _verified(path, checksum):
                    raise RuntimeError(f"LatentSync 权重校验失败，请重跑 ②。文件 {name}")
            manifest[f"{folder}/{name}"] = path.stat().st_size

    # Only detection and 106-point landmarks are used. Keep unrelated models
    # out of the worker. InsightFace pretrained weights are for research only.
    destination = REPO / FACE_DIR
    destination.mkdir(parents=True, exist_ok=True)
    if not all(_verified(destination / name, sha) for name, sha in FACE_WEIGHTS.items()):
        url = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
        with tempfile.TemporaryFile() as data:
            with urllib.request.urlopen(url, timeout=120) as response:
                shutil.copyfileobj(response, data)
            with zipfile.ZipFile(data) as archive:
                for name, sha in FACE_WEIGHTS.items():
                    weight = archive.read(name)
                    if hashlib.sha256(weight).hexdigest() != sha:
                        raise RuntimeError(f"InsightFace 权重校验失败，请重跑 ②。文件 {name}")
                    (destination / name).write_bytes(weight)
    for name in FACE_WEIGHTS:
        manifest[f"{FACE_DIR}/{name}"] = (destination / name).stat().st_size
    return manifest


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
                        "uv==0.8.22"], check=True)
    if not PYTHON.exists():
        subprocess.run([uv, "venv", "--python", "3.10", ROOT / ".venv"], check=True)
    # Build the InsightFace extension against the NumPy version used at runtime.
    constraints = ROOT / "build.txt"
    constraints.write_text("numpy==1.26.4\nsetuptools<80\ncython<3.1\n", encoding="utf-8")
    subprocess.run([uv, "pip", "install", "--python", PYTHON, "--no-cache",
                    "--build-constraints", constraints, *REQUIREMENTS], check=True)


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    ready = ROOT / "ready.json"
    ready.unlink(missing_ok=True)
    if not all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "git", "g++")):
        raise RuntimeError("安装 LatentSync 需要 ffmpeg、ffprobe、git 和 g++。")
    print("正在安装独立的 LatentSync 1.6 环境及模型，InsightFace 预训练权重仅供非商业研究。", flush=True)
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
    print("LatentSync 1.6 安装完成。")


if __name__ == "__main__":
    main()
