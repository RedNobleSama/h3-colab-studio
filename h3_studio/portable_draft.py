"""Portable v1 creative inputs. Only typed asset slots are eligible for ID translation."""
from __future__ import annotations

import json
import math
import re

from . import action_logic, cast, config, performance, sd, sound_prompt, storyboard
from .portable_assets import asset_id

_VIDEO_MODES = ("ref", "frames", "text")
_MODES = ("image", *_VIDEO_MODES)
_FLAGS = {"videoAspectSelected", "segmented", "review", "reviewOnWarning", "reviewUnchecked", "longTake", "autoDirect", "actionLogic"}
_FIELDS = _FLAGS | {
    "version", "mode", "media", "prompts", "values", "storyboard", "prompt",
    "characterId", "coStarIds", "castRoles", "singleCasting", "firstId", "lastId", "takeRefs", "promptRefs",
}
_ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "auto")
_OPTIONS = {
    "soundMode": sound_prompt.MODES,
    "engineInput": ("enhanced", "lite"), "fastInput": ("true", "false"),
    "intensityInput": ("off", "low", "mid", "high"), "resInput": ("480p", "540p", "720p"),
    "aspectInput": _ASPECTS, "imgAspectInput": _ASPECTS, "imgEngineInput": ("h3_image", "sdxl", "sd15"),
    "imgSizeInput": ("1K", "1.3K", "1.6K", "2K", "2.7K", "4K"),
}
_NUMBERS = {"secondsNumberInput", "seedInput", "imgSeedInput", "sdStepsInput", "sdCfgInput",
            "sdDenoiseInput", "sdLoraWeight", "sdStyleLoraWeight"}
_VALUES = _OPTIONS.keys() | _NUMBERS | {"sdNegativeInput", "videoTakes", "continuityNotes", "sdCheckpointInput",
                                       "sdLora", "sdStyleLora", "actionNotes"}
_KINDS = {"Picture": "image", "Video": "video", "Audio": "audio"}
_STALE = "stale"  # Truthy for the warning, distinct from every JSON.stringify(array).


def _fields(obj, allowed, label):
    if not isinstance(obj, dict) or obj.keys() - allowed:
        raise ValueError(f"项目草稿中的{label}包含不支持的字段或格式。")


def _flags(obj, keys):
    if any(type(obj[key]) is not bool for key in obj.keys() & keys):
        raise ValueError("项目草稿中的开关必须是布尔值。")


def _values(values):
    _fields(values, _VALUES, "编辑参数")
    action_logic.note(values.get("actionNotes", ""), 300)
    for key, value in values.items():
        if not isinstance(value, str):
            raise ValueError("项目草稿中的编辑参数应为文本。")
        if not value:  # A saved work in progress may have blank controls.
            continue
        if key in _OPTIONS and value not in _OPTIONS[key]:
            raise ValueError("项目草稿中的生成选项无效。")
        if key in _NUMBERS and (not re.fullmatch(r"-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value)
                                or not math.isfinite(float(value))):
            raise ValueError("项目草稿中的数字参数无效。")
        if key in ("sdCheckpointInput", "sdLora", "sdStyleLora") and not sd.valid_checkpoint(value):
            raise ValueError("项目草稿中的 SD 模型或 LoRA 名称无效。")
    if values.get("sdStyleLora"):
        if values.get("imgEngineInput") not in sd.SD_ENGINES:
            raise ValueError("风格 LoRA 仅适用于 SDXL 和 SD 1.5。")
        sd.adapters(dict(lora_name=values.get("sdLora"), style_lora_name=values["sdStyleLora"],
                         lora_strength=float(values.get("sdLoraWeight") or 1),
                         style_lora_strength=float(values.get("sdStyleLoraWeight") or .5)),
                    values.get("imgEngineInput"))


def _tray(items):
    if not isinstance(items, list):
        raise ValueError("项目草稿中的素材槽格式无效。")
    for item in items:
        _fields(item, {"id", "extend", "use_audio"}, "素材槽")
        _flags(item, {"extend", "use_audio"})
        asset_id(item.get("id"))
    return items


def _bindings(draft):
    # A complete table uses arrays. Unresolved mentions are saved as sparse
    # index-to-ID objects, with "" explicitly meaning "do not rebind by number".
    for field in ("takeRefs", "promptRefs"):
        table = draft.get(field)
        if table is None:
            continue
        _fields(table, _KINDS, "引用编号")
        for label, slots in table.items():
            if isinstance(slots, list):
                keys = range(len(slots))
            elif isinstance(slots, dict) and all(isinstance(k, str) and re.fullmatch(r"-1|[0-9]+", k) for k in slots):
                keys = slots.keys()
            else:
                raise ValueError("项目草稿中的引用编号无效。")
            for key in keys:
                if slots[key] != "":
                    asset_id(slots[key])
                yield _KINDS[label], slots, key


def _performances(record, count):
    ids = record.get("cast_ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 3:
        raise ValueError("项目分镜缺少出场人物编号。")
    bound = [asset_id(aid) for aid in ids if aid != ""]
    if len(set(bound)) != len(bound):
        raise ValueError("项目分镜中的出场人物编号重复。")
    performance.plan(record.get("shot_cast"), count, len(ids))


def _check_storyboard(board):
    if board is None:
        return
    _fields(board, {"segments", "source", "shot_states", "intentional_repeats", "shot_actions",
                    "cast_ids", "shot_cast"}, "分镜")
    segments = board.get("segments")
    if (not isinstance(segments, list) or not 1 <= len(segments) <= len(storyboard.plan_frames(config.MAX_VIDEO_SECONDS))
            or (board.get("source") is not None and not isinstance(board["source"], str))):
        raise ValueError("项目草稿中的分镜格式无效。")
    storyboard.shot_plan(board, len(segments))
    action_logic.shot_actions(board, len(segments))
    if "shot_cast" in board or "cast_ids" in board:
        _performances(board, len(segments))
    for segment in segments:
        _fields(segment, {"seconds", "prompt"}, "分镜内容")
        seconds = segment.get("seconds")
        if (type(seconds) not in (int, float) or not 0 < seconds <= config.MAX_VIDEO_SECONDS
                or not isinstance(segment.get("prompt"), str)):
            raise ValueError("项目草稿中的分镜时长或提示词无效。")


def collect(draft: dict) -> list[str]:
    """Validate a browser draft and return each live asset once, including inactive editors."""
    _fields(draft, _FIELDS, "顶层")
    if type(draft.get("version")) is not int or draft["version"] != 1 or draft.get("mode") not in _MODES:
        raise ValueError("仅支持版本 1 的项目草稿。")
    _flags(draft, _FLAGS)
    _values(draft.get("values", {}))
    _check_storyboard(draft.get("storyboard"))
    if "singleCasting" in draft:
        _fields(draft["singleCasting"], {"cast_ids", "shot_cast"}, "单段出场安排")
        _performances(draft["singleCasting"], 1)
    prompts = draft.get("prompts", {})
    _fields(prompts, {"video", "sdxl", "sd15", "h3_image"}, "最终提示词")
    for item in prompts.values():
        _fields(item, {"source", "text"}, "最终提示词")
        if not isinstance(item.get("text"), str) or (item.get("source") is not None and not isinstance(item["source"], str)):
            raise ValueError("项目草稿中的最终提示词格式无效。")

    media = draft.get("media", {})
    _fields(media, {"image", "video"}, "媒体")
    if not isinstance(draft.get("prompt", ""), str):
        raise ValueError("项目草稿中的主描述应为文本。")
    ids = []
    for editor, item in media.items():
        _fields(item, {"mode", "prompt", "tray", "segmented"}, "创作内容")
        _flags(item, {"segmented"})
        modes = ("image",) if editor == "image" else _VIDEO_MODES
        if not isinstance(item.get("prompt", ""), str) or ("mode" in item and item["mode"] not in modes):
            raise ValueError("项目草稿中的创作模式或主描述无效。")
        tray = _tray(item.get("tray", []))
        if sum(bool(x.get("extend")) for x in tray) > (1 if editor == "video" else 0):
            raise ValueError("只有视频草稿可以选择一支延伸原片。")
        ids.extend(x["id"] for x in tray)

    lead, others = draft.get("characterId"), draft.get("coStarIds", [])
    if not isinstance(others, list) or len(others) > 2 or (others and lead is None):
        raise ValueError("项目草稿中的配角设置无效。")
    people = [asset_id(aid) for aid in ([lead] if lead is not None else []) + others]
    if len(set(people)) != len(people):
        raise ValueError("项目草稿中的人物不能重复。")
    if "castRoles" in draft:
        cast.roles(draft["castRoles"], len(people))
    ids.extend(people)
    ids.extend(asset_id(draft[key]) for key in ("firstId", "lastId") if draft.get(key) is not None)
    # Old mention bindings and fingerprints are historical state. They must
    # never cause an otherwise unselected asset to be included in the archive.
    for _ in _bindings(draft):
        pass
    return list(dict.fromkeys(ids))


def _video_slots(draft):
    slots = {item["id"] for item in draft.get("media", {}).get("video", {}).get("tray", [])}
    if draft.get("characterId"):
        slots.update([draft["characterId"], *draft.get("coStarIds", [])])
    return slots


def validate_links(draft: dict, index: dict[str, dict]) -> None:
    """Check the manifest's media kinds and roles after structural validation by collect()."""
    def require(aid, kind=None):
        item = index.get(aid)
        if not isinstance(item, dict) or item.get("kind") not in _KINDS.values() or (kind and item["kind"] != kind):
            raise ValueError(f"项目素材 {aid} 缺失或类型与用途不符。")
        return item

    for key in ("characterId", "firstId", "lastId"):
        if draft.get(key) is not None:
            require(draft[key], "image")
    for aid in draft.get("coStarIds", []):
        if not require(aid, "image").get("character_profile") and "castRoles" not in draft:
            raise ValueError(f"项目配角 {aid} 缺少人物档案。")
    for editor, content in draft.get("media", {}).items():
        for item in content.get("tray", []):
            require(item["id"], "image" if editor == "image" else "video" if item.get("extend") else None)
    live = _video_slots(draft)
    for kind, slots, key in _bindings(draft):
        if slots[key] in live:
            require(slots[key], kind)


def _source_json(inputs):
    return json.dumps(inputs, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _fingerprint(raw, mapping):
    """Translate app.js rewriteSource positions, never replace text in descriptions or labels."""
    if not raw:
        return raw
    try:
        data = json.loads(raw)
        if not isinstance(data, list) or not 9 <= len(data) <= 13:
            return _STALE
        # The UI compares strings, so normalizing an old representation could
        # accidentally mark a stale storyboard as reviewed.
        if _source_json(data) != raw:
            return _STALE
        mode, engine, text, seconds, refs, lead, description, people, segmented = data[:9]
        # Sound is the last optional entry after continuity and action settings.
        end = len(data)
        if end > 9 and isinstance(data[-1], list) and data[-1][:1] == ["sound"]:
            if mode == "image" or len(data[-1]) != 2 or sound_prompt.validate(data[-1][1]) == "clean":
                return _STALE
            end -= 1
        if end in (10, 12):
            settings = data[end - 1]
            if (mode == "image" or not isinstance(settings, list) or len(settings) != 3
                    or settings[0] != "actions" or type(settings[1]) is not bool
                    or action_logic.note(settings[2], 300) != settings[2]
                    or bool(settings[2]) != settings[1]):
                return _STALE
        if (end > 12 or mode not in _MODES or not isinstance(text, str) or not isinstance(refs, list)
                or type(segmented) is not bool or (description is not None and not isinstance(description, str))
                or (end >= 11 and (type(data[9]) is not bool or not isinstance(data[10], str)))):
            return _STALE
        if mode == "image":
            if engine not in _OPTIONS["imgEngineInput"] or seconds is not None:
                return _STALE
        elif engine is not None or type(seconds) not in (int, float) or not 0 < seconds <= config.MAX_VIDEO_SECONDS:
            return _STALE

        def translate(aid):
            return asset_id(mapping[asset_id(aid)]) if aid is not None else None

        if mode == "frames":
            if len(refs) != 2:
                return _STALE
            data[4] = [translate(aid) for aid in refs]
        elif mode == "text":
            if refs:
                return _STALE
        else:
            for entry in _tray(refs):
                entry["id"] = translate(entry["id"])
        data[5] = translate(lead)
        if people is not None:
            if not isinstance(people, list) or len(people) > 3:
                return _STALE
            for person in people:
                if not isinstance(person, list) or len(person) not in (4, 5) or not isinstance(person[1], str):
                    return _STALE
                _fields(person[2], cast.VIEWS, "人物附图")
                person[0] = translate(person[0])
                person[2] = {view: translate(aid) for view, aid in person[2].items()}
                person[3] = translate(person[3])
            if any(len(person) == 5 for person in people):
                cast.roles([p[4] for p in people if len(p) == 5], len(people))
        translated = _source_json(data)
        translated.encode("utf-8")
        return translated
    except (KeyError, ValueError, RecursionError):
        return _STALE


def remap(draft: dict, mapping: dict[str, str]) -> dict:
    """Return a standalone, credential-free draft without inheriting consent to AI direction."""
    required = collect(draft)
    if not isinstance(mapping, dict) or any(aid not in mapping for aid in required):
        raise ValueError("项目包缺少必需素材，无法还原项目草稿。")
    for aid in required:
        asset_id(mapping[aid])
    result = json.loads(json.dumps(draft, ensure_ascii=False, allow_nan=False))
    result["autoDirect"] = False
    for key in ("characterId", "firstId", "lastId"):
        if result.get(key) is not None:
            result[key] = mapping[result[key]]
    if "coStarIds" in result:
        result["coStarIds"] = [mapping[aid] for aid in result["coStarIds"]]
    # Historical assignments are never an authority to include another asset.
    people = {draft.get("characterId"), *draft.get("coStarIds", [])}
    for board in (result.get("storyboard"), result.get("singleCasting")):
        if board and "cast_ids" in board:
            board["cast_ids"] = [mapping[aid] if aid in people else "" for aid in board["cast_ids"]]
    if "prompt" in result:  # Minimal v1 API drafts can store their sole description at the root.
        editor = "image" if result["mode"] == "image" else "video"
        content = result.setdefault("media", {}).setdefault(editor, {})
        content.setdefault("prompt", result.pop("prompt"))
    for item in result.get("media", {}).values():
        for entry in item.setdefault("tray", []):
            entry["id"] = mapping[entry["id"]]
    live = _video_slots(draft)
    for _, slots, key in _bindings(result):
        slots[key] = mapping[slots[key]] if slots[key] in live else ""
    for item in [*result.get("prompts", {}).values(), result.get("storyboard")]:
        if item and "source" in item:
            item["source"] = _fingerprint(item["source"], mapping)
    return result


def _current_source(draft, assets, context):
    """Rebuild the browser's rewriteSource from current inputs only, including the hidden editor."""
    media = draft.get("media", {})
    if context != "video":
        image = media.get("image", {})
        refs = [{"id": item["id"]} for item in image.get("tray", [])]
        return _source_json(["image", context, image.get("prompt", ""), None, refs, None, None, None, False])

    video = media.get("video", {})
    # When the image editor is active, setMode saved the previous video mode
    # and segmentation preference in its media entry, not at the draft root.
    controls = video if draft["mode"] == "image" else draft
    mode = controls.get("mode")
    if mode not in _VIDEO_MODES:
        return None
    values = draft.get("values", {})
    # collect() has rejected non-numeric inputs. The browser uses Number("")
    # for cleared fields and falls back to the initial 10s for absent fields.
    seconds = float(values.get("secondsNumberInput", "10") or 0)
    seconds = min(config.MAX_VIDEO_SECONDS, max(config.MIN_VIDEO_SECONDS, seconds))
    if seconds == int(seconds):
        seconds = int(seconds)
    segmented = (values.get("engineInput", "enhanced") == "enhanced" and seconds > 15
                 and controls.get("segmented", True))
    refs = []
    lead = description = people = None
    if mode == "frames":
        refs = [draft.get("firstId"), draft.get("lastId")]
    elif mode == "ref":
        lead = draft.get("characterId")
        if lead:
            people = []
            for aid in [lead, *draft.get("coStarIds", [])]:
                profile = assets[aid].get("character_profile", {})
                people.append([aid, profile.get("description", ""), profile.get("views", {}), profile.get("voice_id")])
                if draft.get("castRoles"):
                    people[-1].append(draft["castRoles"][len(people) - 1])
                refs.append({"id": aid})
            description = people[0][1]
        refs.extend(video.get("tray", []))
    inputs = [mode, None, video.get("prompt", ""), seconds, refs, lead, description, people, segmented]
    long_take = draft.get("longTake", False)
    notes = values.get("continuityNotes", "").strip()
    if segmented and (long_take or notes):
        inputs.extend([long_take, notes])
    logic = draft.get("actionLogic", True)
    action_notes = values.get("actionNotes", "").strip() if logic else ""
    if not logic or action_notes:
        inputs.append(["actions", logic, action_notes])
    sound = values.get("soundMode")
    if sound and sound != "clean":
        inputs.append(["sound", sound])
    return _source_json(inputs)


def sanitize_sources(draft: dict, assets: dict[str, dict]) -> dict:
    """Exclude deleted prompts, old cast details and obsolete notes embedded in rewrite fingerprints."""
    result = remap(draft, {aid: aid for aid in assets})
    for context, item in [*result.get("prompts", {}).items(), ("video", result.get("storyboard"))]:
        if item and item.get("source") and item["source"] != _current_source(result, assets, context):
            item["source"] = _STALE
    return result
