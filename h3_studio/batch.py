"""Submit SD candidates or independent videos to one worker, preserving partial success."""
from __future__ import annotations

import random
import uuid
from collections.abc import Callable
from typing import Any

from . import jobs, sd


def _seeds(seed: int, count: int) -> list[int]:
    # Every seed in the response must round-trip through a JavaScript Number.
    if type(seed) is not int or not -1 <= seed < 2**53:
        raise ValueError("批量生成的种子须为 -1 或不超过 9007199254740991 的非负整数。")
    if seed != -1:
        return [(seed + i) % 2**53 for i in range(count)]
    seeds = []
    while len(seeds) < count:
        value = random.getrandbits(48)
        if value not in seeds:
            seeds.append(value)
    return seeds


def submit_images(req: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(req, dict):
        raise ValueError("生图请求必须是 JSON 对象。")
    count = req.get("count", 1)
    if type(count) is not int or not 1 <= count <= 4:
        raise ValueError("生图数量须为 1 到 4 之间的整数。")
    if type(req.get("compare_loras", False)) is not bool:
        raise ValueError("请检查同种子对照选项。")
    if req.get("compare_loras"):
        if count != 2:
            raise ValueError("同种子对照必须明确选择生成 2 张图片。")
        return _compare_loras(req)
    if count == 1:
        return {"job": jobs.submit_image_job(req)}
    if req.get("engine") not in sd.SD_ENGINES:
        raise ValueError("批量生图仅支持 SDXL 和 SD 1.5。")

    params = req.copy()
    params.pop("count")
    return _submit_candidates([dict(params, seed=seed) for seed in _seeds(req.get("seed", -1), count)])


def _compare_loras(req: dict) -> dict:
    prefix = sd.comparison_prefix(req)
    seed = _seeds(req.get("seed", -1), 1)[0]
    # Prepare both graphs from the same checkpoint, resolved prompt and (if supplied)
    # uploaded image. A missing adapter must stop the pair before even the control is queued.
    full, graph = jobs.prepare_image_job(dict(req, seed=seed))
    control = full.copy()
    del control[prefix + "lora_name"], control[prefix + "lora_strength"]
    control["lora_variant"] = "primary" if prefix else "base"
    full["lora_variant"] = "stack" if prefix else "primary"
    baseline, _ = jobs.build_sd_image_workflow(
        full["final_prompt"], (full["width"], full["height"]), control,
        source_image=full["refs"][0] if full["refs"] else None, seed=seed)

    def submit(batch, _url):
        group, number, count = batch
        item, workflow = (control, baseline) if number == 1 else (full, graph)
        item.update(batch_id=group, batch_index=number, batch_count=count)
        return jobs._queue_single(item, workflow, jobs.COMFY)

    return _image_group(2, submit)


_VIEWS = {
    "left": ("左侧脸", "left side profile, facing left, head and shoulders"),
    "right": ("右侧脸", "right side profile, facing right, head and shoulders"),
    "three_quarter": ("斜侧半身", "three-quarter view, mid shot, standing"),
    "full": ("全身", "full body shot, standing, head to toe, shoes in frame"),
}


def submit_views(req: dict[str, Any]) -> dict[str, Any]:
    """Use the chosen portrait as the sole img2img source for each requested angle."""
    url = jobs._target_url(req, {})
    views = req.get("views")
    if (not isinstance(views, list) or not 1 <= len(views) <= len(_VIEWS)
            or any(not isinstance(v, str) or v not in _VIEWS for v in views)
            or len(set(views)) != len(views)):
        raise ValueError("请勾选 1–4 个不同角度。")
    source = jobs.get_asset(req.get("character_id"))
    if not jobs._library_image_path(source):
        raise ValueError("请先选择有效的人物主图。")
    prompt = req.get("prompt")
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 1000:
        raise ValueError("请填写不超过 1000 字的人物外观描述。")
    base = {key: req[key] for key in ("engine", "checkpoint", "project_id", "denoise") if key in req}
    base.update(mode="image", colab_url=url, tray=[{"id": source["id"]}],
                negative_prompt="group photo, multiple people, collage, text, watermark, blurry")
    base.setdefault("denoise", 0.55)
    sd.options(base, has_image=True)
    requests = []
    for view, seed in zip(views, _seeds(req.get("seed", -1), len(views))):
        label, caption = _VIEWS[view]
        requests.append(dict(base, aspect="3:4", seed=seed, view_label=label, view_caption=caption,
                             prompt=f"{caption}, {prompt.strip()}, single person, plain background, natural light"))
    return _submit_candidates(requests)


def _submit_candidates(requests: list[dict[str, Any]]) -> dict[str, Any]:
    def submit(batch, url):
        params = requests[batch[1] - 1]
        if url:
            params["colab_url"] = url
        return jobs.submit_image_job(params, batch=batch)

    return _image_group(len(requests), submit)


def _image_group(count: int, submit: Callable) -> dict:
    batch_id = uuid.uuid4().hex
    submitted = []
    for i in range(1, count + 1):
        try:
            job = submit((batch_id, i, count), submitted[0]["colab_url"] if submitted else None)
        except Exception:
            if not submitted:
                raise
            # A lost reply or failed local write can follow a successful remote
            # enqueue. Never replay it or echo worker diagnostics to the page.
            pending = f"后续 {count - i} 张未提交。" if i < count else ""
            error = (f"已确认提交 {len(submitted)}/{count} 张。第 {i} 张提交结果待确认，"
                     f"请先核对 ComfyUI 队列和历史记录。{pending}未自动重试。")
            return {"job": submitted[0], "jobs": submitted, "batch_error": error}
        submitted.append(job)
    return {"job": submitted[0], "jobs": submitted}


def video_prompts(req: dict[str, Any]) -> list[str]:
    """Use the same independent lines for local reference checks and submission."""
    if not isinstance(req, dict):
        raise ValueError("批量视频请求必须是 JSON 对象。")
    prompts = req.get("prompts")
    if not isinstance(prompts, list) or not 2 <= len(prompts) <= 8 or any(
        not isinstance(text, str) or not text.strip() for text in prompts
    ):
        raise ValueError("请提供 2–8 条独立视频描述。")
    if (req.get("mode") not in ("ref", "text", "frames") or req.get("segmented") or req.get("review")
            or "segment_prompts" in req or "shot_cast" in req):
        raise ValueError("独立视频批量模式不支持自动分段和逐段审核。")
    return [text.strip() for text in prompts]


def submit_videos(req: dict[str, Any]) -> dict[str, Any]:
    """Queue independent takes with one cast and one worker, in the order supplied."""
    prompts = video_prompts(req)
    if not isinstance(req.get("colab_url"), str) or not req["colab_url"].strip():
        raise ValueError("请先指定本批视频的算力地址。")
    if req.get("final_prompt"):
        raise ValueError("请直接使用每条视频的独立描述。")
    params = {k: v for k, v in req.items() if k != "prompts"}
    group = uuid.uuid4().hex
    requests = [dict(params, prompt=p, seed=seed) for p, seed in zip(prompts, _seeds(req.get("seed", -1), len(prompts)))]
    for item in requests:
        jobs.resolve_video_inputs(item, include_tail=False)
    submitted = []
    for i, item in enumerate(requests, 1):
        try:
            submitted.append(jobs.submit_video_job(item, batch=(group, i, len(requests))))
        except Exception:
            if not submitted:
                raise
            return {"job": submitted[0], "jobs": submitted,
                    "batch_error": f"已确认提交 {i-1} 条视频。第 {i} 条结果待确认，后续停止提交。请核对队列后再试。"}
    return {"job": submitted[0], "jobs": submitted}
