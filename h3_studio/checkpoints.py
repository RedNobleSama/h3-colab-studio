"""Persistent task checkpoints for pausing, saving, and resuming jobs across Colab runtimes."""
from __future__ import annotations

import copy
import re
import time
from pathlib import Path
from typing import Any

from . import config

_JOB_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _folder() -> Path:
    folder = config.DATA_DIR / "checkpoints"
    if folder.is_symlink():
        raise ValueError("任务节点目录不能使用符号链接。")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _path(job_id: str) -> Path:
    if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
        raise ValueError("任务编号无效。")
    path = _folder() / f"{job_id}.json"
    if path.is_symlink():
        raise ValueError("任务节点文件不能使用符号链接。")
    return path


def _segment_progress(job: dict[str, Any]) -> tuple[int, int]:
    segments = job.get("segments")
    if not isinstance(segments, list) or not segments:
        done = 1 if job.get("local_file") and (config.OUTPUTS_DIR / str(job["local_file"])).is_file() else 0
        return done, 1
    done = 0
    for seg in segments:
        if isinstance(seg, dict) and seg.get("file"):
            if (config.OUTPUTS_DIR / str(seg["file"])).is_file():
                done += 1
    return done, len(segments)


def summary_of(record: dict[str, Any], live_job: dict[str, Any] | None = None) -> dict[str, Any]:
    job = live_job or record.get("snapshot") or {}
    done, total = _segment_progress(job)
    prompt = str(job.get("prompt") or job.get("final_prompt") or "").strip()
    excerpt = " ".join(prompt.split())[:60]
    return {
        "job_id": record["job_id"],
        "saved_at": record.get("saved_at", 0),
        "note": record.get("note", ""),
        "mode": job.get("mode", ""),
        "task": job.get("task", ""),
        "engine": job.get("engine", ""),
        "status": job.get("status", "paused"),
        "segmented": bool(job.get("segmented")),
        "completed_segments": done,
        "total_segments": total,
        "next_segment_index": int(job.get("segment_index") or 0) if job.get("segmented") else 0,
        "has_remote_output": bool(job.get("remote_output")),
        "colab_url": job.get("colab_url", ""),
        "prompt": excerpt,
        "live": live_job is not None,
    }


def save(job: dict[str, Any], *, note: str = "") -> dict[str, Any]:
    job_id = str(job.get("id") or "")
    path = _path(job_id)
    clean_note = " ".join(str(note or "").split())[:120]
    done, total = _segment_progress(job)
    record = {
        "version": 1,
        "job_id": job_id,
        "saved_at": time.time(),
        "note": clean_note,
        "completed_segments": done,
        "total_segments": total,
        "snapshot": copy.deepcopy(job),
    }
    config.save_json(path, record)
    return summary_of(record, job)


def read(job_id: str) -> dict[str, Any] | None:
    path = _path(job_id)
    if not path.is_file():
        return None
    data = config.load_json(path, None)
    if not isinstance(data, dict) or data.get("version") != 1 or data.get("job_id") != job_id:
        return None
    if not isinstance(data.get("snapshot"), dict):
        return None
    return data


def list_all(live_jobs: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    folder = _folder()
    by_id = {str(j.get("id")): j for j in (live_jobs or []) if isinstance(j, dict)}
    rows = []
    for path in folder.glob("*.json"):
        if path.is_symlink() or not path.is_file() or not _JOB_ID_RE.fullmatch(path.stem):
            continue
        rec = read(path.stem)
        if not rec:
            continue
        rows.append(summary_of(rec, by_id.get(rec["job_id"])))
    rows.sort(key=lambda r: float(r.get("saved_at") or 0), reverse=True)
    return rows


def delete(job_id: str) -> None:
    path = _path(job_id)
    path.unlink(missing_ok=True)
