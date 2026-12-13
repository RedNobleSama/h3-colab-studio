"""Local post-production. All inputs are managed asset/job IDs, never client paths."""
from __future__ import annotations

import array
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from . import config, edit_render, jobs, media, post_drafts, soundtrack

CANVASES = {
    "original": None, "portrait": (720, 1280), "landscape": (1280, 720),
    "portrait_hd": (1080, 1920), "landscape_hd": (1920, 1080), "square": (1080, 1080),
}
_MAX_TEXT = 100_000
_TIMESTAMP = r"(\d{2,3}):([0-5]\d):([0-5]\d)[,.](\d{3})"
_TIMING = re.compile(_TIMESTAMP + r"\s*-->\s*" + _TIMESTAMP)
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def _source(job_id: str):
    job = jobs._get_job(job_id)
    if job.get("status") != "done" or job.get("mode") in ("image", "training") or not job.get("local_file"):
        raise ValueError("仅已完成且下载到本地的视频可以进行后期处理。")
    path = media.managed_file(config.OUTPUTS_DIR, job["local_file"], config.VIDEO_EXT)
    return job, path


def _video(job_id: str):
    job, path = _source(job_id)
    try:
        info = media.probe_media(path, "video", timing=True, local_only=True)
    except subprocess.CalledProcessError as exc:
        raise ValueError("无法读取视频，请检查本地成品。") from exc
    if not info.get("width") or not info.get("duration"):
        raise ValueError("无法识别视频画面或时长。")
    return job, path, info


def _stamp(ms: int) -> str:
    seconds, milli = divmod(ms, 1000)
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02}:{minute:02}:{second:02},{milli:03}"


def _cue(index: int, start: int, end: int, text: str) -> str:
    return f"{index}\n{_stamp(start)} --> {_stamp(end)}\n{text}\n"


def _milliseconds(parts: tuple[str, ...]) -> int:
    h, m, s, ms = map(int, parts)
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def _text(value: Any) -> str:
    if not isinstance(value, str) or len(value) > _MAX_TEXT or "\x00" in value:
        raise ValueError("字幕应为不超过 10 万字符的纯文本。")
    return value.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()


def normalize_srt(text: str, duration: float, *, from_whisper: bool = False, tail_ms: int = 0) -> str:
    """Validate edited captions before embedding or returning a UTF-8 SRT download."""
    text = _text(text)
    if not text:
        raise ValueError("请先生成或填写字幕。")
    cues = []
    previous = 0
    limit = round(duration * 1000)
    for i, block in enumerate(re.split(r"\n[ \t]*\n+", text), 1):
        lines = block.strip().split("\n")
        if lines[0].strip().isdigit():
            lines.pop(0)
        timing = _TIMING.fullmatch(lines[0].strip()) if lines else None
        if not timing or len(lines) < 2 or not any(line.strip() for line in lines[1:]):
            raise ValueError(f"第 {i} 条字幕缺少正文或时间码有误，请按 SRT 格式填写。")
        start = _milliseconds(timing.groups()[:4])
        end = _milliseconds(timing.groups()[4:])
        # Whisper timestamps are rounded to centiseconds and may slightly exceed the final frame.
        if from_whisper or 0 < end - limit <= tail_ms:
            end = min(end, limit)
        if start < previous or start >= end or end > limit:
            raise ValueError(f"第 {i} 条字幕时码重叠、倒置或超出视频时长（{duration:.3f} 秒）。")
        previous = end
        cues.append(_cue(i, start, end, "\n".join(lines[1:]).strip()))
    return "\n".join(cues)


def output_srt(text: str, duration: float) -> str:
    """Allow one timeline frame of rounding when re-timing captions to a rendered file."""
    return normalize_srt(text, duration, tail_ms=round(1000 / config.FPS))


def _dialogue(prompt: str) -> list[str]:
    lines = re.findall(r"<d>\s*(?:\[[^\]]+\])?\s*(.*?)</d>", prompt, re.I | re.S)
    if not lines:
        lines = re.findall(r'[“「"]([^”」"\n]+)[”」"]', prompt)
    return [" ".join(line.split()) for line in lines if line.strip()]


def estimate_srt(job: dict, duration: float, lines: list[str] | None = None) -> str:
    """Distribute spoken lines within their generated segments, skipping any original lead-in."""
    end_ms = round(duration * 1000)
    parts = job.get("segments") or []
    if lines is not None:
        groups = [(duration, lines)]
    elif parts and not all("Render only part " in p["prompt"] for p in parts):
        groups = [(p["seconds"], _dialogue(p["prompt"])) for p in parts]
    else:
        spoken = _dialogue(job.get("final_prompt") or "") or _dialogue(job.get("prompt") or "")
        groups = [(job.get("seconds") or duration, spoken)]

    total = sum(span for span, _ in groups)
    offset = max(0, end_ms - round(total * 1000)) if lines is None and job.get("extend") else 0
    elapsed = 0
    cues = []
    for span, texts in groups:
        start = offset + round(elapsed / total * (end_ms - offset))
        elapsed += span
        stop = offset + round(elapsed / total * (end_ms - offset))
        if len(texts) > stop - start:
            raise ValueError("台词行数过多，请合并后再试。")
        for i, text in enumerate(texts):
            a = start + round((stop - start) * i / len(texts))
            b = start + round((stop - start) * (i + 1) / len(texts))
            cues.append(_cue(len(cues) + 1, a, b, text))
    return "\n".join(cues)


def _font_zh() -> str | None:
    if shutil.which("fc-list"):
        try:
            result = subprocess.run(["fc-list", ":lang=zh-cn", "-f", "%{family[0]}\n"],
                                    capture_output=True, encoding="utf-8", errors="replace", timeout=5)
            families = sorted({s for s in result.stdout.splitlines() if re.fullmatch(r"[\w -]+", s)})
            if families:
                return "Noto Sans CJK SC" if "Noto Sans CJK SC" in families else families[0]
        except (OSError, subprocess.TimeoutExpired):
            pass
    if (Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc").is_file():
        return "Microsoft YaHei"
    if Path("/System/Library/Fonts/PingFang.ttc").is_file():
        return "PingFang SC"
    return None


def _whisper():
    model = Path(os.environ.get("H3_WHISPER_MODEL", "")).expanduser()
    executable = shutil.which("whisper-cli")
    return (executable, model.resolve()) if executable and model.is_file() else None


def _run(cmd: list[str], folder: Path, label: str, *, progress: edit_render.Progress | None = None,
         frames: int = 0, timeout: int = 3600) -> None:
    try:
        edit_render.run_command(cmd, timeout, progress, frames, cwd=folder)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{label}耗时过长，已停止。") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
        if "No such filter" in detail and "subtitles" in detail:
            raise ValueError("此 FFmpeg 缺少字幕滤镜，请安装带 libass 的版本或单独导出 SRT。") from exc
        raise ValueError(f"{label}失败。{detail[-400:]}") from exc


def _transcribe(path: Path, info: dict) -> str:
    backend = _whisper()
    if not backend or not info["has_audio"]:
        raise ValueError("本地识别需要原声音轨、whisper-cli 和 H3_WHISPER_MODEL 指向的本地模型。")
    exe, model = backend
    with tempfile.TemporaryDirectory(dir=config.TMP_DIR) as directory:
        folder = Path(directory)
        _run([media.ffmpeg_exe(), "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-i", str(path),
              "-t", f"{info['duration']:.6f}", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
              "speech.wav"], folder, "提取原声")
        _run([exe, "-m", str(model), "-l", "auto", "-osrt", "-of", "speech", "-f", "speech.wav"],
             folder, "本地语音识别")
        result = folder / "speech.srt"
        if not result.is_file() or not result.stat().st_size:
            raise ValueError("没有识别到语音，请检查原声或使用逐行估时。")
        return normalize_srt(result.read_text(encoding="utf-8-sig"), info["duration"], from_whisper=True)


def _audio_assets(selected: set[str] | None = None) -> list[dict]:
    available = []
    for item in jobs.list_assets():
        if item.get("kind") != "audio" or (selected is not None and item.get("id") not in selected):
            continue
        try:
            media.managed_file(config.LIBRARY_DIR, item.get("file"), config.AUDIO_EXT)
        except ValueError:
            continue
        available.append({"id": item["id"], "name": item["name"]})
    return available


def prepare(job_id: str, req: dict) -> dict:
    job, path, info = _video(job_id)
    source = req.get("source", "auto")
    editing = {}
    duration = info["duration"]
    if source == "whisper":
        srt = _transcribe(path, info)
    elif source == "srt":
        srt = normalize_srt(req.get("text"), duration)
    elif source == "lines":
        lines = [s.strip() for s in _text(req.get("text")).splitlines() if s.strip()]
        if not lines or any("-->" in s for s in lines):
            raise ValueError("请填写纯台词，每行一句，勿包含 SRT 时间码。")
        srt = estimate_srt(job, duration, lines)
    elif source == "auto":
        srt = job.get("postprocess", {}).get("srt", "")
        source = "saved" if srt else "dialogue"
        srt = output_srt(srt, duration) if srt else estimate_srt(job, duration)
        saved = post_drafts.read(job_id)
        editing = {"draft_revision": saved["revision"], "draft": saved["draft"],
                   "source_stamp": _mix_sources(job, path, _settings({}))[1]}
    else:
        raise ValueError("未知的字幕来源。")
    return {**info, **editing, "srt": srt, "source": source, "font_zh": _font_zh(), "audio": _audio_assets(),
            "can_transcribe": bool(info["has_audio"] and _whisper())}


def _settings(req: dict, *, draft: bool = False) -> dict:
    result = dict(canvas="original", fit="contain", burn=False, sharpen=False, interpolate=False,
                  original_volume=100, music_volume=20, voice_volume=100, music_id="", voice_id="", srt="")
    # The original draft schema is also used in exported project packages.
    if isinstance(req, dict) and "original_mode" in req:
        result["original_mode"] = "original"
    if not isinstance(req, dict) or set(req) - set(result) or (draft and set(req) != set(result)):
        raise ValueError("后期参数无效，请刷新后重试。")
    for key, value in req.items():
        if type(value) is not type(result[key]):
            raise ValueError(f"后期参数 {key} 类型错误。")
        if key.endswith("_volume") and not 0 <= value <= 200:
            raise ValueError("音量应为 0–200 的整数百分比。")
        result[key] = value
    if result["canvas"] not in CANVASES or result["fit"] not in ("cover", "contain"):
        raise ValueError("不支持此画幅或适配方式。")
    if result.get("original_mode", "original") not in soundtrack.MODES:
        raise ValueError("请选择有效的原声处理方式。")
    # Preserve raw text (including unfinished timecodes and trailing blank lines) in a draft.
    text = _text(result["srt"])
    if not draft:
        result["srt"] = text
    return result


def update_draft(job_id: str, req: dict) -> dict:
    """Save or clear an editor snapshot without decoding the source or starting a render."""
    if (not isinstance(req, dict) or set(req) != {"revision", "draft"}
            or type(req["revision"]) is not int or req["revision"] < 0):
        raise ValueError("请提供后期草稿及其版本。")
    draft = _settings(req["draft"], draft=True) if req["draft"] is not None else None
    with config.storage_transaction():
        _source(job_id)
        saved = post_drafts.read(job_id)
        revision = saved["revision"]
        if saved["draft"] == draft:
            # A retry after a lost acknowledgement is safe, including a repeated discard.
            return {"revision": revision, "saved": True}
        if req["revision"] != revision:
            return {"revision": revision, "saved": False}
        if draft and (draft["music_id"] or draft["voice_id"]):
            audio = {a["id"] for a in _audio_assets({draft["music_id"], draft["voice_id"]})}
            for key, role in (("music_id", "配乐"), ("voice_id", "配音")):
                aid = draft[key]
                # An earlier draft may refer to an audio asset deleted in the meantime.
                # Retain that ID until the user explicitly replaces or removes it.
                if aid and aid not in audio and aid != (saved["draft"] or {}).get(key):
                    raise ValueError(f"{role}素材已移除，请重新选择或取消添加。")
        post_drafts.save(job_id, revision + 1, draft)
        return {"revision": revision + 1, "saved": True}


def _options(req: dict, info: dict) -> dict:
    result = _settings(req)
    if result["burn"] or result["srt"]:
        result["srt"] = normalize_srt(result["srt"], info["duration"])
    return result


def _video_filter(opts: dict, w: int, h: int, directory: Path) -> str:
    filters = []
    if opts["interpolate"]:
        # Fix the last frame's sample duration too, even when the source muxer uses a finer timebase.
        filters += ["tpad=stop_mode=clone:stop_duration=0.25", "framerate=fps=48", "fps=48"]
    if opts["canvas"] != "original":
        crop = opts["fit"] == "cover"
        scale = "increase" if crop else "decrease"
        filters += [f"scale={w}:{h}:force_original_aspect_ratio={scale}:force_divisible_by=2",
                    f"crop={w}:{h}" if crop else f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2", "setsar=1"]
    else:
        filters.append(f"pad={w}:{h}")
    if opts["sharpen"]:
        filters.append("unsharp=5:5:0.65:5:5:0")
    if opts["burn"]:
        font = _font_zh() if _CJK.search(opts["srt"]) else "Arial"
        if not font:
            raise ValueError("未检测到可用中文字体，请安装 Noto Sans CJK SC，或关闭烧录并单独导出 SRT。")
        (directory / "captions.srt").write_text(opts["srt"], encoding="utf-8")
        style = f"Fontname={font},Fontsize={12 if h > w else 17},Outline=1,Shadow=0.5,MarginV=18"
        filters.append(f"subtitles=filename=captions.srt:force_style='{style}'")
    return ",".join(filters)


def _mix_sources(source: dict, video: Path, opts: dict) -> tuple[dict[str, Path], str]:
    """Bind a preview and a queued render to the same local media and mix levels."""
    def identity(path: Path) -> tuple:
        stat = path.stat()
        return path.name, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    paths = {}
    signature = [source["id"], source.get("project_id"), identity(video), opts["original_volume"]]
    # Keep existing preview and queued export stamps valid for unprocessed sources.
    if opts.get("original_mode", "original") != "original":
        signature.append(("original_mode", opts["original_mode"]))
    for key in ("music", "voice"):
        asset_id = opts[f"{key}_id"]
        if not asset_id:
            continue
        asset = jobs.get_asset(asset_id)
        if asset["kind"] != "audio":
            raise ValueError("配乐和配音只能选择音频素材。")
        paths[key] = media.managed_file(config.LIBRARY_DIR, asset["file"], config.AUDIO_EXT)
        signature.append((key, asset_id, identity(paths[key]), opts[f"{key}_volume"]))
    return paths, hashlib.sha256(json.dumps(signature).encode()).hexdigest()


def _check_sources(job_id: str, opts: dict, stamp: str) -> None:
    if _mix_sources(*_source(job_id), opts)[1] != stamp:
        raise ValueError("原片或音频已变化，请重新打开后期，核对素材再导出。")


def analyze_audio(job_id: str) -> dict:
    """Measure the managed source, independently of any edits or added sound."""
    source, path = _source(job_id)
    opts = _settings({})
    stamp = _mix_sources(source, path, opts)[1]
    report = soundtrack.analyze(path)
    _check_sources(job_id, opts, stamp)
    return dict(report, source_stamp=stamp)


def _mix(opts: dict, info: dict, paths: dict[str, Path], *,
         preview: tuple[int, int] | None = None) -> tuple[list[str], list[str]]:
    inputs, tracks = [], []
    mode = opts.get("original_mode", "original")
    if info["has_audio"] and opts["original_volume"] and mode != "mute":
        tracks.append((0, opts["original_volume"]))
    idx = 0
    for key, path in paths.items():
        if not opts[f"{key}_volume"]:
            continue
        idx += 1
        if key == "music":
            inputs += ["-stream_loop", "-1"]
        inputs += ["-protocol_whitelist", "file", "-i", str(path)]
        tracks.append((idx, opts[f"{key}_volume"]))
    if not tracks:
        return inputs, ["-an"]
    filters = []
    for i, volume in tracks:
        treatment = soundtrack.filter_chain(mode) + "," if i == 0 and mode != "original" else ""
        filters.append(f"[{i}:a:0]asetpts=PTS-STARTPTS,aformat=sample_rates=48000:channel_layouts=stereo,"
                       f"{treatment}volume={volume / 100},apad,atrim=duration={info['duration']:.6f}[a{i}]")
    labels = "".join(f"[a{i}]" for i, _ in tracks)
    mix = f"{labels}amix=inputs={len(tracks)}:normalize=0,alimiter=limit=0.96:level=0:latency=1"
    if preview:
        # Cut after the limiter. Seeking the inputs would replay the voice or restart a music loop.
        start, end = preview
        mix += f",atrim=start_sample={start}:end_sample={end},asetpts=PTS-STARTPTS"
    filters.append(mix + "[mix]")
    codec = ["-c:a", "pcm_s16le"] if preview else ["-c:a", "aac", "-b:a", "192k"]
    return inputs, ["-filter_complex", ";".join(filters), "-map", "[mix]", *codec]


def waveform(job_id: str, req: dict) -> dict:
    """Return 20 ms peaks from one 30 s window of the managed original audio."""
    if (not isinstance(req, dict) or set(req) != {"start_ms", "source_stamp"}
            or type(req["start_ms"]) is not int or not isinstance(req["source_stamp"], str)):
        raise ValueError("请指定波形起点并重新核对原片。")
    job, path, info = _video(job_id)
    opts = _settings({})
    stamp = _mix_sources(job, path, opts)[1]
    if stamp != req["source_stamp"]:
        raise ValueError("原片已变化，请重新打开后期。")
    if not info["has_audio"]:
        raise ValueError("原片没有音轨。仍可用画面位置调整字幕。")
    start = req["start_ms"]
    end = min(round(info["duration"] * 1000), start + 30000)
    if not 0 <= start < end:
        raise ValueError("波形起点应在原片时长内。")
    # Seek locally before decoding, preserving any leading silence in the window.
    # Cap both duration and output bytes even for malformed timestamps.
    samples = (end - start) * 8
    with tempfile.TemporaryDirectory(dir=config.TMP_DIR) as directory:
        folder = Path(directory)
        _run([media.ffmpeg_exe(), "-v", "error", "-nostdin", "-n", *media.LOCAL_MEDIA_OPTIONS,
              "-ss", f"{start / 1000:.3f}", "-i", str(path), "-vn", "-map", "0:a:0",
              "-af", "aresample=8000:async=1:first_pts=0,apad", "-ac", "1", "-ar", "8000",
              "-t", f"{(end - start) / 1000:.3f}", "-fs", str(samples * 2),
              "-f", "s16le", "source.pcm"], folder, "读取原声波形", timeout=30)
        _check_sources(job_id, opts, stamp)
        with (folder / "source.pcm").open("rb") as audio:
            data = audio.read(samples * 2 + 1)
    if len(data) != samples * 2:
        raise ValueError("原声音轨长度异常，请检查视频。")
    pcm = array.array("h", data)
    if sys.byteorder != "little":
        pcm.byteswap()
    peaks = []
    for i in range(0, samples, 160):
        chunk = pcm[i:i + 160]
        peaks.append(round(255 * max(-min(chunk), max(chunk)) / 32768))
    return dict(start_ms=start, end_ms=end, step_ms=20, peaks=peaks)


def preview_mix(job_id: str, req: dict) -> tuple[bytes, str]:
    if not isinstance(req, dict) or set(req) != {"settings", "start", "duration"}:
        raise ValueError("请指定试听起点、时长和混音参数。")
    start, span = req["start"], req["duration"]
    if type(span) is not int or span not in (5, 10) or type(start) not in (int, float):
        raise ValueError("请设置有效的起点，试听长度可选 5 或 10 秒。")
    opts = _settings(req["settings"])
    source, path, info = _video(job_id)
    if not 0 <= start < info["duration"]:
        raise ValueError("请从 0 秒到视频结束前选择试听起点。")
    first = round(start * 48000)
    stop = min(first + span * 48000, round(info["duration"] * 48000))
    if first >= stop:
        raise ValueError("试听起点必须早于视频结尾。")
    paths, stamp = _mix_sources(source, path, opts)
    inputs, audio = _mix(opts, info, paths, preview=(first, stop))
    if audio == ["-an"]:
        raise ValueError("当前没有可试听的声音。可取消原声静音、调高音量或选择配乐、配音。")
    with tempfile.TemporaryDirectory(dir=config.TMP_DIR) as directory:
        folder = Path(directory)
        _run([media.ffmpeg_exe(), "-v", "error", "-nostdin", "-n", "-protocol_whitelist", "file",
              "-i", str(path), *inputs, "-vn", *audio, "mix.wav"], folder, "混音试听", timeout=60)
        _check_sources(job_id, opts, stamp)
        out = folder / "mix.wav"
        # 16-bit stereo PCM plus the WAV header. Allow one sample of rounding at the end.
        expected_bytes = (stop - first) * 4
        if not expected_bytes <= out.stat().st_size <= expected_bytes + 4096:
            raise ValueError("试听音频长度异常，请检查音频素材。")
        return out.read_bytes(), stamp


def queued_recipe(job_id: str, req: dict) -> dict:
    if not isinstance(req, dict) or set(req) - {"settings", "preview_stamp"} or "settings" not in req:
        raise ValueError("请提供后期导出参数。")
    source, path, info = _video(job_id)
    opts = _options(req["settings"], info)
    _, stamp = _mix_sources(source, path, opts)
    if "preview_stamp" in req and req["preview_stamp"] != stamp:
        raise ValueError("原片或混音设置已变化，请重新试听后再导出。")
    title = source.get("edit_title") or source.get("restored_title") or source.get("project_name") or job_id[:8]
    return dict(title="后期 · " + title[:80], source_id=job_id, project_id=source.get("project_id"),
                stamp=stamp, settings=opts)


def export_video(job_id: str, req: dict, *, output_id: str | None = None,
                 progress: edit_render.Progress | None = None, expected_stamp: str | None = None) -> dict:
    output_id = output_id or f"post_{uuid.uuid4().hex}"
    if not re.fullmatch(r"post_[0-9a-f]{32}", output_id):
        raise ValueError("后期任务编号无效。")
    source, path, info = _video(job_id)
    opts = _options(req, info)
    width, height = CANVASES[opts["canvas"]] or tuple(info[k] + info[k] % 2 for k in ("width", "height"))
    paths, stamp = _mix_sources(source, path, opts)
    if expected_stamp is not None and stamp != expected_stamp:
        raise ValueError("排队后原片或音频已变化，请重新打开后期，核对素材再导出。")
    inputs, audio = _mix(opts, info, paths)
    dest = config.OUTPUTS_DIR / f"{output_id}.mp4"
    started = time.time()
    with tempfile.TemporaryDirectory(dir=config.OUTPUTS_DIR) as directory:
        folder = Path(directory)
        filters = _video_filter(opts, width, height, folder)
        command = [media.ffmpeg_exe(), "-v", "error", "-nostdin", "-n", "-protocol_whitelist", "file",
                   "-i", str(path), *inputs, "-map", "0:v:0", *audio, "-vf", filters,
                   "-t", f"{info['duration']:.6f}", "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
                   "-pix_fmt", "yuv420p", "-movflags", "+faststart", "result.mp4"]
        fps = 48 if opts["interpolate"] else info.get("fps") or config.FPS
        _run(command, folder, "本地视频导出", progress=progress, frames=max(1, round(fps * info["duration"])))
        result = folder / "result.mp4"
        meta = media.probe_media(result, "video", local_only=True)
        if ((meta["width"], meta["height"]) != (width, height) or meta["has_audio"] != (audio != ["-an"])
                or not meta["duration"] or abs(meta["duration"] - info["duration"]) > 0.15):
            raise ValueError("导出的视频画面、声音或时长异常，原片未改动。")
        if opts["srt"]:
            opts["srt"] = output_srt(opts["srt"], meta["duration"])
        inherited = ("project_id", "project_name", "character_id", "character_name", "co_star_ids", "cast_roles",
                     "prompt", "final_prompt", "seed", "restored_title", "edit_title")
        if (source.get("postprocess") or {}).get("burn"):
            opts["burn"] = True
        job = {key: source[key] for key in inherited if key in source}
        job.update(id=output_id, source_job_id=job_id, task="本地后期", mode="post", engine="ffmpeg",
                   status="done", created=started, finished=time.time(), local_file=dest.name,
                   width=meta["width"], height=meta["height"], seconds=round(meta["duration"], 3),
                   postprocess=opts)
        # Link only a fully verified result. Exclusive creation must never replace an existing file.
        _check_sources(job_id, opts, stamp)
        if progress:
            progress(99)
        os.link(result, dest)
        try:
            jobs._record_job(job)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
    return job
