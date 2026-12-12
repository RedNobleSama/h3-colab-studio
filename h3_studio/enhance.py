"""Submit a finished video to the worker without changing the source or its generation record."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack
from fractions import Fraction
from pathlib import Path
from urllib.parse import urlsplit

from . import config, media, projects
from .comfy_client import COMFY, MONITOR, ComfyError

FEATURES = {"seedvr2": "高清修复", "rife": "智能补帧", "latentsync": "口型同步"}
SOURCE_IDS = ("source_job_id", "video_id", "audio_id")


def _options(req: dict) -> dict:
    if set(req) - {*FEATURES, *SOURCE_IDS, "resolution", "colab_url", "project_id"}:
        raise ValueError("视频增强参数无效，请刷新后再试。")
    params = {k: req.get(k, False) for k in FEATURES}
    if any(type(v) is not bool for v in params.values()) or not any(params.values()):
        raise ValueError("请至少选择一项视频增强功能，开关必须为布尔值。")
    target = req.get("resolution", 1080)
    if type(target) is not int or target not in (720, 1080):
        raise ValueError("高清修复的目标短边应为 720 或 1080。")
    params["resolution"] = target
    for key in SOURCE_IDS:
        value = req.get(key, "")
        if not isinstance(value, str) or (value and not re.fullmatch(r"[\w-]{1,128}", value, re.ASCII)):
            raise ValueError("视频或音频编号无效，请从素材库或任务记录中选择。")
        params[key] = value
    if bool(params["source_job_id"]) == bool(params["video_id"]):
        raise ValueError("请选择一条本地视频素材或已下载的视频任务。")
    if params["audio_id"] and not params["latentsync"]:
        raise ValueError("选择配音时请开启口型同步。")
    return params


def source_lock(key: str, value: str):
    # The CLI and the Web server can run in separate processes.
    name = uuid.uuid5(uuid.NAMESPACE_URL, f"{key}/{value}").hex
    return config.file_lock(config.TMP_DIR / f".enhance-{name}.lock", blocking=False)


def check_delete(records: list[dict], key: str, value: str) -> None:
    from .jobs import ACTIVE_STATES
    if any(j["status"] in ACTIVE_STATES and j.get("enhancement", {}).get(key) == value for j in records):
        raise ValueError("该文件正用于 AI 视频增强，请等待完成或先中止任务。")
    with source_lock(key, value) as acquired:
        if not acquired:
            raise ValueError("正在提交 AI 视频增强，请稍后再试。")


def _library(asset_id: str, kind: str) -> tuple[dict, Path]:
    from .jobs import get_asset
    asset = get_asset(asset_id)
    if asset.get("kind") != kind:
        raise ValueError("请选择视频作为原片、音频作为口型同步配音。")
    extensions = config.VIDEO_EXT if kind == "video" else config.AUDIO_EXT
    return asset, media.managed_file(config.LIBRARY_DIR, asset.get("file"), extensions)


def _source(params: dict) -> tuple[dict, Path, Path | None]:
    from .jobs import _get_job
    source = {}
    if params["source_job_id"]:
        source = _get_job(params["source_job_id"])
        if source.get("status") != "done" or source.get("mode") in ("training", "image"):
            raise ValueError("请先选择一条已完成且已下载的视频任务。")
        path = media.managed_file(config.OUTPUTS_DIR, source.get("local_file"), config.VIDEO_EXT)
        params["source_name"] = path.name
    else:
        video, path = _library(params["video_id"], "video")
        params["source_name"] = video["name"]
    params["source_file"] = path.name
    audio_path = None
    if params["audio_id"]:
        audio, audio_path = _library(params["audio_id"], "audio")
        if not _probe(audio_path, "audio").get("has_audio"):
            raise ValueError("配音文件中未找到音轨。")
        params["audio_name"] = audio["name"]
    return source, path, audio_path


def _probe(path: Path, kind: str = "video") -> dict:
    try:
        info = media.probe_media(path, kind, timing=True)
    except subprocess.CalledProcessError as exc:
        raise ValueError("无法读取媒体文件，请检查文件是否完整。") from exc
    if kind == "video" and not all(info.get(k) for k in ("duration", "fps", "width", "height")):
        raise ValueError("无法识别视频画面、时长或帧率。")
    return info


def _video(path: Path, params: dict, folder: Path) -> tuple[Path, dict]:
    info = _probe(path)
    fps = info["fps"]
    if not 1 <= fps <= 120 or (params["rife"] and fps > 60):
        raise ValueError("请使用 1–120 fps 的视频，开启二倍补帧时原片不能超过 60 fps。")
    w, h = info["width"], info["height"]
    if params["seedvr2"] and min(w, h) > params["resolution"]:
        raise ValueError("目标短边小于原片，请提高修复分辨率或关闭高清修复。")
    if params["latentsync"]:
        if not params["audio_id"] and not info["has_audio"]:
            raise ValueError("原片没有音轨，请为口型同步选择一条配音。")
        if info["duration"] > 30 or max(w, h) > 4096 or min(w, h) > 2160:
            raise ValueError("口型同步支持不超过 30 秒、最长边 4096 且短边 2160 以内的视频。")
    # Mobile recordings may encode rotation as metadata or use variable timestamps.
    # Only those files and odd dimensions need a local transcode before frame processing.
    if info["rotation"] or w % 2 or h % 2 or abs((info["nominal_fps"] or fps) - fps) > .001:
        target = folder / "input.mp4"
        rate = Fraction(fps).limit_denominator(10000)
        cmd = [media.ffmpeg_exe(), "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-i", str(path),
               "-map", "0:V:0", "-map", "0:a:0?", "-t", str(info["duration"]), "-vf",
               f"fps={rate},pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264", "-crf", "16", "-preset",
               "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(target)]
        try:
            subprocess.run(cmd, capture_output=True, check=True)
        except subprocess.CalledProcessError as exc:
            raise ValueError("无法将原片转换为恒定帧率视频，请先导出标准 MP4。") from exc
        path, info = target, _probe(target)
    return path, info


def _submit(url: str, cfg: dict, params: dict, video: Path, audio: Path | None) -> str:
    from . import enhance_graph, jobs
    if (urlsplit(url).hostname or "").endswith(".trycloudflare.com"):
        if any(p and p.stat().st_size > 95 * 1024**2 for p in (video, audio)):
            raise ValueError("当前隧道单个上传文件限 95 MiB，请缩短或压缩素材后再试。")
    # Recheck this exact endpoint even if the browser's last connection check succeeded.
    catalog = COMFY.request_json(url, "/object_info", timeout=40)
    if not isinstance(catalog, dict):
        raise ComfyError("无法读取视频增强节点，请重新检测算力地址。")
    missing = enhance_graph.missing_features(catalog)
    absent = [f"{FEATURES[k]}（INSTALL_{k.upper()}）缺少 {'、'.join(missing[k])}"
              for k in FEATURES if params[k] and missing[k]]
    if absent:
        raise ValueError("；".join(absent) + "。请更新 Colab，勾选 ② 对应模型并重跑 ③。未上传素材。")

    run = uuid.uuid4().hex
    video_name = f"h3_video_{run}{video.suffix.lower()}"
    audio_name = f"h3_audio_{run}{audio.suffix.lower()}" if audio else ""
    graph = enhance_graph.build_workflow(video_name, audio=audio_name, fps=params["fps"],
                                         resolution=params["resolution"], **{k: params[k] for k in FEATURES})
    for path, name in ((video, video_name), (audio, audio_name)):
        if path and COMFY.upload_file(url, path, remote_name=name, force=True) != name:
            raise ComfyError("算力端返回的素材名不一致，已停止提交。")
    jobs._prepare_gpu(cfg, url, "ai_enhance")
    try:
        pid = COMFY.queue_prompt(url, graph, MONITOR.client_id)
        if not re.fullmatch("[A-Za-z0-9_-]{1,128}", pid):
            raise ValueError("无法识别远程任务编号。")
        return pid
    except Exception as exc:
        raise ComfyError(f"视频增强提交未确认，请先核对远端队列，勿重复提交。{exc}") from exc


def submit(req: dict) -> dict:
    from . import jobs
    params = _options(req)
    cfg = config.load_config()
    url = jobs._target_url(req, cfg)
    project = projects.job_fields(req)
    config.ensure_dirs()
    with ExitStack() as stack:
        for key in SOURCE_IDS:
            if params[key] and not stack.enter_context(source_lock(key, params[key])):
                raise ValueError("正在为该素材提交增强，请勿重复点击。")
        source, path, audio = _source(params)
        folder = stack.enter_context(tempfile.TemporaryDirectory(dir=config.TMP_DIR, prefix="enhance-"))
        video, info = _video(path, params, Path(folder))
        w, h = info["width"], info["height"]
        params.update(width=w, height=h, fps=info["fps"], has_audio=info["has_audio"])
        if params["seedvr2"]:
            scale = params["resolution"] / min(w, h)
            w, h = (round(side * scale) // 2 * 2 for side in (w, h))
        inherited = ("project_id", "project_name", "character_id", "character_name", "co_star_ids", "seed")
        # Dialogue-based subtitle estimation must not reuse a replaced voice track's script.
        if not audio:
            inherited += ("prompt", "final_prompt")
        job = {k: source[k] for k in inherited if k in source}
        job.update(project)
        if source:
            job["source_job_id"] = params["source_job_id"]
            previous = source.get("postprocess", {})
            if previous.get("burn") or (not audio and previous.get("srt")):
                job["postprocess"] = {"burn": bool(previous.get("burn")),
                                      "srt": "" if audio else previous.get("srt", "")}
        if not job.get("prompt") and not job.get("final_prompt"):
            job["prompt"] = params["source_name"]
        pid = _submit(url, cfg, params, video, audio)
        job.update(id=pid, colab_url=url, created=time.time(), mode="enhance", kind="video", engine="ai_enhance",
                   task="AI 视频增强", enhancement=params, status="queued", width=w, height=h,
                   seconds=round(info["duration"], 6), fps=info["fps"] * (2 if params["rife"] else 1))
        try:
            jobs._record_job(job)
        except Exception as exc:
            raise ComfyError(f"增强已提交（{pid}），本地记录失败，请先核对远端队列。") from exc
        return job


def progress(job: dict, snapshot: dict | None) -> dict:
    state = job["status"]
    live = bool(snapshot and snapshot.get("started") and MONITOR.connected)
    if job.get("cancel_requested"):
        stage, label, pct = "cancelling", "等待中止确认", 0
    elif state == "downloading":
        stage, label, pct = state, "下载并校验增强成片", 96
    elif state == "queued" and not (snapshot or {}).get("started"):
        stage, label, pct = state, "增强任务排队中", 2
    else:
        st = snapshot or {}
        stage = st.get("node") or "running"
        if stage == "latentsync":
            label, pct = "LatentSync 口型同步", 8
        elif stage == "sv" or st.get("done"):
            label, pct = "保存增强视频", 93
        elif stage == "enhance":
            params = job["enhancement"]
            label = " · ".join(FEATURES[k] for k in ("seedvr2", "rife") if params[k])
            pct = 35 if params["latentsync"] else 8
            if st.get("steps") and st.get("max"):
                n, total = st["steps"][-1][1], st["max"]
                pct += round((90 - pct) * min(1, max(0, n / total)))
                label += f" {n}/{total}"
        else:
            label, pct = "正在处理视频，等待增强进度", 4
    return dict(stage=stage, label=label, percent=pct, eta=None, live=live)


def _validate(path: Path, job: dict) -> dict:
    info = _probe(path)
    if (info["width"], info["height"]) != (job["width"], job["height"]):
        raise ValueError("增强成片的画面尺寸与任务不符。")
    if abs(info["fps"] - job["fps"]) > .05 or abs(info["duration"] - job["seconds"]) > max(.1, 1 / job["fps"]):
        raise ValueError("增强成片的帧率或时长与原片不匹配。")
    params = job["enhancement"]
    if (params["has_audio"] or params["audio_id"]) and not info["has_audio"]:
        raise ValueError("增强成片缺少预期音轨。")
    return dict(width=info["width"], height=info["height"], fps=info["fps"],
                has_audio=info["has_audio"], seconds=round(info["duration"], 3))


def download(job: dict) -> dict:
    """Publish only a verified MP4. A crash after linking can resume without re-downloading."""
    output = config.OUTPUTS_DIR / f"enhance_{job['id']}.mp4"
    if output.is_symlink():
        raise ValueError("增强成片路径无效。")
    if output.exists():
        return dict(local_file=output.name, **_validate(output, job))
    with tempfile.TemporaryDirectory(dir=config.OUTPUTS_DIR, prefix=".enhance-") as directory:
        partial = Path(directory) / "result.mp4"
        COMFY.download_view(job["colab_url"], job["remote_output"], partial)
        fields = _validate(partial, job)
        os.link(partial, output)
    return dict(local_file=output.name, **fields)
