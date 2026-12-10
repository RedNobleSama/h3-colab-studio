"""Media probing, thumbnails, frame extraction, and ffmpeg conform/concat."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from .config import AUDIO_EXT, FPS, IMAGE_EXT, VIDEO_EXT


def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    raise RuntimeError("未找到 ffmpeg，请先在系统中安装 ffmpeg。")


def ffprobe_exe() -> str:
    exe = shutil.which("ffprobe")
    if exe:
        return exe
    raise RuntimeError("未找到 ffprobe，请先在系统中安装 ffmpeg/ffprobe。")


def detect_kind(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    raise ValueError(f"不支持的文件格式：{ext or filename}")


def probe_media(path: Path, kind: str) -> dict[str, Any]:
    info: dict[str, Any] = {"width": None, "height": None, "duration": None, "has_audio": False}
    if kind == "image":
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            info["width"], info["height"] = im.size
        return info

    cmd = [
        ffprobe_exe(),
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout or "{}")
    fmt = data.get("format") or {}
    if fmt.get("duration"):
        try:
            info["duration"] = round(float(fmt["duration"]), 2)
        except ValueError:
            pass
    for stream in data.get("streams") or []:
        ctype = stream.get("codec_type")
        if ctype == "video" and info["width"] is None:
            info["width"] = stream.get("width")
            info["height"] = stream.get("height")
        elif ctype == "audio":
            info["has_audio"] = True
    return info


def make_thumbnail(src_path: Path, kind: str, dest_path: Path, max_side: int = 360) -> bool:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "image":
        with Image.open(src_path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((max_side, max_side))
            im.save(dest_path, format="JPEG", quality=85)
        return True
    if kind == "video":
        cmd = [
            ffmpeg_exe(), "-y", "-loglevel", "error",
            "-i", str(src_path),
            "-vf", f"thumbnail,scale='min({max_side},iw)':-2",
            "-frames:v", "1",
            str(dest_path),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True)
            return dest_path.is_file()
        except subprocess.CalledProcessError:
            # Fallback to very first frame
            cmd_fb = [
                ffmpeg_exe(), "-y", "-loglevel", "error",
                "-i", str(src_path),
                "-frames:v", "1",
                str(dest_path),
            ]
            subprocess.run(cmd_fb, check=False, capture_output=True)
            return dest_path.is_file()
    return False


def extract_last_frame(video_path: Path, dest_path: Path) -> Path:
    """Extract the last frame of a video clip as a PNG/JPEG image."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_exe(), "-y", "-loglevel", "error",
        "-sseof", "-0.2",
        "-i", str(video_path),
        "-update", "1",
        "-q:v", "2",
        str(dest_path),
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not dest_path.is_file():
        cmd_fb = [
            ffmpeg_exe(), "-y", "-loglevel", "error",
            "-i", str(video_path),
            "-frames:v", "1",
            "-q:v", "2",
            str(dest_path),
        ]
        subprocess.run(cmd_fb, check=True, capture_output=True)
    return dest_path


def extract_sparse_frames(video_path: Path, count: int = 8) -> tuple[float, list[tuple[float, Image.Image]]]:
    """Extract up to `count` evenly spaced frames from a video as (timestamp, PIL.Image)."""
    meta = probe_media(video_path, "video")
    duration = float(meta.get("duration") or 0.0)
    if duration <= 0:
        duration = 1.0
    n = max(1, count)
    timestamps = [round(duration * (i + 0.5) / n, 3) for i in range(n)]
    frames: list[tuple[float, Image.Image]] = []
    with tempfile.TemporaryDirectory(prefix="h3_frames_") as td:
        for idx, ts in enumerate(timestamps):
            out_img = Path(td) / f"f_{idx}.jpg"
            cmd = [
                ffmpeg_exe(), "-y", "-loglevel", "error",
                "-ss", str(ts),
                "-i", str(video_path),
                "-frames:v", "1",
                "-q:v", "3",
                str(out_img),
            ]
            subprocess.run(cmd, check=False, capture_output=True)
            if out_img.is_file():
                with Image.open(out_img) as im:
                    frames.append((ts, im.convert("RGB").copy()))
    return duration, frames


def pad_square(im: Image.Image, side: int) -> Image.Image:
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((side, side))
    canvas = Image.new("RGB", (side, side), "white")
    canvas.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
    return canvas


def conform_video(
    src_path: Path,
    dest_path: Path,
    width: int,
    height: int,
    has_audio: bool,
    tail: float | None = None,
) -> Path:
    """Re-encode (or extract tail of) video to 24fps, exact widthxheight, stereo 48kHz audio."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg_exe(), "-y", "-loglevel", "error"]
    if tail:
        cmd += ["-sseof", f"-{tail}"]
    cmd += ["-i", str(src_path)]
    if not has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    cmd += [
        "-vf",
        f"fps={FPS},scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1",
        "-map", "0:v:0",
        "-map", "0:a:0" if has_audio else "1:a:0",
        "-shortest",
        "-c:v", "libx264", "-crf", "12", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        str(dest_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return dest_path


def join_clips(first_path: Path, second_path: Path, dest_path: Path) -> Path:
    """Concatenate source clip and generated extension clip into a single MP4."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_exe(), "-y", "-loglevel", "error",
        "-i", str(first_path),
        "-i", str(second_path),
        "-filter_complex",
        "[0:a]aresample=48000,aformat=channel_layouts=stereo[a0];"
        "[1:a]aresample=48000,aformat=channel_layouts=stereo[a1];"
        "[0:v][a0][1:v][a1]concat=n=2:v=1:a=1[v][a]",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-crf", "17", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
        str(dest_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return dest_path
