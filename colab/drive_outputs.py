"""Mirror completed ComfyUI outputs to private Google Drive for cross-instance recovery."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_LOCK = threading.Lock()
_BACKED_UP: set[str] = set()
_WATCHER_STARTED = False


def _valid_id(value: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError("无效的任务编号。")
    return value


def _safe_rel(subfolder: str, filename: str) -> Path:
    if not isinstance(filename, str) or not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        raise ValueError("无效的成品文件名。")
    sub = Path(str(subfolder or "").strip("/\\")) if subfolder else Path()
    if sub.is_absolute() or ".." in sub.parts:
        raise ValueError("无效的成品子目录。")
    return sub / filename


def _stored_name(subfolder: str, filename: str) -> str:
    rel = _safe_rel(subfolder, filename).as_posix()
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", rel.replace("/", "__")).strip("._")
    if not safe:
        safe = "output.bin"
    return safe[:180]


def _copy_with_sha256(src: Path, dst: Path) -> tuple[int, str]:
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(f".{dst.name}.{uuid.uuid4().hex}.part")
    digest = hashlib.sha256()
    size = 0
    try:
        with src.open("rb") as inp, part.open("xb") as out:
            while block := inp.read(4 * 1024 * 1024):
                out.write(block)
                digest.update(block)
                size += len(block)
        part.replace(dst)
        return size, digest.hexdigest()
    finally:
        part.unlink(missing_ok=True)


def _extract_outputs(entry: dict) -> list[dict]:
    if not isinstance(entry, dict):
        return []
    status = entry.get("status") or {}
    if status.get("status_str", "success") != "success" or status.get("completed") is False:
        return []
    messages = status.get("messages") or []
    if any(m and m[0] in ("execution_interrupted", "execution_error") for m in messages):
        return []
    found = []
    seen = set()
    outputs = entry.get("outputs") or {}
    if not isinstance(outputs, dict):
        return []
    for node_out in outputs.values():
        if not isinstance(node_out, dict):
            continue
        for key in ("videos", "gifs", "images", "h3_lora"):
            items = node_out.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("type", "output") != "output":
                    continue
                filename = item.get("filename")
                subfolder = item.get("subfolder", "") or ""
                if not isinstance(filename, str) or not filename:
                    continue
                ident = (subfolder, filename)
                if ident in seen:
                    continue
                seen.add(ident)
                found.append({
                    "kind": key,
                    "filename": filename,
                    "subfolder": subfolder,
                    "type": "output",
                    "sha256": item.get("sha256") if isinstance(item.get("sha256"), str) else "",
                })
    return found


def _extract_marker(entry: dict) -> str:
    prompt = entry.get("prompt")
    if isinstance(prompt, (list, tuple)) and len(prompt) > 3 and isinstance(prompt[3], dict):
        marker = prompt[3].get("h3_request_id")
        if isinstance(marker, str) and _ID_RE.fullmatch(marker):
            return marker
    return ""


def backup_history_entry(prompt_id: str, entry: dict, output_root: Path, drive_root: Path) -> dict | None:
    """Copy completed outputs for prompt_id into drive_root/<prompt_id>/ atomically."""
    pid = _valid_id(prompt_id)
    if drive_root.is_symlink():
        raise OSError("Drive 成品备份目录不可为软链接。")
    target_dir = drive_root / pid
    meta_path = target_dir / "meta.json"
    if meta_path.is_file() and not meta_path.is_symlink():
        return read_backup(drive_root, pid)

    files = _extract_outputs(entry)
    if not files:
        return None
    base = Path(output_root).resolve()
    saved = []
    used_names: set[str] = set()
    with _LOCK:
        if meta_path.is_file() and not meta_path.is_symlink():
            return read_backup(drive_root, pid)
        if target_dir.is_symlink():
            raise OSError("成品备份子目录不可为软链接。")
        target_dir.mkdir(parents=True, exist_ok=True)
        for item in files:
            rel = _safe_rel(item["subfolder"], item["filename"])
            src = (base / rel).resolve()
            if not src.is_relative_to(base) or src.is_symlink() or not src.is_file():
                continue
            stored = _stored_name(item["subfolder"], item["filename"])
            while stored in used_names:
                stem, dot, ext = stored.rpartition(".")
                stored = f"{stem}_{len(used_names)}{dot}{ext}" if dot else f"{stored}_{len(used_names)}"
            used_names.add(stored)
            dst = target_dir / stored
            size, digest = _copy_with_sha256(src, dst)
            if item["sha256"] and item["sha256"] != digest:
                dst.unlink(missing_ok=True)
                continue
            saved.append({
                "kind": item["kind"],
                "filename": item["filename"],
                "subfolder": item["subfolder"],
                "type": "output",
                "stored": stored,
                "size": size,
                "sha256": digest,
            })
        if not saved:
            return None
        meta = {
            "version": 1,
            "prompt_id": pid,
            "request_marker": _extract_marker(entry),
            "saved_at": time.time(),
            "files": saved,
        }
        part = target_dir / f".meta.{uuid.uuid4().hex}.part"
        try:
            part.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            part.replace(meta_path)
        finally:
            part.unlink(missing_ok=True)
        return meta


def read_backup(drive_root: Path, prompt_id: str) -> dict | None:
    pid = _valid_id(prompt_id)
    target_dir = drive_root / pid
    meta_path = target_dir / "meta.json"
    if target_dir.is_symlink() or meta_path.is_symlink() or not meta_path.is_file():
        return None
    if meta_path.stat().st_size > 262_144:
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict) or meta.get("version") != 1 or meta.get("prompt_id") != pid:
        return None
    files = meta.get("files")
    if not isinstance(files, list) or not files:
        return None
    return meta


def list_backups(drive_root: Path, limit: int = 200) -> list[dict]:
    if not drive_root.is_dir() or drive_root.is_symlink():
        return []
    items = []
    for child in drive_root.iterdir():
        if not child.is_dir() or child.is_symlink() or not _ID_RE.fullmatch(child.name):
            continue
        meta = read_backup(drive_root, child.name)
        if meta:
            items.append(meta)
    items.sort(key=lambda item: float(item.get("saved_at") or 0), reverse=True)
    return items[:limit]


def find_backup_by_marker(drive_root: Path, marker: str) -> dict | None:
    key = _valid_id(marker)
    direct = read_backup(drive_root, key)
    if direct and (not direct.get("request_marker") or direct.get("request_marker") == key):
        return direct
    matches = [item for item in list_backups(drive_root, limit=500) if item.get("request_marker") == key]
    return matches[0] if len(matches) == 1 else None


def resolve_backup_file(drive_root: Path, prompt_id: str, filename: str, subfolder: str = "") -> tuple[Path, dict]:
    meta = read_backup(drive_root, prompt_id)
    if not meta:
        raise FileNotFoundError("Drive 中未找到该任务的备份记录。")
    target = None
    for entry in meta.get("files") or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("stored") == filename or (
            entry.get("filename") == filename and (entry.get("subfolder") or "") == (subfolder or "")
        ):
            target = entry
            break
    if not target:
        raise FileNotFoundError("Drive 备份中不包含指定文件。")
    stored = target.get("stored", "")
    if not isinstance(stored, str) or "/" in stored or "\\" in stored or stored in ("", ".", ".."):
        raise ValueError("备份文件记录无效。")
    folder = (drive_root / _valid_id(prompt_id)).resolve()
    path = (folder / stored).resolve()
    if not path.is_relative_to(folder) or path.is_symlink() or not path.is_file():
        raise FileNotFoundError("Drive 备份文件已丢失。")
    return path, target


def _watch_history(prompt_server, output_dir: Path, drive_root: Path) -> None:
    while True:
        try:
            history = prompt_server.prompt_queue.get_history()
            if isinstance(history, dict):
                for pid, entry in list(history.items()):
                    if pid in _BACKED_UP or not isinstance(pid, str) or not _ID_RE.fullmatch(pid):
                        continue
                    try:
                        saved = backup_history_entry(pid, entry, output_dir, drive_root)
                        if saved is not None:
                            _BACKED_UP.add(pid)
                    except OSError:
                        pass
        except Exception:
            pass
        time.sleep(2)


def register(routes) -> None:
    global _WATCHER_STARTED
    drive_env = os.environ.get("H3_OUTPUT_DRIVE", "").strip()
    if not drive_env:
        return
    drive_root = Path(drive_env)
    if drive_root.is_symlink():
        return
    try:
        drive_root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return

    import folder_paths
    from aiohttp import web
    from server import PromptServer

    output_dir = Path(folder_paths.get_output_directory())
    if not _WATCHER_STARTED:
        _WATCHER_STARTED = True
        threading.Thread(
            target=_watch_history,
            args=(PromptServer.instance, output_dir, drive_root),
            daemon=True,
        ).start()

    @routes.get("/h3/drive/outputs")
    async def api_list(request):
        try:
            marker = (request.query.get("marker") or "").strip()
            if marker:
                item = find_backup_by_marker(drive_root, marker)
                return web.json_response({"ok": True, "enabled": True, "item": item})
            return web.json_response({"ok": True, "enabled": True, "items": list_backups(drive_root)})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except OSError:
            return web.json_response({"ok": False, "error": "无法读取 Drive 成品备份目录。"}, status=500)

    @routes.get("/h3/drive/outputs/{prompt_id}")
    async def api_get(request):
        try:
            pid = _valid_id(request.match_info["prompt_id"])
            item = read_backup(drive_root, pid)
            if not item:
                # Flush live history once in case the job just finished moments ago.
                history = PromptServer.instance.prompt_queue.get_history(prompt_id=pid)
                if isinstance(history, dict) and isinstance(history.get(pid), dict):
                    item = backup_history_entry(pid, history[pid], output_dir, drive_root)
            if not item:
                return web.json_response({"ok": False, "error": "未找到该任务的 Drive 备份。"}, status=404)
            return web.json_response({"ok": True, "item": item})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except OSError:
            return web.json_response({"ok": False, "error": "无法访问 Drive 成品备份。"}, status=500)

    @routes.get("/h3/drive/outputs/{prompt_id}/file")
    async def api_file(request):
        try:
            pid = _valid_id(request.match_info["prompt_id"])
            filename = request.query.get("filename", "")
            subfolder = request.query.get("subfolder", "")
            path, meta = resolve_backup_file(drive_root, pid, filename, subfolder)
            headers = {"X-H3-SHA256": meta.get("sha256", "")}
            return web.FileResponse(path, headers=headers)
        except FileNotFoundError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        except OSError:
            return web.json_response({"ok": False, "error": "无法读取 Drive 备份文件。"}, status=500)
