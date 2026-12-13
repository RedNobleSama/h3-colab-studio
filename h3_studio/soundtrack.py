"""Local first-track audio measurements and conservative, sample-preserving filters."""
from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import media

MODES = ("original", "clean", "speech", "mute")


def filter_chain(mode: str) -> str:
    """Filter a single raw track, before gain and mixing. Never raise its overall level automatically."""
    if mode == "original":
        return "anull"
    if mode == "mute":
        return "volume=0"
    if mode == "clean":
        filters = "highpass=f=110:p=2,bass=f=160:g=-5:t=q:w=0.707"
    elif mode == "speech":
        filters = "highpass=f=145:p=2,bass=f=220:g=-7:t=q:w=0.707,equalizer=f=2500:t=q:w=1:g=2"
    else:
        raise ValueError("请选择有效的原声处理方式。")
    # Disable makeup gain and compensate for lookahead, including on short previews.
    return "aformat=sample_fmts=dbl," + filters + ",alimiter=limit=0.8:attack=5:release=80:level=0:latency=1"


def _probe(path: Path) -> dict:
    try:
        if not path.is_file() or path.is_symlink():
            raise ValueError
        info = media.probe_media(path, "video", local_only=True)
        if not info["width"] or not info["duration"]:
            raise ValueError
        return info
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ValueError("无法读取本地视频，请检查成片和 ffprobe。") from exc


def _band(name: str, hz: int) -> str:
    # Two biquads form a fourth-order Butterworth low-pass. Compare channel
    # energies, never a mono downmix which can cancel anti-phase wind noise.
    return (f"[{name}]lowpass=f={hz}:t=q:w=0.541196,lowpass=f={hz}:t=q:w=1.306563,"
            f"astats@{name}=measure_perchannel=none:measure_overall=RMS_level,anullsink")


def _measure(path: Path, seconds: float) -> dict[str, float]:
    graph = ("[0:a:0]aformat=sample_fmts=dbl,asplit=3[raw][low][sub];"
             "[raw]astats@full=measure_perchannel=none:measure_overall=RMS_level,"
             "ebur128=peak=true:framelog=verbose[out];" + _band("low", 500) + ";" + _band("sub", 125))
    try:
        cmd = [media.ffmpeg_exe(), "-hide_banner", "-nostdin", "-nostats", "-xerror", "-v", "info",
               "-filter_complex_threads", "1", "-threads", "2", *media.LOCAL_MEDIA_OPTIONS,
               "-t", f"{seconds:.6f}", "-i", str(path), "-filter_complex", graph,
               "-map", "[out]", "-f", "null", "-"]
        log = subprocess.run(cmd, check=True, capture_output=True, timeout=180).stderr.decode(errors="replace")
        # Some FFmpeg releases also print an empty summary before processing.
        results = dict(re.findall(r"astats@(full|low|sub) [^\n]*?RMS level dB:\s*(\S+)", log))
        summary = log.rsplit("Summary:", 1)[-1]
        results["loudness"] = re.findall(r"\bI:\s*(\S+) LUFS", summary)[-1]
        results["peak"] = re.findall(r"\bPeak:\s*(\S+) dBFS", summary)[-1]
        values = {key: float(results[key]) for key in ("full", "low", "sub", "loudness", "peak")}
        if any(math.isnan(v) or v == math.inf for v in values.values()):
            raise ValueError
        return values
    except (IndexError, KeyError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ValueError("无法测量原声，请检查音轨和 FFmpeg 的 astats、ebur128 滤镜。") from exc


def analyze(source: Path, *, duration: float | None = None) -> dict:
    """Measure the visible portion of a shot. Bass is a listening cue, not proof of noise."""
    info = _probe(source)
    seconds = info["duration"]
    if duration is not None:
        if type(duration) not in (float, int) or not 0 < duration < math.inf:
            raise ValueError("请提供有效的原声检查时长。")
        seconds = min(seconds, duration)
    warnings = []
    report = dict(has_audio=info["has_audio"], low_percent=None, sub_percent=None, low_dbfs=None,
                  sub_dbfs=None, peak_dbfs=None, loudness_lufs=None, warnings=warnings,
                  recommended="original", summary="视频没有音轨。")
    if not info["has_audio"]:
        return report

    db = _measure(source, seconds)
    if db["full"] == -math.inf:
        report["summary"] = "有音轨，检测范围内为静音。"
        return report

    def percent(band: str) -> float:
        return round(100 * 10 ** (min(0, db[band] - db["full"]) / 10), 1)

    def level(band: str) -> float | None:
        return round(db[band], 1) if math.isfinite(db[band]) else None

    low, sub = percent("low"), percent("sub")
    # A loud male voice alone can concentrate energy below 500 Hz. Require
    # substantial energy below 125 Hz too, and ignore nearly silent beds.
    if db["full"] >= -40 and low >= 80 and sub >= 35:
        warnings.append("低频能量集中，可能有风噪或轰鸣。请试听确认是否需要保留现场低音。")
    if db["peak"] >= -1:
        warnings.append("真峰值接近或超过满刻度，存在失真风险。")
    report.update(low_percent=low, sub_percent=sub, low_dbfs=level("low"), sub_dbfs=level("sub"),
                  peak_dbfs=level("peak"),
                  loudness_lufs=db["loudness"] if db["loudness"] > -70 else None,
                  recommended="clean" if warnings else "original",
                  summary="建议试听净化后的原声。" if warnings else "未检测到明显的低频轰鸣或峰值风险。")
    return report


def render(source: Path, dest: Path, mode: str) -> Path:
    """Publish a new MP4 only after verifying the copied picture and expected audio."""
    filters = filter_chain(mode)
    before = _probe(source)
    sound = before["has_audio"] and mode != "mute"
    if dest.exists() or dest.is_symlink():
        raise ValueError("原声处理需要新的输出文件，请勿覆盖原片或已有成片。")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".h3-sound-", dir=dest.parent) as folder:
            stage = Path(folder) / "filtered.mp4"
            cmd = [media.ffmpeg_exe(), "-v", "error", "-xerror", "-nostdin", "-filter_threads", "1",
                   *media.LOCAL_MEDIA_OPTIONS, "-i", str(source), "-map", "0:V:0", "-c:v", "copy"]
            if sound:
                cmd += ["-map", "0:a:0"]
                if mode == "original":
                    cmd += ["-c:a", "copy"]
                else:
                    cmd += ["-af", f"{filters},atrim=duration={before['duration']:.9f}",
                            "-c:a", "aac", "-b:a", "192k"]
            else:
                cmd += ["-an"]
            cmd += ["-movflags", "+faststart", str(stage)]
            subprocess.run(cmd, check=True, capture_output=True, timeout=600)
            after = _probe(stage)
            if (after["has_audio"] != sound or abs(after["duration"] - before["duration"]) > 0.01
                    or any(before[k] != after[k] for k in ("width", "height"))):
                raise ValueError("原声处理后的视频时长、尺寸或音轨与预期不符，未保存。")
            media.validate_video_output(stage)
            os.link(stage, dest)  # Atomic create, never overwrite a concurrent export.
        return dest
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ValueError("未能生成原声处理副本，请检查 FFmpeg、输出位置和磁盘空间。") from exc
