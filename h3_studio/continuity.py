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
_MIN_OVERLAP = FPS // 2
_MAX_OVERLAP = 10 * FPS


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
def _sample(path: Path, count: int, identity: tuple[int, ...], start: int = 0) -> _Clip:
    # identity is part of the cache key. Never put decoded frames on disk or in jobs.json.
    # Seek to a whole second with preroll. Preserve the fractional time of
    # the first decoded image so the fps filter stays on the original grid.
    seek = max(0, start // FPS - 1)
    clock = f"fps={FPS}:start_time=0" if seek else f"setpts=PTS-STARTPTS,fps={FPS}"
    cmd = [
        media.ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror", *media.LOCAL_MEDIA_OPTIONS,
        "-threads", "2", "-filter_threads", "1", *(["-ss", str(seek)] if seek else []),
        "-i", str(path), "-map", "0:V:0", "-an", "-sn", "-dn",
        "-vf", f"{clock}:eof_action=pass,trim=start_frame={start - seek * FPS},"
               "setpts=PTS-STARTPTS,scale=16:12:flags=area,format=yuv420p",
        "-frames:v", str(count), "-threads", "1", "-f", "rawvideo", "pipe:1",
    ]
    data = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8).stdout
    if len(data) % _SIZE or not min(count, 2 * FPS) * _SIZE <= len(data) <= count * _SIZE:
        raise ValueError("insufficient video samples")
    images = tuple(data[i:i + _SIZE] for i in range(0, len(data), _SIZE))
    return _Clip(images, tuple(_motion(a, b) for a, b in zip(images, images[_STEP:])))


def _read(path: Path, frames: int, *, start: int | None = None) -> _Clip | None:
    try:
        minimum = FPS * 2 if start is None else _MIN_OVERLAP
        if type(frames) is not int or frames < minimum or path.is_symlink() or not path.is_file():
            return None
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        clip = _sample(path.absolute(), min(frames, _LIMIT), identity, start or 0)
        return clip if start is None or len(clip.images) == frames else None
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


def _motion_score(a: _Clip, b: _Clip, probes: range, shift: int, *, boundary: bool = False) -> float:
    """Require different movement patterns in the same regions and directions."""
    active = matched = 0
    patterns = set()
    threshold = 0.72 if boundary else 0.68
    for i in probes:
        x, y = a.motion[i], b.motion[i + shift]
        if x or y:
            active += 1
            if 2 * (x & y).bit_count() >= threshold * (x.bit_count() + y.bit_count()):
                matched += 1
                patterns.add(x)
    if active < max(4, len(probes) / 3) or len(patterns) < 3:
        return 0
    return matched / active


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
        motion = _motion_score(a, b, probes, shift)
        if motion < 0.8:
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
        score = motion - distance / 20
        if score > best_score:
            best_score = score
            best = {"seconds": round((stop - start) / FPS, 2), "shift": shift}
    return best


def _boundary(left: _Clip, right: _Clip) -> int:
    """Match only a suffix to a prefix, with enough movement to locate a unique cut."""
    size = min(len(left.images), len(right.images), _MAX_OVERLAP)
    reset = _distance(left.images[-1], right.images[0])
    if reset < 0.6:
        return 0
    candidates = []
    # Include two sub-threshold candidates so a shorter exact match doesn't
    # get rounded up to a less accurate half-second recommendation.
    for count in range(_MIN_OVERLAP - 2, size + 1):
        start = len(left.images) - count
        probes = range(0, count - _STEP, max(1, (count - _STEP) // 20))
        motion = _motion_score(right, left, probes, start, boundary=True)
        if motion < 0.85:
            continue
        # The aligned pictures must be much closer than pictures a quarter
        # second apart. A slow, uninterrupted pan doesn't restart at the cut.
        # Check every final frame to disambiguate adjacent offsets when the
        # 24 fps conversion has duplicated frames from e.g. a 12 fps source.
        checks = (*probes, *range(count - _STEP, count))
        error = sum(_distance(left.images[start + i], right.images[i]) for i in checks) / len(checks)
        contrast = sum(_distance(right.images[i], right.images[i + _STEP]) for i in probes) / len(probes)
        # An action can return near its starting pose. Accept a subtle cut
        # only with particularly close alignment across the whole sequence.
        close = motion >= 0.9 and error < 0.08 * contrast and reset > max(0.85, 3 * error)
        if error <= 3 and contrast > 1.5 * error + 0.6 and (reset > 0.25 * contrast or close):
            candidates.append((error, count))
    if not candidates:
        return 0
    error, count = min(candidates)
    # Similar matches at multiple offsets are ambiguous, e.g. a repeating dance move.
    if any(abs(k - count) > 2 and score < error * 1.5 + 0.4 for score, k in candidates):
        return 0
    return count if count >= _MIN_OVERLAP else 0


def boundary_overlap(left: Path, left_end: int, right: Path, right_start: int, limit: int) -> int | None:
    """Compare adjacent 24 fps selections. Return overlapping frames, zero, or None on read failure."""
    if any(type(n) is not int or n < 0 for n in (left_end, right_start, limit)):
        return None
    count = min(limit, left_end, _MAX_OVERLAP)
    if count < _MIN_OVERLAP:
        return 0
    a = _read(left, count, start=left_end - count)
    b = _read(right, count, start=right_start)
    if a is None or b is None:
        return None
    return _boundary(a, b)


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


def inspect_following(path: Path, frames: int, following: Path, following_frames: int,
                      *, long_take: bool = False) -> dict:
    """Compare only the new take's outgoing cut with the retained shot's start."""
    # Read the same range as inspect_segment so the new take stays cached.
    # A short render can have its final frame cloned at assembly. In that
    # case its last picture is known, but its exact motion overlap isn't.
    current = _read(path, frames)
    retained = _read(following, following_frames)
    if (current is None or retained is None
            or frames - len(current.images) > media._MAX_PAD_FRAMES
            or following_frames - len(retained.images) > media._MAX_PAD_FRAMES):
        return dict(available=False, kind="", warning="")
    if len(current.images) == frames and (overlap := _boundary(current, retained)):
        seconds = round(overlap / FPS, 3)
        return dict(available=True, kind="overlap", overlap_frames=overlap, seconds=seconds,
                    warning=f"本段末尾约 {seconds:g} 秒与下一段开头重复，请核对接缝。")
    if long_take and _jump(current, frames, retained):
        return dict(available=True, kind="cut", warning="与下一段衔接处疑似跳切，请对比本段末帧和下一段首帧。")
    return dict(available=len(current.images) == frames and len(retained.images) == following_frames,
                kind="", warning="")


def inspect_segment(path: Path, frames: int, previous: list[tuple[Path, int]], *, long_take: bool = False) -> dict:
    """Inspect a segment without modifying it. Prior clips are in timeline order."""
    current = _read(path, frames)
    clean = {"available": current is not None, "kind": "", "warning": ""}
    if current is None:
        return clean
    if len(current.images) != frames:
        clean["available"] = False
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
            clean["available"] = False
            break
        prior = _read(*previous[idx])
        if prior is None:
            clean["available"] = False
            continue
        if len(prior.images) != previous[idx][1]:
            clean["available"] = False
        hit = _match(current, prior) if moving else None
        if moving and idx == len(previous) - 1 and len(prior.images) == previous[idx][1]:
            overlap = _boundary(prior, current)
            # Prefer a precise short seam to an unrelated shifted match, but
            # preserve the existing report for complete or long repeats.
            if overlap and (not hit or (hit["shift"] and overlap < round(hit["seconds"] * FPS))):
                seconds = round(overlap / FPS, 3)
                return dict(available=True, kind="overlap", overlap_frames=overlap, seconds=seconds,
                            previous_segment=idx + 1,
                            warning=f"本段开头约 {seconds:g} 秒与第 {idx + 1} 段末尾重复，请核对接缝。")
        if hit:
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
