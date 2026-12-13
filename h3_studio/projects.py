"""Local, revisioned project files. Media stays in the library and job history."""
from __future__ import annotations

import json
import math
import re
import time
import uuid
from contextlib import contextmanager
from typing import Any

from . import config


def _path(project_id: str):
    if not isinstance(project_id, str) or not re.fullmatch("[a-f0-9]{16}", project_id):
        raise ValueError("项目 ID 无效。")
    return config.DATA_DIR / "projects" / (project_id + ".json")


def read(project_id: str) -> dict:
    path = _path(project_id)
    if not path.is_file():
        raise ValueError("本地项目不存在，请刷新项目列表或另存为新项目。")
    return config.load_json(path, {})


def summaries() -> list[dict]:
    rows = []
    for path in (config.DATA_DIR / "projects").glob("*.json"):
        if re.fullmatch("[a-f0-9]{16}", path.stem):
            item = config.load_json(path, None)
            if item:
                rows.append({key: item[key] for key in ("id", "name", "revision", "updated")})
    return sorted(rows, key=lambda item: item["updated"], reverse=True)


def _validate(data: Any) -> None:
    # Only accept creative inputs. Credentials and worker links never belong to a project.
    if isinstance(data, dict):
        for key, value in data.items():
            if re.search("token|key|secret|colab|url|password|__proto__|constructor|prototype|director_?consent|action_?review_?consent", key, re.I):
                raise ValueError("项目草稿不能包含连接设置和密钥。")
            _validate(value)
    elif isinstance(data, list):
        for value in data:
            _validate(value)
    elif isinstance(data, float) and not math.isfinite(data):
        raise ValueError("项目参数无效。")


def validate(body: dict) -> tuple[str, dict]:
    if not isinstance(body, dict):
        raise ValueError("项目请求必须是 JSON 对象。")
    name, draft = body.get("name"), body.get("draft")
    if not isinstance(name, str) or not (1 <= len(name.strip()) <= 80) or not name.strip().isprintable():
        raise ValueError("请输入 1–80 字的项目名称。")
    if (not isinstance(draft, dict) or type(draft.get("version")) is not int or draft["version"] != 1
            or draft.get("mode") not in ("image", "ref", "frames", "text")):
        raise ValueError("不支持的项目草稿。")
    _validate(draft)
    if len(json.dumps(draft, ensure_ascii=False).encode()) > 2_000_000:
        raise ValueError("草稿过大，请精简分镜或提示词。")
    return name.strip(), draft


def save_locked(name: str, draft: dict, previous: dict | None = None) -> dict:
    """Write validated fields inside an existing storage transaction."""
    project_id = previous["id"] if previous else uuid.uuid4().hex[:16]
    if not previous and _path(project_id).exists():
        raise ValueError("项目编号冲突，请重试。")
    project = {"id": project_id, "name": name, "updated": time.time(),
               "revision": previous["revision"] + 1 if previous else 1, "draft": draft}
    config.save_json(_path(project_id), project)
    return project


@contextmanager
def create_locked(name: str, draft: dict):
    """Roll back a new project if committing its prepared assets fails."""
    project = save_locked(name, draft)
    try:
        yield project
    except BaseException:
        _path(project["id"]).unlink(missing_ok=True)
        raise


def save(body: dict) -> dict:
    name, draft = validate(body)
    with config.storage_transaction():
        if "edit" in body:
            from . import edit_drafts

            if body.get("id") is not None:
                raise ValueError("请将剪辑另存到新项目。")
            with create_locked(name, draft) as project:
                edit_drafts.create_locked(project["id"], body["edit"])
                return project
        previous = read(body["id"]) if body.get("id") is not None else None
        if previous and (type(body.get("revision")) is not int or previous["revision"] != body["revision"]):
            raise ValueError("项目已在其他窗口更新。请另存为副本或重新打开。")
        return save_locked(name, draft, previous)


def remove(project_id: str, revision: int) -> None:
    from . import edit_drafts

    with config.storage_transaction():
        project = read(project_id)
        if type(revision) is not int or project["revision"] != revision:
            raise ValueError("项目已在其他窗口更新，请刷新后确认。")
        _path(project_id).unlink()
        try:
            edit_drafts.remove(project_id)
        except (OSError, ValueError):
            config.save_json(_path(project_id), project)
            raise


def job_fields(req: dict) -> dict:
    fields = {}
    if req.get("project_id"):
        project = read(req["project_id"])
        fields.update(project_id=project["id"], project_name=project["name"])
    return fields


def usage(job: dict, status: dict) -> dict:
    """Only count measured execution time, never queue, transfer or review time."""
    start = None
    for message in status.get("messages") or ():
        if not isinstance(message, (list, tuple)) or len(message) < 2 or not isinstance(message[1], dict):
            continue
        event, data = message[:2]
        stamp = data.get("timestamp")
        if type(stamp) not in (float, int) or not math.isfinite(stamp):
            continue
        if event == "execution_start":
            start = stamp
        elif start is not None and event in ("execution_success", "execution_error", "execution_interrupted") and stamp >= start:
            return {"worker_seconds": round(job.get("worker_seconds", 0) + (stamp - start) / 1000, 3),
                    "worker_runs": job.get("worker_runs", 0) + 1}
    return {}
