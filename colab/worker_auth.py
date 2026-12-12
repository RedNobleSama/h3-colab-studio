"""ComfyUI middleware for all HTTP routes, including WebSocket upgrades."""
import hashlib
import hmac
import os

from aiohttp import web
from server import PromptServer

NODE_CLASS_MAPPINGS = {}

_digest = os.environ.pop("H3_AUTH_SHA256", "")


@web.middleware
async def require_worker_token(request, handler):
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or not hmac.compare_digest(
        hashlib.sha256(auth[7:].encode()).hexdigest(), _digest
    ):
        return web.Response(status=401, text="Worker token required",
                            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
    return await handler(request)


if _digest:
    PromptServer.instance.app.middlewares.insert(0, require_worker_token)
