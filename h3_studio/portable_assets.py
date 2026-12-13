"""Project archive metadata and asset dependencies, independent of local file paths."""
from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable

from . import cast, jobs, media, sd


def asset_id(value: object) -> str:
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value)
            or value in ("__proto__", "constructor", "prototype")):
        raise ValueError("项目素材 ID 无效。")
    return value


def _profile(raw: dict, portrait: str, resolve: Callable) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("人物档案无效。")
    profile = jobs.character_fields(raw.get("name"), raw.get("description", ""))
    views = raw.get("views", {})
    if not isinstance(views, dict) or set(views) - cast.VIEWS.keys():
        raise ValueError("人物附图类型无效。")
    if views:
        profile["views"] = {key: resolve(aid, "image", "人物附图") for key, aid in views.items()}
        if len({portrait, *profile["views"].values()}) != len(views) + 1:
            raise ValueError("头像和各角度附图必须使用不同的图片。")
    if raw.get("voice_id") is not None:
        voice = resolve(raw["voice_id"], "audio", "人物声音")
        if voice == portrait or voice in profile.get("views", {}).values():
            raise ValueError("人物声音必须使用独立的音频素材。")
        profile["voice_id"] = voice
    return profile


def _recipe(raw: dict, portrait: str, resolve: Callable) -> dict:
    if not isinstance(raw, dict) or "checkpoint" not in raw:
        raise ValueError("SD 配方缺少模型名称。")
    recipe = {key: raw[key] for key in jobs.SD_RECIPE_FIELDS if key in raw}
    tray = raw.get("tray", [])
    if not isinstance(tray, list) or len(tray) > 1:
        raise ValueError("SD 图生图仅支持一张底图。")
    if "tray" in raw:
        recipe["tray"] = []
        for ref in tray:
            aid = resolve(ref.get("id") if isinstance(ref, dict) else ref, "image", "SD 底图")
            if aid == portrait:
                raise ValueError("SD 底图不能是生成的图片本身。")
            recipe["tray"].append({"id": aid} if isinstance(ref, dict) else aid)
    task = "I2I" if tray else "T2I"
    if recipe.get("task", task) != task:
        raise ValueError("SD 配方中的生图模式与底图不符。")
    for key in ("prompt", "final_prompt", "negative_prompt", "view_caption", "aspect"):
        if key in recipe and (not isinstance(recipe[key], str) or re.search(r"[\x00\ud800-\udfff]", recipe[key])):
            raise ValueError("SD 配方中的描述或画幅无效。")
    if (recipe.get("sampler", sd.SAMPLER) != sd.SAMPLER or recipe.get("scheduler", sd.SCHEDULER) != sd.SCHEDULER
            or any(type(recipe[k]) is not int or recipe[k] <= 0 for k in ("width", "height") if k in recipe)):
        raise ValueError("SD 配方中的采样设置或尺寸无效。")
    # Completed T2I jobs store the effective denoise of 1, whereas sd.options
    # only accepts an explicit denoise on an incoming img2img request.
    params = recipe.copy()
    if not tray and "denoise" in params:
        denoise = params.pop("denoise")
        if type(denoise) not in (int, float) or denoise != 1:
            raise ValueError("SD 文生图的重绘幅度无效。")
    sd.options(params, has_image=bool(tray))
    sd.image_dims(recipe["engine"], recipe.get("aspect", "auto"))
    return recipe


def _describe(asset: dict, resolve: Callable) -> dict:
    if not isinstance(asset, dict):
        raise ValueError("项目素材记录无效。")
    aid = resolve(asset.get("id"))
    name = asset.get("name")
    if (not isinstance(name, str) or not name.isprintable() or any(c in name for c in "/\\:")
            or media.detect_kind(name) != asset.get("kind")):
        raise ValueError(f"素材 {aid} 的文件名或类型无效。")
    result = {"id": aid, "name": name, "kind": asset["kind"]}
    if result["kind"] != "image" and any(k in asset for k in ("character_profile", "scene_name", "sd_recipe")):
        raise ValueError("人物、场景和 SD 配方只能关联到图片。")
    if "character_profile" in asset:
        result["character_profile"] = _profile(asset["character_profile"], aid, resolve)
    if "scene_name" in asset:
        title = jobs.scene_title(asset["scene_name"])
        if title:
            result["scene_name"] = title
    if "sd_recipe" in asset:
        result["sd_recipe"] = _recipe(asset["sd_recipe"], aid, resolve)
    return result


def describe(asset: dict) -> dict:
    """Copy only portable creative metadata, never local paths or worker settings."""
    return _describe(asset, lambda value, *_: asset_id(value))


def collect(roots: list[str], index: dict[str, dict], *, omit_sd_recipes: bool = False) -> list[dict]:
    """Traverse all dependency edges, including shared, nested and cyclic view recipes."""
    if not isinstance(roots, list) or not isinstance(index, dict):
        raise ValueError("项目素材列表格式无效。")
    pending = deque((asset_id(aid), None, "项目") for aid in roots)
    found = {}

    def record(value, kind=None, role=None):
        aid = asset_id(value)
        if kind:
            pending.append((aid, kind, role))
        return aid

    while pending:
        aid, kind, role = pending.popleft()
        if aid not in found:
            if aid not in index:
                raise ValueError(f"{role}引用的素材 {aid} 缺失，请先恢复素材或调整关联。")
            original = index[aid]
            if omit_sd_recipes and isinstance(original, dict) and "sd_recipe" in original:
                # Remove only this edge. A base image may still be used by a character or editor.
                original = original.copy()
                del original["sd_recipe"]
            item = _describe(original, record)
            if item["id"] != aid:
                raise ValueError("项目素材索引与 ID 不一致。")
            found[aid] = item
        # Check every incoming edge, even if the asset was already visited.
        if kind and found[aid]["kind"] != kind:
            raise ValueError(f"{role}引用的素材 {aid} 类型不符。")
    return list(found.values())


def remap(asset: dict, mapping: dict[str, str]) -> dict:
    """Translate only structural IDs, without changing filenames or prompt text."""
    if not isinstance(mapping, dict):
        raise ValueError("项目素材映射格式无效。")

    def resolve(value, *_):
        aid = asset_id(value)
        if aid not in mapping:
            raise ValueError(f"素材 {aid} 缺少对应的本机素材。")
        return asset_id(mapping[aid])

    return _describe(asset, resolve)
