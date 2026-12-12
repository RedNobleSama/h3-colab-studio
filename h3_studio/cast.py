"""Resolve portraits, additional views and voices without changing ordinary tray indices."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import config

VIEWS = {"left": "left profile", "right": "right profile", "full": "full body", "outfit": "outfit"}


def _get(index: dict, aid: str, kind: str) -> dict:
    asset = index.get(aid) if isinstance(aid, str) else None
    if asset and asset.get("kind") == kind:
        filename = asset.get("file")
        if isinstance(filename, str) and Path(filename).name == filename:
            path = config.LIBRARY_DIR / filename
            if path.is_file() and not path.is_symlink():
                return asset
    raise ValueError("人物参考、附图或声音素材缺失或类型不符，请检查人物档案。")


def links(index: dict, portrait: str, views: dict, voice: str | None) -> dict:
    if not isinstance(views, dict) or set(views) - VIEWS.keys():
        raise ValueError("人物附图类型无效。")
    seen = {portrait}
    for aid in views.values():
        _get(index, aid, "image")
        if aid in seen:
            raise ValueError("头像和各角度附图必须使用不同的图片。")
        seen.add(aid)
    if voice is not None:
        _get(index, voice, "audio")
    return {**({"views": views} if views else {}), **({"voice_id": voice} if voice else {})}


def portraits(req: dict, index: dict) -> list[dict[str, Any]]:
    lead, others = req.get("character_id"), req.get("co_star_ids", [])
    if not isinstance(others, list) or len(others) > 2 or (others and not lead):
        raise ValueError("请先指定主角，最多可添加两位配角。")
    if lead is None:
        return []
    people, snapshot = [], []
    for number, aid in enumerate([lead, *others], 1):
        item = _get(index, aid, "image")
        profile = item.get("character_profile", {})
        if number > 1 and not profile:
            raise ValueError("配角需要选择已保存的人物档案。")
        desc = profile.get("description", "")
        snapshot.append([aid, desc, profile.get("views", {}), profile.get("voice_id")])
        people.append(dict(item, character=True, subject=number))
    if len(set([lead, *others])) != len(people):
        raise ValueError("不能重复添加同一个人物。")
    if req.get("expected_character_description", snapshot[0][1]) != snapshot[0][1] or req.get("expected_cast", snapshot) != snapshot:
        raise ValueError("人物外观要点或关联素材已更改。请点击素材库「人物」刷新后再检查描述。")
    return people


def attach(chosen: dict, index: dict) -> None:
    """Number supplementary references after explicit references and before continuity."""
    subjects = [item for item in chosen["image"] if item.get("character")]
    occupied = {item["id"] for item in subjects}
    for person in subjects:
        profile = person.get("character_profile", {})
        refs = []
        views = profile.get("views", {})
        for key in (*VIEWS, "voice"):
            voice = key == "voice"
            aid = profile.get("voice_id") if voice else views.get(key)
            if not aid:
                continue
            if aid in occupied:
                raise ValueError("同一素材不能同时绑定到多个人物，请检查附图与声音。")
            occupied.add(aid)
            kind, label = ("audio", "Audio") if voice else ("image", "Picture")
            pool = chosen[kind]
            item = _get(index, aid, kind)
            slot = next((i for i, a in enumerate(pool, 1) if a["id"] == aid), None)
            if slot is None:
                pool.append(dict(item, local_path=str(config.LIBRARY_DIR / item["file"])))
                slot = len(pool)
            role = "voice" if voice else VIEWS[key]
            refs.append(f"<{label} {slot}> for the {role}")
        if refs:
            person["supplements"] = refs


def job_metadata(chosen: dict) -> dict:
    people = [a for a in chosen["image"] if a.get("character")]
    if not people:
        return {}
    result = {"character_id": people[0]["id"]}
    if len(people) > 1:
        result["co_star_ids"] = [p["id"] for p in people[1:]]
    names = [p["character_profile"]["name"] for p in people if p.get("character_profile")]
    if names:
        result["character_name"] = " · ".join(names)
    return result
