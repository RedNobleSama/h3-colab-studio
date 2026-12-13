"""Render the local editor's half-open, 24 fps frame ranges."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from .config import FPS
from .media import LOCAL_MEDIA_OPTIONS, ffmpeg_exe, ffprobe_exe

_RATE = 48_000
_SAMPLES = _RATE // FPS
Progress = Callable[[int], None]


def _fit(width: int, height: int, fit: str) -> str:
    # FFmpeg autorotates first. Use the resulting display aspect ratio, including
    # non-square pixels. Crop before scaling to bound memory for panoramic inputs.
    if fit == "cover":
        return (
            f"crop=w='max(1,min(iw,round(iw*{width}/{height}/dar)))':"
            f"h='max(1,min(ih,round(ih*dar*{height}/{width})))':exact=1,"
            f"scale={width}:{height},setsar=1,format=yuv420p"
        )
    if fit == "contain":
        return (
            f"scale=w='max(2,min({width},2*round({height}*dar/2)))':"
            f"h='max(2,min({height},2*round({width}/dar/2)))',setsar=1,format=yuv420p,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black"
        )
    raise ValueError("请选择完整显示或居中裁满。")


def run_command(cmd: list[str], timeout: int, progress: Progress | None, frames: int = 0,
                *, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Poll even when decoding is stalled. A cancellation must reap the child before cleanup."""
    if progress is None:
        return subprocess.run(cmd, check=True, capture_output=True, timeout=timeout, cwd=cwd, stdin=subprocess.DEVNULL)
    progress(1 if frames else 96)
    if frames:
        stats = Path(cmd[-1]).with_name("progress.txt")
        if cwd is not None and not stats.is_absolute():
            stats = cwd.resolve() / stats
        cmd = [cmd[0], "-progress", str(stats), *cmd[1:]]
    with subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        deadline = time.monotonic() + timeout
        percent = 1 if frames else 96
        try:
            while True:
                try:
                    stdout, stderr = proc.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise
                    if frames and stats.is_file():
                        # FFmpeg writes key/value blocks. Ignore a partially written final line.
                        with stats.open("rb") as stream:
                            stream.seek(max(0, stats.stat().st_size - 2048))
                            for line in stream:
                                if line.startswith(b"frame=") and line.endswith(b"\n") and line[6:].strip().isdigit():
                                    percent = max(percent, min(95, int(line[6:]) * 95 // frames))
                    progress(percent)
        except BaseException:
            proc.kill()
            proc.communicate()
            raise
    result = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    result.check_returncode()
    progress(95 if frames else 98)
    return result


def _verify(path: Path, frames: int, audio: bool, progress: Progress | None = None) -> None:
    # Count decoded frames. A container's duration can include an audio tail.
    result = run_command([
        ffprobe_exe(), "-v", "error", *LOCAL_MEDIA_OPTIONS, "-threads", "2", "-count_frames",
        "-show_entries", "stream=codec_type,nb_read_frames,time_base,duration_ts,sample_rate",
        "-of", "json", str(path),
    ], 600, progress)
    streams = {s["codec_type"]: s for s in json.loads(result.stdout)["streams"]}
    actual = streams.get("video", {}).get("nb_read_frames")
    if result.stderr.strip() or actual != str(frames):
        raise ValueError(f"剪辑成片解码校验失败，预期 {frames} 帧，实际 {actual or '未知'} 帧，请检查素材。")
    track = streams.get("audio")
    if bool(track) != audio or (track and (
        int(track.get("nb_read_frames", 0)) < 1 or track.get("sample_rate") != str(_RATE)
        or track.get("time_base") != f"1/{_RATE}" or track.get("duration_ts") != frames * _SAMPLES
    )):
        raise ValueError("剪辑成片音轨缺失或时长不符，请检查素材音频。")


def render(clips: list[dict], dest: Path, width: int, height: int, fit: str, *, progress: Progress | None = None) -> None:
    """Encode a validated timeline and publish only a verified, new MP4."""
    if not 1 <= len(clips) <= 16:
        raise ValueError("请选取 1 到 16 段视频。")
    if any(type(n) is not int or n < 2 or n % 2 for n in (width, height)):
        raise ValueError("输出宽度和高度必须是正偶数。")
    if dest.exists():
        raise FileExistsError("输出文件已存在。")
    layout = _fit(width, height, fit)
    audio = any(c["has_audio"] and not c["muted"] for c in clips)
    cmd = [ffmpeg_exe(), "-nostdin", "-n", "-v", "error", "-xerror", "-filter_complex_threads", "2"]
    graph = []
    frames = 0
    for i, clip in enumerate(clips):
        path = clip["path"]
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"找不到第 {i + 1} 段视频。")
        start, end = clip["start"], clip["end"]
        if not 0 <= start < end <= clip["frames"]:
            raise ValueError(f"第 {i + 1} 段的裁剪范围无效。")
        frames += end - start
        if frames > 600 * FPS:
            raise ValueError("剪辑总时长不能超过 10 分钟。")
        cmd += [*LOCAL_MEDIA_OPTIONS, "-threads", "1", "-i", str(path)]
        graph.append(
            f"[{i}:V:0]setpts=PTS-STARTPTS,fps={FPS}:eof_action=pass,"
            f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,{layout}[v{i}]"
        )
        if audio:
            if clip["has_audio"] and not clip["muted"]:
                source = f"[{i}:a:0]aresample={_RATE}:first_pts=0,apad=whole_len={end * _SAMPLES}"
            else:
                source = f"anullsrc=r={_RATE}:cl=stereo"
                start, end = 0, end - start
            graph.append(
                f"{source},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=start_sample={start * _SAMPLES}:end_sample={end * _SAMPLES},asetpts=N/SR/TB[a{i}]"
            )

    # Reset the two clocks independently. Concat's microsecond time base would
    # otherwise introduce rounding errors at cuts, especially for single frames.
    n = len(clips)
    videos = "".join(f"[v{i}]" for i in range(n))
    graph.append(f"{videos}concat=n={n}:v=1:a=0,settb=1/{FPS},setpts=N[v]")
    if audio:
        audios = "".join(f"[a{i}]" for i in range(n))
        graph.append(f"{audios}concat=n={n}:v=0:a=1,asettb=1/{_RATE},asetpts=N[a]")
    cmd += [
        "-filter_complex", ";".join(graph), "-map", "[v]", "-map_metadata", "-1", "-map_chapters", "-1",
        "-r", str(FPS), "-c:v", "libx264", "-threads:v", "4", "-crf", "17", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-movie_timescale", str(_RATE), "-movflags", "+faststart",
    ]
    if audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-ar", str(_RATE), "-ac", "2", "-b:a", "192k"]
    else:
        cmd += ["-an"]

    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".h3-edit-") as td:
        output = Path(td) / "edit.mp4"
        try:
            run_command([*cmd, str(output)], 1800, progress, frames)
            _verify(output, frames, audio, progress)
        except subprocess.CalledProcessError as exc:
            # The server returns the exception text to the client. Keep local
            # paths and untrusted file metadata from FFmpeg out of that text.
            raise ValueError("剪辑失败，请检查视频和音轨能否正常播放，以及输出目录的剩余空间。") from exc
        except subprocess.TimeoutExpired as exc:
            raise ValueError("剪辑处理超时，请缩短片段或降低分辨率。") from exc
        os.link(output, dest)
