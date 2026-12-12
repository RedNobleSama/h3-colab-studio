"""Media probing, thumbnails, frame extraction, and ffmpeg conform/concat."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
from fractions import Fraction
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


def _duration(info: dict[str, Any]) -> float | None:
    """Preserve stream timing until the caller rounds to the target frame rate."""
    try:
        seconds = float(int(info["duration_ts"]) * Fraction(info["time_base"]))
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        try:
            seconds = float(info["duration"])
        except (KeyError, TypeError, ValueError):
            return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def managed_file(root: Path, name: str, extensions: set[str]) -> Path:
    """Resolve an existing library/output basename, excluding external paths and symlinks."""
    if not isinstance(name, str) or Path(name).name != name or "\\" in name or Path(name).suffix.lower() not in extensions:
        raise ValueError("请选择本机已保存的视频或音频。")
    path = root / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("视频或音频文件不存在，请刷新后重试。")
    return path


def _rate(value: str | None) -> float:
    try:
        return float(Fraction(value or "0"))
    except (ValueError, ZeroDivisionError, OverflowError):
        return 0.0


def probe_media(path: Path, kind: str, *, timing: bool = False) -> dict[str, Any]:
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
    info["duration"] = _duration(data.get("format") or {})
    for stream in data.get("streams") or []:
        ctype = stream.get("codec_type")
        if ctype == "video" and info["width"] is None and not (stream.get("disposition") or {}).get("attached_pic"):
            info["width"] = stream.get("width")
            info["height"] = stream.get("height")
            if kind == "video":
                # A longer audio track should not turn into frozen frames at the cut.
                info["duration"] = _duration(stream) or info["duration"]
                if timing:
                    nominal = _rate(stream.get("r_frame_rate"))
                    avg = _rate(stream.get("avg_frame_rate"))
                    rotation = next((s["rotation"] for s in stream.get("side_data_list", []) if "rotation" in s), 0)
                    info.update(fps=avg or nominal, nominal_fps=nominal, rotation=rotation % 360)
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
    with tempfile.TemporaryDirectory(dir=dest_path.parent, prefix=".h3-frame-") as td:
        frame = Path(td) / dest_path.name
        # An audio tail or a long last frame can make an end-relative seek
        # return no video. Decode through EOF on retry, keeping only the last image.
        for seek in (["-sseof", "-0.2"], []):
            frame.unlink(missing_ok=True)
            cmd = [
                ffmpeg_exe(), "-nostdin", "-y", "-loglevel", "error", *seek,
                "-i", str(video_path), "-map", "0:v:0", "-fps_mode", "passthrough",
                "-update", "1", "-q:v", "2", str(frame),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and frame.is_file() and frame.stat().st_size:
                frame.replace(dest_path)
                return dest_path
        raise RuntimeError(f"无法提取视频尾帧：{res.stderr.strip()[-500:] or '视频没有可用画面'}")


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
    cmd = [ffmpeg_exe(), "-nostdin", "-y", "-loglevel", "error"]
    if tail:
        duration = probe_media(src_path, "video")["duration"]
        if duration:
            cmd += ["-ss", str(max(0, duration - tail))]
        else:
            cmd += ["-sseof", f"-{tail}"]
    cmd += ["-i", str(src_path)]
    if not has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    else:
        # Keep the entire picture when the source audio ends before the video.
        cmd += ["-af", "aresample=48000:first_pts=0,apad"]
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


def join_segments(paths: list[Path], frames: list[int], dest_path: Path, width: int, height: int) -> Path:
    """Conform, trim or pad each segment and encode the entire timeline once."""
    return _encode_segments(paths, frames, dest_path, width, height)


def make_segment_tail(
    src_path: Path, dest_path: Path, frames: int, width: int, height: int, tail_seconds: float
) -> Path:
    """Extract the motion context ending at the same frame used in the final cut."""
    if not math.isfinite(tail_seconds) or tail_seconds <= 0:
        raise ValueError("运动上下文时长必须大于 0。")
    return _encode_segments(
        [src_path], [frames], dest_path, width, height, tail_frames=max(1, round(tail_seconds * FPS))
    )


def _encode_segments(
    paths: list[Path], frames: list[int], dest_path: Path, width: int, height: int, *, tail_frames: int | None = None
) -> Path:
    if not paths or len(paths) != len(frames):
        raise ValueError("请为每段视频指定对应的目标帧数。")
    if any(type(n) is not int or n < 1 for n in frames):
        raise ValueError("每段视频的目标帧数必须是正整数。")
    if any(type(n) is not int or n < 2 or n % 2 for n in (width, height)):
        raise ValueError("输出宽度和高度必须是正偶数。")

    cmd = [ffmpeg_exe(), "-nostdin", "-y", "-loglevel", "error", "-xerror", "-filter_complex_threads", "2"]
    filters: list[str] = []
    total_frames = 0
    for i, (path, count) in enumerate(zip(paths, frames)):
        if not path.is_file():
            raise ValueError(f"第 {i + 1} 段视频不存在：{path.name}")
        try:
            info = probe_media(path, "video")
        except subprocess.CalledProcessError as exc:
            raise ValueError(f"无法读取第 {i + 1} 段视频 {path.name}：{exc.stderr.strip()[-500:]}") from exc
        if not info["width"]:
            raise ValueError(f"第 {i + 1} 段素材没有视频轨道：{path.name}")

        # Limit decoder threads per input so a long timeline does not create
        # a separate CPU-sized thread pool for every clip.
        cmd += ["-threads", "1", "-i", str(path)]
        start = max(0, count - tail_frames) if tail_frames else 0
        total_frames += count - start
        filters.append(
            f"[{i}:v:0]setpts=PTS-STARTPTS,fps={FPS}:eof_action=pass,"
            f"tpad=stop_mode=clone:stop={count},trim=start_frame={start}:end_frame={count},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,format=yuv420p[v{i}]"
        )
        start_sample = start * 48000 // FPS
        samples = count * 48000 // FPS
        if info["has_audio"]:
            audio = f"[{i}:a:0]aresample=48000:first_pts=0,apad=whole_len={samples}"
        else:
            audio = "anullsrc=r=48000:cl=stereo"
        filters.append(
            f"{audio},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=start_sample={start_sample}:end_sample={samples},asetpts=N/SR/TB[a{i}]"
        )

    # Reset timestamps after concat to avoid rounding drift at segment boundaries.
    videos = "".join(f"[v{i}]" for i in range(len(paths)))
    audios = "".join(f"[a{i}]" for i in range(len(paths)))
    filters += [
        f"{videos}concat=n={len(paths)}:v=1:a=0,settb=1/{FPS},setpts=N[v]",
        f"{audios}concat=n={len(paths)}:v=0:a=1,asettb=1/48000,asetpts=N[a]",
    ]
    cmd += [
        "-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]",
        "-r", str(FPS), "-c:v", "libx264", "-crf", "12" if tail_frames else "17",
        "-preset", "veryfast", "-threads:v", "4",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-movie_timescale", "48000", "-movflags", "+faststart",
    ]

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest_path.parent, prefix=".h3-join-") as td:
        output = Path(td) / "joined.mp4"
        try:
            subprocess.run([*cmd, str(output)], check=True, capture_output=True, text=True)
            result = subprocess.run([
                ffprobe_exe(), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=nb_frames",
                "-of", "default=nw=1:nk=1", str(output),
            ], check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f"视频分段拼接失败：{exc.stderr.strip()[-800:] or '请检查媒体文件'}") from exc
        actual = result.stdout.strip()
        if actual != str(total_frames):
            raise RuntimeError(f"处理后帧数不符，预期 {total_frames} 帧，实际 {actual or '未知'} 帧。")
        output.replace(dest_path)
    return dest_path
