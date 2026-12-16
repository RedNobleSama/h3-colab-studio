# -*- coding: utf-8 -*-
"""Generate the Google Colab worker notebook for H3 Colab Studio.

Run:
    python3 colab/build_notebook.py

Output:
    colab/H3_Colab_Worker.ipynb and colab/H3_Quick_Start.ipynb
"""
from __future__ import annotations

import hashlib
import json
import re
import textwrap
from pathlib import Path

COLAB_DIR = Path(__file__).resolve().parent
MODEL_CACHE_SRC = (COLAB_DIR / "model_cache.py").read_text(encoding="utf-8")
ARCHIVE_SRC = (COLAB_DIR / "runtime_cache.py").read_text(encoding="utf-8")
RUNTIME_SRC = (COLAB_DIR / "studio_runtime.py").read_text(encoding="utf-8")
RECONNECT_SRC = (COLAB_DIR / "reconnect.py").read_text(encoding="utf-8")
INSTALLER_ID = hashlib.sha256((ARCHIVE_SRC + RUNTIME_SRC).encode()).hexdigest()
# v0.14 only added diagnostics to prepare(). Preserve v0.13 archives for this
# exact source. Any future installer or archive change gets a fresh key.
if INSTALLER_ID == "963184f1d75c9f6f7ca30b0dd3d1c053e37adb5b74f64e30842eaafc76a4dc30":
    INSTALLER_ID = "46218d1850a74bd6adb253675ef76e8d959d28db3464d295393ec237bfe9ddbf"

PROFILES = {
    "只生图 · H3 Image": {"INSTALL_IMAGE"},
    "只生图 · SDXL": {"INSTALL_SDXL"},
    "SDXL 人物到 H3 视频": {"INSTALL_H3", "INSTALL_ENHANCED", "INSTALL_SDXL"},
    "仅 H3 增强视频": {"INSTALL_H3", "INSTALL_ENHANCED"},
    "仅视频后期 · 修复和补帧": {"INSTALL_SEEDVR2", "INSTALL_RIFE"},
}
PROFILE_FLAGS = ("INSTALL_H3", "INSTALL_ENHANCED", "INSTALL_IMAGE", "INSTALL_SDXL", "INSTALL_SD15",
                 "INSTALL_SEEDVR2", "INSTALL_RIFE", "INSTALL_LATENTSYNC")
PROFILE_LABEL = "选择预设会覆盖下方模型勾选，不删除已有模型。需要自行选择时用「自定义」。"
PROFILE_FORM = ('MODEL_PROFILE = "自定义"  #@param ' +
                json.dumps(["自定义", *PROFILES], ensure_ascii=False))
PROFILE_APPLY = (
    'if MODEL_PROFILE != "自定义":\n'
    f'    _h3_profile = { {name: sorted(flags) for name, flags in PROFILES.items()}!r}.get(MODEL_PROFILE)\n'
    '    if not _h3_profile:\n        raise ValueError("请选择有效的模型预设。")\n'
    f'    for _h3_flag in {PROFILE_FLAGS!r}:\n'
    '        globals()[_h3_flag] = _h3_flag in _h3_profile\n'
)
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
    from .drive_outputs import register as register_drive_outputs
    from .cloud_runner import register as register_cloud_runner
    NODE_CLASS_MAPPINGS.update(H3LoRAInputs=H3LoRAInputs, H3SaveCharacterLoRA=H3SaveCharacterLoRA)
    register(PromptServer.instance.routes)
    register_drive_outputs(PromptServer.instance.routes)
    register_cloud_runner(PromptServer.instance.routes)
""",
    **{name: (COLAB_DIR / name).read_text(encoding="utf-8")
       for name in ("lora_inputs.py", "lora_export.py", "lora_install.py", "drive_outputs.py", "cloud_runner.py")},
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

本地 **H3 Colab Studio** 通过一个 Cloudflare 地址访问同一台 ComfyUI。MiniMax-H3-Image、SD 绘图和 H3 视频共用任务队列，轮流使用显存。首次切换模型可能需要等候加载。
- **推荐选择 L4 GPU**。A100 也可运行。H3 int8 需要 Compute Capability ≥ 8.0 且驱动 ≥ 580，T4 不支持。
- 默认安装 [SDXL 1.0 Base](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/blob/main/sd_xl_base_1.0.safetensors)（6.94 GB）。可选 [SD 1.5 镜像](https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5)（4.27 GB）。两个模型均可公开下载。
- 在本地控制台点 **用 SD 生成人物图**。选好成品后点 **用作人物参考**，填写动作和场景，再提交 H3 视频。每段都会引用这张人物图，开场构图可自由变化。
- **AI 视频增强** 可单独运行。在 ② 选高清修复、智能补帧或口型同步。只做后期可取消 `INSTALL_H3` 和 `INSTALL_SDXL`，然后在工作台选择本地视频。
- **跨实例复用**。在 ① 勾选 `PERSIST_STUDIO` 开启环境和模型缓存，② 可选 `DRIVE_DIRECT`，按需从 Drive 加载模型。请使用私人 Drive，提前预留模型与环境所需空间，保管好含可执行代码的环境归档。
- 日常启动也可使用同目录的 `H3_Quick_Start.ipynb`。它将前三步合并为一格，默认启用持久化和模型直连。

| 步骤 | 操作 |
|---|---|
| ① 环境检查与安装 | 校验 GPU、驱动和磁盘，安装 ComfyUI、CUDA 13 PyTorch 及 H3 增强节点。SD 使用 ComfyUI 内置节点。 |
| ② 下载模型 | 核心 H3 约 37 GB，增强套件约 13 GB，MiniMax-H3-Image（w4a8）约 14 GB（复用 H3 文本编码器）。加上 SDXL 后默认约 71 GB。已有模型通过校验后会复用。 |
| ③ 启动后端 | 查看 ComfyUI 已识别的 checkpoint，复制 `https://xxxx.trycloudflare.com` 到本地 Web 控制台或 CLI。同一内核下，设置不变时重跑会复用后端。 |
| ④ 诊断日志 / 原生界面（可选） | 查看 GPU、内存与 ComfyUI 日志，或通过 Colab 内建代理打开原生 ComfyUI。 |

> 建议在左侧栏「🔑 密钥」新增只读令牌 `HF_TOKEN` 并开启「笔记本存取权」，可减少匿名下载限速。
> ③ 默认启用随机访问令牌。弹窗内复制令牌，在本地控制台分别填写地址和令牌，点击检测并保存。复用服务和只换隧道时沿用原令牌，需要时在新单元运行 `show_colab_token()`。
> **链接失效**时保持原设置，只勾选 ③ 的 `RECONNECT_TUNNEL` 并运行 ③，完成后取消勾选。用新地址和原令牌连接工作台，再在断线任务卡点「查找原任务」。仅重建隧道会保留原队列和成品。
> **完整重启**前先下载所需成品。修改启动配置或勾选 `RESTART_WORKER` 会检查原队列，只有确认空闲后才会重启。重启后随机令牌和地址会变化。运行时被回收后，内存中的任务和未备份文件无法通过重连找回。
> 如需自设令牌，请在 Colab 密钥中添加 `H3_COLAB_TOKEN` 并在 ③ 勾选 `USE_CUSTOM_TOKEN`。请勿把密钥写进代码或网址。
> 可选 SD LoRA 请在运行 ② 后上传到 `/content/ComfyUI/models/loras/sdxl` 或 `sd15` 子目录，重新检测后选择同系列权重。
> 在工作台用自有或已获授权的人物图训练 LoRA。使用支持原生 `TrainLoraNode` 的 ComfyUI 版本，并保留 ③ 的令牌保护。训练会占用 GPU，排在同一条队列中。
> 如需备份，在 ② 勾选 `USE_DRIVE_LORAS` 后授权挂载，再在工作台训练时选择备份。③ 会恢复已有的人物 LoRA，缺少备份时仍可从本机重新安装。
"""
    ),
    code(
        "#@title ① 环境检查 + 安装 ComfyUI 与 H3 增强节点\n"
        "FIX_SRC = " + repr(FIX_SRC) + "\n"
        "ARCHIVE_SRC = " + repr(ARCHIVE_SRC) + "\n"
        "RUNTIME_SRC = " + repr(RUNTIME_SRC) + "\n"
        "INSTALLER_ID = " + repr(INSTALLER_ID) + "\n"
        """#@markdown **持久化环境和模型** · 默认开启。首次挂载私人 Drive，保存 ComfyUI、节点、Python 增量依赖和隧道程序到 `MyDrive/<DRIVE_DIR>/`。② 会同时启用模型缓存和成品备份。不要共享此目录。
PERSIST_STUDIO = True  #@param {type:"boolean"}
#@markdown **Google Drive 存储目录** · 位于 `MyDrive/` 下的相对路径，默认统一存放到 `MyDrive/h3-colab`（含环境、模型、LoRA、成品备份）。
DRIVE_DIR = "h3-colab"  #@param {type:"string"}
#@markdown **更新或重建环境** · 仅持久化时生效，重新安装并更新缓存，保留模型。完成后取消勾选。
REBUILD_ENV = False  #@param {type:"boolean"}
#@markdown **固定版本** · 可填上次输出的仓库版本 JSON。留空沿用缓存，重建时获取当前版本。
NODE_REVISIONS_JSON = ""  #@param {type:"string"}
import json, os, re, shutil, subprocess, sys, time, torch
from pathlib import Path
_h3_environment_start = time.monotonic()
H3_STARTUP_REPORT = {"environment": {}}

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

print("✅ 环境检查通过。")
import types
_h3_runtime = {}
exec(RUNTIME_SRC, _h3_runtime)
pins = _h3_runtime["parse_pins"](NODE_REVISIONS_JSON)
_H3_DRIVE_ACTIVE = False
_H3_DRIVE_ROOT = None
_h3_cache = None
if PERSIST_STUDIO:
    from google.colab import drive
    try:
        drive.mount("/content/drive")
        _H3_DRIVE_ROOT = _h3_runtime["resolve_drive_root"]("/content/drive/MyDrive", DRIVE_DIR)
        _h3_cache = _H3_DRIVE_ROOT / "environment"
        if _h3_cache.is_symlink():
            raise OSError("环境缓存目录不可为软链接。")
        _h3_cache.mkdir(parents=True, exist_ok=True)
        _H3_DRIVE_ACTIVE = True
    except Exception as exc:
        raise RuntimeError("Drive 挂载或缓存目录不可用。为避免重新下载，已停止。请授权私人 Drive 后重试，或使用分步版关闭持久化。") from exc
    _h3_archive = types.ModuleType("h3_runtime_cache")
    exec(ARCHIVE_SRC, _h3_archive.__dict__)
    sys.modules[_h3_archive.__name__] = _h3_archive
    Path("/content/h3_runtime_cache.py").write_text(ARCHIVE_SRC, encoding="utf-8")

_H3_COMFY, _H3_PYTHON, _H3_TUNNEL_BIN, revisions = _h3_runtime["prepare"](
    Path("/content"), _h3_cache, pins, torch.version.cuda, REBUILD_ENV, INSTALLER_ID,
    report=H3_STARTUP_REPORT["environment"],
)
_env_report = H3_STARTUP_REPORT["environment"]
_env_report["seconds"] = round(time.monotonic() - _h3_environment_start, 2)
print(f"[启动报告] 环境 {_env_report['seconds']} 秒 · {_env_report['reason']}")
COMFY = _H3_COMFY
revision_text = json.dumps(revisions)
Path("/content/h3-node-revisions.json").write_text(revision_text, encoding="utf-8")
print("复现版本时可将以下 JSON 填到 NODE_REVISIONS_JSON：")
print(revision_text)
print(f"当前工作目录：{COMFY}")

fix_dir = COMFY / "custom_nodes" / "colab_userdata_slash_fix"
fix_dir.mkdir(parents=True, exist_ok=True)
(fix_dir / "__init__.py").write_text(FIX_SRC, encoding="utf-8")
print("✅ ① 环境就绪，请继续运行 ② 准备模型。")
"""
    ),
    code(
        "#@title ② 下载视频生成、图片与 AI 视频增强模型\n"
        "ARCHIVE_SRC = " + repr(ARCHIVE_SRC) + "\n"
        "MODEL_CACHE_SRC = " + repr(MODEL_CACHE_SRC) + "\n"
        "ENHANCE_FILES = " + repr(ENHANCE_FILES) + "\n"
        "#@markdown " + PROFILE_LABEL + "\n" + PROFILE_FORM + "\n" +
        """#@markdown **H3 核心模型**（约 37 GB）。关闭时同时跳过下方依赖它的增强视频套件；MiniMax-H3-Image 可独立安装。取消勾选不会删除已安装的模型。
INSTALL_H3 = True  #@param {type:"boolean"}
#@markdown **增强视频套件**（+约 13 GB）包含 SelfLift 两段放大、语义桥、动作/剧情 LoRA 和视频延伸所需组件。
INSTALL_ENHANCED = True  #@param {type:"boolean"}
#@markdown **MiniMax-H3-Image 生图/修图**（复用 H3 文本编码器时 w4a8 约 +14 GB / int8_convrot 约 +22 GB；未装 H3 视频时额外下载共享文本编码器约 16 GB）。支持最高 4K 与最多 16 张参考图编辑。
INSTALL_IMAGE = True  #@param {type:"boolean"}
#@markdown **MiniMax-H3-Image 量化版本** · `w4a8`（~12.5 GB，Colab L4 24GB 显存更稳更快）；`int8_convrot`（~21 GB，画质最接近原版 BF16，推荐 A100）。
H3_IMAGE_QUANT = "w4a8"  #@param ["w4a8", "int8_convrot"]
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
#@markdown **Google Drive 模型缓存** · 默认开启。将模型保存到 `MyDrive/<DRIVE_DIR>/models`，口型同步缓存存入 `MyDrive/<DRIVE_DIR>/latentsync`。请预留足够空间。
USE_DRIVE_CACHE = True  #@param {type:"boolean"}
#@markdown **直接从 Drive 加载模型** · 默认开启（需启用缓存）。新运行时通过软链接免复制，首次推理可能较慢。保留已就绪的本地副本，关闭直连后重跑 ② 可恢复本地读取。
DRIVE_DIRECT = True  #@param {type:"boolean"}
#@markdown **强制重新校验 Drive 模型** · 默认首次校验后按文件大小和修改时间复用结果。缓存由他人修改或出现加载错误时建议勾选。
VERIFY_DRIVE_MODELS = False  #@param {type:"boolean"}
#@markdown **人物 LoRA 备份与恢复** · 默认开启。挂载 Drive 后，训练时可将选中的权重备份到 `MyDrive/<DRIVE_DIR>/loras` 并在启动时恢复。请勿共享此目录。
USE_DRIVE_LORAS = True  #@param {type:"boolean"}
#@markdown **成品自动备份到 Drive** · 默认开启。ComfyUI 每完成一个视频/图片/LoRA 自动落盘到 `MyDrive/<DRIVE_DIR>/outputs`，断线或换实例也能直接取回成品。
BACKUP_OUTPUTS_TO_DRIVE = True  #@param {type:"boolean"}

""" + PROFILE_APPLY + """
import os, shutil, subprocess, sys, time
from pathlib import Path
_h3_model_start = time.monotonic()
H3_STARTUP_REPORT = globals().get("H3_STARTUP_REPORT", {})
H3_STARTUP_REPORT.update(profile=MODEL_PROFILE, models={})
print(f"[模型预设] {MODEL_PROFILE} · 本次仅准备选定权重，保留已安装的模型")

COMFY = Path(globals().get("_H3_COMFY", "/content/ComfyUI"))
if not COMFY.exists():
    raise RuntimeError("请先运行单元格 ① 安装 ComfyUI。")

for folder in (COMFY / "models", COMFY / "models/loras", COMFY / "models/loras/sdxl", COMFY / "models/loras/sd15"):
    if folder.is_symlink():
        raise RuntimeError(f"模型目录不可为软链接：{folder}")
    folder.mkdir(exist_ok=True)

CACHE = None
LORA_DRIVE = None
OUTPUT_DRIVE = None
_drive_ready = bool(globals().get("_H3_DRIVE_ACTIVE", False))
USE_DRIVE_CACHE = USE_DRIVE_CACHE or _drive_ready
BACKUP_OUTPUTS_TO_DRIVE = BACKUP_OUTPUTS_TO_DRIVE or _drive_ready
if (USE_DRIVE_CACHE or USE_DRIVE_LORAS or BACKUP_OUTPUTS_TO_DRIVE) and not _drive_ready:
    try:
        from google.colab import drive
        drive.mount("/content/drive")
        _drive_ready = True
    except Exception as exc:
        print(f"⚠️ Drive 挂载失败，本次使用临时磁盘，无法备份：{exc}")
_drive_root = globals().get("_H3_DRIVE_ROOT")
if _drive_ready and _drive_root is None:
    try:
        _drive_raw = str(globals().get("DRIVE_DIR", "h3-colab") or "").strip()
        _drive_name = _drive_raw.strip("/")
        if not _drive_raw or _drive_raw.startswith("/") or "\\\\" in _drive_raw or not _drive_name or any(p in ("", ".", "..") or ":" in p for p in Path(_drive_name).parts):
            raise ValueError("Google Drive 目录路径无效。")
        _drive_base = Path("/content/drive/MyDrive")
        if _drive_base.is_symlink():
            raise OSError("Google Drive 根目录不可为软链接。")
        _cand = _drive_base
        for _part in Path(_drive_name).parts:
            _cand = _cand / _part
            if _cand.is_symlink():
                raise OSError(f"Google Drive 目录不可为软链接：{_cand}")
        _cand.mkdir(parents=True, exist_ok=True)
        _drive_root = _cand
    except (OSError, ValueError) as exc:
        if globals().get("_H3_DRIVE_ACTIVE"):
            raise RuntimeError(f"Drive 目录不可用，已暂停下载：{exc}") from exc
        print(f"⚠️ Drive 目录不可用，本次使用临时磁盘：{exc}")
if _drive_ready and _drive_root and USE_DRIVE_CACHE:
    try:
        root = _drive_root / "models"
        if root.is_symlink():
            raise OSError("模型缓存目录不可为软链接。")
        root.mkdir(parents=True, exist_ok=True)
        CACHE = root
    except OSError as exc:
        if globals().get("_H3_DRIVE_ACTIVE"):
            raise RuntimeError("Drive 模型缓存目录不可用，已暂停下载。请检查挂载和目录权限。") from exc
        print(f"⚠️ Drive 模型缓存不可用，本次使用临时磁盘：{exc}")
if _drive_ready and _drive_root and USE_DRIVE_LORAS:
    try:
        root = _drive_root / "loras"
        for folder in (root, root / "sdxl", root / "sd15"):
            if folder.is_symlink():
                raise OSError("LoRA 备份目录不可为软链接。")
            folder.mkdir(parents=True, exist_ok=True)
        LORA_DRIVE = root
    except OSError as exc:
        print(f"⚠️ 人物 LoRA 备份目录不可用：{exc}")
if _drive_ready and _drive_root and BACKUP_OUTPUTS_TO_DRIVE:
    try:
        root = _drive_root / "outputs"
        if root.is_symlink():
            raise OSError("成品备份目录不可为软链接。")
        root.mkdir(parents=True, exist_ok=True)
        OUTPUT_DRIVE = root
    except OSError as exc:
        print(f"⚠️ 成品备份目录不可用：{exc}")
if DRIVE_DIRECT and not CACHE:
    print("⚠️ 直连需要启用 Drive 模型缓存，本次只使用本地磁盘。")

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

H3_IMAGE_UNETS = {
    "w4a8": ("diffusion_models/minimax_h3_image_pruned_w4a8.safetensors", 13),
    "int8_convrot": ("diffusion_models/minimax_h3_image_pruned_int8_convrot.safetensors", 21),
}

if INSTALL_IMAGE:
    if H3_IMAGE_QUANT not in H3_IMAGE_UNETS:
        raise ValueError("H3_IMAGE_QUANT 仅支持 w4a8 或 int8_convrot。")
    _h3i_unet, _ = H3_IMAGE_UNETS[H3_IMAGE_QUANT]
    MODEL_LIST += [
        ("Comfy-Org/MiniMax-H3-Image", _h3i_unet, "diffusion_models"),
        ("Comfy-Org/MiniMax-H3-Image", "vae/minimax_h3_image_vae_fp16.safetensors", "vae"),
    ]
    if not INSTALL_H3:
        MODEL_LIST.append((
            "Comfy-Org/MiniMax-H3-Image",
            "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
            "text_encoders",
        ))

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


_hf_checked = False
def _prepare_hf():
    global _hf_checked
    if _hf_checked:
        return
    _hf_checked = True
    try:
        from google.colab import userdata
        token = userdata.get("HF_TOKEN")
        if token:
            os.environ["HF_TOKEN"] = token.strip()
            print("✅ 已读取 Colab Secret 中的 HF_TOKEN")
    except Exception:
        print("ℹ️ 使用匿名下载或现有的 HF 配置。")

t0 = time.time()
_cache_tools = {}
exec(MODEL_CACHE_SRC, _cache_tools)
_est_gb = (
    (37 if INSTALL_H3 else 0)
    + (13 if (INSTALL_H3 and INSTALL_ENHANCED) else 0)
    + ((H3_IMAGE_UNETS[H3_IMAGE_QUANT][1] + 1 + (0 if INSTALL_H3 else 16)) if INSTALL_IMAGE else 0)
)
total_bytes, needed = _cache_tools["install_models"](
    COMFY, MODEL_LIST, MODEL_CHECKS, CACHE, DRIVE_DIRECT, VERIFY_DRIVE_MODELS,
    _est_gb,
    persistent=bool(globals().get("_H3_DRIVE_ACTIVE")), before_download=_prepare_hf,
    report=H3_STARTUP_REPORT["models"],
)

def install_studio_node(name, filename):
    node_dir = COMFY / "custom_nodes" / name
    node_dir.mkdir(parents=True, exist_ok=True)
    (node_dir / "__init__.py").write_text(ENHANCE_FILES[filename], encoding="utf-8")

if INSTALL_SEEDVR2 or INSTALL_RIFE:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("AI 视频增强需要 FFmpeg，请检查运行环境。")
    install_studio_node("h3_enhance", "ai_enhance.py")
if INSTALL_LATENTSYNC:
    _prepare_hf()
    Path("/content/h3_runtime_cache.py").write_text(ARCHIVE_SRC, encoding="utf-8")
    installer = Path("/content/ai_lipsync_install.py")
    installer.write_text(ENHANCE_FILES["ai_lipsync_install.py"], encoding="utf-8")
    cache_dir = str(CACHE.parent / "latentsync") if CACHE else ""
    install_env = {}
    if cache_dir or "H3_LATENTSYNC_CACHE" in os.environ:
        install_env["env"] = dict(os.environ, H3_LATENTSYNC_CACHE=cache_dir)
    subprocess.run([str(globals().get("_H3_PYTHON", sys.executable)), str(installer)], check=True, **install_env)
    install_studio_node("h3_latentsync", "ai_lipsync.py")

print(f"\\n✅ 模型就绪！ComfyUI 模型共 {total_bytes / 2**30:.1f} GiB，耗时 {(time.time() - t0) / 60:.1f} 分钟。")
_model_report = H3_STARTUP_REPORT["models"]
_model_report["seconds"] = round(time.monotonic() - _h3_model_start, 2)
_downloads = sum(f["source"] == "downloaded" for f in _model_report["files"])
print(f"[启动报告] 模型 {_model_report['seconds']} 秒 · 复用 {len(MODEL_LIST) - _downloads} 个 "
      f"({_model_report['reused_bytes']/2**30:.2f} GiB) · 新获取 {_downloads} 个 "
      f"({_model_report['downloaded_bytes']/2**30:.2f} GiB，按权重文件大小统计，独立口型环境另计)")
print("请运行 ③ 重启后端，在工作台点击连接检测以查看已安装的功能。")
"""
    ),
    code(
        "WORKER_FILES = " + repr(WORKER_FILES) + "\n"
        """import json, os, subprocess, sys, time, urllib.error, urllib.request

def show_colab_token(_random_token=ENABLE_TOKEN and not USE_CUSTOM_TOKEN):
    from google.colab import output
    if _random_token:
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

(COMFY / "input").mkdir(exist_ok=True)
(COMFY / "output").mkdir(exist_ok=True)
auth_dir = COMFY / "custom_nodes" / "h3_worker_auth"
auth_dir.mkdir(parents=True, exist_ok=True)
for filename, source in WORKER_FILES.items():
    (auth_dir / filename).write_text(source, encoding="utf-8")
worker_env = os.environ.copy()
worker_env.pop("HF_TOKEN", None)
worker_env.pop("CLOUDFLARE_TUNNEL_TOKEN", None)
worker_env.pop("TUNNEL_TOKEN", None)
worker_env["H3_AUTH_SHA256"] = hashlib.sha256(_worker_token.encode()).hexdigest() if ENABLE_TOKEN else ""
_h3_tunnel_session = os.urandom(16).hex()
worker_env["H3_TUNNEL_SESSION"] = _h3_tunnel_session if ENABLE_TOKEN else ""
worker_env.pop("H3_CHARACTER_LORA_DRIVE", None)
worker_env.pop("H3_OUTPUT_DRIVE", None)
if globals().get("OUTPUT_DRIVE") and globals().get("BACKUP_OUTPUTS_TO_DRIVE", False):
    if ENABLE_TOKEN:
        worker_env["H3_OUTPUT_DRIVE"] = str(OUTPUT_DRIVE)
        print(f"[Drive] 已开启成品自动备份：{OUTPUT_DRIVE}")
    else:
        print("⚠️ 访问保护已关闭，本次不启用 Drive 成品自动备份接口。")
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

def local_request(path, _token=_worker_token):
    url = "http://127.0.0.1:8188" + path
    if not _token:
        return url
    request = urllib.request.Request(url)
    request.add_unredirected_header("Authorization", "Bearer " + _token)
    return request

comfy_log = open("/content/comfyui.log", "w")
comfy_proc = subprocess.Popen(
    [
        str(globals().get("_H3_PYTHON", sys.executable)), "main.py",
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
# Even if the token popup or Cloudflare fails, a subsequent run can reconnect.
_h3_start_signature = _h3_signature
if ENABLE_TOKEN:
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

try:
    start_tunnel(globals())
except RuntimeError:
    if ENABLE_TOKEN and TUNNEL_PROVIDER == "auto" and not USE_NAMED_TUNNEL and not NGROK_DOMAIN:
        start_tunnel_watchdog(globals())
        print("已保留 ComfyUI，隧道守护会继续重试。首次连接请等待新地址。")
    raise
print("\\n" + "=" * 68)
print("🚀 H3 Colab 算力地址（复制到本地 H3 Colab Studio 顶部连接栏或 CLI）：")
print(f"   {tunnel_url}")
if ENABLE_TOKEN and TUNNEL_PROVIDER == "auto" and not USE_NAMED_TUNNEL and not NGROK_DOMAIN:
    print("工作台配对后会按需启动受口令保护的备用隧道。请在连接面板确认备用通道就绪。")
if (TUNNEL_PROVIDER == "auto" and not USE_NAMED_TUNNEL and not NGROK_DOMAIN
        and ("trycloudflare.com" in tunnel_url or "lhr.life" in tunnel_url)):
    print("提示：当前是临时地址，换实例或断线后会改变。固定地址只需配置一次：")
    print("  · 没有域名：Colab 密钥添加 NGROK_AUTHTOKEN，NGROK_DOMAIN 填免费的 Static Domain（如 my-h3.ngrok-free.app）")
    print("  · 有域名：勾选 USE_NAMED_TUNNEL，NAMED_TUNNEL_URL 填 https://h3.example.com，密钥添加 CLOUDFLARE_TUNNEL_TOKEN")
    print("  配合 USE_CUSTOM_TOKEN 和 H3_COLAB_TOKEN，之后启动会自动优先复用固定地址。")
print("=" * 68)
print("⚠️ 请勿公开分享此链接。Colab 运行时被回收后，需重新启动并更新连接。")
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

for cf_label, cf_path in (("Cloudflare 失败日志", Path("/content/cloudflared-failed.log")),
                          ("Cloudflare 当前日志", Path("/content/cloudflared.log"))):
    if cf_path.exists():
        cf_lines = [ln for ln in cf_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        print(f"=== {cf_label}（最近 20 行）===")
        print("\\n".join(cf_lines[-20:]) or "（空）")

if OPEN_NATIVE_COMFYUI and globals().get("ENABLE_TOKEN", False):
    print("当前令牌保护下请使用本地 H3 Colab Studio。原生网页不会发送访问令牌。")
elif OPEN_NATIVE_COMFYUI:
    from google.colab import output
    output.serve_kernel_port_as_window(8188, anchor_text="打开原生 ComfyUI 界面")
"""
    ),
]


WORKER_FORM = """#@markdown 默认保护 HTTP 和 WebSocket。关闭保护后任何知道公网地址的人都可使用此算力。
ENABLE_TOKEN = True  #@param {type:"boolean"}
#@markdown 勾选后读取 Colab 密钥 H3_COLAB_TOKEN。默认新启动时生成随机令牌。
USE_CUSTOM_TOKEN = False  #@param {type:"boolean"}
#@markdown **固定域名（推荐，一次配置长期不变）** · 有自有域名：勾选后读取 Colab 密钥 `CLOUDFLARE_TUNNEL_TOKEN`，把下方域名指向 `http://127.0.0.1:8188`。
USE_NAMED_TUNNEL = False  #@param {type:"boolean"}
#@markdown Cloudflare 固定隧道对应的公开 `https://` 地址（例如 `https://h3.example.com`）。
NAMED_TUNNEL_URL = ""  #@param {type:"string"}
#@markdown 没有域名：在 [ngrok](https://dashboard.ngrok.com/domains) 免费领取 1 个 Static Domain，Colab 密钥添加 `NGROK_AUTHTOKEN`，这里填 `my-h3.ngrok-free.app`。
NGROK_DOMAIN = ""  #@param {type:"string"}
#@markdown **临时隧道 / 回退方案** · `auto`（默认）：先用已配置的固定域名（含上次记住的），否则用 Cloudflare 临时地址并做公网自检，失败时自动切换备用。也可指定 `cloudflare`、`ngrok`、`localhost.run`。
TUNNEL_PROVIDER = "auto"  #@param ["auto", "cloudflare", "ngrok", "localhost.run"]
#@markdown **只换公网地址** · 后端正常但链接失效时使用。沿用原令牌、队列和成品，运行后取消勾选。
RECONNECT_TUNNEL = False  #@param {type:"boolean"}
#@markdown **完整重启** · 请先下载成品。检查队列空闲后再更换服务和地址，运行后取消勾选。
RESTART_WORKER = False  #@param {type:"boolean"}"""


def guarded_start(title, form, body, *, quick=False):
    """Both notebooks inspect the old worker before rebinding its authentication settings."""
    version = hashlib.sha256(body.encode()).hexdigest()
    if quick:
        settings = ", ".join(
            name for name in re.findall(r"^([A-Z_0-9]+) = ", form, re.M)
            if name not in ("MODEL_PROFILE", "USE_CUSTOM_TOKEN", "REBUILD_ENV", "VERIFY_DRIVE_MODELS", "RESTART_WORKER", "RECONNECT_TUNNEL")
        )
    else:
        # Cell ③ may follow a change of runtime, model suite or Drive settings in ①–②.
        settings = ("tuple(globals().get(k) for k in ('_H3_COMFY', '_H3_PYTHON', 'revisions', 'MODEL_LIST', "
                    "'INSTALL_LATENTSYNC', 'LORA_DRIVE', 'OUTPUT_DRIVE', 'DRIVE_DIRECT', "
                    "'TUNNEL_PROVIDER', 'NGROK_DOMAIN', 'USE_NAMED_TUNNEL', 'NAMED_TUNNEL_URL'))")
    source = [
        title,
        "import time",
        "_h3_run_start = time.monotonic()",
        '_h3_old_auth = globals().get("ENABLE_TOKEN", True), globals().get("USE_CUSTOM_TOKEN", False)',
        form,
        PROFILE_APPLY if quick else "",
        f'_h3_next_auth = {"True" if quick else "ENABLE_TOKEN"}, USE_CUSTOM_TOKEN',
        'ENABLE_TOKEN, USE_CUSTOM_TOKEN = _h3_old_auth',
        RECONNECT_SRC, "import hashlib",
        f"_h3_signature = hashlib.sha256(repr(({version!r}, _h3_next_auth, {settings})).encode()).hexdigest()",
        "_h3_restart = RESTART_WORKER" + (" or REBUILD_ENV or VERIFY_DRIVE_MODELS" if quick else ""),
        "_h3_reused = reuse_worker(globals(), _h3_signature, restart=_h3_restart, reconnect=RECONNECT_TUNNEL)",
        "if not _h3_reused:",
    ]
    if not quick:
        source += [
            '    from pathlib import Path',
            '    COMFY = Path(globals().get("_H3_COMFY", "/content/ComfyUI"))',
            '    if not COMFY.exists():',
            '        raise RuntimeError("请先运行单元格 ① 和 ②。")',
        ]
    source += [
        "    _worker_token = prepare_worker(globals(), *_h3_next_auth)",
        "    ENABLE_TOKEN, USE_CUSTOM_TOKEN = _h3_next_auth",
        textwrap.indent(body, "    "),
        "if _h3_reused:",
        '    H3_STARTUP_REPORT = {"models": {"downloaded_bytes": 0, "files": []}}' if quick else
        '    H3_STARTUP_REPORT = globals().get("H3_STARTUP_REPORT", {})',
        '    print("[启动报告] 保留原服务和队列，跳过启动步骤。")',
        "else:",
        '    H3_STARTUP_REPORT = globals().get("H3_STARTUP_REPORT", {})',
        '    _h3_service_action = "started"',
        'H3_STARTUP_REPORT.update(service=_h3_service_action, run_seconds=round(time.monotonic() - _h3_run_start, 2))',
        'H3_STARTUP_REPORT["profile"] = globals().get("MODEL_PROFILE", "自定义")',
        '_service_label = {"started":"服务就绪", "reused":"复用原服务", "tunnel":"重连隧道"}[_h3_service_action]',
        'print(f"[启动报告] {_service_label} · 本单元共 {H3_STARTUP_REPORT[\'run_seconds\']} 秒。查看明细可运行 H3_STARTUP_REPORT。")',
    ]
    return code("\n".join(source) + "\n")


WORKER_START = CELLS[3]["source"]
CELLS[3] = guarded_start("#@title ③ 启动 ComfyUI 算力后端 + Cloudflare Tunnel（复制地址和访问令牌）",
                         WORKER_FORM, WORKER_START)

QUICK_INTRO = """# H3 Colab Studio · 一格启动
选择 **L4 / A100**，保存笔记本到自己的 Drive。选择需要的模型，运行下方唯一的代码单元，按提示挂载私人 Google Drive。使用上次的设置时，只需运行这一格。

- **统一目录 `MyDrive/h3-colab`**。环境缓存（`environment/`）、模型（`models/`）、口型缓存（`latentsync/`）、人物 LoRA（`loras/`）和成品备份（`outputs/`）全部集中在 `MyDrive/<DRIVE_DIR>` 中，可修改 `DRIVE_DIR`。
- **选预设**。从人物图开始拍片选「SDXL 人物到 H3 视频」，只用官方 H3 生图选「只生图 · H3 Image」，轻量出图选「只生图 · SDXL」，仅对成片修复、补帧选「仅视频后期」。自定义保留下方每项勾选。
- **首次**准备环境并缓存所选模型。自定义默认 H3、增强套件、MiniMax-H3-Image（w4a8）和 SDXL 约需 **71 GB**，环境另计。启动后运行 `H3_STARTUP_REPORT` 可查看耗时、复用来源和新获取的权重字节数。
- **新实例**从 `MyDrive/h3-colab/environment` 恢复 Python 依赖和节点（仅校验 Python/ABI/路径，不再因无关预装包更新整包重装）。默认直接读取 `models/` 中的权重，首次加载可能较慢。Drive 较慢时可关闭 `DRIVE_DIRECT`，先把缓存复制到本机磁盘。请勿共享此目录。
- **成品自动备份到 Drive**。默认将每次完成的视频/图片/LoRA 同步落盘到 `MyDrive/h3-colab/outputs`，即使隧道断开或实例回收，换新实例后本机仍可直接找回成品，无需重算。
- **固定地址（推荐）**。先在 Colab 左侧「🔑 密钥」配置一次：**无域名**用免费 ngrok Static Domain，添加 `NGROK_AUTHTOKEN` 并在 `NGROK_DOMAIN` 填 `my-h3.ngrok-free.app`；**有域名**用 Cloudflare 固定隧道，添加 `CLOUDFLARE_TUNNEL_TOKEN`、勾选 `USE_NAMED_TUNNEL` 并填 `NAMED_TUNNEL_URL`（如 `https://h3.example.com`）。再配合 `H3_COLAB_TOKEN` + `USE_CUSTOM_TOKEN`，换新实例后地址和口令都不变；之后启动会自动优先复用固定地址。
- **零配置兜底**。没有固定域名时 `TUNNEL_PROVIDER = "auto"` 使用 Cloudflare 临时地址，并对生成的地址做公网 DNS 与 HTTPS 自检，临时隧道限流或未解析时自动切换到备用隧道（配置了 `NGROK_AUTHTOKEN` 时优先 ngrok，否则 `localhost.run`）。
- **同一内核**重复运行会尝试复用原服务和地址。若链接失效，保持原配置，只勾选 `RECONNECT_TUNNEL` 重跑，成功后取消勾选。用新地址和原令牌连接工作台，断线任务可点「查找原任务」。只重连隧道会保留队列和成品。
- **完整重启**前先下载成品。修改启动配置或勾选 `RESTART_WORKER`、`REBUILD_ENV`、`VERIFY_DRIVE_MODELS` 时，只有确认原队列空闲后才会重启。维护完成后取消勾选。
"""


def quick_cells():
    """Assemble the same three stages into one form without rerunning a live worker."""
    options, bodies = {}, []
    for cell in (*CELLS[1:3], code(WORKER_FORM)):
        lines = []
        for line in cell["source"].splitlines():
            if line.startswith(("#@title", "#@markdown")):
                continue
            match = re.fullmatch(r'([A-Z_0-9]+) = (.*?)  #@param (.*)', line)
            if match:
                name, default, spec = match.groups()
                options[name] = (default, spec)
                continue
            lines.append(line)
        bodies.append("\n".join(lines).replace(PROFILE_APPLY, ""))
    # Keep token protection on in the convenience notebook. Read the old
    # worker's settings before binding the new ones, including the token mode.
    fixed = {"PERSIST_STUDIO": "True", "USE_DRIVE_CACHE": "False"}
    options["DRIVE_DIRECT"] = ("True", options["DRIVE_DIRECT"][1])
    options["BACKUP_OUTPUTS_TO_DRIVE"] = ("True", options["BACKUP_OUTPUTS_TO_DRIVE"][1])
    labels = {
        "DRIVE_DIR": "Google Drive 统一存储目录（位于 MyDrive 下，默认 h3-colab，存放环境、模型、LoRA 与成品备份）。",
        "MODEL_PROFILE": PROFILE_LABEL,
        "INSTALL_H3": "H3 核心视频模型约 37 GB，下方增强套件依赖它；MiniMax-H3-Image 与它共用 16 GB 文本编码器，也可独立安装。",
        "INSTALL_ENHANCED": "增强视频套件约 13 GB；MiniMax-H3-Image（w4a8）约 +14 GB（独立安装约 30 GB）。",
        "H3_IMAGE_QUANT": "MiniMax-H3-Image 量化：w4a8（~12.5 GB，L4 更稳更快）或 int8_convrot（~21 GB，A100 推荐）。",
        "INSTALL_SDXL": "SDXL 约 7 GB，SD 1.5 约 4.3 GB。",
        "INSTALL_SEEDVR2": "可选视频后期：高清修复、补帧、口型同步。LatentSync 需独立环境，预留 18–20 GB 磁盘，含仅限非商业研究的 InsightFace 权重。",
        "DRIVE_DIRECT": "直接从 Drive 加载已验证模型。取消后先复制到实例磁盘。",
        "BACKUP_OUTPUTS_TO_DRIVE": "完成任务后自动备份成品到 Drive outputs/，断线或换实例也可直接拉取。",
        "USE_DRIVE_LORAS": "可选恢复人物 LoRA。训练时还需在工作台单独勾选备份。",
        "USE_CUSTOM_TOKEN": "可选使用 Colab 密钥 H3_COLAB_TOKEN，默认每次新启动时生成随机访问口令。",
        "USE_NAMED_TUNNEL": "固定域名（推荐）：有域名时勾选，用 Colab 密钥 CLOUDFLARE_TUNNEL_TOKEN 连接固定地址。",
        "NAMED_TUNNEL_URL": "Cloudflare 固定隧道对应的公开 https:// 地址（例如 https://h3.example.com）。",
        "NGROK_DOMAIN": "没有域名：免费的 ngrok Static Domain（例如 my-h3.ngrok-free.app），需配置 Colab 密钥 NGROK_AUTHTOKEN。",
        "TUNNEL_PROVIDER": "兜底方式：auto 优先固定域名，否则用临时隧道并在异常时自动切换 ngrok / localhost.run。",
        "NODE_REVISIONS_JSON": "高级设置：可选固定节点版本 JSON，默认沿用环境缓存。",
        "VERIFY_DRIVE_MODELS": "维护选项：完整复核模型、重建环境或强制重启。完成后取消勾选。",
        "RECONNECT_TUNNEL": "仅链接失效时勾选，重建隧道并保留队列、令牌和成品。完成后取消勾选。",
    }
    order = ["DRIVE_DIR", "MODEL_PROFILE", "INSTALL_H3", "INSTALL_ENHANCED", "INSTALL_IMAGE",
             "H3_IMAGE_QUANT", "INSTALL_SDXL", "INSTALL_SD15", "INSTALL_SEEDVR2", "INSTALL_RIFE",
             "INSTALL_LATENTSYNC", "DRIVE_DIRECT", "BACKUP_OUTPUTS_TO_DRIVE", "USE_DRIVE_LORAS",
             "USE_CUSTOM_TOKEN", "USE_NAMED_TUNNEL", "NAMED_TUNNEL_URL", "NGROK_DOMAIN",
             "TUNNEL_PROVIDER", "NODE_REVISIONS_JSON",
             "RECONNECT_TUNNEL", "VERIFY_DRIVE_MODELS", "REBUILD_ENV", "RESTART_WORKER"]
    if set(options) != set(order) | fixed.keys() | {"ENABLE_TOKEN"}:
        raise ValueError("快速启动与分步启动参数未同步。")
    source = []
    for name in order:
        if name in labels:
            source.append("#@markdown " + labels[name])
        default, spec = options[name]
        source.append(f"{name} = {default}  #@param {spec}")
    bodies[0] = bodies[0].replace("请继续运行 ② 准备模型。", "开始检查模型。")
    bodies[1] = bodies[1].replace("请运行 ③ 重启后端，在工作台点击连接检测以查看已安装的功能。", "正在启动后端…")
    bodies[-1] = WORKER_START
    body = "\n".join([f"{name} = {value}" for name, value in fixed.items()] + bodies)
    return [md(QUICK_INTRO), guarded_start("#@title 连接算力并启动工作台", "\n".join(source), body, quick=True)]


def _write(dest: Path, cells: list[dict]) -> Path:
    notebook = {
        "cells": cells,
        "metadata": {
            "accelerator": "GPU",
            "colab": {"provenance": [], "gpuType": "L4"},
            "kernelspec": {"name": "python3", "display_name": "Python 3"},
        },
        "nbformat": 4,
        "nbformat_minor": 0,
    }
    for name, source in {**WORKER_FILES, **ENHANCE_FILES, "runtime_cache.py": ARCHIVE_SRC,
                         "model_cache.py": MODEL_CACHE_SRC, "studio_runtime.py": RUNTIME_SRC,
                         "reconnect.py": RECONNECT_SRC}.items():
        compile(source, name, "exec")
    for idx, cell in enumerate(cells):
        if cell["cell_type"] == "code":
            compile(cell["source"], f"{dest.name}:cell{idx}", "exec")
    dest.write_text(json.dumps(notebook, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return dest


def build(output_path: Path | None = None) -> Path:
    return _write(output_path or COLAB_DIR / "H3_Colab_Worker.ipynb", CELLS)


def build_quick(output_path: Path | None = None) -> Path:
    return _write(output_path or COLAB_DIR / "H3_Quick_Start.ipynb", quick_cells())


if __name__ == "__main__":
    out = build()
    print(f"Built {out} ({len(CELLS)} cells)")
    print(f"Built {build_quick()} (one code cell)")
