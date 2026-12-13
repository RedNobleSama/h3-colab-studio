"""Local preview of numbered Ref2VA inputs. No decoding, uploads or model calls."""
from __future__ import annotations

import math
from pathlib import Path

from . import batch, clips, jobs, performance, storyboard
from .rewriter import CHINESE_NAME, LABEL, with_character_reference

# MiniMax H3-Base-Ref2VA model card. Community workflows may differ, so
# advise about these limits without changing the worker's acceptance policy.
MAX_FILES = 12
_ROLES = {"left": "左侧脸", "right": "右侧脸", "full": "全身", "outfit": "服装"}


def _roles(images: list[dict]) -> dict[str, str]:
    roles = {}
    counts = {"lead": 0, "support": 0}
    for portrait in images:
        if not portrait.get("character"):
            continue
        number = portrait["subject"]
        person = "主角" if number == 1 else f"配角 {number - 1}"
        profile = portrait.get("character_profile", {})
        if role := portrait.get("cast_role"):
            kind = role["role"]
            counts[kind] += 1
            person = ("主角" if kind == "lead" else "配角") + f" {counts[kind]}"
        if profile.get("name"):
            person += f" · {profile['name']}"
        roles[portrait["id"]] = person
        for view, aid in profile.get("views", {}).items():
            roles[aid] = f"{person} · {_ROLES[view]}"
        if profile.get("voice_id"):
            roles[profile["voice_id"]] = f"{person} · 声音"
    return roles


def _check_file(item: dict) -> None:
    path = Path(item["local_path"])
    if path.parent != jobs.LIBRARY_DIR or path.is_symlink() or not path.is_file():
        raise ValueError(f"找不到本地素材「{item['name']}」，请重新导入或移除。")


def _usage(rows: list[dict], durations: dict, tail: bool) -> dict:
    """Account only for a single render. Keep original precision until the final sum."""
    peak = len(rows) + int(tail)
    warnings, totals = [], {}
    for kind in ("video", "audio"):
        title = CHINESE_NAME[kind]
        pool = [r for r in rows if r["kind"] == kind]
        if not pool:
            continue
        total = 0
        unknown = False
        for row in pool:
            seconds = durations.get(row["label"])
            if seconds is None:
                warnings.append(f"「{row['name']}」时长未知，无法核对{title}总时长。")
                unknown = True
                continue
            total += seconds
            if not clips.MIN_SECONDS <= row["seconds"] <= clips.MAX_SECONDS:
                warnings.append(f"「{row['name']}」为 {row['seconds']:g} 秒，单段{title}建议 {clips.MIN_SECONDS}–{clips.MAX_SECONDS} 秒。")
        total = round(total, 3)
        totals[kind] = None if unknown else total
        if total > clips.MAX_SECONDS and len(pool) > 1:
            warnings.append(f"已知{title}合计 {total:g} 秒，建议减少至少 {round(total - clips.MAX_SECONDS, 3):g} 秒。")
    if peak > MAX_FILES:
        warnings.append(f"同一段最多会用到 {peak} 份参考，建议减少 {peak - MAX_FILES} 份。")
    return dict(peak_files=peak, durations=totals, warnings=warnings)


def _shot_usage(req: dict, tagged: str, chosen: dict, rows: list[dict], durations: dict, extending: bool) -> dict:
    seconds = req.get("seconds")
    if type(seconds) not in (float, int) or not jobs.MIN_VIDEO_SECONDS <= seconds <= jobs.MAX_VIDEO_SECONDS:
        raise ValueError("请先核对时长。")
    count = len(storyboard.plan_frames(seconds)) if req.get("segmented") else 1
    scripts = req.get("segment_prompts") if count > 1 else [req.get("final_prompt") or tagged]
    if not isinstance(scripts, list) or len(scripts) != count or not all(isinstance(p, str) for p in scripts):
        raise ValueError("出场安排与分镜数量不符。")
    people = sum(bool(a.get("character")) for a in chosen["image"])
    shots = performance.plan(req["shot_cast"], count, people)
    owners = performance.slots(chosen)
    counts = {LABEL[k]: len(items) for k, items in chosen.items()}
    reports, original, warnings, longest = [], [], {}, {}
    for i, shot in enumerate(shots):
        tail = bool(i or extending)
        text = with_character_reference(scripts[i], chosen, active=set())
        storyboard.validate_references(text, i + 1, counts, continuing=tail)
        performance.validate_shot(text, shot, owners, i)
        mapping = performance.checked_numbers(owners, shot, i, continuing=tail)
        labels = performance.render_labels(mapping, (r["kind"] for r in rows))
        used = [r for r, label in zip(rows, labels) if label]
        rendered = [label for label in labels if label]
        report = _usage(used, durations, tail)
        for warning in report["warnings"]:
            warnings.setdefault(warning, []).append(str(i + 1))
        for kind, value in report["durations"].items():
            if value is None or longest.get(kind, 0) is None:
                longest[kind] = None
            else:
                longest[kind] = max(longest.get(kind, 0), value)
        # Source labels stay stable for editing, even when the actual H3 numbers change.
        original.append([row["label"] for row in used])
        reports.append(dict(report, render_labels=rendered,
                            subjects=sorted(performance.visible(shot)) if shot is not None else None,
                            tail_label=f"<Picture {len(mapping['Picture'])}>" if tail else None))
    return dict(shot_references=original, shot_usage=reports, peak_files=max(r["peak_files"] for r in reports),
                durations=longest, warnings=[f"第 {'、'.join(indices)} 段 · {message}" for message, indices in warnings.items()])


def _take(req: dict, index: dict) -> dict:
    tagged, chosen, _, source = jobs.resolve_video_inputs(req, include_tail=False, index=index)
    if source:
        _check_file(source)
        if req.get("engine") == "lite":
            raise ValueError("视频延伸需要 SelfLift 增强引擎。")
    roles = _roles(chosen["image"])
    rows, durations = [], {}
    for kind, pool in chosen.items():
        for n, item in enumerate(pool, 1):
            _check_file(item)
            slot = item.get("tray_slot")
            label = f"<{LABEL[kind]} {n}>"
            row = dict(id=item["id"], name=item["name"], kind=kind, label=label,
                       tag=f"@{CHINESE_NAME[kind]}{slot}" if slot else "", role=roles.get(item["id"], ""))
            seconds = item.get("duration")
            if kind != "image" and type(seconds) in (float, int) and math.isfinite(seconds) and seconds > 0:
                row["seconds"] = round(seconds, 3)
                durations[label] = seconds
            rows.append(row)
    # Motion Context is a separate input. Only the extracted still occupies a numbered slot.
    tail = bool(source or req.get("segmented"))
    usage = (_shot_usage(req, tagged, chosen, rows, durations, bool(source))
             if "shot_cast" in req else _usage(rows, durations, tail))
    return dict(references=rows, extension=source["name"] if source else None,
                tail_label=f"<Picture {len(chosen['image']) + 1}>" if tail else None, **usage)


def inspect(req: dict) -> dict:
    if req.get("mode", "ref") != "ref":
        raise ValueError("核对素材仅用于参考视频。")
    jobs._segmented(req)
    prompts = batch.video_prompts(req) if "prompts" in req else [req.get("prompt", "")]
    index = {a["id"]: a for a in jobs.list_assets()}
    takes = []
    for number, prompt in enumerate(prompts, 1):
        try:
            takes.append(_take(dict(req, prompt=prompt), index))
        except ValueError as exc:
            if len(prompts) == 1:
                raise
            raise ValueError(f"第 {number} 条视频 · {exc}") from exc
    return {"takes": takes, "max_files": MAX_FILES, "max_seconds": clips.MAX_SECONDS}
