"""Sound directions for the writer and the final H3 condition. No media processing."""
from __future__ import annotations

import re

MODES = ("clean", "speech", "mute", "original")

# Keep noise examples out of the render prompt. They belong only in the writer's
# instructions, where the model can omit them from the visual description too.
_MIX = {
    "clean": "Clear close-miked voices for scripted lines only. A nearly silent background with at most "
             "one very faint natural sound. No added voices, layered effects or music.",
    "speech": "Only the scripted dialogue in clear close-miked voices. Silence between lines and for "
              "shots with no lines. No ambience, effects or music.",
    "mute": "Completely silent soundtrack. Preserve the visible performance, lip movements and timing "
            "of scripted lines. No audible voices, ambience, effects or music.",
}


def validate(mode: str) -> str:
    if mode not in MODES:
        raise ValueError("请选择有效的声音模式。")
    return mode


def instruction(mode: str, *, structured: bool = True) -> str:
    if validate(mode) == "original":
        return ""
    writing = ("Set non_diegetic_music to N/A. Use this overall_soundscape: " if structured else
               "Keep the requested output format. Do not add fields, headings or extra lines. ")
    return (
        "\nApply this sound policy to every shot and continuation, overriding other ambience or score "
        "instructions. Keep existing speakers, verbatim dialogue, timing and reference labels. Never "
        "invent voices or lines for the soundtrack. Keep visual actions such as wind moving hair, "
        "but omit added sound cues from visual prose. Do not add wind hitting the microphone, rumble, "
        f"hiss, fabric rustle, layered foley or background music. {writing}{_MIX[mode]}\n"
    )


# A line of dialogue can itself contain field headers, punctuation or audio cues.
# Mask it as an indivisible token, including any literal occurrence of our marker.
_MARK = "\ue000"
_QUOTED = re.compile(r'<d\b[^<>]*>(?:(?!<d\b).)*?</d\s*>|“[^”]*”|「[^」]*」|『[^』]*』|"[^"\n]*"|'
                     + _MARK, re.S | re.I)
_KEEP = re.compile(_MARK + r"|<|@|\[|\(S\d+\)|人物\d+|\b(?:says?|speaks?|asks?|replies|no dialogue|"
                   r"no speech|camera (?:pan|move|track|tilt|hold|follow|pull|push|zoom)s?|close-up)\b|"
                   r"(?:说|问|回答|台词|对白)[：:]|无对白|无台词|镜头|画面", re.I)
_CUE = re.compile(
    rf"(?im)(?:^|(?<=[.?!。！？;；\]{_MARK}]))[ \t]*(?:(?:ambient|background|environmental|diegetic) "
    r"(?:sounds?|audio|noise|music)|ambience|soundscape|sound effects?|sounds?|foley|sfx|bgm|music|audio|"
    r"(?:环境|背景)(?:音[乐效]?|声音?)|配乐|声音|音效|拟音)[ \t]*[:：][^\r\n.!?。！？;；]*[.!?。！？;；]?"
)
# Both "field: value" and "field:\nvalue" occur in H3 prompts. Stop before
# a new heading, a blank line, shot notation or the renderer's extra directions.
_VALUES = "|".join(map(re.escape, _MIX.values()))
_NAMES = "overall_soundscape|non_diegetic_music"
_NESTED = re.compile(rf"^(?:(?:{_NAMES})[ \t]*[:：][ \t]*)+", re.I)
_FIELD = re.compile(
    rf"(?im)^([ \t]*({_NAMES})[ \t]*[:：])"
    rf"((?:[ \t]*\r?\n)?[ \t]*(?:N/A|{_VALUES})[ \t]*(?=\r?$)|"
    r"[^\r\n]*(?:\r?\n(?![ \t]*(?:[\r\n]|\w+[ \t]*[:：]|\[|Render only part |<Picture |"
    r"Keep the subject's appearance|Reach the composition))[^\r\n]+)*)"
)
_PLAIN = re.compile(rf"(?m)^[ \t]*Sound mix: (?:{_VALUES})[ \t]*(?:\r?\n|$)")
_FOOTER = re.compile(r"(?im)^[ \t]*(?:non_diegetic_music[ \t]*[:：]|<Picture \d+> is the last frame "
                     r"of the previous clip|Render only part \d+ of \d+)")


def apply(prompt: str, mode: str) -> str:
    """Constrain generated fields or add a single direction to free-form text."""
    if validate(mode) == "original" or not prompt.strip():
        return prompt
    newline = "\r\n" if "\r\n" in prompt else "\n"
    quoted = iter(_QUOTED.findall(prompt))
    text = _QUOTED.sub(_MARK, prompt)
    text = _CUE.sub(lambda m: m[0] if _KEEP.search(m[0]) else "", text)
    text = _PLAIN.sub("", text)

    def replace(field: re.Match[str]) -> str:
        header, name, body = field.groups()
        value = _MIX[mode] if name.lower() == "overall_soundscape" else "N/A"
        # Some drafts put speaker assignments and dialogue inside the sound
        # fields. Preserve those sentences, in order, instead of losing a turn.
        for line in body.splitlines():
            kept = [s.strip() for s in re.split(r"(?<=[.!?。！？;；])(?!\d)", line) if _KEEP.search(s)]
            if kept:
                # Do not turn a stray inline heading into another section.
                value += newline + _NESTED.sub("", " ".join(kept))
        own_line = not body.strip() or body.lstrip(" \t").startswith(("\r", "\n"))
        return header + (newline if own_line else " ") + value

    text = _FIELD.sub(replace, text)
    if not any(m[2].lower() == "overall_soundscape" for m in _FIELD.finditer(text)):
        first = _FOOTER.search(text)
        at = first.start() if first else len(text)
        before = text[:at].rstrip()
        after = newline + text[at:] if first else ""
        text = (before + newline if before else "") + "Sound mix: " + _MIX[mode] + after
    return re.sub(_MARK, lambda _: next(quoted), text)
