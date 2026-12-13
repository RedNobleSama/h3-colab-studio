"""Read-only, local stills from the exact cuts being reviewed."""
from __future__ import annotations

import functools
from pathlib import Path
import subprocess

from . import config, media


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
    """A previous cut must belong to this timeline, a current take to the pending review."""
    parts = job.get("segments")
    if (not job.get("segmented") or job.get("status") != "review" or not isinstance(parts, list)
            or type(index) is not int or index != job.get("segment_index") or not 0 <= index < len(parts)
            or slot not in ("previous", "start", "end")):
        raise ValueError("只能查看当前待审核分段的衔接画面。")
    part = parts[index]
    if (not isinstance(filename, str) or not filename
            or not any(take.get("file") == filename for take in [part, *part.get("versions", [])])):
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
    count, width, height = part.get("frames"), job.get("width"), job.get("height")
    if (type(count) is not int or count < 1
            or any(type(n) is not int or n < 2 or n % 2 for n in (width, height))):
        raise ValueError("分段尺寸或帧数无效。")
    try:
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        return _jpeg(path, 0 if slot == "start" else count - 1, width, height, identity)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        raise ValueError("无法读取衔接画面，请检查分段视频和本地 FFmpeg。") from None
