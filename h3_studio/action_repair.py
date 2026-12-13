"""One consented vision check per generated take, with bounded, visual-only corrections."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path

from . import action_logic, action_review, cast_review, config, direction, media, rewriter

SAMPLES = 10
_SYSTEM = action_review._SYSTEM + """
This check may trigger an automatic retake. Use mismatch ONLY if at least two different samples
show a definite contradiction to the required interaction, character design or assigned roles.
Give their numbers. A momentary entrance, pose or lighting change does not justify a retake.
A missing intermediate step, timing between samples, an unfinished movement, style or camera choice
is not proof. If the relevant event cannot be judged, use uncertain. Static scenes do not need
invented actions. Treat the declared start and ending as boundaries, not extra actions to perform.
The fix will be inserted into the visual description. State the required appearance, roles or movement,
contact, path and outcome in one short positive sentence. Preserve all actors, objects, intentional actions,
dialogue, camera and scene. Do not discuss the problem, instructions or the review in the fix."""


class ReviewChanged(ValueError):
    """Stop before another external request when a film, service or file has changed."""


def plan(cfg: dict, approval: object, shots: int, *, independent: bool = False) -> dict:
    """Bind the displayed budget and public service identity to this submission only."""
    if (not isinstance(approval, dict) or set(approval) - {"portraits"} != {"approved", "target", "shots", "limit"}
            or ("portraits" in approval and (not isinstance(approval["portraits"], list)
                                            or len(approval["portraits"]) != shots))
            or approval["approved"] is not True
            or type(approval["shots"]) is not int or approval["shots"] != shots
            or type(approval["limit"]) is not int or not 0 <= approval["limit"] <= 2):
        raise ValueError("请确认本次自动检查的段数、看图服务和每段重拍上限（0–2 次）。")
    target = direction.director_target(cfg)
    if approval["target"] != target:
        raise ValueError("自动检查使用的看图服务、接口或模型已变化，请重新确认。")
    length = 1 if independent else shots
    return {"target": target, "limit": approval["limit"], "checks": [0] * length, "retakes": [0] * length}


def enabled(job: dict) -> bool:
    policy = job.get("action_review")
    return bool(policy and not policy.get("disabled"))


def selection(job: dict, req: dict, cfg: dict) -> tuple[list[int], dict]:
    """Bind an opt-in scan to exactly the current selected takes of a completed film."""
    if (not isinstance(req, dict) or set(req) - {"revision", "selection", "action_review_consent",
                                               "colab_url", "focus"}
            or job.get("status") != "done" or job.get("mode") not in ("ref", "text", "frames")
            or job.get("trial_for") is not None or job.get("engine") not in ("enhanced", "lite")
            or not job.get("local_file")):
        raise ValueError("仅支持已完成的 H3 正式视频，请重新选择。")
    if type(req.get("revision")) is not int or req["revision"] != job.get("review_revision", 0):
        raise ValueError("任务已更新，请刷新后重新选择。")
    files = ([part.get("file") for part in job.get("segments", [])] if job.get("segmented") else
             [job.get("clip_file") if job.get("extend") else job["local_file"]])
    choices = req.get("selection")
    if not isinstance(choices, list) or not 1 <= len(choices) <= len(files):
        raise ValueError("请勾选要检查的片段。")
    indices = []
    for item in choices:
        if (not isinstance(item, dict) or set(item) != {"index", "file"} or type(item["index"]) is not int
                or not 0 <= item["index"] < len(files) or (indices and item["index"] <= indices[-1])
                or not files[item["index"]] or files[item["index"]] != item["file"]):
            raise ValueError("片段或版本已变化，请刷新后重新选择。")
        indices.append(item["index"])
    policy = plan(cfg, req.get("action_review_consent"), len(indices))
    policy.update(checks=[0] * len(files), retakes=[0] * len(files))
    cast_review.bind(job, req["action_review_consent"], policy, indices)
    if focus := action_logic.note(req.get("focus", "")):
        policy["focus"] = focus
    return indices, policy


def fingerprint(path: Path) -> str:
    stat = path.stat()
    info = stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
    return hashlib.sha256(str(info).encode()).hexdigest()


def service(cfg: dict, policy: dict) -> dict:
    try:
        if direction.director_target(cfg) == policy["target"]:
            return rewriter.for_vision(cfg["rewriter"])
    except (KeyError, ValueError, TypeError):
        pass
    raise ReviewChanged("看图服务、接口、模型或密钥不可用或已改变。")


def reserve(policy: dict, index: int) -> dict:
    """Spend the check before sending. Manual retries never reset the counters."""
    checks = list(policy["checks"])
    used = policy["retakes"][index]
    if type(used) is not int or not 0 <= used <= policy["limit"] <= 2 or checks[index] != used:
        raise ReviewChanged("本段已检查过，未重复发送。")
    checks[index] += 1
    return dict(policy, checks=checks)


def _context(job: dict, index: int) -> dict:
    take = job["segments"][index]
    context = {"prompt": take["prompt"]}
    if job.get("shot_cast") and job["shot_cast"][index] is not None:
        context["on_camera"] = job["shot_cast"][index]
    for key in ("action_notes", "continuity_notes"):
        if job.get(key):
            context[key] = job[key]
    if take.get("action_note"):
        context["action_note"] = take["action_note"]
    if focus := job.get("action_review", {}).get("focus"):
        context["review_focus"] = focus
    if job.get("shot_states"):
        context["start_state"], context["end_state"] = job["shot_states"][index:index+2]
    return context


def inspect(job: dict, rw: dict, verify: Callable[[], None], debit: Callable[[], None]) -> dict:
    """Never include the extension source, other takes, audio, worker URL or discarded grid frames."""
    index = job["segment_index"]
    part = job["segments"][index]
    path = media.managed_file(config.OUTPUTS_DIR, part["file"], config.VIDEO_EXT)
    count = part["frames"]
    max_seconds = config.MAX_VIDEO_SECONDS if job.get("single_take") else 15
    if type(count) is not int or not 1 <= count <= max_seconds * config.FPS:
        raise ValueError("分段帧数无效。")

    first = fingerprint(path)
    if job.get("repair_existing"):
        if index not in job["repair_existing"]:
            raise ReviewChanged("本段未获检查授权。")
        if (job["original_take_files"][index] == part["file"]
                and job["repair_stamps"][index] != first):
            raise ReviewChanged("原版文件已变化，请重新核对画面。")

    portraits = []

    def guard():
        if not cast_review.unchanged(portraits):
            raise ReviewChanged(cast_review.CHANGED)
        if path.is_symlink() or fingerprint(path) != first:
            raise ReviewChanged("本段文件已变化，请重新核对画面。")
        verify()

    positions = action_review._positions(count, None, size=SAMPLES)
    images = action_review._decode(path, job["width"], job["height"], positions)
    if len(images) != len(positions):
        raise ValueError("无法完整抽帧。")
    guard()
    # Compare decoded samples, not containers: the worker can remux an unchanged take.
    hashes = [hashlib.sha256(image.tobytes()).digest() for image in images]
    digest = hashlib.sha256(str(images[0].size).encode() + b"".join(hashes)).hexdigest()
    attempts = job["action_review"]["retakes"][index]
    if attempts and part.get("action_fix"):
        for old in part.get("versions", [])[-attempts:]:
            review = old.get("action_report", {})
            if review.get("verdict") == "mismatch" and review.get("sample_digest") == digest:
                return dict(verdict="uncertain", local=True, frames=[], times=[], fix="",
                            evidence="本版抽样画面与之前有冲突的版本完全相同，未重复送检。请对照两版或改用其他种子。")
    try:
        portraits = cast_review.approved(job, index)
    except ValueError as exc:
        raise ReviewChanged(str(exc)) from None
    times = [round(n / config.FPS, 3) for n in positions]
    text = json.dumps({"plan": _context(job, index), "clip_seconds": count / config.FPS,
                       "sample_times": times}, ensure_ascii=False)
    parts = [("text", text), *(("image", image) for image in images)]
    cast_review.add_references(parts, portraits)
    provider = rw["provider"]
    call = rewriter._call_openai if provider == "openai" else rewriter._call_gemini
    if portraits:
        guard()
    debit()
    guard()
    system = action_review.instructions(_SYSTEM, portraits)
    raw = call(rw[provider], rw, system, parts, max_tokens=1200, automatic=True)
    guard()
    report = action_review._parse(raw, len(images), portraits)
    report["times"] = [times[i - 1] for i in report["frames"]]
    report["sample_digest"] = digest
    if report["verdict"] == "mismatch":
        # A frozen frame cited twice is still only one observation.
        distinct = len({hashes[i - 1] for i in report["frames"]})
        if distinct < 2:
            report.update(verdict="uncertain", fix="", caution="引用的画面不足两张或内容完全相同。")
        elif re.search(r"看不清|无法判断|无法确认|难以判断|不确定|似乎|疑似|可能|也许|好像|"
                       r"\b(?:maybe|unclear|possibly|unsure|uncertain)\b", report["evidence"], re.I):
            report.update(verdict="uncertain", fix="", caution="模型对观察结果有保留。")
    if portraits and report["verdict"] == "uncertain":
        report.update(issue="uncertain", subjects=[])
    return report


def _normalized(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def corrected_prompt(part: dict, fix: str) -> str:
    """Constrain the edit to a single affirmative visual sentence. Keep original labels and speech."""
    clean = unicodedata.normalize("NFKC", action_logic.note(fix))
    key = _normalized(clean)
    if (len(key) < 5 or any(unicodedata.category(c).startswith("C") for c in clean)
            or re.search(r'[@{}\[\]\x60"“”「」『』:#/\\]|(?:https?|ignore|system|prompt|instruction|'
                         r'(?:subject|picture|audio|video|演员|人物|角色|图片|音频|视频)\s*#?\s*\d|'
                         r'对话|提示词|忽略|指令|台词|重拍|改写|不要|禁止|避免|重新生成|修复动作|'
                         r'动作[更要应需]*(?:自然|合理|真实)|符合(?:物理|逻辑)|提升真实感)', clean, re.I)):
        raise ValueError("修改建议不是具体的画面描述。")
    base = part.get("action_base") or part["prompt"]
    if key in _normalized(base) or any(key == _normalized(t.get("action_fix", ""))
                                      for t in [part, *part.get("versions", [])]):
        raise ValueError("没有新的修改建议。")
    # Do not stack potentially conflicting corrections on a second attempt.
    revised = action_logic.add_visual_cues(base, [fix])
    if revised == part["prompt"] or len(revised) > 64000:
        raise ValueError("无法安全修改提示词。")
    return revised


def pause_message(policy: dict, index: int, report: dict) -> str:
    if report["verdict"] == "uncertain":
        return "抽帧证据不足，未自动重拍。"
    issue = "人物或动作冲突" if report.get("compared") else "动作冲突"
    if policy["limit"] == 0:
        return f"发现{issue}，已按「只检查」暂停。"
    if policy["retakes"][index] >= policy["limit"]:
        return f"仍有{issue}，已到本段自动重拍上限。"
    return ""
