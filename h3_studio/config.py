"""Configuration, paths, and secret management for H3 Colab Studio."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import threading
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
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
MIN_VIDEO_SECONDS = 4.0
MAX_VIDEO_SECONDS = 150.0
MAX_VIDEO_FRAMES = 3592  # Largest 17k + 5 frame count <= ComfyUI node max 3600 (~149.7s @ 24fps)
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".avi"}
AUDIO_EXT = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac"}

DEFAULT_CONFIG: dict[str, Any] = {
    "colab_url": "",
    "auto_tunnel_sync": True,
    "auto_free_on_switch": False,
    "rewriter": {
        "provider": "gemini",  # "gemini" | "openai"
        "vision_provider": "same",  # "same" | "gemini" | "openai"
        "vision_model": "",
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
    "h3_image": {
        "unet": "minimax_h3_image_pruned_w4a8.safetensors",
        "unet_candidates": [
            "minimax_h3_image_pruned_w4a8.safetensors",
            "minimax_h3_image_pruned_int8_convrot.safetensors",
            "minimax_h3_image_pruned_fp8_scaled.safetensors",
            "minimax_h3_image_pruned_nvfp4.safetensors",
            "minimax_h3_image_pruned_bf16.safetensors",
        ],
        "clip": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
        "clip_candidates": [
            "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
            "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        ],
        "vae": "minimax_h3_image_vae_fp16.safetensors",
        "steps": 6,
        "cfg": 1.0,
        "sampler_name": "euler",
        "scheduler": "simple",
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


@contextmanager
def file_lock(path: Path, *, blocking: bool = True) -> Iterator[bool]:
    """An advisory lock shared by the CLI and Web process, released on exit or crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
            except OSError:
                if blocking:
                    raise
                yield False
                return
        else:
            import fcntl

            try:
                fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
        yield True


@contextmanager
def storage_transaction() -> Iterator[None]:
    """Keep the read/modify/replace sequence atomic across processes. Never hold during I/O to Colab."""
    with STORAGE_LOCK, file_lock(DATA_DIR / ".storage.lock"):
        yield


def ensure_dirs() -> None:
    for d in (DATA_DIR, LIBRARY_DIR, THUMBS_DIR, OUTPUTS_DIR, GUIDES_CACHE_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_json(path: Path, default: Any) -> Any:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return copy.deepcopy(default)


@contextmanager
def staged_json(path: Path, data: Any) -> Iterator[Path]:
    """Finish writing a replacement on the target filesystem before committing it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


def save_json(path: Path, data: Any) -> None:
    with staged_json(path, data) as staged:
        staged.replace(path)


def deep_merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def normalize_url(url: str) -> str:
    if not isinstance(url, str):
        raise ValueError("算力地址应为文本。")
    url = url.strip()
    if url and not url.startswith(("http://", "https://")):
        if "://" in url:
            raise ValueError("算力地址须使用 HTTP 或 HTTPS。")
        url = "https://" + url
    if url:
        try:
            parsed = urllib.parse.urlsplit(url)
            valid = parsed.hostname and parsed.port != 0 and parsed.username is None and not parsed.netloc.endswith(":")
        except ValueError:
            valid = False
        if not valid or any(c in url for c in "?#\\") or not url.isprintable() or " " in url:
            raise ValueError("请使用完整的 Colab 地址，访问令牌请单独填写，不要放在链接中。")
    return url.rstrip("/")


def _worker_key(url: str) -> str:
    # Include the scheme, port and base path. Never fall back to another tunnel's token.
    return hashlib.sha256(normalize_url(url).encode()).hexdigest()


def openai_binding(base_url: str) -> str:
    """Identify the exact API root, including scheme, port and path."""
    if not isinstance(base_url, str):
        raise ValueError("OpenAI 兼容接口地址应为文本。")
    root = base_url.strip().rstrip("/").removesuffix("/chat/completions")
    return hashlib.sha256(root.encode()).hexdigest()


def checked_worker_token(url: str, token: str) -> str:
    if not isinstance(token, str):
        raise ValueError("Colab 访问令牌应为文本。")
    token = token.strip()
    if token:
        parsed = urllib.parse.urlsplit(normalize_url(url))
        if parsed.scheme != "https" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("使用访问令牌时请填写 HTTPS 地址或本机回环地址。")
        if len(token) > 512 or not token.isascii() or any(not 33 <= ord(c) <= 126 for c in token):
            raise ValueError("Colab 访问令牌包含无效字符。")
    return token


_session_tokens: dict[str, str] = {}


@contextmanager
def temporary_worker_token(url: str, token: str | None) -> Iterator[None]:
    """Let a standalone smoke check and its download thread share a non-persistent token."""
    if not token:
        yield
        return
    key = _worker_key(url)
    with STORAGE_LOCK:
        if key in _session_tokens:
            raise RuntimeError("此算力地址已有临时凭据。")
        _session_tokens[key] = checked_worker_token(url, token)
    try:
        yield
    finally:
        with STORAGE_LOCK:
            _session_tokens.pop(key, None)


def worker_token(url: str) -> str:
    if not url:
        return ""
    key = _worker_key(url)
    with STORAGE_LOCK:
        if key in _session_tokens:
            return _session_tokens[key]
    tokens = load_json(SECRETS_PATH, {}).get("colab_tokens", {})
    return checked_worker_token(url, tokens.get(key, ""))


def _read_config() -> dict[str, Any]:
    ensure_dirs()
    saved = load_json(CONFIG_PATH, {})
    cfg = deep_merge(copy.deepcopy(DEFAULT_CONFIG), saved)
    try:
        cfg["colab_url"] = normalize_url(cfg.get("colab_url", ""))
    except ValueError:
        # A persisted legacy URL can contain credentials. Do not display or use it,
        # but allow the user to replace it and keep the rest of their settings.
        cfg["colab_url"] = ""
    secrets = load_json(SECRETS_PATH, {})
    cfg["has_colab_token"] = bool(secrets.get("colab_tokens", {}).get(_worker_key(cfg["colab_url"])))
    for sec_a, sec_b in _SECRET_PATHS:
        if secrets.get(sec_b):
            if sec_b == "openai" and "openai_binding" in secrets:
                if secrets["openai_binding"] != openai_binding(cfg[sec_a][sec_b]["base_url"]):
                    cfg[sec_a][sec_b]["api_key"] = ""
                    continue
            cfg[sec_a][sec_b]["api_key"] = secrets[sec_b]
    return cfg


def load_config() -> dict[str, Any]:
    # Config and secrets are separate files but must describe the same revision.
    with storage_transaction():
        return _read_config()


def public_config(cfg: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(cfg)
    out.pop("colab_token", None)
    out.pop("colab_tokens", None)
    for sec_a, sec_b in _SECRET_PATHS:
        sect = out[sec_a][sec_b]
        sect["has_key"] = bool(sect.get("api_key"))
        sect["api_key"] = ""
    return out


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    """An empty api_key preserves the key only at the same endpoint. '__CLEAR__' deletes it."""
    with storage_transaction():
        ensure_dirs()
        old = _read_config()
        filtered = {k: copy.deepcopy(patch[k]) for k in DEFAULT_CONFIG if k in patch}
        if "rewriter" in filtered:
            rw = filtered["rewriter"]
            if not isinstance(rw, dict) or rw.get("vision_provider", "same") not in ("same", "gemini", "openai"):
                raise ValueError("请选择可用的看图服务。")
            if "vision_model" in rw:
                model = rw["vision_model"]
                if not isinstance(model, str) or len(model) > 200 or not model.isprintable():
                    raise ValueError("请填写 200 字以内的看图模型名称。")
                rw["vision_model"] = model.strip()
        if "auto_free_on_switch" in filtered and not isinstance(filtered["auto_free_on_switch"], bool):
            raise ValueError("自动释放显存选项必须为布尔值。")
        if "auto_tunnel_sync" in filtered and not isinstance(filtered["auto_tunnel_sync"], bool):
            raise ValueError("自动同步地址选项必须为布尔值。")
        if "colab_url" in filtered:
            filtered["colab_url"] = normalize_url(filtered["colab_url"])

        secrets = load_json(SECRETS_PATH, {})
        if "colab_token" in patch and patch["colab_token"] != "":
            url = filtered.get("colab_url", old["colab_url"])
            if not url:
                raise ValueError("保存访问令牌时请同时指定 Colab 地址。")
            tokens = secrets.setdefault("colab_tokens", {})
            if patch["colab_token"] == "__CLEAR__":
                tokens.pop(_worker_key(url), None)
            elif incoming := checked_worker_token(url, patch["colab_token"]):
                tokens[_worker_key(url)] = incoming
        for sec_a, sec_b in _SECRET_PATHS:
            sect = filtered.get(sec_a, {}).get(sec_b)
            if isinstance(sect, dict):
                sect.pop("has_key", None)
                incoming = sect.pop("api_key", None)
                key = incoming.strip() if isinstance(incoming, str) else ""
                if sec_b == "openai":
                    previous = old[sec_a][sec_b]
                    binding = openai_binding(sect.get("base_url", previous["base_url"]))
                    if key == "__CLEAR__":
                        secrets.pop("openai_binding", None)
                    elif key or previous.get("api_key"):
                        if not key and binding != openai_binding(previous["base_url"]):
                            raise ValueError("改写接口地址已变更，请填写新地址的 API Key，或明确清除原 Key 后保存。")
                        secrets["openai_binding"] = binding
                if key == "__CLEAR__":
                    secrets.pop(sec_b, None)
                elif key:
                    secrets[sec_b] = key
                elif old[sec_a][sec_b].get("api_key"):
                    secrets[sec_b] = old[sec_a][sec_b]["api_key"]

        stored = deep_merge(load_json(CONFIG_PATH, {}), filtered)
        for sec_a, sec_b in _SECRET_PATHS:
            stored.get(sec_a, {}).get(sec_b, {}).pop("api_key", None)
        # Publish the key and its binding together before the new URL. A crash
        # between the two writes must never pair a new URL with a legacy key.
        if secrets or SECRETS_PATH.exists():
            save_json(SECRETS_PATH, secrets)
        save_json(CONFIG_PATH, stored)
        return _read_config()
