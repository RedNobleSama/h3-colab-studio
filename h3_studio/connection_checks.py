"""A total deadline and per-request cancellation for read-only worker checks."""
from __future__ import annotations

import http.client
import re
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field

TIMEOUT = 22.0
_lock = threading.Lock()
_active = {}
# A browser can abort before its original POST arrives on a different socket.
_cancelled = OrderedDict()
_local = threading.local()
# A resolver or SSL read may outlive its caller. Never accumulate unlimited workers.
_slots = threading.BoundedSemaphore(6)


class CheckError(RuntimeError):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


@dataclass
class _Check:
    stage: str
    deadline: float
    ready: threading.Event = field(default_factory=threading.Event)
    cancelled: bool = False
    result: object = None
    error: Exception | None = None

    def remaining(self):
        if self.cancelled:
            raise CheckError("已取消检测，未修改连接设置。", 409)
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise CheckError(f"{self.stage}超时，已停止等待。请检查隧道或稍后重试，原设置已保留。", 504)
        return left


def _validate(check_id):
    if not isinstance(check_id, str) or not re.fullmatch("[a-f0-9]{32}", check_id):
        raise ValueError("检测编号无效。")


def stage(check_id):
    _validate(check_id)
    with _lock:
        check = _active.get(check_id)
        return check.stage if check else ""


def cancel(check_id):
    _validate(check_id)
    with _lock:
        check = _active.get(check_id)
        if check:
            check.cancelled = True
            check.ready.set()
        else:
            _cancelled[check_id] = time.monotonic() + 60
            if len(_cancelled) > 256:
                _cancelled.popitem(last=False)
        return bool(check)


@contextmanager
def follow():
    """Share the caller's deadline and cancellation with one helper thread."""
    check = getattr(_local, "check", None)
    if check is None:
        yield
        return
    _local.check = check
    try:
        yield
    finally:
        del _local.check


def checkpoint(label=None, timeout=None):
    """Stop retries, further reads and cache writes after timeout or cancellation."""
    check = getattr(_local, "check", None)
    if check is None:
        return timeout
    left = check.remaining()
    if label:
        check.stage = label
    return min(timeout, left) if timeout is not None else None


def read_response(response):
    # socket timeouts only bound idle periods, not a continuous trickle of bytes.
    if not hasattr(_local, "check") or not hasattr(response, "read1"):
        return response.read()
    data = bytearray()
    while True:
        checkpoint()
        block = response.read1(256 * 1024)
        if not block:
            if getattr(response, "length", None):
                raise http.client.IncompleteRead(data)
            return data
        data.extend(block)


def run(check_id, label, operation, *args, **kwargs):
    """The caller alone may save a successful result. No writes from a late worker."""
    check = _Check(label, time.monotonic() + TIMEOUT)
    if check_id is not None:
        _validate(check_id)
    with _lock:
        if check_id in _active:
            raise CheckError("该检测正在进行，请勿重复提交。", 409)
        if _cancelled.get(check_id, 0) > time.monotonic():
            raise CheckError("本次检测已取消。", 409)
        if not _slots.acquire(blocking=False):
            raise CheckError("仍有多次检测在等待网络，请稍后重试。", 503)
        if check_id:
            _active[check_id] = check

    def work():
        _local.check = check
        try:
            checkpoint()
            check.result = operation(*args, **kwargs)
        except Exception as exc:
            check.error = exc
        finally:
            del _local.check
            _slots.release()
            check.ready.set()

    try:
        try:
            threading.Thread(target=work, daemon=True, name="h3-connection-check").start()
        except Exception:
            _slots.release()
            raise
        check.ready.wait(check.remaining())
    finally:
        with _lock:
            _active.pop(check_id, None)
    check.remaining()
    if check.error:
        raise check.error
    return check.result
