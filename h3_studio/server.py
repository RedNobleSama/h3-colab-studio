"""Local HTTP server for H3 Colab Studio Web Console & REST API."""
from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import re
import shutil
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import (action_logic, action_review, cast_review, checkpoints, clips, connection_checks, cut_preview, drafts, edit_drafts, edit_queue, edit_timeline, edit_usage, editing, enhance, history,
               lora_jobs, package_transfers, postprocess, presets, project_package, projects, recovery, reference_check)
from .batch import submit_images, submit_videos, submit_views
from .comfy_client import COMFY, MONITOR, ComfyError
from .tunnel_sync import SYNC
from .config import (
    DATA_DIR,
    LIBRARY_DIR,
    OUTPUTS_DIR,
    STATIC_DIR,
    STORAGE_LOCK,
    THUMBS_DIR,
    ensure_dirs,
    load_config,
    load_json,
    public_config,
    save_config,
    save_json,
)
from .jobs import (
    POLL_STATES,
    _get_job,
    add_asset_stream,
    cancel_job,
    delete_asset,
    delete_job,
    jobs_revision,
    list_assets,
    list_job_checkpoints,
    list_jobs,
    pause_job,
    recover_jobs,
    recover_jobs_on_worker,
    refresh_jobs,
    remove_character_profile,
    locate_job,
    repair_existing,
    restore_checkpoint,
    retry_job,
    review_segment,
    suggest_segment,
    run_rewrite,
    save_job_checkpoint,
    save_output_to_library,
    set_character_profile,
    set_scene,
    submit_video_job,
    wake_reconnected,
)
from .rewriter import guides_status, sync_official_guides, test_provider

RANGE_RE = re.compile(r"bytes=(\d+)-(\d*)")
_CLIENT_DISCONNECT = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
LOG = logging.getLogger(__name__)
_last_url_update = 0
_idle_jobs_tag: tuple[tuple, str] | None = None


def _save_config(patch: dict[str, Any], *, started: int | None = None) -> dict[str, Any]:
    """Don't let a slow check or upload undo a more recent successful choice."""
    global _last_url_update
    with STORAGE_LOCK:
        current = load_config()
        if started is not None and started < _last_url_update:
            return current
        updated = current if patch == {"colab_url": current["colab_url"]} else save_config(patch)
        if "colab_url" in patch:
            _last_url_update = started or time.monotonic_ns()
    if current["colab_url"] != updated["colab_url"] or patch.get("colab_token"):
        MONITOR.notify_url_changed()
    return updated


def _request_url(body: dict[str, Any]) -> str:
    if "colab_url" not in body:
        return load_config()["colab_url"]
    url = body["colab_url"]
    if not isinstance(url, str) or not url.strip():
        raise ValueError("请填写 Colab 算力地址。")
    return url


class StudioHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Headers and short JSON payloads are separate writes on a persistent
    # loopback connection. Do not wait for a delayed ACK between the two.
    disable_nagle_algorithm = True

    def handle_one_request(self) -> None:
        # One handler may serve several requests on a keep-alive connection.
        self._response_started = False
        try:
            super().handle_one_request()
        except _CLIENT_DISCONNECT:
            # The browser can go away while reading the next request, sending
            # an error response, or flushing the last bytes of a response.
            self.close_connection = True

    def send_response(self, code: int, message: str | None = None) -> None:
        if code >= 200:
            self._response_started = True
        super().send_response(code, message)

    def _request_failed(self, exc: Exception, status: int = 500) -> None:
        if self._response_started:
            # Never append a second HTTP response to a partial media or JSON body.
            self.close_connection = True
            if not isinstance(exc, _CLIENT_DISCONNECT):
                LOG.exception("发送本机响应失败")
            return
        # A reset from an upstream service still needs to reach the browser.
        self._send_error(str(exc), status=status)

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep terminal clean unless debugging
        pass

    def _send_json(self, data: Any, status: int = 200, *, tag: str | None = None) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if tag:
            self.send_header("ETag", tag)
        self.end_headers()
        self.wfile.write(raw)

    def _send_jobs(self) -> None:
        """Cache only the validator. Live progress and ETA can change without a disk write."""
        global _idle_jobs_tag
        tags = {s.strip().removeprefix("W/") for s in self.headers.get("If-None-Match", "").split(",")}
        revision = jobs_revision()
        connected = MONITOR.connected
        key = (revision, connected)
        cached = _idle_jobs_tag
        if cached and cached[0] == key and cached[1] in tags:
            tag, raw = cached[1], None
        else:
            records = list_jobs()
            payload = {"ok": True, "jobs": records, "ws_connected": connected}
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            tag = '"' + hashlib.sha256(raw).hexdigest() + '"'
            if not any(j["status"] in POLL_STATES for j in records) and revision == jobs_revision():
                _idle_jobs_tag = (key, tag)
            if tag in tags or "*" in tags:
                raw = None
        self.send_response(HTTPStatus.NOT_MODIFIED if raw is None else HTTPStatus.OK)
        self.send_header("ETag", tag)
        self.send_header("Cache-Control", "no-store")
        if raw is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if raw is not None:
            self.wfile.write(raw)

    def _send_error(self, message: str, status: int = 400) -> None:
        self._send_json({"ok": False, "error": message}, status=status)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError("请求体应为 JSON 对象。")
        return body

    def _serve_file(self, path: Path, cache: str = "no-cache") -> None:
        if not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return
        total = path.stat().st_size
        mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        range_hdr = self.headers.get("Range")

        if range_hdr:
            m = RANGE_RE.match(range_hdr.strip())
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else total - 1
                end = min(end, total - 1)
                if start <= end < total:
                    length = end - start + 1
                    self.send_response(HTTPStatus.PARTIAL_CONTENT)
                    self.send_header("Content-Type", mime)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(length))
                    self.send_header("Cache-Control", cache)
                    self.end_headers()
                    with open(path, "rb") as fh:
                        fh.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk = fh.read(min(65536, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                    return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(total))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _safe_under(self, base: Path, rel: str) -> Path | None:
        name = urllib.parse.unquote(rel).lstrip("/")
        if "/" in name or "\\" in name or ".." in name:
            return None
        target = (base / name).resolve()
        if target.parent != base.resolve():
            return None
        return target

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path == "/" or path == "/index.html":
                self._serve_file(STATIC_DIR / "index.html")
                return
            if path.startswith("/static/"):
                target = self._safe_under(STATIC_DIR, path[len("/static/"):])
                if not target:
                    self.send_error(403)
                    return
                self._serve_file(target)
                return
            if path.startswith("/media/library/"):
                target = self._safe_under(LIBRARY_DIR, path[len("/media/library/"):])
                if not target:
                    self.send_error(403)
                    return
                self._serve_file(target, cache="public, max-age=3600")
                return
            if path.startswith("/media/thumbs/"):
                target = self._safe_under(THUMBS_DIR, path[len("/media/thumbs/"):])
                if not target:
                    self.send_error(403)
                    return
                self._serve_file(target, cache="public, max-age=3600")
                return
            if path.startswith("/media/outputs/"):
                target = self._safe_under(OUTPUTS_DIR, path[len("/media/outputs/"):])
                if not target:
                    self.send_error(403)
                    return
                self._serve_file(target, cache="public, max-age=3600")
                return

            if path == "/api/colab/check/status":
                check_id = urllib.parse.parse_qs(parsed.query).get("check_id", [""])[0]
                try:
                    label = connection_checks.stage(check_id)
                except ValueError as exc:
                    self._send_error(str(exc), status=400)
                    return
                self._send_json({"ok": True, "stage": label})
                return
            if path == "/api/colab/sync":
                self._send_json({"ok": True, **SYNC.snapshot()})
                return
            if path == "/api/config":
                cfg = load_config()
                self._send_json({
                    "ok": True,
                    "config": public_config(cfg),
                    "ws_connected": MONITOR.connected,
                    "ws_url": MONITOR.connected_url,
                    "guides": guides_status(),
                })
                return
            match = re.fullmatch(r"/api/project-packages/download/([0-9a-f]{48})", path)
            if match:
                try:
                    with package_transfers.download(match.group(1)) as (stream, size):
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(size))
                        self.send_header("Content-Disposition", "attachment")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        shutil.copyfileobj(stream, self.wfile, project_package.BLOCK)
                except ValueError as exc:
                    self._request_failed(exc, status=400)
                return
            m = re.fullmatch(r"/api/presets/(cast|post)", path)
            if m:
                try:
                    self._send_json({"ok": True, "presets": presets.list_presets(m[1])})
                except ValueError as exc:
                    self._request_failed(exc, status=400)
                return
            if path == "/api/creative-drafts":
                self._send_json({"ok": True, "drafts": recovery.summaries()})
                return
            if path.startswith("/api/creative-drafts/"):
                try:
                    record = recovery.read(path.removeprefix("/api/creative-drafts/"))
                except ValueError as exc:
                    self._request_failed(exc, status=400)
                    return
                self._send_json({"ok": True, "record": record})
                return
            if path == "/api/projects":
                self._send_json({"ok": True, "projects": projects.summaries()})
                return
            if path.startswith("/api/checkpoints/"):
                checkpoints.delete(urllib.parse.unquote(path.removeprefix("/api/checkpoints/")))
                self._send_json({"ok": True})
                return
            if path.startswith("/api/projects/"):
                try:
                    project = projects.read(path.removeprefix("/api/projects/"))
                except ValueError as exc:
                    self._send_error(str(exc), status=400)
                    return
                self._send_json({"ok": True, "project": project})
                return
            if path == "/api/editing/sources":
                self._send_json({"ok": True, "sources": editing.sources()})
                return
            if path == "/api/editing/tasks":
                self._send_json({"ok": True, "tasks": edit_queue.list_tasks()})
                return
            if path == "/api/assets":
                self._send_json({"ok": True, "assets": list_assets()})
                return
            if path == "/api/checkpoints":
                self._send_json({"ok": True, "checkpoints": list_job_checkpoints()})
                return
            if path == "/api/jobs":
                self._send_jobs()
                return
            if path == "/api/jobs/page":
                try:
                    tag, page = history.page(parsed.query, self.headers.get("If-None-Match"), MONITOR.connected)
                except ValueError as exc:
                    self._request_failed(exc, status=400)
                    return
                if page is None:
                    self.send_response(HTTPStatus.NOT_MODIFIED)
                    self.send_header("ETag", tag)
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                else:
                    self._send_json(page, tag=tag)
                return

            match = re.fullmatch(r"/api/jobs/([^/]+)/(cut-preview|seams\.jpg)", path)
            if match:
                try:
                    job = _get_job(urllib.parse.unquote(match.group(1)))
                    if match.group(2) == "seams.jpg":
                        image = cut_preview.sheet(job)
                    else:
                        query = urllib.parse.parse_qs(parsed.query, strict_parsing=True, max_num_fields=3)
                        if set(query) != {"index", "file", "slot"} or not re.fullmatch(r"[0-9]{1,3}", query["index"][0]):
                            raise ValueError("请选择分段及其版本。")
                        image = cut_preview.render(job, int(query["index"][0]), query["file"][0], query["slot"][0])
                except ValueError as exc:
                    self._send_error(str(exc), status=400)
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(image)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(image)
                return

            self._send_error("未知接口", status=404)
        except Exception as exc:
            self._request_failed(exc)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            if path in ("/api/assets/upload", "/api/project-packages/inspect"):
                try:
                    lengths = self.headers.get_all("Content-Length", [])
                    if (len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0])
                            or "Transfer-Encoding" in self.headers):
                        raise ValueError("请提供明确的素材文件大小。")
                    if path.endswith("/inspect"):
                        report = package_transfers.inspect_upload(self.rfile, int(lengths[0]))
                        self._send_json({"ok": True, **report})
                        return
                    raw_name = urllib.parse.unquote(self.headers.get("X-Filename") or "upload.png")
                    item = add_asset_stream(raw_name, self.rfile, int(lengths[0]))
                except _CLIENT_DISCONNECT:
                    self.close_connection = True
                    return
                except Exception:
                    # A rejected or interrupted body must never be parsed as the next request.
                    self.close_connection = True
                    raise
                self._send_json({"ok": True, "asset": item})
                return

            try:
                body = self._read_json()
            except _CLIENT_DISCONNECT:
                self.close_connection = True
                return
            m = re.fullmatch(r"/api/presets/(cast|post)(/apply)?", path)
            if m:
                if m[2]:
                    self._send_json({"ok": True, **presets.resolve(m[1], body)})
                else:
                    self._send_json({"ok": True, "preset": presets.save(m[1], body)})
                return
            if path == "/api/creative-drafts":
                self._send_json({"ok": True, "record": recovery.save(body)})
                return
            if path == "/api/project-packages/plan":
                self._send_json({"ok": True, **project_package.plan(body)})
                return
            if path == "/api/project-packages/export":
                self._send_json({"ok": True, **package_transfers.prepare_download(body)})
                return
            if path == "/api/project-packages/import":
                self._send_json({"ok": True, "project": package_transfers.restore(body)})
                return
            if path == "/api/editing/prepare":
                self._send_json({"ok": True, "clip": editing.prepare(body)})
                return
            if path == "/api/editing/storyboard":
                self._send_json({"ok": True, **edit_timeline.storyboard(body)})
                return
            if path == "/api/editing/scan":
                self._send_json({"ok": True, "seams": edit_timeline.scan(body)})
                return
            if path == "/api/editing/usage":
                self._send_json({"ok": True, **edit_usage.inspect(body)})
                return
            if path == "/api/editing/draft/history":
                self._send_json({"ok": True, **edit_drafts.history(body)})
                return
            if path == "/api/editing/draft/label":
                self._send_json({"ok": True, **edit_drafts.label(body)})
                return
            if path == "/api/editing/draft/restore":
                self._send_json({"ok": True, **edit_drafts.restore(body)})
                return
            if path == "/api/editing/draft/read":
                if set(body) != {"project_id"}:
                    raise ValueError("请选择草稿所属的项目。")
                self._send_json({"ok": True, **edit_drafts.read(body["project_id"])})
                return
            if path == "/api/editing/draft/save":
                self._send_json({"ok": True, **edit_drafts.save(body)})
                return
            if path == "/api/jobs/details":
                self._send_json(history.details(body))
                return
            if path == "/api/editing/tasks":
                self._send_json({"ok": True, "task": edit_queue.submit(body)})
                return
            m = re.fullmatch(r"/api/editing/tasks/([A-Za-z0-9_-]+)/(cancel|retry)", path)
            if m:
                action = edit_queue.cancel if m[2] == "cancel" else edit_queue.retry
                self._send_json({"ok": True, "task": action(m[1])})
                return
            if path == "/api/editing/export":
                self._send_json({"ok": True, "job": editing.export_video(body)})
                return
            if path == "/api/dialogue/extract":
                self._send_json({"ok": True, **drafts.extract_dialogue(body)})
                return
            if path == "/api/action-portraits":
                self._send_json({"ok": True, **cast_review.preview(body)})
                return
            if path == "/api/references/check":
                self._send_json({"ok": True, **reference_check.inspect(body)})
                return
            m = re.fullmatch(r"/api/assets/([^/]+)/trim", path)
            if m:
                asset = clips.trim(urllib.parse.unquote(m.group(1)), body)
                self._send_json({"ok": True, "asset": asset})
                return
            if path == "/api/training/check":
                self._send_json({"ok": True, **lora_jobs.check(body)})
                return
            if path == "/api/training/views":
                self._send_json({"ok": True, **submit_views(body)})
                return
            if path == "/api/training/start":
                self._send_json({"ok": True, "job": lora_jobs.submit(body)})
                return
            if path == "/api/training/install":
                self._send_json({"ok": True, "lora_name": lora_jobs.install(body)})
                return
            if path == "/api/projects":
                self._send_json({"ok": True, "project": projects.save(body)})
                return

            m = re.fullmatch(r"/api/assets/([^/]+)/scene", path)
            if m:
                asset = set_scene(urllib.parse.unquote(m.group(1)), body.get("name"))
                self._send_json({"ok": True, "asset": asset})
                return
            m = re.fullmatch(r"/api/assets/([^/]+)/character", path)
            if m:
                asset = set_character_profile(
                    urllib.parse.unquote(m.group(1)), body.get("name", ""), body.get("description", ""),
                    views=body.get("views"), voice_id=body.get("voice_id")
                )
                self._send_json({"ok": True, "asset": asset})
                return

            if path == "/api/config":
                cfg = _save_config(body)
                if "auto_tunnel_sync" in body:
                    SYNC.wake.set()
                self._send_json({"ok": True, "config": public_config(cfg)})
                return

            if path == "/api/colab/check/cancel":
                cancelled = connection_checks.cancel(body.get("check_id"))
                self._send_json({"ok": True, "cancelled": cancelled})
                return

            if path in ("/api/colab/check", "/api/colab/diagnose"):
                started = time.monotonic_ns()
                url = _request_url(body)
                token = body.get("colab_token", "")
                if not isinstance(token, str):
                    raise ValueError("Colab 访问令牌应为文本。")
                token = token.strip()
                options = {"token": "" if token == "__CLEAR__" else token} if token else {}
                check_id = body.get("check_id")
                if path == "/api/colab/diagnose":
                    report = connection_checks.run(check_id, "DNS 解析", COMFY.diagnose_network, url, **options)
                    self._send_json({"ok": True, "report": report})
                    return
                info = connection_checks.run(check_id, "设备检测", COMFY.check_connection, url, **options)
                if body.get("save") and info.get("ok"):
                    patch = {"colab_url": info["url"]}
                    if token:
                        patch["colab_token"] = token
                    with STORAGE_LOCK:
                        saved = _save_config(patch, started=started)
                        if started != _last_url_update:
                            if check_id:
                                raise connection_checks.CheckError("连接设置已更新，已忽略较早的检测结果。", 409)
                            info = dict(info, stale=True)
                        elif saved["colab_url"] == info["url"]:
                            SYNC.reset()
                    if info.get("queue") and not info.get("stale") and saved.get("colab_url") == info["url"]:
                        wake_reconnected(info["url"])
                self._send_json(info)
                return

            if path == "/api/colab/free":
                COMFY.free_memory(_request_url(body))
                self._send_json({"ok": True})
                return

            if path == "/api/rewriter/test":
                cfg = load_config()
                vision = body.get("vision", False)
                if type(vision) is not bool or (vision and body.get("consent") is not True):
                    raise ValueError("请先确认发送本地生成的测试色条。")
                res = test_provider(cfg, str(body.get("provider") or ""), body.get("conf"), vision=vision)
                self._send_json(res)
                return

            if path == "/api/guides/sync":
                res = sync_official_guides(force=bool(body.get("force", True)))
                self._send_json({"ok": True, "result": res, "guides": guides_status()})
                return

            if path == "/api/post/audio-check":
                if set(body) != {"job_id"} or not isinstance(body["job_id"], str) or not body["job_id"].strip():
                    raise ValueError("请选择一个已完成的视频任务来检查原声。")
                self._send_json({"ok": True, "report": postprocess.analyze_audio(body["job_id"])})
                return
            if path == "/api/action-logic":
                self._send_json({"ok": True, **action_logic.preview(body)})
                return

            if path == "/api/prompt-draft":
                self._send_json({"ok": True, **drafts.generate(body)})
                return

            if path == "/api/rewrite":
                res = run_rewrite(body)
                self._send_json({"ok": True, **res})
                return

            if path in ("/api/generate/video", "/api/generate/image", "/api/generate/videos", "/api/enhance"):
                started = time.monotonic_ns()
                if path == "/api/enhance":
                    result = {"job": enhance.submit(body)}
                elif path.endswith("/videos"):
                    result = submit_videos(body)
                elif path.endswith("/video"):
                    result = {"job": submit_video_job(body)}
                else:
                    result = submit_images(body)
                if "colab_url" in body:
                    # This job is already queued. A failure to save the default
                    # must not invite a duplicate submission.
                    try:
                        _save_config({"colab_url": result["job"]["colab_url"]}, started=started)
                    except OSError:
                        LOG.exception("任务已提交，保存默认 Colab 地址失败")
                self._send_json({"ok": True, **result})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/(action-frames|action-check)", path)
            if m:
                handler = action_review.preview if m.group(2) == "action-frames" else action_review.check
                self._send_json({"ok": True, **handler(urllib.parse.unquote(m.group(1)), body)})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/action-repair", path)
            if m:
                job = repair_existing(urllib.parse.unquote(m.group(1)), body)
                self._send_json({"ok": True, "job": job})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/suggest-next", path)
            if m:
                self._send_json({"ok": True, **suggest_segment(urllib.parse.unquote(m.group(1)), body)})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/review", path)
            if m:
                job = review_segment(urllib.parse.unquote(m.group(1)), body)
                self._send_json({"ok": True, "job": job})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/post/(prepare|draft|waveform|preview|queue|export)", path)
            if m:
                job_id = urllib.parse.unquote(m.group(1))
                if m.group(2) == "prepare":
                    self._send_json({"ok": True, **postprocess.prepare(job_id, body)})
                elif m.group(2) == "draft":
                    self._send_json({"ok": True, **postprocess.update_draft(job_id, body)})
                elif m.group(2) == "waveform":
                    self._send_json({"ok": True, **postprocess.waveform(job_id, body)})
                elif m.group(2) == "preview":
                    wav, stamp = postprocess.preview_mix(job_id, body)
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav)))
                    self.send_header("X-H3-Mix-Stamp", stamp)
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(wav)
                elif m.group(2) == "queue":
                    self._send_json({"ok": True, "task": edit_queue.submit_post(job_id, body)})
                else:
                    self._send_json({"ok": True, "job": postprocess.export_video(job_id, body)})
                return

            if path == "/api/jobs/recover-all":
                url = _request_url(body) if "colab_url" in body else load_config().get("colab_url", "")
                mode = str(body.get("mode", "locate"))
                result = recover_jobs_on_worker(url, mode=mode)
                self._send_json({"ok": True, **result})
                return

            m = re.fullmatch(r"/api/checkpoints/([^/]+)/restore", path)
            if m:
                job = restore_checkpoint(urllib.parse.unquote(m.group(1)))
                self._send_json({"ok": True, "job": job})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/checkpoint", path)
            if m:
                cp = save_job_checkpoint(urllib.parse.unquote(m.group(1)), note=str(body.get("note") or ""))
                self._send_json({"ok": True, "checkpoint": cp})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/pause", path)
            if m:
                job = pause_job(urllib.parse.unquote(m.group(1)), note=str(body.get("note") or ""))
                self._send_json({"ok": True, "job": job})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/cancel", path)
            if m:
                cancel_job(urllib.parse.unquote(m.group(1)))
                self._send_json({"ok": True})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/locate", path)
            if m:
                url = _request_url(body) if "colab_url" in body else None
                job = locate_job(urllib.parse.unquote(m.group(1)), colab_url=url)
                self._send_json({"ok": True, "job": job})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/retry", path)
            if m:
                job_id = urllib.parse.unquote(m.group(1))
                if "colab_url" in body:
                    retry_job(job_id, colab_url=_request_url(body))
                else:
                    retry_job(job_id)
                self._send_json({"ok": True})
                return

            m = re.fullmatch(r"/api/jobs/([^/]+)/to-library", path)
            if m:
                if not isinstance(body.get("character", False), bool):
                    raise ValueError("character 必须为布尔值。")
                asset = save_output_to_library(urllib.parse.unquote(m.group(1)), character=body.get("character", False))
                self._send_json({"ok": True, "asset": asset})
                return

            self._send_error("未知接口", status=404)
        except ValueError as exc:
            self._request_failed(exc, status=400)
        except connection_checks.CheckError as exc:
            self._request_failed(exc, status=exc.status)
        except ComfyError as exc:
            self._request_failed(exc, status=502)
        except Exception as exc:
            self._request_failed(exc)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            match = re.fullmatch(r"/api/project-packages/([0-9a-f]{48})", path)
            if match:
                package_transfers.discard(match.group(1))
                self._send_json({"ok": True})
                return
            m = re.fullmatch(r"/api/presets/(cast|post)/([0-9a-f]{32})", path)
            if m:
                revision = urllib.parse.parse_qs(parsed.query).get("revision", ["0"])[0]
                presets.delete(m[1], m[2], int(revision))
                self._send_json({"ok": True})
                return
            if path.startswith("/api/creative-drafts/"):
                revision = urllib.parse.parse_qs(parsed.query).get("revision", ["0"])[0]
                recovery.discard(path.removeprefix("/api/creative-drafts/"), int(revision))
                self._send_json({"ok": True})
                return
            if path.startswith("/api/checkpoints/"):
                checkpoints.delete(urllib.parse.unquote(path.removeprefix("/api/checkpoints/")))
                self._send_json({"ok": True})
                return
            if path.startswith("/api/projects/"):
                revision = urllib.parse.parse_qs(parsed.query).get("revision", ["0"])[0]
                projects.remove(path.removeprefix("/api/projects/"), int(revision))
                self._send_json({"ok": True})
                return
            m = re.fullmatch(r"/api/assets/([^/]+)/character", path)
            if m:
                asset = remove_character_profile(urllib.parse.unquote(m.group(1)))
                self._send_json({"ok": True, "asset": asset})
                return
            m = re.fullmatch(r"/api/assets/([^/]+)", path)
            if m:
                delete_asset(urllib.parse.unquote(m.group(1)))
                self._send_json({"ok": True})
                return
            m = re.fullmatch(r"/api/jobs/([^/]+)", path)
            if m:
                forget = urllib.parse.parse_qs(parsed.query).get("forget") == ["1"]
                delete_job(urllib.parse.unquote(m.group(1)), forget=forget)
                self._send_json({"ok": True})
                return
            self._send_error("未知接口", status=404)
        except ValueError as exc:
            self._request_failed(exc, status=400)
        except Exception as exc:
            self._request_failed(exc)


def _background_poller(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            refresh_jobs(background=True)
        except Exception:
            LOG.exception("后台同步任务失败")
        stop_event.wait(4.0)


def _listen_host(host: str | None, settings: Path) -> str:
    invalid = "工作台监听地址无效，使用 --host 127.0.0.1 --save-host 可恢复本机访问。"
    if host is None:
        try:
            saved = load_json(settings, {})
        except ValueError as exc:
            raise ValueError(invalid) from exc
        host = saved.get("host", "127.0.0.1") if isinstance(saved, dict) else None
    if not isinstance(host, str) or not host.strip() or not host.isprintable():
        raise ValueError(invalid)
    return host.strip()


def run_server(host: str | None = None, port: int = 8190, *, save_host: bool = False) -> None:
    ensure_dirs()
    # Listening is a local operator choice, separate from the writable Web config.
    settings = DATA_DIR / "serve.json"
    host = _listen_host(host, settings)
    with ThreadingHTTPServer((host, port), StudioHandler) as httpd:
        if save_host:
            save_json(settings, {"host": host})
            print(f"已保存工作台监听地址 {host}", flush=True)
        recover_jobs()
        edit_queue.start()
        if not MONITOR.is_alive():
            MONITOR.start()
        stop_event = threading.Event()
        poller = threading.Thread(target=_background_poller, args=(stop_event,), daemon=True)
        poller.start()
        sync = threading.Thread(target=SYNC.run, args=(stop_event, _save_config), name="h3-tunnel-sync", daemon=True)
        sync.start()
        address, port = httpd.server_address
        local = "127.0.0.1" if address == "0.0.0.0" else host
        print(f"H3 Colab Studio Web Console running at http://{local}:{port}", flush=True)
        if address == "0.0.0.0":
            print(f"正在监听 0.0.0.0:{port}，其他设备请用本机局域网 IPv4 地址和端口 {port} 访问。", flush=True)
        if not address.startswith("127."):
            print("工作台无需登录。能连接的设备可以查看素材、修改设置和提交任务，请仅在可信网络中使用。", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down H3 Colab Studio...")
        finally:
            stop_event.set()
            SYNC.wake.set()
            sync.join(timeout=2)
            edit_queue.shutdown()
            poller.join(timeout=2)
