"""Cloud-autonomous segmented H3 video runner inside the Colab ComfyUI worker.

When a user submits a multi-segment video plan via POST /h3/cloud/series, this module
executes each segment sequentially inside Colab (using loopback 127.0.0.1:8188),
extracts tail clips and continuation frames locally with FFmpeg, backs up each
completed clip to Google Drive when enabled, and stitches the final film on Colab.
Even if the user's local PC disconnects, sleeps, or switches proxy nodes, Colab keeps
running to completion.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import drive_outputs

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
TAIL_VIDEO_PLACEHOLDER = "__H3_CLOUD_PREV_TAIL_MP4__"
TAIL_IMAGE_PLACEHOLDER = "__H3_CLOUD_PREV_TAIL_PNG__"
ANCHOR_IMAGE_PLACEHOLDER = "__H3_CLOUD_ANCHOR_PNG__"

_LOCK = threading.Lock()
_SERIES: dict[str, dict] = {}
_CANCEL: set[str] = set()


def _valid_id(value: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError("无效的云端分段任务编号。")
    return value


def _state_dir(output_dir: Path) -> Path:
    folder = output_dir / "_h3_cloud_series"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _save_state(series: dict, output_dir: Path, drive_root: Path | None) -> None:
    sid = series["series_id"]
    # Strip heavy workflow graphs from persisted status snapshots.
    snapshot = {k: v for k, v in series.items() if k != "plan_segments"}
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    targets = [_state_dir(output_dir) / f"{sid}.json"]
    if drive_root and drive_root.is_dir() and not drive_root.is_symlink():
        targets.append(drive_root / f"cloud_series_{sid}.json")
    for dest in targets:
        try:
            if dest.is_symlink():
                continue
            part = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
            part.write_text(payload, encoding="utf-8")
            part.replace(dest)
        except OSError:
            pass


def _load_state(series_id: str, output_dir: Path, drive_root: Path | None) -> dict | None:
    sid = _valid_id(series_id)
    with _LOCK:
        if sid in _SERIES:
            return {k: v for k, v in _SERIES[sid].items() if k != "plan_segments"}
    candidates = [_state_dir(output_dir) / f"{sid}.json"]
    if drive_root and drive_root.is_dir() and not drive_root.is_symlink():
        candidates.append(drive_root / f"cloud_series_{sid}.json")
    for path in candidates:
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 512_000:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("series_id") == sid:
                return data
        except (OSError, ValueError):
            pass
    return None


def list_series(output_dir: Path, drive_root: Path | None, limit: int = 50) -> list[dict]:
    found: dict[str, dict] = {}
    with _LOCK:
        for sid, item in _SERIES.items():
            found[sid] = {k: v for k, v in item.items() if k != "plan_segments"}
    for folder, prefix in ((_state_dir(output_dir), ""), (drive_root, "cloud_series_")):
        if not folder or not folder.is_dir() or folder.is_symlink():
            continue
        for path in folder.glob(f"{prefix}*.json"):
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 512_000:
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                sid = data.get("series_id")
                if isinstance(sid, str) and _ID_RE.fullmatch(sid) and sid not in found:
                    found[sid] = data
            except (OSError, ValueError):
                pass
    items = list(found.values())
    items.sort(key=lambda item: float(item.get("updated_at") or item.get("created_at") or 0), reverse=True)
    return items[:limit]


def _replace_placeholders(obj, replacements: dict[str, str]):
    if isinstance(obj, str):
        return replacements.get(obj, obj)
    if isinstance(obj, list):
        return [_replace_placeholders(v, replacements) for v in obj]
    if isinstance(obj, dict):
        return {k: _replace_placeholders(v, replacements) for k, v in obj.items()}
    return obj


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("Colab 端未找到 ffmpeg，无法在云端抽取衔接尾帧或拼接分段。")
    return exe


def _ffprobe() -> str:
    exe = shutil.which("ffprobe")
    if not exe:
        raise RuntimeError("Colab 端未找到 ffprobe。")
    return exe


def _has_audio(path: Path) -> bool:
    out = subprocess.check_output(
        [_ffprobe(), "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
         "-of", "csv=p=0", str(path)],
        text=True,
    )
    return bool(out.strip())


def _trim_filter(frames: int, width: int, height: int, fps: int = 24) -> str:
    return (
        f"fps={fps},trim=start_frame=0:end_frame={frames},setpts=PTS-STARTPTS,"
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1"
    )


def _extract_tail_artifacts(src: Path, input_dir: Path, prefix: str, *, frames: int,
                            width: int, height: int, tail_seconds: float, fps: int = 24,
                            need_anchor: bool = False) -> dict[str, str]:
    ffmpeg = _ffmpeg()
    input_dir.mkdir(parents=True, exist_ok=True)
    tail_frames = max(1, min(frames, int(round(tail_seconds * fps))))
    start_frame = max(0, frames - tail_frames)
    start_sec = start_frame / fps
    tail_dur = tail_frames / fps

    tail_mp4_name = f"{prefix}_tail.mp4"
    tail_png_name = f"{prefix}_tail.png"
    tail_mp4 = input_dir / tail_mp4_name
    tail_png = input_dir / tail_png_name

    vf = (
        f"fps={fps},trim=start_frame={start_frame}:end_frame={frames},setpts=PTS-STARTPTS,"
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1"
    )
    cmd = [ffmpeg, "-y", "-v", "error", "-i", str(src)]
    if _has_audio(src):
        af = f"atrim=start={start_sec:.6f}:end={start_sec + tail_dur:.6f},asetpts=PTS-STARTPTS,apad=whole_dur={tail_dur:.6f}"
        cmd += ["-vf", vf, "-af", af, "-map", "0:v:0", "-map", "0:a:0",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "6", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", "-t", f"{tail_dur:.6f}", str(tail_mp4)]
    else:
        cmd += ["-f", "lavfi", "-t", f"{tail_dur:.6f}", "-i", "anullsrc=r=44100:cl=stereo",
                "-vf", vf, "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "6", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", "-t", f"{tail_dur:.6f}", str(tail_mp4)]
    subprocess.run(cmd, check=True)

    # Extract exact last frame of tail.mp4.
    subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-sseof", "-0.12", "-i", str(tail_mp4),
         "-update", "1", "-frames:v", "1", str(tail_png)],
        check=True,
    )
    if not tail_png.is_file() or not tail_png.stat().st_size:
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(tail_mp4),
             "-vf", f"select=eq(n\\,{max(0, tail_frames - 1)})", "-vframes", "1", str(tail_png)],
            check=True,
        )

    out = {"tail_mp4": tail_mp4_name, "tail_png": tail_png_name}
    if need_anchor:
        anchor_name = f"{prefix}_anchor.png"
        anchor_png = input_dir / anchor_name
        mid_frame = max(0, frames // 2)
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-i", str(src),
             "-vf", f"fps={fps},select=eq(n\\,{mid_frame}),scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1",
             "-vframes", "1", str(anchor_png)],
            check=True,
        )
        if anchor_png.is_file() and anchor_png.stat().st_size:
            out["anchor_png"] = anchor_name
    return out


def _concat_clips(clip_specs: list[tuple[Path, int]], dest: Path, *, width: int, height: int, fps: int = 24) -> None:
    ffmpeg = _ffmpeg()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="h3-cloud-concat-") as tmp:
        norm_paths = []
        for idx, (src, frames) in enumerate(clip_specs):
            part = Path(tmp) / f"seg_{idx:03d}.mp4"
            dur = frames / fps
            vf = _trim_filter(frames, width, height, fps)
            cmd = [ffmpeg, "-y", "-v", "error", "-i", str(src)]
            if _has_audio(src):
                af = f"atrim=start=0:end={dur:.6f},asetpts=PTS-STARTPTS,apad=whole_dur={dur:.6f},afade=t=in:st=0:d=0.015,afade=t=out:st={max(0.0, dur - 0.015):.6f}:d=0.015"
                cmd += ["-vf", vf, "-af", af, "-map", "0:v:0", "-map", "0:a:0"]
            else:
                cmd += ["-f", "lavfi", "-t", f"{dur:.6f}", "-i", "anullsrc=r=44100:cl=stereo",
                        "-vf", vf, "-map", "0:v:0", "-map", "1:a:0"]
            cmd += [
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", "-t", f"{dur:.6f}",
                str(part),
            ]
            subprocess.run(cmd, check=True)
            norm_paths.append(part)
        lst = Path(tmp) / "concat.txt"
        lst.write_text("\n".join(f"file '{p.as_posix()}'" for p in norm_paths) + "\n", encoding="utf-8")
        out_part = dest.with_name(f".{dest.stem}.{uuid.uuid4().hex}.part.mp4")
        try:
            subprocess.run(
                [ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                 "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", "-movflags", "+faststart",
                 "-f", "mp4", str(out_part)],
                check=True,
            )
            out_part.replace(dest)
        finally:
            out_part.unlink(missing_ok=True)


def _loopback_json(path: str, payload: dict | None = None, *, token: str = "", timeout: int = 30) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:8188" + path,
        data=data,
        method="POST" if data is not None else "GET",
        headers={"Content-Type": "application/json"},
    )
    if token:
        req.add_unredirected_header("Authorization", "Bearer " + token)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw.decode("utf-8")) if raw else {}


def _extract_video_output(entry: dict) -> dict | None:
    files = drive_outputs._extract_outputs(entry)
    for item in files:
        if item["kind"] in ("videos", "gifs") or item["filename"].lower().endswith((".mp4", ".mov", ".webm", ".mkv")):
            return item
    return files[0] if files else None


def _run_series_worker(series_id: str, output_dir: Path, input_dir: Path,
                       drive_root: Path | None, local_token: str) -> None:
    with _LOCK:
        series = _SERIES.get(series_id)
        if not series:
            return
        plan = copy.deepcopy(series["plan_segments"])
        width = int(series["width"])
        height = int(series["height"])
        fps = int(series.get("fps") or 24)
        tail_seconds = float(series.get("tail_seconds") or 3.0)

    def update(**fields):
        with _LOCK:
            if series_id in _SERIES:
                _SERIES[series_id].update(fields, updated_at=time.time())
                snap = copy.deepcopy(_SERIES[series_id])
            else:
                return
        _save_state(snap, output_dir, drive_root)

    clip_paths: list[tuple[Path, int]] = []
    anchor_png = ""
    prev_tail = {}
    need_anchor = any(ANCHOR_IMAGE_PLACEHOLDER in json.dumps(seg["workflow"]) for seg in plan)

    try:
        update(status="running", current_index=0)
        for idx, seg in enumerate(plan):
            if series_id in _CANCEL:
                update(status="cancelled", error="任务已取消。")
                return
            wf = copy.deepcopy(seg["workflow"])
            if idx > 0:
                replacements = {
                    TAIL_VIDEO_PLACEHOLDER: prev_tail.get("tail_mp4", ""),
                    TAIL_IMAGE_PLACEHOLDER: prev_tail.get("tail_png", ""),
                }
                if anchor_png:
                    replacements[ANCHOR_IMAGE_PLACEHOLDER] = anchor_png
                wf = _replace_placeholders(wf, replacements)

            req_id = f"{series_id}_s{idx}_{uuid.uuid4().hex[:8]}"
            res = _loopback_json(
                "/prompt",
                {"prompt": wf, "client_id": f"h3-cloud-{series_id}", "prompt_id": req_id,
                 "extra_data": {"h3_request_id": req_id, "h3_cloud_series": series_id, "h3_segment": idx}},
                token=local_token,
            )
            pid = str(res.get("prompt_id") or req_id)
            with _LOCK:
                _SERIES[series_id]["current_index"] = idx
                _SERIES[series_id]["current_prompt_id"] = pid
                _SERIES[series_id]["segments"][idx].update(status="running", prompt_id=pid)
                snap = copy.deepcopy(_SERIES[series_id])
            _save_state(snap, output_dir, drive_root)

            # Wait for loopback ComfyUI to finish this segment.
            entry = None
            while True:
                if series_id in _CANCEL:
                    try:
                        _loopback_json("/interrupt", {"prompt_id": pid}, token=local_token, timeout=10)
                    except Exception:
                        pass
                    update(status="cancelled", error="任务已取消。")
                    return
                hist = _loopback_json(f"/history/{urllib.parse.quote(pid)}", token=local_token, timeout=20)
                if isinstance(hist, dict) and isinstance(hist.get(pid), dict):
                    entry = hist[pid]
                    break
                time.sleep(2.5)

            st = entry.get("status") or {}
            msgs = st.get("messages") or []
            if st.get("status_str") == "error" or any(m and m[0] == "execution_error" for m in msgs):
                raise RuntimeError(f"第 {idx + 1} 段在 ComfyUI 执行失败。")
            if any(m and m[0] == "execution_interrupted" for m in msgs):
                update(status="cancelled", error=f"第 {idx + 1} 段已中止。")
                return

            video = _extract_video_output(entry)
            if not video:
                raise RuntimeError(f"第 {idx + 1} 段未产生视频输出。")
            rel = drive_outputs._safe_rel(video.get("subfolder", ""), video["filename"])
            clip_path = (output_dir / rel).resolve()
            if not clip_path.is_file():
                raise RuntimeError(f"第 {idx + 1} 段输出文件缺失：{video['filename']}")

            if drive_root:
                try:
                    drive_outputs.backup_history_entry(pid, entry, output_dir, drive_root)
                except OSError:
                    pass

            seg_frames = int(seg["frames"])
            clip_paths.append((clip_path, seg_frames))
            with _LOCK:
                _SERIES[series_id]["segments"][idx].update(
                    status="done", prompt_id=pid, remote_output=video,
                )
                snap = copy.deepcopy(_SERIES[series_id])
            _save_state(snap, output_dir, drive_root)

            if idx + 1 < len(plan):
                prev_tail = _extract_tail_artifacts(
                    clip_path, input_dir, f"h3c_{series_id}_s{idx}",
                    frames=seg_frames, width=width, height=height,
                    tail_seconds=tail_seconds, fps=fps,
                    need_anchor=(idx == 0 and need_anchor),
                )
                if idx == 0 and prev_tail.get("anchor_png"):
                    anchor_png = prev_tail["anchor_png"]

        # All segments done: stitch the final film right on Colab and mirror to Drive!
        final_name = f"h3_cloud_{series_id}.mp4"
        final_path = output_dir / final_name
        _concat_clips(clip_paths, final_path, width=width, height=height, fps=fps)
        final_info = {"kind": "videos", "filename": final_name, "subfolder": "", "type": "output"}
        if drive_root:
            try:
                fake_entry = {
                    "status": {"status_str": "success", "completed": True, "messages": []},
                    "prompt": [0, f"cloud_{series_id}", {}, {"h3_request_id": series_id}],
                    "outputs": {"cloud_concat": {"videos": [final_info]}},
                }
                drive_outputs.backup_history_entry(f"cloud_{series_id}", fake_entry, output_dir, drive_root)
            except OSError:
                pass
        update(status="done", current_prompt_id=None, final_output=final_info, finished_at=time.time())
    except Exception as exc:
        update(status="error", current_prompt_id=None, error=str(exc), finished_at=time.time())
    finally:
        _CANCEL.discard(series_id)


def start_series(req: dict, *, output_dir: Path, input_dir: Path,
                 drive_root: Path | None = None, local_token: str = "",
                 spawn: bool = True) -> dict:
    if not isinstance(req, dict):
        raise ValueError("云端分段请求格式无效。")
    sid = _valid_id(req.get("series_id", ""))
    segments = req.get("segments")
    if not isinstance(segments, list) or not 2 <= len(segments) <= 16:
        raise ValueError("云端分段任务需要 2 至 16 段。")
    width = int(req.get("width") or 0)
    height = int(req.get("height") or 0)
    if width < 64 or height < 64:
        raise ValueError("画面尺寸无效。")
    plan = []
    seg_states = []
    for i, seg in enumerate(segments):
        if not isinstance(seg, dict) or not isinstance(seg.get("workflow"), dict):
            raise ValueError(f"第 {i + 1} 段缺少有效的 ComfyUI 工作流。")
        frames = int(seg.get("frames") or 0)
        if not 1 <= frames <= 400:
            raise ValueError(f"第 {i + 1} 段帧数无效。")
        plan.append({"index": i, "frames": frames, "workflow": seg["workflow"]})
        seg_states.append({"index": i, "frames": frames, "status": "queued", "prompt_id": None, "remote_output": None})

    record = {
        "version": 1,
        "series_id": sid,
        "status": "queued",
        "width": width,
        "height": height,
        "fps": int(req.get("fps") or 24),
        "tail_seconds": float(req.get("tail_seconds") or 3.0),
        "total_segments": len(plan),
        "current_index": 0,
        "current_prompt_id": None,
        "segments": seg_states,
        "final_output": None,
        "error": None,
        "created_at": time.time(),
        "updated_at": time.time(),
        "plan_segments": plan,
    }
    with _LOCK:
        if sid in _SERIES and _SERIES[sid].get("status") in ("queued", "running"):
            raise ValueError("该云端分段任务已在运行中。")
        _CANCEL.discard(sid)
        _SERIES[sid] = record
    _save_state(record, output_dir, drive_root)
    if spawn:
        threading.Thread(
            target=_run_series_worker,
            args=(sid, output_dir, input_dir, drive_root, local_token),
            name=f"h3-cloud-{sid}",
            daemon=True,
        ).start()
    return {k: v for k, v in record.items() if k != "plan_segments"}


def cancel_series(series_id: str, *, local_token: str = "") -> dict:
    sid = _valid_id(series_id)
    pid = None
    with _LOCK:
        item = _SERIES.get(sid)
        if not item:
            raise FileNotFoundError("未找到该云端分段任务。")
        _CANCEL.add(sid)
        pid = item.get("current_prompt_id")
    if pid:
        try:
            _loopback_json("/interrupt", {"prompt_id": pid}, token=local_token, timeout=10)
        except Exception:
            pass
    return {"ok": True, "series_id": sid, "cancelling": True}


def register(routes) -> None:
    import folder_paths
    from aiohttp import web

    output_dir = Path(folder_paths.get_output_directory())
    input_dir = Path(folder_paths.get_input_directory())
    drive_env = os.environ.get("H3_OUTPUT_DRIVE", "").strip()
    drive_root = Path(drive_env) if drive_env else None
    if drive_root and drive_root.is_symlink():
        drive_root = None

    def _req_token(request) -> str:
        auth = request.headers.get("Authorization", "")
        return auth[7:].strip() if auth.startswith("Bearer ") else ""

    @routes.get("/h3/cloud/series")
    async def api_list(request):
        return web.json_response({"ok": True, "enabled": True, "items": list_series(output_dir, drive_root)})

    @routes.post("/h3/cloud/series")
    async def api_start(request):
        try:
            body = await request.json()
            item = start_series(
                body,
                output_dir=output_dir,
                input_dir=input_dir,
                drive_root=drive_root,
                local_token=_req_token(request),
            )
            return web.json_response({"ok": True, "item": item})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"启动云端分段任务失败：{exc}"}, status=500)

    @routes.get("/h3/cloud/series/{series_id}")
    async def api_get(request):
        try:
            sid = _valid_id(request.match_info["series_id"])
            item = _load_state(sid, output_dir, drive_root)
            if not item:
                return web.json_response({"ok": False, "error": "未找到该云端分段任务。"}, status=404)
            return web.json_response({"ok": True, "item": item})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    @routes.post("/h3/cloud/series/{series_id}/cancel")
    async def api_cancel(request):
        try:
            sid = _valid_id(request.match_info["series_id"])
            res = cancel_series(sid, local_token=_req_token(request))
            return web.json_response(res)
        except FileNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
