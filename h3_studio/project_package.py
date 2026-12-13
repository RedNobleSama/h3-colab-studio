"""Portable creative projects. ZIP entries are read as streams, never extracted by path."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
import zipfile
import zlib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from . import (config, edit_drafts, editing, jobs, media, portable_assets, portable_draft,
               portable_edit, portable_videos, post_drafts, projects)

MAX_FILES = 512
MAX_MANIFEST = 8 * 1024**2
MAX_MEDIA = 32 * 1024**3
MAX_ARCHIVE = MAX_MEDIA + MAX_MANIFEST + 1024**2
BLOCK = 256 * 1024
FORMAT = "h3-studio-project"


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _hash(src: BinaryIO, size: int, dst: BinaryIO | None = None) -> str:
    hasher = hashlib.sha256()
    while size:
        chunk = src.read(min(size, BLOCK))
        if not chunk:
            raise ValueError("项目包或素材文件不完整。")
        size -= len(chunk)
        hasher.update(chunk)
        if dst is not None:
            dst.write(chunk)
    if src.read(1):
        raise ValueError("文件大小已变化，请重新核对。")
    return hasher.hexdigest()


def _path(asset: dict) -> Path:
    try:
        return media.managed_file(config.LIBRARY_DIR, asset.get("file"),
                                  config.IMAGE_EXT | config.VIDEO_EXT | config.AUDIO_EXT)
    except ValueError:
        raise ValueError(f"素材「{asset.get('name', '')}」文件缺失，请重新选择后再导出。") from None


def _identity(path: Path) -> tuple:
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or not st.st_size:
        raise ValueError("请检查素材文件，空文件和符号链接无法打包。")
    return st.st_size, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns


def _entry(asset: dict) -> str:
    # Both components are whitelisted by portable_assets.describe().
    return "media/" + asset["id"] + Path(asset["name"]).suffix.lower()


def _summary(item: dict, size: int) -> dict:
    result = {k: item[k] for k in ("id", "name", "kind")}
    result.update(size=size, character=item.get("character_profile", {}).get("name"),
                  scene=item.get("scene_name"), recipe=bool(item.get("sd_recipe")))
    return result


def _video_entry(number: int, item: dict) -> str:
    # The title is for display only. The extension has already passed validate().
    return f"videos/{number:04d}{item['ext']}"


def _video_summary(item: dict, size: int) -> dict:
    return dict(title=item["title"], size=size, has_draft=item["draft"] is not None,
                has_subtitles=bool(item["srt"]))


def _audio_ids(videos: list[dict], index: dict) -> list[str]:
    ids = portable_videos.validate(videos)
    for aid in ids:
        if index.get(aid, {}).get("kind") != "audio":
            raise ValueError("后期草稿的配乐或配音缺失，请在原视频中重新选择音频，或取消携带后期草稿。")
    return ids


def _edit_summary(edit: dict) -> dict:
    clips = edit["clips"]
    return dict(title=edit["title"], clips=len(clips), frames=sum(c["end"] - c["start"] for c in clips),
                sources=len({(c["source"], c.get("ref", c.get("id"))) for c in clips}))


def _named_summaries(versions: list[dict]) -> list[dict]:
    result = []
    for i, version in enumerate(versions):
        if version["label"]:
            item = dict(_edit_summary(version["draft"]), current=i == 0, label=version["label"],
                        saved_at=version["saved_at"])
            if "revision" in version:  # Only the local selection list exposes local revision numbers.
                item["revision"] = version["revision"]
            result.append(item)
    return result


def version_choices(project_id: str) -> list[dict]:
    return _named_summaries(edit_drafts.history({"project_id": project_id})["versions"])


def _mark_sources(report: dict, edit: dict, external: set[int] | None = None,
                  versions: list[dict] | None = None) -> None:
    """Use the same clip numbering on the two machines. Never publish a local job ID."""
    report["edit"] = _edit_summary(edit)
    if external is not None:
        report["edit"]["external"] = len(external)
    library = {a["id"]: a for a in report["assets"]}
    if versions:
        report["edit_versions"] = _named_summaries(versions)
    timelines = [v["draft"] for v in versions] if versions else [edit]
    for i, timeline in enumerate(timelines):
        for clip in timeline["clips"]:
            ref = clip["ref"]
            if clip["source"] == "asset":
                row = library[ref]
            else:
                row = report["videos"][ref - 1]
                if external and ref in external:
                    row["external"] = True
            if i and not row.get("edit_source"):
                row["version_source"] = True
            row["edit_source"] = True


@dataclass
class _Timeline:
    edit: dict
    revision: int
    versions: list[dict]
    choices: list[dict]
    assets: dict
    videos: list[dict]
    extra: list[tuple[dict, Path]]
    external: set[int]


def _timeline(project_id: str, selected: list[str], library: dict, history: list[dict],
              revisions: list[int]) -> _Timeline | None:
    """Resolve persisted cuts without decoding media or attaching other projects' drafts."""
    choices = _named_summaries(history)
    if not set(revisions) <= {item["revision"] for item in choices}:
        raise ValueError("所选的命名版本已变化或已取消保留，请重新打开导出清单。")
    if not history or not (history[0]["draft"]["clips"] or revisions):
        return None
    rows = [history[0]] + [v for v in history[1:] if v["revision"] in revisions]
    records = {j["id"]: j for j in jobs._read_jobs()}
    video_ids = list(selected)
    extra, external, assets, resolved = [], set(), {}, {}

    def resolve(cut: dict, number: int, context: str) -> None:
        source, key = cut["source"], cut["id"]
        if (source, key) not in resolved:
            item = (library if source == "asset" else records).get(key)
            try:
                if not item:
                    raise ValueError
                clip = editing._describe(source, item)
            except (OSError, ValueError) as exc:
                raise ValueError(f"{context}第 {number} 段原视频缺失或无法读取，请重新关联或取消选择该版本。") from exc
            resolved[source, key] = clip["stamp"]
            if source == "asset":
                assets[key] = item
            elif key not in video_ids:
                video_ids.append(key)
                extra.append((portable_videos.describe(item, clip["path"]), clip["path"]))
                if item.get("project_id") != project_id:
                    external.add(len(video_ids))
        if resolved[source, key] != cut["stamp"]:
            raise ValueError(f"{context}第 {number} 段的原视频或字幕已变化，请重新关联或取消选择该版本。")

    for i, row in enumerate(rows):
        for number, cut in enumerate(row["draft"]["clips"], 1):
            resolve(cut, number, f"版本「{row['label']}」" if i else "剪辑")
    if any(key not in records for key in selected):
        raise ValueError("成片清单已变化，请重新选择。")
    versions = []
    if revisions:
        # Row zero always represents the current cut. Export its name only when explicitly selected.
        versions = [dict(label=v["label"] if v["revision"] in revisions else "", saved_at=v["saved_at"],
                         draft=portable_edit.pack(v["draft"], video_ids, allow_empty=True)) for v in rows]
        portable_edit.validate_versions(versions, assets, len(video_ids))
        edit = versions[0]["draft"]
    else:
        edit = portable_edit.pack(rows[0]["draft"], video_ids)
        portable_edit.validate(edit, assets, len(video_ids))
    return _Timeline(edit, rows[0]["revision"], versions, choices, assets,
                     [records[key] for key in video_ids], extra, external)


@dataclass
class _Source:
    item: dict
    path: Path
    identity: tuple

    @property
    def size(self):
        return self.identity[0]

    def write(self, archive: zipfile.ZipFile, entry: str | None) -> str:
        with self.path.open("rb") as src:
            if entry:
                with archive.open(entry, "w", force_zip64=True) as dest:
                    digest = _hash(src, self.size, dest)
            else:
                digest = _hash(src, self.size)
        if _identity(self.path) != self.identity:
            raise ValueError("导出过程中原文件已变化，请重试。")
        return digest


@dataclass
class _Snapshot:
    name: str
    draft: dict
    assets: list[_Source]
    videos: list[_Source]
    timeline: _Timeline | None

    def stamp(self):
        # Include sidecar contents and file identities, never their local paths.
        data = [self.name, self.draft, [
            [s.item, s.identity] for s in self.assets + self.videos
        ]]
        if self.timeline:
            data.extend([self.timeline.versions or self.timeline.edit, self.timeline.revision,
                         sorted(self.timeline.external)])
        return hashlib.sha256(_json(data)).hexdigest()


def _snapshot(body: dict) -> _Snapshot:
    name, draft = projects.validate(body)
    roots = portable_draft.collect(draft)
    omit = body.get("omit_sd_recipes", False)
    if type(omit) is not bool:
        raise ValueError("请选择是否省略 SD 配方。")
    project_id, selected = body.get("project_id"), body.get("video_ids", [])
    include_edit = body.get("include_edit", False)
    if type(include_edit) is not bool:
        raise ValueError("请选择是否携带剪辑草稿。")
    revisions = body.get("edit_versions", [])
    if (not isinstance(revisions, list) or len(revisions) > edit_drafts.MAX_NAMED
            or any(type(r) is not int or not 0 < r < 2**53 for r in revisions)
            or len(set(revisions)) != len(revisions) or (revisions and not include_edit)):
        raise ValueError("携带命名版本时请包含当前剪辑，并选择有效且不重复的版本编号。")
    if selected or include_edit:
        if not project_id:
            raise ValueError("先保存并打开项目，再选择成片或剪辑草稿。")
        projects.read(project_id)
    videos, video_paths = portable_videos.snapshot(project_id, selected,
                                                  include_drafts=body.get("include_drafts", True))
    library = {a["id"]: a for a in jobs.list_assets()}
    timeline = None
    if include_edit:
        history = edit_drafts.history({"project_id": project_id})["versions"]
        timeline = _timeline(project_id, selected, library, history, revisions)
        if not timeline:
            raise ValueError("该项目没有已保存的剪辑片段。请先保存剪辑草稿，或取消携带剪辑。")
        roots.extend(timeline.assets)
        for item, path in timeline.extra:
            videos.append(item)
            video_paths.append(path)
    audio_ids = _audio_ids(videos, library)
    assets = portable_assets.collect(roots + audio_ids, library, omit_sd_recipes=omit)
    if len(assets) + len(videos) > MAX_FILES:
        raise ValueError(f"每个项目包最多包含 {MAX_FILES} 份素材和成片。")
    index = {a["id"]: a for a in assets}
    portable_draft.validate_links(draft, index)
    clean = portable_draft.sanitize_sources(draft, index)
    # Older importers use an exact field allowlist. Do not raise the required Studio
    # version just because the new, optional adapter controls exist in the editor.
    values = clean.get("values", {})
    if values.get("soundMode") in ("", "clean"):
        values.pop("soundMode")
    if not values.get("sdStyleLora"):
        values.pop("sdStyleLora", None)
        values.pop("sdStyleLoraWeight", None)
    projects.validate(dict(name=name, draft=clean))
    sources = []
    for aid, asset in index.items():
        original = library[aid]
        jobs.validate_media_tracks(original)
        try:
            path = _path(original)
        except ValueError:
            if aid in audio_ids:
                raise ValueError("后期草稿的音频文件已移除，请重选音频，或取消携带后期草稿。") from None
            raise
        sources.append(_Source(asset, path, _identity(path)))
    outputs = [_Source(v, p, _identity(p)) for v, p in zip(videos, video_paths, strict=True)]
    if sum(src.size for src in sources + outputs) > MAX_MEDIA:
        raise ValueError("项目引用的原文件总大小超过 32 GiB，请精简素材或成片。")
    return _Snapshot(name, clean, sources, outputs, timeline)


def plan(body: dict) -> dict:
    snap = _snapshot(body)
    project_id = body.get("project_id")
    if project_id and not snap.videos:
        # Deleting a project in another tab must not block exporting unsaved edits.
        try:
            projects.read(project_id)
        except ValueError:
            project_id = None
    report = dict(name=snap.name, stamp=snap.stamp(), assets=[_summary(s.item, s.size) for s in snap.assets],
                  available_videos=portable_videos.choices(project_id),
                  videos=[_video_summary(s.item, s.size) for s in snap.videos])
    if snap.timeline:
        _mark_sources(report, snap.timeline.edit, snap.timeline.external, snap.timeline.versions)
        report["available_edit"] = report["edit"]
        if snap.timeline.choices:
            report["available_edit_versions"] = snap.timeline.choices
    elif project_id:
        # A broken timeline should not prevent an ordinary project backup.
        try:
            history = edit_drafts.history({"project_id": project_id})["versions"]
            option = _timeline(project_id, [], {a["id"]: a for a in jobs.list_assets()}, history, [])
            if option:
                report["available_edit"] = dict(_edit_summary(option.edit), external=len(option.external))
            if choices := _named_summaries(history):
                report["available_edit_versions"] = choices
                report.setdefault("available_edit", _edit_summary(history[0]["draft"]))
        except (OSError, ValueError) as exc:
            report["available_edit"] = {"error": str(exc) if isinstance(exc, ValueError) else "读取剪辑草稿失败。"}
    return report


def export(body: dict, output: BinaryIO) -> None:
    snap = _snapshot(body)
    if "stamp" in body and body["stamp"] != snap.stamp():
        raise ValueError("项目、素材、剪辑或后期草稿已变化，请重新核对导出清单。")
    ids = {s.item["id"] for s in snap.assets}
    include = body.get("include", list(ids))
    if not isinstance(include, list) or any(not isinstance(a, str) or a not in ids for a in include):
        raise ValueError("请选择本项目的素材。")
    # Keep writing v1 for ordinary projects so older installations can still open them.
    manifest = dict(format=FORMAT, version=1, name=snap.name, draft=snap.draft, assets=[])
    if snap.timeline and snap.timeline.versions:
        portable_edit.unpack_versions(snap.timeline.versions, snap.timeline.assets, snap.timeline.videos)
    elif snap.timeline:
        portable_edit.check_ranges(snap.timeline.edit, snap.timeline.assets, snap.timeline.videos)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for source in snap.assets:
            embedded = source.item["id"] in include
            digest = source.write(archive, _entry(source.item) if embedded else None)
            manifest["assets"].append(dict(asset=source.item, size=source.size, sha256=digest, embedded=embedded))
        if snap.videos:
            manifest.update(version=2, videos=[])
            for number, source in enumerate(snap.videos, 1):
                portable_videos.check_video(source.item, source.path)
                digest = source.write(archive, _video_entry(number, source.item))
                manifest["videos"].append(dict(video=source.item, size=source.size, sha256=digest))
        if snap.timeline:
            if snap.timeline.versions:
                manifest.update(version=4, edit_versions=snap.timeline.versions)
            else:
                manifest.update(version=3, edit=snap.timeline.edit)
            manifest.setdefault("videos", [])
        data = _json(manifest)
        if len(data) > MAX_MANIFEST:
            raise ValueError("项目包清单过大，请精简素材、成片或文字。")
        archive.writestr("manifest.json", data)


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("项目包清单存在重复字段。")
        obj[key] = value
    return obj


def _check_row(row, keys: set[str]) -> None:
    if (not isinstance(row, dict) or set(row) != keys | {"size", "sha256"}
            or type(row["size"]) is not int or row["size"] <= 0
            or not isinstance(row["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", row["sha256"])):
        raise ValueError("素材或视频的清单字段、大小或校验信息无效。")


def _manifest(archive: zipfile.ZipFile) -> dict:
    infos = archive.infolist()
    if len(infos) > MAX_FILES + 1:
        raise ValueError("项目包内的文件太多。")
    entries = {}
    for info in infos:
        if (info.filename in entries or info.orig_filename != info.filename or info.flag_bits & 1
                or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)):
            raise ValueError("项目包中含重复文件、链接或不支持的压缩格式。")
        entries[info.filename] = info
    meta = entries.pop("manifest.json", None)
    if not meta or not 1 <= meta.file_size <= MAX_MANIFEST:
        raise ValueError("找不到有效的 H3 项目包清单。")
    root = json.loads(archive.read(meta).decode("utf-8"), object_pairs_hook=_unique)
    version = root.get("version") if isinstance(root, dict) else None
    keys = {"format", "version", "name", "draft", "assets"}
    if version in (2, 3, 4):
        keys.add("videos")
    if version == 3:
        keys.add("edit")
    if version == 4:
        keys.add("edit_versions")
    if (type(version) is not int or version not in (1, 2, 3, 4) or set(root) != keys or root["format"] != FORMAT
            or not isinstance(root["assets"], list)
            or not isinstance(root.get("videos", []), list) or version == 2 and not root["videos"]
            or len(root["assets"]) + len(root.get("videos", [])) > MAX_FILES):
        raise ValueError("不支持的 H3 项目包版本或清单格式。")
    name, draft = projects.validate(root)
    root["name"] = name
    total, index = 0, {}
    for row in root["assets"]:
        _check_row(row, {"asset", "embedded"})
        asset = portable_assets.describe(row["asset"])
        size = row["size"]
        if asset != row["asset"] or asset["id"] in index or type(row["embedded"]) is not bool:
            raise ValueError("项目包内有重复编号或无效素材信息。")
        total += size
        index[asset["id"]] = asset
        if row["embedded"]:
            info = entries.pop(_entry(asset), None)
            if not info or info.file_size != size:
                raise ValueError(f"「{asset['name']}」缺失或大小不符。")
    videos = root.get("videos", [])
    for row in videos:
        _check_row(row, {"video"})
    audio_ids = _audio_ids([r["video"] for r in videos], index)
    for number, row in enumerate(videos, 1):
        info = entries.pop(_video_entry(number, row["video"]), None)
        if not info or info.file_size != row["size"]:
            raise ValueError(f"第 {number} 条成片缺失或大小不符。")
        total += row["size"]
    if entries or total > MAX_MEDIA:
        raise ValueError("项目包包含未声明文件或素材总大小超过 32 GiB。")
    edit_ids = portable_edit.validate(root["edit"], index, len(videos)) if version == 3 else []
    if version == 4:
        edit_ids = portable_edit.validate_versions(root["edit_versions"], index, len(videos))
    linked = portable_assets.collect(portable_draft.collect(draft) + audio_ids + edit_ids, index)
    if len(linked) != len(index):
        raise ValueError("清单中有未被项目使用的素材。")
    portable_draft.validate_links(draft, index)
    root["draft"] = portable_draft.sanitize_sources(draft, index)
    projects.validate(root)
    return root


@contextmanager
def _open(source: BinaryIO, *, staging_videos: bool = False):
    source.seek(0, os.SEEK_END)
    if not 0 < source.tell() <= MAX_ARCHIVE:
        raise ValueError("项目包为空或超过大小限制。")
    source.seek(0)
    try:
        with zipfile.ZipFile(source) as archive:
            root = _manifest(archive)
            for row in root["assets"]:
                if row["embedded"]:
                    with archive.open(_entry(row["asset"])) as src:
                        if _hash(src, row["size"]) != row["sha256"]:
                            raise ValueError(f"「{row['asset']['name']}」内容校验失败。")
            # On import large videos are hashed as they are copied to local storage.
            if not staging_videos:
                for number, row in enumerate(root.get("videos", []), 1):
                    with archive.open(_video_entry(number, row["video"])) as src:
                        if _hash(src, row["size"]) != row["sha256"]:
                            raise ValueError(f"第 {number} 条成片内容校验失败。")
            yield archive, root
    except (zipfile.BadZipFile, EOFError, zlib.error, NotImplementedError, UnicodeError,
            json.JSONDecodeError, RecursionError, OverflowError) as exc:
        raise ValueError("项目包损坏或格式无效，未导入。") from exc


@dataclass
class _Local:
    asset: dict
    path: Path
    identity: tuple


def _matches(rows: list[dict]) -> dict:
    """Hash only library files with a matching media type and byte length."""
    sizes = {(r["asset"]["kind"], r["size"]) for r in rows}
    found = {}
    for item in jobs.list_assets():
        if (item["kind"], item.get("size_bytes")) not in sizes and item.get("size_bytes"):
            continue
        try:
            path = _path(item)
            identity = _identity(path)
            if (item["kind"], identity[0]) not in sizes:
                continue
            jobs.validate_media_tracks(item)
            with path.open("rb") as stream:
                digest = _hash(stream, identity[0])
            if identity == _identity(path):
                found.setdefault((item["kind"], digest), []).append(_Local(item, path, identity))
        except (OSError, ValueError):
            continue
    return found


def _links(asset: dict) -> list[str]:
    """List outgoing edges of a validated asset in a stable order."""
    profile = asset.get("character_profile", {})
    views = profile.get("views", {})
    links = [views[key] for key in sorted(views)]
    if "voice_id" in profile:
        links.append(profile["voice_id"])
    for ref in asset.get("sd_recipe", {}).get("tray", []):
        links.append(ref["id"] if isinstance(ref, dict) else ref)
    return links


def _try_reuse(aid, other, items, candidates, reuse, claimed):
    """Match a whole connected profile before reserving any of its IDs.

    A portrait and one of its SD views may reference one another. Following
    the actual links handles cycles and avoids picking an unrelated duplicate.
    """
    pending, matched, taken = [(aid, other)], {}, set()
    while pending:
        source, dest = pending.pop()
        if source in reuse or source in matched:
            if (reuse.get(source) or matched[source]).asset["id"] != dest:
                return {}
            continue
        if dest in claimed or dest in taken or dest not in candidates[source]:
            return {}
        match = candidates[source][dest]
        item = items[source]
        try:
            local = portable_assets.describe(match.asset)
            before, after = _links(item), _links(local)
            if len(before) != len(after):
                return {}
            mapping = {source: dest, **dict(zip(before, after))}
            if portable_assets.remap(item, mapping) != local:
                return {}
        except ValueError:
            return {}
        matched[source] = match
        taken.add(dest)
        pending.extend(zip(before, after))
    return matched


def _resolve(root: dict):
    rows = root["assets"]
    existing = _matches(rows)
    items = {row["asset"]["id"]: row["asset"] for row in rows}
    candidates, reuse, sources, claimed = {}, {}, {}, set()
    for row in rows:
        item = row["asset"]
        aid = item["id"]
        matches = existing.get((item["kind"], row["sha256"]), [])
        candidates[aid] = {m.asset["id"]: m for m in matches}
        if matches:
            sources[aid] = matches[0]
    # Resolve constrained roles before standalone files; two distinct slots
    # must never collapse into one library ID, even with identical bytes.
    for aid in sorted(items, key=lambda k: -len(_links(items[k]))):
        if aid in reuse:
            continue
        for other in sorted(candidates[aid], key=lambda k: k != aid):
            matched = _try_reuse(aid, other, items, candidates, reuse, claimed)
            if matched:
                reuse.update(matched)
                claimed.update(m.asset["id"] for m in matched.values())
                break
    mapping = {aid: reuse[aid].asset["id"] if aid in reuse else uuid.uuid4().hex[:10] for aid in items}

    assets = []
    for row in rows:
        item = row["asset"]
        aid = item["id"]
        status = "reuse" if aid in reuse else "new" if row["embedded"] else "copy" if aid in sources else "missing"
        assets.append(dict(_summary(item, row["size"]), status=status))
    result = dict(name=root["name"], assets=assets, ready=all(r["status"] != "missing" for r in assets))
    if root.get("videos"):
        result["videos"] = [_video_summary(r["video"], r["size"]) for r in root["videos"]]
    if "edit" in root:
        _mark_sources(result, root["edit"])
    elif "edit_versions" in root:
        _mark_sources(result, root["edit_versions"][0]["draft"], versions=root["edit_versions"])
    return result, mapping, reuse, sources


def inspect(source: BinaryIO) -> dict:
    with _open(source) as (_, root):
        return _resolve(root)[0]


def _stage_videos(archive, rows: list[dict], mapping: dict, cleanup: ExitStack):
    results = []
    for number, row in enumerate(rows, 1):
        item = row["video"]
        dest = config.OUTPUTS_DIR / f"restored_{uuid.uuid4().hex}{item['ext']}"
        with archive.open(_video_entry(number, item)) as src, dest.open("xb") as out:
            cleanup.callback(dest.unlink, missing_ok=True)
            if _hash(src, row["size"], out) != row["sha256"]:
                raise ValueError(f"第 {number} 条成片内容校验失败。")
        results.append(portable_videos.stage(item, dest, mapping))
    return results


def _publish(name: str, draft: dict, prepared: list[dict], reused: dict, videos: list,
             edit: dict | None = None, versions: list[dict] | None = None) -> dict:
    with config.storage_transaction(), ExitStack() as staged:
        prior = config.load_json(config.ASSETS_PATH, [])
        index = {a["id"]: a for a in prior}
        for match in reused.values():
            if (index.get(match.asset["id"]) != match.asset
                    or _identity(match.path) != match.identity):
                raise ValueError("本机素材已改变，请重新检查项目包。")
        if len({a["id"] for a in prepared}) != len(prepared) or any(a["id"] in index for a in prepared):
            raise ValueError("素材编号冲突，请重新导入。")
        if not prepared and not videos and edit is None and not versions:
            return projects.save_locked(name, draft)
        # Publish the job list last. Prepare both indexes and any required rollback
        # copy before replacing either, so recovery never needs another JSON write.
        if prepared:
            assets = staged.enter_context(config.staged_json(config.ASSETS_PATH, prepared + prior))
        with projects.create_locked(name, draft) as project, ExitStack() as rollback:
            if versions:
                edit_drafts.create_history_locked(project["id"], versions)
                rollback.callback(edit_drafts.remove, project["id"])
            elif edit is not None:
                edit_drafts.create_locked(project["id"], edit)
                rollback.callback(edit_drafts.remove, project["id"])
            if videos:
                history = config.load_json(config.JOBS_PATH, [])
                existing = {j["id"] for j in history}
                restored = []
                for job, settings in videos:
                    if job["id"] in existing:
                        raise ValueError("成片编号冲突，请重新导入。")
                    existing.add(job["id"])
                    job.update(project_id=project["id"], project_name=name)
                    restored.append(job)
                    if settings is not None:
                        post_drafts.create_locked(job["id"], settings)
                        rollback.callback(post_drafts.remove, job["id"])
                records = staged.enter_context(config.staged_json(config.JOBS_PATH, restored + history))
            if prepared:
                backup = None
                if videos and config.ASSETS_PATH.exists():
                    backup = staged.enter_context(config.staged_json(config.ASSETS_PATH, prior))
                assets.replace(config.ASSETS_PATH)
                if videos:
                    if backup:
                        rollback.callback(backup.replace, config.ASSETS_PATH)
                    else:
                        rollback.callback(config.ASSETS_PATH.unlink, missing_ok=True)
            if videos:
                records.replace(config.JOBS_PATH)
            rollback.pop_all()
            return project


def restore(source: BinaryIO, *, name: str | None = None, expected: dict | None = None) -> dict:
    """Import as a new project. Only publish files after probing and validating all inputs."""
    with _open(source, staging_videos=True) as (archive, root), ExitStack() as cleanup:
        report, mapping, reused, sources = _resolve(root)
        if not report["ready"]:
            raise ValueError("部分原文件未打包且本机未找到相同素材，请先补齐原文件。")
        if expected is not None and report != expected:
            raise ValueError("素材库已改变，请重新选择项目包进行核对。")
        draft = portable_draft.remap(root["draft"], mapping)
        name, draft = projects.validate(dict(name=root["name"] if name is None else name, draft=draft))
        prepared = []
        local_assets = {aid: match.asset for aid, match in reused.items()}
        for row in root["assets"]:
            item = row["asset"]
            aid = item["id"]
            if aid in reused:
                continue
            src = archive.open(_entry(item)) if row["embedded"] else sources[aid].path.open("rb")
            with src:
                new = jobs.prepare_asset(mapping[aid], item["name"], src, row["size"])
            cleanup.callback(jobs.discard_prepared_asset, new)
            if not row["embedded"]:
                with _path(new).open("rb") as stream:
                    if _hash(stream, row["size"]) != row["sha256"]:
                        raise ValueError("本机素材已改变，请重新检查项目包。")
            new.update(portable_assets.remap(item, mapping))
            prepared.append(new)
            local_assets[aid] = new
        videos = _stage_videos(archive, root.get("videos", []), mapping, cleanup)
        records = [job for job, _ in videos]
        edit = portable_edit.unpack(root["edit"], local_assets, records) if "edit" in root else None
        versions = (portable_edit.unpack_versions(root["edit_versions"], local_assets, records)
                    if "edit_versions" in root else None)
        project = _publish(name, draft, prepared, reused, videos, edit, versions)
        cleanup.pop_all()
        return project
