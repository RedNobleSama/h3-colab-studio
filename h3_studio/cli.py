"""Command-line interface for H3 Colab Studio."""
from __future__ import annotations

import argparse
import getpass
import json
import math
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image

from . import (__version__, action_logic, batch, cast_review, connection_checks, direction, drafts, enhance, jobs, lora_jobs, portable_videos, postprocess, project_package, projects,
               performance, reference_check, rewriter, sd, sound_prompt, storyboard)
from .comfy_client import COMFY, MONITOR
from .config import FPS, OUTPUTS_DIR, PROJECT_ROOT, load_config, save_config
from .jobs import add_asset_file, refresh_jobs, run_rewrite, submit_image_job, submit_video_job
from .media import detect_kind
from .server import run_server
from .storyboard import plan_frames


def _wait_job(job_id: str, timeout_min: int = 40) -> dict[str, Any]:
    t0 = time.monotonic()
    last_label = ""
    while True:
        current = refresh_jobs(job_id=job_id)
        job = next((j for j in current if j["id"] == job_id), None)
        if not job:
            raise RuntimeError(f"任务 {job_id} 不存在。")
        st = job["status"]
        if st == "done":
            return job
        if st == "review":
            number = job.get("segment_index", 0) + 1
            reason = job.get("review_message") or ""
            raise RuntimeError(f"任务 {job_id} 第 {number} 段已暂停等待审核。{reason}请在 Web 控制台（./h3 serve）"
                               "预览并确认继续或重拍。")
        if st == "cancelled":
            raise RuntimeError("任务已取消。")
        if st == "error":
            raise RuntimeError(f"生成失败：{job.get('error')}")
        prog = job.get("progress") or {}
        if job.get("sync_notice"):
            label = f"进度延迟，正在自动重试。{job['sync_notice']}"
        elif job.get("sync_error"):
            label = f"同步中断，正在重试。{job['sync_error']}"
        else:
            label = prog.get("label") or st
            if prog.get("percent") is not None:
                label += f" ({prog['percent']}%)"
            if prog.get("eta") is not None:
                label += f" 预计剩余 {prog['eta']} 秒"
        if label != last_label:
            print(f"  [{int(time.monotonic() - t0):>4}s] {label}", flush=True)
            last_label = label
        if time.monotonic() - t0 > timeout_min * 60:
            raise RuntimeError(f"等待任务超时。可运行 h3-studio resume {job_id} 继续跟踪。")
        time.sleep(3)


def _cmd_serve(args: argparse.Namespace) -> int:
    if args.save_host and not args.host:
        raise ValueError("保存监听地址时请同时指定 --host。")
    if args.url:
        save_config({"colab_url": args.url})
    run_server(host=args.host, port=args.port, save_host=args.save_host)
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    url = args.url if args.url is not None else load_config().get("colab_url", "")
    token = getpass.getpass("Colab 访问令牌：").strip() if args.ask_token else None
    if args.ask_token and not token:
        raise ValueError("访问令牌不能为空。")
    info = connection_checks.run(None, "设备检测", COMFY.check_connection, url, **({"token": token} if token else {}))
    if args.save and (args.url or token) and info.get("ok"):
        patch = {"colab_url": info["url"]}
        if token:
            patch["colab_token"] = token
        save_config(patch)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if info.get("ok") else 1


_PROFILE_LINKS = {"left": "左侧图", "right": "右侧图", "full": "全身图", "outfit": "服装图", "voice": "声音"}


def _add_profile_links(parser: argparse.ArgumentParser) -> None:
    for key, label in _PROFILE_LINKS.items():
        parser.add_argument(f"--{key}-id", metavar="ASSET_ID", help=f"{label}素材 ID，传 - 清除此项")
    parser.add_argument("--clear-links", action="store_true", help="先清空所有附图和声音绑定")


def _save_profile(asset_id: str, args: argparse.Namespace) -> None:
    updates = {key: getattr(args, f"{key}_id") for key in _PROFILE_LINKS}
    updates = {key: value.strip() for key, value in updates.items() if value is not None}
    if not updates and not args.clear_links:
        if args.action == "links":
            raise ValueError("请指定要更新的附图、声音或 --clear-links。")
        jobs.set_character_profile(asset_id, args.name, args.description)
        return
    if not all(updates.values()):
        raise ValueError("素材 ID 不能为空，清除绑定请传 -。")
    old = jobs.get_asset(asset_id).get("character_profile", {})
    if args.action == "links":
        if not old:
            raise ValueError("请先用 characters save 为主图建立人物档案。")
        name, description = old["name"], old.get("description", "")
    else:
        name, description = args.name, args.description
    views = {} if args.clear_links else dict(old.get("views", {}))
    voice = None if args.clear_links else old.get("voice_id")
    for key, value in updates.items():
        if key == "voice":
            voice = None if value == "-" else value
        elif value == "-":
            views.pop(key, None)
        else:
            views[key] = value
    jobs.set_character_profile(asset_id, name, description, views=views, voice_id=voice)


def _cmd_characters(args: argparse.Namespace) -> int:
    if args.action:
        if args.as_json or args.all_images or args.voices:
            raise ValueError("--json、--all 和 --voices 仅可用于列出素材。")
        asset_id = args.asset_id.strip()
        if args.action in ("save", "links"):
            _save_profile(asset_id, args)
            print(f"已保存人物档案，素材 ID 为 {asset_id}。")
        else:
            jobs.remove_character_profile(asset_id)
            print(f"已移除人物档案，图片素材 {asset_id} 仍保留在素材库中。")
        return 0

    rows = []
    for asset in jobs.list_assets():
        if args.voices:
            if asset.get("kind") == "audio":
                rows.append({"id": asset["id"], "filename": asset.get("name", "")})
            continue
        profile = asset.get("character_profile") or {}
        if asset.get("kind") != "image" or (not profile and not args.all_images):
            continue
        rows.append({
            "id": asset["id"], "name": profile.get("name", ""),
            "description": profile.get("description", ""), "filename": asset.get("name", ""),
            **{k: profile[k] for k in ("views", "voice_id") if k in profile},
        })
    if args.as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif rows:
        print("素材 ID\t音频文件" if args.voices else "素材 ID\t人物名称\t外观要点\t图片文件\t附图和声音")
        for row in rows:
            filename = "".join(ch if ch.isprintable() else " " for ch in row["filename"])
            if args.voices:
                print(f"{row['id']}\t{filename}")
                continue
            refs = {**row.get("views", {}), "voice": row.get("voice_id")}
            links = " ".join(f"{label}={refs[k]}" for k, label in _PROFILE_LINKS.items() if refs.get(k))
            print("\t".join((row["id"], row["name"] or "未建档", row["description"], filename, links)))
    elif args.voices:
        print("本地素材库中暂无音频。")
    elif args.all_images:
        print("本地素材库中暂无图片。")
    else:
        print("暂无已保存的人物档案。运行 h3-studio characters --all 查看本地图片的素材 ID。")
    return 0


def _read_segment_prompts(path: str, count: int) -> list[str]:
    try:
        entries = json.loads(Path(path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("--segment-prompts 文件必须是 UTF-8 JSON 字符串数组。") from exc
    if not isinstance(entries, list) or len(entries) != count:
        raise ValueError(f"--segment-prompts 需要包含 {count} 段提示词的 JSON 数组。")
    if any(not isinstance(entry, str) or not entry.strip() for entry in entries):
        raise ValueError("--segment-prompts 中的每一段都需要非空文本。")
    return [entry.strip() for entry in entries]


def _image_engine(args: argparse.Namespace) -> str:
    engine = args.engine or "h3_image"
    if engine in sd.SD_ENGINES and args.image:
        if len(args.image) > 1:
            raise ValueError("Stable Diffusion 图生图仅支持一张 --image 输入图。")
        if detect_kind(args.image[0]) != "image":
            raise ValueError("Stable Diffusion 的 --image 仅接受图片。")
    return engine


def _add_character_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--character", metavar="FILE",
                       help="ref 模式人物参考图（@图片1，其他 --image 排在全部人物后面）")
    group.add_argument("--character-job", metavar="JOB_ID",
                       help="将本地已完成的生图任务结果作为 ref 模式人物参考图（@图片1）")
    group.add_argument("--character-id", metavar="ASSET_ID",
                       help="使用素材库中的图片作为 ref 模式人物参考图（@图片1，可用 characters 查看 ID）")
    parser.add_argument("--co-lead-id", action="append", type=str.strip, metavar="ASSET_ID", default=[],
                        help="追加共同主角的图片 ID，排在配角之前，人物合计不超过三位")
    parser.add_argument("--co-star-id", action="append", type=str.strip, metavar="ASSET_ID", default=[],
                        help="补充一位已建档的配角，最多两位，依次占用 @图片2 和 @图片3")


def _character_id(args: argparse.Namespace) -> str | None:
    if args.character is None and args.character_job is None and args.character_id is None:
        if args.co_star_id or args.co_lead_id:
            raise ValueError("--co-lead-id 和 --co-star-id 需要先用 --character、--character-job 或 --character-id 指定主角。")
        return None
    if args.mode != "ref" or args.first is not None or args.last is not None:
        raise ValueError("人物参考仅支持 --mode ref，不能与 --first 或 --last 同用。")
    if any(detect_kind(path) != "image" for path in args.image or []):
        raise ValueError("--image 仅接受图片，其他素材请使用 --video 或 --audio。")
    others = args.co_lead_id + args.co_star_id
    if len(others) > 2 or len(set(others)) != len(others):
        raise ValueError("--co-lead-id 和 --co-star-id 合计最多指定两位不同的人物。")
    for aid in args.co_lead_id:
        if not aid or jobs._library_image_path(jobs.get_asset(aid)) is None:
            raise ValueError("--co-lead-id 需要本地图片素材 ID。")
    for aid in args.co_star_id:
        asset = jobs.get_asset(aid)
        if not asset.get("character_profile") or jobs._library_image_path(asset) is None:
            raise ValueError("--co-star-id 需要已建档的人物图片素材 ID。")
    if args.character_id is not None:
        asset_id = args.character_id.strip()
        if not asset_id:
            raise ValueError("--character-id 需要本地图片素材 ID。")
        if jobs._library_image_path(jobs.get_asset(asset_id)) is None:
            raise ValueError("--character-id 仅接受本地素材库中存在的图片。")
        return asset_id
    if args.character_job is not None:
        job_id = args.character_job.strip()
        if not job_id:
            raise ValueError("--character-job 需要本地已完成的生图任务 ID。")
        return jobs.save_output_to_library(job_id, character=True)["id"]
    if detect_kind(args.character) != "image":
        raise ValueError("--character 仅接受人物图片。")
    path = Path(args.character)
    # Check the content before copying a mislabeled video or corrupt file into the library.
    if path.is_file():
        try:
            with Image.open(path) as image:
                image.verify()
        except (OSError, SyntaxError) as exc:
            raise ValueError(f"--character 需要可读取的图片文件：{path}") from exc
    return add_asset_file(path)["id"]


def _add_continuity_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--sound-mode", choices=sound_prompt.MODES,
                        help="视频声音，默认 clean 轻环境声，speech 对白优先，mute 静音，original 保留模型原声")
    parser.add_argument("--no-action-logic", dest="action_logic", action="store_false", help="关闭视频动作与物体提示")
    parser.add_argument("--action-notes", default="", help="全片的动作要求，如接收位置、物体归属，最多 300 字")
    parser.add_argument("--long-take", action="store_true", help="分段采用连续长镜头提示，保持动作和运镜方向")
    parser.add_argument("--continuity-notes", default="", help="全片共用的服装、场景和道具等连续性要求，最多 500 字")


def _build_request(args: argparse.Namespace) -> dict[str, Any]:
    """Keep the same media order and timing for rewrite and generation."""
    req: dict[str, Any] = {"mode": args.mode, "seconds": args.seconds, "tray": []}
    if args.mode == "image":
        req["engine"] = _image_engine(args)
        if req["engine"] in sd.SD_ENGINES and (args.video or args.audio or args.extend or args.first or args.last):
            raise ValueError("Stable Diffusion 改写仅支持文本和可选的 --image 输入图。")
    elif getattr(args, "engine", None):
        raise ValueError("--engine 仅适用于 --mode image 的生图提示词改写。")
    prompt_path = getattr(args, "segment_prompts", None)
    if args.mode != "image":
        req.update(action_logic.options(vars(args)))
        req["sound_mode"] = args.sound_mode or "clean"
    elif args.sound_mode:
        raise ValueError("--sound-mode 仅用于视频。")
    elif args.action_notes or not args.action_logic:
        raise ValueError("动作逻辑仅用于视频。")
    req.update(storyboard.continuity_options(vars(args)))
    for flag in ("review", "review_on_warning", "auto_direct"):
        if getattr(args, flag, False):
            req[flag] = True
    if getattr(args, "review_on_unchecked", False):
        req.update(review_on_warning=True, review_on_unchecked=True)
    if not (args.segmented or prompt_path is not None):
        jobs._segmented(req)  # Reject incompatible flags before importing any files.
    if args.segmented or prompt_path is not None:
        if args.mode not in ("ref", "text", "frames") or getattr(args, "lite", False):
            raise ValueError("分段生成需要增强引擎，支持 ref、text 和 frames。")
        if args.mode == "frames":
            if not (args.first or args.last) or args.image or args.video or args.audio or args.extend:
                raise ValueError("首尾帧分段请使用 --first 或 --last，不能混用参考素材或延伸原片。")
        elif args.first or args.last:
            raise ValueError("指定首帧或尾帧时请使用 --mode frames。")
        if args.mode == "text" and (args.image or args.video or args.audio or args.extend):
            raise ValueError("指定参考素材或延伸原片时请使用 --mode ref。")
        frames = plan_frames(args.seconds)
        req["segmented"] = True
        if req.get("auto_direct") and not (args.check_only or args.check_actions):
            target = direction.director_target(load_config())
            req["director_consent"] = target
            print(f"已启用 AI 导演。每次衔接会向 {target.get('base_url', 'Gemini')} 的 {target['model']} "
                  f"发送剪辑点附近 3 帧、相邻分镜、动作和连续性要求。预计最多另调用 {len(frames)-1} 次，可能计费。", flush=True)
        if prompt_path is not None:
            if args.rewrite:
                raise ValueError("--segment-prompts 和 --rewrite 只能选择一个。")
            req["segment_prompts"] = _read_segment_prompts(prompt_path, len(frames))

    if getattr(args, "extract_dialogue", False) and (
            args.mode != "ref" or args.check_actions or not (args.character_id or args.character or args.character_job)
            or (req.get("segmented") and not prompt_path)):
        raise ValueError("--extract-dialogue 需要 ref 人物图和台词原文，分段时请传 --segment-prompts。仅核对时配合 --check-only。")
    if getattr(args, "shot_cast", None):
        if (args.mode != "ref" or not (args.character_id or args.character or args.character_job)
                or (req.get("segmented") and not prompt_path)):
            raise ValueError("--shot-cast 需要 ref 人物图。分段时请同时提供 --segment-prompts。")
        try:
            program = json.loads(Path(args.shot_cast).read_text(encoding="utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise ValueError("--shot-cast 请提供 UTF-8 JSON 出场表。") from exc
        count = len(frames) if req.get("segmented") else 1
        req["shot_cast"] = performance.plan(program, count, 1 + len(args.co_lead_id) + len(args.co_star_id))

    if getattr(args, "compare_cast", False) and (getattr(args, "action_retries", None) is None
            or args.mode != "ref" or not (args.character_id or args.character or args.character_job)):
        raise ValueError("--compare-cast 需要参考生视频、人物主图，并启用 --auto-check-actions 或 --auto-repair-actions。")
    if getattr(args, "action_retries", None) is not None:
        if not req["action_logic"] or args.check_only or args.check_actions:
            raise ValueError("自动检查需要启用动作逻辑，不能与本机检查同时使用。")
        target = direction.director_target(load_config())
        count = len(frames) if req.get("segmented") else 1
        limit = args.action_retries
        req["action_review_consent"] = dict(approved=True, target=target, shots=count, limit=limit)
        if count == 1 and limit:
            print("本次只拍一个镜头，自动重拍会重新生成全部新增画面。", flush=True)
        print(f"将向 {target.get('base_url', 'Gemini')} 的 {target['model']} 自动发送每段最多 10 帧、"
              f"时间和本段拍摄要求。最多检查 {count*(limit+1)} 次，每段最多自动重拍 {limit} 次，"
              f"共最多新增 {count*limit} 次 GPU 生成，可能计费。", flush=True)

    req["prompt"] = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else args.prompt
    if getattr(args, "check_actions", False):
        return req  # Text only. Do not import any supplied files or read worker settings.
    if args.cmd == "rewrite":
        if args.from_scratch:
            req.update(from_scratch=True, consent=True)
        elif not req["prompt"].strip() or (args.with_negative and not rewriter.strip_sd_references(req["prompt"])):
            raise ValueError("请用 --prompt 或 --prompt-file 提供描述。若要让 AI 从零构思，请明确指定 --from-scratch。")
    character_id = _character_id(args)
    if character_id:
        others = args.co_lead_id + args.co_star_id
        if character_id in others:
            raise ValueError("不能重复使用同一个人物。")
        req["character_id"] = character_id
        req["tray"].append({"id": character_id})
        if others:
            req["co_star_ids"] = others
            req["tray"].extend({"id": aid} for aid in others)
        if args.co_lead_id:
            req["cast_roles"] = [{"role": "lead"} for _ in range(1 + len(args.co_lead_id))]
            req["cast_roles"].extend({"role": "support"} for _ in args.co_star_id)
    for paths in (args.image, args.video, args.audio):
        for path in paths or []:
            req["tray"].append({"id": add_asset_file(Path(path))["id"]})
    if args.extend:
        req["tray"].append({"id": add_asset_file(Path(args.extend))["id"], "extend": True})
    if args.first:
        req["first_id"] = add_asset_file(Path(args.first))["id"]
    if args.last:
        req["last_id"] = add_asset_file(Path(args.last))["id"]
    return req


def _cmd_rewrite(args: argparse.Namespace) -> int:
    if args.with_negative and (args.mode != "image" or args.engine not in sd.SD_ENGINES):
        raise ValueError("--with-negative 仅适用于 --mode image 且 --engine 为 sdxl 或 sd15。")
    req = _build_request(args)
    if args.with_negative:
        rw = jobs.prompt_config(load_config(), req)["rewriter"]
        req.update(kind="pair", consent=True, expected_provider=rw["provider"],
                   expected_model=rw[rw["provider"]].get("model"), expected_url=rw["openai"]["base_url"])
        pair = drafts.generate(req)
        print(json.dumps({k: pair[k] for k in ("prompt", "negative_prompt")}, ensure_ascii=False, indent=2))
        return 0
    res = run_rewrite(req)
    if args.segmented:
        print(json.dumps([s["prompt"] for s in res["segments"]], ensure_ascii=False, indent=2))
    else:
        print(res["prompt"])
    return 0


def _monitor(job: dict[str, Any]) -> None:
    if job.get("colab_url") and not MONITOR.is_alive():
        MONITOR.start_for_job(job["colab_url"])


def _submit(req: dict[str, Any], url: str | None) -> dict[str, Any]:
    if url is not None:
        req["colab_url"] = url
    submit = submit_image_job if req["mode"] == "image" else submit_video_job
    job = submit(req)
    if url:
        try:
            save_config({"colab_url": job["colab_url"]})
        except OSError as exc:
            print(f"任务已提交，保存默认 Colab 地址失败：{exc}", file=sys.stderr)
    _monitor(job)
    return job


def _finish(job: dict[str, Any], args: argparse.Namespace) -> int:
    segments = len(job.get("segments") or [])
    passes = 1 + (job.get("action_review") or {}).get("limit", 0)
    default = {"image": 20, "training": 120}.get(job.get("mode"), 40 * max(1, segments) * passes)
    if job.get("status") != "done":
        job = _wait_job(job["id"], timeout_min=args.timeout_min or default)
    src = OUTPUTS_DIR / job["local_file"]
    if not src.is_file():
        raise RuntimeError(f"本地成品文件不存在：{src}")
    dest = Path(args.out).resolve() if args.out else src
    if dest != src:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if job.get("mode") == "enhance":
            # An --out argument must never overwrite the original, even on resume.
            with src.open("rb") as original, dest.open("xb") as result:
                shutil.copyfileobj(original, result)
        else:
            shutil.copy2(src, dest)
    print(f"[DONE] {dest}")
    if policy := job.get("action_review"):
        print(f"AI 动作检查 {sum(policy['checks'])} 次，自动重拍 {sum(policy['retakes'])} 次。")
    if job.get("mode") == "training":
        print(f"SD LoRA 文件 {job['lora_name']}，触发词 {job['trigger']}。")
        if job.get("drive_saved"):
            print("已备份到 Google Drive。")
        if job.get("warning"):
            print(job["warning"], file=sys.stderr)
    return 0


def _read_training_set(path: Path) -> list[dict[str, str]]:
    if not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError("--dataset 需要不超过 1 MiB 的本地 JSON 文件。")
    try:
        items = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("--dataset 需要 UTF-8 JSON 数组。") from exc
    if not isinstance(items, list) or not 2 <= len(items) <= 32:
        raise ValueError("--dataset 需要 2–32 个图片素材条目。")
    for i, item in enumerate(items, 1):
        if (not isinstance(item, dict) or set(item) - {"id", "caption"}
                or not isinstance(item.get("id"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", item["id"])
                or not isinstance(item.get("caption", ""), str)):
            raise ValueError(f"--dataset 第 {i} 项仅接受素材库图片 id 和可选的 caption 文本。")
    return items


def _cmd_lora(args: argparse.Namespace) -> int:
    url = args.url if args.url is not None else load_config().get("colab_url", "")
    if not url.strip():
        raise ValueError("请先用 ./h3 check --url 地址 --ask-token --save 保存 Colab 地址和口令。")
    req = {"colab_url": url.strip()}
    if args.action == "check":
        print(json.dumps(lora_jobs.check(req), ensure_ascii=False, indent=2))
        return 0
    if args.action == "install":
        name = lora_jobs.install(dict(req, job_id=args.job_id))
        print(f"已安装 LoRA，生图时可用 --lora-name {name}")
        return 0

    req["images"] = _read_training_set(args.dataset)
    for key in ("name", "trigger", "engine", "checkpoint", "character_id", "seed", "steps",
                "rank", "learning_rate", "backup", "consent"):
        value = getattr(args, key)
        if value is not None:
            req[key] = value
    job = lora_jobs.submit(req)
    print(f"已提交 LoRA 训练 job_id={job['id']}，共 {len(req['images'])} 张图片。", flush=True)
    if args.no_wait:
        print(f"请保持 Colab 运行，使用 ./h3 resume {job['id']} 继续跟踪并下载模型。")
        return 0
    _monitor(job)
    return _finish(job, args)


def _cmd_enhance(args: argparse.Namespace) -> int:
    if not (args.upscale or args.rife or args.latentsync):
        raise ValueError("请至少选择 --upscale、--rife 或 --latentsync。")
    if (args.audio or args.audio_id) and not args.latentsync:
        raise ValueError("使用新配音需要 --latentsync。")
    if args.out and Path(args.out).exists():
        raise ValueError("输出文件已存在，请为增强成片选择新路径。")
    url = jobs._target_url({"colab_url": args.url} if args.url is not None else {}, load_config())
    req = dict(colab_url=url, seedvr2=bool(args.upscale), resolution=args.upscale or 1080,
               rife=args.rife, latentsync=args.latentsync)
    for path, kind in ((args.video, "video"), (args.audio, "audio")):
        if path and (not path.is_file() or detect_kind(path.name) != kind):
            raise ValueError(f"请检查文件路径和媒体类型：{path}")
    if args.job_id:
        req["source_job_id"] = args.job_id
    else:
        req["video_id"] = add_asset_file(args.video)["id"] if args.video else args.video_id
    if args.audio or args.audio_id:
        req["audio_id"] = add_asset_file(args.audio)["id"] if args.audio else args.audio_id
    job = enhance.submit(req)
    print(f"已提交 AI 视频增强 job_id={job['id']}，目标 {job['width']}×{job['height']}，"
          f"{job['fps']:.3g} fps。", flush=True)
    if args.no_wait:
        print(f"使用 ./h3 resume {job['id']} 继续跟踪并下载成片。")
        return 0
    _monitor(job)
    return _finish(job, args)


def _cmd_video(args: argparse.Namespace) -> int:
    if args.check_actions and (args.check_only or args.rewrite or args.auto_direct):
        raise ValueError("--check-actions 仅在本机检查文字，不能同时启用素材核对、改写或 AI 导演。")
    if args.check_only and args.mode != "ref":
        raise ValueError("--check-only 用于核对参考视频素材，请使用 --mode ref。")
    req = _build_request(args)
    if args.check_actions:
        prompts = req.get("segment_prompts") or [req["prompt"]]
        if not all(p.strip() for p in prompts):
            raise ValueError("请先提供视频描述或分镜。")
        if "shot_cast" in req:
            prompts = [action_logic.add_visual_cues(p, [r.get("action", "") for r in shot or []])
                       for p, shot in zip(prompts, req["shot_cast"])]
        print(json.dumps(action_logic.preview(dict(req, prompts=prompts)), ensure_ascii=False, indent=2))
        return 0
    req.update(
        aspect=args.aspect, resolution=args.resolution, fast=not args.quality,
        intensity=args.intensity, engine="lite" if args.lite else "enhanced", seed=args.seed,
    )
    local = None
    if getattr(args, "extract_dialogue", False):
        local = drafts.extract_dialogue(req)
        req["shot_cast"] = local["shot_cast"]
    if args.check_only:
        report = reference_check.inspect(req)
        if local:
            report.update(local)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if local:
        print(f"已在本机提取 {len(local['filled'])} 段原话，保留未说话的人物。", flush=True)
        if local["unclear"]:
            print("说话人不明确，已跳过第 " + "、".join(map(str, local["unclear"])) + " 段。", flush=True)
    if args.rewrite:
        print("正在使用外部 LLM 规划分镜..." if args.segmented else "正在改写 H3 提示词...", flush=True)
        rw = run_rewrite(req)
        if args.segmented:
            req["segment_prompts"] = [s["prompt"] for s in rw["segments"]]
            if rw.get("shot_states"):
                req["shot_states"] = rw["shot_states"]
            if rw.get("shot_actions"):
                req["shot_actions"] = rw["shot_actions"]
            if rw.get("shot_cast"):
                req["shot_cast"] = rw["shot_cast"]
            if rw.get("cast_warning"):
                print(rw["cast_warning"], flush=True)
            if rw.get("action_warning"):
                print(rw["action_warning"], flush=True)
            if rw.get("state_warning"):
                print(rw["state_warning"], flush=True)
        else:
            req["final_prompt"] = rw["prompt"]
        print(f"改写完成 ({rw['provider']}, {rw['seconds_used']}s)", flush=True)

    if getattr(args, "compare_cast", False):
        approval = req["action_review_consent"]
        rows = cast_review.bindings(req, list(range(approval["shots"])))
        approval["portraits"] = rows
        for i, row in enumerate(rows, 1):
            people = "、".join(str(p["subject"]) for p in row)
            print(f"看图服务第 {i} 段另附人物 {people} 的主图缩略图。" if people else f"第 {i} 段不附人物图。", flush=True)

    print("上传素材并提交至 Colab GPU...", flush=True)
    job = _submit(req, args.url)
    parts = len(job.get("segments") or [])
    detail = f", 共 {parts} 段" if parts else ""
    print(f"已入队 job_id={job['id']} ({job['task']}, {job['width']}x{job['height']}, "
          f"{job['seconds']}s, seed={job['seed']}{detail})", flush=True)
    return _finish(job, args)


def _cmd_image(args: argparse.Namespace) -> int:
    engine = _image_engine(args)
    label = sd.LABELS.get(engine, "MiniMax-H3-Image")
    req: dict[str, Any] = {"mode": "image", "engine": engine, "aspect": args.aspect, "seed": args.seed}
    sd_keys = ("checkpoint", "negative_prompt", "steps", "cfg", "denoise", "lora_name", "lora_strength",
               "style_lora_name", "style_lora_strength")
    params = {key: getattr(args, key) for key in sd_keys if getattr(args, key) is not None}
    if engine in sd.SD_ENGINES:
        if args.size is not None:
            raise ValueError("--size 仅适用于 MiniMax-H3-Image，SD 自动按模型和 --aspect 选择尺寸。")
        req.update(params)
        sd.options(req, has_image=bool(args.image))
    else:
        if params:
            flags = ", ".join("--" + key.replace("_", "-") for key in params)
            raise ValueError(f"{flags} 仅适用于 --engine sdxl 或 sd15。")
        req["image_size"] = args.size or "1.3K"
    if args.compare_loras:
        sd.comparison_prefix(req)
        if args.out:
            raise ValueError("同种子对照会保存两张图，请省略单文件选项 --out。")
        if args.seed >= 2**53:
            raise ValueError("同种子对照的种子不能超过 9007199254740991。")
        req.update(compare_loras=True, count=2)
    req["prompt"] = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else args.prompt
    req["tray"] = [{"id": add_asset_file(Path(p))["id"]} for p in (args.image or [])]
    if args.rewrite:
        print(f"正在改写 {label} 提示词...", flush=True)
        rw = run_rewrite(req)
        req["final_prompt"] = rw["prompt"]
        print(f"改写完成 ({rw['provider']}, {rw['seconds_used']}s)", flush=True)

    if args.compare_loras:
        if args.url is not None:
            req["colab_url"] = args.url
        print(f"将向 Colab {label} 提交同种子对照，生成 2 张图片。", flush=True)
        result = batch.submit_images(req)
        if args.url:
            try:
                save_config({"colab_url": result["job"]["colab_url"]})
            except OSError:
                print("对照已提交，保存默认 Colab 地址失败。", file=sys.stderr)
        for job in result["jobs"]:
            print(f"已入队 {job['lora_variant']} job_id={job['id']} seed={job['seed']}", flush=True)
        if result.get("batch_error"):
            print(result["batch_error"], file=sys.stderr)
        _monitor(result["job"])
        for job in result["jobs"]:
            _finish(job, args)
        return int(bool(result.get("batch_error")))
    print(f"提交至 Colab {label}...", flush=True)
    job = _submit(req, args.url)
    print(f"已入队 job_id={job['id']} ({job['task']}, {job['width']}x{job['height']}, seed={job['seed']})", flush=True)
    return _finish(job, args)


def _cmd_resume(args: argparse.Namespace) -> int:
    if args.url is not None and not (args.retry or args.locate):
        raise ValueError("切换算力地址需要指定 --retry 或 --locate，单独跟踪任务请省略 --url。")
    if args.url is not None and not args.url.strip():
        raise ValueError("--url 需要填写有效的 Colab 地址。")
    job = jobs._get_job(args.job_id)
    if action := job.get("action_review"):
        if not action.get("disabled") and job["status"] not in ("done", "review"):
            print(f"原任务已授权向 {action['target']['model']} 发送抽帧和本段要求，"
                  f"每段最多自动重拍 {action['limit']} 次，可能计费。", flush=True)
    if args.locate:
        if job.get("segments") and not job.get("review") and not job.get("stop_after_segment"):
            print("找到原任务后将按原计划自动生成剩余分段。", flush=True)
        job = jobs.locate_job(args.job_id, colab_url=args.url)
        print("已找到原任务，继续跟踪。", flush=True)
    elif args.retry and job["status"] != "review":
        if job.get("segments") and job.get("retry_stage") not in ("join", "review"):
            print("重试将保留已保存片段。继续生成会使用 GPU 算力，原运行时可能仍在执行。", flush=True)
        jobs.retry_job(args.job_id, colab_url=args.url)
        job = jobs._get_job(args.job_id)
    elif job["status"] == "error":
        if job.get("submission_id"):
            hint = "可先使用 --locate 查找原任务。"
        else:
            hint = "如需重试，请显式指定 --retry。" if job.get("segments") or job.get("remote_output") else "请重新提交生成任务。"
        raise RuntimeError(f"任务失败：{job.get('error')}。{hint}")
    if job["status"] not in ("done", "error", "cancelled", "review"):
        _monitor(job)
        print(f"继续跟踪 job_id={args.job_id}", flush=True)
    return _finish(job, args)


def _timeout_minutes(value: str) -> int:
    minutes = int(value)
    if minutes <= 0:
        raise argparse.ArgumentTypeError("超时时间必须为正整数分钟。")
    return minutes


def _edit_clip(value: str) -> tuple[str, str, int, int | None]:
    parts = value.split(":")
    if (len(parts) not in (2, 4) or parts[0] not in ("asset", "job")
            or not re.fullmatch(r"[A-Za-z0-9_-]+", parts[1])):
        raise argparse.ArgumentTypeError("请使用 asset:ID 或 job:ID，可在末尾加 :起始秒:结束秒。")
    if len(parts) == 2:
        return parts[0], parts[1], 0, None
    try:
        first, last = map(float, parts[2:])
        # Match Math.round on non-negative browser selections, including half frames.
        start, end = math.floor(first * FPS + 0.5), math.floor(last * FPS + 0.5)
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError("起始秒和结束秒必须是有限数字。") from None
    if first < 0 or end <= start:
        raise argparse.ArgumentTypeError("起始秒不能为负，取整后须保留至少一帧。")
    return parts[0], parts[1], start, end


def _cmd_edit(args: argparse.Namespace) -> int:
    from . import editing

    if args.action == "list":
        result = [dict(item, ref=f"{item['source']}:{item['id']}") for item in editing.sources()]
    else:
        if args.project_id is not None and not args.project_id.strip():
            raise ValueError("--project-id 不能为空。")
        try:
            muted = {int(index) for index in args.mute}
        except ValueError:
            raise ValueError("--mute 请填写片段序号，从 1 开始。") from None
        if any(index < 1 or index > len(args.clip) for index in muted):
            raise ValueError(f"--mute 片段序号须在 1 到 {len(args.clip)} 之间。")
        prepared = {}
        clips = []
        for index, (source, item_id, start, end) in enumerate(args.clip, 1):
            key = (source, item_id)
            if key not in prepared:
                prepared[key] = editing.prepare({"source": source, "id": item_id})
            info = prepared[key]
            if end is None:
                end = info["frames"]
            elif end > info["frames"]:
                raise ValueError(f"第 {index} 段的结束时间超出原视频时长。")
            clips.append(dict(source=source, id=item_id, start=start, end=end,
                              muted=index in muted, stamp=info["stamp"]))
        request = dict(clips=clips, canvas=args.canvas, fit=args.fit, subtitles=args.subtitles, title=args.title)
        if args.project_id is not None:
            request["project_id"] = args.project_id
        result = editing.export_video(request)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_projects(args: argparse.Namespace) -> int:
    if args.action == "list":
        result = projects.summaries()
    elif args.action == "videos":
        projects.read(args.project_id)
        result = portable_videos.choices(args.project_id)
    elif args.action == "edit-versions":
        result = project_package.version_choices(args.project_id)
    elif args.action == "export":
        record = projects.read(args.project_id)
        video_ids = args.video_ids or []
        if args.all_videos:
            video_ids = [item["id"] for item in portable_videos.choices(args.project_id)]
        record.update(project_id=args.project_id, video_ids=video_ids, include_drafts=args.include_drafts,
                      omit_sd_recipes=args.omit_sd_recipes)
        if args.with_edit:
            # The saved timeline may add source videos beyond the explicit selection.
            record["include_edit"] = True
            if args.with_edit_versions:
                choices = project_package.version_choices(args.project_id)
                if not choices:
                    raise ValueError("没有可携带的命名剪辑版本。请先在本地剪辑的版本历史中命名。")
                record["edit_versions"] = [item["revision"] for item in choices]
            elif args.edit_version:
                record["edit_versions"] = args.edit_version
            plan = project_package.plan(record)
            record = dict(record, stamp=plan["stamp"])
        if args.manifest_only:
            record["include"] = []
        try:
            output = args.path.open("xb")
        except FileExistsError:
            raise ValueError("目标文件已存在，请另选备份文件名。") from None
        try:
            with output:
                project_package.export(record, output)
        except BaseException:
            args.path.unlink(missing_ok=True)
            raise
        result = {"path": str(args.path), "size": args.path.stat().st_size}
        if args.with_edit:
            result.update(video_count=len(plan["videos"]), edit=plan["edit"])
            if "edit_versions" in plan:
                result["edit_versions"] = plan["edit_versions"]
        elif args.all_videos or video_ids:
            result["video_count"] = len(video_ids)
    else:
        with args.path.open("rb") as source:
            if args.action == "inspect":
                result = project_package.inspect(source)
            else:
                project = project_package.restore(source, name=args.name)
                result = {key: project[key] for key in ("id", "name", "revision")}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_build_notebook(_args: argparse.Namespace) -> int:
    sys.path.insert(0, str(PROJECT_ROOT / "colab"))
    import build_notebook  # type: ignore

    out = build_notebook.build()
    print(f"[OK] Built {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="h3-studio", description="H3 Colab Studio — 本地控制台与 CLI（Colab GPU 算力）")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}", help="查看当前工作台版本")
    sub = p.add_subparsers(dest="cmd", required=True)

    edit = sub.add_parser("edit", help="在本地裁剪、拼接素材视频和已完成的成片")
    edit.set_defaults(func=_cmd_edit)
    edits = edit.add_subparsers(dest="action", required=True)
    edits.add_parser("list", help="列出可剪辑的视频，ref 可直接传给 --clip")
    export = edits.add_parser("export", allow_abbrev=False, help="按 --clip 顺序导出新成片",
                              description="用 edit list 查看来源。最多 16 段，总时长不超过 10 分钟。"
                                          f"截取范围按 {FPS} 帧/秒取整，包含起始帧，排除结束帧。",
                              epilog="./h3 edit export --clip asset:abc --clip job:xyz:1.5:5 --mute 2")
    export.add_argument("--clip", action="append", type=_edit_clip, required=True, metavar="REF",
                        help="asset:ID 或 job:ID，默认使用全片。可加 :起始秒:结束秒，可重复指定")
    export.add_argument("--mute", action="append", default=[], metavar="N", help="将第 N 段静音，从 1 开始，可重复指定")
    export.add_argument("--canvas", choices=postprocess.CANVASES, default="original", help="画布尺寸，默认沿用首段")
    export.add_argument("--fit", choices=("contain", "cover"), default="contain", help="保留完整画面（默认）或裁切铺满")
    export.add_argument("--no-subtitles", dest="subtitles", action="store_false", help="跳过合并外挂字幕")
    export.add_argument("--title", default="", help="成片标题")
    export.add_argument("--project-id", help="将成片归入指定项目，默认不关联项目")

    portable = sub.add_parser("projects", help="列出本地项目，备份或还原项目包")
    portable.set_defaults(func=_cmd_projects)
    actions = portable.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="列出项目名称及 ID")
    videos = actions.add_parser("videos", help="列出本项目可打包的成片，显示任务 ID、字幕和后期草稿状态")
    videos.add_argument("project_id", metavar="PROJECT_ID")
    versions = actions.add_parser("edit-versions", help="列出可备份的命名剪辑版本和本机版本编号")
    versions.add_argument("project_id", metavar="PROJECT_ID")
    pack = actions.add_parser("export", allow_abbrev=False, help="将已保存项目导出为 ZIP，默认含引用原文件，成片按需选入",
                              description="默认导出已保存的创作草稿及其引用素材。选入成片时会同时导出该视频的字幕、后期草稿和关联音频。")
    pack.add_argument("project_id", metavar="PROJECT_ID")
    pack.add_argument("path", type=Path, metavar="PATH")
    contents = pack.add_mutually_exclusive_group()
    contents.add_argument("--manifest-only", action="store_true", help="只存草稿和素材清单，还原时须能在本机找到相同素材")
    contents.add_argument("--video", dest="video_ids", action="append", metavar="JOB_ID",
                          help="按任务 ID 选入成片，可重复指定。用 projects videos 查看可选成片")
    contents.add_argument("--all-videos", action="store_true", help="选入本项目全部可导出的本地成片")
    pack.add_argument("--with-edit", action="store_true",
                      help="带上已保存的剪辑草稿和所用的完整原视频，可能包含未使用的画面及其他项目的成片。"
                           "可与 --video 或 --all-videos 合用，与 --manifest-only 互斥")
    history = pack.add_mutually_exclusive_group()
    history.add_argument("--with-edit-versions", action="store_true",
                         help="带上当前剪辑、全部命名版本和所用完整原视频。未命名的旧版本不会加入")
    history.add_argument("--edit-version", type=int, action="append", metavar="REVISION",
                         help="带上当前剪辑和指定的命名版本及完整原片。可重复使用，编号见 projects edit-versions")
    pack.add_argument("--without-post-drafts", dest="include_drafts", action="store_false",
                      help="省略所选成片的后期草稿及其专用音频，保留随成片保存的字幕")
    pack.add_argument("--omit-sd-recipes", action="store_true", help="省略素材的 SD 配方和仅被配方使用的底图")
    inspect = actions.add_parser("inspect", help="检查项目包，预览成片及新增、复用与缺失的素材")
    inspect.add_argument("path", type=Path)
    unpack = actions.add_parser("import", help="将 ZIP 还原为一个新项目")
    unpack.add_argument("path", type=Path)
    unpack.add_argument("--name", help="导入后的项目名称")

    s_serve = sub.add_parser("serve", help="启动本地 Web 控制台")
    s_serve.add_argument("--host", help="本次监听地址。未保存时默认 127.0.0.1，0.0.0.0 监听所有 IPv4 网卡")
    s_serve.add_argument("--save-host", action="store_true", help="成功监听后在当前数据目录记住 --host，供下次启动使用")
    s_serve.add_argument("--port", type=int, default=8190, help="本次端口，默认 8190")
    s_serve.add_argument("--url", help="可选：启动时更新 Colab ComfyUI 链接")
    s_serve.set_defaults(func=_cmd_serve)

    s_check = sub.add_parser("check", help="测试 Colab ComfyUI 连接并检查 GPU/模型能力")
    s_check.add_argument("--url", help="Colab trycloudflare 地址（省略则使用已保存地址）")
    s_check.add_argument("--ask-token", action="store_true", help="从终端输入访问令牌，不写入命令行历史")
    s_check.add_argument("--save", action="store_true", help="检测成功后保存算力地址和本次输入的令牌")
    s_check.set_defaults(func=_cmd_check)

    lora = sub.add_parser("lora", help="检测、训练或安装 SD 人物 LoRA")
    lora.set_defaults(func=_cmd_lora)
    modes = lora.add_subparsers(dest="action", required=True)
    inspect = modes.add_parser("check", help="检查训练节点、基础模型和 Drive 备份选项")
    install = modes.add_parser("install", help="将已下载的训练成品安装到当前 Colab")
    install.add_argument("job_id", metavar="JOB_ID", help="本地训练任务 ID")
    train = modes.add_parser("train", allow_abbrev=False, help="上传已选图片并使用 Colab GPU 训练人物 LoRA")
    for command in (inspect, install, train):
        command.add_argument("--url", help="已在本机保存口令的 Colab 地址，省略使用默认地址")
    train.add_argument("--dataset", required=True, type=Path, help='训练图 JSON 数组文件，每项为 {"id":"素材ID","caption":"可选说明"}')
    train.add_argument("--engine", required=True, choices=sd.SD_ENGINES, help="训练基础模型系列")
    train.add_argument("--name", required=True, help="模型名称，限 1–48 个英文字母、数字、下划线或连字符")
    train.add_argument("--trigger", required=True, help="人物触发词，自动加入每张图片的训练说明")
    train.add_argument("--consent", required=True, action="store_true",
                       help="确认有权使用所选图片并同意上传到 Colab 训练，将消耗 GPU 算力")
    train.add_argument("--character-id", help="关联已建档人物，数据集需包含该主图 ID")
    train.add_argument("--checkpoint", help="同系列 SD 模型在 models/checkpoints 下的相对路径")
    train.add_argument("--backup", action="store_true", help="将模型备份到 Google Drive，需在 ② 勾选 USE_DRIVE_LORAS")
    train.add_argument("--rank", type=int, choices=(4, 8, 16, 32), default=8, help="LoRA 秩（默认 8）")
    train.add_argument("--steps", type=int, default=300, help="训练步数（10–2000，默认 300）")
    train.add_argument("--learning-rate", type=float, default=0.0001, help="学习率（默认 0.0001）")
    train.add_argument("--seed", type=int, default=-1, help="训练种子（默认 -1 随机）")
    train.add_argument("--timeout-min", type=_timeout_minutes, help="等待时间（分钟，默认 120）")
    output = train.add_mutually_exclusive_group()
    output.add_argument("--out", help="下载后另存为指定 .safetensors 路径")
    output.add_argument("--no-wait", action="store_true", help="提交后立即退出，用 resume 跟踪并下载成品")

    s_char = sub.add_parser("characters", help="列出或管理本地人物档案及其图片素材 ID")
    s_char.add_argument("--json", dest="as_json", action="store_true", help="以 JSON 数组输出列表")
    listing = s_char.add_mutually_exclusive_group()
    listing.add_argument("--all", dest="all_images", action="store_true", help="同时列出尚未建档的本地图片")
    listing.add_argument("--voices", action="store_true", help="列出可用于人物声音的本地音频素材 ID")
    actions = s_char.add_subparsers(dest="action")
    save = actions.add_parser("save", help="新增或更新图片的人物档案")
    save.add_argument("asset_id", metavar="ASSET_ID", help="本地图片素材 ID")
    save.add_argument("--name", required=True, help="人物名称（1–40 个字符）")
    save.add_argument("--description", default="", help="外观要点（最多 300 个字符，省略则清空）")
    _add_profile_links(save)
    links = actions.add_parser("links", help="仅修改已有档案的附图和声音绑定，保留未指定项")
    links.add_argument("asset_id", metavar="ASSET_ID", help="已建档的人物图片素材 ID")
    _add_profile_links(links)
    remove = actions.add_parser("remove", help="移除人物档案并保留原图片")
    remove.add_argument("asset_id", metavar="ASSET_ID", help="本地图片素材 ID")
    s_char.set_defaults(func=_cmd_characters)

    s_rw = sub.add_parser("rewrite", help="使用外部 LLM API 生成或改写提示词")
    s_rw.add_argument("--mode", choices=["ref", "frames", "text", "image"], default="ref")
    s_rw.add_argument("--engine", choices=("h3_image", *sd.SD_ENGINES), help="--mode image 的生图引擎（默认 h3_image）")
    s_rw.add_argument("--prompt", default="")
    s_rw.add_argument("--prompt-file")
    s_rw.add_argument("--from-scratch", action="store_true", help="允许描述留空，由配置的 AI 根据可选参考素材从零构思")
    s_rw.add_argument("--with-negative", action="store_true",
                      help="SDXL 或 SD 1.5 一次生成正负提示词，输出含 prompt 和 negative_prompt 的 JSON 对象")
    s_rw.add_argument("--seconds", type=float, default=10, help="视频时长（秒，4-150，默认 10）")
    s_rw.add_argument("--segmented", action="store_true", help="将超过 15 秒的 ref/text/frames 分镜输出为 JSON 字符串数组")
    _add_continuity_options(s_rw)
    s_rw.add_argument("--extend", help="要延伸的原视频路径（ref 模式）")
    _add_character_options(s_rw)
    s_rw.add_argument("--image", action="append", help="参考图路径（可重复，SD 限一张）")
    s_rw.add_argument("--video", action="append", help="参考视频路径（可重复）")
    s_rw.add_argument("--audio", action="append", help="参考音频路径（可重复）")
    s_rw.add_argument("--first", help="首帧图路径")
    s_rw.add_argument("--last", help="尾帧图路径")
    s_rw.set_defaults(func=_cmd_rewrite)

    enh = sub.add_parser("enhance", help="对已下载的成片或本地视频进行 AI 增强", allow_abbrev=False)
    source = enh.add_mutually_exclusive_group(required=True)
    source.add_argument("--job-id", help="已下载的视频任务 ID")
    source.add_argument("--video", type=Path, help="将本地视频导入素材库并增强")
    source.add_argument("--video-id", help="视频素材 ID")
    enh.add_argument("--upscale", type=int, choices=(720, 1080, 1440, 2160), help="SeedVR2 高清修复的目标短边（720/1080/1440=2K/2160=4K）")
    enh.add_argument("--rife", action="store_true", help="RIFE 二倍补帧")
    enh.add_argument("--latentsync", action="store_true", help="同步口型，默认使用原声（人脸权重仅限非商业研究）")
    audio = enh.add_mutually_exclusive_group()
    audio.add_argument("--audio", type=Path, help="导入新配音，替换原声")
    audio.add_argument("--audio-id", help="配音素材 ID")
    enh.add_argument("--url", help="本次使用的 Colab 地址")
    enh.add_argument("--timeout-min", type=_timeout_minutes, help="等待分钟数，默认 40")
    output = enh.add_mutually_exclusive_group()
    output.add_argument("--out", help="另存 MP4 成片路径")
    output.add_argument("--no-wait", action="store_true", help="只提交任务并打印任务 ID")
    enh.set_defaults(func=_cmd_enhance)

    s_vid = sub.add_parser("video", help="在 Colab 上生成 MiniMax H3 音视频", allow_abbrev=False)
    s_vid.add_argument("--url", help="Colab trycloudflare 地址")
    s_vid.add_argument("--mode", choices=["ref", "frames", "text"], default="ref")
    s_vid.add_argument("--check-only", action="store_true", help="仅将文件导入本地素材库并核对 ref 模式的引用与时长，输出 JSON，不连接模型或算力端")
    s_vid.add_argument("--check-actions", action="store_true", help="仅在本机查看动作提示和待核对的落点，不导入文件、不生成视频")
    automatic = s_vid.add_mutually_exclusive_group()
    automatic.add_argument("--auto-check-actions", dest="action_retries", action="store_const", const=0,
                           help="同意生成后自动发送抽帧和本段要求给看图服务，遇到问题暂停，可能计费")
    automatic.add_argument("--auto-repair-actions", dest="action_retries", type=int, choices=(1, 2),
                           help="同意自动看图检查、修正提示并按此上限重拍每段，会额外消耗 AI 和 GPU 额度")
    s_vid.add_argument("--prompt", default="")
    s_vid.add_argument("--prompt-file")
    s_vid.add_argument("--rewrite", action="store_true", help="先用 Gemini/OpenAI 改写为 H3 规范英文提示词")
    s_vid.add_argument("--segmented", action="store_true", help="分段生成超过 15 秒的视频（Enhanced ref/text/frames，可配合 --rewrite 自动分镜）")
    s_vid.add_argument("--segment-prompts", metavar="FILE", help="使用分镜 JSON 字符串数组，自动开启分段，不能与 --rewrite 同用")
    s_vid.add_argument("--compare-cast", action="store_true",
                       help="自动检查时另向看图服务发送当段人物主图缩略图，核对角色外观、动作分工和交接对象")
    s_vid.add_argument("--extract-dialogue", action="store_true", help="本机按说话人提取原话，保留已指定段落和未说话的人物")
    s_vid.add_argument("--shot-cast", metavar="FILE", help="参考视频的逐段出场、动作与台词 JSON 数组，单条视频用一段")
    _add_continuity_options(s_vid)
    review = s_vid.add_mutually_exclusive_group()
    review.add_argument("--review", action="store_true", help="每段都暂停，在网页审核通过后才继续")
    review.add_argument("--review-on-warning", action="store_true", help="疑似卡帧、循环、重复或连续长镜头出现跳切时暂停审核")
    review.add_argument("--review-on-unchecked", action="store_true", help="发现异常或画面抽样未完成时暂停审核")
    s_vid.add_argument("--auto-direct", action="store_true",
                       help="同意将剪辑点附近 3 帧、相邻分镜、动作与连续性要求发往当前看图服务调整下一段，可能计费。开启动作逻辑时发现明显冲突会暂停")
    _add_character_options(s_vid)
    s_vid.add_argument("--image", action="append", help="参考图片（可重复）")
    s_vid.add_argument("--video", action="append", help="参考视频（可重复）")
    s_vid.add_argument("--audio", action="append", help="参考音频（可重复）")
    s_vid.add_argument("--extend", help="要延伸的原视频路径（Ref 模式）")
    s_vid.add_argument("--first", help="首帧图片（frames 模式）")
    s_vid.add_argument("--last", help="尾帧图片（frames 模式）")
    s_vid.add_argument("--seconds", type=float, default=10, help="视频时长（秒，4-150，默认 10；超过 15s 需注意显存与漂移）")
    s_vid.add_argument("--aspect", default="16:9", choices=["auto", "16:9", "9:16", "1:1", "4:3", "3:4", "21:9"])
    s_vid.add_argument("--resolution", default="540p", choices=["480p", "540p", "720p", "1080p"])
    s_vid.add_argument("--quality", action="store_true", help="12 步高质量模式（默认 8 步快速模式）")
    s_vid.add_argument("--intensity", default="off", choices=["off", "low", "mid", "high"])
    s_vid.add_argument("--lite", action="store_true", help="使用 6 步 Lite 原生工作流（仅需 37GB 核心模型）")
    s_vid.add_argument("--seed", type=int, default=-1)
    s_vid.add_argument("--out", help="另存为指定 mp4 路径")
    s_vid.add_argument("--timeout-min", type=_timeout_minutes, help="总等待时间（分钟，默认每段 40 分钟）")
    s_vid.set_defaults(func=_cmd_video)

    s_img = sub.add_parser("image", help="在 Colab 上使用 MiniMax-H3-Image 或 Stable Diffusion 生图或编辑图片")
    s_img.add_argument("--url", help="Colab trycloudflare 地址")
    s_img.add_argument("--engine", choices=("h3_image", *sd.SD_ENGINES), default="h3_image", help="生图引擎（默认 h3_image）")
    s_img.add_argument("--prompt", default="")
    s_img.add_argument("--prompt-file")
    s_img.add_argument("--rewrite", action="store_true", help="先用 Gemini/OpenAI 为所选引擎改写提示词")
    s_img.add_argument("--image", action="append", help="待编辑图片（SD 限一张，MiniMax-H3-Image 最多 16 张且第 1 张为主图）")
    s_img.add_argument("--aspect", default="auto", choices=["auto", "16:9", "9:16", "1:1", "4:3", "3:4", "21:9"])
    s_img.add_argument("--size", choices=["1K", "1.3K", "1.6K", "2K", "2.7K", "4K"], help="仅 MiniMax-H3-Image（默认 1.3K）")
    s_img.add_argument("--seed", type=int, default=-1)
    s_img.add_argument("--out", help="另存为指定 png 路径")
    s_img.add_argument("--timeout-min", type=_timeout_minutes, default=20)
    sd_args = s_img.add_argument_group("Stable Diffusion 选项（--engine sdxl 或 sd15）")
    sd_args.add_argument("--checkpoint", help="Colab models/checkpoints 下的 .safetensors 相对路径")
    sd_args.add_argument("--lora-name", help="Colab models/loras 下的 SD LoRA 相对路径（.safetensors）")
    sd_args.add_argument("--lora-strength", type=float, help="模型和 CLIP 的 LoRA 强度（-2 至 2，默认 1）")
    sd_args.add_argument("--style-lora-name", help="在第一项 LoRA 后叠加的风格 LoRA，相同模型系列")
    sd_args.add_argument("--style-lora-strength", type=float, help="风格 LoRA 强度（-2 至 2，默认 0.5）")
    sd_args.add_argument("--compare-loras", action="store_true", help="同种子生成 2 张，对照最后一个 LoRA 的效果")
    sd_args.add_argument("--negative-prompt", help="反向提示词（默认留空）")
    sd_args.add_argument("--steps", type=int, help="采样步数（1–100，默认 25）")
    sd_args.add_argument("--cfg", type=float, help="提示词引导强度（0–30，默认 7）")
    sd_args.add_argument("--denoise", type=float, help="图生图重绘幅度（需 --image，0.01–1，默认 0.7）")
    s_img.set_defaults(func=_cmd_image)

    s_resume = sub.add_parser("resume", help="跟踪已有任务或显式重试失败的分段、下载和拼接")
    s_resume.add_argument("job_id", help="本地任务 ID")
    recovery = s_resume.add_mutually_exclusive_group()
    recovery.add_argument("--retry", action="store_true", help="从中断处重试，重新生成片段会消耗 GPU 算力")
    recovery.add_argument("--locate", action="store_true", help="按原编号查找任务并恢复跟踪，不重复提交当前段")
    s_resume.add_argument("--url", help="切换 Colab 地址，需同时指定 --locate 或 --retry")
    s_resume.add_argument("--out", help="将成品另存为指定路径")
    s_resume.add_argument("--timeout-min", type=_timeout_minutes, help="总等待时间（分钟，视频默认每段 40 分钟）")
    s_resume.set_defaults(func=_cmd_resume)

    s_nb = sub.add_parser("build-notebook", help="重新生成 colab/H3_Colab_Worker.ipynb")
    s_nb.set_defaults(func=_cmd_build_notebook)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.func is _cmd_projects and args.action == "export":
        args.with_edit = bool(args.with_edit or args.with_edit_versions or args.edit_version)
        if args.with_edit and args.manifest_only:
            parser.error("--with-edit、--with-edit-versions、--edit-version 都不能与 --manifest-only 同时使用。")
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
