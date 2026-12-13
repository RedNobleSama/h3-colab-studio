"""Revisioned local shortcuts. An applied preset becomes ordinary editable inputs."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path

from . import cast, config, jobs, postprocess, reference_check
from .portable_assets import asset_id


def _path(kind: str) -> Path:
    if kind not in ("cast", "post"):
        raise ValueError("未知的预设类型。")
    path = config.DATA_DIR / f"{kind}_presets.json"
    if path.is_symlink():
        raise ValueError("预设文件不能使用符号链接。")
    return path


def _records(kind: str) -> list[dict]:
    rows = config.load_json(_path(kind), [])
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or set(row) != {"id", "name", "revision", "updated", "selection", "stamp"}
        or not isinstance(row["id"], str) or not re.fullmatch(r"[0-9a-f]{32}", row["id"])
        or not isinstance(row["name"], str) or type(row["revision"]) is not int
        or not isinstance(row["selection"], dict) or not isinstance(row["stamp"], str)
        for row in rows
    ):
        raise ValueError("本机预设文件格式异常，请检查备份。")
    return rows


def _find(rows: list[dict], key: str, revision: int) -> dict:
    current = next((r for r in rows if r["id"] == key), None)
    if not current or type(revision) is not int or revision != current["revision"]:
        raise ValueError("预设已修改或删除，请刷新后重新核对。")
    return current


def _cast(selection: dict, index: dict, *, segmented: bool = False, engine: str = "enhanced") -> tuple[dict, dict]:
    if not isinstance(selection, dict) or set(selection) - {"cast_roles"} != {"character_id", "co_star_ids", "tray"}:
        raise ValueError("请从参考视频中保存人物和素材组合。")
    lead, others, tray = selection["character_id"], selection["co_star_ids"], selection["tray"]
    if not isinstance(others, list) or len(others) > 2 or not isinstance(tray, list) or len(tray) > 16:
        raise ValueError("请检查配角和素材数量。")
    ids = [asset_id(i) for i in ([lead] if lead is not None else []) + others]
    slots = []
    for slot in tray:
        if (not isinstance(slot, dict) or set(slot) - {"id", "extend", "use_audio"}
                or any(type(slot[k]) is not bool for k in ("extend", "use_audio") if k in slot)):
            raise ValueError("请检查组合中的素材编号与延伸选项。")
        aid = asset_id(slot.get("id"))
        ids.append(aid)
        slots.append(dict(id=aid, extend=slot.get("extend", False), use_audio=slot.get("use_audio", True)))
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("请至少选择一份素材，同一人物或素材不能重复。")
    if any(aid not in index for aid in ids):
        raise ValueError("组合中的人物或素材已移除。请重新选择后更新组合。")
    clean = dict(character_id=lead, co_star_ids=others, tray=slots)
    if "cast_roles" in selection:
        clean["cast_roles"] = cast.roles(selection["cast_roles"], int(lead is not None) + len(others))
    # Use the same role ordering, supplemental images, voice bindings and limits as generation.
    preview = reference_check._take(dict(clean, mode="ref", engine=engine, segmented=segmented), index)
    signature = [clean]
    for row in preview["references"]:
        item = index[row["id"]]
        if row["id"] in (lead, *others) and item.get("character_profile"):
            row["description"] = item["character_profile"].get("description", "")
        if "cast_roles" in clean and row["id"] in (lead, *others):
            part = clean["cast_roles"][[lead, *others].index(row["id"])]
            row["description"] = " · ".join(filter(None, [part.get("appearance") or row.get("description"),
                                                         *(part.get(k) for k in cast.TRAITS[1:])]))
        if item.get("scene_name") and not row["role"]:
            row["role"] = "场景 · " + item["scene_name"]
        if item.get("thumb"):
            row["thumb"] = item["thumb"]
        ids.append(row["id"])
    for aid in dict.fromkeys(ids):
        item = index[aid]
        stat = (config.LIBRARY_DIR / item["file"]).stat()
        signature.append([aid, item["kind"], item["file"], stat.st_size, stat.st_mtime_ns,
                          item.get("scene_name"), item.get("character_profile")])
    stamp = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    return clean, dict(stamp=stamp, **preview)


def _preview(kind: str, selection: dict, index: dict, **options) -> tuple[dict, dict]:
    if kind == "post":
        keys = ("canvas", "fit", "sharpen", "interpolate", "original_volume", "music_volume", "voice_volume")
        if not isinstance(selection, dict) or set(selection) - {"original_mode"} != set(keys):
            raise ValueError("成片预设仅保存画幅、适配方式、锐化、补帧、原声处理和三路音量。")
        settings = postprocess._settings(selection)
        clean = {key: settings[key] for key in selection}
        stamp = hashlib.sha256(json.dumps(clean, sort_keys=True).encode()).hexdigest()
        return clean, dict(settings=clean, stamp=stamp)
    return _cast(selection, index, **options)


def _public(row: dict, preview: dict) -> dict:
    fields = {k: row[k] for k in ("id", "name", "revision", "updated")}
    return dict(fields, changed=bool(preview.get("stamp") and preview["stamp"] != row["stamp"]), **preview)


def list_presets(kind: str) -> list[dict]:
    with config.STORAGE_LOCK:
        rows = _records(kind)
        index = {a["id"]: a for a in jobs.list_assets()} if kind == "cast" else {}
        result = []
        for row in rows:
            try:
                _, preview = _preview(kind, row["selection"], index)
            except (ValueError, OSError) as exc:
                preview = dict(error=str(exc) if isinstance(exc, ValueError) else "素材暂时不可用，请检查本机文件。")
            result.append(_public(row, preview))
        return result


def save(kind: str, req: dict) -> dict:
    if not isinstance(req, dict) or set(req) not in ({"name", "selection"}, {"id", "revision", "name", "selection"}):
        raise ValueError("请提供预设名称和当前选项。")
    name = req["name"]
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 48 or not name.strip().isprintable():
        raise ValueError("预设名称应为 1–48 个可显示的字符。")
    name = name.strip()
    with config.storage_transaction():
        rows = _records(kind)
        previous = _find(rows, req["id"], req["revision"]) if "id" in req else None
        if any(row["name"].casefold() == name.casefold() and row is not previous for row in rows):
            raise ValueError("名称已被使用，请换个名字或选择原预设后再更新。")
        index = {a["id"]: a for a in jobs.list_assets()} if kind == "cast" else {}
        selection, preview = _preview(kind, req["selection"], index)
        row = dict(id=previous["id"] if previous else uuid.uuid4().hex, name=name, updated=time.time(),
                   revision=previous["revision"] + 1 if previous else 1, selection=selection, stamp=preview["stamp"])
        if previous:
            rows.remove(previous)
        config.save_json(_path(kind), [row, *rows])
        return _public(row, preview)


def resolve(kind: str, req: dict) -> dict:
    """Confirm what was previewed. Never submit a workflow or modify the project."""
    if kind == "post":
        if not isinstance(req, dict) or set(req) != {"id", "revision", "stamp"}:
            raise ValueError("请核对成片预设。")
        with config.STORAGE_LOCK:
            row = _find(_records(kind), req["id"], req["revision"])
            selection, preview = _preview(kind, row["selection"], {})
            if preview["stamp"] != req["stamp"]:
                raise ValueError("成片预设已变化，请刷新后再核对。")
            return dict(selection=selection)
    if (not isinstance(req, dict) or set(req) != {"id", "revision", "stamp", "segmented", "engine"}
            or type(req["segmented"]) is not bool or req["engine"] not in ("lite", "enhanced")):
        raise ValueError("请核对组合和当前视频引擎。")
    with config.STORAGE_LOCK:
        row = _find(_records(kind), req["id"], req["revision"])
        assets = jobs.list_assets()
        index = {a["id"]: a for a in assets}
        selection, preview = _preview(kind, row["selection"], index, segmented=req["segmented"], engine=req["engine"])
        if preview["stamp"] != req["stamp"]:
            raise ValueError("预览后人物档案或素材已变化，请刷新组合后再核对。")
        return dict(selection=selection, assets=assets)


def delete(kind: str, key: str, revision: int) -> None:
    with config.storage_transaction():
        rows = _records(kind)
        rows.remove(_find(rows, key, revision))
        config.save_json(_path(kind), rows)
