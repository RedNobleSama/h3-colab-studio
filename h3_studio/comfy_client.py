"""Remote ComfyUI HTTP & WebSocket client for Google Colab Tunnel / local ComfyUI."""
from __future__ import annotations

import base64
import copy
import hashlib
import http.client
import concurrent.futures
import json
import mimetypes
import os
import re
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

from . import USER_AGENT, connection_checks, enhance_graph, sd, transfers
from .config import checked_worker_token, load_config, normalize_url, worker_token
from .workflows import (
    N_IMG_SAMPLER, build_enhanced_video_workflow, build_h3_image_workflow,
    build_lite_video_workflow, build_sd_image_workflow,
)

SAMPLER_NODES = {"397", "54", N_IMG_SAMPLER, "train", "enhance"}


class ComfyError(RuntimeError):
    """Raised when ComfyUI rejects a request or cannot be reached."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class WorkerReadError(ComfyError):
    """A redacted diagnostic for a worker read. Never retain a response body or tunnel URL."""

    def __init__(self, stage: str, reason: str, *, transient: bool = False, status: int | None = None):
        super().__init__(f"{stage} · {reason}", status=status)
        self.transient = transient


def _read_error(stage: str, exc: Exception) -> WorkerReadError:
    code = exc.status if isinstance(exc, ComfyError) else getattr(exc, "code", None)
    if code is not None:
        retry = code in (408, 500, 502, 503, 504, 520, 521, 522, 523, 524, 530)
        if code in (401, 403):
            detail = "访问被拒绝，请核对当前地址的口令。"
        elif code == 429:
            detail = "请求受限，请稍后再试。"
        elif code in (525, 526):
            detail = "网关与后端的 HTTPS 连接异常，请检查算力端证书。"
        elif retry:
            detail = "网关或算力端暂时无法响应，请检查隧道和 ComfyUI 是否仍在运行。"
        else:
            detail = "请核对算力地址和 ComfyUI 接口。"
        return WorkerReadError(stage, f"HTTP {code}，{detail}", transient=retry, status=code)
    cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(cause, ssl.SSLCertVerificationError):
        return WorkerReadError(stage, "HTTPS 证书校验未通过，请核对域名、系统时间和代理设置。")
    if isinstance(cause, socket.gaierror):
        reason = "DNS 无法解析算力地址，请核对域名与本机网络。"
    elif isinstance(cause, ssl.SSLEOFError):
        reason = "HTTPS 连接提前关闭（TLS EOF），请检查网络、代理和隧道。"
    elif isinstance(cause, ssl.SSLError):
        return WorkerReadError(stage, "TLS 连接失败，请核对 HTTPS 地址、证书和代理。")
    elif isinstance(cause, TimeoutError):
        reason = "响应超时，算力端可能繁忙或网络不稳定。"
    elif isinstance(cause, ConnectionRefusedError):
        reason = "连接被拒绝，请确认 ComfyUI 和隧道已启动。"
    elif isinstance(cause, (http.client.IncompleteRead, ConnectionError)):
        reason = "连接中断，未收到完整响应。"
    elif isinstance(cause, (ValueError, http.client.HTTPException)):
        return WorkerReadError(stage, "响应格式异常，请确认地址指向 ComfyUI，检查是否返回了网关页面。")
    else:
        reason = "网络连接失败，请检查网络、代理或隧道。"
    return WorkerReadError(stage, reason, transient=True)


_READ_STAGES = {"system_stats": "设备检测", "object_info": "节点清单", "queue": "任务队列", "history": "任务历史"}


class PromptRejected(ComfyError):
    """The worker explicitly declined a prompt, rather than losing its reply."""


def verify_prompt_row(row, prompt_id: str, marker: str | None) -> None:
    """Older versions omit metadata. When present it must agree with the local run."""
    if row is None:
        return
    if not isinstance(row, (tuple, list)) or len(row) < 2 or row[1] != prompt_id:
        raise ComfyError("算力端返回的任务编号与原任务不符。")
    if marker and len(row) > 3 and isinstance(row[3], dict) and row[3].get("h3_request_id", marker) != marker:
        raise ComfyError("算力端的请求标记与原任务不符，请核对地址。")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _is_ngrok_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host.endswith((".ngrok-free.app", ".ngrok-free.dev", ".ngrok.app", ".ngrok.io"))


def _open_worker(base: str, req: urllib.request.Request, timeout: float, token: str | None = None):
    """Apply the exact worker's secret to one request, never to a redirect or URL."""
    token = worker_token(base) if token is None else checked_worker_token(base, token)
    if _is_ngrok_url(base):
        req.add_unredirected_header("ngrok-skip-browser-warning", "1")
    try:
        if not token:
            return urllib.request.urlopen(req, timeout=timeout)
        req.add_unredirected_header("Authorization", f"Bearer {token}")
        return urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            exc.close()
            raise ComfyError("Colab 拒绝访问，请核对当前地址对应的访问令牌并重新连接。", status=exc.code) from None
        if token:
            # Untrusted error pages can echo inbound credentials.
            exc.close()
            raise ComfyError(f"ComfyUI HTTP {exc.code}，请检查算力地址、模型与节点依赖及 Colab 日志。", status=exc.code) from None
        raise


def _sd_loras(catalog: dict[str, Any]) -> list[str]:
    names = _model_choices(catalog.get("LoraLoader") or {}, "lora_name")
    return sorted({name for name in names if sd.valid_lora(name)}, key=str.casefold)


def _advice(capabilities: dict[str, Any], device: dict[str, Any]) -> list[str]:
    advice = []
    standalone = any(capabilities.get(k) for k in ("seedvr2", "rife", "latentsync"))
    if not capabilities["core_h3"] and not standalone:
        advice.append("H3 核心模型或节点未就绪。请重新运行 Colab ①②③，检查模型下载和自定义节点日志。")
    elif capabilities["core_h3"] and not capabilities["motion_context"]:
        advice.append("分段与延伸视频需要 H3 增强节点和模型。请检查 ① 的安装日志及 ② 的 INSTALL_ENHANCED。")
    if not capabilities["sd_image"] and not standalone:
        advice.append("SD 尚未就绪。请在 ② 勾选 SDXL 或 SD 1.5，并检查 models/checkpoints。")
    if 0 < (device.get("vram_total") or 0) < 20 * 2**30:
        advice.append("显存较小。建议先用 SD 1.5，视频尝试 Lite、480p 和短时长，或更换大显存 GPU。")
    elif "vram_free" in device and (device.get("vram_free") or 0) < 4 * 2**30:
        advice.append("当前空闲显存较少。可在队列空闲时释放显存，或开启切换模型时自动释放。")
    return advice


def _model_choices(node: dict[str, Any], field: str) -> list[str]:
    inputs = node.get("input") or {}
    spec = inputs.get("required", {}).get(field) or inputs.get("optional", {}).get(field)
    if not isinstance(spec, list) or not spec:
        return []
    if isinstance(spec[0], list):
        return spec[0]
    if len(spec) > 1 and isinstance(spec[1], dict):
        return spec[1].get("options") or []
    return []


def _sd_checkpoints(catalog: dict[str, Any]) -> list[str]:
    choices = _model_choices(catalog.get("CheckpointLoaderSimple") or {}, "ckpt_name")
    return sorted({name for name in choices if sd.valid_checkpoint(name)}, key=str.casefold)


def _missing_items(catalog: dict[str, Any], graph: dict[str, Any]) -> list[str]:
    missing = set()
    for node in graph.values():
        name = node["class_type"]
        if not isinstance(catalog.get(name), dict):
            missing.add(name)
            continue
        if name == "CheckpointLoaderSimple":
            if not _sd_checkpoints(catalog):
                missing.add("models/checkpoints/*.safetensors")
            continue
        if name in ("MiniMaxH3MotionContext", "MiniMaxH3MotionContextTrim", "MiniMaxH3AddGuide"):
            required = (catalog[name].get("input") or {}).get("required") or {}
            for key in required.keys() - node["inputs"].keys():
                missing.add(f"{name}.{key}")
            if name == "MiniMaxH3MotionContext":
                for field in ("hold", "context_length"):
                    choices = _model_choices(catalog[name], field)
                    value = str(node["inputs"][field])
                    if choices and value not in map(str, choices):
                        missing.add(f"{name}.{field}={value}")
        for field, value in node["inputs"].items():
            if isinstance(value, str) and value.endswith(".safetensors"):
                if value not in _model_choices(catalog[name], field):
                    missing.add(value)
    return sorted(missing)


def _resolve_h3_image_models(catalog: dict[str, Any], cfg: dict[str, Any]) -> tuple[str, str]:
    """Select the installed MiniMax-H3-Image UNET and CLIP weights (e.g. w4a8 or int8_convrot)."""
    h3i = cfg["h3_image"]
    unet_choices = set(_model_choices(catalog.get("UNETLoader") or {}, "unet_name"))
    clip_choices = set(_model_choices(catalog.get("CLIPLoader") or {}, "clip_name"))
    unet = h3i["unet"]
    if unet not in unet_choices:
        for cand in h3i.get("unet_candidates") or ():
            if cand in unet_choices:
                unet = cand
                break
    clip = h3i["clip"]
    if clip not in clip_choices:
        for cand in h3i.get("clip_candidates") or ():
            if cand in clip_choices:
                clip = cand
                break
    return unet, clip


def _base_graphs(cfg: dict[str, Any]):
    size = (960, 544)
    lite, *_ = build_lite_video_workflow("", "Ref2VA", {}, seconds=10, size=size, seed=0)
    enhanced, *_ = build_enhanced_video_workflow(cfg, "", "Ref2VA", {}, seconds=10, size=size, seed=0)
    ref = {"remote_name": "frame.png"}
    motion, *_ = build_enhanced_video_workflow(
        cfg, "", "Ref2VA", {"image": [ref]}, seconds=10, size=size, seed=0, extend_tail_remote="tail.mp4"
    )
    options = sd.options({"engine": "sdxl"}, has_image=True)
    sd_graph, _ = build_sd_image_workflow("", (1024, 1024), options, source_image="frame.png", seed=0)
    sd_graph["empty"] = {"class_type": "EmptyLatentImage", "inputs": {}}
    return lite, enhanced, motion, sd_graph


def _required_node_types(cfg: dict[str, Any]) -> list[str]:
    """Node classes inspected by the capability check; never fetch the full inventory."""
    graphs = _base_graphs(cfg)
    h3_img, _ = build_h3_image_workflow(
        cfg, "", (1024, 1024), [{"remote_name": "frame.png"}], seed=0,
        unet_name=cfg["h3_image"]["unet"], clip_name=cfg["h3_image"]["clip"],
    )
    names = {node["class_type"] for graph in (*graphs, h3_img) for node in graph.values()}
    names.update(enhance_graph.required_node_types())
    names.update(("CheckpointLoaderSimple", "LoraLoader", "MiniMaxH3AddGuide"))
    return sorted(names)


def _capabilities(catalog: dict[str, Any], cfg: dict[str, Any], base_graphs=None) -> dict[str, Any]:
    """Compare the default workflows against ComfyUI's installed nodes and model choices."""
    lite, enhanced, motion, sd_graph = base_graphs or _base_graphs(cfg)
    h3_unet, h3_clip = _resolve_h3_image_models(catalog, cfg)
    h3_img, _ = build_h3_image_workflow(
        cfg, "", (1024, 1024), [{"remote_name": "frame.png"}], seed=0,
        unet_name=h3_unet, clip_name=h3_clip
    )
    checkpoints = _sd_checkpoints(catalog)

    # The core badge represents shared video weights, not Lite-only sampler nodes.
    core = {key: node for key, node in lite.items() if node["class_type"] in {"UNETLoader", "VAELoader", "CLIPLoader"}}
    graphs = {"core_h3": core, "lite": lite, "enhanced": enhanced, "motion_context": motion,
              "h3_image": h3_img, "sd_image": sd_graph}
    missing = {name: _missing_items(catalog, graph) for name, graph in graphs.items()}
    missing["end_guide"] = [] if "MiniMaxH3AddGuide" in catalog else ["MiniMaxH3AddGuide"]
    missing.update(enhance_graph.missing_features(catalog))
    for engine, filename in sd.DEFAULT_CHECKPOINTS.items():
        missing[engine] = [*missing["sd_image"], *([] if filename in checkpoints else [filename])]
    node_names = {node["class_type"] for graph in graphs.values() for node in graph.values()}
    unet_choices = set(_model_choices(catalog.get("UNETLoader") or {}, "unet_name"))
    return {
        **{name: not entries for name, entries in missing.items()},
        "h3_image_unet": h3_unet if h3_unet in unet_choices else "",
        "sd_checkpoints": checkpoints,
        "sd_loras": _sd_loras(catalog),
        "missing": missing,
        "nodes": {name: name in catalog for name in sorted(node_names)},
    }


class ComfyClient:
    """Stateless-friendly HTTP client for a remote ComfyUI instance (e.g. Colab Cloudflare Tunnel)."""

    def __init__(self) -> None:
        self._upload_cache: dict[tuple[str, str], tuple[int, int, str]] = {}
        self._h3_image_models: dict[str, tuple[str, str]] = {}
        self._lock = threading.Lock()

    def _require_url(self, url: str) -> str:
        clean = normalize_url(url)
        if not clean:
            raise ComfyError("尚未配置 Colab ComfyUI 地址，请先在顶部填入 trycloudflare 链接。")
        return clean

    def request_json(self, url: str, path: str, payload: dict[str, Any] | None = None, timeout: int = 60,
                     *, token: str | None = None) -> Any:
        base = self._require_url(url)
        stage = _READ_STAGES.get(path.split("?", 1)[0].strip("/").split("/", 1)[0])
        if payload is not None:
            return self._request_once(base, path, payload, timeout, token)

        # A fresh request may recover a broken tunnel socket. Bound the second
        # attempt by the remaining read budget. Never replay a mutation.
        timeout = connection_checks.checkpoint(stage, timeout)
        deadline = time.monotonic() + timeout
        for attempt in range(2):
            try:
                timeout = connection_checks.checkpoint(timeout=timeout)
                result = self._request_once(base, path, None, timeout, token)
                connection_checks.checkpoint()
                return result
            except (ComfyError, OSError, http.client.HTTPException, ValueError) as exc:
                if isinstance(exc, urllib.error.HTTPError):
                    exc.close()
                issue = _read_error(stage or "算力查询", exc)
                if not stage or attempt or not issue.transient or deadline - time.monotonic() < 1:
                    raise issue from None
            time.sleep(0.4)
            timeout = max(0.1, deadline - time.monotonic())

    @staticmethod
    def _request_once(base: str, path: str, payload: dict | None, timeout: float, token: str | None) -> Any:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            base + path,
            data=data,
            method="POST" if data is not None else "GET",
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        )
        try:
            with _open_worker(base, req, timeout, token) as resp:
                raw = connection_checks.read_response(resp)
                if not raw:
                    if data is None:
                        raise http.client.IncompleteRead(raw)
                    return {}
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if data is None:
                raise
            detail = exc.read().decode("utf-8", "replace")[:2000]
            raise ComfyError(f"ComfyUI HTTP {exc.code}: {detail}", status=exc.code) from exc
        except urllib.error.URLError as exc:
            if data is None:
                raise
            raise ComfyError(f"无法连接 Colab ComfyUI（{base}）：{exc.reason}") from exc

    def _fetch_node_info(self, base: str, name: str, token: str | None):
        try:
            payload = self.request_json(
                base, "/object_info/" + urllib.parse.quote(name, safe=""), timeout=10, token=token
            )
        except WorkerReadError as exc:
            if exc.status == 404:
                return None
            raise
        if isinstance(payload, dict) and isinstance(payload.get(name), dict):
            return payload[name]
        return None

    def _fetch_nodes(self, base: str, types: list[str] | tuple[str, ...], *,
                     token: str | None = None) -> dict[str, Any]:
        """Probe only the listed node classes.

        A full /object_info payload is multi-megabyte and stalls on slow free tunnels. Per-node
        payloads stay small and run concurrently under the shared connection-check deadline.
        """
        types = sorted(set(types))
        catalog: dict[str, Any] = {}

        def fetch(name):
            with connection_checks.follow():
                return self._fetch_node_info(base, name, token)

        error: Exception | None = None
        connection_checks.checkpoint("节点清单")
        pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=min(64, max(1, len(types))), thread_name_prefix="h3-node-info"
        )
        futures = {pool.submit(fetch, name): name for name in types}
        try:
            pending = set(futures)
            while pending:
                left = connection_checks.checkpoint("节点清单", timeout=1.0)
                done, pending = concurrent.futures.wait(
                    pending, timeout=max(0.02, left), return_when=concurrent.futures.FIRST_COMPLETED
                )
                for future in done:
                    try:
                        info = future.result()
                    except Exception as exc:
                        if error is None:
                            error = exc
                        continue
                    if isinstance(info, dict):
                        catalog[futures[future]] = info
                if error is not None:
                    break
            if error is not None:
                raise error
        finally:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
        return catalog

    def _fetch_catalog(self, base: str, cfg: dict[str, Any], *, token: str | None) -> dict[str, Any]:
        return self._fetch_nodes(base, _required_node_types(cfg), token=token)

    def check_connection(self, url: str, *, token: str | None = None) -> dict[str, Any]:
        """Verify reachability, GPU VRAM, and installed H3 enhanced / MiniMax-H3-Image capabilities."""
        base = self._require_url(url)
        t0 = time.time()
        token = worker_token(base) if token is None else checked_worker_token(base, token)
        stats = self.request_json(base, "/system_stats", timeout=8, token=token)
        latency_ms = int((time.time() - t0) * 1000)
        if (not isinstance(stats, dict) or not isinstance(stats.get("devices"), list)
                or not stats["devices"] or not isinstance(stats["devices"][0], dict)):
            raise ComfyError("设备检测 · 未收到 ComfyUI 设备信息，请检查算力地址。")
        dev = stats["devices"][0]
        cfg = load_config()
        catalog = self._fetch_catalog(base, cfg, token=token)
        if not catalog:
            raise ComfyError("无法读取 ComfyUI 节点清单，请检查算力地址。")
        capabilities = _capabilities(catalog, cfg)

        queue_info = {}
        queue_error = "任务队列 · 队列格式异常，请确认地址指向 ComfyUI。"
        try:
            q = self.request_json(base, "/queue", timeout=5, token=token)
            if isinstance(q, dict) and all(isinstance(q.get(k), list) for k in ("queue_running", "queue_pending")):
                queue_info = {"running": len(q["queue_running"]), "pending": len(q["queue_pending"])}
        except WorkerReadError as exc:
            queue_error = str(exc)
        except (OSError, ComfyError, ValueError):
            pass
        advice = _advice(capabilities, dev)
        if not queue_info:
            advice.append(queue_error)
        connection_checks.checkpoint()
        with self._lock:
            self._h3_image_models[base] = _resolve_h3_image_models(catalog, cfg)

        return {
            "ok": True,
            "url": base,
            "has_colab_token": bool(token),
            "advice": advice,
            "latency_ms": latency_ms,
            "gpu": dev.get("name", "Unknown GPU"),
            "vram_total_gb": round((dev.get("vram_total") or 0) / 2**30, 1),
            "vram_free_gb": round((dev.get("vram_free") or 0) / 2**30, 1),
            "comfyui_version": (stats.get("system") or {}).get("comfyui_version", ""),
            "queue": queue_info,
            "queue_error": "" if queue_info else queue_error,
            "capabilities": capabilities,
        }

    def ensure_video_support(self, url: str, cfg: dict, *, initial_task: str = "Ref2VA",
                             end_guide: bool = False, audio: bool = False, intensity: str = "off") -> None:
        """Check every distinct graph used by this run before uploading or spending GPU time."""
        ref = {"remote_name": "frame.png"}
        inputs = {"image": [ref], "audio": [{"remote_name": "voice.wav"}] if audio else []}
        motion, *_ = build_enhanced_video_workflow(
            cfg, "", "Ref2VA", inputs, seconds=10, size=(960, 544), seed=0, intensity=intensity,
            extend_tail_remote="tail.mp4", last_frame_remote="end.png" if end_guide else None,
        )
        graphs = [motion]
        if initial_task != "Ref2VA":
            first, *_ = build_enhanced_video_workflow(
                cfg, "", initial_task, {"image": [ref]}, seconds=10, size=(960, 544), seed=0, intensity=intensity,
            )
            graphs.append(first)
        catalog = self._fetch_nodes(url, {node["class_type"] for graph in graphs for node in graph.values()})
        if not catalog:
            raise ComfyError("无法读取算力端的节点清单，尚未提交本段。请重新检测连接。")
        missing = set(_missing_items(catalog, motion))
        if initial_task != "Ref2VA":
            missing.update(_missing_items(catalog, graphs[1]))
        if missing:
            raise ComfyError("分段或续拍所需的节点或模型未就绪，尚未提交本段。请检查 Colab 增强套件。缺少 "
                             + "、".join(sorted(missing)[:10]))

    def resolve_h3_image_models(self, url: str, cfg: dict[str, Any], *, probe: bool = False) -> tuple[str, str]:
        """Pick the installed MiniMax-H3-Image UNET/CLIP variant on the worker (e.g. w4a8 vs int8_convrot)."""
        base = self._require_url(url)
        with self._lock:
            cached = self._h3_image_models.get(base)
        if cached:
            return cached
        if not probe:
            return cfg["h3_image"]["unet"], cfg["h3_image"]["clip"]
        catalog: dict[str, Any] = {}
        for node_type in ("UNETLoader", "CLIPLoader"):
            try:
                info = self.request_json(base, f"/object_info/{node_type}", timeout=15)
            except (ComfyError, OSError, ValueError):
                continue
            if isinstance(info, dict) and isinstance(info.get(node_type), dict):
                catalog[node_type] = info[node_type]
        resolved = _resolve_h3_image_models(catalog, cfg)
        if catalog:
            with self._lock:
                self._h3_image_models[base] = resolved
        return resolved

    def ensure_sd_checkpoint(self, url: str, checkpoint: str) -> None:
        """Check the selected worker before transmitting an img2img source."""
        catalog = self.request_json(url, "/object_info/CheckpointLoaderSimple", timeout=20)
        if not isinstance(catalog, dict) or "CheckpointLoaderSimple" not in catalog:
            raise ComfyError("当前算力端缺少 CheckpointLoaderSimple，请检查 ComfyUI 安装。")
        if checkpoint not in _sd_checkpoints(catalog):
            raise ComfyError(
                f"当前 Colab 未找到 {checkpoint}。请在笔记本第 ② 步勾选对应的 SD 模型，"
                "或将完整模型放入 ComfyUI/models/checkpoints 后重新检测。"
            )

    def ensure_sd_lora(self, url: str, name: str, *additional: str) -> None:
        catalog = self.request_json(url, "/object_info/LoraLoader", timeout=20)
        choices = _sd_loras(catalog) if isinstance(catalog, dict) else []
        for filename in (name, *additional):
            if filename not in choices:
                raise ComfyError(f"当前 Colab 缺少 SD LoRA「{filename}」或 LoraLoader 节点。请检查 models/loras 后重新连接。")

    def upload_file(self, url: str, local_path: Path, remote_name: str | None = None, force: bool = False) -> str:
        """Upload an image, video, or audio file to ComfyUI's input directory via /upload/image."""
        base = self._require_url(url)
        if not local_path.is_file():
            raise ComfyError(f"本地文件不存在：{local_path}")
        target_name = remote_name or local_path.name
        st = local_path.stat()
        cache_key = (base, target_name)

        with self._lock:
            cached = self._upload_cache.get(cache_key)
            if not force and cached and cached[:2] == (st.st_size, st.st_mtime_ns):
                return cached[2]
            self._upload_cache.pop(cache_key, None)

        boundary = "----H3ColabStudio" + uuid.uuid4().hex
        mime = mimetypes.guess_type(target_name)[0] or "application/octet-stream"
        prefix = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{target_name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
        suffix = f"\r\n--{boundary}--\r\n".encode("ascii")

        def multipart(stream):
            # An explicit byte length keeps urllib from switching the wire format
            # to chunked transfer. Never send more file data than advertised.
            yield prefix
            remaining = st.st_size
            while remaining:
                block = stream.read(min(remaining, 256 * 1024))
                if not block:
                    raise ComfyError(f"上传过程中本地文件被截断，请重试：{target_name}")
                remaining -= len(block)
                yield block
            if stream.read(1):
                raise ComfyError(f"上传过程中本地文件变大，请重试：{target_name}")
            yield suffix

        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                with local_path.open("rb") as source:
                    req = urllib.request.Request(
                        base + "/upload/image",
                        data=multipart(source),
                        method="POST",
                        headers={
                            "Content-Type": f"multipart/form-data; boundary={boundary}",
                            "Content-Length": str(len(prefix) + st.st_size + len(suffix)),
                            "User-Agent": USER_AGENT,
                        },
                    )
                    with _open_worker(base, req, 300) as resp:
                        up = json.loads(resp.read().decode("utf-8"))
                current = local_path.stat()
                if (not os.path.samestat(st, current) or st.st_size != current.st_size
                        or st.st_mtime_ns != current.st_mtime_ns):
                    raise ComfyError(f"上传过程中本地文件已变更，请重试：{target_name}")
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:1000]
                if exc.code in (502, 503, 504, 520, 521, 522, 524) and attempt < 2:
                    last_exc = exc
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise ComfyError(f"上传素材 {target_name} 失败（HTTP {exc.code}）：{detail}") from exc
            except urllib.error.URLError as exc:
                if transfers._is_transient_error(exc) and attempt < 2:
                    last_exc = exc
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise ComfyError(f"上传素材 {target_name} 网络失败：{exc.reason}") from exc
            except OSError as exc:
                if transfers._is_transient_error(exc) and attempt < 2:
                    last_exc = exc
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise ComfyError(f"上传素材 {target_name} 失败：{exc}") from exc
        else:
            raise ComfyError(f"上传素材 {target_name} 多次重试后仍失败：{last_exc}")

        sub = up.get("subfolder") or ""
        name = up.get("name") or target_name
        remote_ref = f"{sub}/{name}" if sub else name
        with self._lock:
            self._upload_cache[cache_key] = (st.st_size, st.st_mtime_ns, remote_ref)
        return remote_ref

    def queue_prompt(self, url: str, workflow: dict[str, Any], client_id: str,
                     request_id: str | None = None) -> str:
        payload = {"prompt": workflow, "client_id": client_id}
        if request_id:
            # New workers accept a client UUID. Older versions may mint another ID
            # but retain extra_data on the queue and in history.
            payload.update(prompt_id=request_id, extra_data={"h3_request_id": request_id})
        try:
            res = self.request_json(url, "/prompt", payload, timeout=60)
        except ComfyError as exc:
            if exc.status in (400, 401, 403, 404, 405, 413, 422, 429):
                raise PromptRejected(str(exc), status=exc.status) from exc
            raise
        pid = res.get("prompt_id") if isinstance(res, dict) else None
        if not isinstance(pid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", pid):
            raise ComfyError("ComfyUI 未返回有效的任务编号。")
        return pid

    def get_queue(self, url: str) -> dict[str, Any]:
        return self.request_json(url, "/queue", timeout=20)

    def get_history(self, url: str, prompt_id: str) -> dict[str, Any] | None:
        res = self.request_json(url, f"/history/{urllib.parse.quote(prompt_id)}", timeout=30)
        if not isinstance(res, dict) or (prompt_id in res and not isinstance(res[prompt_id], dict)):
            raise WorkerReadError("任务历史", "未收到有效的任务记录，请检查 ComfyUI。")
        return res.get(prompt_id)

    def find_prompt(self, url: str, prompt_id: str, *, unconfirmed: bool = False,
                    request_marker: str | None = None) -> str:
        """Explicit recovery only. Never associate jobs by filename, prompt text or seed."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", prompt_id):
            raise ValueError("原任务编号无效，无法核对。")
        queue = self.get_queue(url)
        if not isinstance(queue, dict) or not all(isinstance(queue.get(k), list)
                                                 for k in ("queue_running", "queue_pending")):
            raise ComfyError("无法核对算力端队列。")

        def marked(row) -> str | None:
            if (isinstance(row, (list, tuple)) and len(row) > 3 and isinstance(row[3], dict)
                    and row[3].get("h3_request_id") == prompt_id and isinstance(row[1], str)
                    and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", row[1])):
                return row[1]
            return None

        rows = queue["queue_running"] + queue["queue_pending"]
        expected = prompt_id if unconfirmed else request_marker
        direct = [row for row in rows if isinstance(row, (list, tuple)) and len(row) > 1 and row[1] == prompt_id]
        if direct:
            for row in direct:
                verify_prompt_row(row, prompt_id, expected)
            return prompt_id
        entry = self.get_history(url, prompt_id)
        if entry:
            verify_prompt_row(entry.get("prompt"), prompt_id, expected)
            return prompt_id
        if unconfirmed:
            # Legacy servers may assign a different UUID. Only on a manual
            # lookup, check their bounded recent history for our exact marker.
            matches = {pid for row in rows if (pid := marked(row))}
            recent = self.request_json(url, "/history?max_items=20", timeout=30)
            if isinstance(recent, dict):
                matches.update(pid for pid, item in recent.items() if isinstance(item, dict)
                               and marked(item.get("prompt")) == pid)
            if len(matches) == 1:
                return matches.pop()
            if matches:
                raise ComfyError("发现多个相同请求标记，请人工核对算力端。")
        raise ComfyError("没有找到匹配的原任务。已保留本地记录，未重新提交。")

    def delete_queued(self, url: str, prompt_id: str) -> None:
        if not prompt_id:
            raise ValueError("取消任务需要指定任务 ID。")
        self.request_json(url, "/queue", {"delete": [prompt_id]}, timeout=15)

    def interrupt(self, url: str, prompt_id: str) -> None:
        # ComfyUI treats an absent or empty prompt_id as a global interrupt.
        if not prompt_id:
            raise ValueError("中止任务需要指定任务 ID。")
        self.request_json(url, "/interrupt", {"prompt_id": prompt_id}, timeout=15)

    def free_memory(self, url: str) -> None:
        self.request_json(url, "/free", {"unload_models": True, "free_memory": True}, timeout=20)

    def install_lora(self, url: str, path: Path, job: dict[str, Any]) -> str:
        """Install a verified local training result, keeping individual HTTP requests small."""
        base = self._require_url(url)
        token = worker_token(base)
        if not token:
            raise ComfyError("安装 LoRA 前请先连接启用口令的 Colab。")
        total = path.stat().st_size
        if not 0 < total <= 1024**3:
            raise ValueError("LoRA 文件大小无效或超过 1 GiB。")
        params = {k: job[k] for k in ("engine", "name", "run_id", "sha256")}
        chunk = 16 * 1024 * 1024
        with path.open("rb") as stream:
            for offset in range(0, total, chunk):
                data = stream.read(min(chunk, total - offset))
                if len(data) != min(chunk, total - offset):
                    raise ComfyError("本机 LoRA 文件已变化，请重新下载。")
                query = urllib.parse.urlencode(dict(params, total=total, offset=offset))
                req = urllib.request.Request(
                    base + "/h3/lora/install?" + query, data=data, method="POST",
                    headers={"Content-Type": "application/octet-stream"},
                )
                result = None
                for attempt in range(3):
                    try:
                        with _open_worker(base, req, 300, token) as response:
                            result = json.loads(response.read(8192))
                        break
                    except (OSError, ValueError) as exc:
                        if transfers._is_transient_error(exc) and attempt < 2:
                            time.sleep(1.0 * (attempt + 1))
                            continue
                        raise ComfyError("上传 LoRA 失败，请检查连接并重试安装。") from exc
                if not isinstance(result, dict) or result.get("ok") is not True:
                    raise ComfyError("算力端未确认收到 LoRA，请更新并重启 Colab ③。")
                if result.get("lora_name") == job["lora_name"]:
                    return job["lora_name"]
                if result.get("received") != offset + len(data):
                    raise ComfyError("LoRA 分片上传未确认，请重试安装。")
        raise ComfyError("尚未收到 LoRA 安装确认，请重新检测算力端。")

    def has_cloud_runner(self, url: str, *, token: str | None = None) -> bool:
        try:
            res = self.request_json(url, "/h3/cloud/series", timeout=10, token=token)
            return isinstance(res, dict) and bool(res.get("enabled"))
        except ComfyError as exc:
            if exc.status in (404, 405):
                return False
            return False
        except Exception:
            return False

    def start_cloud_series(self, url: str, plan: dict[str, Any]) -> dict[str, Any]:
        res = self.request_json(url, "/h3/cloud/series", plan, timeout=60)
        if not isinstance(res, dict) or not res.get("ok") or not isinstance(res.get("item"), dict):
            raise ComfyError(f"云端分段任务启动失败：{res}")
        return res["item"]

    def get_cloud_series(self, url: str, series_id: str) -> dict[str, Any]:
        res = self.request_json(url, f"/h3/cloud/series/{urllib.parse.quote(series_id)}", timeout=20)
        if not isinstance(res, dict) or not res.get("ok") or not isinstance(res.get("item"), dict):
            raise WorkerReadError("云端分段状态", "未收到有效的云端任务状态。")
        return res["item"]

    def cancel_cloud_series(self, url: str, series_id: str) -> dict[str, Any]:
        res = self.request_json(url, f"/h3/cloud/series/{urllib.parse.quote(series_id)}/cancel", {}, timeout=15)
        return res if isinstance(res, dict) else {"ok": True}

    def get_drive_output(self, url: str, prompt_id: str, *, marker: str | None = None) -> dict[str, Any] | None:
        """Query the worker's Drive output mirror. Returns None on 404 or unsupported older workers."""
        if marker and marker == prompt_id and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", marker):
            try:
                q = urllib.parse.urlencode({"marker": marker})
                res = self.request_json(url, f"/h3/drive/outputs?{q}", timeout=20)
                if isinstance(res, dict) and isinstance(res.get("item"), dict):
                    return res["item"]
            except ComfyError as exc:
                if exc.status not in (404, 405):
                    raise
            return None
        if prompt_id and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", prompt_id):
            try:
                res = self.request_json(url, f"/h3/drive/outputs/{urllib.parse.quote(prompt_id)}", timeout=20)
                if isinstance(res, dict) and isinstance(res.get("item"), dict):
                    return res["item"]
            except ComfyError as exc:
                if exc.status not in (404, 405):
                    raise
        if marker and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", marker):
            try:
                q = urllib.parse.urlencode({"marker": marker})
                res = self.request_json(url, f"/h3/drive/outputs?{q}", timeout=20)
                if isinstance(res, dict) and isinstance(res.get("item"), dict):
                    return res["item"]
            except ComfyError as exc:
                if exc.status not in (404, 405):
                    raise
        return None

    def download_drive_output(self, url: str, prompt_id: str, fileinfo: dict[str, Any], dest_path: Path,
                              *, max_bytes: int | None = None) -> Path:
        base = self._require_url(url)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        q = urllib.parse.urlencode({
            "filename": fileinfo.get("stored") or fileinfo["filename"],
            "subfolder": fileinfo.get("subfolder", ""),
        })
        endpoint = f"{base}/h3/drive/outputs/{urllib.parse.quote(prompt_id)}/file?{q}"

        def fetch(extra):
            headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **extra}
            return _open_worker(base, urllib.request.Request(endpoint, headers=headers), 600)

        try:
            transfers.download(endpoint, dest_path, fetch, max_bytes)
        except Exception as exc:
            raise ComfyError(f"从 Drive 备份下载结果失败：{exc}{transfers.retry_hint()}") from exc
        expected = fileinfo.get("sha256")
        if isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected):
            digest = hashlib.sha256()
            with dest_path.open("rb") as fh:
                while block := fh.read(4 * 1024 * 1024):
                    digest.update(block)
            if digest.hexdigest() != expected:
                dest_path.unlink(missing_ok=True)
                raise ComfyError("Drive 备份文件 SHA-256 校验失败，请重试下载。")
        return dest_path

    def diagnose_network(self, url: str, *, token: str | None = None) -> dict[str, Any]:
        """Run non-mutating DNS, TLS, proxy, and ComfyUI health checks for actionable advice."""
        base = self._require_url(url)
        parsed = urllib.parse.urlsplit(base)
        host = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        proxies = {k: os.environ[k] for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy") if os.environ.get(k)}
        checks: dict[str, Any] = {
            "host": host,
            "scheme": parsed.scheme,
            "quick_tunnel": host.endswith(".trycloudflare.com"),
            "proxy_env": sorted(proxies.keys()),
            "dns_ok": False,
            "tls_ok": parsed.scheme != "https",
            "api_ok": False,
            "advice": [],
        }
        connection_checks.checkpoint("DNS 解析")
        t0 = time.monotonic()
        try:
            socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            checks["dns_ok"] = True
            checks["dns_ms"] = int((time.monotonic() - t0) * 1000)
        except OSError as exc:
            checks["dns_error"] = str(exc)
            checks["advice"].append("DNS 无法解析该隧道域名，可能该 trycloudflare 临时隧道已过期，请在 Colab 勾选 RECONNECT_TUNNEL 重建隧道。")
            return checks

        if parsed.scheme == "https":
            connection_checks.checkpoint("HTTPS 握手")
            t1 = time.monotonic()
            try:
                ctx = ssl.create_default_context()
                with socket.create_connection((host, port), timeout=6) as raw_sock:
                    with ctx.wrap_socket(raw_sock, server_hostname=host):
                        checks["tls_ok"] = True
                        checks["tls_ms"] = int((time.monotonic() - t1) * 1000)
            except Exception as exc:
                checks["tls_error"] = str(exc)
                checks["advice"].append(
                    "HTTPS/TLS 握手失败（常见原因：trycloudflare 临时隧道已断开或 DNS 尚未下发，或代理节点提前重置 TLS 连接）。"
                    "建议在 Colab 使用默认 TUNNEL_PROVIDER=auto（含公网自检与自动切换），或配置免费 ngrok 固定域名（NGROK_DOMAIN）/ Cloudflare 固定隧道（USE_NAMED_TUNNEL）。"
                )
        try:
            stats = self.request_json(base, "/system_stats", timeout=8, token=token)
            checks["api_ok"] = isinstance(stats, dict) and bool(stats.get("devices"))
        except Exception as exc:
            checks["api_error"] = str(exc)
            if checks["quick_tunnel"]:
                checks["advice"].append("临时隧道已无法到达 ComfyUI。若原 Colab 内核还在，请勾选 RECONNECT_TUNNEL 重连隧道，原队列和成品不会丢失。")
        if checks["quick_tunnel"] and not checks["advice"]:
            checks["advice"].append("当前连接正常。如长期跑 60 秒分段任务，建议启用固定隧道（USE_NAMED_TUNNEL）并保持 Drive 成品备份开启。")
        return checks

    def download_view(self, url: str, fileinfo: dict[str, Any], dest_path: Path,
                      *, max_bytes: int | None = None) -> Path:
        if fileinfo.get("source") == "drive" and fileinfo.get("prompt_id"):
            return self.download_drive_output(url, str(fileinfo["prompt_id"]), fileinfo, dest_path, max_bytes=max_bytes)
        base = self._require_url(url)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        q = urllib.parse.urlencode(
            {
                "filename": fileinfo["filename"],
                "subfolder": fileinfo.get("subfolder", ""),
                "type": fileinfo.get("type", "output"),
            }
        )
        endpoint = base + "/view?" + q

        def fetch(extra):
            headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **extra}
            return _open_worker(base, urllib.request.Request(endpoint, headers=headers), 600)

        try:
            transfers.download(endpoint, dest_path, fetch, max_bytes)
        except Exception as exc:
            raise ComfyError(f"从 Colab 下载结果失败：{exc}{transfers.retry_hint()}") from exc
        return dest_path


def _verify_ws_handshake(head: bytes, key: str) -> None:
    """Validate the RFC 6455 opening handshake against this request's nonce."""
    status, *lines = head.split(b"\r\n")
    if status.split(maxsplit=2)[:2] != [b"HTTP/1.1", b"101"]:
        raise ConnectionError("WebSocket refused，请检查访问令牌和隧道。")
    headers: dict[bytes, list[bytes]] = {}
    for line in lines:
        name, separator, value = line.partition(b":")
        if not separator or not name or name.strip() != name:
            raise ConnectionError("WebSocket 握手响应头格式无效。")
        headers.setdefault(name.lower(), []).append(value.strip(b" \t"))

    def tokens(field: bytes) -> set[bytes]:
        return {t.strip().lower() for value in headers.get(field, []) for t in value.split(b",")}

    challenge = key.encode("ascii") + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    expected = base64.b64encode(hashlib.sha1(challenge, usedforsecurity=False).digest())
    if (b"websocket" not in tokens(b"upgrade") or b"upgrade" not in tokens(b"connection")
            or headers.get(b"sec-websocket-accept") != [expected]
            or b"sec-websocket-extensions" in headers or b"sec-websocket-protocol" in headers):
        raise ConnectionError("WebSocket 握手校验失败，请检查反向代理和算力地址。")


class WebSocketMonitor(threading.Thread):
    """Stdlib WebSocket listener for remote ComfyUI progress events (supports WSS & WS)."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.client_id = "h3studio-" + uuid.uuid4().hex[:8]
        self.state: dict[str, dict[str, Any]] = {}
        self.connected = False
        self.connected_url = ""
        self._mutex = threading.Lock()
        self._url_changed = threading.Event()
        self._job_url: str | None = None
        self._sock: socket.socket | None = None

    def start_for_job(self, url: str) -> None:
        """Keep a standalone CLI process on the same worker as the submitted job."""
        self._job_url = url
        self.start()

    def _target_url(self) -> str:
        return self._job_url or load_config().get("colab_url", "")

    def notify_url_changed(self) -> None:
        """Close active socket so monitor immediately reconnects to the new Colab URL."""
        self._url_changed.set()
        s = self._sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def run(self) -> None:
        while True:
            self._url_changed.clear()
            try:
                url = self._target_url()
                if url:
                    self._listen(url)
            except Exception:
                pass
            self.connected = False
            self.connected_url = ""
            self._url_changed.wait(3)

    def probe(self, url: str, *, token: str | None = None) -> None:
        """Perform one authenticated upgrade and close it without starting a monitor thread."""
        self._listen(normalize_url(url), probe=True, token=token)

    def _listen(self, comfy_url: str, *, probe: bool = False, token: str | None = None) -> None:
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
        with sock:
            self._sock = sock
            try:
                if not self._url_changed.is_set():
                    self._receive(sock, comfy_url, host_header, probe=probe, token=token)
            finally:
                self._sock = None

    def _receive(self, sock: socket.socket, comfy_url: str, host_header: str, *,
                 probe: bool = False, token: str | None = None) -> None:
        path = urllib.parse.urlparse(comfy_url).path.rstrip("/")
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        ws_path = f"{path}/ws?clientId={self.client_id}"
        token = worker_token(comfy_url) if token is None else checked_worker_token(comfy_url, token)
        authorization = f"Authorization: Bearer {token}\r\n" if token else ""
        ngrok_hdr = "ngrok-skip-browser-warning: 1\r\n" if _is_ngrok_url(comfy_url) else ""
        handshake = (
            f"GET {ws_path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"{authorization}"
            f"{ngrok_hdr}"
            f"User-Agent: {USER_AGENT}\r\n\r\n"
        )
        sock.sendall(handshake.encode("ascii"))

        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(1024)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed")
            head += chunk
            if len(head) > 65536:
                raise ConnectionError("WebSocket 握手响应头过长。")
        headers, buf = head.split(b"\r\n\r\n", 1)
        _verify_ws_handshake(headers, key)
        if probe:
            return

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
                    if self._target_url() != comfy_url:
                        raise ConnectionError("URL changed")
                    continue
                if not chunk:
                    raise ConnectionError("WebSocket closed")
                buf += chunk
            out, buf = buf[:n], buf[n:]
            return out

        while not self._url_changed.is_set():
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
                if node is not None and st["started"] is None:
                    st["started"] = now
                if st["node"] is not None and st["node_since"]:
                    st["nodes_seen"][st["node"]] = now - st["node_since"]
                st["node"] = node
                st["node_since"] = now
                if node is None:
                    st["done"] = True
            elif kind == "progress":
                if str(data.get("node")) in SAMPLER_NODES:
                    if st["started"] is None:
                        # A reconnect or a fast worker can hide execution_start.
                        st["started"] = now
                    total = int(data.get("max") or 0)
                    # The enhancement worker reports the frame total first. Its
                    # inner samplers also emit short per-window progress bars.
                    if data.get("node") == "enhance" and st["max"] > total:
                        return
                    st["max"] = total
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
