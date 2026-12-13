"""Restart-safe, serial local exports. Only completed videos become studio jobs."""
from __future__ import annotations

import logging
import threading
import time
import uuid

from . import config, editing, jobs, postprocess

_LOG = logging.getLogger(__name__)
_ACTIVE = ("queued", "running")
_PUBLIC = ("id", "kind", "title", "project_id", "created", "status", "percent", "cancel_requested", "error", "job_id")
_LOCK = threading.Lock()
_WAKE = threading.Event()
_STOP = threading.Event()
_thread: threading.Thread | None = None


class _Cancelled(Exception):
    pass


def _load() -> list[dict]:
    return config.load_json(config.DATA_DIR / "edit_queue.json", [])


def _write(tasks: list[dict]) -> None:
    # Keep active items even if a long-running export has been overtaken by many cancellations.
    recent = [t for i, t in enumerate(tasks) if i < 100 or t["status"] in _ACTIVE]
    config.save_json(config.DATA_DIR / "edit_queue.json", recent)


def _find(tasks: list[dict], task_id: str) -> dict:
    for t in tasks:
        if t["id"] == task_id:
            return t
    raise ValueError("找不到这条本地导出任务。")


def _public(task: dict) -> dict:
    return {k: task[k] for k in _PUBLIC if k in task}


def list_tasks() -> list[dict]:
    with config.STORAGE_LOCK:
        return [_public(t) for t in _load()]


def submit(req: dict) -> dict:
    return _enqueue("edit", editing.validate_request(req))


def submit_post(job_id: str, req: dict) -> dict:
    return _enqueue("post", postprocess.queued_recipe(job_id, req))


def _enqueue(kind: str, recipe: dict) -> dict:
    with config.storage_transaction():
        tasks = _load()
        task = next((t for t in tasks if t["status"] in _ACTIVE and t.get("kind", "edit") == kind
                     and t["recipe"] == recipe), None)
        if task is None:
            task = dict(id=uuid.uuid4().hex, kind=kind, created=time.time(), title=recipe["title"],
                        recipe=recipe, status="queued", percent=0)
            if recipe.get("project_id"):
                task["project_id"] = recipe["project_id"]
            tasks.insert(0, task)
            _write(tasks)
    start()
    return _public(task)


def cancel(task_id: str) -> dict:
    with config.storage_transaction():
        tasks = _load()
        task = _find(tasks, task_id)
        if task["status"] == "queued":
            task["status"] = "cancelled"
        elif task["status"] == "running" and task["percent"] < 99:
            task["cancel_requested"] = True
        else:
            raise ValueError("此任务已结束或正在保存成片，无法取消。")
        _write(tasks)
    return _public(task)


def retry(task_id: str) -> dict:
    with config.storage_transaction():
        tasks = _load()
        task = _find(tasks, task_id)
        if task["status"] not in ("error", "cancelled"):
            raise ValueError("只能重试失败或已取消的本地导出。")
        if any(t["status"] in _ACTIVE and task["recipe"] == t["recipe"] for t in tasks):
            raise ValueError("相同任务已在导出队列中。")
        tasks.remove(task)
        task.update(status="queued", percent=0, created=time.time())
        task.pop("error", None)
        tasks.insert(0, task)
        _write(tasks)
    start()
    return _public(task)


def _finish(task: dict, *, job_id: str | None = None, error: str = "") -> None:
    cancelled = task.pop("cancel_requested", False)
    task.pop("output_id", None)
    if job_id:
        task.update(status="done", percent=100, job_id=job_id)
        task.pop("recipe", None)
    elif cancelled:
        task.update(status="cancelled")
    else:
        task.update(status="error", error=error or "上次导出因本地服务中断，请重试。")


def _claim() -> dict | None:
    # Called only with the process-wide worker file lock. An observed running
    # entry belongs to an interrupted worker. Check for a committed job first.
    with config.storage_transaction():
        tasks = _load()
        changed = False
        for t in tasks:
            if t["status"] == "running":
                done = next((j["id"] for j in jobs._read_jobs()
                             if j["id"] == t.get("output_id") and j.get("mode") == t.get("kind", "edit")), None)
                _finish(t, job_id=done)
                changed = True
        task = next((t for t in reversed(tasks) if t["status"] == "queued"), None)
        if task:
            prefix = "post" if task.get("kind") == "post" else "edit"
            task.update(status="running", output_id=f"{prefix}_{uuid.uuid4().hex}")
        if changed or task:
            _write(tasks)
        return task


def _progress(task_id: str, percent: int) -> None:
    with config.storage_transaction():
        tasks = _load()
        task = _find(tasks, task_id)
        if task.get("cancel_requested") or _STOP.is_set():
            raise _Cancelled
        if percent > task["percent"]:
            task["percent"] = percent
            _write(tasks)


def _run(task: dict) -> None:
    job_id, error = None, ""
    try:
        recipe = task["recipe"]
        options = dict(output_id=task["output_id"], progress=lambda n: _progress(task["id"], n))
        if task.get("kind") == "post":
            job = postprocess.export_video(recipe["source_id"], recipe["settings"],
                                           expected_stamp=recipe["stamp"], **options)
        else:
            job = editing.export_video(recipe, **options)
        job_id = job["id"]
    except _Cancelled:
        pass
    except ValueError as exc:
        error = str(exc)
    except Exception:
        _LOG.exception("本地后台导出失败")
        error = "本地导出失败，请检查 FFmpeg 和可用磁盘空间后重试。"
    with config.storage_transaction():
        tasks = _load()
        _finish(_find(tasks, task["id"]), job_id=job_id, error=error)
        _write(tasks)


def _work() -> None:
    while not _STOP.is_set():
        _WAKE.wait()
        _WAKE.clear()
        while not _STOP.is_set():
            try:
                with config.file_lock(config.DATA_DIR / ".edit-worker.lock", blocking=False) as acquired:
                    if acquired:
                        task = _claim()
                        if task is None:
                            break
                        _run(task)
                    else:
                        _STOP.wait(1)
            except Exception:
                _LOG.exception("无法更新本地剪辑队列")
                _STOP.wait(2)


def start() -> None:
    """Wake the local worker, including on a server restart with queued exports."""
    global _thread
    with _LOCK:
        if _thread is None or not _thread.is_alive():
            _STOP.clear()
            _thread = threading.Thread(target=_work, name="h3-edit-worker", daemon=True)
            _thread.start()
        _WAKE.set()


def shutdown() -> None:
    """Stop the current encoder and leave waiting jobs queued for next start."""
    with _LOCK:
        _STOP.set()
        _WAKE.set()
        if _thread:
            _thread.join(timeout=5)
