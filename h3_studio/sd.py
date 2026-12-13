"""Stable Diffusion checkpoint selection, resolution buckets and sampling options."""
from __future__ import annotations

import json
import math
from functools import lru_cache
from typing import Any

from .config import DEFAULT_CONFIG, TEMPLATES_DIR

DEFAULT_CHECKPOINTS = {
    "sdxl": "sd_xl_base_1.0.safetensors",
    "sd15": "v1-5-pruned-emaonly.safetensors",
}
SD_ENGINES = tuple(DEFAULT_CHECKPOINTS)
LABELS = {"sdxl": "SDXL 1.0", "sd15": "SD 1.5"}
SAMPLER = "dpmpp_2m"
SCHEDULER = "karras"

# Keep the latent area near 1024² for XL and 512² for v1.5, even for wide images.
_XL_SIZES = {
    "1:1": (1024, 1024),
    "16:9": (1344, 768),
    "9:16": (768, 1344),
    "4:3": (1152, 896),
    "3:4": (896, 1152),
    "21:9": (1536, 640),
}


def image_dims(engine: str, aspect: str, source: tuple[int, int] | None = None) -> tuple[int, int]:
    if aspect == "auto" and source and min(source) > 0:
        ratio = source[0] / source[1]
        # Include portrait cinema and intermediate ratios when fitting a source image.
        buckets = [*_XL_SIZES.values(), (640, 1536), (1216, 832), (832, 1216),
                   (1408, 704), (704, 1408)]
        width, height = min(buckets, key=lambda wh: abs(math.log(wh[0] / wh[1] / ratio)))
    elif aspect == "auto":
        width, height = _XL_SIZES["1:1"]
    elif aspect in _XL_SIZES:
        width, height = _XL_SIZES[aspect]
    else:
        raise ValueError("不支持的 SD 图片画幅。")
    return (width, height) if engine == "sdxl" else (width // 2, height // 2)


def valid_checkpoint(name: Any) -> bool:
    """ComfyUI checkpoint choices are relative to models/checkpoints on Colab."""
    return (
        isinstance(name, str) and name.lower().endswith(".safetensors")
        and all(part not in ("", ".", "..") for part in name.split("/"))
        and not any(c in name for c in ("\\", ":")) and name.isprintable()
    )


@lru_cache(maxsize=1)
def _h3_adapters() -> set[str]:
    graph = json.loads((TEMPLATES_DIR / "wf_enhanced.json").read_text(encoding="utf-8"))
    names = {node["inputs"]["lora_name"] for node in graph.values() if "lora_name" in node.get("inputs", {})}
    names.add(DEFAULT_CONFIG["ph3"]["lora"])
    return names


def valid_lora(name: Any) -> bool:
    return valid_checkpoint(name) and name.split("/")[-1] not in _h3_adapters()


def _number(value: Any, label: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{label} 必须在 {low} 到 {high} 之间。")
    return float(value)


def adapters(req: dict[str, Any], engine: str) -> dict[str, Any]:
    """Preserve the original single-adapter fields. An optional second adapter runs last."""
    result = {}
    for prefix, label in (("", "LoRA"), ("style_", "风格 LoRA")):
        file_key, weight_key = prefix + "lora_name", prefix + "lora_strength"
        name = req.get(file_key, "")
        if name == "":
            if weight_key in req:
                raise ValueError(f"请先选择一项 SD {label}。")
            continue
        if not valid_lora(name):
            raise ValueError(f"请选择 models/loras 中适用于 SD 的 {label} .safetensors 文件。")
        family = name.split("/", 1)[0].lower()
        if family in SD_ENGINES and family != engine:
            raise ValueError(f"该 {label} 位于 {LABELS[family]} 目录，请切换到对应的生图引擎。")
        if prefix and "lora_name" not in result:
            raise ValueError("叠加风格前请先选择第一项 LoRA。只用一种时请放在第一项。")
        if name == result.get("lora_name"):
            raise ValueError("两项 LoRA 请使用不同的文件。")
        result[file_key] = name
        result[weight_key] = _number(req.get(weight_key, 0.5 if prefix else 1.0), label + " 强度", -2, 2)
    return result


def comparison_prefix(req: dict[str, Any]) -> str:
    """The control omits exactly the final adapter. Validate before any paid processing."""
    engine = req.get("engine")
    if engine not in SD_ENGINES:
        raise ValueError("同种子对照只适用于 SDXL 和 SD 1.5。")
    stack = adapters(req, engine)
    prefix = "style_" if "style_lora_name" in stack else ""
    if not stack.get(prefix + "lora_strength"):
        raise ValueError("同种子对照需要选择 LoRA，最后一项强度不能为 0。")
    return prefix


def options(req: dict[str, Any], has_image: bool) -> dict[str, Any]:
    """Validate all settings before uploading a source image or queuing any work."""
    engine = req.get("engine")
    if engine not in SD_ENGINES:
        raise ValueError("请选择 SDXL 1.0 或 SD 1.5。")
    checkpoint = req.get("checkpoint", DEFAULT_CHECKPOINTS[engine])
    if not valid_checkpoint(checkpoint):
        raise ValueError("请选择 Colab 的 models/checkpoints 中的 .safetensors 模型文件。")
    for family, filename in DEFAULT_CHECKPOINTS.items():
        if checkpoint.split("/")[-1] == filename and engine != family:
            raise ValueError(f"该模型对应 {LABELS[family]}，请切换生图引擎。")
    negative = req.get("negative_prompt", "")
    if not isinstance(negative, str):
        raise ValueError("反向提示词必须是文本。")
    steps = req.get("steps", 25)
    if type(steps) is not int or not 1 <= steps <= 100:
        raise ValueError("SD 采样步数必须是 1 到 100 之间的整数。")
    seed = req.get("seed", -1)
    if type(seed) is not int or not -1 <= seed < 2**64:
        raise ValueError("SD 种子须为 -1 或无符号 64 位整数。")
    if not has_image and "denoise" in req:
        raise ValueError("只有图生图可以调整重绘幅度，请先选择一张图片。")
    return {
        **adapters(req, engine),
        "checkpoint": checkpoint,
        "negative_prompt": negative.strip(),
        "steps": steps,
        "cfg": _number(req.get("cfg", 7.0), "CFG", 0, 30),
        "denoise": _number(req.get("denoise", 0.7), "重绘幅度", 0.01, 1) if has_image else 1.0,
    }
