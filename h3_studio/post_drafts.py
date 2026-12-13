"""One small, revisioned sidecar per source video, separate from polled job history."""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import config


def _path(job_id: str) -> Path:
    # Even IDs assigned by an older remote worker must never become paths.
    key = hashlib.sha256(job_id.encode("utf-8")).hexdigest()
    return config.DATA_DIR / "post_drafts" / f"{key}.json"


def read(job_id: str) -> dict:
    path = _path(job_id)
    if path.is_symlink():
        raise ValueError("后期草稿文件不能是符号链接。")
    data = config.load_json(path, {"revision": 0, "draft": None})
    if (not isinstance(data, dict) or type(data.get("revision")) is not int or data["revision"] < 0
            or "draft" not in data or (data["draft"] is not None and not isinstance(data["draft"], dict))):
        raise ValueError("本机后期草稿格式异常，请检查备份。")
    return data


def save(job_id: str, revision: int, draft: dict | None) -> None:
    """Called under a storage transaction after validation and revision comparison."""
    # A discard keeps only the revision, so a late save cannot recreate a removed draft.
    config.save_json(_path(job_id), {"revision": revision, "draft": draft})


def create_locked(job_id: str, draft: dict) -> None:
    """A restored job starts an independent revision history, never replace an existing draft."""
    path = _path(job_id)
    if path.exists() or path.is_symlink():
        raise ValueError("后期草稿编号冲突，请重新导入。")
    save(job_id, 1, draft)


def remove(job_id: str) -> None:
    """Delete the sidecar permanently only when deleting its source job."""
    _path(job_id).unlink(missing_ok=True)
