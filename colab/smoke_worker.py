#!/usr/bin/env python3
"""Read-only by default. --generate explicitly runs a small SD → H3 pipeline."""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from h3_studio import jobs
from h3_studio.cli import _wait_job
from h3_studio.comfy_client import COMFY, WebSocketMonitor
from h3_studio.config import load_config, temporary_worker_token


def _generate(url, caps, required):
    def pick(first, second):
        options = (second, first) if second in required else (first, second)
        return next((name for name in options if caps[name]), None)

    image_engine, video_engine = pick("sd15", "sdxl"), pick("lite", "enhanced")
    if not image_engine or not video_engine:
        raise RuntimeError("需要 SD 1.5 或 SDXL 默认模型，以及 Lite 或 Enhanced 视频工作流。未提交任务。")

    def submit_once(submit, params, timeout):
        queue = COMFY.get_queue(url)
        if queue.get("queue_running") != [] or queue.get("queue_pending") != []:
            raise RuntimeError("未确认队列空闲，本步未提交。")
        try:
            job = submit(dict(params, colab_url=url, seed=42))
        except Exception as exc:
            raise RuntimeError(f"提交未确认，请核对 ComfyUI 队列及历史记录，未自动重试。{exc}") from exc
        print(f"已提交 {job['engine']}，任务 ID {job['id']}。如中断可用 ./h3 resume 继续跟踪。", flush=True)
        result = _wait_job(job["id"], timeout_min=timeout)
        print(f"本地成品 {result['local_file']}", flush=True)
        return result

    print("即将消耗 GPU 算力，生成一张 SD 人物图和一段 4 秒 480p 参考视频。", flush=True)
    image = submit_once(jobs.submit_image_job, {
        "mode": "image", "engine": image_engine, "aspect": "3:4", "steps": 8,
        "prompt": "studio portrait of an adult traveler, blue jacket, short black hair, soft daylight",
    }, 20)
    asset = jobs.save_output_to_library(image["id"], character=True)
    submit_once(jobs.submit_video_job, {
        "mode": "ref", "engine": video_engine, "character_id": asset["id"], "tray": [{"id": asset["id"]}],
        "seconds": 4, "resolution": "480p", "aspect": "1:1", "fast": True,
        "prompt": "The traveler smiles and waves in a sunny park, medium shot, birds chirping.",
    }, 40)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False, description="默认只读检测 Colab 的 HTTP、WebSocket、模型和节点。")
    parser.add_argument("--url", help="默认使用本地已保存的 Colab 地址")
    parser.add_argument("--ask-token", action="store_true", help="从终端安全输入访问令牌，本次检测后丢弃")
    parser.add_argument("--generate", action="store_true", help="实际消耗 GPU，生成并保存一张 SD 图片和一段 4 秒 480p H3 视频")
    parser.add_argument("--require", choices=("sdxl", "sd15", "sd_image", "ph3_image", "lite", "enhanced",
                                              "motion_context", "seedvr2", "rife", "latentsync"), action="append", default=[],
                        help="要求可用的工作流（可重复指定）")
    args = parser.parse_args(argv)
    try:
        url = args.url if args.url is not None else load_config()["colab_url"]
        token = getpass.getpass("Colab 访问令牌：").strip() if args.ask_token else None
        if args.ask_token and not token:
            raise ValueError("访问令牌不能为空。")
        info = COMFY.check_connection(url, token=token)
        if not info["queue"]:
            raise RuntimeError("无法读取队列。")
        WebSocketMonitor().probe(info["url"], token=token)
        caps = info["capabilities"]
        print(f"HTTP / WebSocket 正常，ComfyUI {info['comfyui_version']}，GPU {info['gpu']}，"
              f"显存 {info['vram_total_gb']} GiB，SD 模型 {len(caps['sd_checkpoints'])} 个，"
              f"SD LoRA {len(caps['sd_loras'])} 个。")
        for note in info["advice"]:
            print(note)
        unavailable = [name for name in args.require if not caps[name]]
        for name in unavailable:
            print(f"{name} 缺少 {'、'.join(caps['missing'][name])}", file=sys.stderr)
        if unavailable:
            return 1
        if args.generate:
            with temporary_worker_token(info["url"], token):
                _generate(info["url"], caps, args.require)
        return 0
    except KeyboardInterrupt:
        print("已中断检测。如启动过生成，请先核对现有任务和远端队列。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"检测失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
