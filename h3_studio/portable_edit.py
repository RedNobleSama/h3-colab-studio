"""Project-local timeline references, independent of machine-specific jobs and stamps."""
from __future__ import annotations

from . import edit_drafts, editing, portable_assets

_CLIP = {"source", "ref", "start", "end", "muted"}


def pack(draft: dict, video_ids: list[str], *, allow_empty: bool = False) -> dict:
    """Use the archive's one-based video numbering, including explicitly selected videos."""
    edit_drafts._validate(draft)
    if not draft["clips"] and not allow_empty:
        raise ValueError("当前项目没有可打包的剪辑片段。")
    if not isinstance(video_ids, list):
        raise ValueError("项目包的成片列表无效。")
    numbers = {}
    for number, jid in enumerate(video_ids, 1):
        editing._reference({"source": "job", "id": jid})
        if jid in numbers:
            raise ValueError("项目包的成片列表包含重复编号。")
        numbers[jid] = number
    clips = []
    for i, item in enumerate(draft["clips"], 1):
        if item["source"] == "asset":
            source, ref = "asset", portable_assets.asset_id(item["id"])
        else:
            if item["id"] not in numbers:
                raise ValueError(f"剪辑草稿第 {i} 段的原视频未加入项目包。")
            source, ref = "video", numbers[item["id"]]
        clips.append(dict(source=source, ref=ref, start=item["start"], end=item["end"], muted=item["muted"]))
    return dict(draft, clips=clips)


def validate(edit: dict, assets: dict, video_count: int, *, allow_empty: bool = False) -> list[str]:
    """Check the manifest without reading files. Return distinct library roots in cut order."""
    if (not isinstance(assets, dict) or type(video_count) is not int or video_count < 0
            or not isinstance(edit, dict) or not isinstance(edit.get("clips"), list)
            or not (0 if allow_empty else 1) <= len(edit["clips"]) <= 16):
        raise ValueError("项目包的剪辑草稿须包含 1–16 段视频。")
    # The header uses the same exact fields and constraints as an editable local draft.
    edit_drafts._validate(dict(edit, clips=[]))
    roots = {}
    for i, item in enumerate(edit["clips"], 1):
        if (not isinstance(item, dict) or set(item) != _CLIP or type(item["muted"]) is not bool
                or type(item["start"]) is not int or type(item["end"]) is not int
                or not 0 <= item["start"] < item["end"] < 2**53):
            raise ValueError(f"剪辑草稿第 {i} 段的字段、切点或静音设置无效。")
        ref = item["ref"]
        if item["source"] == "asset":
            asset = assets.get(portable_assets.asset_id(ref))
            if not isinstance(asset, dict) or asset.get("kind") != "video":
                raise ValueError(f"剪辑草稿第 {i} 段未关联到项目包中的视频素材。")
            roots[ref] = None
        elif item["source"] != "video" or type(ref) is not int or not 1 <= ref <= video_count:
            raise ValueError(f"剪辑草稿第 {i} 段的成片编号无效。")
    return list(roots)


def unpack(edit: dict, assets: dict, videos: list[dict]) -> dict:
    """Bind only staged or verified records, before the project is published."""
    if not isinstance(videos, list):
        raise ValueError("项目包的成片列表无效。")
    validate(edit, assets, len(videos))
    return _bind(edit, assets, videos, {})


def _bind(edit: dict, assets: dict, videos: list[dict], cache: dict) -> dict:
    clips = []
    for i, item in enumerate(edit["clips"], 1):
        source, ref = item["source"], item["ref"]
        key = (source, ref)
        if key not in cache:
            record = assets[ref] if source == "asset" else videos[ref - 1]
            if not isinstance(record, dict):
                raise ValueError(f"剪辑草稿第 {i} 段缺少对应的原视频。")
            local = "asset" if source == "asset" else "job"
            editing._reference(dict(source=local, id=record.get("id")))
            try:
                cache[key] = editing._probe_clip(editing._describe(local, record))
            except (ValueError, OSError) as exc:
                raise ValueError(f"剪辑草稿第 {i} 段的原视频不可用，请核对来源。") from exc
        clip = cache[key]
        if item["end"] > clip["frames"]:
            raise ValueError(f"剪辑草稿第 {i} 段的终点超出原视频时长。")
        clips.append(dict(source=clip["source"], id=clip["id"], stamp=clip["stamp"],
                          start=item["start"], end=item["end"], muted=item["muted"]))
    return dict(edit, clips=clips)


def check_ranges(edit: dict, assets: dict, videos: list[dict]) -> None:
    """Verify cuts against current media during export using the same clock as restoration."""
    unpack(edit, assets, videos)


def validate_versions(versions: list[dict], assets: dict, video_count: int) -> list[str]:
    """A named empty draft is meaningful, including an empty current cut above older versions."""
    edit_drafts.validate_import_headers(versions)
    roots = {}
    for item in versions:
        for aid in validate(item["draft"], assets, video_count, allow_empty=True):
            roots[aid] = None
    return list(roots)


def unpack_versions(versions: list[dict], assets: dict, videos: list[dict]) -> list[dict]:
    """Share one probe per file, while verifying every cut against the actual frame count."""
    validate_versions(versions, assets, len(videos))
    cache, local = {}, []
    for item in versions:
        try:
            draft = _bind(item["draft"], assets, videos, cache)
        except ValueError as exc:
            raise ValueError(f"「{item['label'] or '当前剪辑'}」{exc}") from exc
        local.append(dict(item, draft=draft))
    return local
