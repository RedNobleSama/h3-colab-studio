"""One revisioned local edit per project, plus a separate unassigned timeline."""
from __future__ import annotations

import re
import time
from pathlib import Path

from . import config, postprocess, projects

# The current version and named versions do not consume the automatic history budget.
MAX_RECENT = 30
MAX_NAMED = 10
_FIELDS = {"title", "canvas", "fit", "subtitles", "clips"}
_CLIP = {"source", "id", "stamp", "start", "end", "muted"}


def _path(project_id: str | None) -> Path:
    name = "local.json" if project_id is None else projects._path(project_id).name
    path = config.DATA_DIR / "edit_drafts" / name
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("剪辑草稿不能使用符号链接。")
    return path


def _validate(draft: dict) -> None:
    # Missing sources and a timeline not yet trimmed to the export budget are editable.
    # Never store decoded media, file paths, prompts or credentials alongside the ranges.
    if (not isinstance(draft, dict) or set(draft) != _FIELDS
            or not isinstance(draft["title"], str) or len(draft["title"]) > 80 or not draft["title"].isprintable()
            or not isinstance(draft["canvas"], str) or draft["canvas"] not in postprocess.CANVASES
            or draft["fit"] not in ("contain", "cover") or type(draft["subtitles"]) is not bool
            or not isinstance(draft["clips"], list) or len(draft["clips"]) > 16):
        raise ValueError("剪辑草稿的标题、画幅、字幕或片段数量无效。")
    for number, item in enumerate(draft["clips"], 1):
        if (not isinstance(item, dict) or set(item) != _CLIP or item["source"] not in ("asset", "job")
                or not isinstance(item["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item["id"])
                or not isinstance(item["stamp"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["stamp"])
                or type(item["muted"]) is not bool or type(item["start"]) is not int or type(item["end"]) is not int
                or not 0 <= item["start"] < item["end"] < 2**53):
            raise ValueError(f"剪辑草稿中第 {number} 段的来源或选段设置无效。")


def _version(revision: int, draft: dict) -> dict:
    return {"revision": revision, "draft": draft, "label": "", "saved_at": time.time()}


def _valid_label(label: str) -> bool:
    return isinstance(label, str) and len(label) <= 40 and label.isprintable() and label == label.strip()


def _versions(project_id: str | None) -> list[dict]:
    if project_id is not None:
        projects.read(project_id)
    path = _path(project_id)
    if not path.exists():
        return []
    try:
        data = config.load_json(path, None)
        if not isinstance(data, dict):
            raise ValueError
        if set(data) == {"revision", "draft"}:
            # Read pre-history drafts in place. The next write upgrades the same file.
            versions = [dict(data, label="", saved_at=path.stat().st_mtime)]
        elif set(data) == {"versions"}:
            versions = data["versions"]
        else:
            raise ValueError
        if not isinstance(versions, list) or not 1 <= len(versions) <= MAX_RECENT + MAX_NAMED + 1:
            raise ValueError
        last, named = 2**53, 0
        for item in versions:
            if (not isinstance(item, dict) or set(item) != {"revision", "draft", "label", "saved_at"}
                    or type(item["revision"]) is not int or not 0 < item["revision"] < last
                    or not _valid_label(item["label"])
                    or type(item["saved_at"]) not in (float, int) or not 0 <= item["saved_at"] < 253402300800):
                raise ValueError
            last = item["revision"]
            named += bool(item["label"])
            _validate(item["draft"])
        if named > MAX_NAMED or sum(not item["label"] for item in versions[1:]) > MAX_RECENT:
            raise ValueError
    except ValueError as exc:
        raise ValueError("本机剪辑草稿格式异常，请检查备份。") from exc
    return versions


def _current(versions: list[dict]) -> dict:
    if not versions:
        return {"revision": 0, "draft": None}
    return {key: versions[0][key] for key in ("revision", "draft")}


def read(project_id: str | None) -> dict:
    # Keep history out of ordinary package exports and routine autosave responses.
    return _current(_versions(project_id))


def _write(project_id: str | None, versions: list[dict]) -> list[dict]:
    keep = versions[:1]
    recent = 0
    for item in versions[1:]:
        if not item["label"]:
            recent += 1
            if recent > MAX_RECENT:
                continue
        keep.append(item)
    # One replacement commits the new head, retained versions and any label changes.
    config.save_json(_path(project_id), {"versions": keep})
    return keep


def _commit(project_id: str | None, versions: list[dict], draft: dict) -> dict:
    revision = versions[0]["revision"] + 1 if versions else 1
    if revision >= 2**53:
        raise ValueError("已超出剪辑版本上限，请另存项目。")
    _write(project_id, [_version(revision, draft), *versions])
    return {"saved": True, "revision": revision, "draft": draft}


def save(req: dict) -> dict:
    if (not isinstance(req, dict) or set(req) != {"project_id", "revision", "draft"}
            or type(req["revision"]) is not int or req["revision"] < 0):
        raise ValueError("请提供剪辑草稿、项目和草稿版本。")
    project_id, draft = req["project_id"], req["draft"]
    _validate(draft)
    with config.storage_transaction():
        versions = _versions(project_id)
        current = _current(versions)
        # A lost acknowledgement must not turn retrying the same save into a conflict.
        if current["draft"] == draft:
            return {"saved": True, **current}
        if current["revision"] != req["revision"]:
            return {"saved": False, **current}
        return _commit(project_id, versions, draft)


def _report(versions: list[dict]) -> dict:
    return {"revision": versions[0]["revision"] if versions else 0, "versions": versions}


def history(req: dict) -> dict:
    if not isinstance(req, dict) or set(req) != {"project_id"}:
        raise ValueError("请选择剪辑所属的项目。")
    return _report(_versions(req["project_id"]))


def _target(req: dict, *, rename: bool = False) -> tuple[list[dict], dict]:
    fields = {"project_id", "revision", "target"}
    if rename:
        fields.update(("label", "previous"))
    if (not isinstance(req, dict) or set(req) != fields
            or type(req["revision"]) is not int or type(req["target"]) is not int
            or not 1 <= req["target"] <= req["revision"]):
        raise ValueError("请指定当前剪辑和要操作的版本。")
    versions = _versions(req["project_id"])
    item = next((item for item in versions if item["revision"] == req["target"]), None)
    if item is None:
        raise ValueError("找不到这个版本，请重新打开版本历史。")
    return versions, item


def label(req: dict) -> dict:
    """Keep a named revision even after it ages out of the automatic list."""
    with config.storage_transaction():
        versions, target = _target(req, rename=True)
        if not _valid_label(req["label"]) or not _valid_label(req["previous"]):
            raise ValueError("版本名称最多 40 字，请去除首尾空格和换行。")
        if versions[0]["revision"] != req["revision"] or req["previous"] != target["label"]:
            raise ValueError("版本或名称已在其他窗口更新，请重新打开版本历史。")
        if req["label"] != target["label"]:
            target["label"] = req["label"]
            if sum(bool(item["label"]) for item in versions) > MAX_NAMED:
                raise ValueError(f"最多保留 {MAX_NAMED} 个命名版本，请先取消其他版本的保留。")
            versions = _write(req["project_id"], versions)
        return _report(versions)


def restore(req: dict) -> dict:
    """A restore is a new revision, so it can itself be undone after a restart."""
    with config.storage_transaction():
        versions, target = _target(req)
        current = _current(versions)
        if current["revision"] != req["revision"]:
            return {"saved": False, **current}
        if target["draft"] == current["draft"]:
            return {"saved": True, **current}
        return _commit(req["project_id"], versions, target["draft"])


def validate_import_headers(versions: list[dict]) -> None:
    """A portable history starts with the current cut. Every older row must be named."""
    if not isinstance(versions, list) or not 1 <= len(versions) <= MAX_NAMED + 1:
        raise ValueError("项目包的剪辑版本数量无效。")
    named = 0
    for i, item in enumerate(versions):
        if (not isinstance(item, dict) or set(item) != {"label", "saved_at", "draft"}
                or not _valid_label(item["label"]) or (i > 0 and not item["label"])
                or type(item["saved_at"]) not in (float, int) or not 0 <= item["saved_at"] < 253402300800):
            raise ValueError("项目包中的剪辑版本名称、时间或字段无效。")
        named += bool(item["label"])
    if not 1 <= named <= MAX_NAMED:
        raise ValueError(f"请在项目包中选择 1–{MAX_NAMED} 个命名剪辑版本。")


def _create(project_id: str, versions: list[dict]) -> None:
    if project_id is None:
        raise ValueError("请先创建项目。")
    path = _path(project_id)
    if path.exists() or path.is_symlink():
        raise ValueError("已有同名剪辑草稿，请重新导入。")
    _write(project_id, versions)


def create_locked(project_id: str, draft: dict) -> None:
    """Start a separate history alongside a newly created project in the same transaction."""
    _validate(draft)
    _create(project_id, [_version(1, draft)])


def create_history_locked(project_id: str, versions: list[dict]) -> None:
    """Local revision numbers are independent of the exporting installation."""
    validate_import_headers(versions)
    for item in versions:
        _validate(item["draft"])
    _create(project_id, [dict(item, revision=len(versions) - i) for i, item in enumerate(versions)])


def remove(project_id: str) -> None:
    """Called by project deletion under the same storage transaction."""
    if project_id is None:
        raise ValueError("请指定要删除的项目。")
    _path(project_id).unlink(missing_ok=True)
