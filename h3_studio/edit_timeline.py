"""Turn finished series into editable ranges and check the user's selected seams."""
from __future__ import annotations

from . import continuity, editing, jobs


def storyboard(req: dict) -> dict:
    """Use cuts on the assembled file, never padded worker outputs or old takes."""
    if not isinstance(req, dict) or set(req) != {"id"}:
        raise ValueError("请选择一条已完成的分段视频。")
    ref = {"source": "job", "id": req["id"]}
    clip = editing.prepare(ref)
    job = jobs._get_job(req["id"])
    parts, extension = job.get("segments"), job.get("extend")
    if not job.get("segmented") or not isinstance(parts, list) or not parts:
        raise ValueError("这条成片没有可用的分镜记录。")
    shots = ([extension] if extension else []) + parts
    if len(shots) > 16:
        raise ValueError("分镜数量超过 16 段，请将整条视频加入剪辑后手动分割。")
    end, clips = 0, []
    for part in shots:
        frames = part.get("frames") if isinstance(part, dict) else None
        if type(frames) is not int or frames <= 0:
            raise ValueError("分镜缺少有效的帧数，请将整条视频加入剪辑后手动分割。")
        start, end = end, end + frames
        clips.append(dict(ref, stamp=clip["stamp"], start=start, end=end, muted=False))
    if end != clip["frames"]:
        raise ValueError("分镜记录与本地成片时长不一致，请核对原片后再剪辑。")
    return {"clip": clip, "recipe": dict(title="分镜剪辑", canvas="original", fit="contain",
                                        subtitles=True, clips=clips)}


def scan(req: dict) -> list[dict]:
    """Report the actual boundaries in this cut. Never mutate the supplied ranges."""
    if not isinstance(req, dict) or set(req) != {"clips"}:
        raise ValueError("请只提供待检查的片段。")
    clips, _ = editing._timeline(req["clips"])
    if len(clips) < 2:
        raise ValueError("至少添加两段视频才可检查接缝。")
    result = []
    for index, (a, b) in enumerate(zip(clips, clips[1:]), 1):
        limit = min(a["end"] - a["start"], b["end"] - b["start"])
        frames = continuity.boundary_overlap(a["path"], a["end"], b["path"], b["start"], limit)
        result.append({"right": index, "frames": frames, "can_trim": bool(
            frames and 0 < frames <= limit and frames < b["end"] - b["start"])})
    return result
