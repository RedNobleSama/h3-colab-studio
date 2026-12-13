"""Local video timeline. Only library and finished job IDs can be used as sources."""
from __future__ import annotations

import hashlib
import math
import re
import subprocess
import time
import uuid
from collections.abc import Callable
from urllib.parse import quote

from . import config, edit_captions, edit_render, jobs, media, portable_videos, postprocess, projects

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_CLIP = {"source", "id", "start", "end", "muted", "stamp"}
_OPTIONS = {"clips", "title", "canvas", "fit", "subtitles", "project_id"}


def _reference(ref: dict) -> tuple[str, str]:
    if (not isinstance(ref, dict) or ref.get("source") not in ("asset", "job")
            or not isinstance(ref.get("id"), str) or not _ID.fullmatch(ref["id"])):
        raise ValueError("请从素材库或任务与成品中选择视频。")
    return ref["source"], ref["id"]


def _describe(source: str, record: dict) -> dict:
    if source == "asset":
        if record.get("kind") != "video":
            raise ValueError("请选择视频素材。")
        path = media.managed_file(config.LIBRARY_DIR, record.get("file"), config.VIDEO_EXT)
        title, folder, post = record.get("name") or "视频素材", "library", {}
    else:
        if record.get("status") != "done" or record.get("mode") in ("image", "training"):
            raise ValueError("仅支持已完成且下载到本机的视频。")
        path = media.managed_file(config.OUTPUTS_DIR, record.get("local_file"), config.VIDEO_EXT)
        title = record.get("edit_title") or record.get("restored_title") or portable_videos._title(record)
        folder, post = "outputs", record.get("postprocess") or {}
    if not isinstance(post, dict) or not isinstance(post.get("srt", ""), str):
        raise ValueError("原片的后期记录无效。")
    meta = path.stat()
    if not meta.st_size:
        raise ValueError("视频文件为空。")
    srt, burn = post.get("srt", ""), bool(post.get("burn"))
    # Also detect a replaced file with the same name, or changed exported subtitles.
    identity = (source, record["id"], path.name, meta.st_dev, meta.st_ino, meta.st_size,
                meta.st_mtime_ns, meta.st_ctime_ns, srt, burn)
    stamp = hashlib.sha256(repr(identity).encode()).hexdigest()
    return dict(source=source, id=record["id"], title=title, project_id=record.get("project_id"),
                project_name=record.get("project_name"), url=f"/media/{folder}/{quote(path.name, safe='')}?v={stamp[:16]}",
                has_subtitles=bool(srt), burn=burn, stamp=stamp, path=path, srt=srt)


def _public(clip: dict) -> dict:
    return {k: v for k, v in clip.items() if k not in ("path", "srt")}


def sources() -> list[dict]:
    """List local choices without starting a decoder or contacting a worker."""
    result = []
    for source, records in (("job", jobs._read_jobs()), ("asset", jobs.list_assets())):
        for record in records:
            if not isinstance(record, dict):
                continue
            try:
                _reference({"source": source, "id": record.get("id")})
                result.append(_public(_describe(source, record)))
            except (ValueError, OSError):
                continue
    return result


def _resolve(source: str, item_id: str) -> dict:
    record = jobs.get_asset(item_id) if source == "asset" else jobs._get_job(item_id)
    try:
        return _describe(source, record)
    except OSError as exc:
        raise ValueError("读取视频失败，请检查本机文件。") from exc


def _probe(source: str, item_id: str) -> dict:
    return _probe_clip(_resolve(source, item_id))


def _probe_clip(clip: dict) -> dict:
    """Use the same timeline for published sources and staged project restores."""
    try:
        info = media.probe_media(clip["path"], "video", timing=True, local_only=True)
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        raise ValueError("无法读取视频，请检查本机的 FFprobe 和视频文件。") from exc
    w, h, duration = info["width"], info["height"], info["duration"]
    if (not w or not h or not duration or not math.isfinite(duration) or duration <= 0
            or info.get("rotation", 0) not in (0, 90, 180, 270)):
        raise ValueError("视频尺寸、旋转角度或时长无效。")
    if info.get("rotation") in (90, 270):
        w, h = h, w
    return dict(clip, width=w, height=h, duration=duration, frames=max(1, round(duration * config.FPS)),
                has_audio=bool(info["has_audio"]))


def prepare(req: dict) -> dict:
    key = _reference(req)
    if set(req) != {"source", "id"}:
        raise ValueError("只需提供视频来源和编号。")
    return _public(_probe(*key))


def _timeline(items: list, *, probe: bool = True, progress: Callable[[int], None] | None = None) -> tuple[list[dict], int]:
    if not isinstance(items, list) or not 1 <= len(items) <= 16:
        raise ValueError("请添加 1–16 段视频。")
    cache, clips, frames = {}, [], 0
    for i, item in enumerate(items, 1):
        try:
            key = _reference(item)
            if (set(item) != _CLIP or type(item["muted"]) is not bool
                    or any(type(item[k]) is not int for k in ("start", "end"))):
                raise ValueError("请检查选段起止帧和静音设置。")
            if key not in cache:
                if progress:
                    progress(1)
                cache[key] = _probe(*key) if probe else _resolve(*key)
            clip = cache[key]
            if clip["stamp"] != item["stamp"]:
                raise ValueError("源视频已变化，请在剪辑窗口核对并重新关联。")
            if not 0 <= item["start"] < item["end"] < 2**53 or (probe and item["end"] > clip["frames"]):
                raise ValueError("选段超出原片或不足一帧。")
            frames += item["end"] - item["start"]
            clips.append(dict(clip, **item))
        except ValueError as exc:
            raise ValueError(f"第 {i} 段：{exc}") from exc
    if frames > 600 * config.FPS:
        raise ValueError("剪辑总时长不能超过 10 分钟。")
    return clips, frames


def _settings(req: dict) -> dict:
    if not isinstance(req, dict) or set(req) - _OPTIONS:
        raise ValueError("剪辑参数无效。")
    title = req.get("title", "")
    if not isinstance(title, str) or len(title.strip()) > 80 or not title.strip().isprintable():
        raise ValueError("请输入 80 字以内的单行标题。")
    title = title.strip() or "本地剪辑"
    canvas, fit = req.get("canvas", "original"), req.get("fit", "contain")
    subtitles = req.get("subtitles", True)
    if (not isinstance(canvas, str) or canvas not in postprocess.CANVASES
            or fit not in ("contain", "cover") or type(subtitles) is not bool):
        raise ValueError("请检查画幅、画面适配和字幕设置。")
    if "project_id" in req and not isinstance(req["project_id"], str):
        raise ValueError("项目 ID 无效。")
    projects.job_fields(req)
    return dict(title=title, canvas=canvas, fit=fit, subtitles=subtitles, clips=req.get("clips"))


def validate_request(req: dict) -> dict:
    """Check a queued request without waiting for any decoders."""
    recipe = _settings(req)
    _timeline(recipe["clips"], probe=False)
    if req.get("project_id"):
        recipe["project_id"] = req["project_id"]
    return recipe


def export_video(req: dict, *, output_id: str | None = None, progress: Callable[[int], None] | None = None) -> dict:
    recipe = _settings(req)
    clips, frames = _timeline(recipe["clips"], progress=progress)
    width, height = postprocess.CANVASES[recipe["canvas"]] or tuple(
        clips[0][k] + clips[0][k] % 2 for k in ("width", "height"))
    if width * height > 4096 * 2160 or max(width, height) > 4096:
        raise ValueError("首段尺寸过大，请选择固定输出画幅。")
    srt = edit_captions.splice(clips) if recipe["subtitles"] else ""
    output_id = output_id or f"edit_{uuid.uuid4().hex}"
    if not re.fullmatch(r"edit_[0-9a-f]{32}", output_id):
        raise ValueError("剪辑成片编号无效。")
    dest = config.OUTPUTS_DIR / f"{output_id}.mp4"
    started = time.time()
    # render publishes a verified, exclusive file. No storage lock during encoding.
    kwargs = {"progress": progress} if progress else {}
    edit_render.render(clips, dest, width, height, recipe["fit"], **kwargs)
    try:
        for key, stamp in {_reference(c): c["stamp"] for c in clips}.items():
            if _resolve(*key)["stamp"] != stamp:
                raise ValueError("导出期间源视频已变化，请在剪辑窗口核对并重新关联。")
        if progress:
            progress(99)  # Commit point: cancellation can no longer be accepted after this callback.
        job = dict(id=output_id, task="本地剪辑", engine="ffmpeg", mode="edit", status="done",
                   created=started, finished=time.time(), local_file=dest.name, width=width, height=height,
                   seconds=round(frames / config.FPS, 3), edit_title=recipe["title"], edit_recipe=recipe,
                   postprocess=dict(srt=srt, burn=any(c["burn"] for c in clips)), **projects.job_fields(req))
        jobs._record_job(job)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    return job
