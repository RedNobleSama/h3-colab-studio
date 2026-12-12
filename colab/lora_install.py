"""Restore Studio-trained LoRAs on the authenticated ComfyUI worker."""
from __future__ import annotations

import asyncio
import os
import re
import threading

from .lora_export import MAX_BYTES, digest, filename, model_dir, verify

CHUNK = 16 * 1024 * 1024
_LOCK = threading.Lock()


class Conflict(ValueError):
    pass


def parse_chunk(query):
    fields = ("engine", "name", "run_id", "sha256", "offset", "total")
    if set(query) != set(fields) or len(query) != len(fields):
        raise ValueError("请提供完整的 LoRA 分片参数。")
    engine, name, run_id, checksum, offset, total = [query[key] for key in fields]
    filename(engine, name, run_id)
    if (not re.fullmatch(r"[0-9a-f]{64}", checksum) or not re.fullmatch(r"[0-9]{1,10}", offset)
            or not re.fullmatch(r"[0-9]{1,10}", total)):
        raise ValueError("LoRA 分片参数无效。")
    offset, total = int(offset), int(total)
    if not 0 <= offset < total <= MAX_BYTES or offset % CHUNK:
        raise ValueError("LoRA 文件超过 1024 MiB 或分片偏移无效。")
    return engine, name, run_id, checksum, offset, total


def store_chunk(models, args, data):
    engine, name, run_id, checksum, offset, total = args
    if len(data) != min(CHUNK, total - offset):
        raise ValueError("LoRA 分片长度不正确。")
    with _LOCK:
        folder = model_dir(models, engine)
        target = folder / filename(engine, name, run_id)
        complete = {"ok": True, "lora_name": engine + "/" + target.name}
        if os.path.lexists(target):
            if (target.is_symlink() or not target.is_file() or target.stat().st_size != total
                    or digest(target) != checksum):
                raise Conflict("已有同名的不同文件，未覆盖。")
            verify(target, engine, name, run_id)
            return complete

        part = folder / (".h3-" + run_id + ".part")
        if not offset:
            part.unlink(missing_ok=True)
        elif part.is_symlink() or not part.is_file() or part.stat().st_size != offset:
            raise Conflict("上传进度已变化，请从第一片重新上传。")
        with part.open("ab" if offset else "xb") as stream:
            stream.write(data)
        received = offset + len(data)
        if received != total:
            return {"ok": True, "received": received}
        try:
            if part.stat().st_size != total or digest(part) != checksum:
                raise ValueError("LoRA 文件校验失败，请重新上传。")
            verify(part, engine, name, run_id)
            os.link(part, target)
        finally:
            part.unlink(missing_ok=True)
        return complete


def register(routes):
    import folder_paths
    from aiohttp import web

    @routes.post("/h3/lora/install")
    async def install(request):
        try:
            args = parse_chunk(request.query)
            limit = min(CHUNK, args[-1] - args[-2])
            if (request.content_type != "application/octet-stream"
                    or request.headers.get("Content-Encoding", "identity") != "identity"
                    or request.content_length not in (None, limit)):
                raise ValueError("需要按约定的大小上传原始 LoRA 文件分片。")
            data = bytearray()
            async for block in request.content.iter_chunked(1024 * 1024):
                if len(block) + len(data) > limit:
                    raise ValueError("分片过大。")
                data.extend(block)
            result = await asyncio.to_thread(store_chunk, folder_paths.models_dir, args, data)
            return web.json_response(result)
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=409 if isinstance(exc, Conflict) else 400)
        except OSError:
            return web.json_response({"ok": False, "error": "无法保存 LoRA，请检查算力端磁盘空间。"}, status=500)
