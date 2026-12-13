"""Read-only, local stills from pending and completed timeline cuts."""
from __future__ import annotations

import functools
import io
from pathlib import Path
import subprocess

from PIL import Image, ImageDraw, ImageFont

from . import config, media, storyboard


@functools.lru_cache(maxsize=24)
def _jpeg(path: Path, frame: int, width: int, height: int, identity: tuple[int, ...]) -> bytes:
    # Decode on the timeline grid. Seeking from EOF could expose discarded H3 padding.
    # identity invalidates the small in-memory cache on replacement or re-download.
    filters = media.segment_video_filter(frame, frame + 1, width, height)
    if max(width, height) > 640:
        filters += ",scale=640:640:force_original_aspect_ratio=decrease:force_divisible_by=2"
    cmd = [
        media.ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
        "-format_whitelist", "mov,matroska,webm,avi", "-threads", "2", "-filter_threads", "1",
        "-i", str(path), "-map", "0:V:0", "-an", "-sn", "-dn", "-vf", filters,
        "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3", "-threads:v", "1", "-f", "image2pipe", "pipe:1",
    ]
    data = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20).stdout
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise ValueError("找不到对应的剪辑帧，请检查视频长度。")
    return data


def render(job: dict, index: int, filename: str, slot: str) -> bytes:
    """Read only the selected take or its retained neighbors in this review."""
    parts = job.get("segments")
    if (not job.get("segmented") or job.get("status") != "review" or not isinstance(parts, list)
            or type(index) is not int or index != job.get("segment_index") or not 0 <= index < len(parts)
            or slot not in ("previous", "start", "end", "next")):
        raise ValueError("只能查看当前待审核分段的衔接画面。")
    part = parts[index]
    take = next((take for take in [part, *part.get("versions", [])] if take.get("file") == filename), None)
    if not isinstance(filename, str) or not filename or not take:
        raise ValueError("未找到选中的分段版本，请刷新后重试。")
    path = media.managed_file(config.OUTPUTS_DIR, filename, config.VIDEO_EXT)
    if slot == "previous":
        if index:
            part = parts[index - 1]
            path = media.managed_file(config.OUTPUTS_DIR, part.get("file"), config.VIDEO_EXT)
        else:
            part = job.get("extend") or {}
            source_id = part.get("source_id")
            if not source_id:
                raise ValueError("首段没有上一段画面。")
            source = next((a for a in config.load_json(config.ASSETS_PATH, [])
                           if a.get("id") == source_id and a.get("kind") == "video"), {})
            path = media.managed_file(config.LIBRARY_DIR, source.get("file"), config.VIDEO_EXT)
    elif slot == "next":
        if (not (job.get("retake_only") is True or job.get("repair_existing")) or index + 1 >= len(parts)
                or not isinstance(parts[index + 1], dict)):
            raise ValueError("当前审核没有保留的下一段画面。")
        part = parts[index + 1]
        path = media.managed_file(config.OUTPUTS_DIR, part.get("file"), config.VIDEO_EXT)
    count, width, height = part.get("frames"), job.get("width"), job.get("height")
    if job.get("single_take") and slot in ("start", "end"):
        count = take.get("output_frames", count)
    if (type(count) is not int or count < 1
            or any(type(n) is not int or n < 2 or n % 2 for n in (width, height))):
        raise ValueError("分段尺寸或帧数无效。")
    return _still(path, 0 if slot in ("start", "next") else count - 1, width, height)


def _still(path: Path, frame: int, width: int, height: int) -> bytes:
    try:
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        return _jpeg(path, frame, width, height, identity)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        raise ValueError("无法读取衔接画面，请检查分段视频和本地 FFmpeg。") from None


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow 10.0 has only the built-in fixed-size font.
        return ImageFont.load_default()


def _sheet_inputs(job: dict) -> tuple[int, int, int, list[tuple[Path, int]]]:
    parts = job.get("segments")
    if (job.get("segmented") is not True or job.get("status") != "done" or not isinstance(parts, list)
            or not 2 <= len(parts) <= len(storyboard.plan_frames(config.MAX_VIDEO_SECONDS))):
        raise ValueError("只能查看已完成分段任务的衔接总览。")
    width, height = job.get("width"), job.get("height")
    if (any(type(n) is not int or not 2 <= n <= 4096 or n % 2 for n in (width, height))
            or max(width, height) > 8 * min(width, height)):
        raise ValueError("分段画面尺寸无效。")

    # Validate the entire selection before decoding anything. The extension
    # only offsets the clock. It may no longer exist in the user's library.
    source = job.get("extend")
    elapsed = 0
    if source is not None:
        elapsed = source.get("frames") if isinstance(source, dict) else None
        if type(elapsed) is not int or not 1 <= elapsed < 2**31:
            raise ValueError("延伸原片帧数无效。")
    clips = []
    for part in parts:
        count = part.get("frames") if isinstance(part, dict) else None
        if type(count) is not int or not 1 <= count <= 15 * config.FPS:
            raise ValueError("分段帧数无效。")
        clips.append((media.managed_file(config.OUTPUTS_DIR, part.get("file"), config.VIDEO_EXT), count))
    return width, height, elapsed, clips


def sheet(job: dict) -> bytes:
    """Pair the chosen out/in frames of each generated cut, in timeline order."""
    width, height, elapsed, clips = _sheet_inputs(job)
    # Fit the full image on either side of a narrow gutter, including portrait
    # jobs. At most ten rows of 480 px thumbnails for a 150 second film.
    scale = 480 / max(width, height)
    w, h = round(width * scale), round(height * scale)
    column = max(232, w)
    rows = len(clips) - 1
    canvas = Image.new("RGB", (2 * column + 60, 72 + rows * (h + 68)), "#0d161b")
    draw = ImageDraw.Draw(canvas)
    title, label, clock = _font(22), _font(17), _font(19)

    def caption(x, y, text, color, font, align="left"):
        # Pillow's fallback bitmap font ignores anchors. Align both kinds by
        # measured bounds so the right-hand labels always remain on the sheet.
        a, b, c, d = draw.textbbox((0, 0), text, font=font)
        offset = {"left": a, "center": (a + c) // 2, "right": c}[align]
        draw.text((x - offset, y - (b + d) // 2), text, color, font=font)

    accent = "#68e6cc"
    draw.rounded_rectangle((24, 20, 29, 44), radius=2, fill=accent)
    caption(42, 32, "H3   /   CUT REVIEW", "#f1f6f8", title)
    caption(canvas.width - 24, 32, f"{rows} CUT{'S' if rows > 1 else ''}   /   {config.FPS} FPS",
            "#a4b8c1", label, "right")

    for i, ((left, count), (right, _)) in enumerate(zip(clips, clips[1:])):
        elapsed += count
        minutes, ms = divmod(round(elapsed * 1000 / config.FPS), 60_000)
        timestamp = f"{minutes:02d}:{ms // 1000:02d}.{ms % 1000:03d}"
        mid, y = canvas.width // 2, 64 + i * (h + 68)
        draw.line((24, y, canvas.width - 24, y), fill="#29404a")
        caption(24, y + 26, f"{i + 1:02d}   END", "#dce9ed", label)
        caption(canvas.width - 24, y + 26, f"{i + 2:02d}   START", "#dce9ed", label, "right")
        draw.rounded_rectangle((mid - 82, y + 9, mid + 82, y + 43), radius=8, fill="#163834")
        caption(mid, y + 26, timestamp, accent, clock, "center")
        for side, (path, frame) in enumerate(((left, count - 1), (right, 0))):
            x = 24 + side * (column + 12) + (column - w) // 2
            try:
                with Image.open(io.BytesIO(_still(path, frame, width, height))) as still:
                    canvas.paste(still.resize((w, h), Image.Resampling.LANCZOS), (x, y + 52))
            except OSError:
                raise ValueError("无法读取衔接画面，请检查分段视频。") from None

    output = io.BytesIO()
    canvas.save(output, format="JPEG", quality=92, subsampling=0)
    return output.getvalue()
