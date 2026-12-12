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
AUTH_SRC = (COLAB_DIR / "worker_auth.py").read_text(encoding="utf-8")
ENHANCE_FILES = {
    name: (COLAB_DIR / name).read_text(encoding="utf-8")
    for name in ("ai_enhance.py", "ai_lipsync.py", "ai_lipsync_install.py")
}
WORKER_FILES = {
    "__init__.py": AUTH_SRC + """
if _digest:
    from .lora_inputs import H3LoRAInputs
    from .lora_export import H3SaveCharacterLoRA
    from .lora_install import register
    NODE_CLASS_MAPPINGS.update(H3LoRAInputs=H3LoRAInputs, H3SaveCharacterLoRA=H3SaveCharacterLoRA)
    register(PromptServer.instance.routes)
""",
    **{name: (COLAB_DIR / name).read_text(encoding="utf-8")
       for name in ("lora_inputs.py", "lora_export.py", "lora_install.py")},
}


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
        """# H3 Colab Studio · MiniMax H3 与 Stable Diffusion 共用的 Colab GPU

本地 **H3 Colab Studio** 通过一个 Cloudflare 地址访问同一台 ComfyUI。SD 绘图、P-H3 修图和 H3 视频共用任务队列，轮流使用显存。首次切换模型可能需要等候加载。
- **推荐选择 L4 GPU**。A100 也可运行。H3 int8 需要 Compute Capability ≥ 8.0 且驱动 ≥ 580，T4 不支持。
- 默认安装 [SDXL 1.0 Base](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/blob/main/sd_xl_base_1.0.safetensors)（6.94 GB）。可选 [SD 1.5 镜像](https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5)（4.27 GB）。两个模型均可公开下载。
- 在本地控制台点 **用 SD 生成人物图**。选好成品后点 **用作人物参考**，填写动作和场景，再提交 H3 视频。每段都会引用这张人物图，开场构图可自由变化。
- **AI 视频增强** 可单独运行。在 ② 选高清修复、智能补帧或口型同步。只做后期可取消 `INSTALL_H3` 和 `INSTALL_SDXL`，然后在工作台选择本地视频。
- 模型保存在 Colab，素材库、任务记录和下载的成品保存在本地电脑。

| 步骤 | 操作 |
|---|---|
| ① 环境检查与安装 | 校验 GPU、驱动和磁盘，安装 ComfyUI、CUDA 13 PyTorch 及 H3 增强节点。SD 使用 ComfyUI 内置节点。 |
| ② 下载模型 | 核心 H3 约 37 GB，增强套件约 13 GB，P-H3 约 10 GB。加上 SDXL 后默认约 67 GB。已有模型通过校验后会复用。 |
| ③ 启动后端 | 查看 ComfyUI 已识别的 checkpoint，复制 `https://xxxx.trycloudflare.com` 到本地 Web 控制台或 CLI。重跑 ③ 会重启服务，请先等队列清空。 |
| ④ 诊断日志 / 原生界面（可选） | 查看 GPU、内存与 ComfyUI 日志，或通过 Colab 内建代理打开原生 ComfyUI。 |

> 建议在左侧栏「🔑 密钥」新增只读令牌 `HF_TOKEN` 并开启「笔记本存取权」，可减少匿名下载限速。
> ③ 默认启用随机访问令牌。弹窗内复制令牌，在本地控制台分别填写地址和令牌，点击检测并保存。每次重新运行 ③ 都会更换随机令牌。
> 如需自设令牌，请在 Colab 密钥中添加 `H3_COLAB_TOKEN` 并在 ③ 勾选 `USE_CUSTOM_TOKEN`。请勿把密钥写进代码或网址。
> 可选 SD LoRA 请在运行 ② 后上传到 `/content/ComfyUI/models/loras/sdxl` 或 `sd15` 子目录，重新检测后选择同系列权重。
> 在工作台用自有或已获授权的人物图训练 LoRA。使用支持原生 `TrainLoraNode` 的 ComfyUI 版本，并保留 ③ 的令牌保护。训练会占用 GPU，排在同一条队列中。
> 如需备份，在 ② 勾选 `USE_DRIVE_LORAS` 后授权挂载，再在工作台训练时选择备份。③ 会恢复已有的人物 LoRA，缺少备份时仍可从本机重新安装。
"""
    ),
    code(
        "#@title ① 环境检查 + 安装 ComfyUI 与 H3 增强节点\n"
        "FIX_SRC = " + repr(FIX_SRC) + "\n"
        """# 可选：复现此前安装的节点版本。填入上次输出的 JSON，留空使用仓库当前版本。
NODE_REVISIONS_JSON = ""  #@param {type:"string"}
import json, os, re, shutil, subprocess, sys, torch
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
    print("⚠️ 可用空间有限。② 会根据已安装文件和选中的套件估算所需的新增空间。")

print("✅ 环境检查通过，开始安装...")

try:
    from google.colab import userdata
    token = userdata.get("HF_TOKEN")
    if token:
        os.environ["HF_TOKEN"] = token.strip()
        print("✅ 已读取 Colab Secret 中的 HF_TOKEN")
except Exception:
    print("ℹ️ 未配置 HF_TOKEN，将使用匿名下载（高峰期可能限速）")


pins = json.loads(NODE_REVISIONS_JSON or "{}")
if not isinstance(pins, dict) or any(not isinstance(v, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", v) for v in pins.values()):
    raise ValueError("请填写由仓库名称和完整 commit SHA 组成的 JSON 对象。")
revisions = {}

def clone_or_pull(url: str, dest: Path):
    revision = pins.get(dest.name)
    if not dest.exists():
        subprocess.run(["git", "clone", "--depth", "1", url, str(dest)], check=True)
    elif not revision:
        subprocess.run(["git", "-C", str(dest), "pull", "--ff-only"], check=False)
    git = ["git", "-C", str(dest)]
    if revision:
        subprocess.run([*git, "fetch", "--depth", "1", "origin", revision], check=True)
        subprocess.run([*git, "checkout", "--detach", revision], check=True)
    revisions[dest.name] = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()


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

if set(pins) - set(revisions):
    raise ValueError("节点版本 JSON 含未识别的仓库名称，请核对。")
revision_text = json.dumps(revisions)
Path("/content/h3-node-revisions.json").write_text(revision_text, encoding="utf-8")
print("复现版本时可将以下 JSON 填到 NODE_REVISIONS_JSON：")
print(revision_text)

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
        "#@title ② 下载视频生成、图片与 AI 视频增强模型\n"
        "ENHANCE_FILES = " + repr(ENHANCE_FILES) + "\n"
        """#@markdown **H3 核心模型**（约 37 GB）。关闭时同时跳过下方依赖它的增强视频套件和 P-H3-Image。取消勾选不会删除已安装的模型。
INSTALL_H3 = True  #@param {type:"boolean"}
#@markdown **增强视频套件**（+约 13 GB）包含 SelfLift 两段放大、语义桥、动作/剧情 LoRA 和视频延伸所需组件。
INSTALL_ENHANCED = True  #@param {type:"boolean"}
#@markdown **P-H3-Image 生图/修图**（+约 10 GB）复用 H3 底座，支持文生图与最多 8 张参考图编辑。
INSTALL_IMAGE = True  #@param {type:"boolean"}
#@markdown **Stable Diffusion XL 1.0 Base**（+6.94 GB）使用 Stability AI 发布的单文件模型。
INSTALL_SDXL = True  #@param {type:"boolean"}
#@markdown **Stable Diffusion 1.5**（+4.27 GB）使用原 RunwayML 仓库的社区镜像。
INSTALL_SD15 = False  #@param {type:"boolean"}
#@markdown **AI 视频增强** · 下列功能可单独安装，不依赖 H3 或 SD。需要新版 ComfyUI 和 FFmpeg。
#@markdown **高清修复** · SeedVR2 3B FP8 及 VAE（+约 3.9 GB）。
INSTALL_SEEDVR2 = False  #@param {type:"boolean"}
#@markdown **智能补帧** · RIFE 4.26（+约 23 MB）。
INSTALL_RIFE = False  #@param {type:"boolean"}
#@markdown **口型同步** · LatentSync 1.6 使用独立 Python 环境，显存 ≥18 GB，预留 18–20 GB 磁盘。含 InsightFace buffalo_l 预训练权重，仅限非商业研究，商用请另核授权。
INSTALL_LATENTSYNC = False  #@param {type:"boolean"}
#@markdown **Google Drive 模型缓存**默认关闭。启用后会在 `MyDrive/H3_models` 缓存所选模型（不含 LatentSync 独立环境和权重），请预留相应空间。
USE_DRIVE_CACHE = False  #@param {type:"boolean"}
#@markdown **人物 LoRA 备份与恢复**（可选）。独立于大模型缓存。挂载 Drive 后，训练时可将选中的权重备份到 `MyDrive/H3_character_loras`。请勿共享此目录。
USE_DRIVE_LORAS = False  #@param {type:"boolean"}

import hashlib, shutil, subprocess, sys, time
from pathlib import Path
from huggingface_hub import hf_hub_download
from safetensors import SafetensorError, safe_open

COMFY = Path("/content/ComfyUI")
if not COMFY.exists():
    raise RuntimeError("请先运行单元格 ① 安装 ComfyUI。")

for family in ("sdxl", "sd15"):
    (COMFY / "models" / "loras" / family).mkdir(parents=True, exist_ok=True)
CACHE = None
LORA_DRIVE = None
if USE_DRIVE_CACHE or USE_DRIVE_LORAS:
    from google.colab import drive
    drive.mount("/content/drive")
if USE_DRIVE_CACHE:
    CACHE = Path("/content/drive/MyDrive/H3_models")
    CACHE.mkdir(parents=True, exist_ok=True)
if USE_DRIVE_LORAS:
    root = Path("/content/drive/MyDrive/H3_character_loras")
    for family in ("sdxl", "sd15"):
        (root / family).mkdir(parents=True, exist_ok=True)
    LORA_DRIVE = root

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
] if INSTALL_H3 else []

if INSTALL_H3 and INSTALL_ENHANCED:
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

if INSTALL_H3 and INSTALL_IMAGE:
    MODEL_LIST += [
        ("PrunaAI/P-H3-Image-Comfy", "loras/p-h3-image_lora_bf16.safetensors", "loras"),
        ("PrunaAI/P-H3-Image-Comfy", "text_encoders/p-h3-image_text_encoder_int8_convrot.safetensors", "text_encoders"),
        ("PrunaAI/P-H3-Image-Comfy", "vae/p-h3-image_vae_int8_convrot.safetensors", "vae"),
    ]

# 文件大小及 SHA-256 来自 Hugging Face 仓库中的 LFS 指针。
SD_MODELS = [
    (INSTALL_SDXL, "stabilityai/stable-diffusion-xl-base-1.0", "sd_xl_base_1.0.safetensors",
     6938078334, "31e35c80fc4829d14f90153f4c74cd59c90b779f6afe05a74cd6120b893f7e5b"),
    (INSTALL_SD15, "stable-diffusion-v1-5/stable-diffusion-v1-5", "v1-5-pruned-emaonly.safetensors",
     4265146304, "6ce0161689b3853acaa03779ec93eafe75a02f4ced659bee03f50797806fa2fa"),
]
SD_CHECKS = {}
for selected, repo, name, size, digest in SD_MODELS:
    if selected:
        MODEL_LIST.append((repo, name, "checkpoints"))
        SD_CHECKS[name] = size, digest

MODEL_CHECKS = SD_CHECKS.copy()
for selected, repo, folder, name, size, digest in [
    (INSTALL_SEEDVR2, "Comfy-Org/SeedVR2", "diffusion_models", "seedvr2_3b_fp8_e4m3fn.safetensors",
     3392794232, "a0226eaa2c3e6f47ae5ce83225120f16479da890ced1a3bc32b1a14619787914"),
    (INSTALL_SEEDVR2, "Comfy-Org/SeedVR2", "vae", "seedvr2_ema_vae_fp16.safetensors",
     501324814, "20678548f420d98d26f11442d3528f8b8c94e57ee046ef93dbb7633da8612ca1"),
    (INSTALL_RIFE, "Comfy-Org/Frame-Interpolation", "frame_interpolation", "rife_v4.26.safetensors",
     22674688, "151874592c877740e5db11522f4514df569eeafb0a0fcb2696f16e9e8d317c94"),
]:
    if selected:
        MODEL_LIST.append((repo, f"{folder}/{name}", folder))
        MODEL_CHECKS[name] = size, digest


def valid_model(path, name):
    if not path.is_file():
        return False
    if name in MODEL_CHECKS:
        expected, digest = MODEL_CHECKS[name]
        if path.stat().st_size != expected:
            return False
        check = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(8 * 1024 * 1024):
                check.update(chunk)
        return check.hexdigest() == digest
    # H3 文件只读 safetensors 目录，检测截断，不把张量载入内存或显存。
    try:
        with safe_open(str(path), framework="pt", device="cpu") as weights:
            return bool(weights.keys())
    except (SafetensorError, OSError):
        return False


def copy_model(source, dest, *, verify=False):
    partial = dest.with_name(dest.name + ".part")
    try:
        shutil.copyfile(source, partial)
        if partial.stat().st_size != source.stat().st_size or (verify and not valid_model(partial, dest.name)):
            raise ValueError(f"模型校验失败：{dest.name}")
        partial.replace(dest)
    finally:
        partial.unlink(missing_ok=True)


t0 = time.time()
files = [(repo, fname, COMFY / "models" / folder / Path(fname).name) for repo, fname, folder in MODEL_LIST]
ready = {target for _, _, target in files if valid_model(target, target.name)}
missing = {target for _, _, target in files} - ready
required_bytes = sum(MODEL_CHECKS[p.name][0] for p in missing if p.name in MODEL_CHECKS)
needed = required_bytes
if any(p.name not in MODEL_CHECKS for p in missing):
    h3_gb = 37 + (13 if INSTALL_ENHANCED else 0) + (10 if INSTALL_IMAGE else 0)
    installed = sum(p.stat().st_size for p in ready if p.name not in MODEL_CHECKS)
    needed += max(0, h3_gb * 10**9 - installed)
free = shutil.disk_usage(COMFY).free
print(f"已就绪 {len(ready)}/{len(files)} 个文件，预计新增 {needed/2**30:.1f} GiB，可用 {free/2**30:.1f} GiB。")
if free < required_bytes:
    raise RuntimeError("剩余空间不足以添加所选模型，请释放空间或取消勾选后重跑 ②。")
if missing and free < needed + 3 * 2**30:
    print("⚠️ 磁盘空间紧张，请为成品和临时文件预留空间，可取消不需要的套件。")

total_bytes = 0
for repo, fname, target in files:
    target.parent.mkdir(parents=True, exist_ok=True)
    cached = CACHE / target.name if CACHE else None
    cache_ok = cached is not None and cached.is_file()
    if target in missing and cache_ok:
        try:
            print(f"[Drive] 恢复 {target.name}")
            copy_model(cached, target, verify=True)
            ready.add(target)
        except (OSError, ValueError) as exc:
            print(f"⚠️ 缓存不可用，将从 Hugging Face 下载：{exc}")
            cache_ok = False
    if target not in ready:
        print(f"[HF] 下载 {repo} :: {fname}")
        got = Path(hf_hub_download(repo_id=repo, filename=fname, local_dir="/content/hf_dl"))
        if not valid_model(got, target.name):
            got.unlink(missing_ok=True)
            raise RuntimeError(f"{target.name} 校验失败，请检查下载源或重新运行 ②。")
        got.replace(target)
    sz = target.stat().st_size
    if cached and (not cache_ok or cached.stat().st_size != sz):
        try:
            print(f"[Drive] 备份 {target.name}")
            copy_model(target, cached)
        except (OSError, ValueError) as exc:
            print(f"⚠️ 本地模型可用，Drive 备份未完成：{exc}")
    total_bytes += sz
    print(f"  ✓ {target.parent.name:<26} {target.name[:56]:<56} {sz / 2**30:5.2f} GiB")

def install_studio_node(name, filename):
    node_dir = COMFY / "custom_nodes" / name
    node_dir.mkdir(parents=True, exist_ok=True)
    (node_dir / "__init__.py").write_text(ENHANCE_FILES[filename], encoding="utf-8")

if INSTALL_SEEDVR2 or INSTALL_RIFE:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("AI 视频增强需要 FFmpeg，请检查运行环境。")
    install_studio_node("h3_enhance", "ai_enhance.py")
if INSTALL_LATENTSYNC:
    installer = Path("/content/ai_lipsync_install.py")
    installer.write_text(ENHANCE_FILES["ai_lipsync_install.py"], encoding="utf-8")
    subprocess.run([sys.executable, str(installer)], check=True)
    install_studio_node("h3_latentsync", "ai_lipsync.py")

print(f"\\n✅ 模型就绪！ComfyUI 模型共 {total_bytes / 2**30:.1f} GiB，耗时 {(time.time() - t0) / 60:.1f} 分钟。")
print("请运行 ③ 重启后端，在工作台点击连接检测以查看已安装的功能。")
"""
    ),
    code(
        "#@title ③ 启动 ComfyUI 算力后端 + Cloudflare Tunnel（复制地址和访问令牌）\n"
        "WORKER_FILES = " + repr(WORKER_FILES) + "\n"
        """# 默认保护所有 HTTP 和 WebSocket 请求。关闭后任何知道公网地址的人都可使用此算力。
ENABLE_TOKEN = True  #@param {type:"boolean"}
# 勾选后读取 Colab 密钥 H3_COLAB_TOKEN。未勾选时每次随机生成。
USE_CUSTOM_TOKEN = False  #@param {type:"boolean"}
import hashlib, json, os, re, secrets, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

COMFY = Path("/content/ComfyUI")
if not COMFY.exists():
    raise RuntimeError("请先运行单元格 ① 和 ②。")

_worker_token = ""
if ENABLE_TOKEN:
    if USE_CUSTOM_TOKEN:
        from google.colab import userdata
        try:
            _worker_token = userdata.get("H3_COLAB_TOKEN").strip()
        except Exception:
            raise RuntimeError("无法读取 H3_COLAB_TOKEN，请检查 Colab 密钥和笔记本存取权限。") from None
        if not 16 <= len(_worker_token) <= 512 or any(not 33 <= ord(c) <= 126 for c in _worker_token):
            raise ValueError("请为 H3_COLAB_TOKEN 设置 16–512 个非空格可打印 ASCII 字符。")
    else:
        _worker_token = secrets.token_urlsafe(32)

def show_colab_token():
    from google.colab import output
    if ENABLE_TOKEN and not USE_CUSTOM_TOKEN:
        # Show it transiently, without printing it into the saved notebook or logs.
        output.eval_js('''((token) => {
            const label = "复制此次访问令牌到本地控制台";
            try { if (window.prompt(label, token) !== null) return true; } catch (e) {}
            // Some embedded browsers forbid modal dialogs. Set only the live input value.
            const box = document.createElement("label");
            box.textContent = label + "（2 分钟后隐藏）";
            const field = document.createElement("input");
            field.readOnly = true;
            field.size = 46;
            field.value = token;
            box.appendChild(field);
            document.body.appendChild(box);
            field.select();
            setTimeout(() => { field.value = ""; box.remove(); }, 120000);
            return true;
        })(''' + json.dumps(_worker_token) + ')')

for proc_name in ("tunnel_proc", "comfy_proc"):
    p = globals().get(proc_name)
    if p is not None and p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=10)
        except Exception:
            p.kill()

(COMFY / "input").mkdir(exist_ok=True)
(COMFY / "output").mkdir(exist_ok=True)
auth_dir = COMFY / "custom_nodes" / "h3_worker_auth"
auth_dir.mkdir(parents=True, exist_ok=True)
for filename, source in WORKER_FILES.items():
    (auth_dir / filename).write_text(source, encoding="utf-8")
worker_env = os.environ.copy()
worker_env.pop("HF_TOKEN", None)
worker_env["H3_AUTH_SHA256"] = hashlib.sha256(_worker_token.encode()).hexdigest() if ENABLE_TOKEN else ""
worker_env.pop("H3_CHARACTER_LORA_DRIVE", None)
if globals().get("LORA_DRIVE") and globals().get("USE_DRIVE_LORAS"):
    if ENABLE_TOKEN:
        import runpy
        restore_loras = runpy.run_path(str(auth_dir / "lora_export.py"))["restore_from_drive"]
        try:
            restored, skipped = restore_loras(LORA_DRIVE, COMFY / "models")
            worker_env["H3_CHARACTER_LORA_DRIVE"] = str(LORA_DRIVE)
            print(f"[Drive] 恢复人物 LoRA {restored} 份，跳过 {skipped} 份已存在或无效的文件。")
        except OSError:
            print("⚠️ 人物 LoRA 备份目录不可用，请检查挂载后重跑 ②③。")
    else:
        print("⚠️ 访问保护已关闭，本次不启用人物 LoRA 训练、Drive 备份、恢复和本机重新安装。")

def local_request(path):
    url = "http://127.0.0.1:8188" + path
    if not ENABLE_TOKEN:
        return url
    request = urllib.request.Request(url)
    request.add_unredirected_header("Authorization", "Bearer " + _worker_token)
    return request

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
    env=worker_env,
    stdout=comfy_log,
    stderr=subprocess.STDOUT,
)

for _ in range(180):
    try:
        with urllib.request.urlopen(local_request("/system_stats"), timeout=2) as r:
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

# Do not open a public tunnel if the auth node failed to load.
if ENABLE_TOKEN:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=5):
            raise RuntimeError("访问令牌校验未生效，已停止创建公网隧道，请检查自定义节点日志。")
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise RuntimeError("未能验证访问控制，已停止创建公网隧道。") from None
        exc.close()
    if not USE_CUSTOM_TOKEN:
        show_colab_token()
    print("访问保护已验证。" + ("请使用 H3_COLAB_TOKEN。" if USE_CUSTOM_TOKEN else "若需再次复制，运行 show_colab_token()。"))
else:
    print("⚠️ 已关闭访问保护，请勿公开地址。")

# 直接向这个 ComfyUI 进程查询支持的 checkpoint，不预加载模型。
try:
    with urllib.request.urlopen(local_request("/object_info/CheckpointLoaderSimple"), timeout=10) as r:
        spec = json.load(r)["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"]
    checkpoints = spec[0] if isinstance(spec[0], list) else spec[1]["options"]
    print("ComfyUI 可用 checkpoint：" + ("、".join(checkpoints) or "暂无"))
    missing_sd = set(globals().get("SD_CHECKS", {})) - set(checkpoints)
    if missing_sd:
        print("⚠️ 未识别到 " + "、".join(sorted(missing_sd)) + "，请重跑 ② 并检查 models/checkpoints。")
except Exception as exc:
    print(f"⚠️ 无法读取 checkpoint 清单，请在本地控制台重新检测：{exc}")
print("已安装的生图、视频生成与 AI 视频增强功能共用此 ComfyUI 地址，按队列顺序使用 GPU。")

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

if OPEN_NATIVE_COMFYUI and globals().get("ENABLE_TOKEN", False):
    print("当前令牌保护下请使用本地 H3 Colab Studio。原生网页不会发送访问令牌。")
elif OPEN_NATIVE_COMFYUI:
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
    for name, source in {**WORKER_FILES, **ENHANCE_FILES}.items():
        compile(source, name, "exec")
    for idx, cell in enumerate(CELLS):
        if cell["cell_type"] == "code":
            compile(cell["source"], f"{dest.name}:cell{idx}", "exec")
    dest.write_text(json.dumps(notebook, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return dest


if __name__ == "__main__":
    out = build()
    print(f"Built {out} ({len(CELLS)} cells)")
