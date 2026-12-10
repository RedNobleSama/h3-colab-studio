"""Command-line interface for H3 Colab Studio."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from .comfy_client import COMFY
from .config import OUTPUTS_DIR, PROJECT_ROOT, load_config, save_config
from .jobs import add_asset_file, refresh_jobs, run_rewrite, submit_image_job, submit_video_job
from .server import run_server


def _wait_job(job_id: str, timeout_min: int = 40) -> dict[str, Any]:
    t0 = time.time()
    last_label = ""
    while True:
        jobs = refresh_jobs()
        job = next((j for j in jobs if j["id"] == job_id), None)
        if not job:
            raise RuntimeError(f"任务 {job_id} 不存在。")
        st = job["status"]
        if st == "done":
            return job
        if st == "error":
            raise RuntimeError(f"生成失败：{job.get('error')}")
        prog = job.get("progress") or {}
        label = f"{prog.get('label', st)} ({prog.get('percent', 0)}%, ETA {prog.get('eta', '?')}s)"
        if label != last_label:
            print(f"  [{int(time.time() - t0):>4}s] {label}", flush=True)
            last_label = label
        if time.time() - t0 > timeout_min * 60:
            raise RuntimeError("等待任务超时。")
        time.sleep(3)


def _cmd_serve(args: argparse.Namespace) -> int:
    if args.url:
        save_config({"colab_url": args.url})
    run_server(host=args.host, port=args.port)
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    url = args.url or load_config().get("colab_url", "")
    if args.save and args.url:
        save_config({"colab_url": args.url})
    info = COMFY.check_connection(url)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def _cmd_rewrite(args: argparse.Namespace) -> int:
    prompt = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else (args.prompt or "")
    tray = []
    for p in args.image or []:
        tray.append({"id": add_asset_file(Path(p))["id"]})
    for p in args.video or []:
        tray.append({"id": add_asset_file(Path(p))["id"]})
    for p in args.audio or []:
        tray.append({"id": add_asset_file(Path(p))["id"]})
    req: dict[str, Any] = {
        "mode": args.mode,
        "prompt": prompt,
        "seconds": args.seconds,
        "tray": tray,
    }
    if args.first:
        req["first_id"] = add_asset_file(Path(args.first))["id"]
    if args.last:
        req["last_id"] = add_asset_file(Path(args.last))["id"]
    res = run_rewrite(req)
    print(res["prompt"])
    return 0


def _cmd_video(args: argparse.Namespace) -> int:
    if args.url:
        save_config({"colab_url": args.url})
    prompt = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else (args.prompt or "")
    tray = []
    for p in args.image or []:
        tray.append({"id": add_asset_file(Path(p))["id"]})
    for p in args.video or []:
        tray.append({"id": add_asset_file(Path(p))["id"]})
    for p in args.audio or []:
        tray.append({"id": add_asset_file(Path(p))["id"]})
    if args.extend:
        tray.append({"id": add_asset_file(Path(args.extend))["id"], "extend": True})

    req: dict[str, Any] = {
        "mode": args.mode,
        "prompt": prompt,
        "seconds": args.seconds,
        "aspect": args.aspect,
        "resolution": args.resolution,
        "fast": not args.quality,
        "intensity": args.intensity,
        "engine": "lite" if args.lite else "enhanced",
        "seed": args.seed,
        "tray": tray,
    }
    if args.first:
        req["first_id"] = add_asset_file(Path(args.first))["id"]
    if args.last:
        req["last_id"] = add_asset_file(Path(args.last))["id"]

    if args.rewrite:
        print("[1/2] 正在使用外部 LLM 改写 H3 提示词...", flush=True)
        rw = run_rewrite(req)
        req["final_prompt"] = rw["prompt"]
        print(f"      改写完成 ({rw['provider']}, {rw['seconds_used']}s, {len(rw['prompt'].split())} words)", flush=True)

    print("[2/2] 上传素材并提交至 Colab GPU...", flush=True)
    job = submit_video_job(req)
    print(f"      已入队 job_id={job['id']} ({job['task']}, {job['width']}x{job['height']}, {job['seconds']}s, seed={job['seed']})", flush=True)
    done = _wait_job(job["id"], timeout_min=args.timeout_min)
    src = OUTPUTS_DIR / done["local_file"]
    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out_path)
        print(f"[DONE] {out_path}")
    else:
        print(f"[DONE] {src}")
    return 0


def _cmd_image(args: argparse.Namespace) -> int:
    if args.url:
        save_config({"colab_url": args.url})
    prompt = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else (args.prompt or "")
    tray = [{"id": add_asset_file(Path(p))["id"]} for p in (args.image or [])]
    req: dict[str, Any] = {
        "mode": "image",
        "prompt": prompt,
        "aspect": args.aspect,
        "image_size": args.size,
        "seed": args.seed,
        "tray": tray,
    }
    if args.rewrite:
        print("[1/2] 正在改写 P-H3-Image 提示词...", flush=True)
        rw = run_rewrite(req)
        req["final_prompt"] = rw["prompt"]
        print(f"      改写完成 ({rw['provider']}, {rw['seconds_used']}s)", flush=True)

    print("[2/2] 提交至 Colab P-H3-Image...", flush=True)
    job = submit_image_job(req)
    print(f"      已入队 job_id={job['id']} ({job['task']}, {job['width']}x{job['height']}, seed={job['seed']})", flush=True)
    done = _wait_job(job["id"], timeout_min=args.timeout_min)
    src = OUTPUTS_DIR / done["local_file"]
    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, out_path)
        print(f"[DONE] {out_path}")
    else:
        print(f"[DONE] {src}")
    return 0


def _cmd_build_notebook(_args: argparse.Namespace) -> int:
    sys.path.insert(0, str(PROJECT_ROOT / "colab"))
    import build_notebook  # type: ignore

    out = build_notebook.build()
    print(f"[OK] Built {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="h3-studio", description="H3 Colab Studio — 本地控制台与 CLI（Colab GPU 算力）")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_serve = sub.add_parser("serve", help="启动本地 Web 控制台")
    s_serve.add_argument("--host", default="127.0.0.1")
    s_serve.add_argument("--port", type=int, default=8190)
    s_serve.add_argument("--url", help="可选：启动时更新 Colab ComfyUI 链接")
    s_serve.set_defaults(func=_cmd_serve)

    s_check = sub.add_parser("check", help="测试 Colab ComfyUI 连接并检查 GPU/模型能力")
    s_check.add_argument("--url", help="Colab trycloudflare 地址（省略则使用已保存地址）")
    s_check.add_argument("--save", action="store_true", help="将此 URL 保存到配置")
    s_check.set_defaults(func=_cmd_check)

    s_rw = sub.add_parser("rewrite", help="使用外部 LLM API 改写提示词")
    s_rw.add_argument("--mode", choices=["ref", "frames", "text", "image"], default="ref")
    s_rw.add_argument("--prompt", default="")
    s_rw.add_argument("--prompt-file")
    s_rw.add_argument("--seconds", type=float, default=10)
    s_rw.add_argument("--image", action="append", help="参考图路径（可重复）")
    s_rw.add_argument("--video", action="append", help="参考视频路径（可重复）")
    s_rw.add_argument("--audio", action="append", help="参考音频路径（可重复）")
    s_rw.add_argument("--first", help="首帧图路径")
    s_rw.add_argument("--last", help="尾帧图路径")
    s_rw.set_defaults(func=_cmd_rewrite)

    s_vid = sub.add_parser("video", help="在 Colab 上生成 MiniMax H3 音视频")
    s_vid.add_argument("--url", help="Colab trycloudflare 地址")
    s_vid.add_argument("--mode", choices=["ref", "frames", "text"], default="ref")
    s_vid.add_argument("--prompt", default="")
    s_vid.add_argument("--prompt-file")
    s_vid.add_argument("--rewrite", action="store_true", help="先用 Gemini/OpenAI 改写为 H3 规范英文提示词")
    s_vid.add_argument("--image", action="append", help="参考图片（可重复）")
    s_vid.add_argument("--video", action="append", help="参考视频（可重复）")
    s_vid.add_argument("--audio", action="append", help="参考音频（可重复）")
    s_vid.add_argument("--extend", help="要延伸的原视频路径（Ref 模式）")
    s_vid.add_argument("--first", help="首帧图片（frames 模式）")
    s_vid.add_argument("--last", help="尾帧图片（frames 模式）")
    s_vid.add_argument("--seconds", type=float, default=10)
    s_vid.add_argument("--aspect", default="16:9", choices=["auto", "16:9", "9:16", "1:1", "4:3", "3:4", "21:9"])
    s_vid.add_argument("--resolution", default="540p", choices=["480p", "540p", "720p"])
    s_vid.add_argument("--quality", action="store_true", help="12 步高质量模式（默认 8 步快速模式）")
    s_vid.add_argument("--intensity", default="off", choices=["off", "low", "mid", "high"])
    s_vid.add_argument("--lite", action="store_true", help="使用 6 步 Lite 原生工作流（仅需 37GB 核心模型）")
    s_vid.add_argument("--seed", type=int, default=-1)
    s_vid.add_argument("--out", help="另存为指定 mp4 路径")
    s_vid.add_argument("--timeout-min", type=int, default=40)
    s_vid.set_defaults(func=_cmd_video)

    s_img = sub.add_parser("image", help="在 Colab 上使用 P-H3-Image 生图或编辑图片")
    s_img.add_argument("--url", help="Colab trycloudflare 地址")
    s_img.add_argument("--prompt", default="")
    s_img.add_argument("--prompt-file")
    s_img.add_argument("--rewrite", action="store_true", help="先用 Gemini/OpenAI 改写为 P-H3-Image 规范提示词")
    s_img.add_argument("--image", action="append", help="参考/待编辑图片（最多 8 张，第 1 张为待编辑主图）")
    s_img.add_argument("--aspect", default="auto", choices=["auto", "16:9", "9:16", "1:1", "4:3", "3:4", "21:9"])
    s_img.add_argument("--size", default="1.3K", choices=["1K", "1.3K", "1.6K", "2K", "2.7K"])
    s_img.add_argument("--seed", type=int, default=-1)
    s_img.add_argument("--out", help="另存为指定 png 路径")
    s_img.add_argument("--timeout-min", type=int, default=20)
    s_img.set_defaults(func=_cmd_image)

    s_nb = sub.add_parser("build-notebook", help="重新生成 colab/H3_Colab_Worker.ipynb")
    s_nb.set_defaults(func=_cmd_build_notebook)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
