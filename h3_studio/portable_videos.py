"""Selected local video outputs, editable captions and source-scoped post drafts."""
from __future__ import annotations

import math
import re
import subprocess
import time
from pathlib import Path

from . import config, jobs, media, portable_assets, post_drafts, postprocess

_LABELS = {"ref": "参考视频", "text": "文字视频", "frames": "首尾帧", "enhance": "视频增强",
           "post": "本地后期", "edit": "本地剪辑", "restored": "导入视频"}
_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_AUDIO_KEYS = ("music_id", "voice_id")
_FIELDS = {"title", "ext", "srt", "burn", "draft"}


def _title(job: dict) -> str:
    # Neither prompts nor source filenames are safe default labels for a shared ZIP.
    parts = [_LABELS.get(job.get("mode"), "本地视频")]
    width, height = job.get("width"), job.get("height")
    if all(type(n) is int and 0 < n <= 99999 for n in (width, height)):
        parts.append(f"{width}×{height}")
    seconds = job.get("seconds")
    if not job.get("extend") and type(seconds) in (float, int) and 0 < seconds < 1_000_000:
        parts.append(f"{seconds:g} 秒")
    stamp = job.get("finished") or job.get("created")
    if type(stamp) in (float, int) and 0 < stamp < 2**32:
        parts.append(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp)))
    return " · ".join(parts)


def _available(project_id: str | None):
    if project_id is None:
        return
    if not isinstance(project_id, str) or not _JOB_ID.fullmatch(project_id):
        raise ValueError("项目 ID 无效。")
    for job in jobs._read_jobs():
        if (job.get("project_id") != project_id or job.get("status") != "done"
                or job.get("mode") in ("image", "training")
                or not isinstance(job.get("id"), str) or not _JOB_ID.fullmatch(job["id"])):
            continue
        try:
            path = media.managed_file(config.OUTPUTS_DIR, job.get("local_file"), config.VIDEO_EXT)
            size = path.stat().st_size
        except (OSError, ValueError):
            continue
        if size:
            yield job, path, size


def choices(project_id: str | None) -> list[dict]:
    """Show only this project's available outputs. No remote calls or video decoding."""
    result = []
    for job, _, size in _available(project_id):
        try:
            has_draft = post_drafts.read(job["id"])["draft"] is not None
        except (ValueError, OSError):
            # Leave the video selectable without its damaged sidecar.
            has_draft = True
        post = job.get("postprocess")
        result.append(dict(id=job["id"], title=_title(job), size=size, has_draft=has_draft,
                           has_subtitles=isinstance(post, dict) and bool(post.get("srt"))))
    return result


def snapshot(project_id: str | None, ids: list[str], *, include_drafts: bool = True) -> tuple[list[dict], list[Path]]:
    """Export only explicitly selected local files, preserving the user's order."""
    if (type(include_drafts) is not bool or not isinstance(ids, list)
            or any(not isinstance(i, str) or not _JOB_ID.fullmatch(i) for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("请选择有效且不重复的视频和后期草稿。")
    if not ids:
        return [], []
    available = {job["id"]: (job, path) for job, path, _ in _available(project_id)}
    items, paths = [], []
    for jid in ids:
        if jid not in available:
            raise ValueError("所选视频不属于当前项目、尚未完成或本机文件已移除，请重新选择。")
        job, path = available[jid]
        items.append(describe(job, path, include_drafts=include_drafts))
        paths.append(path)
    validate(items)
    return items, paths


def describe(job: dict, path: Path, *, include_drafts: bool = False) -> dict:
    """An implicit edit source carries the visible video and its exported subtitles only."""
    post = job.get("postprocess") or {}
    if not isinstance(post, dict):
        raise ValueError("视频的后期记录无效，请检查源文件。")
    try:
        draft = post_drafts.read(job["id"])["draft"] if include_drafts else None
    except (OSError, ValueError) as exc:
        raise ValueError("无法读取后期草稿，请检查备份或取消包含后期草稿。") from exc
    return dict(title=_title(job), ext=path.suffix.lower(), srt=post.get("srt", ""),
                burn=post.get("burn", False), draft=draft)


def validate(items: list[dict]) -> list[str]:
    """Validate the portable schema and collect audio references from editable drafts only."""
    if not isinstance(items, list):
        raise ValueError("项目包的视频列表无效。")
    audio = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != _FIELDS:
            raise ValueError("项目包的视频字段无效。")
        title, ext = item["title"], item["ext"]
        if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 100 or title != title.strip()
                or not title.isprintable() or any(char in title for char in "/\\<>")
                or not isinstance(ext, str) or ext not in config.VIDEO_EXT
                or type(item["burn"]) is not bool or not isinstance(item["srt"], str)):
            raise ValueError("项目包的视频标题、类型或字幕设置无效。")
        if item["srt"]:
            # Check syntax now. The real video duration is established during staging.
            postprocess.normalize_srt(item["srt"], 1000 * 3600)
            item["srt"].encode("utf-8")
        if item["draft"] is not None:
            draft = postprocess._settings(item["draft"], draft=True)
            draft["srt"].encode("utf-8")
            for key in _AUDIO_KEYS:
                if draft[key]:
                    audio[portable_assets.asset_id(draft[key])] = None
    return list(audio)


def check_video(item: dict, path: Path) -> tuple[dict, str]:
    """Decode on actual export and import, never while the user changes selections."""
    if path.parent != config.OUTPUTS_DIR or path.suffix.lower() != item["ext"]:
        raise ValueError("项目视频的文件名或扩展名无效。")
    path = media.managed_file(config.OUTPUTS_DIR, path.name, config.VIDEO_EXT)
    try:
        info = media.probe_media(path, "video", local_only=True)
        duration = info["duration"]
        if not info["width"] or not info["height"] or not duration or not math.isfinite(duration) or duration <= 0:
            raise ValueError("无法识别画面或时长。")
        media.validate_video_output(path, round(duration * config.FPS))
    except (subprocess.SubprocessError, ValueError) as exc:
        raise ValueError(f"「{item['title']}」视频缺失画面、时长无效或解码失败，请检查原文件。") from exc
    captions = postprocess.output_srt(item["srt"], duration) if item["srt"] else ""
    return info, captions


def stage(item: dict, path: Path, mapping: dict) -> tuple[dict, dict | None]:
    """Check a new managed video and return its local records without publishing anything."""
    required = validate([item])
    if not re.fullmatch(r"restored_[a-f0-9]{32}", path.stem):
        raise ValueError("还原视频的文件名无效。")
    if not isinstance(mapping, dict) or any(aid not in mapping for aid in required):
        raise ValueError("后期草稿缺少对应的配乐或配音素材。")
    draft = item["draft"]
    if draft is not None:
        draft = draft.copy()
        for key in _AUDIO_KEYS:
            if draft[key]:
                draft[key] = portable_assets.asset_id(mapping[draft[key]])
    info, captions = check_video(item, path)
    stamp = time.time()
    job = dict(id=path.stem, task="导入视频", mode="restored", engine="local", status="done",
               restored_title=item["title"], created=stamp, finished=stamp, local_file=path.name,
               width=info["width"], height=info["height"], seconds=round(info["duration"], 3))
    if item["srt"] or item["burn"]:
        job["postprocess"] = {"srt": captions, "burn": item["burn"]}
    return job, draft
