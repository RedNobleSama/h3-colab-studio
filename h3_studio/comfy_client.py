"""Remote ComfyUI HTTP & WebSocket client for Google Colab Tunnel / local ComfyUI."""
from __future__ import annotations

import base64
import copy
import json
import mimetypes
import os
import shutil
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from .config import load_config, normalize_url

SAMPLER_NODES = {"397", "54", "isamp"}  # SelfLiftH3Sampler, Lite KSampler, P-H3-Image Sampler


class ComfyError(RuntimeError):
    """Raised when ComfyUI rejects a request or cannot be reached."""


class ComfyClient:
    """Stateless-friendly HTTP client for a remote ComfyUI instance (e.g. Colab Cloudflare Tunnel)."""

    def __init__(self) -> None:
        self._upload_cache: dict[tuple[str, str], tuple[int, int, str]] = {}
        self._lock = threading.Lock()

    def _require_url(self, url: str) -> str:
        clean = normalize_url(url)
        if not clean:
            raise ComfyError("尚未配置 Colab ComfyUI 地址，请先在顶部填入 trycloudflare 链接。")
        return clean

    def request_json(self, url: str, path: str, payload: dict[str, Any] | None = None, timeout: int = 60) -> Any:
        base = self._require_url(url)
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            base + path,
            data=data,
            method="POST" if data is not None else "GET",
            headers={"Content-Type": "application/json", "User-Agent": "H3-Colab-Studio/0.1"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if not raw:
                    return {}
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:2000]
            raise ComfyError(f"ComfyUI HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ComfyError(f"无法连接 Colab ComfyUI（{base}）：{exc.reason}") from exc

    def check_connection(self, url: str) -> dict[str, Any]:
        """Verify reachability, GPU VRAM, and installed H3 enhanced / P-H3-Image capabilities."""
        base = self._require_url(url)
        t0 = time.time()
        stats = self.request_json(base, "/system_stats", timeout=20)
        latency_ms = int((time.time() - t0) * 1000)
        devices = stats.get("devices") or []
        dev = devices[0] if devices else {}

        def has_node(node_name: str) -> bool:
            try:
                info = self.request_json(base, f"/object_info/{urllib.parse.quote(node_name)}", timeout=15)
                return node_name in info
            except Exception:
                return False

        def list_choices(node_name: str, field: str) -> list[str]:
            try:
                info = self.request_json(base, f"/object_info/{urllib.parse.quote(node_name)}", timeout=15)
                req_inputs = info.get(node_name, {}).get("input", {}).get("required", {})
                spec = req_inputs.get(field)
                if isinstance(spec, list) and spec and isinstance(spec[0], list):
                    return [str(x) for x in spec[0]]
            except Exception:
                pass
            return []

        has_selflift = has_node("SelfLiftH3Sampler")
        has_bridge = has_node("MiniMaxH3SemanticBridgeApplyT8")
        has_motion = has_node("MiniMaxH3MotionContext")
        has_ph3_node = has_node("PH3ImageConditioning")

        unets = list_choices("UNETLoader", "unet_name")
        loras = list_choices("LoraLoaderModelOnly", "lora_name")
        clips = list_choices("CLIPLoader", "clip_name")
        vaes = list_choices("VAELoader", "vae_name")

        has_core_unet = any("Minimax-h3_Singularity" in x for x in unets)
        has_enhanced_loras = any("pika_h3_flex_ref2va" in x for x in loras)
        has_ph3_models = (
            any("p-h3-image_lora" in x for x in loras)
            and any("p-h3-image_text_encoder" in x for x in clips)
            and any("p-h3-image_vae" in x for x in vaes)
        )

        queue_info = {}
        try:
            q = self.request_json(base, "/queue", timeout=10)
            queue_info = {
                "running": len(q.get("queue_running") or []),
                "pending": len(q.get("queue_pending") or []),
            }
        except Exception:
            queue_info = {"running": 0, "pending": 0}

        return {
            "ok": True,
            "url": base,
            "latency_ms": latency_ms,
            "gpu": dev.get("name", "Unknown GPU"),
            "vram_total_gb": round((dev.get("vram_total") or 0) / 2**30, 1),
            "vram_free_gb": round((dev.get("vram_free") or 0) / 2**30, 1),
            "comfyui_version": (stats.get("system") or {}).get("comfyui_version", ""),
            "queue": queue_info,
            "capabilities": {
                "core_h3": has_core_unet,
                "enhanced": bool(has_selflift and has_bridge and has_enhanced_loras),
                "motion_context": has_motion,
                "ph3_image": bool(has_ph3_node and has_ph3_models),
                "nodes": {
                    "SelfLiftH3Sampler": has_selflift,
                    "MiniMaxH3SemanticBridgeApplyT8": has_bridge,
                    "MiniMaxH3MotionContext": has_motion,
                    "PH3ImageConditioning": has_ph3_node,
                },
            },
        }

    def upload_file(self, url: str, local_path: Path, remote_name: str | None = None, force: bool = False) -> str:
        """Upload an image, video, or audio file to ComfyUI's input directory via /upload/image."""
        base = self._require_url(url)
        if not local_path.is_file():
            raise ComfyError(f"本地文件不存在：{local_path}")
        target_name = remote_name or local_path.name
        st = local_path.stat()
        cache_key = (base, target_name)

        if not force:
            with self._lock:
                cached = self._upload_cache.get(cache_key)
                if cached and cached[0] == st.st_size and cached[1] == int(st.st_mtime):
                    return cached[2]

        boundary = "----H3ColabStudio" + uuid.uuid4().hex
        mime = mimetypes.guess_type(target_name)[0] or "application/octet-stream"
        file_bytes = local_path.read_bytes()

        body = bytearray()
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(b'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n')
        body.extend(f"--{boundary}\r\n".encode("utf-8"))
        body.extend(
            f'Content-Disposition: form-data; name="image"; filename="{target_name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n".encode("utf-8")
        )
        body.extend(file_bytes)
        body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

        req = urllib.request.Request(
            base + "/upload/image",
            data=bytes(body),
            method="POST",
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "H3-Colab-Studio/0.1",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                up = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:1000]
            raise ComfyError(f"上传素材 {target_name} 失败（HTTP {exc.code}）：{detail}") from exc
        except urllib.error.URLError as exc:
            raise ComfyError(f"上传素材 {target_name} 网络失败：{exc.reason}") from exc

        sub = up.get("subfolder") or ""
        name = up.get("name") or target_name
        remote_ref = f"{sub}/{name}" if sub else name
        with self._lock:
            self._upload_cache[cache_key] = (st.st_size, int(st.st_mtime), remote_ref)
        return remote_ref

    def queue_prompt(self, url: str, workflow: dict[str, Any], client_id: str) -> str:
        res = self.request_json(url, "/prompt", {"prompt": workflow, "client_id": client_id}, timeout=60)
        pid = res.get("prompt_id")
        if not pid:
            raise ComfyError(f"ComfyUI 未返回 prompt_id：{res}")
        return str(pid)

    def get_queue(self, url: str) -> dict[str, Any]:
        return self.request_json(url, "/queue", timeout=20)

    def get_history(self, url: str, prompt_id: str) -> dict[str, Any] | None:
        res = self.request_json(url, f"/history/{urllib.parse.quote(prompt_id)}", timeout=30)
        return res.get(prompt_id)

    def interrupt(self, url: str) -> None:
        self.request_json(url, "/interrupt", {}, timeout=15)

    def free_memory(self, url: str) -> None:
        self.request_json(url, "/free", {"unload_models": True, "free_memory": True}, timeout=20)

    def download_view(self, url: str, fileinfo: dict[str, Any], dest_path: Path) -> Path:
        base = self._require_url(url)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        q = urllib.parse.urlencode(
            {
                "filename": fileinfo["filename"],
                "subfolder": fileinfo.get("subfolder", ""),
                "type": fileinfo.get("type", "output"),
            }
        )
        req = urllib.request.Request(base + "/view?" + q, headers={"User-Agent": "H3-Colab-Studio/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=600) as resp, open(dest_path, "wb") as fh:
                shutil.copyfileobj(resp, fh)
        except Exception as exc:
            raise ComfyError(f"从 Colab 下载结果失败：{exc}") from exc
        return dest_path


class WebSocketMonitor(threading.Thread):
    """Stdlib WebSocket listener for remote ComfyUI progress events (supports WSS & WS)."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.client_id = "h3studio-" + uuid.uuid4().hex[:8]
        self.state: dict[str, dict[str, Any]] = {}
        self.connected = False
        self.connected_url = ""
        self._mutex = threading.Lock()
        self._stop = threading.Event()
        self._sock: socket.socket | None = None

    def notify_url_changed(self) -> None:
        """Close active socket so monitor immediately reconnects to the new Colab URL."""
        s = self._sock
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    def run(self) -> None:
        while not self._stop.is_set():
            url = load_config().get("colab_url", "")
            if not url:
                self.connected = False
                self.connected_url = ""
                time.sleep(2)
                continue
            try:
                self._listen(url)
            except Exception:
                pass
            self.connected = False
            self.connected_url = ""
            time.sleep(3)

    def _listen(self, comfy_url: str) -> None:
        u = urllib.parse.urlparse(comfy_url)
        host = u.hostname
        if not host:
            raise ConnectionError("Invalid URL")
        is_tls = u.scheme == "https"
        port = u.port or (443 if is_tls else 80)
        host_header = host if (is_tls and port == 443) or (not is_tls and port == 80) else f"{host}:{port}"

        raw_sock = socket.create_connection((host, port), timeout=20)
        sock: socket.socket = raw_sock
        if is_tls:
            sock = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=host)
        self._sock = sock

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        ws_path = f"{u.path.rstrip('/')}/ws?clientId={self.client_id}"
        handshake = (
            f"GET {ws_path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"User-Agent: H3-Colab-Studio/0.1\r\n\r\n"
        )
        sock.sendall(handshake.encode("ascii"))

        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(1024)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed")
            head += chunk
        status_line = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status_line:
            raise ConnectionError(f"WebSocket refused: {status_line!r}")

        buf = head.split(b"\r\n\r\n", 1)[1]
        sock.settimeout(60)
        self.connected = True
        self.connected_url = comfy_url

        def read_exact(n: int) -> bytes:
            nonlocal buf
            while len(buf) < n:
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    # Send client ping to keep tunnel alive
                    mask_key = os.urandom(4)
                    sock.sendall(b"\x89\x80" + mask_key)
                    if load_config().get("colab_url", "") != comfy_url:
                        raise ConnectionError("URL changed")
                    continue
                if not chunk:
                    raise ConnectionError("WebSocket closed")
                buf += chunk
            out, buf = buf[:n], buf[n:]
            return out

        try:
            while not self._stop.is_set():
                b1, b2 = read_exact(2)
                opcode = b1 & 0x0F
                length = b2 & 0x7F
                if length == 126:
                    length = struct.unpack(">H", read_exact(2))[0]
                elif length == 127:
                    length = struct.unpack(">Q", read_exact(8))[0]
                mask = read_exact(4) if (b2 & 0x80) else None
                payload = read_exact(length)
                if mask:
                    payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
                if opcode == 8:
                    raise ConnectionError("WebSocket closed by remote")
                if opcode == 9:  # ping -> masked pong
                    m = os.urandom(4)
                    hdr = bytes([0x8A, 0x80 | len(payload)]) if len(payload) < 126 else b"\x8A\x80"
                    if len(payload) < 126:
                        sock.sendall(hdr + m + bytes(c ^ m[i % 4] for i, c in enumerate(payload)))
                elif opcode == 1:
                    try:
                        self._handle(json.loads(payload.decode("utf-8")))
                    except Exception:
                        pass
        finally:
            try:
                sock.close()
            except Exception:
                pass
            if self._sock is sock:
                self._sock = None

    def _handle(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        data = msg.get("data") or {}
        pid = data.get("prompt_id")
        if not pid:
            return
        now = time.time()
        with self._mutex:
            st = self.state.setdefault(
                pid,
                {
                    "started": None,
                    "node": None,
                    "node_since": None,
                    "steps": [],
                    "max": 0,
                    "nodes_seen": {},
                    "done": False,
                },
            )
            if kind == "execution_start":
                st["started"] = now
            elif kind == "executing":
                node = data.get("node")
                if st["node"] is not None and st["node_since"]:
                    st["nodes_seen"][st["node"]] = now - st["node_since"]
                st["node"] = node
                st["node_since"] = now
                if node is None:
                    st["done"] = True
            elif kind == "progress":
                if str(data.get("node")) in SAMPLER_NODES:
                    st["max"] = int(data.get("max") or 0)
                    val = int(data.get("value") or 0)
                    if not st["steps"] or st["steps"][-1][1] != val:
                        st["steps"].append((now, val))
            elif kind in ("execution_success", "execution_error", "execution_interrupted"):
                st["done"] = True
                st["finished"] = now

    def snapshot(self, prompt_id: str) -> dict[str, Any] | None:
        with self._mutex:
            st = self.state.get(prompt_id)
            return copy.deepcopy(st) if st else None


COMFY = ComfyClient()
MONITOR = WebSocketMonitor()
