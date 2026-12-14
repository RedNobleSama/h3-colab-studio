"""Build one continuous video from a durable plan of sequential Enhanced jobs."""
from __future__ import annotations

import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from . import action_logic, cast, config, media, performance, sound_prompt, soundtrack, storyboard, workflows
from .config import FPS
from .rewriter import LABEL, alignment_line, continuation_prompt, shift_continuation_timestamps, with_character_reference


def duration(req: dict[str, Any]) -> float:
    if req.get("mode", "ref") not in ("ref", "text", "frames") or req.get("engine", "enhanced") != "enhanced":
        raise ValueError("分段生成仅支持 Enhanced 引擎的参考生视频、首尾帧和纯文生视频。")
    try:
        seconds = float(req.get("seconds", 0))
    except (TypeError, ValueError):
        raise ValueError("请输入有效的分段生成时长。") from None
    storyboard.plan_frames(seconds)
    return seconds


def _prompts(req: dict[str, Any], tagged: str, frames: list[int]) -> list[str]:
    if "segment_prompts" in req:
        prompts = req["segment_prompts"]
        if not isinstance(prompts, list) or len(prompts) != len(frames):
            raise ValueError(f"当前时长需要 {len(frames)} 段分镜，请重新规划。")
        if any(not isinstance(p, str) or not p.strip() for p in prompts):
            raise ValueError("每一段的分镜提示词都必须是非空文本。")
        return [p.strip() for p in prompts]

    base = str(req.get("final_prompt") or "").strip() or tagged.strip()
    if not base:
        raise ValueError("请输入视频描述或逐段分镜。")
    prompts = []
    start = 0
    for i, count in enumerate(frames, 1):
        ending = "Conclude the story." if i == len(frames) else "Leave the action in progress."
        prompts.append(
            f"{base}\n\nRender only part {i} of {len(frames)}, from {start / FPS:.2f} to "
            f"{(start + count) / FPS:.2f} seconds of this story. Keep identities, voices, style "
            f"and camera motion consistent. Advance without repeating earlier actions or dialogue. {ending}"
        )
        start += count
    return prompts


def create_job(
    req: dict[str, Any], cfg: dict[str, Any], url: str, tagged: str, chosen: dict[str, list[dict[str, Any]]],
    task: str, source: dict[str, Any] | None, seconds: float, size: tuple[int, int],
    *, single_prompt: str | None = None,
) -> dict[str, Any]:
    continuity = storyboard.continuity_options(req)
    sound_mode = sound_prompt.validate(req.get("sound_mode", "original"))
    # Opted-in one-shot films share the version journal but retain their native workflow.
    single = single_prompt is not None
    if not single and "shot_cast" not in req and len(chosen["image"]) > 8:
        raise ValueError("分段生成最多支持 8 张参考图，需预留一张用于上一段尾帧。")
    if single:
        context = int(cfg["extend"]["context_length"]) if source else 0
        frames = [min(config.MAX_VIDEO_FRAMES, round(seconds * config.FPS)) - context]
        if frames[0] <= 0:
            raise ValueError("续拍时长不足，请增加生成秒数。")
    else:
        if req.get("align_grid"):
            frames = storyboard.plan_frames_aligned(
                seconds, context_length=int(cfg["extend"]["context_length"]), has_extend=source is not None,
            )
        else:
            frames = storyboard.plan_frames(seconds)
    logic = action_logic.options(req)
    actions = action_logic.shot_actions(req, len(frames))
    plan = storyboard.shot_plan(req, len(frames))
    if (plan or any(actions)) and "segment_prompts" not in req and not (single and req.get("trial_for")):
        raise ValueError("请先创建逐段分镜，再设置起止状态、动作要求和有意重复。")
    shots = [None] * len(frames)
    if "shot_cast" in req:
        if not single and "segment_prompts" not in req:
            raise ValueError("请先建立分镜，再指定各段的出场人物。")
        shots = performance.plan(req["shot_cast"], len(frames), sum(bool(p.get("character")) for p in chosen["image"]))
    owners = performance.slots(chosen)
    prompts = [single_prompt] if single else _prompts(req, tagged, frames)
    counts = {label: len(chosen[kind]) for kind, label in LABEL.items()}
    if not single:
        counts = storyboard.numbered_references(task, counts)
    for i, prompt in enumerate(prompts, 1):
        shot = shots[i - 1]
        if "shot_cast" in req:
            performance.checked_numbers(owners, shot, i - 1, continuing=i > 1 or source is not None)
        if shot is not None:
            performance.validate_shot(with_character_reference(prompt, chosen, active=set()), shot, owners, i - 1)
        if not single or shot is not None:
            prompt = with_character_reference(prompt, chosen, active=performance.visible(shot))
            prompts[i - 1] = prompt
        storyboard.validate_references(prompt, i, counts, continuing=i > 1 or source is not None)
    # Fail before using a GPU if this host cannot prepare or assemble the clips.
    media.ffmpeg_exe()
    media.ffprobe_exe()
    seed = workflows.resolve_seed(req.get("seed", -1))
    if not 0 <= seed < 2**64:
        raise ValueError("种子须为 -1 或无符号 64 位整数。")
    refs = [{"id": item["id"], "use_audio": item.get("use_audio", True)}
            for items in chosen.values() for item in items]
    # Freeze only rendering settings. LLM credentials must never be stored in job records.
    settings = {key: cfg[key] for key in ("steps", "loras", "extend", "intensity_multipliers")}
    job = {
        "id": f"series_{uuid.uuid4().hex}", "created": time.time(), "status": "preparing",
        "colab_url": url, "mode": req.get("mode", "ref"), "task": task, "engine": "enhanced",
        "prompt": req.get("prompt", ""), "final_prompt": req.get("final_prompt") or tagged or prompts[0],
        "aspect": req.get("aspect", "16:9"), "resolution": req.get("resolution", "540p"),
        "width": size[0], "height": size[1], "seconds": seconds, "seed": seed,
        "fast": bool(req.get("fast", True)), "intensity": str(req.get("intensity", "off")),
        "stylized_lora": bool(req.get("stylized_lora", False)),
        "tail_image_ref": bool(req.get("tail_image_ref", True)),
        "align_grid": bool(req.get("align_grid", False)),
        "tray": req.get("tray", []), "references": refs, "settings": settings,
        "sound_mode": sound_mode,
        "segmented": True, "segment_index": 0, "review": req.get("review", False), "review_revision": 0,
        **continuity,
        **logic,
        **plan,
        "segments": [
            {"frames": count, "seconds": count / FPS, "prompt": prompts[i], "seed": (seed + i) % (2**64),
             **({"action_note": actions[i]} if actions[i] else {})}
            for i, count in enumerate(frames)
        ],
    }
    if single:
        job.update(single_take=True, engine=req.get("engine", "enhanced"),
                   final_prompt=sound_prompt.apply(prompts[0], sound_mode))
    if any(shot is not None for shot in shots):
        job.update(shot_cast=shots, cast_slots=owners)
    if task in storyboard.FRAME_TASKS:
        job.update(first_id=req.get("first_id") or None, last_id=req.get("last_id") or None)
        _validate_keyframes(job, {item["id"]: item for item in chosen["image"]})
    if req.get("character_id"):
        job.update(cast.job_metadata(chosen))
        job["cast_guidance"] = [
            {"character": True, "subject": image.get("subject", 1), "supplements": list(image.get("supplements", [])),
             **({"cast_role": dict(image["cast_role"])} if image.get("cast_role") else {}),
             "character_profile": {"description": image.get("character_profile", {}).get("description", "")}}
            for image in chosen["image"] if image.get("character")
        ]
    if source:
        # Older library entries only stored the container duration to two decimals.
        source_frames = media.source_video_frames(Path(source["local_path"]))
        if source_frames < 1:
            raise ValueError("无法确定延伸原片的时长，请检查视频文件。")
        job["extend"] = {"source_id": source["id"], "source_name": source["name"], "frames": source_frames}
    return job


def segment_files(job: dict[str, Any]) -> set[str]:
    return {take["file"] for part in job.get("segments", [])
            for take in [part, *part.get("versions", [])] if take.get("file")}


def output_files(job: dict) -> set[str]:
    """A selected original can be an older single job's output, a clip, or a shared cut."""
    return segment_files(job) | {job[key] for key in ("local_file", "clip_file") if job.get(key)}


def fork_plan(job: dict) -> dict:
    """Copy only rendering fields. Never inherit previous approvals, transfers, stats or outputs."""
    keys = ("colab_url", "mode", "task", "engine", "prompt", "final_prompt", "aspect", "resolution",
            "width", "height", "seconds", "seed", "fast", "intensity", "stylized_lora", "tail_image_ref", "align_grid",
            "tray", "references", "settings",
            "segmented", "single_take", "extend", "project_id", "project_name", "character_id", "character_name",
            "co_star_ids", "cast_roles", "cast_guidance", "shot_cast", "cast_slots",
            "first_id", "last_id", "long_take", "continuity_notes", "sound_mode", "review_first",
            "shot_states", "intentional_repeats", "action_logic", "action_notes")
    return dict({k: job[k] for k in keys if k in job}, id=f"series_{uuid.uuid4().hex}",
                created=time.time(), parent_id=job["id"], review_revision=0)


def _take(part: dict[str, Any]) -> dict[str, Any]:
    keys = ("prompt", "seed", "file", "prompt_id", "take_id", "continuity", "original_prompt", "director_applied",
            "action_note", "action_cue", "action_report", "action_base", "action_fix", "output_frames", "audio_report")
    return {k: part[k] for k in keys if k in part}


def new_take(part: dict) -> dict:
    """Archive the exact take, including its own assessment and editable prompt."""
    return {"frames": part["frames"], "seconds": part["seconds"],
            "versions": [*part.get("versions", []), _take(part)], "take_id": uuid.uuid4().hex[:12]}


def corrected_take(part: dict, prompt: str, fix: str) -> dict:
    result = new_take(part)
    # Keep the seed for a controlled comparison. The changed conditioning invalidates the old render.
    result.update({key: part[key] for key in ("seed", "action_note", "original_prompt", "director_applied")
                   if key in part})
    result.update(prompt=prompt, action_fix=fix, action_base=part.get("action_base", part["prompt"]))
    return result


def cut_checks(incoming: dict | None, following: dict) -> dict:
    """Keep the two comparisons separable when another shot is replaced later."""
    incoming = incoming or {}
    warning = " ".join(c["warning"] for c in (incoming, following) if c.get("warning"))
    return dict(incoming, available=bool(incoming.get("available") and following.get("available")),
                incoming=incoming, following=following, warning=warning,
                kind=incoming.get("kind") or following.get("kind", ""))


def clear_replaced_checks(parts: list[dict], index: int) -> None:
    """A retained shot's previous comparison may refer to footage no longer in this cut."""
    for i, part in enumerate(parts):
        if i == index:
            continue
        check = part.get("continuity") or {}
        if i == index - 1 and "following" in check:
            parts[i] = dict(part, continuity=check["incoming"])
        elif check.get("previous_segment") == index + 1:
            if "following" in check:
                parts[i] = dict(part, continuity=cut_checks(None, check["following"]))
            else:
                parts[i] = {k: v for k, v in part.items() if k != "continuity"}


def select_take(part: dict[str, Any], filename: str | None) -> dict[str, Any]:
    """Only select stored versions. Never open a path supplied by the client."""
    versions = list(part.get("versions", []))
    if part.get("file"):
        versions.append(_take(part))
    chosen = next((v for v in versions if v["file"] == filename), None)
    if not chosen:
        raise ValueError("未找到指定版本，请刷新后重试。")
    _saved_video(config.OUTPUTS_DIR, chosen["file"], "选中的分段文件缺失，请恢复文件或重拍。")
    versions.remove(chosen)
    count = chosen.get("output_frames", part["frames"])
    seconds = count / config.FPS if "output_frames" in chosen else part["seconds"]
    return {"frames": count, "seconds": seconds, **chosen, "versions": versions}


def validate_part_prompt(job: dict[str, Any], index: int, prompt: Any, assets: dict[str, dict[str, Any]]) -> str:
    """Apply frozen cast guidance and validate against this clip's actual numbered references."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("分镜提示词不能为空。")
    prompt = prompt.strip()
    counts = {label: 0 for label in LABEL.values()}
    for ref in job["references"]:
        kind = assets.get(ref["id"], {}).get("kind")
        if kind not in LABEL:
            raise ValueError(f"参考素材已不在素材库中：{ref['id']}")
        counts[LABEL[kind]] += 1
    if not job.get("single_take"):
        counts = storyboard.numbered_references(job["task"], counts)
    shot = performance.at(job, index)
    if job.get("character_id") and prompt != job["segments"][index]["prompt"]:
        # Keep the identity from the original shoot despite later edits to the library profile.
        people = job.get("cast_guidance") or [dict(assets[job["character_id"]], character=True)]
        prompt = with_character_reference(prompt, {"image": people}, active=performance.visible(shot))
    storyboard.validate_references(prompt, index + 1, counts, continuing=index > 0 or bool(job.get("extend")))
    if shot is not None:
        story = with_character_reference(prompt, {"image": job["cast_guidance"]}, active=set())
        performance.validate_shot(story, shot, job["cast_slots"], index)
    return prompt.strip()


def retake(job: dict[str, Any], index: int, req: dict[str, Any],
           assets: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Fork a completed film or keep the current review's takes in the same series."""
    original = job["segments"][index]
    prompt = validate_part_prompt(job, index, req.get("prompt", original["prompt"]), assets)
    note = action_logic.note(req.get("action_note", original.get("action_note", "")))
    if note and not job.get("action_logic", True):
        raise ValueError("当前任务未启用动作逻辑。")
    seed = req.get("seed", -1)
    if type(seed) is not int or not -1 <= seed < 2**64:
        raise ValueError("重拍种子须为 -1 或无符号 64 位整数。")
    seed = workflows.resolve_seed(seed)
    parts = list(job["segments"])
    fork = job["status"] == "done"
    if fork:
        updated = dict(fork_plan(job), retake_from=index)
        if req.get("retake_only") is True:
            _segment_path(original, index)
            updated.update(retake_only=True, match_next=req.get("match_next") is True,
                           original_take_file=original["file"])
    else:
        updated = dict(job)
    updated.setdefault("action_logic", True)
    if fork and not updated.get("retake_only"):
        clear_replaced_checks(parts, index)
        for i in range(index, len(parts)):
            old = parts[i]
            parts[i] = {k: old[k] for k in ("frames", "seconds", "prompt", "seed", "action_note") if k in old}
            # The previous director edit depended on footage that is being
            # replaced. Later shots in the new branch use the original plan.
            if i > index and old.get("director_applied") and old.get("original_prompt"):
                parts[i]["prompt"] = old["original_prompt"]
    else:
        # Single-shot forks keep the previously approved take for comparison
        # and recovery. Further attempts append to the same version history.
        parts[index] = new_take(original)
    parts[index].update(prompt=prompt, seed=seed)
    if note:
        parts[index]["action_note"] = note
    else:
        parts[index].pop("action_note", None)
    if index == 0:
        updated["seed"] = seed
    updated.update(segments=parts, segment_index=index, review=True, status="preparing", force_reupload=True)
    validate_inputs(updated, assets)
    if not fork and (job.get("review_on_warning") or job.get("auto_direct") or job.get("action_review")):
        updated.update(review=job.get("review", False), pause_after_retake=True)
    return updated


def _saved_video(root: Path, name: str | None, error: str) -> Path:
    try:
        path = media.managed_file(root, name, config.VIDEO_EXT)
        if path.stat().st_size:
            return path
    except (ValueError, OSError):
        pass
    raise ValueError(error)


def _segment_path(part: dict, index: int) -> Path:
    if type(part.get("frames")) is not int or part["frames"] < 1:
        raise ValueError(f"第 {index + 1} 段帧数无效，请核对分镜。")
    return _saved_video(config.OUTPUTS_DIR, part.get("file"),
                        f"已保存的第 {index + 1} 段缺失或无效，请先恢复原分段文件。")


def _source_path(job: dict[str, Any], assets: dict[str, dict[str, Any]]) -> Path:
    item = assets.get(job["extend"]["source_id"], {})
    return _saved_video(config.LIBRARY_DIR, item.get("file"), "延伸原片已不在素材库中。")


def _validate_keyframes(job: dict[str, Any], assets: dict[str, dict[str, Any]]) -> None:
    first, last = job.get("first_id"), job.get("last_id")
    expected = [key for key in (first, last) if key]
    task = "FL2VA" if first and last else "I2VA" if first else "L2VA"
    if (not expected or task != job["task"] or job.get("extend")
            or [ref["id"] for ref in job["references"]] != expected):
        raise ValueError("首尾帧素材与分镜不匹配，请重新选择图片。")
    for key in expected:
        item = assets.get(key, {})
        name = item.get("file") or ""
        path = config.LIBRARY_DIR / name
        if (item.get("kind") != "image" or not item.get("remote_name") or path.name != name
                or path.is_symlink() or not path.is_file() or not path.stat().st_size):
            raise ValueError(f"首尾帧图片缺失，请恢复素材：{key}")


def validate_inputs(job: dict[str, Any], assets: dict[str, dict[str, Any]], *, decode_retained: bool = False) -> None:
    """Check the whole timeline before spending GPU time on a later clip."""
    index = job["segment_index"]
    single = job.get("retake_only") or job.get("repair_existing")
    if job.get("match_next") and (not single or index + 1 >= len(job["segments"])):
        raise ValueError("只能在单段重拍且保留下一段时使用下一段首帧。")
    retained = []
    if job.get("extend"):
        retained.append(("延伸原片", _source_path(job, assets), job["extend"]["frames"]))
    for i, part in enumerate(job["segments"]):
        if i < index or (single and i > index):
            retained.append((f"第 {i + 1} 段", _segment_path(part, i), part["frames"]))
    if job.get("mode") == "frames":
        _validate_keyframes(job, assets)
    else:
        for ref in job["references"]:
            name = assets.get(ref["id"], {}).get("file") or ""
            path = config.LIBRARY_DIR / name
            if path.name != name or path.is_symlink() or not path.is_file() or not path.stat().st_size:
                raise ValueError(f"参考素材已不在素材库中：{ref['id']}")
    if decode_retained and single:
        for label, path, frames in retained:
            try:
                media.validate_video_output(path, frames)
            except media.InvalidVideoOutput as exc:
                raise ValueError(f"无法保留{label}，请先恢复原文件。{exc}") from exc


def action_cue(job: dict, index: int) -> str:
    # Keep the original behaviour for in-flight jobs saved before this feature.
    if not job.get("action_logic"):
        return ""
    part = job["segments"][index]
    text = part["prompt"]
    if shot := performance.at(job, index):
        text = action_logic.add_visual_cues(text, [p.get("action", "") for p in shot])
    return action_logic.analyze(text, job, part.get("action_note", ""))["cue"]


def _render_prompt(job: dict, index: int) -> str:
    """Resolve the selected cast and shot constraints without changing editable drafts."""
    prompt = sound_prompt.apply(job["segments"][index]["prompt"], job.get("sound_mode", "original"))
    shot = performance.at(job, index)
    if job.get("cast_guidance"):
        prompt = with_character_reference(prompt, {"image": job["cast_guidance"]}, active=performance.visible(shot))
    options = storyboard.continuity_options(job)
    cues = []
    if options.get("long_take"):
        continuing = index > 0 or bool(job.get("extend"))
        final = index == len(job["segments"]) - 1
        cues = [
            "One uninterrupted camera take in real time; "
            + ("continue the exact pose, gaze, camera motion and direction from the previous cut."
               if continuing else "Establish the opening composition, camera path and positions."),
            "Keep identities, clothing, props, lighting and voices consistent; "
            + ("Reach the planned ending smoothly at the final visible frame."
               if final else "Carry the movement smoothly through the end of the clip."),
        ]
    if job.get("shot_states"):
        start, end = job["shot_states"][index:index + 2]
        if start:
            cues.append(f"Initial state already reached, do not reenact it: {start}")
        if end:
            cues.append(f"State at the final visible frame: {end}")
    notes = " ".join(options.get("continuity_notes", "").split())
    if notes and notes not in " ".join(prompt.split()):
        cues.append(f"Keep these scene details consistent throughout the take. {notes}")
    if job.get("match_next"):
        cues.append("Approach the supplied ending image smoothly. Match the next shot's opening pose, "
                    "composition and lighting at the final visible frame, without pausing or fading.")
    if shot is not None:
        story = with_character_reference(prompt, {"image": job["cast_guidance"]}, active=set())
        cues.extend(performance.cues(shot, story))
    cues.append(action_cue(job, index))
    return action_logic.add_visual_cues(prompt, cues)


def build_workflow(job: dict[str, Any], assets: dict[str, dict[str, Any]], client: Any) -> tuple[dict, int, int, int]:
    # Full checks on a reused timeline run outside the storage transaction,
    # before uploading any references or submitting the replacement.
    validate_inputs(job, assets, decode_retained=True)
    index = job["segment_index"]
    part = job["segments"][index]
    if job.get("repair_existing") and (index not in job["repair_existing"] or part.get("file")
                                       or not part.get("versions") or not job.get("colab_url")):
        raise ValueError("没有为这段确认重拍，请刷新任务。")
    prompt = _render_prompt(job, index)
    url, cfg = job["colab_url"], job["settings"]
    size = job["width"], job["height"]

    def upload(item: dict[str, Any]) -> str:
        return client.upload_file(url, config.LIBRARY_DIR / item["file"], remote_name=item["remote_name"],
                                  force=bool(job.get("force_reupload")))

    chosen: dict[str, list[dict[str, Any]]] = {"image": [], "video": [], "audio": []}
    references = job["references"]
    shot = performance.at(job, index)
    if shot is not None:
        prompt = performance.project(prompt, shot, job["cast_slots"], index)
        slots = performance.checked_numbers(job["cast_slots"], shot, index,
                                            continuing=bool(index or job.get("extend")))
        labels = performance.render_labels(slots, (assets[ref["id"]]["kind"] for ref in references))
        references = [ref for ref, label in zip(references, labels) if label]
    keyed = job["mode"] == "frames" and not job.get("single_take")
    if keyed:
        # Keep the opening portrait (or the only image) as the identity reference.
        # The separate endpoint guide never changes the continuity image number.
        references = references[:1]
    for ref in references:
        item = assets[ref["id"]]
        chosen[item["kind"]].append(dict(item, use_audio=ref["use_audio"], remote_name=upload(item)))

    task = storyboard.clip_task(job["task"], index)
    if shot == [] and not references and not index and not job.get("extend"):
        task = "T2VA"
    if job.get("single_take"):
        return _single_workflow(dict(job, task=task) if shot is not None else job, assets, client, chosen, prompt)
    last_remote = None
    if job.get("match_next"):
        following = _segment_path(job["segments"][index + 1], index + 1)
        with tempfile.TemporaryDirectory(dir=config.TMP_DIR, prefix="h3-guide-") as folder:
            guide = Path(folder) / "next.png"
            media.extract_segment_start(following, guide, *size)
            last_remote = client.upload_file(url, guide, remote_name=f"h3s_{job['id']}_{index}_next.png", force=True)
    if keyed:
        if task == "I2VA":
            prompt = alignment_line(task, part["seconds"]) + "\n\n" + prompt
        else:
            prompt += "\nKeep the subject's appearance from <Picture 1> while advancing the action."
        if job["last_id"] and index == len(job["segments"]) - 1:
            if job["last_id"] == references[0]["id"]:
                last_remote = chosen["image"][0]["remote_name"]
                prompt += "\nReach the composition of <Picture 1> at the final visible frame."
            else:
                last_remote = upload(assets[job["last_id"]])
                prompt += "\nReach the supplied ending composition at the final visible frame."
    tail_remote = None
    frames = part["frames"]
    if index or job.get("extend"):
        if index:
            prev = job["segments"][index - 1]
            path, count = config.OUTPUTS_DIR / prev["file"], prev["frames"]
        else:
            path, count = _source_path(job, assets), job["extend"]["frames"]
        # Derive both references from the final cut, excluding surplus H3 grid frames.
        with tempfile.TemporaryDirectory(dir=config.TMP_DIR, prefix="h3-context-") as folder:
            tail = Path(folder) / "tail.mp4"
            last = Path(folder) / "last.png"
            # Downloaded shots already carry the chosen treatment. Apply it only to an
            # external source tail, never twice to the previous generated shot.
            mode = job.get("sound_mode", "original")
            opts = {"audio_filter": soundtrack.filter_chain(mode)} if not index and mode != "original" else {}
            media.make_segment_tail(path, tail, count, *size, float(cfg["extend"]["tail_seconds"]), **opts)
            media.extract_last_frame(tail, last)
            prefix = f"h3s_{job['id']}_{index}"
            tail_remote = client.upload_file(url, tail, remote_name=f"{prefix}.mp4", force=True)
            include_tail_image = job.get("tail_image_ref", True) or not chosen["image"]
            if include_tail_image:
                image = client.upload_file(url, last, remote_name=f"{prefix}.png", force=True)
                chosen["image"].append({"remote_name": image})
                prompt = continuation_prompt(prompt, len(chosen["image"]))
            # Pure text long videos (T2VA with no user reference images) drift across 3+ clips
            # if each clip only sees the previous tail. Pin an anchor frame from clip 1 as well.
            if job.get("task") == "T2VA" and not job.get("references") and index >= 2:
                first_seg = job["segments"][0]
                first_file = first_seg.get("file")
                if first_file and (config.OUTPUTS_DIR / first_file).is_file():
                    anchor = Path(folder) / "anchor.png"
                    try:
                        media.extract_last_frame(config.OUTPUTS_DIR / first_file, anchor)
                        if anchor.is_file() and anchor.stat().st_size:
                            anchor_remote = client.upload_file(
                                url, anchor, remote_name=f"h3s_{job['id']}_anchor.png", force=bool(job.get("force_reupload"))
                            )
                            chosen["image"].append({"remote_name": anchor_remote})
                            prompt = action_logic.add_visual_cues(
                                prompt,
                                [f"Keep subject identity, costume and visual style anchored to <Picture {len(chosen['image'])}>."],
                            )
                    except Exception:
                        pass
        # Shift local visual timestamps so beats land after MotionContext's pinned leading frames.
        ctx_frames = int(cfg["extend"]["context_length"])
        prompt = shift_continuation_timestamps(prompt, ctx_frames / FPS)
        # MotionContextTrim removes the carried frames before the worker saves the clip.
        frames += ctx_frames
    return workflows.build_enhanced_video_workflow(
        cfg, prompt, task, chosen, seconds=frames / FPS, size=size, fast=job["fast"],
        intensity=job["intensity"], seed=part["seed"], extend_tail_remote=tail_remote, last_frame_remote=last_remote,
        stylized_lora=bool(job.get("stylized_lora", False)),
    )


CLOUD_TAIL_VIDEO = "__H3_CLOUD_PREV_TAIL_MP4__"
CLOUD_TAIL_IMAGE = "__H3_CLOUD_PREV_TAIL_PNG__"
CLOUD_ANCHOR_IMAGE = "__H3_CLOUD_ANCHOR_PNG__"


def build_cloud_series_plan(job: dict[str, Any], assets: dict[str, dict[str, Any]], client: Any) -> dict[str, Any]:
    """Upload static references once and build all per-segment graphs for autonomous Colab execution."""
    validate_inputs(job, assets, decode_retained=True)
    url, cfg = job["colab_url"], job["settings"]
    size = job["width"], job["height"]
    ctx_frames = int(cfg["extend"]["context_length"])
    tail_seconds = float(cfg["extend"]["tail_seconds"])
    keyed = job["mode"] == "frames" and not job.get("single_take")

    uploaded: dict[str, str] = {}

    def upload(item: dict[str, Any]) -> str:
        aid = item["id"]
        if aid not in uploaded:
            uploaded[aid] = client.upload_file(
                url, config.LIBRARY_DIR / item["file"], remote_name=item["remote_name"],
                force=bool(job.get("force_reupload")),
            )
        return uploaded[aid]

    extend_tail_remote = None
    extend_last_remote = None
    if job.get("extend"):
        path, count = _source_path(job, assets), job["extend"]["frames"]
        with tempfile.TemporaryDirectory(dir=config.TMP_DIR, prefix="h3-cloud-ext-") as folder:
            tail = Path(folder) / "tail.mp4"
            last = Path(folder) / "last.png"
            mode = job.get("sound_mode", "original")
            opts = {"audio_filter": soundtrack.filter_chain(mode)} if mode != "original" else {}
            media.make_segment_tail(path, tail, count, *size, tail_seconds, **opts)
            media.extract_last_frame(tail, last)
            prefix = f"h3s_{job['id']}_0"
            extend_tail_remote = client.upload_file(url, tail, remote_name=f"{prefix}.mp4", force=True)
            extend_last_remote = client.upload_file(url, last, remote_name=f"{prefix}.png", force=True)

    plan_segments = []
    for index, part in enumerate(job["segments"]):
        prompt = _render_prompt(job, index)
        chosen: dict[str, list[dict[str, Any]]] = {"image": [], "video": [], "audio": []}
        references = job["references"]
        shot = performance.at(job, index)
        if shot is not None:
            prompt = performance.project(prompt, shot, job["cast_slots"], index)
            slots = performance.checked_numbers(job["cast_slots"], shot, index,
                                                continuing=bool(index or job.get("extend")))
            labels = performance.render_labels(slots, (assets[ref["id"]]["kind"] for ref in references))
            references = [ref for ref, label in zip(references, labels) if label]
        if keyed:
            references = references[:1]
        for ref in references:
            item = assets[ref["id"]]
            chosen[item["kind"]].append(dict(item, use_audio=ref["use_audio"], remote_name=upload(item)))

        task = storyboard.clip_task(job["task"], index)
        if shot == [] and not references and not index and not job.get("extend"):
            task = "T2VA"
        last_remote = None
        if keyed:
            if task == "I2VA":
                prompt = alignment_line(task, part["seconds"]) + "\n\n" + prompt
            else:
                prompt += "\nKeep the subject's appearance from <Picture 1> while advancing the action."
            if job["last_id"] and index == len(job["segments"]) - 1:
                if job["last_id"] == references[0]["id"]:
                    last_remote = chosen["image"][0]["remote_name"]
                    prompt += "\nReach the composition of <Picture 1> at the final visible frame."
                else:
                    last_remote = upload(assets[job["last_id"]])
                    prompt += "\nReach the supplied ending composition at the final visible frame."

        tail_remote = None
        frames = int(part["frames"])
        if index or job.get("extend"):
            tail_remote = CLOUD_TAIL_VIDEO if index else extend_tail_remote
            include_tail_image = job.get("tail_image_ref", True) or not chosen["image"]
            if include_tail_image:
                chosen["image"].append({"remote_name": CLOUD_TAIL_IMAGE if index else extend_last_remote})
                prompt = continuation_prompt(prompt, len(chosen["image"]))
            if job.get("task") == "T2VA" and not job.get("references") and index >= 2:
                chosen["image"].append({"remote_name": CLOUD_ANCHOR_IMAGE})
                prompt = action_logic.add_visual_cues(
                    prompt,
                    [f"Keep subject identity, costume and visual style anchored to <Picture {len(chosen['image'])}>."],
                )
            prompt = shift_continuation_timestamps(prompt, ctx_frames / FPS)
            frames += ctx_frames

        wf, _, steps, low = workflows.build_enhanced_video_workflow(
            cfg, prompt, task, chosen, seconds=frames / FPS, size=size, fast=job["fast"],
            intensity=job["intensity"], seed=part["seed"], extend_tail_remote=tail_remote,
            last_frame_remote=last_remote, stylized_lora=bool(job.get("stylized_lora", False)),
        )
        plan_segments.append({
            "index": index,
            "frames": int(part["frames"]),
            "workflow": wf,
            "steps": steps,
            "low": low,
        })

    return {
        "series_id": job["id"],
        "width": int(job["width"]),
        "height": int(job["height"]),
        "fps": FPS,
        "tail_seconds": tail_seconds,
        "segments": plan_segments,
    }


def _single_workflow(job: dict, assets: dict, client: Any, chosen: dict, prompt: str) -> tuple[dict, int, int, int]:
    """Reproduce the original single render, without changing Lite, keyframes or context duration."""
    settings = job["settings"]
    args = dict(seconds=job["seconds"], size=(job["width"], job["height"]), seed=job["segments"][0]["seed"])
    if job["engine"] == "lite":
        return workflows.build_lite_video_workflow(prompt, job["task"], chosen, **args, steps=6)
    tail_remote = None
    if job.get("extend"):
        source = _source_path(job, assets)
        with tempfile.TemporaryDirectory(dir=config.TMP_DIR, prefix="h3-extend-") as folder:
            last = Path(folder) / "last.png"
            tail = Path(folder) / "tail.mp4"
            media.extract_last_frame(source, last)
            mode = job.get("sound_mode", "original")
            opts = {"audio_filter": soundtrack.filter_chain(mode)} if mode != "original" else {}
            media.conform_video(source, tail, *args["size"], bool(assets[job["extend"]["source_id"]].get("has_audio")),
                                tail=float(settings["extend"]["tail_seconds"]), **opts)
            prefix = f"h3s_{job['id']}_src"
            tail_remote = client.upload_file(job["colab_url"], tail, remote_name=prefix + ".mp4", force=True)
            image = client.upload_file(job["colab_url"], last, remote_name=prefix + ".png", force=True)
            chosen["image"].append({"remote_name": image})
    return workflows.build_enhanced_video_workflow(settings, prompt, job["task"], chosen, **args, fast=job["fast"],
                                                   intensity=job["intensity"], extend_tail_remote=tail_remote,
                                                   stylized_lora=bool(job.get("stylized_lora", False)))


def assemble(job: dict[str, Any], assets: dict[str, dict[str, Any]]) -> Path:
    if job.get("single_take") and not job.get("extend"):
        # Avoid an extra lossy encode. Deletion accounts for other cuts sharing this file.
        return _segment_path(job["segments"][0], 0)
    output = config.OUTPUTS_DIR / f"{job['id']}_full.mp4"
    if output.is_file() and output.stat().st_size:
        expected = sum(s["frames"] for s in job["segments"]) + (job.get("extend") or {}).get("frames", 0)
        try:
            media.validate_video_output(output, expected, exact=True)
        except ValueError:
            pass  # A corrupt or incomplete published file can be rebuilt locally.
        else:
            return output
    paths = [_segment_path(s, i) for i, s in enumerate(job["segments"])]
    frames = [s["frames"] for s in job["segments"]]
    if job.get("extend"):
        paths.insert(0, _source_path(job, assets))
        frames.insert(0, job["extend"]["frames"])
    opts = {"mute": True} if job.get("sound_mode") == "mute" else {}
    return media.join_segments(paths, frames, output, job["width"], job["height"], **opts)
