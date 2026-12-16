"""Local asset library, job submission, remote upload sync, progress estimation, and auto-download."""
from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, BinaryIO

from PIL import Image, UnidentifiedImageError

from . import (action_logic, action_repair, cast, cast_review, checkpoints, continuity, direction, enhance, lora_jobs, media, performance,
               post_drafts, projects, sd, sequence, sound_prompt, soundtrack, storyboard, transfers)
from .comfy_client import COMFY, MONITOR, ComfyError, PromptRejected, WorkerReadError, verify_prompt_row
from .config import (
    ASSETS_PATH,
    DEFAULT_STATS,
    FPS,
    JOBS_PATH,
    LIBRARY_DIR,
    MAX_VIDEO_FRAMES,
    MAX_VIDEO_SECONDS,
    MIN_VIDEO_SECONDS,
    OUTPUTS_DIR,
    STATS_PATH,
    STORAGE_LOCK,
    THUMBS_DIR,
    TMP_DIR,
    ensure_dirs,
    file_lock,
    load_config,
    load_json,
    normalize_url,
    save_json,
    storage_transaction,
)
from .media import conform_video, detect_kind, extract_last_frame, join_clips, make_thumbnail, probe_media
from .rewriter import (
    MENTION_RE,
    SAFE_ERRORS, check_destination, for_vision, raw_video_prompt, replace_mentions, rewrite_image_prompt, rewrite_sd_prompt, rewrite_video_prompt,
    strip_sd_references, with_character_reference,
)
from .workflows import (
    DEFAULT_IMAGE_ENGINE,
    H3_IMAGE_MAX_REFS,
    build_enhanced_video_workflow,
    build_h3_image_workflow,
    build_lite_video_workflow,
    build_sd_image_workflow,
    check_image_wiring,
    execution_error,
    find_saved_image,
    find_saved_video,
    image_dims,
    video_dims,
)

logger = logging.getLogger(__name__)
REMOTE_STATES = ("queued", "running", "unconfirmed")
TRANSFER_STATES = ("downloading", "joining")
LOCAL_STATES = TRANSFER_STATES + ("preparing", "submitting", "directing", "checking_actions")
POLL_STATES = REMOTE_STATES + LOCAL_STATES
ACTIVE_STATES = POLL_STATES + ("review",)
_SYNC_FIELDS = {"sync_failures", "sync_error", "sync_notice", "sync_since", "retry_after"}
_SYNCING: set[str] = set()
_TRANSFERRING: set[str] = set()
REF_WORK = 1280 * 720 * 240  # baseline reference work unit


def _safe_filename(name: str) -> str:
    clean = Path(name).name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(clean).stem).strip("._") or "asset"
    ext = Path(clean).suffix.lower()
    return f"{stem[:48]}{ext}"


# ------------------------------------------------------------------ Asset Library


def list_assets() -> list[dict[str, Any]]:
    with STORAGE_LOCK:
        ensure_dirs()
        return load_json(ASSETS_PATH, [])


def get_asset(asset_id: str) -> dict[str, Any]:
    for item in list_assets():
        if item["id"] == asset_id:
            return item
    raise ValueError(f"素材不存在：{asset_id}")


def _library_image_path(asset: dict[str, Any]) -> Path | None:
    filename = asset.get("file")
    if asset.get("kind") != "image" or not isinstance(filename, str) or Path(filename).name != filename:
        return None
    path = LIBRARY_DIR / filename
    return path if not path.is_symlink() and path.is_file() else None


def _update_character_profile(asset_id: str, profile: dict[str, Any] | None, *, views=None, voice_id=None) -> dict[str, Any]:
    # Decode outside the global write lock, then verify the same image is still present.
    path = _library_image_path(get_asset(asset_id))
    if path is None:
        raise ValueError("人物档案仅适用于素材库中存在的图片。")
    try:
        probe_media(path, "image")
    except Exception as exc:
        raise ValueError("无法读取人物图片，请重新导入。") from exc

    with storage_transaction():
        assets = load_json(ASSETS_PATH, [])
        asset = next((item for item in assets if item["id"] == asset_id), None)
        if asset is None or _library_image_path(asset) != path:
            raise ValueError("人物图片已发生变化，请刷新素材库后重试。")
        if profile is None:
            if "character_profile" not in asset:
                return asset
            del asset["character_profile"]
        else:
            if views is None:
                previous = asset.get("character_profile", {})
                views = previous.get("views", {})
                if voice_id is None:
                    voice_id = previous.get("voice_id")
            profile.update(cast.links({a["id"]: a for a in assets}, asset_id, views, voice_id))
            asset["character_profile"] = profile
        save_json(ASSETS_PATH, assets)
        return asset


_PROFILE_REFERENCE = re.compile(
    r"[@＠<＜]\s*(?:图片|圖片|影片|视频|視頻|音频|音頻|音訊|主体|主體|Picture|Image|Video|Audio|Subject)\s*\d+",
    re.IGNORECASE,
)


def character_fields(name: str, description: str = "") -> dict[str, str]:
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
        raise ValueError("人物名称应为 1–40 个字符。")
    if not isinstance(description, str) or len(description.strip()) > 300:
        raise ValueError("外观要点应为不超过 300 个字符的文本。")
    profile = {"name": name.strip(), "description": description.strip()}
    for text in profile.values():
        if re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]", text) or _PROFILE_REFERENCE.search(text):
            raise ValueError("人物名称和外观要点不能包含换行、控制字符或媒体引用。")
    return profile


def set_character_profile(asset_id: str, name: str, description: str = "", *, views=None, voice_id=None) -> dict[str, Any]:
    profile = character_fields(name, description)
    return _update_character_profile(asset_id, profile, views=views, voice_id=voice_id)


def remove_character_profile(asset_id: str) -> dict[str, Any]:
    return _update_character_profile(asset_id, None)


def scene_title(name: str) -> str:
    if not isinstance(name, str) or len(name.strip()) > 40 or not name.strip().isprintable():
        raise ValueError("场景名称最多 40 个字符。")
    return name.strip()


def set_scene(asset_id: str, name: str) -> dict[str, Any]:
    name = scene_title(name)
    with storage_transaction():
        assets = load_json(ASSETS_PATH, [])
        asset = next((a for a in assets if a["id"] == asset_id), None)
        if not asset or not _library_image_path(asset):
            raise ValueError("请使用素材库中的图片作为场景。")
        if name:
            asset["scene_name"] = name
        else:
            asset.pop("scene_name", None)
        save_json(ASSETS_PATH, assets)
        return asset


def add_asset_bytes(filename: str, data: bytes, *, source_job_id: str | None = None,
                    sd_recipe: dict[str, Any] | None = None) -> dict[str, Any]:
    return add_asset_stream(filename, io.BytesIO(data), len(data), source_job_id=source_job_id, sd_recipe=sd_recipe)


def add_asset_file(path: Path, *, filename: str | None = None, source_job_id: str | None = None,
                   sd_recipe: dict[str, Any] | None = None) -> dict[str, Any]:
    with path.open("rb") as stream:
        return add_asset_stream(filename or path.name, stream, os.fstat(stream.fileno()).st_size,
                                source_job_id=source_job_id, sd_recipe=sd_recipe)


def add_asset_stream(filename: str, stream: BinaryIO, length: int, *, source_job_id: str | None = None,
                     sd_recipe: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read exactly one file / HTTP body, leaving any following request untouched."""
    item = prepare_asset(uuid.uuid4().hex[:10], filename, stream, length)
    try:
        if source_job_id is not None:
            item["source_job_id"] = source_job_id
        if item["kind"] == "image" and sd_recipe:
            item["sd_recipe"] = sd_recipe
        with storage_transaction():
            assets = load_json(ASSETS_PATH, [])
            assets.insert(0, item)
            save_json(ASSETS_PATH, assets)
        return item
    except Exception:
        discard_prepared_asset(item)
        raise


def discard_prepared_asset(item: dict) -> None:
    (LIBRARY_DIR / item["file"]).unlink(missing_ok=True)
    if item.get("thumb"):
        (THUMBS_DIR / item["thumb"]).unlink(missing_ok=True)


def validate_media_tracks(asset: dict[str, Any]) -> None:
    """Require the declared track on new uploads and existing library files."""
    kind = asset.get("kind")
    if kind not in ("video", "audio"):
        return
    name = asset.get("name") or asset.get("id", "")
    video = kind == "video"
    field = "width" if video else "has_audio"
    meta = asset
    if field not in asset and asset.get("file"):
        # Older library records may lack probe results. Never trust a submitted path.
        path = media.managed_file(LIBRARY_DIR, asset["file"], media.VIDEO_EXT if video else media.AUDIO_EXT)
        try:
            meta = probe_media(path, kind, local_only=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ValueError(f"无法读取素材「{name}」，请检查文件是否完整。") from exc
    if video and (type(meta.get("width")) is not int or meta["width"] <= 0):
        raise ValueError(f"「{name}」缺少有效的视频轨道，请检查文件类型。")
    if not video and meta.get("has_audio") is not True:
        raise ValueError(f"「{name}」缺少音轨，请检查文件类型。")


def prepare_asset(aid: str, filename: str, stream: BinaryIO, length: int) -> dict[str, Any]:
    """Stage a file under a fresh, locally generated ID. Caller publishes or discards it."""
    if not re.fullmatch(r"[a-f0-9]{10}", aid):
        raise ValueError("素材编号无效。")
    if type(length) is not int or length <= 0:
        raise ValueError("素材文件不能为空。")
    ensure_dirs()
    kind = detect_kind(filename)
    safe = _safe_filename(filename)
    stored_name = f"{aid}_{safe}"
    dest = LIBRARY_DIR / stored_name
    thumb_name = f"{aid}.jpg"
    thumb = THUMBS_DIR / thumb_name
    if thumb.exists() or thumb.is_symlink():
        raise ValueError("缩略图编号冲突，请重试。")
    output = dest.open("xb")
    try:
        with output:
            remaining = length
            while remaining:
                chunk = stream.read(min(remaining, 256 * 1024))
                if not chunk or len(chunk) > remaining:
                    raise ValueError("素材文件传输不完整，请重新导入。")
                output.write(chunk)
                remaining -= len(chunk)
        meta = probe_media(dest, kind, timing=kind == "video", local_only=True)
        item = {
            "id": aid,
            "name": Path(filename).name,
            "kind": kind,
            "file": stored_name,
            "remote_name": f"h3s_{stored_name}",
            "width": meta.get("width"),
            "height": meta.get("height"),
            "duration": meta.get("duration"),
            "has_audio": bool(meta.get("has_audio")),
            "size_bytes": length,
            "created": time.time(),
        }
        validate_media_tracks(item)
        item["thumb"] = thumb_name if make_thumbnail(dest, kind, thumb) else None
        if meta.get("fps"):
            item["fps"] = meta["fps"]
        return item
    except Exception as exc:
        dest.unlink(missing_ok=True)
        thumb.unlink(missing_ok=True)
        if isinstance(exc, (subprocess.CalledProcessError, UnidentifiedImageError)):
            raise ValueError("无法读取素材，请检查文件是否完整且格式受支持。") from exc
        raise


def delete_asset(asset_id: str) -> None:
    with storage_transaction():
        assets = load_json(ASSETS_PATH, [])
        target = next((a for a in assets if a["id"] == asset_id), None)
        if not target:
            return
        for owner in assets:
            profile = owner.get("character_profile") or {}
            if asset_id in profile.get("views", {}).values() or profile.get("voice_id") == asset_id:
                raise ValueError(f"素材仍绑定在「{profile['name']}」的人物档案中，请先解除绑定。")
        records = load_json(JOBS_PATH, [])
        if target["kind"] in ("video", "audio"):
            enhance.check_delete(records, target["kind"] + "_id", asset_id)
        if any(j["status"] in ACTIVE_STATES and any(r["id"] == asset_id for r in j.get("references", []))
               for j in records):
            raise ValueError("该素材正用于分段生成，请等待完成或先中止任务。")
        if target["kind"] == "video":
            if any(j["status"] in ACTIVE_STATES and (j.get("extend") or {}).get("source_id") == asset_id
                   for j in records):
                raise ValueError("该视频正用于延伸任务，请等待拼接完成或先中止任务。")
            with file_lock(TMP_DIR / f".source-{asset_id}.lock", blocking=False) as acquired:
                if not acquired:
                    raise ValueError("该视频正在提交延伸任务，请稍后再试。")
            (TMP_DIR / f"lastframe_{asset_id}.png").unlink(missing_ok=True)
        assets = [a for a in assets if a["id"] != asset_id]
        save_json(ASSETS_PATH, assets)
    (LIBRARY_DIR / target["file"]).unlink(missing_ok=True)
    if target.get("thumb"):
        (THUMBS_DIR / target["thumb"]).unlink(missing_ok=True)


def asset_with_path(item: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    out = dict(item)
    out["local_path"] = str(LIBRARY_DIR / item["file"])
    if extra:
        out.update(extra)
    return out


# ------------------------------------------------------------------ Input resolution


def resolve_video_inputs(req: dict[str, Any], *, include_tail: bool = True,
                         index: dict[str, dict] | None = None,
                         planning_cast: bool = False) -> tuple[str, dict[str, list[dict[str, Any]]], str, dict[str, Any] | None]:
    mode = req.get("mode", "ref")
    prompt = str(req.get("prompt") or "")
    if index is None:
        index = {a["id"]: a for a in list_assets()}
    character_id = req.get("character_id")
    if (character_id is not None or req.get("co_star_ids") or "cast_roles" in req) and mode != "ref":
        raise ValueError("人物参考仅支持参考生视频模式。")

    if mode == "ref":
        tray_by_kind: dict[str, list[dict[str, Any]]] = {"image": [], "video": [], "audio": []}
        people = cast.portraits(req, index)
        portrait_ids = {item["id"] for item in people}
        tray_by_kind["image"].extend(asset_with_path(item) for item in people)
        extend_src: dict[str, Any] | None = None
        tray = req.get("tray", [])
        if not isinstance(tray, list):
            raise ValueError("请使用素材列表。")
        for entry in tray:
            aid = entry.get("id") if isinstance(entry, dict) else entry
            if not isinstance(aid, str) or not aid:
                raise ValueError("请检查所选素材的编号。")
            item = index.get(aid)
            if not item:
                raise ValueError(f"素材库中找不到素材：{aid}")
            is_ext = isinstance(entry, dict) and bool(entry.get("extend"))
            use_audio = True if not isinstance(entry, dict) else bool(entry.get("use_audio", True))
            if is_ext:
                if item["kind"] != "video":
                    raise ValueError("只有视频素材可以勾选「延伸原片」。")
                if extend_src is not None:
                    raise ValueError("每次只能延伸一支原视频。")
                extend_src = asset_with_path(item)
            elif aid not in portrait_ids:
                tray_by_kind[item["kind"]].append(asset_with_path(item, {"use_audio": use_audio}))

        # Keep the visible number alongside the model slot after @ reordering.
        for pool in tray_by_kind.values():
            for number, item in enumerate(pool, 1):
                item["tray_slot"] = number
        tagged, chosen = replace_mentions(prompt, tray_by_kind, pinned_images=len(people))
        cast.attach(chosen, index)
        # Cast planning is text-only. The preview and durable sequence both validate each
        # filtered shot before any worker contact, including a first shot without a tail.
        per_shot = not include_tail and bool(people) and (planning_cast or "shot_cast" in req)
        if not per_shot and req.get("segmented") and len(chosen["image"]) > 8:
            raise ValueError("分段生成最多支持 8 张参考图，需预留一张用于上一段尾帧。")
        if not per_shot and len(chosen["image"]) > (8 if extend_src else 9):
            raise ValueError("参考图片最多 9 张（延伸视频时最多 8 张）。")
        if len(chosen["video"]) > 3:
            raise ValueError("参考视频最多 3 支。")
        if not per_shot and len(chosen["audio"]) > 3:
            raise ValueError("参考音频最多 3 段。")

        if extend_src and include_tail:
            # Extract last frame of source video as an extra reference picture for continuity
            lf_path = TMP_DIR / f"lastframe_{extend_src['id']}.png"
            extract_last_frame(Path(extend_src["local_path"]), lf_path)
            chosen["image"].append(
                {
                    "id": f"ext_lf_{extend_src['id']}",
                    "name": f"{extend_src['name']} (tail frame)",
                    "kind": "image",
                    "local_path": str(lf_path),
                    "remote_name": f"h3s_lf_{extend_src['id']}.png",
                }
            )
        return tagged, chosen, "Ref2VA", extend_src

    chosen = {"image": [], "video": [], "audio": []}
    if mode == "frames":
        if req.get("segmented") and req.get("tray"):
            raise ValueError("首尾帧分段只使用指定的首图、尾图。要同时添加其他素材，请切换到参考生视频。")
        first_id = req.get("first_id")
        last_id = req.get("last_id")
        if not first_id and not last_id:
            raise ValueError("首尾帧模式至少需要指定首帧或尾帧图片。")
        for aid in (first_id, last_id):
            if aid:
                item = index.get(aid)
                if not item or item["kind"] != "image":
                    raise ValueError("首帧与尾帧必须是图片素材。")
                chosen["image"].append(asset_with_path(item))
        task = "FL2VA" if (first_id and last_id) else ("I2VA" if first_id else "L2VA")
        return prompt, chosen, task, None

    if mode == "text":
        return prompt, chosen, "T2VA", None
    raise ValueError(f"未知的视频模式：{mode}")


def resolve_image_inputs(req: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    if req.get("character_id") is not None or req.get("co_star_ids") or "cast_roles" in req:
        raise ValueError("人物参考仅支持参考生视频模式。")
    prompt = str(req.get("prompt") or "")
    engine = req.get("engine", DEFAULT_IMAGE_ENGINE)
    if engine not in (DEFAULT_IMAGE_ENGINE, *sd.SD_ENGINES):
        raise ValueError("未知的生图引擎，请选择 MiniMax H3 Image、SDXL 或 SD 1.5。")
    index = {a["id"]: a for a in list_assets()}
    img_tray: list[dict[str, Any]] = []
    for entry in req.get("tray") or []:
        aid = entry["id"] if isinstance(entry, dict) else str(entry)
        item = index.get(aid)
        if not item:
            raise ValueError(f"素材库中找不到素材：{aid}")
        if item["kind"] == "image":
            img_tray.append(asset_with_path(item))
        elif engine in sd.SD_ENGINES:
            raise ValueError("Stable Diffusion 图生图只接受图片素材。")
    if engine in sd.SD_ENGINES and len(img_tray) > 1:
        raise ValueError("Stable Diffusion 图生图仅支持一张输入图，多图编辑请使用 MiniMax H3 Image。")
    tagged, chosen = replace_mentions(prompt, {"image": img_tray}, pin_first_image=True)
    refs = chosen["image"]
    if len(refs) > H3_IMAGE_MAX_REFS:
        raise ValueError(f"MiniMax-H3-Image 最多支持 {H3_IMAGE_MAX_REFS} 张参考图（第 1 张为待编辑主图）。")
    return tagged, refs


# ------------------------------------------------------------------ Rewrite API wrapper


def clamp_video_seconds(raw: Any, default: float = 10.0) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = default
    if val != val:  # NaN guard
        val = default
    return max(MIN_VIDEO_SECONDS, min(MAX_VIDEO_SECONDS, val))


def _segmented(req: dict[str, Any]) -> bool:
    value = req.get("segmented", False)
    if not isinstance(value, bool):
        raise ValueError("segmented 必须是布尔值 true 或 false。")
    for key, label in (("review", "逐段审核"), ("review_first", "首段定妆确认"), ("review_on_warning", "异常时暂停"),
                       ("review_on_unchecked", "检测未完成也暂停"), ("auto_direct", "AI 导演"),
                       ("align_grid", "帧网格对齐")):
        enabled = req.get(key, False)
        if not isinstance(enabled, bool) or (enabled and not value):
            raise ValueError(f"{label}须为布尔值，且仅支持分段生成。")
    if "tail_image_ref" in req:
        if not isinstance(req["tail_image_ref"], bool) or (not req["tail_image_ref"] and not value):
            raise ValueError("尾帧参考图开关须为布尔值，且仅支持分段生成。")
    if not value and ("shot_states" in req or "intentional_repeats" in req):
        raise ValueError("起止状态和有意重复仅支持分段生成。")
    if req.get("review") and (req.get("review_on_warning") or req.get("review_on_unchecked")):
        raise ValueError("逐段审核和异常时暂停只能选择一种。")
    if storyboard.continuity_options(req) and not value:
        raise ValueError("连续镜头与连续性要求仅支持分段生成。")
    if "director_consent" in req and not req.get("auto_direct"):
        raise ValueError("请在启用 AI 导演时确认使用的服务。")
    if ("action_review_consent" in req and (req.get("action_logic", True) is not True
            or req.get("mode", "ref") not in ("text", "ref", "frames") or req.get("trial_for") is not None)):
        raise ValueError("自动检查仅支持开启动作逻辑的正式视频拍摄。")
    return value


def prompt_config(cfg: dict, req: dict, *, draft: bool = False) -> dict:
    """Resolve selected media from trusted library kinds before confirming the destination."""
    kind = req.get("kind") if draft else None
    if kind in ("negative", "trigger", "retake", "action", "casting"):
        return cfg
    mode = req.get("mode", "ref")
    vision = kind in ("profile", "appearance", "caption") or mode == "frames"
    if mode == "ref" and req.get("character_id"):
        vision = True
    if mode in ("ref", "image") and req.get("tray"):
        if not isinstance(req["tray"], list):
            raise ValueError("请使用素材列表。")
        audio = {item["id"] for item in list_assets() if item["kind"] == "audio"}
        for item in req["tray"]:
            key = item.get("id") if isinstance(item, dict) else item
            if not isinstance(key, str) or key not in audio:
                vision = True
                break
    return dict(cfg, rewriter=for_vision(cfg["rewriter"])) if vision else cfg


def run_rewrite(req: dict[str, Any]) -> dict[str, Any]:
    cfg = prompt_config(load_config(), req)
    rw = cfg["rewriter"]
    if "expected_provider" in req:
        check_destination(rw, req)
    mode = req.get("mode", "ref")
    logic = action_logic.options(req) if mode != "image" else {}
    if mode != "image" and "sound_mode" in req:
        logic["sound_mode"] = sound_prompt.validate(req["sound_mode"])
    if mode != "image" and "story_style" in req:
        logic["story_style"] = rewriter.validate_story_style(req["story_style"])
    if req.get("from_scratch") is True and not str(req.get("prompt") or "").strip():
        if req.get("consent") is not True:
            raise ValueError("请先确认由 AI 从零构思。")
        brief = ("Create a vivid, original still image with rich subject detail, textured environment, "
                 "clear foreground/background composition, directional lighting, and distinct mood."
                 if mode == "image" else
                 "Invent an original, atmospheric cinematic story with distinct character traits and wardrobe, "
                 "tactile environmental setting and directional lighting, progressive visible actions and prop "
                 "interactions, motivated camera movements, layered ambient/foley sound, and a resonant ending. "
                 "Keep appearance and voice consistent without repeating actions.")
        req = dict(req, prompt=brief + " Use supplied references in their assigned roles, if any.")
    if _segmented(req):
        seconds = sequence.duration(req)
        tagged, chosen, task, extend_src = resolve_video_inputs(req)
        return storyboard.rewrite_storyboard(cfg, tagged, chosen, task, seconds, extend_src,
                                             **storyboard.continuity_options(req),
                                             align_grid=bool(req.get("align_grid", False)), **logic)
    if mode == "image":
        tagged, refs = resolve_image_inputs(req)
        if req.get("engine") in sd.SD_ENGINES:
            if not strip_sd_references(tagged):
                raise ValueError("请先输入图片描述。")
            return rewrite_sd_prompt(cfg, tagged, refs, req["engine"])
        if not tagged.strip():
            raise ValueError("请先输入图片描述。")
        return rewrite_image_prompt(cfg, tagged, refs)
    tagged, chosen, task, extend_src = resolve_video_inputs(req)
    if not tagged.strip():
        raise ValueError("请先输入视频描述。")
    duration = clamp_video_seconds(req.get("seconds", 10))
    if "shot_cast" in req:
        people = sum(bool(item.get("character")) for item in chosen["image"])
        shot = performance.plan(req["shot_cast"], 1, people)[0]
        owners = performance.slots(chosen)
        performance.validate_shot(tagged, shot, owners, 0)
        result = rewrite_video_prompt(cfg, tagged, chosen, task, duration, extend_src, on_camera=shot, **logic)
        performance.validate_shot(result["prompt"], shot, owners, 0)
        return result
    return rewrite_video_prompt(cfg, tagged, chosen, task, duration, extend_src, **logic)


# ------------------------------------------------------------------ Job submission


def _upload_chosen_to_colab(colab_url: str, chosen: dict[str, list[dict[str, Any]]]) -> None:
    for kind in ("image", "video", "audio"):
        for item in chosen.get(kind, []):
            lp = Path(item["local_path"])
            remote_ref = COMFY.upload_file(colab_url, lp, remote_name=item["remote_name"])
            item["remote_name"] = remote_ref


def _target_url(req: dict[str, Any], cfg: dict[str, Any]) -> str:
    # An explicitly empty address must never send media to a stale default.
    url = req.get("colab_url", cfg.get("colab_url"))
    if not isinstance(url, str) or not normalize_url(url):
        raise ValueError("尚未配置 Colab 算力地址，请先在顶部输入 trycloudflare 链接并连接。")
    return normalize_url(url)


def _record_job(job: dict[str, Any]) -> None:
    with storage_transaction():
        if job.get("segmented"):
            available = {a["id"] for a in load_json(ASSETS_PATH, [])}
            if any(r["id"] not in available for r in job["references"]):
                raise ValueError("参考素材已删除，请重新选择。")
        jobs = load_json(JOBS_PATH, [])
        if any(j["id"] == job["id"] for j in jobs):
            raise ValueError("算力端返回了重复的任务编号。")
        jobs.insert(0, job)
        save_json(JOBS_PATH, jobs)


def _mark_unconfirmed(job: dict[str, Any]) -> None:
    _transition(job, status="unconfirmed", submission_uncertain=True,
                sync_error="未收到提交回执，将核对原队列与历史。请勿重复提交。")


def _queue_single(job: dict[str, Any], workflow: dict, client) -> dict[str, Any]:
    """Journal the exact request before POST. A crash can only lead to lookup, never replay."""
    request_id = str(uuid.uuid4())
    pending = dict(job, id=request_id, status="submitting", submission_id=request_id, request_marker=request_id)
    # Use the recovery lock, not the global storage lock, for the network round trip.
    with file_lock(TMP_DIR / f".transfer-{request_id}.lock"):
        _record_job(pending)
        try:
            remote_id = client.queue_prompt(job["colab_url"], workflow, MONITOR.client_id, request_id)
            if not isinstance(remote_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", remote_id):
                raise ComfyError("算力端返回了无效的任务编号。")
            saved = _transition(pending, id=remote_id, status="queued", submission_id=None)
            if saved is None:
                raise ComfyError("提交记录已变化。")
            return saved
        except PromptRejected as exc:
            _transition(pending, status="error", submission_id=None, finished=time.time(), error=str(exc))
            raise
        except Exception as exc:
            try:
                _mark_unconfirmed(pending)
            except OSError:
                # The pre-POST record remains recoverable after a failed disk write.
                logger.warning("任务 %s 等待恢复提交记录。", request_id)
            raise ComfyError(f"任务 {request_id} 提交结果待确认。请在任务卡查找原任务，勿重复提交。") from exc


def _prepare_gpu(cfg: dict[str, Any], url: str, engine: str, checkpoint: str | None = None) -> None:
    """Free only on a known model switch, with a fresh, unambiguously idle queue."""
    if not cfg.get("auto_free_on_switch"):
        return
    previous = next((j for j in _read_jobs() if j.get("colab_url") == url and
                     (not j.get("segmented") or any(s.get("prompt_id") for s in j.get("segments", [])))), None)
    if not previous or not previous.get("engine"):
        return
    if (previous["engine"], previous.get("checkpoint")) == (engine, checkpoint):
        return
    try:
        queue = COMFY.get_queue(url)
        if queue.get("queue_running") == [] and queue.get("queue_pending") == []:
            COMFY.free_memory(url)
    except Exception:
        logger.warning("未能确认队列空闲或释放显存，继续按正常流程提交。")


def submit_video_job(req: dict[str, Any], *, batch: tuple[str, int, int] | None = None) -> dict[str, Any]:
    if req.get("mode", "ref") == "ref":
        for entry in req.get("tray") or []:
            if isinstance(entry, dict) and entry.get("extend"):
                # Protect the source until the persisted job takes over the reference.
                source = get_asset(entry["id"])
                with file_lock(TMP_DIR / f".source-{source['id']}.lock"):
                    return _submit_video(req, batch=batch)
    return _submit_video(req, batch=batch)


def _submit_video(req: dict[str, Any], *, batch: tuple[str, int, int] | None = None) -> dict[str, Any]:
    cfg = load_config()
    colab_url = _target_url(req, cfg)
    project = projects.job_fields(req)

    mode = req.get("mode", "ref")
    segmented = _segmented(req)
    sound_mode = sound_prompt.validate(req.get("sound_mode", "original"))
    logic = action_logic.options(req)
    if not segmented and "shot_actions" in req and req.get("trial_for") is None:
        raise ValueError("逐段动作要求仅支持分段生成。")
    target = direction.check_consent(cfg, req.get("director_consent")) if req.get("auto_direct") else None
    if not segmented and "segment_prompts" in req:
        raise ValueError("提供分镜时请启用分段生成。")
    seconds = sequence.duration(req) if segmented else clamp_video_seconds(req.get("seconds", 10))
    policy = None
    if "action_review_consent" in req:
        if req.get("engine", "enhanced") not in ("enhanced", "lite"):
            raise ValueError("自动检查动作需要选择 Enhanced 或 Lite 视频引擎。")
        count = len(storyboard.plan_frames(seconds)) if segmented else batch[2] if batch else 1
        policy = action_repair.plan(cfg, req["action_review_consent"], count, independent=bool(batch))
    trial_for = req.get("trial_for")
    if trial_for is not None and (type(trial_for) not in (int, float) or not 15 < trial_for <= 150
                                  or seconds != 4 or segmented or batch or mode not in {"text", "ref"}):
        raise ValueError("试拍只支持长视频的 4 秒独立小样。")
    engine = req.get("engine", "enhanced")  # "enhanced" | "lite"
    if mode == "ref" and "segment_prompts" not in req and MENTION_RE.search(str(req.get("final_prompt") or "")):
        raise ValueError("请在主描述中用 @ 选择素材，最终提示词请使用 <Picture 1>、<Video 1>、<Audio 1> 等模型编号。")
    journal = segmented or bool(policy) or "shot_cast" in req
    tagged, chosen, task, extend_src = resolve_video_inputs(req, include_tail=not journal)

    if extend_src and engine == "lite":
        raise ValueError("视频延伸需要 Enhanced 引擎（Motion Context 节点），请切换为 SelfLift 增强引擎。")

    final_prompt = str(req.get("final_prompt") or "").strip()
    if not segmented and not final_prompt:
        if not tagged.strip():
            raise ValueError("请输入提示词。")
        # A journalled single extension extracts the source frame only at submission.
        numbered = dict(chosen, image=[*chosen["image"], {}]) if journal and extend_src else chosen
        final_prompt = raw_video_prompt(tagged, task, seconds, numbered, extend_src)
    if not segmented:
        final_prompt = with_character_reference(final_prompt, chosen)
    if not journal:
        if trial_for is not None and "shot_actions" in req:
            logic["action_note"] = action_logic.shot_actions(req, 1)[0]
        cue = action_logic.analyze(final_prompt, logic, logic.get("action_note", ""))["cue"]
        final_prompt = sound_prompt.apply(action_logic.add_visual_cues(final_prompt, [cue]), sound_mode)

    auto_size = None
    for source in (extend_src, *chosen["image"], *chosen["video"]):
        if source and source.get("width") and source.get("height"):
            auto_size = (int(source["width"]), int(source["height"]))
            break
    size = video_dims(str(req.get("aspect", "16:9")), str(req.get("resolution", "540p")), auto_size)

    if journal:
        job = sequence.create_job(req, cfg, colab_url, tagged, chosen, task, extend_src, seconds, size,
                                  single_prompt=None if segmented else final_prompt)
        if batch:
            job["video_batch_id"], job["video_index"], job["video_count"] = batch
        if trial_for is not None:
            job["trial_for"] = trial_for
        if req.get("review_first") and not req.get("review"):
            job["review_first"] = True
        if req.get("review_on_warning") or req.get("review_on_unchecked"):
            job["review_on_warning"] = True
        if req.get("review_on_unchecked"):
            job["review_on_unchecked"] = True
        if target:
            job.update(auto_direct=True, director_target=target)
        if policy:
            cast_review.bind(job, req["action_review_consent"], policy, list(range(len(job["segments"]))))
            job["action_review"] = policy
        _check_series_worker(job, bool(chosen["audio"]))
        job.update(cast.job_metadata(chosen))
        job.update(project)
        can_cloud = (
            bool(req.get("cloud_autonomous"))
            and not req.get("review")
            and not req.get("review_first")
            and not req.get("review_on_warning")
            and not req.get("review_on_unchecked")
            and not target
            and not policy
            and not job.get("single_take")
            and COMFY.has_cloud_runner(colab_url)
        )
        if can_cloud:
            job["cloud_autonomous"] = True
        with file_lock(TMP_DIR / f".transfer-{job['id']}.lock"):
            _record_job(job)
            if can_cloud:
                _start_cloud_series(job)
            else:
                _run_sequence(job, checked=True)
            submitted = _get_job(job["id"])
            if submitted["status"] == "cancelled":
                raise ValueError("分段任务已在准备期间取消，未提交到算力端。")
            if submitted["status"] == "error":
                raise ValueError(f"分段任务 {job['id']} 已保留。{submitted['error']}")
            return submitted

    media.ffmpeg_exe()  # All video results must be decoded before publication.
    if extend_src:
        COMFY.ensure_video_support(colab_url, cfg, audio=bool(chosen["audio"]), intensity=req.get("intensity", "off"))
    # Upload referenced media files to Colab ComfyUI
    _upload_chosen_to_colab(colab_url, chosen)

    extend_tail_remote = None
    if extend_src:
        tail_name = f"h3s_tail_{uuid.uuid4().hex[:10]}.mp4"
        tail_local = TMP_DIR / tail_name
        try:
            conform_video(
                Path(extend_src["local_path"]),
                tail_local,
                size[0],
                size[1],
                bool(extend_src.get("has_audio")),
                tail=float(cfg["extend"]["tail_seconds"]),
                audio_filter=soundtrack.filter_chain(sound_mode),
            )
            extend_tail_remote = COMFY.upload_file(colab_url, tail_local, remote_name=tail_name, force=True)
        finally:
            tail_local.unlink(missing_ok=True)

    fast = bool(req.get("fast", True))
    intensity = str(req.get("intensity", "off"))
    stylized_lora = bool(req.get("stylized_lora", False))
    if engine == "lite":
        wf, seed, total_steps, transition_step = build_lite_video_workflow(
            final_prompt,
            task,
            chosen,
            seconds=seconds,
            size=size,
            seed=req.get("seed", -1),
            steps=6,
        )
    else:
        wf, seed, total_steps, transition_step = build_enhanced_video_workflow(
            cfg,
            final_prompt,
            task,
            chosen,
            seconds=seconds,
            size=size,
            fast=fast,
            intensity=intensity,
            seed=req.get("seed", -1),
            extend_tail_remote=extend_tail_remote,
            stylized_lora=stylized_lora,
        )

    _prepare_gpu(cfg, colab_url, engine)
    job: dict[str, Any] = {
        "colab_url": colab_url,
        "created": time.time(),
        "mode": mode,
        "task": task,
        "engine": engine,
        "prompt": req.get("prompt", ""),
        "final_prompt": final_prompt,
        "seed": seed,
        "aspect": req.get("aspect", "16:9"),
        "resolution": req.get("resolution", "540p"),
        "width": size[0],
        "height": size[1],
        "seconds": seconds,
        "intensity": intensity,
        "fast": fast,
        "stylized_lora": stylized_lora,
        "steps": total_steps,
        "transition_step": transition_step,
        "tray": req.get("tray", []),
        "sound_mode": sound_mode,
        "first_id": req.get("first_id") if mode == "frames" else None,
        "last_id": req.get("last_id") if mode == "frames" else None,
        **logic,
    }
    job.update(cast.job_metadata(chosen))
    job.update(project)
    if trial_for is not None:
        job["trial_for"] = trial_for
    if batch:
        job["video_batch_id"], job["video_index"], job["video_count"] = batch
    if extend_src:
        job["extend"] = {
            "source_id": extend_src["id"],
            "source_name": extend_src["name"],
            "context_length": int(cfg["extend"]["context_length"]),
            "has_audio": bool(extend_src.get("has_audio")),
        }

    return _queue_single(job, wf, COMFY)


def _h3_image_models(colab_url: str, cfg: dict[str, Any]) -> tuple[str | None, str | None]:
    resolved = COMFY.resolve_h3_image_models(colab_url, cfg)
    if isinstance(resolved, tuple) and len(resolved) == 2 and all(isinstance(x, str) and x for x in resolved):
        return resolved
    return None, None


def prepare_image_job(req: dict[str, Any]) -> tuple[dict, dict]:
    """Check the entire stack and upload the optional source once before any image submission."""
    if _segmented(req) or "segment_prompts" in req or "action_review_consent" in req:
        raise ValueError("图片任务不支持分段生成。")
    cfg = load_config()
    colab_url = _target_url(req, cfg)
    project = projects.job_fields(req)

    tagged, refs = resolve_image_inputs(req)
    engine = req.get("engine", DEFAULT_IMAGE_ENGINE)
    is_sd = engine in sd.SD_ENGINES
    final_prompt = str(req.get("final_prompt") or "").strip() or tagged.strip()
    if is_sd:
        final_prompt = strip_sd_references(final_prompt)
    if not final_prompt:
        raise ValueError("请输入图片描述。")

    first_size = None
    if refs and refs[0].get("width") and refs[0].get("height"):
        first_size = (int(refs[0]["width"]), int(refs[0]["height"]))
    aspect = str(req.get("aspect", "auto"))
    if is_sd:
        params = sd.options(req, has_image=bool(refs))
        size = sd.image_dims(engine, aspect, first_size)
        COMFY.ensure_sd_checkpoint(colab_url, params["checkpoint"])
        if params.get("lora_name"):
            COMFY.ensure_sd_lora(colab_url, *(params[key] for key in ("lora_name", "style_lora_name") if key in params))
    else:
        if req.get("lora_name") or req.get("style_lora_name") or "lora_strength" in req or "style_lora_strength" in req:
            raise ValueError("可选 LoRA 仅支持 SDXL 或 SD 1.5。")
        size = image_dims(aspect, str(req.get("image_size", "1.3K")), first_size)

    for item in refs:
        item["remote_name"] = COMFY.upload_file(colab_url, Path(item["local_path"]), remote_name=item["remote_name"])

    if is_sd:
        source_image = refs[0]["remote_name"] if refs else None
        wf, seed = build_sd_image_workflow(final_prompt, size, params, source_image=source_image, seed=req.get("seed", -1))
        task = "I2I" if refs else "T2I"
        details = {**params, "sampler": sd.SAMPLER, "scheduler": sd.SCHEDULER}
    else:
        unet_name, clip_name = _h3_image_models(colab_url, cfg)
        wf, seed = build_h3_image_workflow(
            cfg, final_prompt, size, refs, seed=req.get("seed", -1),
            unet_name=unet_name, clip_name=clip_name,
        )
        task = "Edit" if refs else "T2I"
        details = {"image_size": req.get("image_size", "1.3K"), "steps": int(cfg["h3_image"].get("steps", 6))}
    _prepare_gpu(cfg, colab_url, engine, details.get("checkpoint"))
    job: dict[str, Any] = {
        "colab_url": colab_url,
        "created": time.time(),
        "mode": "image",
        "task": task,
        "engine": engine,
        "prompt": req.get("prompt", ""),
        "final_prompt": final_prompt,
        "seed": seed,
        "aspect": aspect,
        "width": size[0],
        "height": size[1],
        **details,
        "tray": req.get("tray", []),
        "refs": [r["remote_name"] for r in refs],
    }
    job.update(project)
    return job, wf


def submit_image_job(req: dict[str, Any], *, batch: tuple[str, int, int] | None = None) -> dict[str, Any]:
    job, wf = prepare_image_job(req)
    if batch:
        job["batch_id"], job["batch_index"], job["batch_count"] = batch
        caption = req.get("view_caption")
        if job["engine"] in sd.SD_ENGINES and job["refs"] and isinstance(caption, str) and 1 <= len(caption) <= 300:
            job["view_caption"] = caption
            label = req.get("view_label")
            if isinstance(label, str) and 1 <= len(label) <= 20:
                job["view_label"] = label
    return _queue_single(job, wf, COMFY)


# ------------------------------------------------------------------ Progress & ETA


def _estimate_job(job: dict[str, Any], st: dict[str, Any] | None, stats: dict[str, Any]) -> dict[str, Any]:
    if job["status"] == "downloading":
        return {"stage": "downloading", "label": "下载成品到本地", "percent": 96, "eta": 8, "step": job.get("steps", 0), "max": job.get("steps", 0), "live": True}
    if job["status"] == "joining":
        return {"stage": "joining", "label": "无缝拼接原视频", "percent": 98, "eta": 5, "step": job.get("steps", 0), "max": job.get("steps", 0), "live": True}

    total_steps = int(job.get("steps") or 8)
    low_steps = int(job.get("transition_step") or 0)
    is_img = job.get("mode") == "image"

    if job.get("cancel_requested"):
        return {"stage": "cancelling", "label": "等待中止确认", "percent": 0, "eta": None, "live": False}
    if not st or not st.get("started"):
        if job["status"] == "running":
            return {"stage": "running", "label": "正在生成，等待实时进度", "percent": 3,
                    "eta": None, "step": 0, "max": total_steps, "live": False}
        eta = (stats.get("img_pre", 18) + total_steps * stats.get("img_step", 2.2)) if is_img else 180
        return {"stage": "queued", "label": "排队中", "percent": 2, "eta": round(eta), "step": 0, "max": total_steps, "live": MONITOR.connected}

    elapsed = max(0.0, time.time() - st["started"])
    steps = st.get("steps") or []
    cur_step = steps[-1][1] if steps else 0

    if is_img:
        pre = float(stats.get("img_pre", 18.0))
        sp = float(stats.get("img_step", 2.2))
        if not steps:
            pct = max(3, min(28, int(100 * elapsed / (elapsed + pre + total_steps * sp))))
            model = sd.LABELS.get(job.get("engine"), "H3 Image")
            return {"stage": "prepare", "label": f"加载 {model} 模型", "percent": pct, "eta": round(max(3.0, pre - elapsed) + total_steps * sp), "step": 0, "max": total_steps, "live": MONITOR.connected}
        durs = [steps[i][0] - steps[i - 1][0] for i in range(1, len(steps))]
        if durs:
            sp = sorted(durs)[len(durs) // 2]
        if cur_step >= total_steps:
            return {"stage": "decode", "label": "VAE 解码图像", "percent": 94, "eta": 4, "step": cur_step, "max": total_steps, "live": MONITOR.connected}
        rem = (total_steps - cur_step) * sp + 4
        pct = max(10, min(93, int(100 * elapsed / (elapsed + rem))))
        return {"stage": "draw", "label": f"生图采样 {cur_step}/{total_steps}", "percent": pct, "eta": round(rem), "step": cur_step, "max": total_steps, "live": MONITOR.connected}

    work = max(1.0, float(job.get("width", 960)) * float(job.get("height", 544)) * (float(job.get("seconds", 10)) * FPS + 1))
    ratio = work / REF_WORK
    lin, att = ratio ** 1.0, ratio ** 1.2
    pre = float(stats.get("pre", 22.0)) * lin
    low_sp = float(stats.get("low_step", 6.5)) * att
    high_sp = float(stats.get("high_step", 18.0)) * att
    post = float(stats.get("post", 24.0)) * lin

    if not steps:
        rem = max(5.0, pre - elapsed) + low_steps * low_sp + max(1, total_steps - low_steps) * high_sp + post
        pct = max(3, min(20, int(100 * elapsed / (elapsed + rem))))
        return {"stage": "prepare", "label": "编码条件与加载模型", "percent": pct, "eta": round(rem), "step": 0, "max": total_steps, "live": MONITOR.connected}

    if cur_step >= total_steps:
        return {"stage": "decode", "label": "音视频 VAE 解码", "percent": 92, "eta": round(post), "step": cur_step, "max": total_steps, "live": MONITOR.connected}

    durs = [steps[i][0] - steps[i - 1][0] for i in range(1, len(steps))]
    med = sorted(durs)[len(durs) // 2] if durs else (low_sp if cur_step <= low_steps else high_sp)

    if low_steps > 0 and cur_step <= low_steps:
        rem = (low_steps - cur_step) * med + (total_steps - low_steps) * max(high_sp, med * 2.2) + post
        label = f"低分采样 {cur_step}/{total_steps}"
        stage = "low"
    else:
        rem = (total_steps - cur_step) * med + post
        label = f"高分精绘 {cur_step}/{total_steps}" if low_steps > 0 else f"采样 {cur_step}/{total_steps}"
        stage = "high"

    pct = max(10, min(91, int(100 * elapsed / (elapsed + rem))))
    return {"stage": stage, "label": label, "percent": pct, "eta": round(rem), "step": cur_step, "max": total_steps, "live": MONITOR.connected}


# ------------------------------------------------------------------ Job Refresh & Auto-download


def _read_jobs() -> list[dict[str, Any]]:
    with STORAGE_LOCK:
        return load_json(JOBS_PATH, [])


def _get_job(job_id: str) -> dict[str, Any]:
    for job in _read_jobs():
        if job["id"] == job_id:
            return job
    raise ValueError("找不到这条任务记录。")


def _remote_id(job: dict[str, Any]) -> str:
    if job.get("segmented"):
        return job["segments"][job["segment_index"]]["prompt_id"]
    return job.get("remote_prompt_id") or job["id"]


def _transition(job: dict[str, Any], *, after_cancel: bool = False, locating: bool = False,
                **changes: Any) -> dict[str, Any] | None:
    """Reject stale writes. An acknowledged cancellation may supersede a poll, never a result."""
    with storage_transaction():
        jobs = load_json(JOBS_PATH, [])
        current = next((j for j in jobs if j["id"] == job["id"]), None)
        if current is None or current.get("colab_url") != job.get("colab_url"):
            return None
        if after_cancel:
            if current["status"] not in REMOTE_STATES or _remote_id(current) != _remote_id(job):
                return None
        elif current != job:
            # A failed background poll can increment backoff during a manual lookup.
            if not locating or any(current.get(k) != job.get(k) for k in (current.keys() | job.keys()) - _SYNC_FIELDS):
                return None
        if "id" in changes and any(j is not current and j["id"] == changes["id"] for j in jobs):
            raise ValueError("算力端返回了重复的任务编号，无法自动关联。")
        if changes.get("status") == "review" and current["status"] == "cancelled":
            # Reacquire the reference protection in the same transaction as validation.
            sequence.validate_inputs(current, {a["id"]: a for a in load_json(ASSETS_PATH, [])})
        if current.get("segmented") and changes.get("status") in ("error", "cancelled"):
            stage = {"downloading": "download", "joining": "join"}.get(current["status"], "generate")
            changes.setdefault("retry_stage", stage)
            if current["status"] == "submitting" and "submission_uncertain" not in changes:
                changes["submission_uncertain"] = True
        previous = current.copy()
        for key, value in changes.items():
            if value is None:
                current.pop(key, None)
            else:
                current[key] = value
        if locating or (current["status"] == "queued" and previous["status"] == "submitting"):
            # A legacy server can return a different ID. No two job cards should
            # be able to cancel the same remote prompt through different local IDs.
            pid = _remote_id(current)
            for other in jobs:
                if other is current or other.get("colab_url") != current["colab_url"]:
                    continue
                if other.get("segmented"):
                    bound = any(part.get("prompt_id") == pid for part in other["segments"])
                else:
                    bound = _remote_id(other) == pid
                if bound:
                    raise ValueError("原任务已关联另一条本地记录，请核对任务列表。")
        if current != previous:
            save_json(JOBS_PATH, jobs)
        return current


def _progress(job: dict[str, Any], stats: dict[str, Any]) -> dict[str, Any]:
    status = job["status"]
    if status == "paused":
        if job.get("segmented"):
            parts = job.get("segments") or []
            done = sum(1 for p in parts if isinstance(p, dict) and p.get("file"))
            pct = round(97 * done / len(parts)) if parts else 0
            return {"stage": "paused", "label": f"已存节点 · 已完成 {done}/{len(parts)} 段",
                    "percent": pct, "eta": None, "live": False}
        return {"stage": "paused", "label": "已存节点 · 暂停等待续跑", "percent": 0, "eta": None, "live": False}
    if status == "unconfirmed" or (status == "submitting" and not job.get("segmented")):
        return {"stage": status, "label": "正在核对提交结果" if status == "unconfirmed" else "正在提交到算力端",
                "percent": 0, "eta": None, "live": False}
    snapshot = MONITOR.snapshot(_remote_id(job)) if status in REMOTE_STATES else None
    if job.get("mode") == "training":
        return lora_jobs.progress(job, snapshot)
    if job.get("mode") == "enhance":
        return enhance.progress(job, snapshot)
    if not job.get("segmented"):
        return _estimate_job(job, snapshot, stats)
    idx, parts = job["segment_index"], job["segments"]
    single = job.get("retake_only")
    if status == "joining":
        return {"stage": status, "label": "本地拼接全部片段", "percent": 98, "eta": None, "live": False}
    if status == "review":
        return {"stage": status, "label": f"第 {idx+1}/{len(parts)} 段 · 等待审核",
                "percent": 97 if single else round(97 * (idx + 1) / len(parts)), "eta": None, "live": False}
    if status == "directing":
        return {"stage": status, "label": f"AI 导演正在衔接第 {idx+1} 段与第 {idx+2} 段",
                "percent": round(97 * (idx + 1) / len(parts)), "eta": None, "live": False}
    if status == "checking_actions":
        return {"stage": status, "label": f"AI 检查第 {idx+1}/{len(parts)} 段动作",
                "percent": round(97 * (idx + 1) / len(parts)), "eta": None, "live": False}
    if status in ("preparing", "submitting"):
        label = "准备素材" if status == "preparing" else "提交工作流"
        progress = {"stage": status, "label": label, "percent": 0, "eta": None, "live": False}
    else:
        progress = _estimate_job(dict(job, seconds=parts[idx]["seconds"]), snapshot, stats)
    if single:
        progress["label"] = f"只重拍第 {idx+1} 段 · {progress['label']}"
        progress["percent"] = round(97 * progress["percent"] / 100)
        return progress
    progress["label"] = f"第 {idx+1}/{len(parts)} 段 · {progress['label']}"
    if parts[idx].get("action_fix") and not parts[idx].get("file"):
        progress["label"] = f"自动重拍 · {progress['label']}"
    progress["percent"] = round(97 * (idx + progress["percent"] / 100) / len(parts))
    if idx + 1 < len(parts):
        progress["eta"] = None  # A current-clip ETA would understate total remaining time.
    return progress


def jobs_revision() -> tuple:
    """Detect atomic replacements by any studio or CLI process, even for equal-length edits."""
    try:
        st = JOBS_PATH.stat()
    except FileNotFoundError:
        return (JOBS_PATH,)
    return (JOBS_PATH, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


_idle_revision: tuple | None = None


def _jobs_to_sync() -> list[dict[str, Any]]:
    """Skip reading the whole history on every idle background poll."""
    global _idle_revision
    with STORAGE_LOCK:
        revision = jobs_revision()
        if revision == _idle_revision:
            return []
        pending = [j for j in _read_jobs() if j["status"] in POLL_STATES]
        if not pending and revision == jobs_revision():
            _idle_revision = revision
        return pending


def list_jobs() -> list[dict[str, Any]]:
    """Read a local snapshot. A slow remote endpoint must never block the jobs UI."""
    return with_progress(_read_jobs())


def with_progress(records: list[dict]) -> list[dict]:
    """Attach live values to shallow copies, never to a cached or persisted job."""
    stats = load_json(STATS_PATH, DEFAULT_STATS) if any(j["status"] in ACTIVE_STATES for j in records) else {}
    jobs = []
    for record in records:
        job = dict(record)
        jobs.append(job)
        if job["status"] in ACTIVE_STATES:
            progress = _progress(job, stats)
            if job["status"] == "downloading" and (transfer := transfers.snapshot(job["id"])):
                received, total = transfer["received"], transfer["total"]
                amount = f"{received / 2**20:.2f} MiB"
                if total:
                    amount += f" / {total / 2**20:.2f} MiB（{received * 100 // total}%）"
                label = "续传" if transfer["resumed_from"] else "已下载"
                progress.update(download=transfer, live=True, eta=None,
                                label=f"{progress['label']} · {label} {amount}")
            if job.get("sync_error") or job.get("sync_notice"):
                progress.update(live=False, eta=None)
            job["progress"] = progress
    return jobs


def _validate_image_output(path: Path) -> None:
    # PNG checksums and actual pixel decoding catch different transport failures.
    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            image.load()
    except Exception as exc:
        raise ValueError("图片成品损坏或无法解码，请重试下载。") from exc


def _sound_prefix(job_id: str) -> str:
    return "sound-" + hashlib.sha256(job_id.encode()).hexdigest() + "-"


def _audio_cache(job: dict) -> Path:
    # A recovered tunnel can still serve the same take. A new attempt, even
    # for the same segment and filename, must never inherit a previous take.
    take = (_remote_id(job), job.get("segment_index"), job.get("attempt", 0), job["sound_mode"])
    return TMP_DIR / (_sound_prefix(job["id"]) + hashlib.sha256(repr(take).encode()).hexdigest() + ".mp4")


def _discard_audio_cache(job_id: str) -> None:
    for path in TMP_DIR.glob(_sound_prefix(job_id) + "*.mp4"):
        path.unlink(missing_ok=True)


def _audio_fields(job: dict, path: Path, *, frames: int | None = None) -> dict:
    """Measurements are advisory. A missing meter should never block a paid render."""
    if job.get("sound_mode") not in ("clean", "speech"):
        return {}
    try:
        return {"audio_report": soundtrack.analyze(path, duration=frames / FPS if frames else None)}
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        return {"audio_report": {"summary": "本机原声检查未完成，可在后期成片中重新检查。", "warnings": []}}


def _download_file(job: dict[str, Any], dest: Path) -> int | None:
    def validate(path: Path) -> int | None:
        if job.get("mode") == "image":
            _validate_image_output(path)
            return None
        target = None
        if job.get("single_take"):
            context = (job["settings"]["extend"]["context_length"] if job.get("extend") else 0)
            target = min(MAX_VIDEO_FRAMES, round(float(job["seconds"]) * FPS)) - int(context)
        elif job.get("segmented"):
            target = job["segments"][job["segment_index"]]["frames"]
        elif job.get("seconds"):
            # A single H3 render rounds up to its grid, caps the timeline,
            # then removes the motion context. Older extensions lack this setting.
            context = job["extend"].get("context_length") if job.get("extend") else 0
            if context is not None:
                target = min(MAX_VIDEO_FRAMES, round(float(job["seconds"]) * FPS)) - int(context)
        return media.validate_video_output(path, target)

    # The transfer lock is per job. A failed filter can retry its verified input
    # locally even if the Colab runtime has since gone away.
    mode = job.get("sound_mode", "original") if job.get("mode") != "image" else "original"
    cached = _audio_cache(job) if mode != "original" else None
    # A restart may have happened after replacing the file, before recording "done".
    if dest.is_file() and dest.stat().st_size:
        try:
            count = validate(dest)
            if cached:
                _discard_audio_cache(job["id"])
            return count
        except ValueError:
            logger.warning("任务 %s 的成品不完整，将重新下载", job["id"])
    if cached and cached.is_file():
        try:
            actual = validate(cached)
        except ValueError:
            cached.unlink()
    if not cached or not cached.is_file():
        if not job.get("remote_output") or not job.get("colab_url"):
            raise ValueError("缺少原任务的远程成品信息，无法恢复下载。")
        target = cached or dest
        partial = target.with_suffix(target.suffix + ".part")
        try:
            COMFY.download_view(job["colab_url"], job["remote_output"], partial)
            if not partial.stat().st_size:
                raise ValueError("下载的成品为空。")
            actual = validate(partial)
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
    if cached:
        try:
            if not media.probe_media(cached, "video", local_only=True)["has_audio"]:
                # The verified download is already silent. Keep its exact bytes.
                cached.replace(dest)
            else:
                with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".h3-deliver-") as folder:
                    output = soundtrack.render(cached, Path(folder) / "ready.mp4", mode)
                    output.replace(dest)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"{exc} 本机已缓存原片，可直接重试下载，无需重新生成。") from exc
        _discard_audio_cache(job["id"])
    return actual


def _finish_transfer(job: dict[str, Any]) -> None:
    job_id = job["id"]
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    if job.get("mode") == "training":
        name = lora_jobs.download(job)
        _transition(job, status="done", local_file=name, finished=time.time())
        return
    if job.get("mode") == "enhance":
        result = enhance.download(job)
        _transition(job, status="done", **result, finished=time.time())
        return
    if not job.get("extend"):
        ext = ".mp4"
        if job.get("mode") == "image":
            ext = Path((job.get("remote_output") or {}).get("filename", "")).suffix or ".png"
        output = OUTPUTS_DIR / f"{job_id}{ext}"
        _download_file(job, output)
        _transition(job, status="done", local_file=output.name, finished=time.time(), **_audio_fields(job, output))
        return

    # Retain the raw clip even if ffmpeg fails or the Colab runtime goes away.
    clip = OUTPUTS_DIR / f"{job_id}_clip.mp4"
    full = OUTPUTS_DIR / f"{job_id}_full.mp4"
    legacy = TMP_DIR / f"{job_id}_part.mp4"
    if job["status"] == "joining" and legacy.is_file() and not clip.exists():
        legacy.replace(clip)
    clip_frames = _download_file(job, clip)
    src = next((a for a in list_assets() if a["id"] == job["extend"]["source_id"]), None)
    # A published movie can still be recovered after losing the original.
    # When available, its picture track must also be present in the movie.
    full_frames = (clip_frames or 0) + (media.source_video_frames(LIBRARY_DIR / src["file"]) if src else 0)
    if job.get("atomic_output") and full.is_file() and full.stat().st_size:
        try:
            media.validate_video_output(full, full_frames)
        except ValueError:
            logger.warning("任务 %s 的续拍成片不完整，将重新拼接", job_id)
        else:
            _transition(job, status="done", local_file=full.name, clip_file=clip.name, finished=time.time(),
                        **_audio_fields(job, full))
            return
    joining = _transition(job, status="joining", clip_file=clip.name)
    if not joining:
        return
    if not src:
        raise ValueError("延伸原片已不在素材库中，请先恢复原片。")
    full_src = TMP_DIR / f"{job_id}_src.mp4"
    partial = TMP_DIR / f"{job_id}_joining.mp4"
    try:
        conform_video(LIBRARY_DIR / src["file"], full_src, int(job["width"]), int(job["height"]),
                      bool(src.get("has_audio")))
        opts = {"mute": True} if job.get("sound_mode") == "mute" else {}
        join_clips(full_src, clip, partial, **opts)
        media.validate_video_output(partial, full_frames)
        partial.replace(full)
        _transition(joining, status="done", local_file=full.name, finished=time.time(), **_audio_fields(job, full))
    finally:
        full_src.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)


def _check_series_worker(job: dict, audio: bool) -> None:
    if audio and job.get("shot_cast"):
        # An off-screen actor's bound voice does not require an audio reference node.
        start = job["segment_index"]
        end = start + 1 if job.get("retake_only") else len(job["segments"])
        audio = any(performance.numbers(job["cast_slots"], job["shot_cast"][i])["Audio"]
                    for i in range(start, end) if not job.get("repair_existing") or i in job["repair_existing"])
    if job.get("single_take"):
        if job.get("extend"):
            COMFY.ensure_video_support(job["colab_url"], job["settings"], audio=audio, intensity=job["intensity"])
        return
    first_task = storyboard.clip_task(job["task"], job["segment_index"])
    replacing = job.get("retake_only") or job.get("repair_existing")
    reaches_end = not replacing or job["segment_index"] + 1 == len(job["segments"])
    COMFY.ensure_video_support(job["colab_url"], job["settings"], initial_task=first_task,
                               end_guide=bool((reaches_end and job.get("last_id")) or job.get("match_next")),
                               audio=audio, intensity=job["intensity"])


def _next_existing(job: dict, parts: list[dict]) -> dict:
    """Only advance to another authorised review or local assembly, never a new render."""
    index = job["segment_index"]
    if parts[index]["file"] != job["original_take_files"][index]:
        sequence.clear_replaced_checks(parts, index)
    if action_repair.enabled(job):
        for following in job["repair_existing"]:
            if following > index:
                return dict(status="checking_actions", segment_index=following)
    return dict(status="joining")


def _after_clip(job: dict, parts: list[dict]) -> dict:
    """Decide what to do at a cut before either a GPU or a model call can start."""
    idx = job["segment_index"]
    final = idx + 1 == len(parts)
    warning = (parts[idx].get("continuity") or {}).get("warning")
    updates = dict(segments=parts, remote_output=None, stop_after_segment=None, pause_after_segment=None, pause_after_retake=None,
                   review_reason=None, review_message=None)
    if job.get("retake_only"):
        updates.update(status="review", review_reason="retake",
                       review_message=f"第 {idx + 1} 段已重拍。请选择要保留的版本，通过后在本机拼接，其他段保持不变。")
    elif job.get("pause_after_retake") or (job.get("review") and parts[idx].get("versions")):
        updates.update(status="review", review_reason="retake", review_message="重拍已完成，请选定要保留的版本。")
    elif job.get("review_on_warning") and warning:
        updates.update(status="review", review_reason="warning", review_message="画面检查发现异常，请核对后再继续。")
    elif job.get("review_on_unchecked") and not (parts[idx].get("continuity") or {}).get("available"):
        updates.update(status="review", review_reason="unchecked",
                       review_message="本段画面检测未完成，请手动核对后再继续。已保留原片。")
    elif job.get("review"):
        updates.update(status="review")
    elif idx == 0 and job.get("review_first") and not final:
        updates.update(status="review", review_reason="first_segment",
                       review_message="第 1 段已完成，请确认人物外观、画风和构图。点「通过」后将自动继续拍完其余片段。")
    elif job.get("repair_existing"):
        updates.update(_next_existing(job, parts))
    elif final:
        updates.update(status="joining")
    elif job.get("auto_direct"):
        updates.update(status="directing")
    else:
        updates.update(status="preparing", segment_index=idx + 1)
    if job.get("stop_after_segment") and updates["status"] != "joining":
        stage = "generate" if updates["status"] == "preparing" else "review"
        updates.update(status="cancelled", retry_stage=stage, finished=time.time())
    elif job.get("pause_after_segment") and updates["status"] != "joining":
        stage = "generate" if updates["status"] == "preparing" else "review"
        updates.update(status="paused", retry_stage=stage, finished=time.time())
    return updates


def _pause_direction(job: dict, message: str, *, reason: str = "director_error") -> None:
    _transition(job, status="review", director_started=None, review_reason=reason,
                review_message=f"{message} 已保留原稿，尚未提交下一段。")


def _pause_actions(job: dict, message: str, parts: list[dict] | None = None) -> None:
    _transition(job, status="review", action_check_started=None, segments=parts or job["segments"],
                review_reason="action_review", review_message=f"{message} 已保留本段，可选择版本或手动重拍。")


def _check_actions(job: dict) -> dict | None:
    """Run once after download and before the director, the next GPU job or final assembly."""
    idx = job["segment_index"]
    policy = job.get("action_review")
    if job.get("action_check_started") or not action_repair.enabled(job):
        _pause_actions(job, "上次自动检查中断，未自动重发。")
        return None
    try:
        rw = action_repair.service(load_config(), policy)
        policy = action_repair.reserve(policy, idx)
    except action_repair.ReviewChanged as exc:
        _pause_actions(job, str(exc))
        return None
    started = _transition(job, action_check_started=True)
    if not started:
        return None

    def verify() -> None:
        current = action_repair.service(load_config(), policy)
        provider = rw["provider"]
        if _get_job(started["id"]) != started or current[provider] != rw[provider]:
            raise action_repair.ReviewChanged("任务或看图设置已改变。")

    def debit() -> None:
        # Local decoding and exact duplicate detection do not consume a model request.
        nonlocal started
        reserved = _transition(started, action_review=policy)
        if not reserved:
            raise action_repair.ReviewChanged("任务已改变，未发送画面。")
        started = reserved

    try:
        report = action_repair.inspect(started, rw, verify, debit)
    except Exception as exc:
        # Do not record endpoint errors, raw responses or untrusted exception text.
        message = str(exc) if str(exc) in SAFE_ERRORS or isinstance(exc, action_repair.ReviewChanged) else (
            "自动检查未完成，请核对视频、看图服务和模型响应。未自动重发。")
        _pause_actions(started, message)
        return None

    parts = [dict(s) for s in started["segments"]]
    part = parts[idx]
    part["action_report"] = report
    if report["verdict"] == "no_conflict":
        return _transition(started, action_check_started=None, **_after_clip(started, parts))
    reason = action_repair.pause_message(policy, idx, report)
    if reason:
        _pause_actions(started, reason + " " + report.get("caution", "") + report["evidence"], parts)
        return None
    try:
        prompt = action_repair.corrected_prompt(part, report["fix"])
        if started.get("character_id"):
            assets = {a["id"]: a for a in list_assets()}
            prompt = sequence.validate_part_prompt(started, idx, prompt, assets)
        parts[idx] = sequence.corrected_take(part, prompt, report["fix"])
        verify()
    except ValueError:
        _pause_actions(started, "未获得可安全应用的新动作提示，未自动重拍。", parts)
        return None
    retakes = list(policy["retakes"])
    retakes[idx] += 1
    return _transition(started, status="preparing", segments=parts, action_check_started=None,
                       action_review=dict(policy, retakes=retakes))


def _direct_next(job: dict, assets: dict, *, checked: bool) -> dict | None:
    """The index stays on the approved take until its successor's prompt is durable."""
    idx = job["segment_index"]
    if job.get("director_started") or job.get("auto_direct") is not True:
        # A prior process died with a potentially billable request in flight.
        _pause_direction(job, "上次 AI 续写中断，未自动重发。")
        return None
    upcoming = dict(job, segment_index=idx + 1)
    try:
        cfg = load_config()
        direction.check_consent(cfg, job.get("director_target"))
        sequence.validate_inputs(upcoming, assets)
        if not checked:
            _check_series_worker(upcoming, any(assets[r["id"]]["kind"] == "audio" for r in job["references"]))
    except Exception as exc:
        message = str(exc) if isinstance(exc, ValueError) else "未能确认下一段的素材或算力端，请检查连接。"
        _pause_direction(job, message)
        return None
    started = _transition(job, director_started=True)
    if not started:
        return None

    def still_approved() -> None:
        # FFmpeg may spend several seconds finding the exact cut. A cancellation
        # or service change in that window must win before the frames leave Studio.
        latest = load_config()
        provider = started["director_target"]["provider"]
        current = for_vision(latest["rewriter"])
        if (_get_job(started["id"]) != started or current["provider"] != provider
                or current[provider] != for_vision(cfg["rewriter"])[provider]):
            raise direction.DirectionChanged("任务或改写设置已改变，没有发送剪辑点画面。")

    try:
        suggestion = direction.suggest_next(started, cfg, before_send=still_approved)
        prompt = sequence.validate_part_prompt(started, idx + 1, suggestion["prompt"], assets)
        prompt = direction.validate_directed(prompt, started["segments"][idx + 1]["prompt"])
    except direction.ActionConflict as exc:
        _pause_direction(started, f"AI 提醒第 {idx + 1} 段结尾可能与动作要求冲突。{exc} "
                         "请先复核本段动作，再决定重拍或通过。", reason="action_conflict")
        return None
    except Exception as exc:
        # Never persist raw errors from an external service.
        if str(exc) in SAFE_ERRORS:
            message = str(exc)
        elif isinstance(exc, direction.DirectionChanged):
            message = str(exc)
        elif isinstance(exc, ValueError):
            message = "AI 续写未通过画面、分镜、台词或素材检查。"
        else:
            message = "AI 续写失败，请检查服务连接和模型的看图能力。"
        _pause_direction(started, message)
        return None
    parts = [dict(s) for s in started["segments"]]
    parts[idx + 1].update(original_prompt=parts[idx + 1]["prompt"], prompt=prompt, director_applied=True)
    return _transition(started, status="preparing", segments=parts, segment_index=idx + 1, director_started=None)


def _inspect_cut(job: dict, parts: list[dict], output: Path) -> dict:
    idx = job["segment_index"]
    previous = [(OUTPUTS_DIR / part["file"], part["frames"]) for part in parts[:idx]]
    count = parts[idx]["frames"]
    check = continuity.inspect_segment(output, count, previous, long_take=bool(job.get("long_take")))
    # The original footage isn't a numbered shot. Check just its tail so a
    # long extension neither shifts shot numbers nor compares the wrong end.
    if idx == 0 and job.get("extend") and check.get("available") and not check.get("warning"):
        original = job["extend"]
        asset = get_asset(original["source_id"])
        source = media.managed_file(LIBRARY_DIR, asset["file"], media.VIDEO_EXT)
        end = original["frames"]
        frames = continuity.boundary_overlap(source, end, output, 0, min(count, end))
        if frames is None:
            return dict(available=False, kind="", warning="")
        if frames:
            seconds = round(frames / FPS, 2)
            return dict(available=True, kind="overlap", overlap_frames=frames, seconds=seconds,
                        warning=f"与延伸原片的末尾疑似重复 {seconds:g} 秒，请核对首段开头。")
    return check


def _inspect_following_cut(job: dict, parts: list[dict], output: Path) -> None:
    """Check the other end of a replacement without discarding the incoming check."""
    idx = job["segment_index"]
    if not (job.get("retake_only") or job.get("repair_existing")) or idx + 1 >= len(parts):
        return
    current, following = parts[idx:idx+2]
    path = media.managed_file(OUTPUTS_DIR, following["file"], media.VIDEO_EXT)
    result = continuity.inspect_following(output, current["frames"], path, following["frames"],
                                          long_take=bool(job.get("long_take")))
    current["continuity"] = sequence.cut_checks(current.get("continuity"), result)


def _reuse_cut(job: dict) -> bool:
    """No changes means no extra encode. Acquire the shared file before its owner can be removed."""
    if not job.get("repair_existing") or [p["file"] for p in job["segments"]] != job["original_take_files"]:
        return False
    with storage_transaction():
        records = load_json(JOBS_PATH, [])
        current = next((r for r in records if r["id"] == job["id"]), None)
        if current != job:
            return True  # Stop this obsolete worker.
        parent = next((r for r in records if r["id"] == job["parent_id"]), None)
        if not parent:
            return False
        try:
            path = media.managed_file(OUTPUTS_DIR, parent["local_file"], media.VIDEO_EXT)
            if not path.stat().st_size:
                return False
        except (OSError, ValueError):
            return False
        current.update(status="done", finished=time.time(), local_file=path.name, reused_output=True)
        if job.get("single_take") and job.get("extend"):
            current["clip_file"] = job["segments"][0]["file"]
        save_json(JOBS_PATH, records)
    return True


def _start_cloud_series(job: dict[str, Any]) -> None:
    """Upload references once and hand the full segmented plan to Colab's autonomous runner."""
    try:
        assets = {a["id"]: a for a in list_assets()}
        plan = sequence.build_cloud_series_plan(job, assets, COMFY)
        _prepare_gpu(load_config(), job["colab_url"], job.get("engine", "enhanced"))
        first_seg = plan["segments"][0]
        submitting = _transition(
            job, status="submitting",
            steps=first_seg["steps"], transition_step=first_seg["low"],
            force_reupload=None, submission_id=job["id"], request_marker=job["id"],
        )
        if not submitting:
            return
        COMFY.start_cloud_series(job["colab_url"], plan)
        _transition(submitting, status="running", submission_id=None)
    except Exception as exc:
        _transition(job, status="error", error=f"云端独立分段启动失败：{exc}", finished=time.time(),
                    submission_id=None, submission_uncertain=None)


def _download_cloud_series(job: dict[str, Any]) -> None:
    """Download the final stitched video produced by Colab's autonomous runner."""
    output = OUTPUTS_DIR / f"{job['id']}.mp4"
    _download_file(job, output)
    if job.get("extend"):
        assets = {a["id"]: a for a in list_assets()}
        src = assets.get(job["extend"]["source_id"])
        if src and (LIBRARY_DIR / src["file"]).is_file():
            joined = OUTPUTS_DIR / f"{job['id']}_joined.mp4"
            full_src = TMP_DIR / f"{job['id']}_cloud_src.mp4"
            try:
                conform_video(LIBRARY_DIR / src["file"], full_src, int(job["width"]), int(job["height"]),
                              bool(src.get("has_audio")))
                opts = {"mute": True} if job.get("sound_mode") == "mute" else {}
                join_clips(full_src, output, joined, **opts)
                joined.replace(output)
            finally:
                full_src.unlink(missing_ok=True)
                joined.unlink(missing_ok=True)
    fields = _audio_fields(job, output)
    _transition(job, status="done", local_file=output.name, remote_output=None, finished=time.time(), **fields)


def _run_sequence(job: dict[str, Any], *, checked: bool = False) -> None:
    """Advance one locked series to its next remote wait, or to completion."""
    if job.get("cloud_autonomous") and job["status"] == "downloading":
        try:
            _download_cloud_series(job)
        except Exception as exc:
            logger.warning("云端分段任务 %s 下载失败：%s", job["id"], exc)
            _transition(job, status="error", error=f"云端成片下载失败：{exc}", finished=time.time())
        return
    idx = job["segment_index"]
    parts = [dict(s) for s in job["segments"]]
    try:
        if job["status"] == "submitting":
            # The transfer lock was released without a prompt ID. Even if no
            # history is visible, the worker may already be charging for this clip.
            raise RuntimeError("上次提交中断，无法确认远端是否已接收，请先核对队列，重试可能重复生成。")

        if job["status"] == "downloading":
            # Automatic continuations reuse the inventory checked for this series.
            # Recheck when the user moved a download to a recovered tunnel.
            checked = not job.get("force_reupload")
            suffix = f"_{parts[idx]['take_id']}" if parts[idx].get("take_id") else ""
            output = OUTPUTS_DIR / f"{job['id']}_{idx + 1:02d}{suffix}.mp4"
            actual = _download_file(job, output)
            if job.get("single_take"):
                parts[idx].update(frames=actual, seconds=actual / FPS, output_frames=actual)
            parts[idx]["file"] = output.name
            parts[idx].update(_audio_fields(job, output, frames=parts[idx]["frames"]))
            # A diagnostic must never interrupt a paid render, replay the job,
            # or make an otherwise valid clip unavailable to the user.
            try:
                parts[idx]["continuity"] = _inspect_cut(job, parts, output)
            except Exception:
                parts[idx]["continuity"] = dict(available=False, kind="", warning="")
                logger.warning("第 %d 段未能完成画面检查，请手动核对。", idx + 1)
            try:
                _inspect_following_cut(job, parts, output)
            except Exception:
                parts[idx]["continuity"] = sequence.cut_checks(
                    parts[idx]["continuity"], dict(available=False, kind="", warning=""))
                logger.warning("第 %d 段与下一段的衔接检查未完成，请手动核对。", idx + 1)
            if (action_repair.enabled(job) and not job.get("stop_after_segment")
                    and not job.get("pause_after_segment")
                    and not job.get("pause_after_retake") and not job.get("retake_only")):
                advanced = _transition(job, status="checking_actions", segments=parts, remote_output=None)
            else:
                advanced = _transition(job, **_after_clip(job, parts))
                if advanced and advanced["status"] == "paused":
                    try:
                        cp = checkpoints.save(advanced, note=advanced.get("checkpoint_note", ""))
                        _transition(advanced, checkpoint_saved_at=cp["saved_at"])
                    except Exception:
                        pass
            if not advanced or advanced["status"] in ("cancelled", "review", "paused"):
                return
            job = advanced
            idx = job["segment_index"]

        while job["status"] == "checking_actions":
            advanced = _check_actions(job)
            if not advanced or advanced["status"] in ("cancelled", "review"):
                return
            job = advanced
            idx = job["segment_index"]

        assets = {a["id"]: a for a in list_assets()}
        if job["status"] == "directing":
            advanced = _direct_next(job, assets, checked=checked)
            if not advanced:
                return
            job = advanced
            idx = job["segment_index"]
            checked = True
        if job["status"] == "joining":
            if _reuse_cut(job):
                return
            full = sequence.assemble(job, assets)
            fields = {}
            if job.get("single_take"):
                part = job["segments"][0]
                prompt = sound_prompt.apply(part["prompt"], job.get("sound_mode", "original"))
                fields["final_prompt"] = action_logic.add_visual_cues(prompt, [part.get("action_cue", "")])
                if job.get("extend"):
                    fields["clip_file"] = part["file"]
                elif part.get("audio_report"):
                    fields["audio_report"] = part["audio_report"]
            if "audio_report" not in fields:
                fields.update(_audio_fields(job, full))
            _transition(job, status="done", local_file=full.name, finished=time.time(), **fields)
            return

        if job.get("repair_existing") and job["status"] != "preparing":
            raise ValueError("当前阶段不允许重拍，请刷新。")
        if not checked:
            _check_series_worker(job, any(assets.get(r["id"], {}).get("kind") == "audio" for r in job["references"]))
        workflow, _, steps, low = sequence.build_workflow(job, assets, COMFY)
        if idx == 0 or job.get("repair_existing"):
            _prepare_gpu(load_config(), job["colab_url"], job.get("engine", "enhanced"))
        request_id = str(uuid.uuid4())
        parts = [dict(part) for part in job["segments"]]
        if job.get("action_logic"):
            parts[idx]["action_cue"] = sequence.action_cue(job, idx)
        submitting = _transition(job, status="submitting", steps=steps, transition_step=low, force_reupload=None,
                                 submission_id=request_id, request_marker=request_id, segments=parts)
        if not submitting:
            return  # Cancelled during reference preparation.
        job = submitting
        prompt_id = COMFY.queue_prompt(job["colab_url"], workflow, MONITOR.client_id, request_id)
        # Never mutate the snapshot used for the compare-and-swap.
        parts = [dict(s) for s in job["segments"]]
        parts[idx]["prompt_id"] = prompt_id
        _transition(job, status="queued", segments=parts, submission_id=None)
    except PromptRejected as exc:
        _transition(job, status="error", error=f"第 {idx + 1} 段提交被拒绝：{exc}", finished=time.time(),
                    submission_id=None, submission_uncertain=None)
    except Exception as exc:
        if job["status"] == "checking_actions":
            current = _get_job(job["id"])
            if current["status"] == "checking_actions":
                _pause_actions(current, "自动检查中断，请核对本地存储。")
            return
        if job["status"] == "directing":
            _pause_direction(job, "未能安全保存 AI 续写结果，请核对本地存储。")
            return
        if job["status"] == "submitting":
            detail = "提交结果待确认。请先查找原任务，直接重试可能重复生成。"
        else:
            detail = f"处理失败：{exc}"
        logger.warning("分段任务 %s 第 %s 段 %s：%s", job["id"], idx + 1, job["status"], detail)
        invalid = job["status"] == "downloading" and isinstance(exc, media.InvalidVideoOutput)
        _transition(job, status="error", error=f"第 {idx + 1} 段{detail}", finished=time.time(),
                    invalid_video=True if invalid else None)


def _run_single_migration(job: dict[str, Any]) -> None:
    """Re-upload local inputs and resubmit a single image/video job onto a new worker."""
    cfg = load_config()
    url = job["colab_url"]
    mode = job.get("mode", "text")
    engine = job.get("engine", "enhanced")
    try:
        if mode == "image":
            req = {
                "mode": "image",
                "engine": engine,
                "prompt": job.get("prompt", ""),
                "final_prompt": job.get("final_prompt", ""),
                "seed": job.get("seed", -1),
                "aspect": job.get("aspect", "auto"),
                "image_size": job.get("image_size", "1.3K"),
                "tray": job.get("tray", []),
            }
            for k in ("checkpoint", "negative_prompt", "steps", "cfg", "denoise",
                      "lora_name", "lora_strength", "style_lora_name", "style_lora_strength"):
                if k in job:
                    req[k] = job[k]
            _, refs = resolve_image_inputs(req)
            is_sd = engine in sd.SD_ENGINES
            size = (int(job["width"]), int(job["height"]))
            if is_sd:
                params = sd.options(req, has_image=bool(refs))
                COMFY.ensure_sd_checkpoint(url, params["checkpoint"])
                if params.get("lora_name"):
                    COMFY.ensure_sd_lora(url, *(params[k] for k in ("lora_name", "style_lora_name") if k in params))
            for item in refs:
                item["remote_name"] = COMFY.upload_file(url, Path(item["local_path"]), remote_name=item["remote_name"], force=True)
            if is_sd:
                source_image = refs[0]["remote_name"] if refs else None
                wf, seed = build_sd_image_workflow(job["final_prompt"], size, params, source_image=source_image, seed=job.get("seed", -1))
            else:
                unet_name, clip_name = _h3_image_models(url, cfg)
                wf, seed = build_h3_image_workflow(
                    cfg, job["final_prompt"], size, refs, seed=job.get("seed", -1),
                    unet_name=unet_name, clip_name=clip_name,
                )
            _prepare_gpu(cfg, url, engine, job.get("checkpoint"))
        elif mode in ("text", "ref", "frames"):
            req = {
                "mode": mode,
                "engine": engine,
                "prompt": job.get("prompt", ""),
                "final_prompt": job.get("final_prompt", ""),
                "tray": job.get("tray", []),
                "first_id": job.get("first_id"),
                "last_id": job.get("last_id"),
                "intensity": job.get("intensity", "off"),
                "sound_mode": job.get("sound_mode", "original"),
            }
            _, chosen, task, extend_src = resolve_video_inputs(req, include_tail=True)
            media.ffmpeg_exe()
            if extend_src:
                COMFY.ensure_video_support(url, cfg, audio=bool(chosen["audio"]), intensity=req["intensity"])
            for kind in ("image", "video", "audio"):
                for item in chosen[kind]:
                    item["remote_name"] = COMFY.upload_file(url, Path(item["local_path"]), remote_name=item["remote_name"], force=True)
            size = (int(job["width"]), int(job["height"]))
            extend_tail_remote = None
            if extend_src:
                tail_name = f"h3s_tail_{uuid.uuid4().hex[:10]}.mp4"
                tail_local = TMP_DIR / tail_name
                try:
                    conform_video(
                        Path(extend_src["local_path"]),
                        tail_local,
                        size[0],
                        size[1],
                        bool(extend_src.get("has_audio")),
                        tail=float(cfg["extend"]["tail_seconds"]),
                        audio_filter=soundtrack.filter_chain(job.get("sound_mode", "original")),
                    )
                    extend_tail_remote = COMFY.upload_file(url, tail_local, remote_name=tail_name, force=True)
                finally:
                    tail_local.unlink(missing_ok=True)
            if engine == "lite":
                wf, seed, _, _ = build_lite_video_workflow(
                    job["final_prompt"], task, chosen, seconds=float(job["seconds"]),
                    size=size, seed=job.get("seed", -1), steps=int(job.get("steps") or 6),
                )
            else:
                wf, seed, _, _ = build_enhanced_video_workflow(
                    cfg, job["final_prompt"], task, chosen, seconds=float(job["seconds"]),
                    size=size, fast=bool(job.get("fast", True)), intensity=str(job.get("intensity", "off")),
                    seed=job.get("seed", -1), extend_tail_remote=extend_tail_remote,
                    stylized_lora=bool(job.get("stylized_lora", False)),
                )
            _prepare_gpu(cfg, url, engine)
        else:
            raise ValueError("该类型任务不支持换地址重新生成。")

        request_id = str(uuid.uuid4())
        submitting = _transition(job, status="submitting", submission_id=request_id, request_marker=request_id, seed=seed)
        if not submitting:
            return
        prompt_id = COMFY.queue_prompt(url, wf, MONITOR.client_id, request_id)
        _transition(submitting, status="queued", remote_prompt_id=prompt_id, submission_id=None, submission_uncertain=None)
    except PromptRejected as exc:
        _transition(job, status="error", error=f"换地址提交被拒绝：{exc}", finished=time.time(),
                    submission_id=None, submission_uncertain=None)
    except Exception as exc:
        latest = _get_job(job["id"])
        if latest["status"] == "submitting":
            _mark_unconfirmed(latest)
            return
        if latest["status"] in ("preparing", "submitting"):
            _transition(latest, status="error", error=f"换地址续跑失败：{exc}", finished=time.time())


def _download_worker(job_id: str) -> None:
    try:
        with file_lock(TMP_DIR / f".transfer-{job_id}.lock", blocking=False) as acquired:
            if not acquired:
                return  # Another process owns this transfer.
            # The refresh snapshot may predate a terminal transition and deletion.
            job = next((j for j in _read_jobs() if j["id"] == job_id), None)
            if job is None or job["status"] not in LOCAL_STATES:
                return
            if job.get("segmented"):
                with transfers.track(TMP_DIR, job_id):
                    _run_sequence(job)
                return
            if job["status"] == "preparing":
                with transfers.track(TMP_DIR, job_id):
                    _run_single_migration(job)
                return
            if job["status"] == "submitting":
                _mark_unconfirmed(job)
                return
            try:
                with transfers.track(TMP_DIR, job_id):
                    _finish_transfer(job)
            except Exception as exc:
                logger.warning("任务 %s 拉取/合成失败：%s", job_id, exc)
                # The worker may have advanced from downloading to joining.
                latest = _get_job(job_id)
                if latest["status"] in TRANSFER_STATES:
                    _transition(latest, status="error", error=f"拉取/合成成品失败：{exc}", finished=time.time())
    finally:
        with STORAGE_LOCK:
            _TRANSFERRING.discard(job_id)


def _start_transfer(job: dict[str, Any]) -> None:
    job_id = job["id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", job_id):
        _transition(job, status="error", error="无法识别远程任务编号。", finished=time.time())
        return
    with STORAGE_LOCK:
        if job_id in _TRANSFERRING:
            return
        _TRANSFERRING.add(job_id)
        try:
            threading.Thread(target=_download_worker, args=(job_id,), daemon=True).start()
        except Exception:
            _TRANSFERRING.discard(job_id)
            raise


def recover_jobs() -> None:
    """Resume local stages. Never replay a workflow that may already have been submitted."""
    for job in _read_jobs():
        if job["status"] in LOCAL_STATES:
            _start_transfer(job)


def _next_action(job: dict, req: dict, index: int) -> None:
    if "next_action_note" not in req:
        return
    if not job.get("action_logic") or index + 1 >= len(job["segments"]):
        raise ValueError("当前任务无法修改下一段的动作要求。")
    following = job["segments"][index + 1]
    note = action_logic.note(req["next_action_note"])
    if note:
        following["action_note"] = note
    else:
        following.pop("action_note", None)


def suggest_segment(job_id: str, req: dict[str, Any]) -> dict[str, Any]:
    """Suggest a continuation of the chosen take, without mutating the job."""
    if not isinstance(req, dict) or req.get("consent") is not True:
        raise ValueError("请先确认发送本段末尾画面和分镜文字。")
    job = _get_job(job_id)
    index, revision = req.get("segment_index"), req.get("revision")
    if (not job.get("segmented") or job.get("retake_only") or job.get("repair_existing") or job.get("status") != "review"
            or type(index) is not int or index != job["segment_index"]
            or type(revision) is not int or revision != job.get("review_revision", 0)
            or not 0 <= index < len(job["segments"]) - 1):
        raise ValueError("仅可在审核时为下一段生成建议，请刷新任务。")
    config = load_config()
    rw = for_vision(config["rewriter"])
    if (req.get("provider") != rw["provider"]
            or ("expected_model" in req and req["expected_model"] != rw[rw["provider"]].get("model"))
            or (rw["provider"] == "openai" and req.get("base_url") != rw["openai"]["base_url"])):
        raise ValueError("改写服务已改变，请刷新页面并重新确认。")
    assets = {a["id"]: a for a in list_assets()}
    parts = job["segments"]
    parts[index] = sequence.select_take(parts[index], req.get("file"))
    parts[index+1]["prompt"] = sequence.validate_part_prompt(job, index+1, req.get("next_prompt"), assets)
    _next_action(job, req, index)
    result = direction.suggest_next(job, config)
    result["prompt"] = sequence.validate_part_prompt(job, index+1, result["prompt"], assets)
    return result


def _adopt_single(parent: dict, cfg: dict, url: str, assets: dict) -> dict:
    """Reconstruct an older native H3 take from the exact prompt, seed and ordered references."""
    if (not parent.get("final_prompt") or type(parent.get("seed")) is not int or parent["seed"] < 0
            or any(type(parent.get(key)) is not int or parent[key] <= 0 for key in ("width", "height"))
            or type(parent.get("seconds")) not in (int, float)
            or not MIN_VIDEO_SECONDS <= parent["seconds"] <= MAX_VIDEO_SECONDS):
        raise ValueError("旧任务缺少原始拍摄参数，请使用「复核动作」查看画面。")
    tagged, chosen, task, source = resolve_video_inputs(parent, include_tail=False, index=assets)
    extension = parent.get("extend") or {}
    if (task != parent.get("task") or (source or {}).get("id") != extension.get("source_id")
            or (extension and (not source or parent["engine"] == "lite"
                               or parent.get("clip_file") == parent["local_file"]))):
        raise ValueError("无法确认原始素材或新增片段，未发送画面。")
    if extension.get("context_length") is not None:
        cfg = dict(cfg, extend=dict(cfg["extend"], context_length=extension["context_length"]))
    job = sequence.create_job(parent, cfg, url, tagged, chosen, task, source, parent["seconds"],
                              (parent["width"], parent["height"]), single_prompt=parent["final_prompt"])
    job.update(cast.job_metadata(chosen))
    for key in ("project_id", "project_name"):
        if key in parent:
            job[key] = parent[key]
    name = parent.get("clip_file") if extension else parent["local_file"]
    path = media.managed_file(OUTPUTS_DIR, name, media.VIDEO_EXT)
    part = job["segments"][0]
    count = media.validate_video_output(path, part["frames"])
    if not 1 <= count <= MAX_VIDEO_SECONDS * FPS:
        raise ValueError("新增片段的实际长度超出自动检查范围。")
    part.update(file=name, frames=count, seconds=count / FPS, output_frames=count)
    job.update(parent_id=parent["id"], adopted_single=True)
    return job


def repair_existing(job_id: str, req: dict) -> dict:
    """Start a separate, bounded pass over selected, already-rendered H3 takes."""
    parent = _get_job(job_id)
    cfg = load_config()
    indices, policy = action_repair.selection(parent, req, cfg)
    # Never silently reuse an old tunnel, even when it was the last known default.
    url = _target_url(req, {}) if policy["limit"] else ""
    assets = {a["id"]: a for a in list_assets()}
    if parent.get("segmented"):
        if not parent.get("settings") or "references" not in parent:
            raise ValueError("原分段任务缺少拍摄设置，请使用「复核动作」查看画面。")
        job = sequence.fork_plan(parent)
        job["segments"] = [dict(s) for s in parent["segments"]]
    else:
        job = _adopt_single(parent, cfg, url, assets)
    parts = job["segments"]
    stamps = []
    for index, part in enumerate(parts):
        path = sequence._segment_path(part, index)
        stamps.append(action_repair.fingerprint(path))
        if index in indices:
            part.pop("action_report", None)
    job.update(colab_url=url, status="checking_actions", segment_index=indices[0], repair_existing=indices,
               original_take_files=[s["file"] for s in parts], repair_stamps=stamps, force_reupload=True,
               review=False, action_logic=True, action_review=policy)
    with storage_transaction():
        records = load_json(JOBS_PATH, [])
        current = next((r for r in records if r["id"] == job_id), None)
        if current != parent or assets != {a["id"]: a for a in load_json(ASSETS_PATH, [])}:
            raise ValueError("原任务或素材已变化，请刷新后重新确认。")
        sequence.validate_inputs(job, assets)
        current["review_revision"] = req["revision"] + 1
        records.insert(0, job)
        save_json(JOBS_PATH, records)
    _start_transfer(job)
    return job


def review_segment(job_id: str, req: dict[str, Any]) -> dict[str, Any]:
    """Commit the decision before starting any transfer or remote submission."""
    if not isinstance(req, dict) or req.get("action") not in ("approve", "retake", "restore"):
        raise ValueError("未知的分段审核操作。")
    action, index, revision = req["action"], req.get("segment_index"), req.get("revision")
    with storage_transaction():
        records = load_json(JOBS_PATH, [])
        job = next((j for j in records if j["id"] == job_id), None)
        if not job or not job.get("segmented"):
            raise ValueError("找不到该分段任务。")
        if type(index) is not int or not 0 <= index < len(job["segments"]):
            raise ValueError("请选择有效的分段。")
        if type(revision) is not int or revision != job.get("review_revision", 0):
            raise ValueError("任务已更新，请刷新后重新审核。")
        fork = action == "retake" and job["status"] == "done"
        if "retake_only" in req or "match_next" in req:
            if not fork or any(type(req[k]) is not bool for k in ("retake_only", "match_next") if k in req):
                raise ValueError("只能为已完成的成片选择重拍范围，请使用布尔值。")
            if req.get("match_next") and (not req.get("retake_only") or index + 1 >= len(job["segments"])):
                raise ValueError("只重拍一段且保留了下一段时，才可用下一段首帧引导。")
        restore = action == "restore" and job["status"] in ("error", "cancelled")
        if not fork and (index != job["segment_index"] or (job["status"] != "review" and not restore)):
            raise ValueError("只能审核当前等待确认的分段，或从已完成的任务重拍。")
        assets = {a["id"]: a for a in load_json(ASSETS_PATH, [])}
        current = job["segments"][index]
        scan = job.get("repair_existing")
        final = index == (scan[-1] if scan else len(job["segments"]) - 1) or bool(job.get("retake_only"))
        if scan and ("next_action_note" in req or "next_prompt" in req):
            raise ValueError("检查成片时会保留下一段，不能修改其分镜。")
        if "disable_action_review" in req:
            if (req["disable_action_review"] is not True or action != "approve" or final
                    or not action_repair.enabled(job)):
                raise ValueError("仅可在通过当前段时关闭后续自动动作检查。")
            job["action_review"]["disabled"] = True
        for decision in ("keep_next_prompt", "disable_director"):
            if decision in req and (type(req[decision]) is not bool or not job.get("auto_direct")
                                    or action != "approve" or final):
                raise ValueError("仅可在通过当前段时选择是否继续 AI 导演。")
        skip_director = req.get("keep_next_prompt", job.get("review_reason") in ("director_error", "action_conflict"))
        if req.get("disable_director"):
            job.pop("director_target", None)
            job.pop("auto_direct", None)
        if "next_action_note" in req:
            if action != "approve" or final:
                raise ValueError("只能在通过当前段时修改下一段。")
            _next_action(job, req, index)
        if "next_prompt" in req:
            if action != "approve" or final:
                raise ValueError("只能在通过当前段时修改下一段。")
            following = job["segments"][index+1]
            edited = sequence.validate_part_prompt(job, index+1, req["next_prompt"], assets)
            if edited != following["prompt"]:
                # A manual edit or an already approved suggestion always wins.
                skip_director = True
                following["prompt"] = edited
        if action == "retake":
            updated = sequence.retake(job, index, req, assets)
        else:
            if action == "restore" and (not restore or current.get("file") or not current.get("versions")):
                raise ValueError("当前分段没有可恢复的旧版。")
            selected = sequence.select_take(current, req.get("file", current.get("file")))
            job["segments"][index] = selected
            if index == 0:
                job["seed"] = selected["seed"]
            if restore:
                sequence.validate_inputs(job, assets)
                for key in ("error", "finished", "retry_stage", "remote_output", "stop_after_segment",
                            "submission_uncertain", "submission_id", "request_marker", "invalid_video",
                            "pause_after_retake"):
                    job.pop(key, None)
                job["status"] = "review"
            elif scan:
                job.update(_next_existing(job, job["segments"]))
            elif final:
                if job.get("retake_only"):
                    sequence.validate_inputs(job, assets)
                    if selected["file"] != job["original_take_file"]:
                        sequence.clear_replaced_checks(job["segments"], index)
                job["status"] = "joining"
            else:
                sequence.validate_inputs(dict(job, segment_index=index + 1), assets)
                if job.get("auto_direct") and not skip_director:
                    job["status"] = "directing"
                else:
                    job.update(segment_index=index + 1, status="preparing")
            updated = job
        for key in ("review_reason", "review_message", "director_started"):
            updated.pop(key, None)
        if "colab_url" in req and updated["status"] in ("preparing", "directing", "checking_actions"):
            url = _target_url(req, {})
            if url != updated["colab_url"]:
                updated.update(colab_url=url, force_reupload=True)
        if updated["status"] == "preparing" and not updated.get("colab_url"):
            raise ValueError("请先填写重拍使用的 Colab 算力地址。")
        if fork:
            # Invalidate duplicate clicks from the same snapshot, even across processes.
            job["review_revision"] = revision + 1
            records.insert(0, updated)
        else:
            updated["review_revision"] = revision + 1
            records[records.index(job)] = updated
        save_json(JOBS_PATH, records)
    if updated["status"] != "review":
        _start_transfer(updated)
    return updated


def _output_fields(job: dict, entry: dict) -> dict:
    if job.get("mode") == "training":
        return lora_jobs.output_fields(job, entry)
    is_image = job.get("mode") == "image"
    error = check_image_wiring(entry, job.get("refs") or [], job.get("engine", DEFAULT_IMAGE_ENGINE)) if is_image else None
    if job.get("mode") == "enhance":
        saved = (entry.get("outputs") or {}).get("sv") or {}
        output = find_saved_video({"outputs": {"sv": saved}})
        if not output or not output["filename"].lower().endswith(".mp4"):
            error = "增强任务缺少 MP4 成片，请检查 Colab 视频保存节点。"
    else:
        output = find_saved_image(entry) if is_image else find_saved_video(entry)
    if error or not output:
        error = error or ("ComfyUI 完成但未找到输出图片。" if is_image else "ComfyUI 完成但未找到输出视频。")
        raise ValueError(error)
    return dict(remote_output=output, atomic_output=True)


def _drive_output_match(job: dict[str, Any], url: str, candidate: str, *, uncertain: bool) -> dict[str, Any] | None:
    """Check whether the worker's Google Drive output backup already contains this prompt's result."""
    marker = candidate if uncertain else job.get("request_marker")
    item = COMFY.get_drive_output(url, candidate, marker=marker)
    if not isinstance(item, dict):
        return None
    pid = item.get("prompt_id")
    if not isinstance(pid, str) or not pid:
        return None
    item_marker = item.get("request_marker") or ""
    if marker and item_marker and item_marker != marker:
        return None
    files = item.get("files") or []
    if not isinstance(files, list) or not files:
        return None
    mode = job.get("mode")
    chosen = None
    for entry in files:
        if not isinstance(entry, dict) or not entry.get("filename"):
            continue
        kind = entry.get("kind", "")
        fname = str(entry.get("filename", "")).lower()
        if mode == "image" and (kind == "images" or fname.endswith((".png", ".jpg", ".jpeg", ".webp"))):
            chosen = entry
            break
        if mode == "training" and (kind == "h3_lora" or fname.endswith(".safetensors")):
            chosen = entry
            break
        if mode not in ("image", "training") and (kind in ("videos", "gifs") or fname.endswith((".mp4", ".webm", ".mov"))):
            chosen = entry
            break
    if not chosen:
        return None
    if job.get("sha256") and chosen.get("sha256") and chosen["sha256"] != job["sha256"]:
        return None
    out = {
        "filename": chosen["filename"],
        "subfolder": chosen.get("subfolder", ""),
        "stored": chosen.get("stored") or chosen["filename"],
        "type": "output",
        "source": "drive",
        "prompt_id": pid,
        "sha256": chosen.get("sha256", ""),
    }
    res: dict[str, Any] = {"prompt_id": pid, "remote_output": out, "atomic_output": True}
    if mode == "training" and chosen.get("sha256"):
        res["sha256"] = chosen["sha256"]
    return res


def locate_job(job_id: str, *, colab_url: str | None = None) -> dict[str, Any]:
    """Find an existing remote run or Drive output backup. Never enqueue the segment being located."""
    job = _get_job(job_id)
    uncertain = job["status"] == "unconfirmed" or (
        job["status"] == "error" and job.get("submission_uncertain"))
    disconnected = job["status"] in ("queued", "running") and job.get("sync_error")
    download = (job["status"] == "error" and job.get("remote_output")
                and (not job.get("segmented") or job.get("retry_stage") == "download"))
    paused_lookup = job["status"] == "paused" and bool(_remote_id(job) or job.get("remote_output"))
    if job.get("cancel_requested") or not (uncertain or disconnected or download or paused_lookup):
        raise ValueError("只能查找待确认、断线、暂停或下载失败的原任务。")
    candidate = job.get("submission_id") if uncertain else _remote_id(job)
    if not candidate:
        raise ValueError("缺少原任务的请求编号，请人工核对 Colab 队列。")
    url = _target_url({"colab_url": colab_url}, {}) if colab_url is not None else job["colab_url"]
    drive_match = None
    if job.get("cloud_autonomous"):
        remote = COMFY.get_cloud_series(url, job["id"])
        rstatus = remote.get("status")
        parts = [dict(s) for s in job["segments"]]
        for rseg in remote.get("segments") or []:
            ri = rseg.get("index")
            if isinstance(ri, int) and 0 <= ri < len(parts):
                if rseg.get("prompt_id"):
                    parts[ri]["prompt_id"] = rseg["prompt_id"]
                if rseg.get("remote_output"):
                    parts[ri]["remote_output"] = rseg["remote_output"]
        if rstatus == "done" and isinstance(remote.get("final_output"), dict):
            changes = dict(colab_url=url, status="downloading", remote_output=remote["final_output"],
                           atomic_output=True, segments=parts, segment_index=len(parts) - 1,
                           error=None, finished=None, retry_stage=None, **dict.fromkeys(_SYNC_FIELDS))
            updated = _transition(job, locating=True, **changes)
            if not updated:
                raise ValueError("查找期间任务已更新，请刷新后查看。")
            _start_transfer(updated)
            return updated
        if rstatus in ("queued", "running"):
            idx = int(remote.get("current_index") or 0)
            changes = dict(colab_url=url, status=rstatus, segments=parts,
                           segment_index=max(0, min(idx, len(parts) - 1)),
                           error=None, finished=None, retry_stage=None, **dict.fromkeys(_SYNC_FIELDS))
            updated = _transition(job, locating=True, **changes)
            if not updated:
                raise ValueError("查找期间任务已更新，请刷新后查看。")
            return updated
        raise ComfyError(remote.get("error") or "云端分段任务未完成且未运行。")
    if download:
        # Never request a stale filename from another endpoint on the strength
        # of a queue entry alone. Require the original successful output or a verified Drive backup.
        pid = candidate
        entry = None
        try:
            entry = COMFY.get_history(url, pid)
        except ComfyError:
            entry = None
        if entry:
            verify_prompt_row(entry.get("prompt"), pid, job.get("request_marker"))
            status = entry.get("status") or {}
            if (status.get("status_str", "success") != "success" or status.get("completed") is False
                    or any(m and m[0] in ("execution_interrupted", "execution_error") for m in status.get("messages", []))):
                raise ComfyError("原任务没有成功完成的记录，未下载。")
            fields = _output_fields(job, entry)
            if any(fields.get(k) != job.get(k) for k in ("remote_output", "sha256")):
                raise ComfyError("历史成品与原任务不一致，已保留原地址。")
        else:
            try:
                drive_match = _drive_output_match(job, url, pid, uncertain=False)
            except ComfyError:
                drive_match = None
            if not drive_match:
                raise ComfyError("未找到原任务的成品记录或 Drive 备份，已保留原地址。")
    else:
        try:
            if uncertain:
                pid = COMFY.find_prompt(url, candidate, unconfirmed=True)
            else:
                pid = COMFY.find_prompt(url, candidate, request_marker=job.get("request_marker"))
        except ComfyError as exc:
            if "没有找到匹配的原任务" not in str(exc):
                raise
            try:
                drive_match = _drive_output_match(job, url, candidate, uncertain=uncertain)
            except ComfyError:
                drive_match = None
            if not drive_match:
                raise
            pid = drive_match["prompt_id"]
    to_download = download or bool(drive_match)
    changes = dict(colab_url=url, status="downloading" if to_download else "queued",
                   submission_id=None, submission_uncertain=None, error=None, finished=None,
                   retry_stage=None, **dict.fromkeys(_SYNC_FIELDS), invalid_video=None)
    if drive_match:
        changes["remote_output"] = drive_match["remote_output"]
        changes["atomic_output"] = True
        if drive_match.get("sha256"):
            changes["sha256"] = drive_match["sha256"]
    if job.get("segmented"):
        parts = [dict(s) for s in job["segments"]]
        parts[job["segment_index"]]["prompt_id"] = pid
        changes.update(segments=parts)
        if url != job["colab_url"]:
            changes.update(force_reupload=True)
    elif pid != job_id:
        changes.update(remote_prompt_id=pid)
    if uncertain:
        changes.update(request_marker=candidate)
    updated = _transition(job, locating=True, **changes)
    if not updated:
        raise ValueError("查找期间任务已更新，请刷新后查看。")
    if to_download:
        _start_transfer(updated)
    return updated


def retry_job(job_id: str, *, colab_url: str | None = None) -> None:
    job = _get_job(job_id)
    if job.get("segmented"):
        migrating = job["status"] in REMOTE_STATES and job.get("sync_error")
        if not migrating and job["status"] not in ("error", "cancelled", "paused"):
            raise ValueError("只能继续已失败、暂停、中止或无法同步的分段任务。")
        replace_download = job.get("retry_stage") == "download" and colab_url is not None
        stage = "generate" if migrating or replace_download else (job.get("retry_stage") or ("generate" if job["status"] == "paused" else None))
        changes = {"error": None, "finished": None, "retry_stage": None,
                   "submission_uncertain": None, "submission_id": None, "invalid_video": None,
                   "pause_after_segment": None}
        if stage == "generate":
            url = _target_url({"colab_url": colab_url}, {}) if colab_url is not None else job["colab_url"]
            if (migrating or (replace_download and not job.get("invalid_video"))) and url == job["colab_url"]:
                raise ValueError("原任务可能仍在执行，请明确填写不同的 Colab 算力地址。")
            sequence.validate_inputs(job, {a["id"]: a for a in list_assets()})
            parts = [dict(s) for s in job["segments"]]
            parts[job["segment_index"]].pop("prompt_id", None)
            changes.update(status="preparing", segments=parts, colab_url=url, remote_output=None,
                           **dict.fromkeys(_SYNC_FIELDS), cancel_requested=None,
                           cancel_until=None, stop_after_segment=None, force_reupload=True,
                           attempt=job.get("attempt", 0) + 1)
        elif colab_url is not None:
            raise ValueError("仅重新生成分段时可以更换算力地址。")
        elif stage == "download" and job.get("remote_output"):
            changes.update(status="downloading")
        elif stage == "join":
            changes.update(status="joining")
        elif stage == "review":
            changes.update(status="review")
        else:
            raise ValueError("缺少恢复此分段任务所需的信息。")
        updated = _transition(job, **changes)
    else:
        if colab_url is not None:
            if job.get("mode") not in ("text", "ref", "frames", "image"):
                raise ValueError("该类型单次任务暂不支持更换算力地址重新生成。")
            migrating = job["status"] in REMOTE_STATES and job.get("sync_error")
            if not migrating and job["status"] not in ("error", "cancelled", "paused"):
                raise ValueError("只能迁移已失败、暂停、中止或断线的任务。")
            url = _target_url({"colab_url": colab_url}, {})
            if migrating and url == job["colab_url"]:
                raise ValueError("原任务可能仍在执行，请明确填写不同的 Colab 算力地址。")
            updated = _transition(
                job,
                status="preparing",
                colab_url=url,
                remote_output=None,
                remote_prompt_id=None,
                error=None,
                finished=None,
                submission_id=None,
                submission_uncertain=None,
                cancel_requested=None,
                cancel_until=None,
                **dict.fromkeys(_SYNC_FIELDS),
                attempt=job.get("attempt", 0) + 1,
            )
        else:
            if job["status"] not in ("error", "paused") or not job.get("remote_output"):
                raise ValueError("只有已生成但下载或拼接失败的任务才能重试。")
            updated = _transition(job, status="downloading", error=None, finished=None, **dict.fromkeys(_SYNC_FIELDS))
    if not updated:
        raise ValueError("任务已更新，请刷新后重试。")
    if updated["status"] != "review":
        _start_transfer(updated)


def save_job_checkpoint(job_id: str, *, note: str = "") -> dict[str, Any]:
    """Persist an explicit task checkpoint snapshot to disk."""
    job = _get_job(job_id)
    summary = checkpoints.save(job, note=note)
    _transition(job, checkpoint_saved_at=summary["saved_at"], checkpoint_note=summary["note"] or None)
    return summary


def pause_job(job_id: str, *, note: str = "") -> dict[str, Any]:
    """Save a checkpoint and pause a job cleanly at a safe boundary for later cross-instance resume."""
    job = _get_job(job_id)
    if job["status"] == "done":
        raise ValueError("已完成的任务无需暂停。")
    summary = checkpoints.save(job, note=note)
    extra = {"checkpoint_saved_at": summary["saved_at"], "checkpoint_note": summary["note"] or None}

    if job.get("segmented") and job["status"] in ("queued", "running", "downloading", "checking_actions", "directing") and not job.get("sync_error"):
        updated = _transition(job, pause_after_segment=True, **extra)
        if not updated:
            raise ValueError("任务状态已变化，请刷新后重试。")
        checkpoints.save(updated, note=note)
        return updated

    if job["status"] in ("paused", "error", "cancelled", "review", "preparing") or (job["status"] in REMOTE_STATES and job.get("sync_error")):
        stage = job.get("retry_stage")
        if job.get("segmented"):
            if job["status"] == "review":
                stage = "review"
            elif not stage:
                stage = "generate"
        updated = _transition(
            job,
            status="paused",
            retry_stage=stage,
            error=None,
            finished=time.time(),
            stop_after_segment=None,
            pause_after_segment=None,
            cancel_requested=None,
            cancel_until=None,
            **dict.fromkeys(_SYNC_FIELDS),
            **extra,
        )
        if not updated:
            raise ValueError("任务状态已变化，请刷新后重试。")
        checkpoints.save(updated, note=note)
        return updated

    raise ValueError("单次任务正在运行中，请先等待完成、中止，或断线后再暂停保存节点。")


def list_job_checkpoints() -> list[dict[str, Any]]:
    return checkpoints.list_all(_read_jobs())


def restore_checkpoint(job_id: str) -> dict[str, Any]:
    """Restore a saved checkpoint back into jobs.json as a paused task if missing."""
    rec = checkpoints.read(job_id)
    if not rec:
        raise ValueError("未找到对应的任务节点备份。")
    with storage_transaction():
        records = load_json(JOBS_PATH, [])
        existing = next((j for j in records if j["id"] == job_id), None)
        if existing:
            return existing
        restored = dict(rec["snapshot"])
        restored["status"] = "paused"
        for field in _SYNC_FIELDS:
            restored.pop(field, None)
        restored.pop("error", None)
        restored["checkpoint_saved_at"] = rec.get("saved_at", time.time())
        if rec.get("note"):
            restored["checkpoint_note"] = rec["note"]
        records.insert(0, restored)
        save_json(JOBS_PATH, records)
        return restored


def recover_jobs_on_worker(colab_url: str, *, mode: str = "locate") -> dict[str, Any]:
    """Batch-locate (zero GPU cost) or batch-migrate interrupted/paused jobs onto a verified Colab URL."""
    if mode not in ("locate", "migrate"):
        raise ValueError("mode 必须为 locate 或 migrate。")
    url = _target_url({"colab_url": colab_url}, {})
    recovered: list[dict[str, Any]] = []
    migrated: list[dict[str, Any]] = []
    needs_migrate: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    candidates = [
        j for j in _read_jobs()
        if not j.get("cancel_requested") and (
            (j["status"] in REMOTE_STATES and j.get("sync_error"))
            or j["status"] == "unconfirmed"
            or j["status"] == "paused"
            or j["status"] == "error"
        )
    ]

    for job in candidates:
        jid = job["id"]
        done_segs = sum(1 for s in (job.get("segments") or []) if isinstance(s, dict) and s.get("file"))
        total_segs = len(job.get("segments") or []) if job.get("segmented") else 1

        # 1. Always try zero-GPU recovery first (queue, history, or Drive output backup).
        can_locate = bool(
            (job["status"] == "unconfirmed" or (job["status"] == "error" and job.get("submission_uncertain")))
            or (job["status"] in ("queued", "running") and job.get("sync_error"))
            or (job["status"] == "error" and job.get("remote_output") and (not job.get("segmented") or job.get("retry_stage") == "download"))
            or (job["status"] == "paused" and (_remote_id(job) or job.get("remote_output")))
        )
        if can_locate:
            try:
                found = locate_job(jid, colab_url=url)
                source = "drive" if (found.get("remote_output") or {}).get("source") == "drive" else "worker"
                recovered.append({"id": jid, "source": source, "status": found["status"], "mode": found.get("mode", "")})
                continue
            except (ComfyError, ValueError):
                pass

        # 2. Check if eligible for checkpoint-based migration/resume.
        migratable = bool(
            job.get("segmented")
            or job.get("mode") in ("text", "ref", "frames", "image")
        )
        if not migratable:
            skipped.append({"id": jid, "reason": "未在远端或 Drive 找到成品，该类型任务需手动处理"})
            continue

        if mode == "locate":
            needs_migrate.append({
                "id": jid,
                "mode": job.get("mode", ""),
                "status": job["status"],
                "segmented": bool(job.get("segmented")),
                "done_segments": done_segs,
                "total_segments": total_segs,
                "next_segment": (job.get("segment_index", 0) + 1) if job.get("segmented") else 1,
                "prompt": " ".join(str(job.get("prompt") or job.get("final_prompt") or "").split())[:50],
            })
            continue

        # mode == "migrate"
        try:
            target_arg = None if (job.get("segmented") and job.get("retry_stage") in ("join", "review")) else url
            retry_job(jid, colab_url=target_arg)
            migrated.append({
                "id": jid,
                "mode": job.get("mode", ""),
                "done_segments": done_segs,
                "total_segments": total_segs,
            })
        except Exception as exc:
            skipped.append({"id": jid, "reason": str(exc)})

    return {
        "colab_url": url,
        "mode": mode,
        "recovered": recovered,
        "migrated": migrated,
        "needs_migrate": needs_migrate,
        "skipped": skipped,
    }


# ------------------------------------------------------------------ Remote reconciliation


def _queue_rows(queue: dict[str, Any], key: str) -> dict:
    return {row[1]: row for row in queue.get(key) or []
            if isinstance(row, (list, tuple)) and len(row) > 1 and isinstance(row[1], str)}


def _queue_snapshot(url: str) -> tuple[dict, dict]:
    if not url:
        raise ValueError("任务缺少原 Colab 地址，无法同步。")
    queue = COMFY.get_queue(url)
    if not isinstance(queue, dict) or not all(isinstance(queue.get(k), list) for k in ("queue_running", "queue_pending")):
        raise WorkerReadError("任务队列", "无法识别远端队列状态，请检查 ComfyUI。")
    return _queue_rows(queue, "queue_running"), _queue_rows(queue, "queue_pending")


def _sync_failed(job: dict[str, Any], reason: str | Exception) -> None:
    now = time.time()
    failures = job.get("sync_failures", 0) + 1
    message = str(reason)[:300] or "连接超时，请检查 Colab 算力地址。"
    # Only a known transient read can enter the grace period. Never downgrade
    # a lost submission receipt, a pending cancellation or an existing alert.
    delayed = (isinstance(reason, WorkerReadError) and reason.transient and failures < 3
               and job["status"] in ("queued", "running") and not job.get("cancel_requested")
               and not job.get("sync_error"))
    delay = (4, 8, 16, 32, 60)[min(failures - 1, 4)]
    if isinstance(reason, WorkerReadError) and reason.status == 429:
        delay = 60
    _transition(job, sync_error=None if delayed else message, sync_notice=message if delayed else None,
                sync_since=job.get("sync_since", now), sync_failures=failures, retry_after=now + delay)


def follow_worker(previous: list[str], url: str) -> None:
    """Repoint only a verified session's live records. Never replay a submission."""
    with storage_transaction():
        records = load_json(JOBS_PATH, [])
        changed = False
        for job in records:
            if job.get("colab_url") not in previous or job["id"] in _TRANSFERRING:
                continue
            if job["status"] not in REMOTE_STATES + ("review", "paused"):
                continue
            job["colab_url"] = url
            job.pop("retry_after", None)
            changed = True
        if changed:
            save_json(JOBS_PATH, records)


def wake_reconnected(url: str) -> None:
    """Allow the next normal poll to check this verified endpoint. Do not move or replay jobs."""
    with storage_transaction():
        records = load_json(JOBS_PATH, [])
        changed = False
        for job in records:
            if (job["status"] in REMOTE_STATES and job.get("colab_url") == url
                    and job.get("retry_after", 0) > time.time()):
                job.pop("retry_after")
                changed = True
        if changed:
            save_json(JOBS_PATH, records)


def _reconcile(job: dict[str, Any], running: dict, pending: dict) -> None:
    """History wins if the job finished while the user was cancelling it."""
    job_id = _remote_id(job)
    clear = dict.fromkeys(_SYNC_FIELDS | {"submission_uncertain", "submission_id"})
    if job_id in running or job_id in pending:
        verify_prompt_row(running.get(job_id) or pending.get(job_id), job_id, job.get("request_marker"))
        status = "running" if job_id in running else "queued"
        if job.get("cancel_requested") and (job["status"] != status or time.time() >= job.get("cancel_until", 0)):
            # A pending job can start before the server processes its removal.
            # Re-enable cancellation if the server still shows it after 30 s.
            clear.update(cancel_requested=None, cancel_until=None)
        if status != job["status"] or any(k in job for k in clear):
            _transition(job, status=status, **clear)
        return

    entry = COMFY.get_history(job["colab_url"], job_id)
    if not entry and not job.get("cancel_requested"):
        _sync_failed(job, "远端队列和历史记录均未找到此任务，请确认原 Colab 运行时仍在线。")
        return
    verify_prompt_row((entry or {}).get("prompt"), job_id, job.get("request_marker"))
    status = (entry or {}).get("status") or {}
    clear.update(cancel_requested=None, cancel_until=None)
    clear.update(projects.usage(job, status))
    finished = dict(clear, finished=time.time())
    if not entry or any(msg[0] == "execution_interrupted" for msg in status.get("messages") or [] if msg):
        _transition(job, status="cancelled", **finished)
        return
    if status.get("status_str") == "error":
        _transition(job, status="error", error=execution_error(entry), **finished)
        return

    try:
        fields = _output_fields(job, entry)
    except ValueError as exc:
        _transition(job, status="error", error=str(exc), **finished)
        return
    if job.get("segmented") and job.get("cancel_requested"):
        clear["stop_after_segment"] = True
    transfer = _transition(job, status="downloading", **fields, **clear)
    if transfer:
        _start_transfer(transfer)


def _reconcile_cloud_series(job: dict[str, Any]) -> None:
    remote = COMFY.get_cloud_series(job["colab_url"], job["id"])
    clear = dict.fromkeys(_SYNC_FIELDS)
    parts = [dict(s) for s in job["segments"]]
    for rseg in remote.get("segments") or []:
        ri = rseg.get("index")
        if isinstance(ri, int) and 0 <= ri < len(parts):
            if rseg.get("prompt_id"):
                parts[ri]["prompt_id"] = rseg["prompt_id"]
            if rseg.get("remote_output"):
                parts[ri]["remote_output"] = rseg["remote_output"]
    rstatus = remote.get("status")
    idx = max(0, min(int(remote.get("current_index") or 0), len(parts) - 1))
    if rstatus in ("queued", "running"):
        if (rstatus != job["status"] or idx != job.get("segment_index")
                or parts != job["segments"] or any(k in job for k in clear)):
            _transition(job, status=rstatus, segment_index=idx, segments=parts, **clear)
        return
    clear.update(cancel_requested=None, cancel_until=None)
    finished = dict(clear, segments=parts, segment_index=idx, finished=time.time())
    if rstatus == "cancelled":
        _transition(job, status="cancelled", **finished)
        return
    if rstatus == "error":
        _transition(job, status="error", error=remote.get("error") or "云端分段任务执行失败。", **finished)
        return
    if rstatus == "done" and isinstance(remote.get("final_output"), dict):
        transfer = _transition(
            job, status="downloading", segments=parts, segment_index=len(parts) - 1,
            remote_output=remote["final_output"], atomic_output=True, **clear,
        )
        if transfer:
            _start_transfer(transfer)
        return
    _sync_failed(job, "云端分段任务返回了未知状态。")


def _sync_endpoint(url: str, jobs: list[dict[str, Any]]) -> None:
    try:
        cloud_jobs = [j for j in jobs if j.get("cloud_autonomous")]
        regular_jobs = [j for j in jobs if not j.get("cloud_autonomous")]
        for job in cloud_jobs:
            try:
                _reconcile_cloud_series(job)
            except Exception as exc:
                _sync_failed(job, exc)
        if not regular_jobs:
            return
        try:
            running, pending = _queue_snapshot(url)
        except Exception as exc:
            for job in regular_jobs:
                _sync_failed(job, exc)
            return
        for job in regular_jobs:
            try:
                _reconcile(job, running, pending)
            except Exception as exc:
                _sync_failed(job, exc)
    finally:
        with STORAGE_LOCK:
            _SYNCING.discard(url)


def refresh_jobs(job_id: str | None = None, *, background: bool = False) -> list[dict[str, Any]]:
    """One poll per endpoint. The server polls independently, the CLI waits for its job only."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for job in _jobs_to_sync():
        if job_id is not None and job["id"] != job_id:
            continue
        if job["status"] in LOCAL_STATES:
            _start_transfer(job)
        elif job["status"] in REMOTE_STATES and job.get("retry_after", 0) <= time.time():
            groups.setdefault(job.get("colab_url", ""), []).append(job)

    for url, group in groups.items():
        with STORAGE_LOCK:
            if url in _SYNCING:
                continue
            _SYNCING.add(url)
        if background:
            try:
                threading.Thread(target=_sync_endpoint, args=(url, group), daemon=True).start()
            except Exception:
                with STORAGE_LOCK:
                    _SYNCING.discard(url)
                raise
        else:
            _sync_endpoint(url, group)
    return [] if background else list_jobs()


def cancel_job(job_id: str) -> None:
    job = _get_job(job_id)
    if job["status"] == "checking_actions":
        if not _transition(job, status="cancelled", finished=time.time(), retry_stage="review",
                           action_check_started=None, review_revision=job.get("review_revision", 0) + 1,
                           review_reason="action_review", review_message="已停止自动检查。已发出的 AI 请求可能计费。"):
            raise ValueError("任务已进入下一阶段，请刷新后再试。")
        return
    if job["status"] == "directing":
        if not _transition(job, status="cancelled", finished=time.time(), retry_stage="review",
                           director_started=None, review_revision=job.get("review_revision", 0) + 1,
                           review_reason="director_error", review_message="已停止后续生成。已发出的 AI 请求可能计费。"):
            raise ValueError("任务已进入下一阶段，请刷新后再试。")
        return
    if job["status"] == "review":
        if not _transition(job, status="cancelled", finished=time.time(), retry_stage="review",
                           review_revision=job.get("review_revision", 0) + 1):
            raise ValueError("任务已进入下一阶段，请刷新后再试。")
        return
    if job["status"] == "preparing" and job.get("segmented"):
        if not _transition(job, status="cancelled", finished=time.time()):
            raise ValueError("任务已进入下一阶段，请刷新后再试。")
        return
    if job["status"] not in ("queued", "running") or not job.get("colab_url"):
        raise ValueError("只能中止原 Colab 队列中正在等待或执行的任务。")
    if job.get("cancel_requested"):
        return

    if job.get("cloud_autonomous"):
        COMFY.cancel_cloud_series(job["colab_url"], job["id"])
        _transition(job, cancel_requested=True, cancel_until=time.time() + 30)
        return

    if job.get("segmented"):
        # Persist the stop before a concurrent poll can see a completed segment
        # and launch the next GPU workflow during the cancellation request.
        stopping = _transition(job, after_cancel=True, stop_after_segment=True)
        if not stopping:
            raise ValueError("任务已进入下一阶段，请刷新后再试。")
        job = stopping
    url = job["colab_url"]
    job_id = _remote_id(job)
    running, pending = _queue_snapshot(url)
    verify_prompt_row(running.get(job_id) or pending.get(job_id), job_id, job.get("request_marker"))
    if job_id in pending:
        action = "queued"
        COMFY.delete_queued(url, job_id)
    elif job_id in running:
        action = "running"
        COMFY.interrupt(url, job_id)
    else:
        raise ValueError("原队列中未找到此任务，可能已经完成。请刷新后查看。")

    # HTTP success only acknowledges the request. Confirm against queue and history.
    requested = _transition(job, after_cancel=True, status=action, cancel_requested=True, cancel_until=time.time() + 30,
                            **dict.fromkeys(_SYNC_FIELDS))
    if not requested:
        return
    try:
        running, pending = _queue_snapshot(url)
        _reconcile(requested, running, pending)
    except Exception as exc:
        _sync_failed(requested, f"中止请求已发送，等待远端确认：{exc}")
        return
    if action == "queued" and job_id in running:
        raise ValueError("任务已经开始执行，请重新确认是否中止。")


def delete_job(job_id: str, *, forget: bool = False) -> None:
    with storage_transaction():
        jobs = load_json(JOBS_PATH, [])
        target = next((j for j in jobs if j["id"] == job_id), None)
        if not target:
            return
        if forget:
            if target["status"] not in REMOTE_STATES or not target.get("sync_error"):
                raise ValueError("仅无法同步的远端任务可以移除本地记录。")
        elif target["status"] in ACTIVE_STATES:
            raise ValueError("任务仍在进行中，请先中止任务或等待完成。")
        if target.get("local_file") and target.get("mode") not in ("image", "training"):
            enhance.check_delete(jobs, "source_job_id", job_id)
        remaining = [j for j in jobs if j["id"] != job_id]
        # Another cut may still use any of these segments or alternate takes.
        files = sequence.output_files(target)
        for other in remaining:
            files.difference_update(sequence.output_files(other))
        save_json(JOBS_PATH, remaining)
        post_drafts.remove(job_id)
    transfers.discard(TMP_DIR, job_id)
    _discard_audio_cache(job_id)
    if not forget:
        for filename in files:
            (OUTPUTS_DIR / filename).unlink(missing_ok=True)


def _existing_image_asset(job_id: str, label: str, src: Path) -> dict[str, Any] | None:
    with storage_transaction():
        assets = load_json(ASSETS_PATH, [])
        legacy = []
        for asset in assets:
            source = asset.get("source_job_id")
            if source != job_id and (source is not None or asset.get("name") != label):
                continue
            path = _library_image_path(asset)
            if path is None:
                continue
            if source == job_id:
                return asset
            legacy.append((asset, path))

        # Old names contain only six characters of the ID. Prefer an explicit
        # source match above, then verify the bytes before linking a legacy copy.
        for asset, path in legacy:
            if path.stat().st_size == src.stat().st_size and path.read_bytes() == src.read_bytes():
                asset["source_job_id"] = job_id
                save_json(ASSETS_PATH, assets)
                return asset
    return None


SD_RECIPE_FIELDS = (
    "engine", "checkpoint", "lora_name", "lora_strength", "style_lora_name", "style_lora_strength",
    "sampler", "scheduler", "steps",
    "cfg", "denoise", "task", "aspect", "seed", "negative_prompt", "final_prompt", "prompt",
    "width", "height", "view_caption",
)


def save_output_to_library(job_id: str, *, character: bool = False) -> dict[str, Any]:
    target = _get_job(job_id)
    if target.get("mode") == "training":
        raise ValueError("人物 LoRA 是权重文件，请在生图面板使用。")
    is_image = target.get("mode") == "image"
    if character and (not is_image or target.get("status") != "done"):
        raise ValueError("仅已完成的图片任务可用作人物参考。")
    if not target.get("local_file"):
        raise ValueError("该任务还没有已下载的本地成品。")
    src = OUTPUTS_DIR / target["local_file"]
    if src.name != target["local_file"] or src.is_symlink() or not src.is_file():
        raise ValueError("本地成品文件不存在。")
    short_id = re.sub(r"[^A-Za-z0-9_-]", "_", job_id.removeprefix("series_")[:6])
    family = target["engine"] if target.get("engine") in sd.SD_ENGINES else "h3"
    label = f"{family}_{target.get('task', 'out').lower()}_{short_id}{src.suffix}"
    if not is_image:
        return add_asset_file(src, filename=label)
    if detect_kind(src.name) != "image":
        raise ValueError("该任务的本地成品不是图片。")

    recipe = None
    checkpoint = target.get("checkpoint")
    if family in sd.SD_ENGINES and isinstance(checkpoint, str) and checkpoint.strip():
        # Persist only reproducible settings. Tray entries can contain arbitrary client metadata.
        recipe = {key: target[key] for key in SD_RECIPE_FIELDS if isinstance(target.get(key), (str, int, float))}
        if isinstance(target.get("tray"), list):
            recipe["tray"] = [
                {"id": ref["id"]} if isinstance(ref, dict) else ref for ref in target["tray"]
                if isinstance(ref, str) or (isinstance(ref, dict) and isinstance(ref.get("id"), str))
            ]

    # Serialize Web and CLI imports of one job without holding the global storage
    # transaction during thumbnail creation. Never use a remote ID as a path.
    lock_id = uuid.uuid5(uuid.NAMESPACE_URL, job_id).hex
    with file_lock(TMP_DIR / f".import-{lock_id}.lock"):
        existing = _existing_image_asset(job_id, label, src)
        if existing and recipe and "sd_recipe" not in existing:
            # A previous import may predate recipes. Keep concurrent profile edits intact.
            existing_id = existing["id"]
            with storage_transaction():
                assets = load_json(ASSETS_PATH, [])
                existing = next((a for a in assets if a["id"] == existing_id), None)
                if existing:
                    existing["sd_recipe"] = recipe
                    save_json(ASSETS_PATH, assets)
        if existing:
            return existing
        return add_asset_file(src, filename=label, source_job_id=job_id, sd_recipe=recipe)
