"""Per-shot performers, speech and the projection from story numbers to H3 input slots."""
from __future__ import annotations

import re
from collections.abc import Iterable

from . import action_logic, rewriter

MAX_TURNS = 12

INSTRUCTIONS = """
Provide "shot_cast", a top-level array with one array per shot. Each inner array lists ONLY
on-camera people in performance order, e.g. [{"subject":2,"action":"接过信封","dialogue":"谢谢。"}].
Use the existing integer Subject numbers. One row is one performance turn. A person may have
several turns (e.g. Subject 1 asks, Subject 2 answers, Subject 1 replies). Repeat their original
number in that exact order with a new action or line, never invent another performer. Keep turns
short enough for each clip, with at most 12 rows in a shot. Use [] only for
an empty cutaway without people or speech. Never include absent portraits, views or voice labels
in any section of that shot, even in subject_definitions or retention_analysis. Maintain stable
global numbers across shots. Plan natural entrances/exits before changes in the visible cast.
Distribute initiative, reactions and screen time among co-leads across the story. Preserve who
hands what to whom. Give each turn a concise, distinct visible beat in Simplified Chinese.
Use plain single-line strings of up to 120 characters. No markup or reference tokens inside them.
Use "" for no dialogue. Respect silent scenes and silent listeners. A silent beat is local to its
shot unless the author specifies the whole film. Preserve original quoted speech exactly, with the
correct speaker, order and punctuation. Only invent short lines if the story calls for conversation
without supplying the words. Do not repeat dialogue between clips.
"""

_LABEL = re.compile(r"<\s*(Picture|Audio|Subject)\s*(\d+)\s*>", re.I)
_SPOKEN = re.compile(r'<d>\s*(?:\[[^\]\n]+\]\s*)?(.*?)</d>|“([^”]+)”|「([^」]+)」|『([^』]+)』|"([^"\n]+)"', re.I | re.S)
_SILENT = re.compile(
    r"无对白|无台词|不说话|不出声|一言不发|一声不吭|全程沉默|默片|保持沉默|沉默不语|无人说话|没有人说话|无对话|"
    r"\b(?:no (?:speech|dialogue)|silent film|without dialogue|(?:stays?|remains?) silent|does not speak)\b", re.I)
_ACTOR = r"(?:<\s*(?:Subject|Picture)\s*(\d{1,3})\s*>|\(S(\d{1,3})\)|人物\s*(\d{1,3})(?!\d))\s*"
_MUTE_ACTOR = re.compile(_ACTOR + r"(?:只?(?:微笑|点头|摇头|倾听|听着|看着对方|听完)[，,、]?\s*)?"
                         r"(?:则|始终|一直|全程|全片|仍然|仍|继续|只|:|：|\s)*$", re.I)
_WHOLE_FILM = re.compile(r"全片|整部|从头到尾|全程|全剧|默片|\b(?:silent film|throughout|entire (?:film|video))\b", re.I)
_PROSE_ACTOR = re.compile(r"\(S(\d{1,3})\)|人物\s*(\d{1,3})(?!\d)", re.I)
_SPEAKER = re.compile(
    _ACTOR +
    r"(?:(?:(?:轻声|低声|大声|微笑着|笑着)?(?:说(?:道)?|回答|答道|接着说|追问|反问|回应|问(?:道)?|喊(?:道)?)|"
    r"speaks?(?: once)?|says?|asks?|repl(?:y|ies)|whispers?)\s*[:：,，]?|[:：])\s*$", re.I)


def _stage_directions(text: str, active: set[int], people: int, n: int) -> None:
    # A speaker can mention an off-screen person in dialogue. Non-cast H3 subjects may be props.
    for match in _PROSE_ACTOR.finditer(_SPOKEN.sub(" ", text)):
        number = int(match[1] or match[2])
        if 1 <= number <= people and number not in active:
            raise ValueError(f"第 {n} 段仍点名未出场的人物 {number}。请调整出场安排或修改分镜。")


def plan(value: object, count: int, people: int, *, generated: bool = False) -> list:
    """None follows the source. An empty list is an explicit empty shot."""
    if type(people) is not int or not 1 <= people <= 3 or not isinstance(value, list) or len(value) != count:
        raise ValueError(f"请先选择人物，并为 {count} 段分镜分别指定出场安排。")
    result = []
    for n, shot in enumerate(value, 1):
        if shot is None and not generated:
            result.append(None)
            continue
        if not isinstance(shot, list) or len(shot) > MAX_TURNS:
            raise ValueError(f"第 {n} 段出场安排应为列表，每段最多 {MAX_TURNS} 轮表演。")
        silent_slots, rows = set(), []
        for part in shot:
            if not isinstance(part, dict) or part.keys() - {"subject", "action", "dialogue"}:
                raise ValueError(f"第 {n} 段仅支持人物编号、动作和台词。")
            number = part.get("subject")
            if type(number) is not int or not 1 <= number <= people:
                raise ValueError(f"第 {n} 段出场人物编号无效。")
            row = {"subject": number}
            for field in ("action", "dialogue"):
                try:
                    text = action_logic.note(part.get(field, ""), 120)
                except ValueError:
                    raise ValueError(f"第 {n} 段的个人动作、台词限 120 字以内的单行文字，请勿插入素材编号或标签。") from None
                if text:
                    row[field] = text
            if len(row) == 1:
                if number in silent_slots:
                    raise ValueError(f"第 {n} 段人物 {number} 有重复的空白行，请补动作或台词。")
                silent_slots.add(number)
            rows.append(row)
        active = {row["subject"] for row in rows}
        for row in rows:
            if action := row.get("action"):
                _stage_directions(action, active, people, n)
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


def checked_numbers(owners: dict, shot: list | None, index: int, *, continuing: bool) -> dict:
    """Count actual H3 slots after filtering. The first shot may have no continuation still."""
    mapping = numbers(owners, shot)
    pictures = len(mapping["Picture"]) - 1  # numbers() always reserves the virtual tail slot.
    audio = len(mapping["Audio"])
    if pictures + int(continuing) > 9:
        detail = "最多 8 张，需为衔接帧预留一张" if continuing else "最多 9 张"
        raise ValueError(f"第 {index + 1} 段使用 {pictures} 张参考图，{detail}。请减少出场人物、附图或场景图。")
    if audio > 3:
        raise ValueError(f"第 {index + 1} 段使用 {audio} 段音频，最多 3 段。请减少出场人物或声音参考。")
    return mapping


def render_labels(mapping: dict, kinds: Iterable[str]) -> list[str | None]:
    """One entry per original asset. None removes the same asset in preview and upload."""
    seen = {"Picture": 0, "Video": 0, "Audio": 0}
    result = []
    for kind in kinds:
        label = rewriter.LABEL[kind]
        seen[label] += 1
        n = seen[label] if label == "Video" else mapping[label].get(seen[label])
        result.append(f"<{label} {n}>" if n is not None else None)
    return result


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


def validate_shot(prompt: str, shot: list | None, owners: dict, index: int) -> None:
    """Validate the shot text before adding film-wide notes and frozen character descriptions."""
    if shot is None:
        return
    people = max((s or 0 for s in owners["Picture"]), default=0)
    _stage_directions(prompt, visible(shot), people, index + 1)
    project(prompt, shot, owners, index)
    check_speech(prompt, shot, index)


def speech(text: str) -> list[tuple[int | None, str]]:
    lines = []
    for match in _SPOKEN.finditer(text):
        before = text[max(0, match.start() - 72):match.start()]
        if match[1] is None and re.search(r"(?:写着|写有|标题|名为|标有|labeled|reads?)\s*[:：]?\s*$", before, re.I):
            continue
        speaker = _SPEAKER.search(before)
        subject = int(speaker[1] or speaker[2] or speaker[3]) if speaker else None
        lines.append((subject, next(value for value in match.groups() if value is not None).strip()))
    return lines


def extract(prompts: list[str], existing: list, people: int) -> dict:
    """Copy complete, explicitly attributed dialogue. Do not infer a speaker from proximity."""
    rows = list(existing)
    filled, unclear = [], []
    for index, prompt in enumerate(prompts):
        if rows[index] is not None:
            continue
        lines = speech(prompt)
        if not lines:
            continue
        if any(not who or who > people for who, _ in lines):
            unclear.append(index + 1)
            continue
        spoken = [{"subject": who, "dialogue": line} for who, line in lines]
        # A silent listener must not disappear merely because the source has no line for them.
        present = {p["subject"] for p in spoken}
        rows[index] = spoken + [{"subject": n} for n in range(1, people + 1) if n not in present]
        filled.append(index + 1)
    if not filled:
        raise ValueError("未找到说话人明确的原话。请在主描述写 @图片1 说「你好。」或在分镜写 <Subject 1> 说「你好。」未标明说话人的段落会跳过。")
    rows = plan(rows, len(prompts), people)
    for n in filled:
        check_speech(prompts[n - 1], rows[n - 1], n - 1)
    return {"shot_cast": rows, "filled": filled, "unclear": unclear}


def _verbatim(expected: list, actual: list) -> bool:
    return len(expected) == len(actual) and all(
        words == text and (number is None or subject == number)
        for (number, words), (subject, text) in zip(expected, actual))


def _check_silence(text: str, lines: list, scope: str) -> None:
    if not lines:
        return
    # A silent listener can share the shot with a speaker. Quoted words aren't directions.
    directions = _SPOKEN.sub(" ", text)
    for match in _SILENT.finditer(directions):
        speaker = _MUTE_ACTOR.search(directions[max(0, match.start() - 72):match.start()])
        if not speaker:
            raise ValueError(f"{scope}要求无对白，请核对原文和个人台词。")
        number = int(speaker[1] or speaker[2] or speaker[3])
        if any(n == number for n, _ in lines):
            raise ValueError(f"{scope}人物 {number} 要求保持沉默，请核对说话人和台词。")


def _story_silence(story: str, by_shot: list[list]) -> None:
    """Only align beats when there is one nonempty story line per shot."""
    beats = [line.strip() for line in _SPOKEN.sub("…", story).splitlines() if line.strip()]
    spoken = [line for shot in by_shot for line in shot]
    aligned = len(beats) == len(by_shot) > 1
    quoted = bool(speech(story))
    for i, beat in enumerate(beats):
        if _WHOLE_FILM.search(beat) or len(by_shot) == 1:
            _check_silence(beat, spoken, "故事")
        elif aligned:
            _check_silence(beat, by_shot[i], f"第 {i + 1} 段")
        elif not quoted or "空镜" not in beat:
            # Preserve a global ban on invented speech. If the original has verbatim lines
            # alongside an unnumbered silent cutaway, check that cut via its own prompt.
            _check_silence(beat, spoken, "故事")


def check_speech(prompt: str, shot: list | None, index: int) -> None:
    if shot is None:
        return
    lines = speech(prompt)
    assigned = [(p["subject"], p["dialogue"]) for p in shot if p.get("dialogue")]
    if not shot and lines:
        raise ValueError(f"第 {index + 1} 段选了空镜，但分镜中有引号或台词，请核对。")
    active = visible(shot)
    if any(who is not None and who not in active for who, _ in lines):
        raise ValueError(f"第 {index + 1} 段的说话人未出场，请核对台词和出场人物。")
    _check_silence(prompt, assigned or lines, f"第 {index + 1} 段")
    if assigned and lines and not _verbatim(lines, assigned):
        raise ValueError(f"第 {index + 1} 段个人台词与分镜原话、说话人或顺序不同。请逐字核对，或只在个人台词中填写。")


def cues(shot: list | None, prompt: str) -> list[str]:
    """A quoted line already in the prompt gets an attribution only, never a second copy."""
    if shot is None:
        return []
    if not shot:
        return ["Empty cutaway. Show the environment or object only. No people, faces or spoken dialogue."]
    ids = list(dict.fromkeys(part["subject"] for part in shot))
    performers = ", ".join(f"<Subject {i}>" for i in ids)
    result = [f"Only these performers appear in this interval: {performers}. Keep roles, voices and actions distinct."]
    turns = [part for part in shot if part.get("action") or part.get("dialogue")]
    multiple = len(shot) > len(ids)
    if multiple:
        result.append("Perform these turns in order. A returning speaker is the same person with the same voice.")
    lines, n = speech(prompt), 0
    for number, part in enumerate(turns, 1):
        if multiple:
            result.append(f"Turn {number}.")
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
                verb = "says" if multiple else "speaks once"
                result.append(f"{subject} {verb}: <d>[{language}] {dialogue}</d>.")
    if n:
        result.append("Speak only these lines in order, once each. Only the speaker moves their lips.")
    return result


def validate_suggestion(shots: list, prompts: list[str], owners: dict, story: str, *, locked: list | None = None) -> None:
    """Validate model annotations against the planned shots, not against inferred identities."""
    by_shot = []
    for i, (shot, prompt) in enumerate(zip(shots, prompts)):
        validate_shot(prompt, shot, owners, i)
        assigned = [(p["subject"], p["dialogue"]) for p in shot if p.get("dialogue")]
        if locked and locked[i] is not None and not assigned:
            assigned = speech(prompt)
        elif speech(prompt) and not assigned:
            raise ValueError(f"第 {i + 1} 段缺少台词的说话人。")
        by_shot.append(assigned)
    expected = speech(story)
    spoken = [line for shot in by_shot for line in shot]
    if expected and not _verbatim(expected, spoken):
        raise ValueError("AI 分配的台词与故事原话、说话人或顺序不同，请核对原文。")
    _story_silence(story, by_shot)
