"""Read-only impact check before deleting a local video."""
from __future__ import annotations

import re

from . import config, edit_drafts, edit_queue, editing, projects


def _count(draft: dict, source: str, item_id: str) -> int:
    return sum(clip["source"] == source and clip["id"] == item_id for clip in draft["clips"])


def _usage(project_id: str | None, source: str, item_id: str) -> dict | None:
    versions = edit_drafts.history({"project_id": project_id})["versions"]
    current = history = named = 0
    for index, version in enumerate(versions):
        count = _count(version["draft"], source, item_id)
        if not count:
            continue
        if index == 0:
            current = count
        else:
            history += 1
        if version["label"]:
            named += 1
    if not current and not history:
        return None
    name = projects.read(project_id)["name"] if project_id else "未关联项目的剪辑"
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 80:
        raise ValueError("项目名称无效。")
    return dict(name=name, current=current, history=history, named=named)


def inspect(body: dict) -> dict:
    """Summarize persisted references without probing media or returning old recipes."""
    source, item_id = editing._reference(body)
    if set(body) != {"source", "id"}:
        raise ValueError("只需提供视频来源和编号。")
    drafts = []
    incomplete = False
    folder = config.DATA_DIR / "edit_drafts"
    # Start with existing timelines. Most projects never enter the video editor.
    try:
        if folder.is_symlink():
            incomplete = True
        elif folder.exists():
            for path in folder.iterdir():
                if not re.fullmatch(r"(?:local|[a-f0-9]{16})\.json", path.name):
                    continue
                try:
                    row = _usage(None if path.stem == "local" else path.stem, source, item_id)
                    if row:
                        drafts.append(row)
                except (OSError, ValueError, KeyError, TypeError):
                    incomplete = True
    except OSError:
        incomplete = True
    drafts.sort(key=lambda row: (-row["current"], -row["named"], -row["history"], row["name"]))
    active_exports = 0
    try:
        for task in edit_queue._load():
            if task["status"] not in ("queued", "running"):
                continue
            if task.get("kind") == "post":
                active_exports += int(source == "job" and task["recipe"]["source_id"] == item_id)
            elif _count(task["recipe"], source, item_id):
                active_exports += 1
    except (OSError, ValueError, KeyError, TypeError):
        incomplete = True
    return dict(total=len(drafts), drafts=drafts[:4], active_exports=active_exports, incomplete=incomplete)
