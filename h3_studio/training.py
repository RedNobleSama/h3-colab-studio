"""Build a native ComfyUI LoRA training job from validated Studio assets."""
from __future__ import annotations

import json
import re
from typing import Any

from . import sd
from .comfy_client import _model_choices, _sd_checkpoints
from .workflows import resolve_seed

SIDES = {"sdxl": 768, "sd15": 512}


def options(req: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(req, dict):
        raise ValueError("训练请求必须是 JSON 对象。")
    base = {k: req[k] for k in ("engine", "checkpoint") if k in req}
    checkpoint = sd.options(base, has_image=False)["checkpoint"]
    name, trigger = req.get("name"), req.get("trigger")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", name):
        raise ValueError("模型名需为 1–48 个英文字母、数字、下划线或连字符。")
    if not isinstance(trigger, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,31}", trigger):
        raise ValueError("触发词需以英文字母开头，共 2–32 个英文字母、数字或下划线。")
    steps, rank = req.get("steps", 300), req.get("rank", 8)
    rate, seed, backup = req.get("learning_rate", 0.0001), req.get("seed", -1), req.get("backup", False)
    if type(steps) is not int or not 10 <= steps <= 2000:
        raise ValueError("训练步数需为 10–2000 的整数。")
    if type(rank) is not int or rank not in (4, 8, 16, 32):
        raise ValueError("LoRA 秩需为 4、8、16 或 32。")
    if type(rate) not in (float, int) or not 0.000001 <= rate <= 0.001:
        raise ValueError("学习率需在 0.000001 到 0.001 之间。")
    if type(seed) is not int or not -1 <= seed < 2**53:
        raise ValueError("训练种子需为 -1 或不超过 9007199254740991 的非负整数。")
    if type(backup) is not bool:
        raise ValueError("Google Drive 备份开关无效。")

    items = req.get("images")
    if not isinstance(items, list) or not 2 <= len(items) <= 32:
        raise ValueError("请选择 2–32 张不同的训练图片。")
    images, seen = [], set()
    for index, item in enumerate(items, 1):
        aid = item.get("id") if isinstance(item, dict) else None
        if not isinstance(aid, str) or not aid.strip() or aid != aid.strip() or aid in seen:
            raise ValueError(f"第 {index} 张训练图片缺少有效素材编号或存在重复。")
        seen.add(aid)
        caption = item.get("caption", "")
        if not isinstance(caption, str) or len(caption.strip()) > 300 or not caption.strip().isprintable():
            raise ValueError(f"第 {index} 张图片的说明需为不超过 300 个字符的单行文本。")
        images.append({"id": aid, "caption": caption.strip()})
    return {"name": name, "trigger": trigger, "engine": base["engine"], "checkpoint": checkpoint,
            "steps": steps, "rank": rank, "learning_rate": rate, "seed": resolve_seed(seed),
            "backup": backup, "images": images}


def filenames(run_id: str, count: int) -> list[str]:
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("训练编号无效。")
    if type(count) is not int or not 2 <= count <= 32:
        raise ValueError("训练图片数量无效。")
    return [f"h3train_{run_id}_{i}.png" for i in range(count)]


# The experimental node evolves upstream. Only use known controls, and never
# let a different training algorithm or an existing adapter be chosen by default.
_TRAIN = {
    "model": "MODEL", "latents": "LATENT", "positive": "CONDITIONING",
    "batch_size": 1, "grad_accumulation_steps": 1, "steps": "INT", "learning_rate": "FLOAT",
    "rank": "INT", "optimizer": "AdamW", "loss_function": "MSE", "seed": "INT",
    "training_dtype": "bf16", "lora_dtype": "bf16", "quantized_backward": False,
    "algorithm": "LoRA", "gradient_checkpointing": True, "checkpoint_depth": 1,
    "offloading": False, "existing_lora": "[None]", "bucket_mode": False, "bypass_mode": False,
}
_OPTIONAL_CONTROLS = {"bucket_mode", "bypass_mode", "quantized_backward", "existing_lora", "checkpoint_depth",
                      "offloading"}
_NODES = {
    "CheckpointLoaderSimple": ({"ckpt_name": "COMBO"}, ["MODEL", "CLIP", "VAE"]),
    "H3LoRAInputs": ({"vae": "VAE", "clip": "CLIP", "dataset": "STRING"}, ["LATENT", "CONDITIONING"]),
    "TrainLoraNode": (_TRAIN, ["LORA_MODEL"]),
    "H3SaveCharacterLoRA": ({"lora": "LORA_MODEL", "engine": "COMBO", "name": "STRING", "trigger": "STRING",
                             "checkpoint": "STRING", "steps": "INT", "rank": "INT",
                             "run_id": "STRING", "backup": "BOOLEAN"}, []),
}


def _specs(catalog: dict, name: str) -> dict:
    node = catalog.get(name)
    if not isinstance(node, dict):
        raise ValueError(f"缺少 {name}，请用新版 Colab 笔记本安装训练节点并重启算力端。")
    fields, outputs = _NODES[name]
    inputs = node.get("input")
    if (not isinstance(inputs, dict) or not isinstance(inputs.get("required"), dict)
            or not isinstance(inputs.get("optional") or {}, dict)):
        raise ValueError(f"无法读取 {name} 节点参数。")
    required = inputs["required"]
    specs = {**required, **(inputs.get("optional") or {})}
    missing = fields.keys() - specs.keys()
    if name == "TrainLoraNode":
        missing -= _OPTIONAL_CONTROLS
    incompatible = missing | (required.keys() - fields.keys())
    for key, value in fields.items():
        if key not in specs:
            continue
        spec = specs[key]
        if not isinstance(spec, list) or not spec or (len(spec) > 1 and not isinstance(spec[1], dict)):
            incompatible.add(key)
            continue
        kind = spec[0]
        if isinstance(kind, list) or kind == "COMBO":
            choices = _model_choices(node, key)
            if not isinstance(choices, list) or (value != "COMBO" and value not in choices):
                incompatible.add(key)
        elif kind != {int: "INT", bool: "BOOLEAN"}.get(type(value), value):
            incompatible.add(key)
    if incompatible:
        raise ValueError(f"{name} 参数不兼容（{'、'.join(sorted(incompatible))}），请更新算力端。")
    if "output" in node and (not isinstance(node["output"], list) or node["output"][:len(outputs)] != outputs):
        raise ValueError(f"{name} 输出类型不兼容，请更新算力端。")
    if name == "H3LoRAInputs" and node.get("output_is_list", [True, True]) != [True, True]:
        raise ValueError("训练数据节点缺少逐图输出，请更新算力端。")
    if name == "TrainLoraNode" and node.get("is_input_list", True) is not True:
        raise ValueError("训练节点不支持配对图片和说明列表，请更新算力端。")
    if name == "H3SaveCharacterLoRA" and node.get("output_node") is False:
        raise ValueError("缺少可执行的 LoRA 保存节点，请更新算力端。")
    return specs


def _inspect(catalog: dict[str, Any]) -> tuple[dict, dict]:
    if not isinstance(catalog, dict):
        raise ValueError("无法读取算力端的训练节点。")
    specs = {name: _specs(catalog, name) for name in _NODES}
    checkpoints = _sd_checkpoints(catalog)
    if not checkpoints:
        raise ValueError("未检测到可训练的 SD 模型，请在 Colab ② 安装 SDXL 或 SD 1.5。")
    if not any(engine in _model_choices(catalog["H3SaveCharacterLoRA"], "engine") for engine in SIDES):
        raise ValueError("当前保存节点不支持 SDXL 或 SD 1.5。")
    backup = specs["H3SaveCharacterLoRA"]["backup"]
    drive = len(backup) > 1 and isinstance(backup[1], dict) and backup[1].get("default") is True
    return {"checkpoints": checkpoints, "drive_available": drive}, specs


def capabilities(catalog: dict[str, Any]) -> dict[str, Any]:
    return _inspect(catalog)[0]


def _check_ranges(values: dict, specs: dict) -> None:
    for field, value in values.items():
        if type(value) not in (int, float):
            continue
        spec = specs[field]
        bounds = spec[1] if len(spec) > 1 else {}
        low, high = bounds.get("min", value), bounds.get("max", value)
        if type(low) not in (int, float) or type(high) not in (int, float) or not low <= value <= high:
            raise ValueError(f"训练参数 {field} 超出算力端支持的范围。")


def build(params: dict[str, Any], run_id: str, names: list[str], catalog: dict) -> dict[str, Any]:
    """Validate the complete graph before any selected media leaves the desktop."""
    params = options(params)
    if names != filenames(run_id, len(params["images"])):
        raise ValueError("训练图片文件名或顺序无效。")
    caps, specs = _inspect(catalog)
    if params["checkpoint"] not in caps["checkpoints"]:
        raise ValueError("所选训练底模未安装，请重新检测连接。")
    if params["engine"] not in _model_choices(catalog["H3SaveCharacterLoRA"], "engine"):
        raise ValueError("当前训练节点不支持此 SD 引擎。")
    if params["backup"] and not caps["drive_available"]:
        raise ValueError("未启用 Google Drive 备份，请重新运行 Colab ② 并重启算力端，或取消勾选备份。")
    manifest = {"run_id": run_id, "side": SIDES[params["engine"]], "images": []}
    prefix = params["trigger"] + " person"
    for filename, item in zip(names, params["images"]):
        caption = prefix + (", " + item["caption"] if item["caption"] else "")
        manifest["images"].append({"file": filename, "caption": caption})
    train = {k: v for k, v in _TRAIN.items() if k in specs["TrainLoraNode"]}
    train.update(model=["ckpt", 0], latents=["dataset", 0], positive=["dataset", 1])
    train.update({k: params[k] for k in ("steps", "rank", "learning_rate", "seed")})
    save = {k: params[k] for k in ("engine", "name", "trigger", "checkpoint", "steps", "rank", "backup")}
    save.update(lora=["train", 0], run_id=run_id)
    _check_ranges(train, specs["TrainLoraNode"])
    _check_ranges(save, specs["H3SaveCharacterLoRA"])
    return {
        "ckpt": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": params["checkpoint"]}},
        "dataset": {"class_type": "H3LoRAInputs", "inputs": {
            "vae": ["ckpt", 2], "clip": ["ckpt", 1], "dataset": json.dumps(manifest, ensure_ascii=False),
        }},
        "train": {"class_type": "TrainLoraNode", "inputs": train},
        "save_lora": {"class_type": "H3SaveCharacterLoRA", "inputs": save},
    }
