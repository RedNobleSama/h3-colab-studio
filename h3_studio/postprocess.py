"""Local post-production. All inputs are managed asset/job IDs, never client paths."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from . import config, jobs, media, post_drafts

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
        info = media.probe_media(path, "video")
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


def _run(cmd: list[str], folder: Path, label: str) -> None:
    try:
        process = subprocess.run(cmd, cwd=folder, capture_output=True, timeout=3600,
                                 stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{label}耗时过长，已停止。") from exc
    if process.returncode:
        if "No such filter" in process.stderr and "subtitles" in process.stderr:
            raise ValueError("此 FFmpeg 缺少字幕滤镜，请安装带 libass 的版本或单独导出 SRT。")
        raise ValueError(f"{label}失败。{process.stderr.strip()[-400:]}")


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
        editing = {"draft_revision": saved["revision"], "draft": saved["draft"]}
    else:
        raise ValueError("未知的字幕来源。")
    return {**info, **editing, "srt": srt, "source": source, "font_zh": _font_zh(), "audio": _audio_assets(),
            "can_transcribe": bool(info["has_audio"] and _whisper())}


def _settings(req: dict, *, draft: bool = False) -> dict:
    result = dict(canvas="original", fit="contain", burn=False, sharpen=False, interpolate=False,
                  original_volume=100, music_volume=20, voice_volume=100, music_id="", voice_id="", srt="")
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


def _mix(opts: dict, info: dict) -> tuple[list[str], list[str]]:
    inputs, tracks = [], []
    if info["has_audio"] and opts["original_volume"]:
        tracks.append((0, opts["original_volume"]))
    idx = 0
    for key in ("music", "voice"):
        asset_id = opts[f"{key}_id"]
        if not asset_id:
            continue
        asset = jobs.get_asset(asset_id)
        if asset["kind"] != "audio":
            raise ValueError("配乐和配音只能选择音频素材。")
        path = media.managed_file(config.LIBRARY_DIR, asset["file"], config.AUDIO_EXT)
        if not opts[f"{key}_volume"]:
            continue
        idx += 1
        if key == "music":
            inputs += ["-stream_loop", "-1"]
        inputs += ["-protocol_whitelist", "file", "-i", str(path)]
        tracks.append((idx, opts[f"{key}_volume"]))
    if not tracks:
        return inputs, ["-an"]
    filters = [
        f"[{i}:a:0]asetpts=PTS-STARTPTS,aformat=sample_rates=48000:channel_layouts=stereo,"
        f"volume={volume / 100},apad,atrim=duration={info['duration']:.6f}[a{i}]" for i, volume in tracks
    ]
    labels = "".join(f"[a{i}]" for i, _ in tracks)
    filters.append(f"{labels}amix=inputs={len(tracks)}:normalize=0,alimiter=limit=0.96:level=0:latency=1[mix]")
    return inputs, ["-filter_complex", ";".join(filters), "-map", "[mix]", "-c:a", "aac", "-b:a", "192k"]


def export_video(job_id: str, req: dict) -> dict:
    source, path, info = _video(job_id)
    opts = _options(req, info)
    width, height = CANVASES[opts["canvas"]] or tuple(info[k] + info[k] % 2 for k in ("width", "height"))
    inputs, audio = _mix(opts, info)
    output_id = f"post_{uuid.uuid4().hex}"
    dest = config.OUTPUTS_DIR / f"{output_id}.mp4"
    started = time.time()
    with tempfile.TemporaryDirectory(dir=config.OUTPUTS_DIR) as directory:
        folder = Path(directory)
        filters = _video_filter(opts, width, height, folder)
        command = [media.ffmpeg_exe(), "-v", "error", "-nostdin", "-n", "-protocol_whitelist", "file",
                   "-i", str(path), *inputs, "-map", "0:v:0", *audio, "-vf", filters,
                   "-t", f"{info['duration']:.6f}", "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
                   "-pix_fmt", "yuv420p", "-movflags", "+faststart", "result.mp4"]
        _run(command, folder, "本地视频导出")
        result = folder / "result.mp4"
        meta = media.probe_media(result, "video")
        if not meta["width"] or not meta["duration"] or abs(meta["duration"] - info["duration"]) > 0.15:
            raise ValueError("导出的视频画面或时长异常，原片未改动。")
        if opts["srt"]:
            opts["srt"] = output_srt(opts["srt"], meta["duration"])
        inherited = ("project_id", "project_name", "character_id", "character_name", "co_star_ids",
                     "prompt", "final_prompt", "seed", "restored_title", "edit_title")
        if (source.get("postprocess") or {}).get("burn"):
            opts["burn"] = True
        job = {key: source[key] for key in inherited if key in source}
        job.update(id=output_id, source_job_id=job_id, task="本地后期", mode="post", engine="ffmpeg",
                   status="done", created=started, finished=time.time(), local_file=dest.name,
                   width=meta["width"], height=meta["height"], seconds=round(meta["duration"], 3),
                   postprocess=opts)
        # Link only a fully verified result. Exclusive creation must never replace an existing file.
        os.link(result, dest)
        try:
            jobs._record_job(job)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
    return job
