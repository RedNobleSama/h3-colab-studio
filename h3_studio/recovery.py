"""Recover unsaved creative work without overwriting named projects or other tabs."""
from __future__ import annotations

import re
import time
import uuid
from pathlib import Path

from . import config, projects

LIMIT = 30
_ID = re.compile(r"[a-f0-9]{32}")
_FIELDS = {"id", "revision", "project_id", "project_revision", "name", "draft"}


def _folder() -> Path:
    folder = config.DATA_DIR / "creative_drafts"
    if folder.is_symlink():
        raise ValueError("创作草稿目录不能使用符号链接。")
    return folder


def _path(key: str) -> Path:
    if not isinstance(key, str) or not _ID.fullmatch(key):
        raise ValueError("创作草稿编号无效。")
    path = _folder() / (key + ".json")
    if path.is_symlink():
        raise ValueError("创作草稿不能使用符号链接。")
    return path


def _validate(body: dict) -> None:
    if (not isinstance(body, dict) or set(body) != _FIELDS
            or type(body["revision"]) is not int or not 0 <= body["revision"] < 2**53 - 1
            or not isinstance(body["name"], str)):
        raise ValueError("创作草稿参数无效。")
    _path(body["id"])
    if body["project_id"] is not None:
        projects._path(body["project_id"])
        if type(body["project_revision"]) is not int or body["project_revision"] < 1:
            raise ValueError("项目版本无效。")
    elif body["project_revision"] is not None:
        raise ValueError("未命名草稿不能关联项目版本。")
    projects.validate({"name": body["name"] or "未命名", "draft": body["draft"]})


def read(key: str) -> dict:
    data = config.load_json(_path(key), None)
    if not isinstance(data, dict) or data.get("id") != key:
        raise ValueError("创作草稿已移除或损坏，请刷新列表。")
    _validate({k: v for k, v in data.items() if k != "updated"})
    if type(data.get("updated")) not in (float, int) or not 0 < data["updated"] < 253402300800:
        raise ValueError("创作草稿时间无效。")
    return data


def _summary(data: dict) -> dict:
    draft = data["draft"]
    kind = "image" if draft["mode"] == "image" else "video"
    media = draft.get("media")
    source = media.get(kind) if isinstance(media, dict) else None
    prompt = source.get("prompt") if isinstance(source, dict) else None
    excerpt = " ".join(prompt.split())[:32] if isinstance(prompt, str) else ""
    return dict(id=data["id"], revision=data["revision"], updated=data["updated"],
                name=data["name"] or excerpt or "未命名创作", mode=draft["mode"])


def _paths() -> list[Path]:
    paths = [p for p in _folder().glob("*.json") if _ID.fullmatch(p.stem) and not p.is_symlink() and p.is_file()]
    return sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True)


def summaries() -> list[dict]:
    with config.storage_transaction():
        rows = []
        for path in _paths():
            try:
                rows.append(_summary(read(path.stem)))
            except (ValueError, OSError):
                continue
        return rows


def save(body: dict) -> dict:
    _validate(body)
    with config.storage_transaction():
        path = _path(body["id"])
        previous = read(body["id"]) if path.exists() else None
        if previous and all(body[k] == previous[k] for k in _FIELDS - {"revision"}):
            return dict(_summary(previous), forked=False)
        # Two tabs restored the same draft. Preserve both instead of overwriting a newer edit.
        forked = body["revision"] != (previous["revision"] if previous else 0)
        if forked:
            path = _path(uuid.uuid4().hex)
        record = dict(body, id=path.stem, revision=1 if forked else body["revision"] + 1, updated=time.time())
        config.save_json(path, record)
        for old in [p for p in _paths() if p != path][LIMIT - 1:]:
            old.unlink(missing_ok=True)
        return dict(_summary(record), forked=forked)


def discard(key: str, revision: int) -> None:
    with config.storage_transaction():
        path = _path(key)
        if not path.exists():
            return
        if type(revision) is not int or read(key)["revision"] != revision:
            raise ValueError("草稿已在其他窗口更新，请刷新后核对。")
        path.unlink()
