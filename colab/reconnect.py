"""Safe reuse of the worker running in the current Colab kernel."""


def reuse_worker(scope: dict, signature: str, *, restart: bool = False) -> bool:
    """Check the previous worker before replacing any of its settings or credentials."""
    import json
    import re
    import urllib.request

    def alive(key):
        proc = scope.get(key)
        try:
            return proc is not None and proc.poll() is None
        except Exception:
            raise RuntimeError("无法确认原进程状态，未重启。请检查 Colab 日志后重试。") from None

    if not alive("comfy_proc"):
        return False

    class LocalOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    def read(path):
        # Use the existing kernel's credentials. Never probe the public link or
        # send the request through an environment proxy or HTTP redirect.
        request = scope["local_request"](path)
        address = request if isinstance(request, str) else request.full_url
        if address != "http://127.0.0.1:8188" + path:
            raise ValueError("算力端地址不是原本的本机服务。")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), LocalOnly())
        with opener.open(request, timeout=5) as response:
            return json.load(response)

    url = scope.get("tunnel_url")
    if restart:
        reason = "已选择重启算力端"
    elif not signature or scope.get("_h3_start_signature") != signature:
        reason = "启动配置已变化"
    elif not alive("tunnel_proc"):
        reason = "公网隧道已关闭"
    elif not isinstance(url, str) or not re.fullmatch(
        r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com/?", url
    ):
        reason = "原隧道地址无效"
    else:
        try:
            stats = read("/system_stats")
            healthy = isinstance(stats, dict) and isinstance(stats.get("devices"), list) and bool(stats["devices"])
        except Exception:
            healthy = False
        if healthy:
            print("已复用当前 ComfyUI 和隧道，原任务继续运行。请在本地工作台检测连接。")
            print(url.rstrip("/"))
            if not scope.get("ENABLE_TOKEN", True):
                print("访问保护已关闭，请勿公开地址。")
            elif scope.get("USE_CUSTOM_TOKEN"):
                print("请继续使用 Colab 密钥 H3_COLAB_TOKEN。")
            else:
                print("如需再次复制原访问口令，在本运行时执行 show_colab_token()。")
            return True
        reason = "未能确认原 ComfyUI 的运行状态"

    # Falling through to startup replaces both processes. Even an explicit
    # restart must not interrupt work or treat missing queue data as idle.
    try:
        queue = read("/queue")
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
            "请等待任务结束并下载成品后再运行。"
        )
    print(f"{reason}，已确认原队列空闲，可以重新启动。")
    return False
