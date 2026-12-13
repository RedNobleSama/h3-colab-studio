"""Trim a local library reference into an independent audio or video asset."""
from __future__ import annotations

import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from . import config, jobs, media

MIN_SECONDS = 2
MAX_SECONDS = 15
_SAMPLE_RATE = 48000


def _range(req: dict) -> tuple[float, float]:
    if not isinstance(req, dict) or set(req) != {"start", "end"}:
        raise ValueError("请仅提供截取的开始和结束秒数。")
    start, end = req["start"], req["end"]
    if not all(type(n) in (int, float) and 0 <= n <= sys.float_info.max for n in (start, end)):
        raise ValueError("截取的开始和结束秒数须为非负数字。")
    if not MIN_SECONDS - 1e-9 <= end - start <= MAX_SECONDS + 1e-9:
        raise ValueError(f"截取时长须为 {MIN_SECONDS}–{MAX_SECONDS} 秒。")
    return start, end


def _encode(source: Path, out: Path, start: float, span: float, video: bool, audio: bool) -> None:
    # Round down to a whole frame or sample, so adding several clips cannot
    # silently put the total above the chosen reference budget.
    rate = config.FPS if video else _SAMPLE_RATE
    duration = math.floor((span + 1e-9) * rate) / rate
    samples = round(duration * _SAMPLE_RATE)
    cmd = [
        media.ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror",
        *media.LOCAL_MEDIA_OPTIONS, "-threads", "2", "-filter_threads", "2",
        "-ss", f"{start:.6f}", "-i", str(source), "-t", f"{duration:.6f}",
        "-map_metadata", "-1", "-map_chapters", "-1",
    ]
    if video:
        cmd += [
            "-map", "0:V:0", "-vf", f"fps={config.FPS}:start_time=0:eof_action=pass,"
            "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v", "libx264", "-threads:v", "4", "-crf", "17", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-movie_timescale", str(_SAMPLE_RATE),
        ]
    if audio:
        # Keep the audio aligned even when it ends before the picture. Audio
        # references may only need a short codec-delay correction at EOF.
        pad = f"whole_len={samples}" if video else "pad_dur=0.1"
        cmd += ["-map", "0:a:0", "-af",
                f"aresample={_SAMPLE_RATE}:first_pts=0,apad={pad},atrim=end_sample={samples}"]
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ac", "2"] if video else ["-c:a", "pcm_s16le"]
    subprocess.run([*cmd, str(out)], check=True, capture_output=True, timeout=600)

    info = media.probe_media(out, "video" if video else "audio")
    if (info["has_audio"] != audio or (video and not info["width"])
            or abs((info["duration"] or 0) - duration) > 1e-6):
        raise ValueError("截取结果不完整，请检查原素材或缩短范围。")


def trim(asset_id: str, req: dict) -> dict:
    """Return a new library entry; never modify the source or its bindings."""
    start, end = _range(req)
    asset = jobs.get_asset(asset_id)
    kind = asset.get("kind")
    if kind not in ("audio", "video"):
        raise ValueError("仅支持截取素材库中的音频和视频。")
    video = kind == "video"
    source = media.managed_file(config.LIBRARY_DIR, asset.get("file"), config.VIDEO_EXT if video else config.AUDIO_EXT)
    try:
        info = media.probe_media(source, kind, local_only=True)
        if not (info["width"] if video else info["has_audio"]) or not info["duration"]:
            raise ValueError("无法识别原素材的轨道或时长。")
        if end > info["duration"] + 1e-6:
            raise ValueError(f"截取范围超出原素材时长（{info['duration']:.3f} 秒）。")
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(asset.get("name") or source.name).stem[:36])
        name = f"{stem}_{start:g}-{end:g}s" + (".mp4" if video else ".wav")
        with tempfile.TemporaryDirectory(prefix="h3-trim-", dir=config.TMP_DIR) as tmp:
            out = Path(tmp) / name
            _encode(source, out, start, end - start, video, info["has_audio"])
            return jobs.add_asset_file(out)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("素材截取超时，请缩短范围或降低原素材分辨率。") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError("素材截取失败，请确认本机 FFmpeg 可读取原素材并编码该格式。") from exc
