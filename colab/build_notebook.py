# -*- coding: utf-8 -*-
"""Generate the Google Colab worker notebook for H3 Colab Studio.

Run:
    python3 colab/build_notebook.py

Output:
    colab/H3_Colab_Worker.ipynb
"""
from __future__ import annotations

import json
from pathlib import Path

COLAB_DIR = Path(__file__).resolve().parent
FIX_SRC = (COLAB_DIR / "userdata_slash_fix.py").read_text(encoding="utf-8")


def md(text: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": text}


def code(text: str) -> dict:
    return {
        "cell_type": "code",
        "metadata": {"cellView": "form"},
        "execution_count": None,
        "outputs": [],
        "source": text,
    }


CELLS = [
    md(
        """# H3 Colab Studio · GPU 算力后端（Google Colab Worker）

本笔记本专门为本地 **H3 Colab Studio** 提供云端 GPU 算力后端（ComfyUI API + Cloudflare Tunnel）：
- 算力、显存与模型全在 Colab；素材库、提示词改写（Gemini / OpenAI API）、任务历史与生成成品全部保存在你的本地电脑。
- **执行阶段请选择 L4 GPU**（A100 也可运行但更消耗计算单元；**T4 不支持**，int8 模型需要 Compute Capability ≥ 8.0 且驱动 ≥ 580）。

| 步骤 | 说明 | L4 实测耗时 |
|---|---|---|
| ① 环境检查与安装 | 校验 GPU / 驱动 / 磁盘；安装 ComfyUI、CUDA 13 PyTorch 及增强节点（SelfLift / Semantic Bridge / Motion Context） | ~1 分钟 |
| ② 下载模型套件 | 核心 H3（~37 GB）+ 增强套件（~13 GB）+ P-H3 生图/修图（~10 GB），均按需勾选 | 1~2 分钟 |
| ③ 启动后端并生成连接地址 | 启动 ComfyUI 并建立 Cloudflare Tunnel，复制输出的 `https://xxxx.trycloudflare.com` 填入本地 Web 控制台或 CLI | ~30 秒 |
| ④ 诊断日志 / 原生界面（可选） | 查看 GPU、内存与 ComfyUI 日志，或通过 Colab 内建代理打开原生 ComfyUI | 按需 |

> **建议配置 Hugging Face Token**：点击左侧栏「🔑 密钥」，新增只读令牌 `HF_TOKEN` 并开启「笔记本存取权」，可避免匿名限速。
> **安全提示**：③ 输出的 `trycloudflare.com` 链接无密码保护，请仅在本地 H3 Colab Studio 中使用，切勿公开发布。
"""
    ),
    code(
        "#@title ① 环境检查 + 安装 ComfyUI 与 H3 增强节点\n"
        "FIX_SRC = " + repr(FIX_SRC) + "\n"
        """import os, shutil, subprocess, sys, torch
from pathlib import Path

if not torch.cuda.is_available():
    raise RuntimeError("未检测到 GPU：请到「代码执行程序 → 更改运行时类型」选择 L4 GPU 后重跑本单元格。")

cap = torch.cuda.get_device_capability(0)
gpu_name = torch.cuda.get_device_name(0)
vram_gb = round(torch.cuda.get_device_properties(0).total_memory / 2**30, 1)
drv = subprocess.run(
    ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
    capture_output=True, text=True, check=True
).stdout.strip().splitlines()[0]
free_gb = round(shutil.disk_usage("/content").free / 2**30, 1)

print(f"GPU: {gpu_name} | Compute Capability: {cap} | VRAM: {vram_gb} GiB")
print(f"Driver: {drv} | PyTorch CUDA: {torch.version.cuda} | Free Disk: {free_gb} GiB")

if cap < (8, 0):
    raise RuntimeError(f"当前显卡（Compute Capability {cap}）不支持 int8 ConvRot 权重，请切换为 L4 或 A100。")
if int(drv.split(".")[0]) < 580:
    raise RuntimeError(f"当前驱动 {drv} 低于 580，不支持 CUDA 13，请断开并重新分配一台 L4 运行时。")
if free_gb < 55:
    raise RuntimeError(f"可用磁盘仅 {free_gb} GiB，不足以存放 H3 模型，请切换运行时。")

print("✅ 环境检查通过，开始安装...")

try:
    from google.colab import userdata
    token = userdata.get("HF_TOKEN")
    if token:
        os.environ["HF_TOKEN"] = token.strip()
        print("✅ 已读取 Colab Secret 中的 HF_TOKEN")
except Exception:
    print("ℹ️ 未配置 HF_TOKEN，将使用匿名下载（高峰期可能限速）")


def clone_or_pull(url: str, dest: Path):
    if not dest.exists():
        subprocess.run(["git", "clone", "--depth", "1", url, str(dest)], check=True)
    else:
        subprocess.run(["git", "-C", str(dest), "pull", "--ff-only"], check=False)


COMFY = Path("/content/ComfyUI")
clone_or_pull("https://github.com/Comfy-Org/ComfyUI.git", COMFY)

if not (torch.version.cuda or "").startswith("13"):
    print("安装 CUDA 13 版 PyTorch（int8 ConvRot 必需）...")
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "-q",
         "torch", "torchvision", "torchaudio",
         "--index-url", "https://download.pytorch.org/whl/cu130"],
        check=True,
    )

subprocess.run(
    [sys.executable, "-m", "pip", "install", "-q",
     "-r", str(COMFY / "requirements.txt"), "huggingface_hub", "hf_xet"],
    check=True,
)

# H3 增强工作流所需的三个核心自定义节点（均不覆盖 PyTorch）
CUSTOM_NODES = {
    "minimax-h3-audio-t8": "https://github.com/T8mars/comfyui-minimax-h3-audio-T8",
    "comfyui-SelfLift": "https://github.com/facok/comfyui-SelfLift",
    "ComfyUI-H3-Motion-Context": "https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context",
}
for name, url in CUSTOM_NODES.items():
    print(f"安装节点：{name}")
    clone_or_pull(url, COMFY / "custom_nodes" / name)

# 修复 Colab 代理下 /userdata/%2F 路径被解码导致的 404
fix_dir = COMFY / "custom_nodes" / "colab_userdata_slash_fix"
fix_dir.mkdir(parents=True, exist_ok=True)
(fix_dir / "__init__.py").write_text(FIX_SRC, encoding="utf-8")

out = subprocess.run(
    [sys.executable, "-c", "import torch; print(torch.__version__, torch.version.cuda, torch.cuda.is_available())"],
    capture_output=True, text=True
)
print("ComfyUI PyTorch:", out.stdout.strip(), out.stderr[-300:])
print("✅ ① 安装完成，请继续运行 ② 下载模型")
"""
    ),
    code(
        """#@title ② 下载 MiniMax H3 模型套件
#@markdown **增强视频套件**（+约 13 GB）：SelfLift 两段放大、语义桥、动作/剧情 LoRA，以及视频延伸所需组件。不勾则仅下载 37 GB 核心模型（Lite 6步模式）。
INSTALL_ENHANCED = True  #@param {type:"boolean"}
#@markdown **P-H3-Image 生图/修图**（+约 10 GB）：复用同一颗 H3 底座，支持文生图与最多 8 张参考图编辑。
INSTALL_IMAGE = True  #@param {type:"boolean"}
#@markdown **Google Drive 模型缓存**：默认关闭（直接从 Hugging Face 拉取最快）。仅在 HF 限速时勾选，首次会缓存至 `MyDrive/H3_models`。
USE_DRIVE_CACHE = False  #@param {type:"boolean"}

import shutil, time
from pathlib import Path
from huggingface_hub import hf_hub_download

COMFY = Path("/content/ComfyUI")
if not COMFY.exists():
    raise RuntimeError("请先运行单元格 ① 安装 ComfyUI。")

free_gb = shutil.disk_usage("/content").free / 2**30
need_gb = 42 + (14 if INSTALL_ENHANCED else 0) + (11 if INSTALL_IMAGE else 0)
if free_gb < need_gb:
    print(f"⚠️ 警告：当前剩余磁盘 {free_gb:.1f} GiB，预计需要约 {need_gb} GiB。")

CACHE = None
if USE_DRIVE_CACHE:
    from google.colab import drive
    drive.mount("/content/drive")
    CACHE = Path("/content/drive/MyDrive/H3_models")
    CACHE.mkdir(parents=True, exist_ok=True)

ASSETS_REPO = "dseditor/minimax-h3-studio-assets"

# (hf_repo, filename_in_repo, target_subdir_under_ComfyUI_models)
MODEL_LIST = [
    # 核心 H3 音视频模型（~37 GB）
    ("OliviaRossi/Minimax-h3_Singularity-x-10Eros-Max_PRISM",
     "Minimax-h3_Singularity_x_10Eros-Max_PRISM_int8.safetensors", "diffusion_models"),
    ("Comfy-Org/MiniMax-H3",
     "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "text_encoders"),
    ("Comfy-Org/MiniMax-H3",
     "vae/minimax_h3_video_vae_int8_convrot.safetensors", "vae"),
    ("Comfy-Org/MiniMax-H3",
     "vae/minimax_h3_audio_vae_fp32.safetensors", "vae"),
]

if INSTALL_ENHANCED:
    MODEL_LIST += [
        ("Comfy-Org/MiniMax-H3", "loras/pika_h3_flex_ref2va_v1_bf16.safetensors", "loras"),
        (ASSETS_REPO, "loras/minimax_h3_turbo_v4_step600_ema_DasiwaREF2VAHybridV1_0_curveproj1025_compat_v001.safetensors", "loras"),
        (ASSETS_REPO, "loras/MysticXXX_MMH3-V2.safetensors", "loras"),
        (ASSETS_REPO, "loras/H3_Combat_V2.safetensors", "loras"),
        (ASSETS_REPO, "loras/Motion_Repair.safetensors", "loras"),
        (ASSETS_REPO, "loras/H3_SPEED_slider.safetensors", "loras"),
        (ASSETS_REPO, "semantic_bridge/t8_compat/BUNNY_H3_ActionLogic_Bridge_V1_T8_Compat.safetensors", "semantic_bridge/t8_compat"),
        (ASSETS_REPO, "latent_upscale_models/minimax_h3_latent_upscaler_3d_fp16_V2.safetensors", "latent_upscale_models"),
    ]

if INSTALL_IMAGE:
    MODEL_LIST += [
        ("PrunaAI/P-H3-Image-Comfy", "loras/p-h3-image_lora_bf16.safetensors", "loras"),
        ("PrunaAI/P-H3-Image-Comfy", "text_encoders/p-h3-image_text_encoder_int8_convrot.safetensors", "text_encoders"),
        ("PrunaAI/P-H3-Image-Comfy", "vae/p-h3-image_vae_int8_convrot.safetensors", "vae"),
    ]

t0 = time.time()
total_bytes = 0
for repo, fname, folder in MODEL_LIST:
    target = COMFY / "models" / folder / Path(fname).name
    target.parent.mkdir(parents=True, exist_ok=True)
    cached = (CACHE / Path(fname).name) if CACHE else None
    if not target.is_file():
        if cached and cached.is_file():
            print(f"[Drive] 复制 {cached.name}")
            shutil.copy(str(cached), str(target))
        else:
            print(f"[HF] 下载 {repo} :: {fname}")
            got = Path(hf_hub_download(repo_id=repo, filename=fname, local_dir="/content/hf_dl"))
            shutil.move(str(got), str(target))
    if cached and not cached.is_file():
        print(f"[Drive] 备份 {cached.name}")
        shutil.copy(str(target), str(cached))
    sz = target.stat().st_size
    total_bytes += sz
    print(f"  ✓ {folder:<26} {target.name[:56]:<56} {sz / 2**30:5.2f} GiB")

print(f"\\n✅ 模型就绪！总计 {total_bytes / 2**30:.1f} GiB，耗时 {(time.time() - t0) / 60:.1f} 分钟。")
"""
    ),
    code(
        """#@title ③ 启动 ComfyUI 算力后端 + Cloudflare Tunnel（复制输出链接到本地控制台）
import json, re, subprocess, sys, time, urllib.request
from pathlib import Path

COMFY = Path("/content/ComfyUI")
if not COMFY.exists():
    raise RuntimeError("请先运行单元格 ① 和 ②。")

for proc_name in ("comfy_proc", "tunnel_proc"):
    p = globals().get(proc_name)
    if p is not None and p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=10)
        except Exception:
            p.kill()

(COMFY / "input").mkdir(exist_ok=True)
(COMFY / "output").mkdir(exist_ok=True)

comfy_log = open("/content/comfyui.log", "w")
comfy_proc = subprocess.Popen(
    [
        sys.executable, "main.py",
        "--listen", "127.0.0.1",
        "--port", "8188",
        "--enable-cors-header",
        "--enable-compress-response-body",
        "--max-upload-size", "500",
    ],
    cwd=str(COMFY),
    stdout=comfy_log,
    stderr=subprocess.STDOUT,
)

for _ in range(180):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=2) as r:
            stats = json.load(r)
        dev = stats["devices"][0]
        print(f"✅ ComfyUI 已启动 | GPU: {dev['name']} ({dev['vram_total'] / 2**30:.1f} GiB)")
        break
    except Exception:
        if comfy_proc.poll() is not None:
            print(Path("/content/comfyui.log").read_text(encoding="utf-8", errors="ignore")[-3000:])
            raise RuntimeError("ComfyUI 进程异常退出，请检查上方日志。")
        time.sleep(2)
else:
    print(Path("/content/comfyui.log").read_text(encoding="utf-8", errors="ignore")[-3000:])
    raise RuntimeError("等待 ComfyUI 启动超时。")

# 下载并启动 cloudflared（输出写文件，避免 PIPE 缓冲区写满导致通道假死）
cf_bin = Path("/content/cloudflared")
if not cf_bin.exists():
    subprocess.run(
        ["wget", "-q", "-O", str(cf_bin),
         "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"],
        check=True,
    )
    cf_bin.chmod(0o755)

cf_log_path = Path("/content/cloudflared.log")
cf_log_path.write_text("", encoding="utf-8")
tunnel_proc = subprocess.Popen(
    [str(cf_bin), "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8188"],
    stdout=open(cf_log_path, "a"),
    stderr=subprocess.STDOUT,
)

tunnel_url = None
for _ in range(60):
    time.sleep(1)
    txt = cf_log_path.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r"https://[a-z0-9-]+\\.trycloudflare\\.com", txt)
    if m:
        tunnel_url = m.group(0)
        break

if not tunnel_url:
    print(cf_log_path.read_text(encoding="utf-8", errors="ignore")[-2000:])
    raise RuntimeError("未能获取 Cloudflare Tunnel 地址，请重跑本单元格。")

print("\\n" + "=" * 68)
print("🚀 H3 Colab 算力地址（复制到本地 H3 Colab Studio 顶部连接栏或 CLI）：")
print(f"   {tunnel_url}")
print("=" * 68)
print("⚠️ 保持此 Colab 页面打开即可持续提供算力；切勿公开分享此链接。")
"""
    ),
    code(
        """#@title ④ 诊断工具：查看 GPU / 内存 / ComfyUI 日志（可选打开原生 ComfyUI）
OPEN_NATIVE_COMFYUI = False  #@param {type:"boolean"}
import subprocess
from pathlib import Path

print("=== nvidia-smi ===")
print(subprocess.run(["nvidia-smi"], capture_output=True, text=True).stdout)
print("=== free -h ===")
print(subprocess.run(["free", "-h"], capture_output=True, text=True).stdout)

log_path = Path("/content/comfyui.log")
if log_path.exists():
    log = log_path.read_text(encoding="utf-8", errors="ignore")
    keys = ("error", "Error", "Traceback", "out of memory", "IMPORT FAILED", "Prompt executed", "SelfLift")
    hits = [line for line in log.splitlines() if any(k in line for k in keys)]
    print("=== ComfyUI 关键日志（最近 40 行）===")
    print("\\n".join(hits[-40:]) or "（暂无关键日志）")

if OPEN_NATIVE_COMFYUI:
    from google.colab import output
    output.serve_kernel_port_as_window(8188, anchor_text="打开原生 ComfyUI 界面")
"""
    ),
]


def build(output_path: Path | None = None) -> Path:
    dest = output_path or (COLAB_DIR / "H3_Colab_Worker.ipynb")
    notebook = {
        "cells": CELLS,
        "metadata": {
            "accelerator": "GPU",
            "colab": {"provenance": [], "gpuType": "L4"},
            "kernelspec": {"name": "python3", "display_name": "Python 3"},
        },
        "nbformat": 4,
        "nbformat_minor": 0,
    }
    for idx, cell in enumerate(CELLS):
        if cell["cell_type"] == "code":
            compile(cell["source"], f"{dest.name}:cell{idx}", "exec")
    dest.write_text(json.dumps(notebook, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return dest


if __name__ == "__main__":
    out = build()
    print(f"Built {out} ({len(CELLS)} cells)")
