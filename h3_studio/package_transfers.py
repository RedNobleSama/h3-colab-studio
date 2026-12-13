"""Short-lived local ZIP transfers. No client paths or permanent upload directory."""
from __future__ import annotations

import secrets
import tempfile
import threading
from contextlib import contextmanager

from . import config, project_package

_LIFETIME = 15 * 60
_pending = {}
_lock = threading.Lock()


def discard(ticket: str) -> None:
    with _lock:
        item = _pending.pop(ticket, None)
    if item:
        stream, _, timer = item
        timer.cancel()
        stream.close()


def _keep(stream, report=None) -> str:
    ticket = secrets.token_hex(24)
    timer = threading.Timer(_LIFETIME, discard, (ticket,))
    timer.daemon = True
    with _lock:
        if len(_pending) >= 8:
            raise ValueError("待处理的项目包过多，请先关闭其他导入或下载窗口。")
        _pending[ticket] = stream, report, timer
    timer.start()
    return ticket


@contextmanager
def _claim(ticket: str, *, uploading: bool):
    with _lock:
        item = _pending.get(ticket) if isinstance(ticket, str) else None
        if item is None or (item[1] is not None) != uploading:
            raise ValueError("项目包已失效或已被使用，请重新选择。")
        stream, report, timer = _pending.pop(ticket)
    timer.cancel()
    with stream:
        stream.seek(0)
        yield stream, report


def prepare_download(body: dict) -> dict:
    config.ensure_dirs()
    stream = tempfile.TemporaryFile(dir=config.TMP_DIR)
    try:
        project_package.export(body, stream)
        size = stream.tell()
        stream.flush()
        ticket = _keep(stream)
    except BaseException:
        stream.close()
        raise
    return {"ticket": ticket, "size": size}


@contextmanager
def download(ticket: str):
    with _claim(ticket, uploading=False) as (stream, _):
        size = stream.seek(0, 2)
        stream.seek(0)
        yield stream, size


def inspect_upload(src, size: int) -> dict:
    if not 0 < size <= project_package.MAX_ARCHIVE:
        raise ValueError("项目包为空或超过大小限制。")
    config.ensure_dirs()
    stream = tempfile.TemporaryFile(dir=config.TMP_DIR)
    held = False
    try:
        while size:
            chunk = src.read(min(size, project_package.BLOCK))
            if not chunk:
                raise ValueError("项目包上传不完整。")
            stream.write(chunk)
            size -= len(chunk)
        report = project_package.inspect(stream)
        if not report["ready"]:
            return report
        ticket = _keep(stream, report)
        held = True
        return dict(report, ticket=ticket)
    finally:
        if not held:
            stream.close()


def restore(body: dict) -> dict:
    with _claim(body.get("ticket"), uploading=True) as (stream, report):
        return project_package.restore(stream, name=body.get("name"), expected=report)
