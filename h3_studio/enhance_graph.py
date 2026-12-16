"""ComfyUI video restoration workflows. H3 and SD weights are not required."""
from __future__ import annotations

from typing import Any


SEED_MODEL = "seedvr2_3b_fp8_e4m3fn.safetensors"
SEED_VAE = "seedvr2_ema_vae_fp16.safetensors"
RIFE_MODEL = "rife_v4.26.safetensors"
RESOLUTIONS = (720, 1080, 1440, 2160)

# H3EnhanceVideo invokes the native nodes inside a bounded frame loop. They
# must also be present when the user points the studio at a pinned worker.
_NATIVE = {
    "seedvr2": ("SeedVR2Preprocess", "SeedVR2Conditioning", "SeedVR2PostProcessing",
                "VAEEncode", "KSampler", "VAEDecode"),
    "rife": ("FrameInterpolate",),
    "latentsync": (),
}
_INPUT_TYPES = {
    "H3LatentSync": {"video": "STRING", "audio": "STRING"},
    "H3EnhanceVideo": {
        "video": "VIDEO", "fps": "FLOAT", "resolution": "INT", "model": "MODEL", "vae": "VAE",
        "interp_model": "INTERP_MODEL",
    },
}


def build_workflow(video: str, *, seedvr2: bool, rife: bool, latentsync: bool,
                   audio: str = "", resolution: int = 1080, fps: float = 24.0) -> dict[str, Any]:
    """Use one queued prompt, retaining the soundtrack of the last video stage."""
    flags = (seedvr2, rife, latentsync)
    if not all(type(flag) is bool for flag in flags) or not any(flags):
        raise ValueError("请至少选择一种 AI 视频增强功能。")
    if type(fps) not in (int, float) or not 1 <= fps <= (60 if rife else 120):
        raise ValueError("原片帧率应为 1–120 fps，使用两倍补帧时应不超过 60 fps。")
    if seedvr2 and (type(resolution) is not int or resolution not in RESOLUTIONS):
        raise ValueError("高清修复支持 720p、1080p、2K（1440p）或 4K（2160p）。")
    for name in (video, audio) if latentsync and audio else (video,):
        if not isinstance(name, str) or not name.strip() or name in (".", "..") or any(
            char in name for char in ("/", "\\", "\0")
        ):
            raise ValueError("算力端返回的素材文件名无效。")

    graph = {}
    if latentsync:
        graph["latentsync"] = {"class_type": "H3LatentSync", "inputs": {"video": video, "audio": audio or video}}
        source = ["latentsync", 0]
    else:
        graph["load"] = {"class_type": "LoadVideo", "inputs": {"file": video}}
        source = ["load", 0]

    if seedvr2 or rife:
        params = {"video": source, "fps": float(fps), "resolution": resolution if seedvr2 else 0}
        if seedvr2:
            graph["model"] = {"class_type": "UNETLoader",
                              "inputs": {"unet_name": SEED_MODEL, "weight_dtype": "default"}}
            graph["vae"] = {"class_type": "VAELoader", "inputs": {"vae_name": SEED_VAE}}
            params.update(model=["model", 0], vae=["vae", 0])
        if rife:
            graph["interp"] = {"class_type": "FrameInterpolationModelLoader", "inputs": {"model_name": RIFE_MODEL}}
            params["interp_model"] = ["interp", 0]
        graph["enhance"] = {"class_type": "H3EnhanceVideo", "inputs": params}
        source = ["enhance", 0]
    graph["sv"] = {"class_type": "SaveVideo", "inputs": {
        "video": source, "filename_prefix": "H3ColabStudio/enhance", "format": "mp4", "format.codec": "h264",
    }}
    return graph


def _choices(spec: Any) -> list:
    if isinstance(spec, list) and spec:
        if isinstance(spec[0], list):
            return spec[0]
        if len(spec) > 1 and isinstance(spec[1], dict) and isinstance(spec[1].get("options"), list):
            return spec[1]["options"]
    return []


def required_node_types() -> set[str]:
    """Node classes inspected by missing_features, for per-node inventory probes."""
    names: set[str] = set()
    for feature, native in _NATIVE.items():
        names.update(native)
        flags = {key: key == feature for key in _NATIVE}
        names.update(node["class_type"] for node in build_workflow("check.mp4", **flags).values())
    return names


def missing_features(catalog: dict[str, Any]) -> dict[str, list[str]]:
    """Return per-feature deficits, including nodes, incompatible inputs and weights."""
    deficits = {}
    for feature, native in _NATIVE.items():
        flags = {key: key == feature for key in _NATIVE}
        graph = build_workflow("check.mp4", **flags)
        missing = {name for name in native if not isinstance(catalog.get(name), dict)}
        for node in graph.values():
            name, params = node["class_type"], node["inputs"]
            entry = catalog.get(name)
            if not isinstance(entry, dict):
                missing.add(name)
                continue
            inputs = entry.get("input", {})
            if not isinstance(inputs, dict) or not all(isinstance(inputs.get(k, {}), dict)
                                                       for k in ("required", "optional")):
                missing.add(name)
                continue
            required = inputs.get("required", {})
            specs = {**required, **inputs.get("optional", {})}
            if name in _INPUT_TYPES:
                missing.update(f"{name}.{key}" for key in required.keys() - params.keys())
                for key in params:
                    spec = specs.get(key)
                    if not isinstance(spec, list) or not spec or spec[0] != _INPUT_TYPES[name][key]:
                        missing.add(f"{name}.{key}")
                if entry.get("output", ["VIDEO"]) != ["VIDEO"]:
                    missing.add(f"{name}.VIDEO")
            for key, value in params.items():
                if isinstance(value, str) and value.endswith(".safetensors") and value not in _choices(specs.get(key)):
                    missing.add(value)
        deficits[feature] = sorted(missing)
    return deficits
