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


def _take(req: dict, index: dict) -> dict:
    tagged, chosen, _, source = jobs.resolve_video_inputs(req, include_tail=False, index=index)
    if source:
        _check_file(source)
        if req.get("engine") == "lite":
            raise ValueError("视频延伸需要 SelfLift 增强引擎。")
    roles = _roles(chosen["image"])
    rows, warnings = [], []
    durations = {}
    for kind, pool in chosen.items():
        title = CHINESE_NAME[kind]
        total = 0
        unknown = False
        for n, item in enumerate(pool, 1):
            _check_file(item)
            slot = item.get("tray_slot")
            row = dict(id=item["id"], name=item["name"], kind=kind, label=f"<{LABEL[kind]} {n}>",
                       tag=f"@{title}{slot}" if slot else "", role=roles.get(item["id"], ""))
            rows.append(row)
            if kind == "image":
                continue
            seconds = item.get("duration")
            if type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds <= 0:
                warnings.append(f"「{row['name']}」时长未知，无法核对{title}总时长。")
                unknown = True
                continue
            row["seconds"] = round(seconds, 3)
            total += seconds
            if not clips.MIN_SECONDS <= row["seconds"] <= clips.MAX_SECONDS:
                warnings.append(f"「{row['name']}」为 {row['seconds']:g} 秒，单段{title}建议 {clips.MIN_SECONDS}–{clips.MAX_SECONDS} 秒。")
        if pool and kind != "image":
            total = round(total, 3)
            durations[kind] = None if unknown else total
            if total > clips.MAX_SECONDS and len(pool) > 1:
                warnings.append(f"已知{title}合计 {total:g} 秒，建议减少至少 {round(total - clips.MAX_SECONDS, 3):g} 秒。")

    # Motion Context is a separate input. Only the extracted still occupies
    # a numbered slot. Count the busiest segment, never the full source video.
    tail = bool(source or req.get("segmented"))
    peak = len(rows) + int(tail)
    if peak > MAX_FILES:
        warnings.append(f"同一段最多会用到 {peak} 份参考，建议减少 {peak - MAX_FILES} 份。")
    result = dict(references=rows, durations=durations, peak_files=peak, warnings=warnings,
                  extension=source["name"] if source else None,
                  tail_label=f"<Picture {len(chosen['image']) + 1}>" if tail else None)
    if "shot_cast" in req:
        seconds = req.get("seconds")
        if type(seconds) not in (float, int):
            raise ValueError("请先核对时长。")
        count = len(storyboard.plan_frames(seconds)) if req.get("segmented") else 1
        scripts = req.get("segment_prompts") if count > 1 else [req.get("final_prompt") or tagged]
        if not isinstance(scripts, list) or len(scripts) != count or not all(isinstance(p, str) for p in scripts):
            raise ValueError("出场安排与分镜数量不符。")
        people = sum(bool(a.get("character")) for a in chosen["image"])
        shots = performance.plan(req["shot_cast"], count, people)
        owners = performance.slots(chosen)
        counts = {LABEL[k]: len(items) for k, items in chosen.items()}
        result["shot_references"] = []
        for i, shot in enumerate(shots):
            text = with_character_reference(scripts[i], chosen, active=set())
            storyboard.validate_references(text, i + 1, counts, continuing=bool(i or source))
            performance.project(text, shot, owners, i)
            performance.check_speech(text, shot, i)
            mapping = performance.numbers(owners, shot)
            result["shot_references"].append([
                f"<{LABEL[k]} {n}>" for k, pool in chosen.items() for n in range(1, len(pool) + 1)
                if k == "video" or n in mapping[LABEL[k]]
            ])
    return result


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
