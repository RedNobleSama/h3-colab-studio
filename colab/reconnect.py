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


def _ngrok_url(url):
    import re
    return isinstance(url, str) and bool(re.fullmatch(
        r"https://[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\.ngrok(?:-free)?\.(?:app|dev|io)/?", url, re.I
    ))


def _lhr_url(url):
    import re
    return isinstance(url, str) and bool(re.fullmatch(
        r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.(?:app\.)?lhr\.life/?",
        url, re.I | re.ASCII
    ))


def _plain_tunnel_log(text):
    import re
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)


def _lhr_address(text):
    """Accept only a complete HTTPS origin or the assigned host in the busy banner."""
    import re
    plain = _plain_tunnel_log(text)
    for url in re.findall(r"(?<!\S)https://\S+", plain, re.I):
        if _lhr_url(url):
            return url.lower().rstrip("/")
    for host in re.findall(r"\bfree tier is busy,\s+so\s+(\S+)\s+is being slowed\b", plain, re.I):
        url = "https://" + host
        if _lhr_url(url):
            return url.lower()
    return ""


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


def _clean_ngrok_domain(raw):
    import re
    import urllib.parse
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        return ""
    if "://" in cleaned:
        parsed = urllib.parse.urlsplit(cleaned)
        if parsed.scheme != "https" or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            return ""
        cleaned = (parsed.hostname or "").strip()
    if (not cleaned or any(ch.isspace() for ch in cleaned) or "." not in cleaned
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", cleaned, re.I)):
        return ""
    return cleaned.lower()


def _fixed_active_url(scope, url):
    fixed = scope.get("_h3_tunnel_fixed") or {}
    if fixed.get("provider") == "named":
        expected = _named_tunnel_url(fixed.get("url", ""))
        return bool(expected and url and url.rstrip("/") == expected)
    if fixed.get("provider") == "ngrok":
        domain = _clean_ngrok_domain(fixed.get("url", ""))
        return bool(domain and url and url.rstrip("/").lower() == f"https://{domain}")
    return False


def _valid_active_url(scope):
    url = scope.get("tunnel_url")
    if scope.get("_h3_tunnel_fixed"):
        return _fixed_active_url(scope, url)
    if scope.get("USE_NAMED_TUNNEL"):
        expected = _named_tunnel_url(scope.get("NAMED_TUNNEL_URL", ""))
        return bool(expected and url and url.rstrip("/") == expected)
    ngrok_domain = _clean_ngrok_domain(scope.get("NGROK_DOMAIN", ""))
    if ngrok_domain and (scope.get("TUNNEL_PROVIDER", "auto") in ("auto", "ngrok")):
        return bool(url and url.rstrip("/").lower() == f"https://{ngrok_domain}")
    return _tunnel_url(url) or _ngrok_url(url) or _lhr_url(url)


def _tunnel_state_record(scope):
    import json
    from pathlib import Path
    targets = [Path("/content/h3-tunnel-state.json")]
    root = scope.get("_H3_DRIVE_ROOT")
    if root:
        targets.append(Path(root) / "tunnel.json")
    for path in targets:
        try:
            if path.is_symlink() or not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return {}


def _detect_fixed_tunnel(scope):
    """Reuse the fixed domain remembered by a previous session once its Colab secret still exists."""
    fixed = _tunnel_state_record(scope).get("fixed")
    if not isinstance(fixed, dict):
        return None
    if fixed.get("provider") == "named":
        url = _named_tunnel_url(fixed.get("url", ""))
        if url and _read_colab_secret("CLOUDFLARE_TUNNEL_TOKEN", required=False):
            return "named", url
    elif fixed.get("provider") == "ngrok":
        domain = _clean_ngrok_domain(fixed.get("url", ""))
        if domain and _read_colab_secret("NGROK_AUTHTOKEN", required=False):
            return "ngrok", domain
    return None


def _publish_tunnel_state(scope):
    """Write only the non-secret tunnel URL & timestamp to local disk and Google Drive."""
    import json
    import time
    from pathlib import Path

    url = (scope.get("tunnel_url") or "").rstrip("/")
    if not url:
        return
    fixed = scope.get("_h3_tunnel_fixed") or {}
    if not fixed:
        # Keep the last fixed-domain hint so the next run can retry it after a temporary fallback.
        prior = _tunnel_state_record(scope).get("fixed")
        if isinstance(prior, dict):
            fixed = prior
    record = {
        "version": 2,
        "session": scope.get("_h3_tunnel_session", ""),
        "backup": scope.get("_h3_backup_url", ""),
        "url": url,
        "provider": scope.get("tunnel_provider", "cloudflare"),
        "named": bool(fixed or scope.get("USE_NAMED_TUNNEL") or _clean_ngrok_domain(scope.get("NGROK_DOMAIN", ""))),
        "fixed": {"provider": fixed.get("provider", ""), "url": fixed.get("url", "")} if fixed else None,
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
    binary.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=binary.parent) as folder:
        part = Path(folder) / "cloudflared"
        subprocess.run(
            ["wget", "-q", "-O", str(part),
             "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"],
            check=True,
        )
        part.chmod(0o755)
        part.replace(binary)


def _download_ngrok(binary):
    import subprocess
    import tarfile
    import tempfile
    from pathlib import Path
    binary.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=binary.parent) as folder:
        archive = Path(folder) / "ngrok.tgz"
        subprocess.run(
            ["wget", "-q", "-O", str(archive),
             "https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-linux-amd64.tgz"],
            check=True,
        )
        with tarfile.open(archive, "r:gz") as tf:
            member = next((m for m in tf.getmembers() if m.name.endswith("ngrok") and m.isfile()), None)
            if member is None:
                raise RuntimeError("下载的 ngrok 压缩包缺少可执行文件。")
            part = Path(folder) / "ngrok"
            with tf.extractfile(member) as src:
                part.write_bytes(src.read())
        part.chmod(0o755)
        part.replace(binary)


def _read_colab_secret(name, *, required=False):
    try:
        from google.colab import userdata
        value = (userdata.get(name) or "").strip()
    except Exception:
        if required:
            raise RuntimeError(f"无法读取 Colab 密钥 {name}，请检查密钥名称和笔记本访问权限。") from None
        return ""
    if not value and required:
        raise RuntimeError(f"未在 Colab 密钥中找到 {name}，请先在左侧「🔑 密钥」添加并开启笔记本访问权限。")
    return value


def _public_dns_ready(host):
    """Query Cloudflare 1.1.1.1 DoH to verify a newly issued quick-tunnel hostname actually published."""
    import json
    import urllib.parse
    import urllib.request

    url = "https://cloudflare-dns.com/dns-query?" + urllib.parse.urlencode({"name": host, "type": "A"})
    req = urllib.request.Request(url, headers={"Accept": "application/dns-json", "User-Agent": "H3ColabStudio/1"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.load(resp)
        if not isinstance(data, dict):
            return None
        status = data.get("Status")
        if status == 0 and data.get("Answer"):
            return True
        if status == 3:
            return False
        return None
    except Exception:
        return None


def _probe_public_url(url, *, expect_auth=True):
    """Verify the public HTTPS URL reaches ComfyUI end-to-end without transmitting the Bearer token."""
    import json
    import urllib.error
    import urllib.request

    headers = {"User-Agent": "H3ColabStudio-Probe/1"}
    if _ngrok_url(url):
        headers["ngrok-skip-browser-warning"] = "1"
    req = urllib.request.Request(url.rstrip("/") + "/system_stats", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            if expect_auth:
                return False, "公网地址未触发访问口令拦截（HTTP 200），已拒绝放行"
            data = json.load(resp)
            ok = isinstance(data, dict) and isinstance(data.get("devices"), list)
            return ok, "" if ok else "公网地址返回格式异常"
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if expect_auth and code == 401:
            return True, ""
        return False, f"公网自检返回 HTTP {code}"
    except Exception as exc:
        return False, f"公网自检失败 ({type(exc).__name__})"


def _verify_public_tunnel(url, scope, proc, *, wait_secs=24):
    """Confirm DNS and HTTPS reachability before announcing a tunnel URL to the user."""
    import time
    import urllib.parse

    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    is_trycf = host.endswith(".trycloudflare.com")
    expect_auth = bool(scope.get("ENABLE_TOKEN", True))
    last_reason = "公网可达性校验超时"
    checks = max(1, (int(wait_secs) + 2) // 3)
    for idx in range(checks):
        if not _alive(proc):
            return False, "隧道进程在公网自检期间已退出"
        if is_trycf:
            dns_ok = _public_dns_ready(host)
            if dns_ok is False:
                last_reason = "Cloudflare 临时隧道 DNS 尚未下发（1.1.1.1 返回 NXDOMAIN）"
                if idx + 1 < checks:
                    time.sleep(3)
                continue
        ok, reason = _probe_public_url(url, expect_auth=expect_auth)
        if ok:
            return True, ""
        last_reason = reason or last_reason
        if idx + 1 < checks:
            time.sleep(3)
    return False, last_reason


def _summarize_tunnel_failure(text, exit_code=None, *, redact_secret="", provider="cloudflare", compact=False):
    import re
    cleaned = _plain_tunnel_log(text or "")
    if redact_secret:
        cleaned = cleaned.replace(redact_secret, "[REDACTED]")
    # Never echo untrusted URLs from tunnel output.
    sanitized = re.sub(r"https?://\S+", "[URL]", cleaned, flags=re.I)
    lower = cleaned.lower()
    hints = []
    last = sanitized.strip().splitlines()[-1] if sanitized.strip() else ""
    probe = last.startswith(("公网自检", "公网地址", "公网可达性", "隧道进程在公网自检"))
    if provider == "localhost.run":
        # SSH can report missing optional config files even on a successful
        # connection. Avoid echoing terminal QR art and unverified hostnames.
        if probe:
            hints.append(last[:180])
        elif last == "SSH 启动失败":
            hints.append(last)
        elif "permission denied" in lower:
            hints.append("SSH 访问被拒绝，请检查 localhost.run 登录权限")
        elif "remote port forwarding failed" in lower:
            hints.append("localhost.run 拒绝远端端口转发")
        elif exit_code == 127:
            hints.append("未找到 SSH 客户端")
        elif exit_code is not None:
            hints.append("SSH 隧道进程已退出，请检查网络和 localhost.run 服务状态")
        else:
            hints.append("等待 localhost.run 分配可识别的 HTTPS 地址超时")
        if "free tier is busy" in lower:
            hints.append("免费节点繁忙，连接可能延迟")
        sanitized = ""
    elif probe:
        hints.append(last[:180])
    elif provider == "ngrok":
        if "err_ngrok_105" in lower or "invalid authtoken" in lower or "authentication failed" in lower:
            hints.append("ngrok 令牌校验失败，请检查 Colab 密钥 NGROK_AUTHTOKEN")
        elif "err_ngrok_3200" in lower or "err_ngrok_334" in lower or "already online" in lower:
            hints.append("ngrok 固定域名已被另一实例占用，请先关闭旧实例或更换 NGROK_DOMAIN")
        else:
            hints.append("未建立 ngrok 隧道，请检查 ngrok 日志")
    elif "429" in lower or "too many requests" in lower or "rate limit" in lower:
        hints.append("Cloudflare 临时隧道限流 (429 Too Many Requests)，请改用 TUNNEL_PROVIDER=auto/localhost.run、免费 ngrok 固定域名或 Cloudflare 固定隧道")
    elif "nxdomain" in lower:
        hints.append("Cloudflare 临时隧道 DNS 下发延迟或卡顿 (NXDOMAIN)，建议改用免费 ngrok 固定域名（NGROK_DOMAIN）、localhost.run 或 Cloudflare 固定隧道")
    elif "failed to request quick tunnel" in lower or any(code in lower for code in (" 500 ", " 502 ", " 503 ", " 504 ", "status code: 5")):
        hints.append("Cloudflare TryCloudflare 接口暂时不可用，请稍后重试或切换固定隧道")
    elif "quic" in lower or "context deadline exceeded" in lower or "i/o timeout" in lower:
        hints.append("连接 Cloudflare 边缘节点超时（已尝试 HTTP/2 与默认协议），请稍后重试")
    elif "unauthorized" in lower or "invalid tunnel" in lower or "credentials" in lower:
        hints.append("固定隧道令牌校验失败，请检查 CLOUDFLARE_TUNNEL_TOKEN")
    elif "permission denied" in lower or "exec format error" in lower or "no such file" in lower:
        hints.append("隧道程序不可执行或已损坏")
    elif "no such host" in lower or "lookup " in lower:
        hints.append("DNS 解析失败，请检查 Colab 网络连接")

    tail_lines = [line.strip() for line in sanitized.splitlines() if line.strip()][-6:]
    parts = []
    if hints:
        parts.append("可能原因：" + "；".join(hints))
    if exit_code is not None:
        parts.append(f"进程退出码：{exit_code}")
    if tail_lines and not compact:
        parts.append("日志摘要：\n" + "\n".join("  " + ln[:220] for ln in tail_lines))
    return "\n".join(parts) or "未收到可用的隧道地址"


def _drop_backup(scope, *, promote=False):
    proc = scope.pop("_h3_backup_proc", None)
    url = scope.pop("_h3_backup_url", "")
    log = scope.pop("_h3_backup_log", None)
    scope.pop("_h3_backup_misses", None)
    if promote:
        scope.pop("_h3_backup_after", None)
        _commit_tunnel(scope, proc, url, "localhost.run", log, scope.get("tunnel_proc"))
    else:
        _stop(proc)
        if log is not None:
            log.unlink(missing_ok=True)


def _wants_backup(scope):
    import time
    from pathlib import Path
    session = scope.get("_h3_tunnel_session")
    if (not session or not scope.get("ENABLE_TOKEN", True)
            or scope.get("_h3_tunnel_fixed")
            or scope.get("TUNNEL_PROVIDER", "auto") != "auto"
            or scope.get("USE_NAMED_TUNNEL") or scope.get("NGROK_DOMAIN")):
        return False
    try:
        return time.time() - Path("/content", "h3-sync-" + session).stat().st_mtime < 1800
    except OSError:
        return False


def _local_ready(scope):
    import urllib.error
    try:
        if not _local_json(scope, "/system_stats").get("devices"):
            return False
        if not scope.get("ENABLE_TOKEN", True):
            return True
        try:
            _local_json(scope, "/system_stats", anonymous=True)
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code == 401
    except Exception:
        pass
    return False


def _maintain_tunnels(scope):
    """Called under the tunnel lock. Never restart the worker or its queue."""
    import time
    url = scope.get("tunnel_url", "")
    alive = _alive(scope.get("tunnel_proc")) and _valid_active_url(scope)
    auth = bool(scope.get("ENABLE_TOKEN", True))
    healthy = alive and _probe_public_url(url, expect_auth=auth)[0]
    misses = 0 if healthy else scope.get("_h3_public_misses", 0) + 1
    scope["_h3_public_misses"] = misses
    wanted = _wants_backup(scope)
    spare = scope.get("_h3_backup_url")
    usable = False
    if spare:
        running = _alive(scope.get("_h3_backup_proc"))
        usable = running and wanted and _probe_public_url(spare, expect_auth=True)[0]
        failures = 0 if usable else scope.get("_h3_backup_misses", 0) + 1
        scope["_h3_backup_misses"] = failures
        if not running or not wanted or failures >= 3:
            _drop_backup(scope)
            _publish_tunnel_state(scope)
    if not alive or misses >= 3:
        if not _local_ready(scope):
            raise RuntimeError("本机 ComfyUI 忙碌或访问保护未确认，暂缓换址。")
        if usable:
            _drop_backup(scope, promote=True)
        else:
            start_tunnel(scope)
        print(f"✅ [隧道守护] 原队列已保留，新地址 {scope['tunnel_url']}", flush=True)
        return
    if (not healthy or not wanted or scope.get("_h3_backup_url")
            or time.monotonic() < scope.get("_h3_backup_after", 0)):
        return
    scope["_h3_backup_after"] = time.monotonic() + 120
    if not _local_ready(scope):
        return
    proc, other, log, _, _ = _launch_localhost_run(scope, verify_public=True)
    if proc is None or not other or other == url:
        _stop(proc)
        if log is not None:
            log.unlink(missing_ok=True)
        return
    scope.update(_h3_backup_proc=proc, _h3_backup_url=other, _h3_backup_log=log)
    _publish_tunnel_state(scope)
    print("✅ [隧道守护] 工作台备用连接已就绪。", flush=True)


def start_tunnel_watchdog(scope):
    """Probe public reachability, even if the process is still running."""
    import threading

    existing = scope.get("_h3_tunnel_watchdog")
    stop_event = scope.get("_h3_tunnel_watchdog_stop")
    if existing is not None and existing.is_alive() and stop_event is not None and not stop_event.is_set():
        return
    stop_event = threading.Event()
    scope["_h3_tunnel_watchdog_stop"] = stop_event

    def _watch():
        delay = 15
        while not stop_event.wait(delay):
            lock = _tunnel_lock(scope)
            if not lock.acquire(blocking=False):
                continue
            try:
                if stop_event.is_set() or not _alive(scope.get("comfy_proc")):
                    return
                _maintain_tunnels(scope)
                delay = 15
            except Exception as exc:
                delay = min(120, delay * 2)
                print(f"⚠️ [隧道守护] 暂未恢复（{type(exc).__name__}），{delay} 秒后再检查。", flush=True)
            finally:
                lock.release()

    t = threading.Thread(target=_watch, name="h3-tunnel-watchdog", daemon=True)
    scope["_h3_tunnel_watchdog"] = t
    t.start()


def _base_tunnel_env():
    import os
    return {
        k: v for k, v in os.environ.items()
        if k not in ("HF_TOKEN", "H3_COLAB_TOKEN", "H3_AUTH_SHA256",
                     "CLOUDFLARE_TUNNEL_TOKEN", "TUNNEL_TOKEN", "NGROK_AUTHTOKEN")
    }


def _launch_cloudflared_attempts(scope, binary, attempts, proc_env, *, use_named, named_url, named_token, verify_public):
    import errno
    import re
    import subprocess
    import tempfile
    import time
    from pathlib import Path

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
                    candidate = subprocess.Popen(cmd, env=proc_env, stdout=out, stderr=subprocess.STDOUT)
            except OSError as exc:
                if repaired_binary:
                    raise
                repaired_binary = True
                if exc.errno == errno.EACCES and binary.exists():
                    try:
                        binary.chmod(0o755)
                        with logfile.open("a") as out:
                            candidate = subprocess.Popen(cmd, env=proc_env, stdout=out, stderr=subprocess.STDOUT)
                    except OSError:
                        _download_cloudflared(binary)
                        with logfile.open("a") as out:
                            candidate = subprocess.Popen(cmd, env=proc_env, stdout=out, stderr=subprocess.STDOUT)
                else:
                    _download_cloudflared(binary)
                    with logfile.open("a") as out:
                        candidate = subprocess.Popen(cmd, env=proc_env, stdout=out, stderr=subprocess.STDOUT)

            matched_url = ""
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
                    break

            if matched_url:
                if verify_public:
                    ok, reason = _verify_public_tunnel(matched_url, scope, candidate, wait_secs=18 if use_named else 24)
                    if not ok:
                        last_text = logfile.read_text(encoding="utf-8", errors="ignore") + f"\n{reason}\n"
                        last_rc = candidate.poll() if candidate is not None else None
                        attempt_logs.append(f"=== Cloudflare {idx}/{len(attempts)} ({label}, rc={last_rc}) ===\n{last_text.strip()}\n")
                        _stop(candidate)
                        candidate = None
                        if idx < len(attempts):
                            logfile.unlink(missing_ok=True)
                            logfile = None
                            print(f"⚠️ Cloudflare 隧道公网自检未通过（{reason}），准备切换重试…", flush=True)
                            time.sleep(3)
                        continue
                proc = candidate
                candidate = None
                return proc, matched_url, logfile, attempt_logs, "", None

            last_text = logfile.read_text(encoding="utf-8", errors="ignore")
            last_rc = candidate.poll() if candidate is not None else None
            attempt_logs.append(f"=== Cloudflare {idx}/{len(attempts)} ({label}, rc={last_rc}) ===\n{last_text.strip()}\n")
            _stop(candidate)
            candidate = None
            if idx < len(attempts):
                logfile.unlink(missing_ok=True)
                logfile = None
                low = last_text.lower()
                delay = 10 * idx if ("429" in low or "too many requests" in low or "rate limit" in low) else 4 * idx
                print(f"⚠️ Cloudflare 隧道第 {idx}/{len(attempts)} 次尝试未成功（{label}），{delay} 秒后切换重试…", flush=True)
                time.sleep(delay)

        return None, "", logfile, attempt_logs, last_text, last_rc
    except BaseException:
        _stop(candidate)
        if logfile is not None:
            logfile.unlink(missing_ok=True)
        raise


def _launch_ngrok(scope, *, domain, token, verify_public):
    import re
    import subprocess
    import tempfile
    import time
    from pathlib import Path

    cf_bin = Path(scope.get("_H3_TUNNEL_BIN", "/content/cloudflared"))
    ngrok_bin = Path(scope.get("_H3_NGROK_BIN") or (cf_bin.parent / "ngrok"))
    if not ngrok_bin.exists():
        print("正在下载 ngrok 客户端…", flush=True)
        _download_ngrok(ngrok_bin)

    cmd = [str(ngrok_bin), "http", "127.0.0.1:8188", "--log", "stdout", "--log-format", "logfmt"]
    if domain:
        cmd += ["--domain", domain]
    proc_env = dict(_base_tunnel_env(), NGROK_AUTHTOKEN=token)
    candidate = None
    logfile = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir="/content", delete=False, prefix="h3-ngrok-") as log:
            logfile = Path(log.name)
        with logfile.open("a") as out:
            candidate = subprocess.Popen(cmd, env=proc_env, stdout=out, stderr=subprocess.STDOUT)
        matched_url = ""
        for _ in range(30):
            time.sleep(1)
            if not _alive(candidate):
                break
            text = logfile.read_text(encoding="utf-8", errors="ignore")
            match = re.search(r"url=(https://[a-z0-9.-]+\.ngrok(?:-free)?\.(?:app|dev|io))", text, re.I)
            if match:
                cand_url = match.group(1).rstrip("/")
                if domain and cand_url.lower() != f"https://{domain}":
                    continue
                if _ngrok_url(cand_url):
                    matched_url = cand_url
                    break
        if matched_url:
            if verify_public:
                ok, reason = _verify_public_tunnel(matched_url, scope, candidate, wait_secs=18)
                if not ok:
                    last_text = logfile.read_text(encoding="utf-8", errors="ignore") + f"\n{reason}\n"
                    last_rc = candidate.poll()
                    _stop(candidate)
                    candidate = None
                    return None, "", logfile, last_text, last_rc
            proc = candidate
            candidate = None
            return proc, matched_url, logfile, "", None
        last_text = logfile.read_text(encoding="utf-8", errors="ignore")
        last_rc = candidate.poll() if candidate is not None else None
        _stop(candidate)
        candidate = None
        return None, "", logfile, last_text, last_rc
    except BaseException:
        _stop(candidate)
        if logfile is not None:
            logfile.unlink(missing_ok=True)
        raise


def _launch_localhost_run(scope, *, verify_public):
    import shutil
    import subprocess
    import tempfile
    import time
    from pathlib import Path

    ssh = shutil.which("ssh")
    if not ssh:
        return None, "", None, "系统未安装 ssh 客户端，无法启用 localhost.run 备用隧道。", 127
    cmd = [
        ssh, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
        "-o", "BatchMode=yes", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
        "-o", "ExitOnForwardFailure=yes", "-T", "-R", "80:127.0.0.1:8188", "nokey@localhost.run",
    ]
    candidate = None
    logfile = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir="/content", delete=False, prefix="h3-lhr-") as log:
            logfile = Path(log.name)
        with logfile.open("a") as out:
            candidate = subprocess.Popen(
                cmd, env=_base_tunnel_env(), stdin=subprocess.DEVNULL,
                stdout=out, stderr=subprocess.STDOUT,
            )
        matched_url = ""
        for _ in range(30):
            time.sleep(1)
            if not _alive(candidate):
                break
            text = logfile.read_text(encoding="utf-8", errors="ignore")
            matched_url = _lhr_address(text)
            if matched_url:
                break
        if matched_url:
            if verify_public:
                ok, reason = _verify_public_tunnel(matched_url, scope, candidate, wait_secs=18)
                if not ok:
                    last_text = logfile.read_text(encoding="utf-8", errors="ignore") + f"\n{reason}\n"
                    last_rc = candidate.poll()
                    _stop(candidate)
                    candidate = None
                    return None, "", logfile, last_text, last_rc
            proc = candidate
            candidate = None
            return proc, matched_url, logfile, "", None
        last_text = logfile.read_text(encoding="utf-8", errors="ignore")
        last_rc = candidate.poll() if candidate is not None else None
        _stop(candidate)
        candidate = None
        return None, "", logfile, last_text, last_rc
    except BaseException:
        _stop(candidate)
        if logfile is not None:
            logfile.unlink(missing_ok=True)
        raise


def _commit_tunnel(scope, proc, url, provider, logfile, previous, fixed=None):
    if logfile is not None:
        logfile.replace("/content/cloudflared.log")
    if fixed:
        scope["_h3_tunnel_fixed"] = {"provider": fixed[0], "url": fixed[1]}
    else:
        scope.pop("_h3_tunnel_fixed", None)
    scope.update(tunnel_proc=proc, tunnel_url=url, tunnel_provider=provider, _h3_public_misses=0)
    _publish_tunnel_state(scope)
    start_tunnel_watchdog(scope)
    try:
        _stop(previous)
    except Exception:
        print("⚠️ 旧隧道未确认关闭，旧地址可能仍可访问，请勿分享。")


def start_tunnel(scope):
    """Bring up a publicly verified HTTPS tunnel before retiring the old one. Never restart ComfyUI here."""
    from pathlib import Path

    with _tunnel_lock(scope):
        provider = str(scope.get("TUNNEL_PROVIDER") or "auto").strip().lower()
        if provider not in ("auto", "cloudflare", "ngrok", "localhost.run"):
            raise ValueError("TUNNEL_PROVIDER 仅支持 auto、cloudflare、ngrok 或 localhost.run。")

        use_named = bool(scope.get("USE_NAMED_TUNNEL"))
        raw_ngrok_domain = str(scope.get("NGROK_DOMAIN") or "").strip()
        ngrok_domain = _clean_ngrok_domain(raw_ngrok_domain)
        if raw_ngrok_domain and not ngrok_domain:
            raise ValueError("NGROK_DOMAIN 格式无效，请填写类似 my-h3.ngrok-free.app 的域名。")

        # Fixed domains configured in a previous session are retried first in auto mode.
        detected = None
        if provider == "auto" and not use_named and not ngrok_domain:
            try:
                detected = _detect_fixed_tunnel(scope)
            except Exception:
                detected = None
        if detected and detected[0] == "ngrok":
            ngrok_domain = detected[1]

        previous = scope.get("tunnel_proc")
        verify_public = bool(scope.get("_H3_VERIFY_PUBLIC_TUNNEL", True))
        all_logs = []
        last_text = ""
        last_rc = None
        secret_to_redact = ""
        last_logfile = None

        def _cleanup_log(lf):
            if lf is not None:
                lf.unlink(missing_ok=True)

        # 1. Cloudflare Named Tunnel (fixed domain — explicit, or remembered from a previous session)
        named_url = ""
        named_optional = False
        if use_named:
            named_url = _named_tunnel_url(scope.get("NAMED_TUNNEL_URL", ""))
            if not named_url:
                raise ValueError("启用固定隧道时，请填写有效的 https:// 固定域名（例如 https://h3.example.com）。")
        elif detected and detected[0] == "named":
            named_url, named_optional = detected[1], True
            print("✅ 已检测到之前使用的 Cloudflare 固定域名，优先复用固定隧道…", flush=True)
        if named_url:
            named_error = None
            try:
                named_token = _read_colab_secret("CLOUDFLARE_TUNNEL_TOKEN", required=True)
                if not 20 <= len(named_token) <= 4096 or any(not 33 <= ord(c) <= 126 for c in named_token):
                    raise ValueError("CLOUDFLARE_TUNNEL_TOKEN 格式无效，请在 Cloudflare Zero Trust 复制完整隧道令牌。")
                secret_to_redact = named_token
                binary = Path(scope.get("_H3_TUNNEL_BIN", "/content/cloudflared"))
                if not binary.exists():
                    _download_cloudflared(binary)
                proc_env = dict(_base_tunnel_env(), TUNNEL_TOKEN=named_token)
                attempts = [
                    ([str(binary), "tunnel", "--no-autoupdate", "run"], 45, "默认协议"),
                    ([str(binary), "tunnel", "--no-autoupdate", "--protocol", "http2", "run"], 45, "HTTP/2"),
                ]
                proc, url, lf, logs, last_text, last_rc = _launch_cloudflared_attempts(
                    scope, binary, attempts, proc_env,
                    use_named=True, named_url=named_url, named_token=named_token, verify_public=verify_public,
                )
                if proc is not None and url:
                    _commit_tunnel(scope, proc, url, "cloudflare-named", lf, previous, fixed=("named", named_url))
                    return
                all_logs.extend(logs)
                last_logfile = lf
                _write_failed_log(last_logfile, all_logs, secret_to_redact)
                summary = _summarize_tunnel_failure(last_text, last_rc, redact_secret=secret_to_redact)
                suffix = f"\n{summary}" if summary else ""
                named_error = RuntimeError(
                    "未能建立 Cloudflare 固定隧道连接。请检查 CLOUDFLARE_TUNNEL_TOKEN 与 /content/cloudflared-failed.log。" + suffix
                )
            except (ValueError, RuntimeError) as exc:
                named_error = exc
            if named_error is not None:
                if not named_optional:
                    raise named_error
                all_logs.append(f"=== Cloudflare 固定隧道回退 ===\n{named_error}\n")
                print("⚠️ 之前使用的固定域名隧道暂不可用，回退到临时隧道…", flush=True)

        # 2. ngrok (explicit domain, or the fixed domain remembered from a previous session)
        if provider == "ngrok" or (provider == "auto" and ngrok_domain):
            ngrok_optional = bool(detected and detected[0] == "ngrok")
            ngrok_error = None
            try:
                ngrok_token = _read_colab_secret("NGROK_AUTHTOKEN", required=True)
                secret_to_redact = ngrok_token
                proc, url, lf, last_text, last_rc = _launch_ngrok(
                    scope, domain=ngrok_domain, token=ngrok_token, verify_public=verify_public,
                )
                if proc is not None and url:
                    _commit_tunnel(scope, proc, url, "ngrok", lf, previous,
                                   fixed=("ngrok", ngrok_domain) if ngrok_domain else None)
                    return
                all_logs.append(f"=== ngrok (rc={last_rc}) ===\n{last_text.strip()}\n")
                _write_failed_log(lf, all_logs, secret_to_redact)
                summary = _summarize_tunnel_failure(last_text, last_rc, redact_secret=secret_to_redact, provider="ngrok")
                suffix = f"\n{summary}" if summary else ""
                ngrok_error = RuntimeError(
                    "未能建立 ngrok 隧道连接。请检查 NGROK_AUTHTOKEN、NGROK_DOMAIN 与 /content/cloudflared-failed.log。" + suffix
                )
            except (ValueError, RuntimeError) as exc:
                ngrok_error = exc
            if ngrok_error is not None:
                if not ngrok_optional:
                    raise ngrok_error
                all_logs.append(f"=== ngrok 固定域名回退 ===\n{ngrok_error}\n")
                print("⚠️ 之前使用的 ngrok 固定域名暂不可用，回退到临时隧道…", flush=True)

        # 3. Explicit localhost.run
        if provider == "localhost.run":
            proc, url, lf, last_text, last_rc = _launch_localhost_run(scope, verify_public=verify_public)
            if proc is not None and url:
                _commit_tunnel(scope, proc, url, "localhost.run", lf, previous)
                return
            all_logs.append(f"=== localhost.run (rc={last_rc}) ===\n{last_text.strip()}\n")
            _write_failed_log(lf, all_logs, "")
            summary = _summarize_tunnel_failure(last_text, last_rc, provider="localhost.run")
            suffix = f"\n{summary}" if summary else ""
            raise RuntimeError("未能建立 localhost.run 隧道连接，请检查 /content/cloudflared-failed.log 后重试。" + suffix)

        # 4. Cloudflare Quick Tunnel (primary for "cloudflare" and "auto")
        binary = Path(scope.get("_H3_TUNNEL_BIN", "/content/cloudflared"))
        if not binary.exists():
            _download_cloudflared(binary)
        attempts = [
            ([str(binary), "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", "http://127.0.0.1:8188"], 30, "HTTP/2"),
            ([str(binary), "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", "http://127.0.0.1:8188"], 30, "HTTP/2 重试"),
            ([str(binary), "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8188"], 30, "默认协议"),
        ]
        if provider == "auto":
            # In auto mode, fail over quickly after 2 Cloudflare attempts instead of waiting forever.
            attempts = [attempts[0], attempts[2]]
        proc, url, lf, logs, last_text, last_rc = _launch_cloudflared_attempts(
            scope, binary, attempts, _base_tunnel_env(),
            use_named=False, named_url="", named_token="", verify_public=verify_public,
        )
        if proc is not None and url:
            _commit_tunnel(scope, proc, url, "cloudflare", lf, previous)
            return
        all_logs.extend(logs)
        last_logfile = lf

        # 5. Automatic fallbacks when TUNNEL_PROVIDER == "auto"
        if provider == "auto":
            failures = ["Cloudflare " + _summarize_tunnel_failure(last_text, last_rc, compact=True)]
            ngrok_token = _read_colab_secret("NGROK_AUTHTOKEN", required=False)
            if ngrok_token:
                print("⚠️ Cloudflare 临时隧道当前不可用，正在自动切换到 ngrok 备用隧道…", flush=True)
                _cleanup_log(last_logfile)
                last_logfile = None
                secret_to_redact = ngrok_token
                try:
                    proc, url, lf, n_text, n_rc = _launch_ngrok(
                        scope, domain=ngrok_domain, token=ngrok_token, verify_public=verify_public,
                    )
                    if proc is not None and url:
                        _commit_tunnel(scope, proc, url, "ngrok", lf, previous,
                                       fixed=("ngrok", ngrok_domain) if ngrok_domain else None)
                        return
                    all_logs.append(f"=== ngrok fallback (rc={n_rc}) ===\n{n_text.strip()}\n")
                    last_logfile, last_text, last_rc = lf, n_text, n_rc
                except Exception as exc:
                    err_line = str(exc).replace(ngrok_token, "[REDACTED]")
                    all_logs.append(f"=== ngrok fallback error ===\n{err_line}\n")
                    last_text, last_rc = err_line, None
                failures.append("ngrok " + _summarize_tunnel_failure(
                    last_text, last_rc, redact_secret=ngrok_token, provider="ngrok", compact=True
                ))

            print("⚠️ Cloudflare 临时隧道当前不可用，正在自动切换到 localhost.run 备用 HTTPS 隧道…", flush=True)
            _cleanup_log(last_logfile)
            last_logfile = None
            try:
                proc, url, lf, l_text, l_rc = _launch_localhost_run(scope, verify_public=verify_public)
                if proc is not None and url:
                    _commit_tunnel(scope, proc, url, "localhost.run", lf, previous)
                    return
                all_logs.append(f"=== localhost.run fallback (rc={l_rc}) ===\n{l_text.strip()}\n")
                last_logfile, last_text, last_rc = lf, l_text, l_rc
            except Exception as exc:
                all_logs.append(f"=== localhost.run fallback error ===\n{exc}\n")
                last_text, last_rc = "SSH 启动失败", None
            failures.append("localhost.run " + _summarize_tunnel_failure(
                last_text, last_rc, provider="localhost.run"
            ))
            _write_failed_log(last_logfile, all_logs, secret_to_redact)
            raise RuntimeError(
                "未能获取可用的公网地址。已保留原后端，请保持当前运行时，勾选 RECONNECT_TUNNEL 重试。"
                "详细日志见 /content/cloudflared-failed.log。\n" + "\n".join(failures)
            )

        _write_failed_log(last_logfile, all_logs, secret_to_redact)
        summary = _summarize_tunnel_failure(last_text, last_rc, redact_secret=secret_to_redact)
        suffix = f"\n{summary}" if summary else ""
        raise RuntimeError(
            "未能获取新的 Cloudflare 地址。已保留原后端，请检查 /content/cloudflared-failed.log 后重试。" + suffix
        )


def _write_failed_log(logfile, attempt_logs, redact_secret):
    from pathlib import Path
    combined = "\n".join(attempt_logs)
    if redact_secret:
        combined = combined.replace(redact_secret, "[REDACTED]")
    try:
        if logfile is not None:
            logfile.write_text(combined, encoding="utf-8")
            logfile.replace("/content/cloudflared-failed.log")
        else:
            Path("/content/cloudflared-failed.log").write_text(combined, encoding="utf-8")
    except OSError:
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
    with _tunnel_lock(scope):
        stop_event = scope.pop("_h3_tunnel_watchdog_stop", None)
        if stop_event is not None:
            stop_event.set()
        _drop_backup(scope)
        for key in ("_h3_backup_after", "_h3_tunnel_session"):
            scope.pop(key, None)
        _stop(scope.get("tunnel_proc"))
    if _alive(scope.get("comfy_proc")):
        # An in-flight submission may have landed while the tunnel drained.
        _require_idle(scope, "原隧道已关闭")
    _stop(scope.get("comfy_proc"))
    scope.pop("_h3_start_signature", None)
    return token
