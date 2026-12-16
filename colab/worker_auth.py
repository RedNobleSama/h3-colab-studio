"""ComfyUI middleware for all HTTP routes, including WebSocket upgrades."""
import hashlib
import hmac
import json
import os
import re
from pathlib import Path

from aiohttp import web
from server import PromptServer

NODE_CLASS_MAPPINGS = {}

_digest = os.environ.pop("H3_AUTH_SHA256", "")
_session = os.environ.pop("H3_TUNNEL_SESSION", "")
_state = Path("/content/h3-tunnel-state.json")


def _route_reply(request):
    """Answer only authenticated discovery, without receiving the bearer on a new origin."""
    nonce = request.headers.get("X-H3-Nonce", "")
    if not _session or not _digest or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        return None
    def sign(message):
        return hmac.new(bytes.fromhex(_digest), message.encode(), "sha256").hexdigest()
    expected = sign("h3-request:" + nonce)
    supplied = request.headers.get("X-H3-Proof", "")
    if not supplied.isascii() or not hmac.compare_digest(expected, supplied):
        return None
    try:
        data = json.loads(_state.read_text(encoding="utf-8"))
        if data["session"] != _session or not data["token_protected"]:
            return None
        # The notebook opens a standby only while a paired Studio is polling.
        _state.with_name("h3-sync-" + _session).touch()
        payload = json.dumps([_session, data["url"], data["backup"]], separators=(",", ":"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return web.json_response({"route": payload, "proof": sign(f"h3-response:{nonce}:{payload}")},
                             headers={"Cache-Control": "no-store"})


@web.middleware
async def require_worker_token(request, handler):
    if request.path == "/h3/tunnel" and request.method == "GET":
        reply = _route_reply(request)
        if reply is not None:
            return reply
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer ") or not hmac.compare_digest(
        hashlib.sha256(auth[7:].encode()).hexdigest(), _digest
    ):
        return web.Response(status=401, text="Worker token required",
                            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
    return await handler(request)


if _digest:
    PromptServer.instance.app.middlewares.insert(0, require_worker_token)
