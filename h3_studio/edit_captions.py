"""Re-time existing SRT tracks across frame-accurate, hard-cut video edits."""
from __future__ import annotations

import math

from . import config, postprocess


def _ms(frame: int) -> int:
    return round(frame * 1000 / config.FPS)


def _captions(clip: dict, cursor: int):
    source = postprocess._text(clip.get("srt", ""))
    if not source:
        return
    source.encode("utf-8")
    normalized = postprocess.output_srt(source, clip["duration"])
    start, end = clip["start"], clip["end"]
    first, last = _ms(start), _ms(end)
    left, right = _ms(cursor), _ms(cursor + end - start)
    shift = _ms(cursor - start)
    # The same cut may round to a different millisecond on the two timelines.
    # Map either exact boundary to its new frame, then shift interior timecodes.
    for block in normalized.rstrip("\n").split("\n\n"):
        _, timing, text = block.split("\n", 2)
        parts = postprocess._TIMING.fullmatch(timing).groups()
        a = postprocess._milliseconds(parts[:4])
        b = postprocess._milliseconds(parts[4:])
        if b <= first or a >= last:
            continue
        begin = left if a <= first else a + shift
        finish = right if b >= last else b + shift
        if begin < finish:
            yield begin, finish, text


def splice(clips: list[dict]) -> str:
    """Return an editable track without burning any text into the video."""
    cues = []
    cursor = size = 0
    for number, clip in enumerate(clips, 1):
        try:
            start, end, frames = clip["start"], clip["end"], clip["frames"]
            duration = clip["duration"]
            if (any(type(n) is not int for n in (start, end, frames)) or not 0 <= start < end <= frames
                    or type(duration) not in (float, int) or not math.isfinite(duration) or duration <= 0
                    or frames != max(1, round(duration * config.FPS))):
                raise ValueError("截取范围或视频时长无效。")
            for begin, finish, text in _captions(clip, cursor):
                cue = postprocess._cue(len(cues) + 1, begin, finish, text)
                size += len(cue) + bool(cues)
                if size > postprocess._MAX_TEXT:
                    raise ValueError("拼接后的字幕超过 10 万字符。")
                cues.append(cue)
            # Round only absolute frame positions, including clips with no captions.
            cursor += end - start
        except (KeyError, TypeError, OverflowError, UnicodeError, ValueError) as exc:
            reason = str(exc) if type(exc) is ValueError else "字幕内容或片段参数无效。"
            raise ValueError(f"第 {number} 段字幕无法合并。{reason}请检查原片或关闭「保留字幕」。") from exc
    return "\n".join(cues)
