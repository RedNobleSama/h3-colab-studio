"""Configuration, paths, and secret management for H3 Colab Studio."""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent
TEMPLATES_DIR = PACKAGE_ROOT / "templates"
GUIDES_DIR = PACKAGE_ROOT / "guides"
STATIC_DIR = PACKAGE_ROOT / "static"

DATA_DIR = Path(os.environ.get("H3_STUDIO_DATA") or (PROJECT_ROOT / "data")).resolve()
LIBRARY_DIR = DATA_DIR / "library"
THUMBS_DIR = LIBRARY_DIR / "thumbs"
OUTPUTS_DIR = DATA_DIR / "outputs"
GUIDES_CACHE_DIR = DATA_DIR / "guides_cache"
TMP_DIR = DATA_DIR / "tmp"

CONFIG_PATH = DATA_DIR / "config.json"
SECRETS_PATH = Path(os.environ.get("H3_STUDIO_SECRETS") or (DATA_DIR / "secrets.json")).resolve()
JOBS_PATH = DATA_DIR / "jobs.json"
ASSETS_PATH = LIBRARY_DIR / "assets.json"
STATS_PATH = DATA_DIR / "stats.json"

FPS = 24
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".avi"}
AUDIO_EXT = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac"}

DEFAULT_CONFIG: dict[str, Any] = {
    "colab_url": "",
    "rewriter": {
        "provider": "gemini",  # "gemini" | "openai"
        "temperature": 0.7,
        "top_p": 0.85,
        "max_length": 8192,
        "image_side": 768,
        "video_frames": 8,
        "gemini": {
            "api_key": "",
            "model": "gemini-2.5-flash",
        },
        "openai": {
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini",
        },
    },
    "steps": {
        "normal": [12, 6],
        "fast": [8, 4],
    },
    "loras": {
        "drama": ["53", "400", "404"],
        "action": ["342", "344", "343"],
    },
    "intensity_multipliers": {
        "low": 0.6,
        "mid": 1.0,
        "high": 1.3,
    },
    "extend": {
        "context_length": "22",
        "audio_context_length": 24,
        "tail_seconds": 3.0,
    },
    "ph3": {
        "unet": "Minimax-h3_Singularity_x_10Eros-Max_PRISM_int8.safetensors",
        "lora": "p-h3-image_lora_bf16.safetensors",
        "clip": "p-h3-image_text_encoder_int8_convrot.safetensors",
        "vae": "p-h3-image_vae_int8_convrot.safetensors",
        "sigmas": "1.0, 0.984753, 0.967905, 0.951688, 0.925372, 0.881923, 0.810083, 0.528718, 0.0",
    },
}

DEFAULT_STATS: dict[str, Any] = {
    "pre": 22.0,
    "low_step": 6.5,
    "high_step": 18.0,
    "transition": 3.0,
    "post": 24.0,
    "img_pre": 18.0,
    "img_step": 2.2,
    "rewrite": 8.0,
    "runs": 0,
}

_SECRET_PATHS = (("rewriter", "gemini"), ("rewriter", "openai"))
STORAGE_LOCK = threading.RLock()


def ensure_dirs() -> None:
    for d in (DATA_DIR, LIBRARY_DIR, THUMBS_DIR, OUTPUTS_DIR, GUIDES_CACHE_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_json(path: Path, default: Any) -> Any:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return copy.deepcopy(default)


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def normalize_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def load_config() -> dict[str, Any]:
    with STORAGE_LOCK:
        ensure_dirs()
        saved = load_json(CONFIG_PATH, {})
        cfg = deep_merge(copy.deepcopy(DEFAULT_CONFIG), saved)
        cfg["colab_url"] = normalize_url(cfg.get("colab_url", ""))
        secrets = load_json(SECRETS_PATH, {})
        for sec_a, sec_b in _SECRET_PATHS:
            if secrets.get(sec_b):
                cfg[sec_a][sec_b]["api_key"] = secrets[sec_b]
        return cfg


def public_config(cfg: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(cfg)
    for sec_a, sec_b in _SECRET_PATHS:
        sect = out[sec_a][sec_b]
        sect["has_key"] = bool(sect.get("api_key"))
        sect["api_key"] = ""
    return out


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    """Update config; empty api_key preserves stored key, '__CLEAR__' deletes it."""
    with STORAGE_LOCK:
        ensure_dirs()
        old = load_config()
        filtered = {k: copy.deepcopy(patch[k]) for k in DEFAULT_CONFIG if k in patch}
        if "colab_url" in filtered:
            filtered["colab_url"] = normalize_url(str(filtered["colab_url"]))

        secrets = load_json(SECRETS_PATH, {})
        for sec_a, sec_b in _SECRET_PATHS:
            sect = filtered.get(sec_a, {}).get(sec_b)
            if isinstance(sect, dict):
                sect.pop("has_key", None)
                incoming = sect.pop("api_key", None)
                if incoming == "__CLEAR__":
                    secrets.pop(sec_b, None)
                elif isinstance(incoming, str) and incoming.strip():
                    secrets[sec_b] = incoming.strip()
                elif old[sec_a][sec_b].get("api_key"):
                    secrets[sec_b] = old[sec_a][sec_b]["api_key"]

        stored = deep_merge(load_json(CONFIG_PATH, {}), filtered)
        for sec_a, sec_b in _SECRET_PATHS:
            stored.get(sec_a, {}).get(sec_b, {}).pop("api_key", None)
        save_json(CONFIG_PATH, stored)

        if secrets or SECRETS_PATH.exists():
            save_json(SECRETS_PATH, secrets)
        return load_config()
