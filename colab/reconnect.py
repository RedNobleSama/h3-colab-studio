"""Safe reuse of the worker running in the current Colab kernel."""


def _alive(proc):
    try:
        return proc is not None and proc.poll() is None
    except Exception:
        raise RuntimeError("无法确认原进程状态，未重启。请检查 Colab 日志后重试。") from None


def _stop(proc):
    if _alive(proc):
        proc.terminate()
        proc.wait(timeout=30)


def _local_json(scope, path, *, anonymous=False):
    import json
    import urllib.request

    class LocalOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    # Only the original loopback endpoint can receive the old credentials.
    url = "http://127.0.0.1:8188" + path
    request = url if anonymous else scope["local_request"](path)
    address = request if isinstance(request, str) else request.full_url
    if address != url:
        raise ValueError("算力端地址不是原本的本机服务。")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), LocalOnly())
    with opener.open(request, timeout=5) as response:
        return json.load(response)


def _require_idle(scope, reason):
    try:
        queue = _local_json(scope, "/queue")
        running, pending = queue["queue_running"], queue["queue_pending"]
        if not isinstance(running, list) or not isinstance(pending, list):
            raise ValueError
    except Exception:
        raise RuntimeError(
            f"{reason}，无法确认原队列空闲，未重启。请检查原服务日志和访问口令，确认队列状态后重试。"
        ) from None
    if running or pending:
        raise RuntimeError(
            f"{reason}，原队列仍有 {len(running)} 个运行中、{len(pending)} 个排队任务，未重启。"
            "请等待任务结束并下载成品后再运行。若只需换地址，请恢复原配置并勾选 RECONNECT_TUNNEL。"
        )


def _tunnel_url(url):
    import re
    return isinstance(url, str) and bool(re.fullmatch(
        r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com/?", url
    ))


def _named_tunnel_url(url):
    import re
    import urllib.parse
    if not isinstance(url, str):
        return ""
    cleaned = url.strip().rstrip("/")
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return ""
    parsed = urllib.parse.urlsplit(cleaned)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or not host or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", host, re.I)
            or "." not in host):
        return ""
    return cleaned


def _valid_active_url(scope):
    url = scope.get("tunnel_url")
    if scope.get("USE_NAMED_TUNNEL"):
        expected = _named_tunnel_url(scope.get("NAMED_TUNNEL_URL", ""))
        return bool(expected and url and url.rstrip("/") == expected)
    return _tunnel_url(url)


def _publish_tunnel_state(scope):
    """Write only the non-secret tunnel URL & timestamp to local disk and Google Drive."""
    import json
    import time
    from pathlib import Path

    url = (scope.get("tunnel_url") or "").rstrip("/")
    if not url:
        return
    record = {
        "version": 1,
        "url": url,
        "named": bool(scope.get("USE_NAMED_TUNNEL")),
        "token_protected": bool(scope.get("ENABLE_TOKEN", True)),
        "updated_at": round(time.time(), 1),
    }
    payload = json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    targets = [Path("/content/h3-tunnel-state.json")]
    drive_root = scope.get("_H3_DRIVE_ROOT")
    if drive_root:
        try:
            root = Path(drive_root)
            if root.is_dir() and not root.is_symlink():
                targets.append(root / "tunnel.json")
        except OSError:
            pass
    for dest in targets:
        try:
            if dest.is_symlink() or not dest.parent.is_dir():
                continue
            part = dest.with_name(f".{dest.name}.tmp")
            part.write_text(payload, encoding="utf-8")
            part.replace(dest)
        except OSError:
            pass


def _tunnel_lock(scope):
    import threading
    lock = scope.get("_h3_tunnel_lock")
    if lock is None:
        lock = threading.RLock()
        scope["_h3_tunnel_lock"] = lock
    return lock


def _download_cloudflared(binary):
    import subprocess
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(dir=binary.parent) as folder:
        part = Path(folder) / "cloudflared"
        subprocess.run(
            ["wget", "-q", "-O", str(part),
             "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"],
            check=True,
        )
        part.chmod(0o755)
        part.replace(binary)


def _summarize_tunnel_failure(text, exit_code=None, *, redact_secret=""):
    import re
    cleaned = text or ""
    if redact_secret:
        cleaned = cleaned.replace(redact_secret, "[REDACTED]")
    # Never echo untrusted URLs from cloudflared output.
    sanitized = re.sub(r"https?://\S+", "[URL]", cleaned)
    lower = cleaned.lower()
    hints = []
    if "429" in lower or "too many requests" in lower or "rate limit" in lower:
        hints.append("Cloudflare 临时隧道限流 (429 Too Many Requests)，请等待 1–2 分钟后勾选 RECONNECT_TUNNEL 重试，或改用固定隧道 (USE_NAMED_TUNNEL)")
    elif "failed to request quick tunnel" in lower or any(code in lower for code in (" 500 ", " 502 ", " 503 ", " 504 ", "status code: 5")):
        hints.append("Cloudflare TryCloudflare 接口暂时不可用，请稍后勾选 RECONNECT_TUNNEL 重试，或改用固定隧道")
    elif "quic" in lower or "context deadline exceeded" in lower or "i/o timeout" in lower:
        hints.append("连接 Cloudflare 边缘节点超时（已尝试 HTTP/2 与默认协议），请稍后重试")
    elif "unauthorized" in lower or "invalid tunnel" in lower or "credentials" in lower:
        hints.append("固定隧道令牌校验失败，请检查 CLOUDFLARE_TUNNEL_TOKEN")
    elif "permission denied" in lower or "exec format error" in lower or "no such file" in lower:
        hints.append("cloudflared 程序不可执行或已损坏")
    elif "no such host" in lower or "lookup " in lower:
        hints.append("DNS 解析失败，请检查 Colab 网络连接")

    tail_lines = [line.strip() for line in sanitized.splitlines() if line.strip()][-6:]
    parts = []
    if hints:
        parts.append("可能原因：" + "；".join(hints))
    if exit_code is not None:
        parts.append(f"进程退出码：{exit_code}")
    if tail_lines:
        parts.append("日志摘要：\n" + "\n".join("  " + ln[:220] for ln in tail_lines))
    return "\n".join(parts)


def start_tunnel_watchdog(scope):
    """Auto-heal cloudflared if the tunnel process exits while ComfyUI is still alive."""
    import threading

    existing = scope.get("_h3_tunnel_watchdog")
    if existing is not None and existing.is_alive():
        return
    stop_event = threading.Event()
    scope["_h3_tunnel_watchdog_stop"] = stop_event

    def _watch():
        backoff = 5
        while not stop_event.wait(15):
            lock = _tunnel_lock(scope)
            if not lock.acquire(blocking=False):
                continue
            try:
                if not _alive(scope.get("comfy_proc")):
                    return
                if _alive(scope.get("tunnel_proc")) and _valid_active_url(scope):
                    backoff = 5
                    continue
                print("⚠️ [隧道守护] 检测到 Cloudflare 隧道进程已退出，正在自动重建（保留 ComfyUI 与队列）…", flush=True)
                _restore_tunnel(scope)
                print(f"✅ [隧道守护] 已恢复新地址：{scope.get('tunnel_url', '').rstrip('/')}", flush=True)
                backoff = 5
            except Exception as exc:
                print(f"⚠️ [隧道守护] 自动重建失败：{exc}，{backoff} 秒后重试…", flush=True)
                if stop_event.wait(backoff):
                    return
                backoff = min(60, backoff * 2)
            finally:
                lock.release()

    t = threading.Thread(target=_watch, name="h3-tunnel-watchdog", daemon=True)
    scope["_h3_tunnel_watchdog"] = t
    t.start()


def start_tunnel(scope):
    """Bring up the replacement before retiring the old tunnel. Never restart ComfyUI here."""
    import errno
    import os
    import re
    import subprocess
    import tempfile
    import time
    from pathlib import Path

    with _tunnel_lock(scope):
        binary = Path(scope.get("_H3_TUNNEL_BIN", "/content/cloudflared"))
        if not binary.exists():
            _download_cloudflared(binary)

        use_named = bool(scope.get("USE_NAMED_TUNNEL"))
        named_url = ""
        named_token = ""
        if use_named:
            named_url = _named_tunnel_url(scope.get("NAMED_TUNNEL_URL", ""))
            if not named_url:
                raise ValueError("启用固定隧道时，请填写有效的 https:// 固定域名（例如 https://h3.example.com）。")
            from google.colab import userdata
            try:
                named_token = (userdata.get("CLOUDFLARE_TUNNEL_TOKEN") or "").strip()
            except Exception:
                raise RuntimeError("无法读取 Colab 密钥 CLOUDFLARE_TUNNEL_TOKEN，请检查密钥和笔记本访问权限。") from None
            if not 20 <= len(named_token) <= 4096 or any(not 33 <= ord(c) <= 126 for c in named_token):
                raise ValueError("CLOUDFLARE_TUNNEL_TOKEN 格式无效，请在 Cloudflare Zero Trust 复制完整隧道令牌。")

        # Each process must write to its own log, or stale lines can identify the old tunnel.
        previous = scope.get("tunnel_proc")
        base_env = {
            k: v for k, v in os.environ.items()
            if k not in ("HF_TOKEN", "H3_COLAB_TOKEN", "H3_AUTH_SHA256", "CLOUDFLARE_TUNNEL_TOKEN", "TUNNEL_TOKEN")
        }
        if use_named:
            proc_env = dict(base_env, TUNNEL_TOKEN=named_token)
            attempts = [
                ([str(binary), "tunnel", "--no-autoupdate", "run"], 45, "默认协议"),
                ([str(binary), "tunnel", "--no-autoupdate", "--protocol", "http2", "run"], 45, "HTTP/2"),
            ]
        else:
            proc_env = base_env
            attempts = [
                ([str(binary), "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", "http://127.0.0.1:8188"], 30, "HTTP/2"),
                ([str(binary), "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", "http://127.0.0.1:8188"], 30, "HTTP/2 重试"),
                ([str(binary), "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8188"], 30, "默认协议"),
            ]

        candidate = None
        logfile = None
        repaired_binary = False
        attempt_logs = []
        last_text = ""
        last_rc = None
        try:
            for idx, (cmd, wait_secs, label) in enumerate(attempts, 1):
                with tempfile.NamedTemporaryFile(mode="w", dir="/content", delete=False, prefix="h3-tunnel-") as log:
                    logfile = Path(log.name)
                try:
                    with logfile.open("a") as out:
                        candidate = subprocess.Popen(
                            cmd,
                            env=proc_env,
                            stdout=out, stderr=subprocess.STDOUT,
                        )
                except OSError as exc:
                    if repaired_binary:
                        raise
                    repaired_binary = True
                    if exc.errno == errno.EACCES and binary.exists():
                        try:
                            binary.chmod(0o755)
                            with logfile.open("a") as out:
                                candidate = subprocess.Popen(
                                    cmd,
                                    env=proc_env,
                                    stdout=out, stderr=subprocess.STDOUT,
                                )
                        except OSError:
                            _download_cloudflared(binary)
                            with logfile.open("a") as out:
                                candidate = subprocess.Popen(
                                    cmd,
                                    env=proc_env,
                                    stdout=out, stderr=subprocess.STDOUT,
                                )
                    else:
                        _download_cloudflared(binary)
                        with logfile.open("a") as out:
                            candidate = subprocess.Popen(
                                cmd,
                                env=proc_env,
                                stdout=out, stderr=subprocess.STDOUT,
                            )

                for _ in range(wait_secs):
                    time.sleep(1)
                    if not _alive(candidate):
                        break
                    text = logfile.read_text(encoding="utf-8", errors="ignore")
                    if use_named:
                        ready = bool(re.search(r"Registered tunnel connection|Connected to ", text, re.I))
                        matched_url = named_url if ready else ""
                    else:
                        match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com(?=[\s/|]|$)", text)
                        matched_url = match.group() if match and _tunnel_url(match.group()) else ""
                    if matched_url:
                        logfile.replace("/content/cloudflared.log")
                        scope.update(tunnel_proc=candidate, tunnel_url=matched_url)
                        _publish_tunnel_state(scope)
                        start_tunnel_watchdog(scope)
                        candidate = None  # The new address is ready even if retiring the old tunnel times out.
                        try:
                            _stop(previous)
                        except Exception:
                            print("⚠️ 旧隧道未确认关闭，旧地址可能仍可访问，请勿分享。")
                        return

                last_text = logfile.read_text(encoding="utf-8", errors="ignore")
                last_rc = candidate.poll() if candidate is not None else None
                attempt_logs.append(f"=== Attempt {idx}/{len(attempts)} ({label}, rc={last_rc}) ===\n{last_text.strip()}\n")
                _stop(candidate)
                candidate = None
                if idx < len(attempts):
                    logfile.unlink(missing_ok=True)
                    logfile = None
                    low = last_text.lower()
                    delay = 10 * idx if ("429" in low or "too many requests" in low or "rate limit" in low) else 4 * idx
                    print(f"⚠️ Cloudflare 隧道第 {idx}/{len(attempts)} 次尝试未成功（{label}），{delay} 秒后切换重试…", flush=True)
                    time.sleep(delay)

            combined = "\n".join(attempt_logs)
            if named_token:
                combined = combined.replace(named_token, "[REDACTED]")
            if logfile is not None:
                logfile.write_text(combined, encoding="utf-8")
                logfile.replace("/content/cloudflared-failed.log")
            summary = _summarize_tunnel_failure(last_text, last_rc, redact_secret=named_token)
            suffix = f"\n{summary}" if summary else ""
            if use_named:
                raise RuntimeError(
                    "未能建立 Cloudflare 固定隧道连接。请检查 CLOUDFLARE_TUNNEL_TOKEN 与 /content/cloudflared-failed.log。" + suffix
                )
            raise RuntimeError(
                "未能获取新的 Cloudflare 地址。已保留原后端，请检查 /content/cloudflared-failed.log 后重试。" + suffix
            )
        except BaseException:
            _stop(candidate)
            raise
        finally:
            if logfile is not None:
                logfile.unlink(missing_ok=True)


def _restore_tunnel(scope):
    import urllib.error

    # A working authenticated request alone is insufficient: an unprotected
    # or partially started ComfyUI may also respond to it.
    if scope.get("ENABLE_TOKEN", True):
        denied = False
        try:
            _local_json(scope, "/system_stats", anonymous=True)
        except urllib.error.HTTPError as exc:
            denied = exc.code == 401
            exc.close()
        except Exception:
            pass
        if not denied:
            raise RuntimeError("无法验证原服务的访问保护，未创建新隧道。请检查节点日志。")
    start_tunnel(scope)
    print("已重建公网隧道。原 ComfyUI、访问令牌、队列和成品均已保留。")
    print("请用新地址和原令牌完成连接检测。已断线的任务可在任务卡点击「查找原任务」，无需重新生成。")


def reuse_worker(scope: dict, signature: str, *, restart: bool = False, reconnect: bool = False) -> bool:
    """Return True on reuse. False permits a new worker only after an idle queue check."""
    if reconnect and restart:
        raise RuntimeError("仅重连隧道时请取消 RESTART_WORKER、REBUILD_ENV 和 VERIFY_DRIVE_MODELS。")
    if not _alive(scope.get("comfy_proc")):
        if reconnect:
            raise RuntimeError("本内核没有运行中的 ComfyUI，请取消 RECONNECT_TUNNEL 后正常启动。")
        return False

    if restart:
        reason = "已选择重启算力端"
    elif not signature or scope.get("_h3_start_signature") != signature:
        if reconnect:
            raise RuntimeError("启动配置已变化。仅重连隧道时请恢复原配置，或取消 RECONNECT_TUNNEL 后正常启动。")
        reason = "启动配置已变化"
    else:
        try:
            stats = _local_json(scope, "/system_stats")
            healthy = isinstance(stats, dict) and isinstance(stats.get("devices"), list) and bool(stats["devices"])
        except Exception:
            healthy = False
        if not healthy:
            raise RuntimeError("无法确认原 ComfyUI 的运行状态，未重启。请检查日志，确认队列空闲后可用 RESTART_WORKER。")
        with _tunnel_lock(scope):
            if reconnect or not _alive(scope.get("tunnel_proc")) or not _valid_active_url(scope):
                _restore_tunnel(scope)
                scope["_h3_service_action"] = "tunnel"
            else:
                scope["_h3_service_action"] = "reused"
                print("已复用当前 ComfyUI 和隧道，原任务继续运行。请在本地工作台检测连接。")
        print(scope["tunnel_url"].rstrip("/"))
        if not scope.get("ENABLE_TOKEN", True):
            print("访问保护已关闭，请勿公开地址。")
        elif scope.get("USE_CUSTOM_TOKEN"):
            print("请继续使用 Colab 密钥 H3_COLAB_TOKEN。")
        else:
            print("如需再次复制原访问口令，在本运行时执行 show_colab_token()。")
        return True

    _require_idle(scope, reason)
    print(f"{reason}，已确认原队列空闲，可以重新启动。")
    return False


def prepare_worker(scope, enabled, custom):
    """Validate replacement credentials before changing the original live worker."""
    import secrets

    token = ""
    if enabled:
        if custom:
            from google.colab import userdata
            try:
                token = userdata.get("H3_COLAB_TOKEN").strip()
            except Exception:
                raise RuntimeError("无法读取 H3_COLAB_TOKEN，请检查 Colab 密钥和笔记本存取权限。") from None
            if not 16 <= len(token) <= 512 or any(not 33 <= ord(c) <= 126 for c in token):
                raise ValueError("请为 H3_COLAB_TOKEN 设置 16–512 个非空格可打印 ASCII 字符。")
            # Reading Colab secrets can wait for an interactive permission prompt.
            if _alive(scope.get("comfy_proc")):
                _require_idle(scope, "已读取 Colab 密钥")
        else:
            token = secrets.token_urlsafe(32)
    stop_event = scope.pop("_h3_tunnel_watchdog_stop", None)
    if stop_event is not None:
        stop_event.set()
    _stop(scope.get("tunnel_proc"))
    if _alive(scope.get("comfy_proc")):
        # An in-flight submission may have landed while the tunnel drained.
        _require_idle(scope, "原隧道已关闭")
    _stop(scope.get("comfy_proc"))
    scope.pop("_h3_start_signature", None)
    return token
