"""Plan frame-accurate clips locally and rewrite a continuous story in one LLM call."""
from __future__ import annotations

import json
import math
import re
import time
from typing import Any

from . import rewriter
from .config import FPS, MAX_VIDEO_SECONDS


def plan_frames(seconds: float) -> list[int]:
    """Allocate exact output frames. The extra second leaves room for motion context."""
    if not 15 < seconds <= MAX_VIDEO_SECONDS:
        raise ValueError(f"分段生成时长须大于 15 秒且不超过 {MAX_VIDEO_SECONDS:g} 秒。")
    total = round(seconds * FPS)
    count = math.ceil(total / (14 * FPS))
    base, extra = divmod(total, count)
    return [base + 1] * extra + [base] * (count - extra)


_SYSTEM = """Write a continuous MiniMax H3 video storyboard. Return only a JSON object with one key "segments".
Its value is an array in the supplied schedule order. Each entry is an object containing exactly the
section_keys for that clip. Give every key a nonempty English prose string. Omit headings inside strings,
metadata and markdown. Use "N/A" for absent music. Aim for 120–190 words per clip.

Distribute the requested story and dialogue across the whole timeline. Only the final clip ends the story.
Make each prompt self-contained, restating character traits, clothing, setting, lighting and visual style.
Start each continuation in the exact pose, camera motion, action, ambience, voice and musical phrase
where the preceding clip ends. Advance the scene without repeating previous actions or lines. Keep each
spoken line verbatim in the original language inside <d>[Language] ...</d>, with its speaker identified.
Use local shot times from 0 to the scheduled seconds within each clip. Put the timed shots, camera,
movement and sound cues in integrated_multimodal_description for T2VA or detailed_description for Ref2VA.

For Ref2VA, keep <Subject N> identities stable in subject_definitions. State what each subject and
reference preserves in retention_analysis. Use only the supplied <Picture N>, <Video N> and <Audio N>
labels, preserving their exact numbering and roles. Video frames are sparse samples in source time.
Audio files are referenced by label only. Never guess their contents. A continuation frame always
represents the immediately preceding clip's final frame. The renderer adds the frame alignment instruction.
"""


def validate_references(prompt: str, index: int, refs: dict[str, int], *, continuing: bool) -> None:
    """Validate any edited or generated labels against the actual workflow inputs."""
    if rewriter.MENTION_RE.search(prompt):
        raise ValueError(f"第 {index} 段含有 @ 素材标签，请改用 <Picture 1>、<Video 1> 或 <Audio 1> 等引用。")
    for label, number in re.findall(r"<(Picture|Video|Audio)\s+(\d+)>", prompt):
        limit = refs[label] + int(label == "Picture" and continuing)
        if not 1 <= int(number) <= limit:
            raise ValueError(f"第 {index} 段引用了不存在的素材 <{label} {number}>，请检查分镜和素材顺序。")


def _parse_segments(raw: str, schedule: list[dict[str, Any]], refs: dict[str, int]) -> list[dict[str, Any]]:
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw.strip(), re.I | re.S)
    try:
        result = json.loads(fenced.group(1) if fenced else raw)
    except json.JSONDecodeError as exc:
        raise ValueError("AI 分镜返回的 JSON 不完整或格式错误，请重试或提高模型输出长度。") from exc
    if not isinstance(result, dict) or set(result) != {"segments"} or not isinstance(result["segments"], list):
        raise ValueError("AI 分镜必须返回包含 segments 数组的 JSON 对象。")
    items = result["segments"]
    if len(items) != len(schedule):
        raise ValueError(f"AI 分镜需要 {len(schedule)} 段，实际收到 {len(items)} 段，请重新改写。")

    segments = []
    for index, (item, spec) in enumerate(zip(items, schedule), 1):
        keys = spec["section_keys"]
        if not isinstance(item, dict) or set(item) != set(keys):
            raise ValueError(f"AI 分镜第 {index} 段不符合 {spec['task']} 要求的章节格式，请重新改写。")
        for key in keys:
            if not isinstance(item[key], str) or not item[key].strip():
                raise ValueError(f"AI 分镜第 {index} 段的 {key} 必须是非空文本。")
        prompt = "\n\n".join(f"{key}:\n{item[key].strip()}" for key in keys)
        validate_references(prompt, index, refs, continuing=spec["continuation_frame"] is not None)
        segments.append({"prompt": prompt, "seconds": spec["frames"] / FPS})
    return segments


def rewrite_storyboard(
    cfg: dict[str, Any],
    tagged_text: str,
    chosen: dict[str, list[dict[str, Any]]],
    task: str,
    duration: float,
    extend_src: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rewrite all clips together. Only the local plan controls the cut points."""
    if task not in ("T2VA", "Ref2VA"):
        raise ValueError("分段生成仅支持纯文生视频和参考生视频。")
    if not tagged_text.strip():
        raise ValueError("请先输入视频描述。")
    refs = {label: len(chosen.get(kind, [])) for kind, label in rewriter.LABEL.items()}
    if extend_src is not None:
        if task != "Ref2VA" or not refs["Picture"]:
            raise ValueError("延伸分镜需要原片尾帧。")
        refs["Picture"] -= 1  # The same slot is reused for each successive tail frame.
    if refs["Picture"] > 8:
        raise ValueError("分段生成最多支持 8 张参考图，需预留一张用于上一段尾帧。")

    schedule = []
    for index, frames in enumerate(plan_frames(duration)):
        mode = task if index == 0 else "Ref2VA"
        continuing = index > 0 or extend_src is not None
        schedule.append({
            "task": mode,
            "frames": frames,
            "seconds": round(frames / FPS, 6),
            "continuation_frame": f"<Picture {refs['Picture'] + 1}>" if continuing else None,
            "section_keys": rewriter.BASE_SECTIONS if mode == "T2VA" else rewriter.REF_SECTIONS,
        })

    text = (
        f"Write exactly {len(schedule)} clips. Schedule in order:\n{json.dumps(schedule)}\n"
        f"Original request:\n{tagged_text.strip()}\n"
    )
    rw = cfg["rewriter"]
    provider = rw.get("provider", "gemini")
    if provider not in ("gemini", "openai"):
        raise ValueError(f"不支持的改写后端：{provider}")
    parts = rewriter.video_reference_parts(rw, text, chosen)
    call = rewriter._call_openai if provider == "openai" else rewriter._call_gemini
    started = time.monotonic()
    raw = call(rw[provider], rw, _SYSTEM, parts)
    segments = _parse_segments(raw, schedule, refs)
    return {
        "task": task, "provider": provider, "seconds_used": round(time.monotonic() - started, 1),
        "segments": segments,
    }
