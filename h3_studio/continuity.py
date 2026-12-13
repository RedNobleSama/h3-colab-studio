"""Conservative, local checks on the portion of each generated segment used in the cut."""
from __future__ import annotations

import functools
import operator
from pathlib import Path
import subprocess
import time
from typing import NamedTuple

from . import media
from .config import FPS

# Keep the 24 fps time grid so a one-frame timing shift can still be matched.
# Compare movement every quarter-second on tiny YUV thumbnails. Chroma helps
# distinguish subjects and backgrounds with similar brightness.
_STEP = FPS // 4
_SIZE = 16 * 12 * 3 // 2
_LIMIT = 16 * FPS
_HISTORY = 12


class _Clip(NamedTuple):
    images: tuple[bytes, ...]
    motion: tuple[int, ...]


def _distance(a: bytes, b: bytes) -> float:
    return sum(map(abs, map(operator.sub, a, b))) / _SIZE


def _motion(a: bytes, b: bytes) -> int:
    """Separate rising/falling pixels. Ignore tiny differences from the codec."""
    rising = falling = 0
    for i, delta in enumerate(map(operator.sub, b, a)):
        if delta >= 4:
            rising |= 1 << i
        elif delta <= -4:
            falling |= 1 << i
    changes = rising << _SIZE | falling
    return changes if changes.bit_count() >= 5 else 0


@functools.lru_cache(maxsize=48)
def _sample(path: Path, count: int, identity: tuple[int, ...]) -> _Clip:
    # identity is part of the cache key. Never put decoded frames on disk or in jobs.json.
    cmd = [
        media.ffmpeg_exe(), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
        "-format_whitelist", "mov,matroska,webm,avi", "-threads", "2", "-filter_threads", "1",
        "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn",
        "-vf", f"setpts=PTS-STARTPTS,fps={FPS}:eof_action=pass,scale=16:12:flags=area,format=yuv420p",
        "-frames:v", str(count), "-threads", "1", "-f", "rawvideo", "pipe:1",
    ]
    data = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8).stdout
    if len(data) % _SIZE or not 2 * FPS * _SIZE <= len(data) <= count * _SIZE:
        raise ValueError("insufficient video samples")
    images = tuple(data[i:i + _SIZE] for i in range(0, len(data), _SIZE))
    return _Clip(images, tuple(_motion(a, b) for a, b in zip(images, images[_STEP:])))


def _read(path: Path, frames: int) -> _Clip | None:
    try:
        if type(frames) is not int or frames < FPS * 2 or path.is_symlink() or not path.is_file():
            return None
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        return _sample(path.absolute(), min(frames, _LIMIT), identity)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None


def _freeze(clip: _Clip) -> dict | None:
    # Compare with the start of the run, not just the adjacent frame. A slow
    # pan accumulates movement and is not a frozen image.
    images = clip.images
    start = 0
    longest = (0, 0)
    for i in range(_STEP, len(images), _STEP):
        if _distance(images[start], images[i]) > 0.45:
            start = i
        elif i - start > longest[1]:
            longest = start, i - start
    begin, length = longest
    if length < max(2.5 * FPS, len(images) / 5):
        return None
    seconds = length / FPS
    return dict(available=True, kind="freeze", start_seconds=begin / FPS, seconds=seconds,
                warning=f"从约 {begin / FPS:.2f} 秒起画面近乎不动，持续约 {seconds:.1f} 秒。请检查是否卡帧。")


def _match(a: _Clip, b: _Clip, *, loop=False) -> dict | None:
    """Look for aligned movement in the overlap, then verify the pictures themselves."""
    n, m = len(a.images), len(b.images)
    minimum = max(2 * FPS, round(min(n, m) * 0.6))
    shifts = (range(3 * _STEP, n // 2 + 1) if loop
              else sorted(range(minimum - n, m - minimum + 1), key=abs))
    best = None
    best_score = 0.0
    for shift in shifts:
        start, stop = max(0, -shift), min(n, m - shift)
        probes = range(start, stop - _STEP, _STEP)
        active = matched = 0
        patterns = set()
        for i in probes:
            x, y = a.motion[i], b.motion[i + shift]
            if x or y:
                active += 1
                # Require similar movement in the same regions and direction.
                if 2 * (x & y).bit_count() >= 0.68 * (x.bit_count() + y.bit_count()):
                    matched += 1
                    patterns.add(x)
        if active < max(4, len(probes) / 3) or matched < 0.8 * active or len(patterns) < 3:
            continue
        distance = sum(_distance(a.images[i], b.images[i + shift]) for i in probes) / len(probes)
        if distance > 4:
            continue
        if loop:
            # A cycle must leave a pose and come back. Reject persistent slow
            # movement that also looks similar at half of the candidate period.
            halfway = sum(_distance(a.images[i], a.images[i + shift // 2]) for i in probes) / len(probes)
            if halfway < 2 * distance + 1:
                continue
        score = matched / active - distance / 20
        if score > best_score:
            best_score = score
            best = {"seconds": round((stop - start) / FPS, 2), "shift": shift}
    return best


def _jump(previous: _Clip, frames: int, current: _Clip) -> bool:
    """Test an abrupt, persistent visual change at the retained cut."""
    # The join can clone the last frame of a slightly short render. Never
    # compare a truncated decode or our sampling limit as if it were the cut.
    if frames > _LIMIT or frames - len(previous.images) > media._MAX_PAD_FRAMES:
        return False
    left, right = previous.images[-_STEP - 1:], current.images[:_STEP + 1]
    jump = _distance(left[-1], right[0])
    if jump < 24:
        return False
    # A pan or a flash can also change most pixels. Require a much larger
    # change than the nearby motion and separation lasting a quarter second.
    for side in (left, right):
        if any(3 * _distance(a, b) >= jump for a, b in zip(side, side[1:])):
            return False
    return all(_distance(a, b) >= 0.65 * jump for a, b in (
        (left[0], right[0]), (left[-1], right[-1]), (left[0], right[-1]),
    ))


def inspect_segment(path: Path, frames: int, previous: list[tuple[Path, int]], *, long_take: bool = False) -> dict:
    """Inspect a segment without modifying it. Prior clips are in timeline order."""
    current = _read(path, frames)
    clean = {"available": current is not None, "kind": "", "warning": ""}
    if current is None:
        return clean
    moving = sum(bool(m) for m in current.motion[::_STEP]) >= 4
    if moving and (frozen := _freeze(current)):
        return frozen

    # A still is not a freeze, but two different stills can reveal a jump.
    # Give the more specific repeat/loop warnings priority over a jump.
    if not moving and not long_take:
        return clean
    history = _HISTORY if moving else 1
    fallback = clean
    # Reuse earlier decodes in the same process and limit cold-cache work after restart.
    deadline = time.monotonic() + 4
    for idx in reversed(range(max(0, len(previous) - history), len(previous))):
        if time.monotonic() > deadline:
            break
        prior = _read(*previous[idx])
        if prior is None:
            continue
        if moving and (hit := _match(current, prior)):
            seconds = hit["seconds"]
            return dict(available=True, kind="repeat", seconds=seconds, previous_segment=idx + 1,
                        warning=f"约 {seconds:.1f} 秒的画面和动作与第 {idx + 1} 段高度相似，请检查是否重复。")
        if long_take and idx == len(previous) - 1 and _jump(prior, previous[idx][1], current):
            fallback = dict(available=True, kind="cut", previous_segment=idx + 1,
                            warning=f"与第 {idx + 1} 段衔接处疑似跳切，请对比上一段末帧和本段首帧。")
    if moving and (cycle := _match(current, current, loop=True)):
        period = round(cycle["shift"] / FPS, 2)
        return dict(available=True, kind="loop", period_seconds=period,
                    warning=f"画面和动作约每 {period:.2f} 秒重复一次，请检查是否出现循环。")
    return fallback
