"""Per-shot performers, speech and the projection from story numbers to H3 input slots."""
from __future__ import annotations

import re

from . import action_logic, rewriter

INSTRUCTIONS = """
Provide "shot_cast", a top-level array with one array per shot. Each inner array lists ONLY
on-camera people in performance order, e.g. [{"subject":2,"action":"接过信封","dialogue":"谢谢。"}].
Use the existing integer Subject numbers. Include each visible person only once. Use [] only for
an empty cutaway without people or speech. Never include absent portraits, views or voice labels
in any section of that shot, even in subject_definitions or retention_analysis. Maintain stable
global numbers across shots. Plan natural entrances/exits before changes in the visible cast.
Distribute initiative, reactions and screen time among co-leads across the story. Preserve who
hands what to whom. Give each participant one concise, distinct visible beat in Simplified Chinese.
Use plain single-line strings of up to 120 characters. No markup or reference tokens inside them.
Use "" for no dialogue. Respect silent scenes. Preserve original quoted speech exactly, with the
correct speaker, order and punctuation. Only invent short lines if the story calls for conversation
without supplying the words. Do not repeat dialogue between clips.
"""

_LABEL = re.compile(r"<\s*(Picture|Audio|Subject)\s*(\d+)\s*>", re.I)
_SPOKEN = re.compile(r'<d>\s*(?:\[[^\]\n]+\]\s*)?(.*?)</d>|“([^”]+)”|「([^」]+)」|『([^』]+)』|"([^"\n]+)"', re.I | re.S)
_SILENT = re.compile(r"无对白|无台词|不说话|全程沉默|默片|保持沉默|无对话|\b(?:no (?:speech|dialogue)|silent film|without dialogue)\b", re.I)
_SPEAKER = re.compile(
    r"(?:<\s*(?:Subject|Picture)\s*([1-3])\s*>|\(S([1-3])\))\s*"
    r"(?:(?:轻声|低声|大声|微笑着|笑着)?(?:说(?:道)?|回答|问(?:道)?|喊(?:道)?)|"
    r"speaks?|says?|asks?|replies|whispers?)\s*[:：,，]?\s*$", re.I)


def plan(value: object, count: int, people: int, *, generated: bool = False) -> list:
    """None follows the source. An empty list is an explicit empty shot."""
    if type(people) is not int or not 1 <= people <= 3 or not isinstance(value, list) or len(value) != count:
        raise ValueError(f"请先选择人物，并为 {count} 段分镜分别指定出场安排。")
    result = []
    for n, shot in enumerate(value, 1):
        if shot is None and not generated:
            result.append(None)
            continue
        if not isinstance(shot, list) or len(shot) > people:
            raise ValueError(f"第 {n} 段出场人物数量或格式无效。")
        seen, rows = set(), []
        for part in shot:
            if not isinstance(part, dict) or part.keys() - {"subject", "action", "dialogue"}:
                raise ValueError(f"第 {n} 段仅支持人物编号、动作和台词。")
            number = part.get("subject")
            if type(number) is not int or not 1 <= number <= people or number in seen:
                raise ValueError(f"第 {n} 段出场人物编号无效或重复。")
            seen.add(number)
            row = {"subject": number}
            for field in ("action", "dialogue"):
                try:
                    text = action_logic.note(part.get(field, ""), 120)
                except ValueError:
                    raise ValueError(f"第 {n} 段的个人动作、台词限 120 字以内的单行文字，请勿插入素材编号或标签。") from None
                if text:
                    row[field] = text
            rows.append(row)
        result.append(rows)
    return result


def visible(shot: list | None) -> set[int] | None:
    return None if shot is None else {row["subject"] for row in shot}


def at(job: dict, index: int) -> list | None:
    return job["shot_cast"][index] if job.get("shot_cast") else None


def slots(chosen: dict) -> dict:
    """Freeze owners in the *resolved* order, including a reused explicit audio/wardrobe slot."""
    return {rewriter.LABEL[k]: [a.get("cast_owner") for a in chosen.get(k, [])] for k in ("image", "audio")}


def numbers(owners: dict, shot: list | None) -> dict:
    active = visible(shot)
    mapping = {}
    for kind, original in owners.items():
        kept = [i for i, owner in enumerate(original, 1) if not owner or active is None or owner in active]
        mapping[kind] = {old: new for new, old in enumerate(kept, 1)}
        if kind == "Picture":
            # The continuation still is always appended after the surviving references.
            mapping[kind][len(original) + 1] = len(kept) + 1
    return mapping


def project(prompt: str, shot: list | None, owners: dict, index: int) -> str:
    """Translate only the render copy. Story, director, review and edits keep stable subject IDs."""
    if shot is None:
        return prompt
    active = visible(shot)
    mapping = numbers(owners, shot)
    cast_size = max((s or 0 for s in owners["Picture"]), default=0)

    def translate(match):
        kind, old = match[1].title(), int(match[2])
        if kind == "Subject":
            if old in active or old > cast_size:
                return match[0]
        elif old in mapping[kind]:
            return f"<{kind} {mapping[kind][old]}>"
        raise ValueError(f"第 {index + 1} 段仍引用未出场的人物或其素材 {match[0]}。请调整出场安排或修改分镜。")

    return _LABEL.sub(translate, prompt)


def speech(text: str) -> list[tuple[int | None, str]]:
    lines = []
    for match in _SPOKEN.finditer(text):
        before = text[max(0, match.start() - 72):match.start()]
        if match[1] is None and re.search(r"(?:写着|写有|标题|名为|标有|labeled|reads?)\s*[:：]?\s*$", before, re.I):
            continue
        speaker = _SPEAKER.search(before)
        subject = int(speaker[1] or speaker[2]) if speaker else None
        lines.append((subject, next(value for value in match.groups() if value is not None).strip()))
    return lines


def _verbatim(expected: list, actual: list) -> bool:
    return len(expected) == len(actual) and all(
        words == text and (not number or subject == number)
        for (number, words), (subject, text) in zip(expected, actual))


def check_speech(prompt: str, shot: list | None, index: int) -> None:
    if shot is None:
        return
    lines = speech(prompt)
    assigned = [(p["subject"], p["dialogue"]) for p in shot if p.get("dialogue")]
    if not shot and lines:
        raise ValueError(f"第 {index + 1} 段选了空镜，但分镜中有引号或台词，请核对。")
    if assigned and _SILENT.search(prompt):
        raise ValueError(f"第 {index + 1} 段要求无对白，请去掉个人台词或修改分镜。")
    if assigned and lines and not _verbatim(lines, assigned):
        raise ValueError(f"第 {index + 1} 段个人台词与分镜原话、说话人或顺序不同。请逐字核对，或只在个人台词中填写。")


def cues(shot: list | None, prompt: str) -> list[str]:
    """A quoted line already in the prompt gets an attribution only, never a second copy."""
    if shot is None:
        return []
    if not shot:
        return ["Empty cutaway. Show the environment or object only. No people, faces or spoken dialogue."]
    performers = ", ".join(f"<Subject {part['subject']}>" for part in shot)
    result = [f"Only these performers appear in this interval: {performers}. Keep roles, voices and actions distinct."]
    lines, n = speech(prompt), 0
    for part in shot:
        subject = f"<Subject {part['subject']}>"
        if action := part.get("action"):
            result.append(f"{subject} performs this beat once: {action}.")
        if dialogue := part.get("dialogue"):
            n += 1
            if lines:
                result.append(f"Spoken line {n} belongs only to {subject}.")
            else:
                language = ("Japanese" if re.search(r"[\u3040-\u30ff]", dialogue) else
                            "Korean" if re.search(r"[\uac00-\ud7af]", dialogue) else
                            "Chinese" if re.search(r"[\u3400-\u9fff]", dialogue) else
                            "English" if dialogue.isascii() else "Original")
                result.append(f"{subject} speaks once: <d>[{language}] {dialogue}</d>.")
    if n:
        result.append("Speak only these lines in order, once each. Only the speaker moves their lips.")
    return result


def validate_suggestion(shots: list, prompts: list[str], owners: dict, story: str, *, locked: list | None = None) -> None:
    """Validate model annotations against the planned shots, not against inferred identities."""
    spoken = []
    for i, (shot, prompt) in enumerate(zip(shots, prompts)):
        project(prompt, shot, owners, i)
        check_speech(prompt, shot, i)
        assigned = [(p["subject"], p["dialogue"]) for p in shot if p.get("dialogue")]
        if locked and locked[i] is not None and not assigned:
            assigned = speech(prompt)
        elif speech(prompt) and not assigned:
            raise ValueError(f"第 {i + 1} 段缺少台词的说话人。")
        spoken.extend(assigned)
    expected = speech(story)
    if expected and not _verbatim(expected, spoken):
        raise ValueError("AI 分配的台词与故事原话、说话人或顺序不同，请核对原文。")
    if spoken and _SILENT.search(story):
        raise ValueError("故事要求无对白，已拒绝新增的台词。")
