"""Local asset library, job submission, remote upload sync, progress estimation, and auto-download."""
from __future__ import annotations

import copy
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .comfy_client import COMFY, MONITOR
from .config import (
    ASSETS_PATH,
    DEFAULT_STATS,
    FPS,
    JOBS_PATH,
    LIBRARY_DIR,
    OUTPUTS_DIR,
    STATS_PATH,
    STORAGE_LOCK,
    THUMBS_DIR,
    TMP_DIR,
    ensure_dirs,
    load_config,
    load_json,
    save_json,
)
from .media import conform_video, detect_kind, extract_last_frame, join_clips, make_thumbnail, probe_media
from .rewriter import raw_video_prompt, replace_mentions, rewrite_image_prompt, rewrite_video_prompt
from .workflows import (
    build_enhanced_video_workflow,
    build_lite_video_workflow,
    build_ph3_image_workflow,
    check_image_wiring,
    execution_error,
    find_saved_image,
    find_saved_video,
    image_dims,
    video_dims,
)

REFRESH_LOCK = threading.Lock()
REF_WORK = 1280 * 720 * 240  # baseline reference work unit


def _safe_filename(name: str) -> str:
    clean = Path(name).name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(clean).stem).strip("._") or "asset"
    ext = Path(clean).suffix.lower()
    return f"{stem[:48]}{ext}"


# ------------------------------------------------------------------ Asset Library


def list_assets() -> list[dict[str, Any]]:
    with STORAGE_LOCK:
        ensure_dirs()
        return load_json(ASSETS_PATH, [])


def get_asset(asset_id: str) -> dict[str, Any]:
    for item in list_assets():
        if item["id"] == asset_id:
            return item
    raise ValueError(f"素材不存在：{asset_id}")


def add_asset_bytes(filename: str, data: bytes) -> dict[str, Any]:
    ensure_dirs()
    kind = detect_kind(filename)
    aid = uuid.uuid4().hex[:10]
    safe = _safe_filename(filename)
    stored_name = f"{aid}_{safe}"
    dest = LIBRARY_DIR / stored_name
    dest.write_bytes(data)

    meta = probe_media(dest, kind)
    thumb_name = f"{aid}.jpg"
    has_thumb = make_thumbnail(dest, kind, THUMBS_DIR / thumb_name)

    item = {
        "id": aid,
        "name": Path(filename).name,
        "kind": kind,
        "file": stored_name,
        "remote_name": f"h3s_{stored_name}",
        "thumb": thumb_name if has_thumb else None,
        "width": meta.get("width"),
        "height": meta.get("height"),
        "duration": meta.get("duration"),
        "has_audio": bool(meta.get("has_audio")),
        "size_bytes": len(data),
        "created": time.time(),
    }
    with STORAGE_LOCK:
        assets = load_json(ASSETS_PATH, [])
        assets.insert(0, item)
        save_json(ASSETS_PATH, assets)
    return item


def add_asset_file(path: Path) -> dict[str, Any]:
    return add_asset_bytes(path.name, path.read_bytes())


def delete_asset(asset_id: str) -> None:
    with STORAGE_LOCK:
        assets = load_json(ASSETS_PATH, [])
        target = next((a for a in assets if a["id"] == asset_id), None)
        if not target:
            return
        assets = [a for a in assets if a["id"] != asset_id]
        save_json(ASSETS_PATH, assets)
    (LIBRARY_DIR / target["file"]).unlink(missing_ok=True)
    if target.get("thumb"):
        (THUMBS_DIR / target["thumb"]).unlink(missing_ok=True)


def asset_with_path(item: dict[str, Any], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    out = dict(item)
    out["local_path"] = str(LIBRARY_DIR / item["file"])
    if extra:
        out.update(extra)
    return out


# ------------------------------------------------------------------ Input resolution


def resolve_video_inputs(req: dict[str, Any]) -> tuple[str, dict[str, list[dict[str, Any]]], str, dict[str, Any] | None]:
    mode = req.get("mode", "ref")
    prompt = str(req.get("prompt") or "")
    index = {a["id"]: a for a in list_assets()}

    if mode == "ref":
        tray_by_kind: dict[str, list[dict[str, Any]]] = {"image": [], "video": [], "audio": []}
        extend_src: dict[str, Any] | None = None
        for entry in req.get("tray") or []:
            aid = entry["id"] if isinstance(entry, dict) else str(entry)
            item = index.get(aid)
            if not item:
                raise ValueError(f"素材库中找不到素材：{aid}")
            is_ext = isinstance(entry, dict) and bool(entry.get("extend"))
            use_audio = True if not isinstance(entry, dict) else bool(entry.get("use_audio", True))
            if is_ext:
                if item["kind"] != "video":
                    raise ValueError("只有视频素材可以勾选「延伸原片」。")
                if extend_src is not None:
                    raise ValueError("每次只能延伸一支原视频。")
                extend_src = asset_with_path(item)
            else:
                tray_by_kind[item["kind"]].append(asset_with_path(item, {"use_audio": use_audio}))

        tagged, chosen = replace_mentions(prompt, tray_by_kind)
        if len(chosen["image"]) > (8 if extend_src else 9):
            raise ValueError("参考图片最多 9 张（延伸视频时最多 8 张）。")
        if len(chosen["video"]) > 3:
            raise ValueError("参考视频最多 3 支。")
        if len(chosen["audio"]) > 3:
            raise ValueError("参考音频最多 3 段。")

        if extend_src:
            # Extract last frame of source video as an extra reference picture for continuity
            lf_path = TMP_DIR / f"lastframe_{extend_src['id']}.png"
            extract_last_frame(Path(extend_src["local_path"]), lf_path)
            chosen["image"].append(
                {
                    "id": f"ext_lf_{extend_src['id']}",
                    "name": f"{extend_src['name']} (tail frame)",
                    "kind": "image",
                    "local_path": str(lf_path),
                    "remote_name": f"h3s_lf_{extend_src['id']}.png",
                }
            )
        return tagged, chosen, "Ref2VA", extend_src

    chosen = {"image": [], "video": [], "audio": []}
    if mode == "frames":
        first_id = req.get("first_id")
        last_id = req.get("last_id")
        if not first_id and not last_id:
            raise ValueError("首尾帧模式至少需要指定首帧或尾帧图片。")
        for aid in (first_id, last_id):
            if aid:
                item = index.get(aid)
                if not item or item["kind"] != "image":
                    raise ValueError("首帧与尾帧必须是图片素材。")
                chosen["image"].append(asset_with_path(item))
        task = "FL2VA" if (first_id and last_id) else ("I2VA" if first_id else "L2VA")
        return prompt, chosen, task, None

    if mode == "text":
        return prompt, chosen, "T2VA", None
    raise ValueError(f"未知的视频模式：{mode}")


def resolve_image_inputs(req: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    prompt = str(req.get("prompt") or "")
    index = {a["id"]: a for a in list_assets()}
    img_tray: list[dict[str, Any]] = []
    for entry in req.get("tray") or []:
        aid = entry["id"] if isinstance(entry, dict) else str(entry)
        item = index.get(aid)
        if item and item["kind"] == "image":
            img_tray.append(asset_with_path(item))
    tagged, chosen = replace_mentions(prompt, {"image": img_tray, "video": [], "audio": []})
    refs = chosen["image"]
    if len(refs) > 8:
        raise ValueError("P-H3-Image 最多支持 8 张参考图（第 1 张为待编辑主图）。")
    return tagged, refs


# ------------------------------------------------------------------ Rewrite API wrapper


def run_rewrite(req: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    mode = req.get("mode", "ref")
    if mode == "image":
        tagged, refs = resolve_image_inputs(req)
        if not tagged.strip():
            raise ValueError("请先输入图片描述。")
        return rewrite_image_prompt(cfg, tagged, refs)
    tagged, chosen, task, extend_src = resolve_video_inputs(req)
    if not tagged.strip():
        raise ValueError("请先输入视频描述。")
    duration = float(req.get("seconds", 10))
    return rewrite_video_prompt(cfg, tagged, chosen, task, duration, extend_src)


# ------------------------------------------------------------------ Job submission


def _upload_chosen_to_colab(colab_url: str, chosen: dict[str, list[dict[str, Any]]]) -> None:
    for kind in ("image", "video", "audio"):
        for item in chosen.get(kind, []):
            lp = Path(item["local_path"])
            remote_ref = COMFY.upload_file(colab_url, lp, remote_name=item["remote_name"])
            item["remote_name"] = remote_ref


def submit_video_job(req: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    colab_url = cfg.get("colab_url", "")
    if not colab_url:
        raise ValueError("尚未配置 Colab 算力地址，请先在顶部输入 trycloudflare 链接并连接。")

    mode = req.get("mode", "ref")
    seconds = max(4.0, min(15.0, float(req.get("seconds", 10))))
    engine = req.get("engine", "enhanced")  # "enhanced" | "lite"
    tagged, chosen, task, extend_src = resolve_video_inputs(req)

    if extend_src and engine == "lite":
        raise ValueError("视频延伸需要 Enhanced 引擎（Motion Context 节点），请切换为 SelfLift 增强引擎。")

    final_prompt = str(req.get("final_prompt") or "").strip()
    if not final_prompt:
        if not tagged.strip():
            raise ValueError("请输入提示词。")
        final_prompt = raw_video_prompt(tagged, task, seconds, chosen, extend_src)

    auto_size = None
    if extend_src and extend_src.get("width") and extend_src.get("height"):
        auto_size = (int(extend_src["width"]), int(extend_src["height"]))
    elif task in ("I2VA", "FL2VA", "L2VA") and chosen["image"]:
        first = chosen["image"][0]
        if first.get("width") and first.get("height"):
            auto_size = (int(first["width"]), int(first["height"]))
    size = video_dims(str(req.get("aspect", "16:9")), str(req.get("resolution", "540p")), auto_size)

    # Upload referenced media files to Colab ComfyUI
    _upload_chosen_to_colab(colab_url, chosen)

    job_tmp_id = uuid.uuid4().hex[:10]
    extend_tail_remote = None
    tail_local: Path | None = None
    if extend_src:
        tail_name = f"h3s_tail_{job_tmp_id}.mp4"
        tail_local = TMP_DIR / tail_name
        conform_video(
            Path(extend_src["local_path"]),
            tail_local,
            size[0],
            size[1],
            bool(extend_src.get("has_audio")),
            tail=float(cfg["extend"]["tail_seconds"]),
        )
        extend_tail_remote = COMFY.upload_file(colab_url, tail_local, remote_name=tail_name, force=True)

    fast = bool(req.get("fast", True))
    intensity = str(req.get("intensity", "off"))
    if engine == "lite":
        wf, seed, total_steps, transition_step = build_lite_video_workflow(
            final_prompt,
            task,
            chosen,
            seconds=seconds,
            size=size,
            seed=req.get("seed", -1),
            steps=6,
        )
    else:
        wf, seed, total_steps, transition_step = build_enhanced_video_workflow(
            cfg,
            final_prompt,
            task,
            chosen,
            seconds=seconds,
            size=size,
            fast=fast,
            intensity=intensity,
            seed=req.get("seed", -1),
            extend_tail_remote=extend_tail_remote,
        )

    prompt_id = COMFY.queue_prompt(colab_url, wf, MONITOR.client_id)
    if tail_local:
        tail_local.unlink(missing_ok=True)

    job: dict[str, Any] = {
        "id": prompt_id,
        "colab_url": colab_url,
        "created": time.time(),
        "status": "queued",
        "mode": mode,
        "task": task,
        "engine": engine,
        "prompt": req.get("prompt", ""),
        "final_prompt": final_prompt,
        "seed": seed,
        "aspect": req.get("aspect", "16:9"),
        "resolution": req.get("resolution", "540p"),
        "width": size[0],
        "height": size[1],
        "seconds": seconds,
        "intensity": intensity,
        "fast": fast,
        "steps": total_steps,
        "transition_step": transition_step,
        "tray": req.get("tray", []),
        "first_id": req.get("first_id"),
        "last_id": req.get("last_id"),
    }
    if extend_src:
        job["extend"] = {
            "source_id": extend_src["id"],
            "source_name": extend_src["name"],
            "has_audio": bool(extend_src.get("has_audio")),
        }

    with STORAGE_LOCK:
        jobs = load_json(JOBS_PATH, [])
        jobs.insert(0, job)
        save_json(JOBS_PATH, jobs)
    return job


def submit_image_job(req: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    colab_url = cfg.get("colab_url", "")
    if not colab_url:
        raise ValueError("尚未配置 Colab 算力地址，请先在顶部输入 trycloudflare 链接并连接。")

    tagged, refs = resolve_image_inputs(req)
    final_prompt = str(req.get("final_prompt") or "").strip() or tagged.strip()
    if not final_prompt:
        raise ValueError("请输入图片描述。")

    first_size = None
    if refs and refs[0].get("width") and refs[0].get("height"):
        first_size = (int(refs[0]["width"]), int(refs[0]["height"]))
    size = image_dims(str(req.get("aspect", "auto")), str(req.get("image_size", "1.3K")), first_size)

    for item in refs:
        item["remote_name"] = COMFY.upload_file(colab_url, Path(item["local_path"]), remote_name=item["remote_name"])

    wf, seed = build_ph3_image_workflow(cfg, final_prompt, size, refs, seed=req.get("seed", -1))
    prompt_id = COMFY.queue_prompt(colab_url, wf, MONITOR.client_id)

    job: dict[str, Any] = {
        "id": prompt_id,
        "colab_url": colab_url,
        "created": time.time(),
        "status": "queued",
        "mode": "image",
        "task": "Edit" if refs else "T2I",
        "engine": "ph3",
        "prompt": req.get("prompt", ""),
        "final_prompt": final_prompt,
        "seed": seed,
        "aspect": req.get("aspect", "auto"),
        "image_size": req.get("image_size", "1.3K"),
        "width": size[0],
        "height": size[1],
        "steps": 8,
        "tray": req.get("tray", []),
        "refs": [r["remote_name"] for r in refs],
    }
    with STORAGE_LOCK:
        jobs = load_json(JOBS_PATH, [])
        jobs.insert(0, job)
        save_json(JOBS_PATH, jobs)
    return job


# ------------------------------------------------------------------ Progress & ETA


def _estimate_job(job: dict[str, Any], st: dict[str, Any] | None, stats: dict[str, Any]) -> dict[str, Any]:
    if job["status"] == "downloading":
        return {"stage": "downloading", "label": "下载成品到本地", "percent": 96, "eta": 8, "step": job.get("steps", 0), "max": job.get("steps", 0), "live": True}
    if job["status"] == "joining":
        return {"stage": "joining", "label": "无缝拼接原视频", "percent": 98, "eta": 5, "step": job.get("steps", 0), "max": job.get("steps", 0), "live": True}

    total_steps = int(job.get("steps") or 8)
    low_steps = int(job.get("transition_step") or 0)
    is_img = job.get("mode") == "image"

    if not st or not st.get("started"):
        eta = (stats.get("img_pre", 18) + total_steps * stats.get("img_step", 2.2)) if is_img else 180
        return {"stage": "queued", "label": "排队中", "percent": 2, "eta": round(eta), "step": 0, "max": total_steps, "live": MONITOR.connected}

    elapsed = max(0.0, time.time() - st["started"])
    steps = st.get("steps") or []
    cur_step = steps[-1][1] if steps else 0

    if is_img:
        pre = float(stats.get("img_pre", 18.0))
        sp = float(stats.get("img_step", 2.2))
        if not steps:
            pct = max(3, min(28, int(100 * elapsed / (elapsed + pre + total_steps * sp))))
            return {"stage": "prepare", "label": "加载 P-H3 模型", "percent": pct, "eta": round(max(3.0, pre - elapsed) + total_steps * sp), "step": 0, "max": total_steps, "live": MONITOR.connected}
        durs = [steps[i][0] - steps[i - 1][0] for i in range(1, len(steps))]
        if durs:
            sp = sorted(durs)[len(durs) // 2]
        if cur_step >= total_steps:
            return {"stage": "decode", "label": "VAE 解码图像", "percent": 94, "eta": 4, "step": cur_step, "max": total_steps, "live": MONITOR.connected}
        rem = (total_steps - cur_step) * sp + 4
        pct = max(10, min(93, int(100 * elapsed / (elapsed + rem))))
        return {"stage": "draw", "label": f"生图采样 {cur_step}/{total_steps}", "percent": pct, "eta": round(rem), "step": cur_step, "max": total_steps, "live": MONITOR.connected}

    work = max(1.0, float(job.get("width", 960)) * float(job.get("height", 544)) * (float(job.get("seconds", 10)) * FPS + 1))
    ratio = work / REF_WORK
    lin, att = ratio ** 1.0, ratio ** 1.2
    pre = float(stats.get("pre", 22.0)) * lin
    low_sp = float(stats.get("low_step", 6.5)) * att
    high_sp = float(stats.get("high_step", 18.0)) * att
    post = float(stats.get("post", 24.0)) * lin

    if not steps:
        rem = max(5.0, pre - elapsed) + low_steps * low_sp + max(1, total_steps - low_steps) * high_sp + post
        pct = max(3, min(20, int(100 * elapsed / (elapsed + rem))))
        return {"stage": "prepare", "label": "编码条件与加载模型", "percent": pct, "eta": round(rem), "step": 0, "max": total_steps, "live": MONITOR.connected}

    if cur_step >= total_steps:
        return {"stage": "decode", "label": "音视频 VAE 解码", "percent": 92, "eta": round(post), "step": cur_step, "max": total_steps, "live": MONITOR.connected}

    durs = [steps[i][0] - steps[i - 1][0] for i in range(1, len(steps))]
    med = sorted(durs)[len(durs) // 2] if durs else (low_sp if cur_step <= low_steps else high_sp)

    if low_steps > 0 and cur_step <= low_steps:
        rem = (low_steps - cur_step) * med + (total_steps - low_steps) * max(high_sp, med * 2.2) + post
        label = f"低分采样 {cur_step}/{total_steps}"
        stage = "low"
    else:
        rem = (total_steps - cur_step) * med + post
        label = f"高分精绘 {cur_step}/{total_steps}" if low_steps > 0 else f"采样 {cur_step}/{total_steps}"
        stage = "high"

    pct = max(10, min(91, int(100 * elapsed / (elapsed + rem))))
    return {"stage": stage, "label": label, "percent": pct, "eta": round(rem), "step": cur_step, "max": total_steps, "live": MONITOR.connected}


# ------------------------------------------------------------------ Job Refresh & Auto-download


def _update_job_fields(job_id: str, **fields: Any) -> None:
    with STORAGE_LOCK:
        jobs = load_json(JOBS_PATH, [])
        for j in jobs:
            if j["id"] == job_id:
                j.update(fields)
                break
        save_json(JOBS_PATH, jobs)


def _download_worker(job: dict[str, Any], remote_file: dict[str, Any]) -> None:
    job_id = job["id"]
    colab_url = job.get("colab_url") or load_config().get("colab_url", "")
    is_img = job.get("mode") == "image"
    try:
        OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
        if is_img:
            ext = Path(remote_file.get("filename", "out.png")).suffix or ".png"
            local_name = f"{job_id}{ext}"
            COMFY.download_view(colab_url, remote_file, OUTPUTS_DIR / local_name)
            _update_job_fields(job_id, status="done", local_file=local_name, finished=time.time())
            return

        if job.get("extend"):
            part_path = TMP_DIR / f"{job_id}_part.mp4"
            COMFY.download_view(colab_url, remote_file, part_path)
            _update_job_fields(job_id, status="joining")
            src = get_asset(job["extend"]["source_id"])
            full_src = TMP_DIR / f"{job_id}_src.mp4"
            conform_video(
                LIBRARY_DIR / src["file"],
                full_src,
                int(job["width"]),
                int(job["height"]),
                bool(src.get("has_audio")),
            )
            full_name = f"{job_id}_full.mp4"
            join_clips(full_src, part_path, OUTPUTS_DIR / full_name)
            # Also save the raw generated clip
            clip_name = f"{job_id}_clip.mp4"
            shutil.move(str(part_path), str(OUTPUTS_DIR / clip_name))
            full_src.unlink(missing_ok=True)
            _update_job_fields(
                job_id,
                status="done",
                local_file=full_name,
                clip_file=clip_name,
                finished=time.time(),
            )
        else:
            local_name = f"{job_id}.mp4"
            COMFY.download_view(colab_url, remote_file, OUTPUTS_DIR / local_name)
            _update_job_fields(job_id, status="done", local_file=local_name, finished=time.time())
    except Exception as exc:
        _update_job_fields(job_id, status="error", error=f"拉取/合成成品失败：{exc}", finished=time.time())


def refresh_jobs() -> list[dict[str, Any]]:
    with REFRESH_LOCK:
        with STORAGE_LOCK:
            jobs = load_json(JOBS_PATH, [])
        pending = [j for j in jobs if j["status"] in ("queued", "running")]
        if pending:
            # Group pending jobs by colab_url
            urls = {j.get("colab_url") or load_config().get("colab_url", "") for j in pending}
            running_ids: set[str] = set()
            for u in urls:
                if not u:
                    continue
                try:
                    q = COMFY.get_queue(u)
                    running_ids.update(item[1] for item in (q.get("queue_running") or []) if len(item) > 1)
                except Exception:
                    pass

            changed = False
            for job in pending:
                u = job.get("colab_url") or load_config().get("colab_url", "")
                if not u:
                    continue
                try:
                    entry = COMFY.get_history(u, job["id"])
                except Exception:
                    continue

                if entry:
                    changed = True
                    if (entry.get("status") or {}).get("status_str") == "error":
                        job["status"] = "error"
                        job["error"] = execution_error(entry)
                        job["finished"] = time.time()
                        continue

                    if job.get("mode") == "image":
                        miswired = check_image_wiring(entry, job.get("refs") or [])
                        if miswired:
                            job["status"] = "error"
                            job["error"] = miswired
                            job["finished"] = time.time()
                            continue
                        img_info = find_saved_image(entry)
                        if not img_info:
                            job["status"] = "error"
                            job["error"] = "ComfyUI 完成但未找到输出图片。"
                            job["finished"] = time.time()
                            continue
                        job["remote_output"] = img_info
                        job["status"] = "downloading"
                        threading.Thread(target=_download_worker, args=(copy.deepcopy(job), img_info), daemon=True).start()
                    else:
                        vid_info = find_saved_video(entry)
                        if not vid_info:
                            job["status"] = "error"
                            job["error"] = "ComfyUI 完成但未找到输出视频。"
                            job["finished"] = time.time()
                            continue
                        job["remote_output"] = vid_info
                        job["status"] = "downloading"
                        threading.Thread(target=_download_worker, args=(copy.deepcopy(job), vid_info), daemon=True).start()
                elif job["id"] in running_ids and job["status"] != "running":
                    job["status"] = "running"
                    changed = True

            if changed:
                with STORAGE_LOCK:
                    stored = {j["id"]: j for j in load_json(JOBS_PATH, [])}
                    for j in pending:
                        stored[j["id"]] = j
                    jobs = sorted(stored.values(), key=lambda x: -float(x.get("created", 0)))
                    save_json(JOBS_PATH, jobs)

        stats = load_json(STATS_PATH, DEFAULT_STATS)
        out = []
        for job in jobs:
            item = copy.deepcopy(job)
            if item["status"] in ("queued", "running", "downloading", "joining"):
                item["progress"] = _estimate_job(item, MONITOR.snapshot(item["id"]), stats)
            out.append(item)
        return out


def cancel_job(job_id: str) -> None:
    cfg = load_config()
    if cfg.get("colab_url"):
        try:
            COMFY.interrupt(cfg["colab_url"])
        except Exception:
            pass
    _update_job_fields(job_id, status="error", error="用户已中止任务", finished=time.time())


def delete_job(job_id: str) -> None:
    with STORAGE_LOCK:
        jobs = load_json(JOBS_PATH, [])
        target = next((j for j in jobs if j["id"] == job_id), None)
        if not target:
            return
        jobs = [j for j in jobs if j["id"] != job_id]
        save_json(JOBS_PATH, jobs)
    for key in ("local_file", "clip_file"):
        if target.get(key):
            (OUTPUTS_DIR / target[key]).unlink(missing_ok=True)


def save_output_to_library(job_id: str) -> dict[str, Any]:
    with STORAGE_LOCK:
        jobs = load_json(JOBS_PATH, [])
        target = next((j for j in jobs if j["id"] == job_id), None)
    if not target or not target.get("local_file"):
        raise ValueError("该任务还没有已下载的本地成品。")
    src = OUTPUTS_DIR / target["local_file"]
    if not src.is_file():
        raise ValueError("本地成品文件不存在。")
    label = f"h3_{target.get('task', 'out').lower()}_{job_id[:6]}{src.suffix}"
    return add_asset_bytes(label, src.read_bytes())
