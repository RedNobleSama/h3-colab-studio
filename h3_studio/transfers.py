"""Local download state for one locked job, independent of generation retries."""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import http.client
import json
import re
import socket
import ssl
import threading
import time
import urllib.error
from pathlib import Path
from typing import Callable

_BLOCK = 256 * 1024
_CHECKPOINT = 16 * 1024 * 1024
_AUTO_RETRIES = 4
_context = contextvars.ContextVar("active_download", default=None)
_lock = threading.Lock()
_progress: dict[str, dict] = {}


def _is_transient_error(exc: BaseException) -> bool:
    cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(cause, ssl.SSLCertVerificationError):
        return False
    return isinstance(
        cause,
        (ssl.SSLEOFError, ssl.SSLError, ConnectionError, TimeoutError,
         http.client.IncompleteRead, socket.gaierror),
    )


def _paths(folder: Path, job_id: str) -> tuple[Path, Path]:
    name = "download-" + hashlib.sha256(job_id.encode()).hexdigest()
    return folder / (name + ".bin"), folder / (name + ".json")


def discard(folder: Path, job_id: str) -> None:
    data, meta = _paths(folder, job_id)
    for path in (data, meta, meta.with_suffix(".tmp")):
        path.unlink(missing_ok=True)


def retry_hint() -> str:
    active = _context.get()
    if not active:
        return ""
    data, meta = _paths(*active)
    if meta.is_file() and data.is_file():
        return " 已保留部分文件。重试下载时会核对原地址和文件版本，匹配后尝试续传。"
    return " 请确认原实例和隧道可用，重试下载会重新获取这个文件。"


@contextlib.contextmanager
def track(folder: Path, job_id: str):
    # The transfer lock in jobs.py owns these two files across CLI/server processes.
    token = _context.set((folder, job_id))
    try:
        yield
    finally:
        with _lock:
            _progress.pop(job_id, None)
        _context.reset(token)


def snapshot(job_id: str) -> dict | None:
    with _lock:
        item = _progress.get(job_id)
        return item.copy() if item else None


def _strong(tag: str) -> bool:
    return isinstance(tag, str) and bool(re.fullmatch(r'"[!#-~]{1,240}"', tag))


def _resume(data: Path, meta: Path, key: str, limit: int | None):
    """Check the saved prefix, including a crash between the last flush and exit."""
    try:
        if (meta.is_symlink() or data.is_symlink() or not meta.is_file() or not data.is_file()
                or meta.stat().st_size > 2048):
            return None
        info = json.loads(meta.read_bytes())
        if not isinstance(info, dict) or info.get("key") != key or not _strong(info.get("etag")):
            return None
        offset, size = info["offset"], info["size"]
        if (type(size) is not int or type(offset) is not int or not 0 < offset < size
                or offset > data.stat().st_size or limit is not None and size > limit):
            return None
        digest = hashlib.sha256()
        with data.open("rb") as fh:
            left = offset
            while left:
                block = fh.read(min(_BLOCK, left))
                if not block:
                    return None
                left -= len(block)
                digest.update(block)
        if digest.hexdigest() == info["digest"]:
            return offset, size, info["etag"], digest
    except (KeyError, ValueError, OSError):
        pass
    return None


def _checkpoint(meta: Path, key: str, tag: str, size: int, fh, digest) -> None:
    fh.flush()
    temp = meta.with_suffix(".tmp")
    temp.unlink(missing_ok=True)
    try:
        with temp.open("x", encoding="utf8") as out:
            json.dump(dict(key=key, etag=tag, size=size, offset=fh.tell(), digest=digest.hexdigest()), out)
        temp.replace(meta)
    finally:
        temp.unlink(missing_ok=True)


def _length(resp) -> int | None:
    value = resp.headers.get("Content-Length")
    if value is None:
        return None
    if not re.fullmatch(r"[0-9]{1,19}", value):
        raise ValueError("下载响应的文件长度无效。")
    return int(value)


def _response(fetch, saved):
    if saved:
        offset, size, tag, digest = saved
        try:
            resp = fetch({"Range": f"bytes={offset}-", "If-Range": tag})
        except Exception as exc:
            if getattr(exc, "status", None) != 416 and getattr(exc, "code", None) != 416:
                raise
            if hasattr(exc, "close"):
                exc.close()
        else:
            status = getattr(resp, "status", 200)
            if status == 200:
                return resp, None  # Range ignored or validator changed. Start at byte zero.
            valid = False
            try:
                valid = (status == 206 and resp.headers.get("ETag") == tag
                         and resp.headers.get("Content-Range") == f"bytes {offset}-{size - 1}/{size}"
                         and _length(resp) == size - offset
                         and resp.headers.get("Content-Encoding", "identity").lower() == "identity")
            except ValueError:
                pass
            if valid:
                return resp, saved
            resp.close()
    return fetch({}), None


def _download_once(url: str, dest: Path, fetch: Callable, max_bytes: int | None = None) -> None:
    active = _context.get()
    key = hashlib.sha256(url.encode()).hexdigest()
    data, meta = _paths(*active) if active else (dest, None)
    saved = _resume(data, meta, key, max_bytes) if active else None
    if active and not saved:
        discard(*active)
    resp, saved = _response(fetch, saved)
    with resp:
        if resp.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError("响应经过压缩，无法核对文件字节。")
        if saved:
            offset, size, tag, digest = saved
            can_resume = True
        else:
            if getattr(resp, "status", 200) != 200 or resp.headers.get("Content-Range"):
                raise ValueError("未收到完整文件，请重试下载。")
            if active:
                discard(*active)
            size = _length(resp)
            offset, tag, digest = 0, resp.headers.get("ETag", ""), hashlib.sha256()
            can_resume = bool(active and size and _strong(tag) and
                              resp.headers.get("Accept-Ranges", "").strip().lower() == "bytes")
        if max_bytes is not None and size is not None and size > max_bytes:
            raise ValueError("远端 LoRA 文件超过 1 GiB。")

        def update(received):
            if active:
                with _lock:
                    _progress[active[1]] = dict(received=received, total=size, resumed_from=offset,
                                                resumable=can_resume)

        update(offset)
        verified = offset
        try:
            with data.open("r+b" if saved else "xb" if active else "wb") as fh:
                if saved:
                    fh.seek(offset)
                    fh.truncate()
                try:
                    while block := resp.read(_BLOCK):
                        end = fh.tell() + len(block)
                        if max_bytes is not None and end > max_bytes:
                            raise ValueError("远端 LoRA 文件超过 1 GiB。")
                        if size is not None and end > size:
                            can_resume = False
                            raise ValueError("收到的成品超出声明长度。")
                        fh.write(block)
                        if can_resume:
                            digest.update(block)
                            if end - verified >= _CHECKPOINT and end < size:
                                _checkpoint(meta, key, tag, size, fh, digest)
                                verified = end
                        update(end)
                    if not fh.tell():
                        raise ValueError("远端返回空文件。")
                    if size is not None and fh.tell() != size:
                        raise ValueError(f"文件大小不符，收到 {fh.tell()} 字节，预期 {size} 字节。")
                except Exception:
                    if can_resume and verified < fh.tell() < size:
                        _checkpoint(meta, key, tag, size, fh, digest)
                    raise
        except Exception:
            if active and (not can_resume or not meta.is_file()):
                discard(*active)
            raise
    if active:
        meta.unlink(missing_ok=True)
        data.replace(dest)


def download(url: str, dest: Path, fetch: Callable, max_bytes: int | None = None,
             *, auto_retries: int = _AUTO_RETRIES) -> None:
    """Stream-download with automatic checkpoint resume on transient TLS/socket drops."""
    attempts = max(1, int(auto_retries) + 1)
    for attempt in range(attempts):
        try:
            _download_once(url, dest, fetch, max_bytes)
            return
        except Exception as exc:
            if attempt + 1 >= attempts or not _is_transient_error(exc):
                raise
            time.sleep(min(8.0, 1.0 * (2 ** attempt)))
