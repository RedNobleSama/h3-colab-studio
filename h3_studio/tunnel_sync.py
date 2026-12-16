"""Pair a local Studio with one protected, temporary Colab worker."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

from . import config, jobs
from .comfy_client import COMFY, _NoRedirect, _is_ngrok_url


def _temporary(url):
    return isinstance(url, str) and bool(re.fullmatch(
        r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\."
        r"(?:trycloudflare\.com|(?:app\.)?lhr\.life|ngrok(?:-free)?\.(?:app|dev|io))", url))


def _discover(url, token):
    """No bearer or redirects. A reply must sign this challenge and include this origin."""
    if not _temporary(url) or len(token) < 16:
        raise ValueError("Unpaired endpoint")
    key = hashlib.sha256(token.encode()).digest()
    nonce = secrets.token_hex(16)
    def sign(message):
        return hmac.new(key, message.encode(), "sha256").hexdigest()
    headers = {"X-H3-Nonce": nonce, "X-H3-Proof": sign("h3-request:" + nonce), "Cache-Control": "no-store"}
    if _is_ngrok_url(url):
        headers["ngrok-skip-browser-warning"] = "1"
    req = urllib.request.Request(url + "/h3/tunnel", headers=headers)
    with urllib.request.build_opener(_NoRedirect()).open(req, timeout=6) as response:
        envelope = json.loads(response.read(4096))
    raw = envelope["route"]
    if not hmac.compare_digest(sign(f"h3-response:{nonce}:{raw}"), envelope["proof"]):
        raise ValueError("Unverified route")
    session, primary, backup = json.loads(raw)
    if (not re.fullmatch("[0-9a-f]{32}", session) or not _temporary(primary)
            or (backup != "" and not _temporary(backup)) or url not in (primary, backup)):
        raise ValueError("Invalid route")
    return {"session": session, "primary": primary, "backup": backup}


def _drive_candidates(session):
    # An optional locally synced file is only a hint. Never send credentials
    # to an address from this file until a fresh challenge succeeds.
    name = os.getenv("H3_TUNNEL_FILE")
    if name:
        try:
            with Path(name).expanduser().open("rb") as stream:
                hint = json.loads(stream.read(4096))
            if hint["session"] == session:
                return [v for v in (hint["url"], hint.get("backup")) if _temporary(v)]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return []


def _pair_path():
    return config.DATA_DIR / "tunnel-sync.json"


class TunnelSync:
    def __init__(self):
        self.wake = threading.Event()
        self.status = {}
        self.failures = 0
        self.current = ""

    def reset(self):
        # Explicit manual pairing overrides a previous session, even at the same origin.
        with config.STORAGE_LOCK:
            _pair_path().unlink(missing_ok=True)
            self.status = {}
            self.failures = 0
            self.wake.set()

    def snapshot(self):
        with config.STORAGE_LOCK:
            cfg = config.load_config()
            url = cfg["colab_url"]
            enabled = cfg["auto_tunnel_sync"]
            state = self.status if self.status.get("url") == url else {}
            return {"enabled": enabled, "url": url, "state": state.get("state", "waiting") if enabled else "off",
                    "previous": state.get("previous", []), "changed_at": state.get("changed_at", 0)}

    def _lookup(self, url, token, pair):
        try:
            route = _discover(url, token)
        except urllib.error.HTTPError as exc:
            exc.close()
            if not pair and exc.code in (401, 403, 404):
                return "unsupported", None
        except Exception:
            pass
        else:
            if pair and pair["session"] != route["session"]:
                return "different", None
            self.failures = 0
            return url, route
        self.failures += 1
        if not pair or self.failures < 2:
            return "retrying", None

        # Only use addresses from the last authenticated pair or a local Drive hint.
        # A backup already promoted by Colab may announce a newer primary.
        candidates = [pair["backup"], pair["primary"], *_drive_candidates(pair["session"])]
        verified = {}
        tried = {url}
        while candidates:
            candidate = candidates.pop(0)
            if not candidate or candidate in tried:
                continue
            try:
                route = verified.pop(candidate, None) or _discover(candidate, token)
                if pair["session"] != route["session"]:
                    continue
                # A manual rebuild can keep the same standby. Try its newly
                # advertised primary first, falling back to this verified path.
                primary = route["primary"]
                if primary != candidate and primary not in tried:
                    verified[candidate] = route
                    candidates[:0] = [primary, candidate]
                    continue
                if config.worker_token(candidate) not in ("", token):
                    continue
                queue = COMFY.request_json(candidate, "/queue", timeout=8, token=token)
                if not all(isinstance(queue.get(k), list) for k in ("queue_running", "queue_pending")):
                    continue
            except Exception:
                continue
            finally:
                if candidate not in verified:
                    tried.add(candidate)
            return candidate, route
        return "retrying", None

    def tick(self, save):
        with config.STORAGE_LOCK:
            started = time.monotonic_ns()
            cfg = config.load_config()
            url = cfg["colab_url"]
            if self.current != url:
                self.current, self.failures = url, 0
            if not cfg["auto_tunnel_sync"]:
                return
            if not _temporary(url):
                self.status = {"url": url, "state": "fixed" if cfg["has_colab_token"] else "manual"}
                return
            if not cfg["has_colab_token"]:
                self.status = {"url": url, "state": "manual"}
                return
            token = config.worker_token(url)
            pair = config.load_json(_pair_path(), {})
            if pair.get("url") != url:
                pair = {}
        target, route = self._lookup(url, token, pair)
        with config.STORAGE_LOCK:
            latest = config.load_config()
            if (not latest["auto_tunnel_sync"] or latest["colab_url"] != url
                    or config.worker_token(url) != token or self.wake.is_set()):
                return
            if not route:
                self.status = {**pair, "url": url, "state": target}
                return
            previous = pair.get("previous", [])
            changed = pair.get("changed_at", 0)
            if target != url:
                saved = save({"colab_url": target, "colab_token": token}, started=started)
                if saved["colab_url"] != target:
                    return
                previous = [url] + [old for old in previous if old != target][:15]
                changed = time.time()
                self.failures = 0
            record = dict(route, url=target, previous=previous, changed_at=changed)
            if pair != record:
                config.save_json(_pair_path(), record)
            self.status = dict(record, state="ready" if route["backup"] else "paired")
            if previous:
                jobs.follow_worker(previous, target)

    def run(self, stop, save):
        while not stop.is_set():
            self.wake.clear()
            try:
                self.tick(save)
            except Exception:
                logging.getLogger(__name__).warning("同步 Colab 地址失败，将自动重试。")
            self.wake.wait(10 if self.status.get("state") != "unsupported" else 90)


SYNC = TunnelSync()
