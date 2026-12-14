"""ComfyUI workflows for MiniMax H3 video, P-H3-Image and Stable Diffusion."""
from __future__ import annotations

import json
import random
from typing import Any

from . import sd
from .config import FPS, MAX_VIDEO_FRAMES, TEMPLATES_DIR

TEMPLATE_ENHANCED = TEMPLATES_DIR / "wf_enhanced.json"

# Node IDs in wf_enhanced.json
N_COND, N_SAMPLER, N_SCHED, N_SHIFT, N_BRIDGE = "265", "397", "261", "333", "402"
N_VAE, N_AVAE, N_CLIP, N_LEN, N_SECONDS = "36", "37", "38", "250", "259"
N_DECODE, N_ADECODE = "253", "254"
PREVIEW_ONLY = ("401", "329", "364", "51", "252")

# Image workflows share sampler/save IDs with the progress monitor and downloader.
N_IMG_ENC, N_IMG_SAMPLER, N_IMG_SAVE = "ienc", "isamp", "isave"

ASPECTS: dict[str, tuple[int, int]] = {
    "16:9": (16, 9),
    "9:16": (9, 16),
    "1:1": (1, 1),
    "4:3": (4, 3),
    "3:4": (3, 4),
    "21:9": (21, 9),
}

IMAGE_SIZES: dict[str, int] = {
    "1K": 1024,
    "1.3K": 1344,
    "1.6K": 1664,
    "2K": 2048,
    "2.7K": 2720,
}


def round32(x: float) -> int:
    return max(32, int(round(x / 32.0)) * 32)


def video_dims(aspect: str, resolution: str, auto_size: tuple[int, int] | None = None) -> tuple[int, int]:
    short = int(str(resolution).rstrip("pP"))
    if aspect == "auto" and auto_size and auto_size[0] and auto_size[1]:
        a, b = auto_size
    else:
        a, b = ASPECTS.get(aspect, (16, 9))
    w, h = (short * a / b, short) if a >= b else (short, short * b / a)
    return round32(w), round32(h)


def image_dims(aspect: str, size_key: str, first_ref_size: tuple[int, int] | None = None) -> tuple[int, int]:
    long_side = IMAGE_SIZES.get(size_key, 1344)
    if aspect == "auto":
        a, b = first_ref_size if (first_ref_size and first_ref_size[0] and first_ref_size[1]) else (1, 1)
    else:
        a, b = ASPECTS.get(aspect, (1, 1))
    w, h = (long_side, long_side * b / a) if a >= b else (long_side * a / b, long_side)
    return round32(w), round32(h)


def _bypass(wf: dict[str, Any], node_id: str, port: str = "model") -> None:
    upstream = wf[node_id]["inputs"][port]
    for other in wf.values():
        for k, v in other["inputs"].items():
            if v == [node_id, 0]:
                other["inputs"][k] = upstream
    del wf[node_id]


def resolve_seed(seed: Any) -> int:
    if seed in (None, "", -1, "-1"):
        return random.randint(0, 2**48 - 1)
    return int(seed)


def build_enhanced_video_workflow(
    cfg: dict[str, Any],
    final_prompt: str,
    task: str,
    chosen: dict[str, list[dict[str, Any]]],
    *,
    seconds: float,
    size: tuple[int, int],
    fast: bool = True,
    intensity: str = "off",
    seed: Any = -1,
    extend_tail_remote: str | None = None,
    last_frame_remote: str | None = None,
    stylized_lora: bool = False,
) -> tuple[dict[str, Any], int, int, int]:
    """Build full MiniMax H3 workflow (SelfLift + Semantic Bridge + LoRAs + optional Motion Context).

    Returns (workflow_dict, seed, total_steps, transition_step).
    """
    wf: dict[str, Any] = json.loads(TEMPLATE_ENHANCED.read_text(encoding="utf-8"))
    for node_id in ("329", "401"):
        if node_id in wf:
            _bypass(wf, node_id)
    for node_id in PREVIEW_ONLY:
        wf.pop(node_id, None)

    width, height = size

    if task == "Ref2VA":
        ref = wf[N_COND]["inputs"]
        for k in [k for k in ref if k.startswith("ref_") and "." in k]:
            del ref[k]
        for i, item in enumerate(chosen.get("image", [])):
            wf[f"ri{i}"] = {"class_type": "LoadImage", "inputs": {"image": item["remote_name"]}}
            ref[f"ref_images.ref_image_{i}"] = [f"ri{i}", 0]
        for i, item in enumerate(chosen.get("video", [])):
            wf[f"rv{i}"] = {"class_type": "LoadVideo", "inputs": {"file": item["remote_name"]}}
            wf[f"rc{i}"] = {"class_type": "GetVideoComponents", "inputs": {"video": [f"rv{i}", 0]}}
            ref[f"ref_videos.ref_video_{i}"] = [f"rc{i}", 0]
            if item.get("has_audio") and item.get("use_audio", True):
                ref[f"ref_video_audios.ref_video_audio_{i}"] = [f"rc{i}", 1]
        for i, item in enumerate(chosen.get("audio", [])):
            wf[f"ra{i}"] = {"class_type": "LoadAudio", "inputs": {"audio": item["remote_name"]}}
            ref[f"ref_audios.ref_audio_{i}"] = [f"ra{i}", 0]
        ref["prompt"] = final_prompt
        ref["width"] = width
        ref["height"] = height
    else:
        old = wf[N_COND]["inputs"]
        node_inputs: dict[str, Any] = {
            "clip": [N_CLIP, 0],
            "vae": [N_VAE, 0],
            "prompt": final_prompt,
            "width": width,
            "height": height,
            "length": old["length"],
        }
        frames = chosen.get("image", [])
        slots = {"I2VA": ["first_frame"], "FL2VA": ["first_frame", "last_frame"], "L2VA": ["last_frame"]}.get(task, [])
        for i, (slot, item) in enumerate(zip(slots, frames)):
            wf[f"kf{i}"] = {"class_type": "LoadImage", "inputs": {"image": item["remote_name"]}}
            wf[f"ks{i}"] = {
                "class_type": "ImageScale",
                "inputs": {
                    "image": [f"kf{i}", 0],
                    "upscale_method": "lanczos",
                    "width": width,
                    "height": height,
                    "crop": "center",
                },
            }
            node_inputs[slot] = [f"ks{i}", 0]
        wf[N_COND] = {"class_type": "MiniMaxH3ImageToVideo", "inputs": node_inputs}

    wf[N_SECONDS]["inputs"]["value"] = float(seconds)
    total_steps, low_steps = cfg["steps"]["fast" if fast else "normal"]
    wf[N_SCHED]["inputs"]["steps"] = int(total_steps)
    wf[N_SAMPLER]["inputs"]["transition_step"] = int(low_steps)
    # Automatically enable highres_tiling at 1080p+ so SelfLift stays within GPU VRAM.
    wf[N_SAMPLER]["inputs"]["highres_tiling"] = bool(min(width, height) >= 1024)
    actual_seed = resolve_seed(seed)
    wf[N_SAMPLER]["inputs"]["seed"] = actual_seed

    images_out: list[Any] = [N_DECODE, 0]
    audio_out: list[Any] = [N_ADECODE, 0]
    if extend_tail_remote:
        ext = cfg["extend"]
        wf["ev"] = {"class_type": "LoadVideo", "inputs": {"file": extend_tail_remote}}
        wf["ec"] = {"class_type": "GetVideoComponents", "inputs": {"video": ["ev", 0]}}
        wf["mc"] = {
            "class_type": "MiniMaxH3MotionContext",
            "inputs": {
                "conditioning": [N_BRIDGE, 0],
                "vae": [N_VAE, 0],
                "latent": [N_COND, 1],
                "context_length": str(ext["context_length"]),
                "audio_context_length": int(ext["audio_context_length"]),
                "context_frames": ["ec", 0],
                # We pass decoded frames. Masked hold requires the previous latent.
                "hold": "pinned",
                "geiru_drop": False,
                "sound_release": 12,
                "audio_vae": [N_AVAE, 0],
                "context_audio": ["ec", 1],
            },
        }
        wf[N_SAMPLER]["inputs"]["positive"] = ["mc", 0]
        wf["mt"] = {
            "class_type": "MiniMaxH3MotionContextTrim",
            "inputs": {
                "images": images_out,
                "trim_frames": ["mc", 1],
                "audio": audio_out,
                "fps": float(FPS),
                "match_tail": True,
            },
        }
        images_out, audio_out = ["mt", 0], ["mt", 1]

    if last_frame_remote:
        # H3 rounds length up to 17k+5. The stock last_frame input would
        # anchor a discarded frame whenever the final cut has grid padding.
        # AddGuide takes a zero-based pixel frame index *before* context trim.
        # Append it after Motion Context, retaining both the head and the refs.
        wf["end_image"] = {"class_type": "LoadImage", "inputs": {"image": last_frame_remote}}
        wf["end_guide"] = {
            "class_type": "MiniMaxH3AddGuide",
            "inputs": {
                "positive": wf[N_SAMPLER]["inputs"]["positive"],
                "latent": [N_COND, 1],
                "vae": [N_VAE, 0],
                "image": ["end_image", 0],
                "frame_idx": round(seconds * FPS) - 1,
            },
        }
        wf[N_SAMPLER]["inputs"]["positive"] = ["end_guide", 0]

    wf["cv"] = {"class_type": "CreateVideo", "inputs": {"images": images_out, "audio": audio_out, "fps": float(FPS)}}
    wf["sv"] = {
        "class_type": "SaveVideo",
        "inputs": {
            "video": ["cv", 0],
            "filename_prefix": "H3ColabStudio/h3",
            "format": "mp4",
            "format.codec": "h264",
        },
    }

    if "332" in wf and isinstance(wf["332"].get("inputs"), dict):
        wf["332"]["inputs"]["verbose"] = False

    # Bypass stylized MysticXXX LoRA by default so ordinary scenes keep natural faces & lighting.
    if not stylized_lora and "400" in wf:
        _bypass(wf, "400")
    # Ref2VA flex LoRA only belongs on Ref2VA runs, not pure T2VA/I2VA/FL2VA.
    if task != "Ref2VA" and "53" in wf:
        _bypass(wf, "53")

    mult = cfg["intensity_multipliers"].get(intensity)
    for node_id in cfg["loras"]["action"]:
        node = wf.get(node_id)
        if node is None:
            continue
        if mult is None:
            _bypass(wf, node_id)
        else:
            base = float(node["inputs"]["strength_model"])
            # Keep H3_SPEED_slider moderate (<= 1.3) to prevent frantic/jittery motion.
            if node_id == "343":
                base = min(base, 1.0)
            node["inputs"]["strength_model"] = round(base * float(mult), 4)

    return wf, actual_seed, int(total_steps), int(low_steps)


def build_lite_video_workflow(
    final_prompt: str,
    task: str,
    chosen: dict[str, list[dict[str, Any]]],
    *,
    seconds: float,
    size: tuple[int, int],
    seed: Any = -1,
    steps: int = 6,
) -> tuple[dict[str, Any], int, int, int]:
    """Build pure-native 6-step MiniMax H3 workflow (only needs 37GB base models, zero custom nodes)."""
    width, height = size
    actual_seed = resolve_seed(seed)

    wf: dict[str, Any] = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {
                "unet_name": "Minimax-h3_Singularity_x_10Eros-Max_PRISM_int8.safetensors",
                "weight_dtype": "default",
            },
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
                "type": "minimax",
                "device": "default",
            },
        },
        "3": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"},
        },
        "4": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"},
        },
        "56": {"class_type": "PrimitiveFloat", "inputs": {"value": float(seconds)}},
        "58": {
            "class_type": "ComfyMathExpression",
            "inputs": {
                "expression": f"min({MAX_VIDEO_FRAMES}, max(5, round(a * 24)) + (5 - (max(5, round(a * 24)) % 17)) % 17)",
                "values.a": ["56", 0],
            },
        },
        "59": {
            "class_type": "BlockSparseAttention",
            "inputs": {
                "selection": "sol-attn",
                "selection.tau": 1.3,
                "start_percent": 0.2,
                "end_percent": 1,
                "dense_blocks": "",
                "min_tokens": 12288,
                "extra_tokens": 256,
                "sink_conditioning": "exact_kv_and_rows",
                "verbose": False,
                "model": ["1", 0],
            },
        },
        "55": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["7", 0]}},
        "54": {
            "class_type": "KSampler",
            "inputs": {
                "seed": actual_seed,
                "steps": int(steps),
                "cfg": 1,
                "sampler_name": "res_multistep",
                "scheduler": "simple",
                "denoise": 1,
                "model": ["59", 0],
                "positive": ["7", 0],
                "negative": ["55", 0],
                "latent_image": ["7", 1],
            },
        },
        "13": {"class_type": "VAEDecode", "inputs": {"samples": ["54", 0], "vae": ["3", 0]}},
        "14": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["54", 0], "vae": ["4", 0]}},
        "15": {
            "class_type": "CreateVideo",
            "inputs": {"fps": float(FPS), "images": ["13", 0], "audio": ["14", 0]},
        },
        "sv": {
            "class_type": "SaveVideo",
            "inputs": {
                "filename_prefix": "H3ColabStudio/h3_lite",
                "format": "mp4",
                "format.codec": "h264",
                "video": ["15", 0],
            },
        },
    }

    if task == "Ref2VA":
        cond_in: dict[str, Any] = {
            "prompt": final_prompt,
            "width": width,
            "height": height,
            "length": ["58", 1],
            "ref_image_size": "match",
            "clip": ["2", 0],
            "vae": ["3", 0],
            "audio_vae": ["4", 0],
        }
        for i, item in enumerate(chosen.get("image", [])):
            wf[f"ri{i}"] = {"class_type": "LoadImage", "inputs": {"image": item["remote_name"]}}
            cond_in[f"ref_images.ref_image_{i}"] = [f"ri{i}", 0]
        for i, item in enumerate(chosen.get("video", [])):
            wf[f"rv{i}"] = {"class_type": "LoadVideo", "inputs": {"file": item["remote_name"]}}
            wf[f"rc{i}"] = {"class_type": "GetVideoComponents", "inputs": {"video": [f"rv{i}", 0]}}
            cond_in[f"ref_videos.ref_video_{i}"] = [f"rc{i}", 0]
            if item.get("has_audio") and item.get("use_audio", True):
                cond_in[f"ref_video_audios.ref_video_audio_{i}"] = [f"rc{i}", 1]
        for i, item in enumerate(chosen.get("audio", [])):
            wf[f"ra{i}"] = {"class_type": "LoadAudio", "inputs": {"audio": item["remote_name"]}}
            cond_in[f"ref_audios.ref_audio_{i}"] = [f"ra{i}", 0]
        wf["7"] = {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": cond_in}
    else:
        cond_in = {
            "clip": ["2", 0],
            "vae": ["3", 0],
            "prompt": final_prompt,
            "width": width,
            "height": height,
            "length": ["58", 1],
        }
        frames = chosen.get("image", [])
        slots = {"I2VA": ["first_frame"], "FL2VA": ["first_frame", "last_frame"], "L2VA": ["last_frame"]}.get(task, [])
        for i, (slot, item) in enumerate(zip(slots, frames)):
            wf[f"kf{i}"] = {"class_type": "LoadImage", "inputs": {"image": item["remote_name"]}}
            wf[f"ks{i}"] = {
                "class_type": "ImageScale",
                "inputs": {
                    "image": [f"kf{i}", 0],
                    "upscale_method": "lanczos",
                    "width": width,
                    "height": height,
                    "crop": "center",
                },
            }
            cond_in[slot] = [f"ks{i}", 0]
        wf["7"] = {"class_type": "MiniMaxH3ImageToVideo", "inputs": cond_in}

    return wf, actual_seed, int(steps), 0


def build_ph3_image_workflow(
    cfg: dict[str, Any],
    prompt: str,
    size: tuple[int, int],
    refs: list[dict[str, Any]],
    seed: Any = -1,
) -> tuple[dict[str, Any], int]:
    """Build P-H3-Image workflow (text-to-image or up to 8-image editing on top of H3 PRISM UNET)."""
    if len(refs) > 8:
        raise ValueError("P-H3-Image 编辑最多支持 8 张参考图（第 1 张为待编辑主图）。")
    p = cfg["ph3"]
    w, h = size
    actual_seed = resolve_seed(seed)

    g: dict[str, Any] = {
        "iu": {"class_type": "UNETLoader", "inputs": {"unet_name": p["unet"], "weight_dtype": "default"}},
        "ilo": {
            "class_type": "LoraLoaderBypassModelOnly",
            "inputs": {"model": ["iu", 0], "lora_name": p["lora"], "strength_model": 1.0},
        },
        "ish": {
            "class_type": "MiniMaxH3SigmaShift",
            "inputs": {"model": ["ilo", 0], "shift_video": 1.0, "shift_audio": 1.0},
        },
        "il": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": p["clip"], "type": "minimax", "device": "default"},
        },
        "iv": {"class_type": "VAELoader", "inputs": {"vae_name": p["vae"]}},
        N_IMG_ENC: {
            "class_type": "PH3ImageConditioning",
            "inputs": {"clip": ["il", 0], "vae": ["iv", 0], "prompt": prompt, "width": w, "height": h},
        },
        "ig": {"class_type": "BasicGuider", "inputs": {"model": ["ish", 0], "conditioning": [N_IMG_ENC, 0]}},
        "in": {"class_type": "RandomNoise", "inputs": {"noise_seed": actual_seed}},
        "is": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "im": {"class_type": "ManualSigmas", "inputs": {"sigmas": p["sigmas"]}},
        N_IMG_SAMPLER: {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {
                "noise": ["in", 0],
                "guider": ["ig", 0],
                "sampler": ["is", 0],
                "sigmas": ["im", 0],
                "latent_image": [N_IMG_ENC, 1],
            },
        },
        "id": {"class_type": "VAEDecode", "inputs": {"samples": [N_IMG_SAMPLER, 0], "vae": ["iv", 0]}},
        N_IMG_SAVE: {"class_type": "SaveImage", "inputs": {"images": ["id", 0], "filename_prefix": "H3ColabStudio/img"}},
    }
    for i, item in enumerate(refs, start=1):
        g[f"ir{i}"] = {"class_type": "LoadImage", "inputs": {"image": item["remote_name"]}}
        g[N_IMG_ENC]["inputs"][f"images.image_{i}"] = [f"ir{i}", 0]
    return g, actual_seed


def build_sd_image_workflow(
    prompt: str, size: tuple[int, int], params: dict[str, Any], *,
    source_image: str | None = None, seed: int = -1,
) -> tuple[dict[str, Any], int]:
    """Use native ComfyUI nodes and a single checkpoint containing UNet, CLIP and VAE."""
    width, height = size
    actual_seed = resolve_seed(seed)
    model, clip, vae = ["ckpt", 0], ["ckpt", 1], ["ckpt", 2]
    graph = {
        "ckpt": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": params["checkpoint"]}},
    }
    for prefix, node in (("", "sd_lora"), ("style_", "sd_style_lora")):
        if not params.get(prefix + "lora_name"):
            continue
        strength = params[prefix + "lora_strength"]
        graph[node] = {
            "class_type": "LoraLoader",
            "inputs": {"model": model, "clip": clip, "lora_name": params[prefix + "lora_name"],
                       "strength_model": strength, "strength_clip": strength},
        }
        model, clip = [node, 0], [node, 1]
    graph["pos"] = {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": clip}}
    graph["neg"] = {"class_type": "CLIPTextEncode", "inputs": {"text": params["negative_prompt"], "clip": clip}}
    if source_image:
        graph["source"] = {"class_type": "LoadImage", "inputs": {"image": source_image}}
        graph["scale"] = {
            "class_type": "ImageScale",
            "inputs": {"image": ["source", 0], "width": width, "height": height,
                       "upscale_method": "lanczos", "crop": "center"},
        }
        graph["latent"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["scale", 0], "vae": vae}}
    else:
        graph["latent"] = {
            "class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1},
        }
    graph[N_IMG_SAMPLER] = {
        "class_type": "KSampler",
        "inputs": {
            "model": model, "seed": actual_seed, "steps": params["steps"], "cfg": params["cfg"],
            "sampler_name": sd.SAMPLER, "scheduler": sd.SCHEDULER, "denoise": params["denoise"],
            "positive": ["pos", 0], "negative": ["neg", 0], "latent_image": ["latent", 0],
        },
    }
    graph["decode"] = {"class_type": "VAEDecode", "inputs": {"samples": [N_IMG_SAMPLER, 0], "vae": vae}}
    graph[N_IMG_SAVE] = {
        "class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": "H3ColabStudio/sd"},
    }
    return graph, actual_seed


def check_image_wiring(entry: dict[str, Any], remote_names: list[str], engine: str = "ph3") -> str | None:
    """Reject an edit that ran without the requested reference image(s)."""
    if not remote_names:
        return None
    ran = (entry.get("prompt") or [None, None, {}])[2]
    if engine in sd.SD_ENGINES:
        # Follow the executed graph, not just a LoadImage that may be disconnected.
        node = ran.get(N_IMG_SAMPLER, {})
        for port, class_type in (("latent_image", "VAEEncode"), ("pixels", "ImageScale"), ("image", "LoadImage")):
            link = node.get("inputs", {}).get(port)
            node = ran.get(link[0], {}) if isinstance(link, list) and link else {}
            if node.get("class_type") != class_type:
                return f"SD 图生图未正确接入 {class_type}，请检查输入图和工作流。"
        if node.get("inputs", {}).get("image") != remote_names[0]:
            return "SD 图生图实际使用的图片与所选图片不一致。"
        return None
    enc = ran.get(N_IMG_ENC, {})
    for i, rname in enumerate(remote_names, start=1):
        link = enc.get("inputs", {}).get(f"images.image_{i}")
        src = ran.get(link[0], {}) if isinstance(link, list) and link else {}
        if src.get("class_type") != "LoadImage" or src.get("inputs", {}).get("image") != rname:
            return f"参考图第 {i} 张未正确接入 {enc.get('class_type', 'PH3ImageConditioning')} 的 images.image_{i}"
    return None


def find_saved_video(entry: dict[str, Any]) -> dict[str, Any] | None:
    outputs = entry.get("outputs") or {}
    ordered = [outputs[k] for k in ("sv", "16", "364") if k in outputs] + list(outputs.values())
    for node_out in ordered:
        for key in ("images", "gifs", "videos", "video"):
            for f in node_out.get(key) or []:
                if (
                    isinstance(f, dict)
                    and f.get("type", "output") == "output"
                    and str(f.get("filename", "")).lower().endswith((".mp4", ".webm", ".mkv", ".mov"))
                ):
                    return f
    return None


def find_saved_image(entry: dict[str, Any]) -> dict[str, Any] | None:
    for f in (entry.get("outputs") or {}).get(N_IMG_SAVE, {}).get("images") or []:
        if isinstance(f, dict) and f.get("type", "output") == "output":
            return f
    return None


def execution_error(entry: dict[str, Any]) -> str:
    for name, msg in (entry.get("status") or {}).get("messages") or []:
        if name == "execution_error" and isinstance(msg, dict):
            detail = str(msg.get("exception_message", "")).strip()
            diagnostic = f"{msg.get('exception_type', '')} {detail}".lower()
            if "out of memory" in diagnostic or "outofmemory" in diagnostic:
                detail += " 显存不足。请等待队列空闲后释放显存，降低分辨率或缩短视频，也可切换至更大显存的 GPU。"
            return f"{msg.get('node_type', 'ComfyUI')}: {detail}"
    return "ComfyUI 执行失败"
