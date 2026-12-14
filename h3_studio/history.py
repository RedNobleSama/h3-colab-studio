"""Paged history with bounded validators for incremental updates and lazy details."""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from collections import OrderedDict
from urllib.parse import parse_qs

from . import jobs

# No prompt bodies, training images, generation settings, edit recipes or SRT
# in the job list. The original /api/jobs contract remains available.
_CARD = """
id mode status engine task project_id project_name created local_file clip_file
worker_seconds width height seconds seed character_id character_name co_star_ids
batch_id batch_index batch_count video_batch_id video_index video_count
trial_for view_label view_caption checkpoint lora_name lora_strength style_lora_name style_lora_strength lora_variant
name trigger image_count
steps rank drive_saved backup segmented single_take segment_index long_take review_first review_on_warning
review_on_unchecked review review_revision review_reason auto_direct director_target
pause_after_retake stop_after_segment pause_after_segment parent_id retake_from retake_only match_next
repair_existing reused_output sound_mode audio_report checkpoint_saved_at
submission_uncertain cancel_requested retry_stage invalid_video progress sync_since sync_failures retry_after
""".split()
_VIDEO = "id mode status task project_name project_id local_file seconds width height has_audio fps".split()
_TEXT = dict(prompt=150, edit_title=90, restored_title=90, review_message=320, error=360, sync_error=240, sync_notice=240, warning=180, checkpoint_note=120)
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_lock = threading.Lock()
_cached = None
_validators: OrderedDict[str, tuple[tuple, dict]] = OrderedDict()
_idle: OrderedDict[tuple, str] = OrderedDict()


def _digest(value) -> str:
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    return hashlib.sha256(data).hexdigest()[:32]


def _snapshot():
    """Read the file once per atomic replacement. No disk lock while serializing a response."""
    global _cached
    with _lock:
        revision = jobs.jobs_revision()
        if _cached and _cached[0] == revision:
            return _cached
        records = jobs._read_jobs()
        # Preserve the original ordering within the two sections. Keep even an
        # older running job visible while it is receiving progress updates.
        rows = sorted(records, key=lambda j: j["status"] not in jobs.ACTIVE_STATES)
        index = {j["id"]: j for j in rows}
        snapshot = (revision, rows, index, _digest(str(revision)))
        if revision == jobs.jobs_revision():
            _cached = snapshot
        return snapshot


def _pick(row, keys):
    return {k: row[k] for k in keys if k in row}


def _short(value, limit):
    return value if len(value) <= limit else value[:limit - 1] + "…"


def summary(job):
    card = _pick(job, _CARD)
    card["summary"] = True
    if job.get("cast_roles"):
        card["lead_count"] = sum(row["role"] == "lead" for row in job["cast_roles"])
    for key, limit in _TEXT.items():
        if job.get(key):
            card[key] = _short(job[key], limit)
    if not card.get("prompt") and job.get("final_prompt"):
        card["prompt"] = _short(job["final_prompt"], 150)
    if job["status"] != "done" or job.get("mode") == "training":
        card.update(_pick(job, ("colab_url",)))
    for name in ("remote_output", "submission_id", "extend"):
        if job.get(name):
            card[name] = True
    if job.get("edit_recipe"):
        card["edit_count"] = len(job["edit_recipe"].get("clips", []))
    if job.get("postprocess"):
        card["postprocess"] = {k: bool(job["postprocess"].get(k)) for k in ("srt", "burn")}
    if job.get("enhancement"):
        card["enhancement"] = _pick(job["enhancement"], (
            "source_name", "audio_name", "source_file", "video_id", "audio_id",
            "latentsync", "rife", "seedvr2", "resolution", "fps"))
    if job.get("action_review"):
        card["action_review"] = _pick(job["action_review"], ("limit", "target", "checks", "retakes", "disabled", "compare_cast"))
    if job.get("segments"):
        if not card.get("prompt"):
            card["prompt"] = _short(job["segments"][0].get("prompt") or "", 150)
        result = []
        for part in job["segments"]:
            item = _pick(part, ("file", "frames", "seconds", "audio_report"))
            if part.get("versions"):
                item["has_versions"] = True
            if part.get("action_report"):
                item["action_verdict"] = part["action_report"]["verdict"]
            if part.get("continuity"):
                check = part["continuity"]
                item["continuity"] = _pick(check, ("available", "kind"))
                if check.get("following"):
                    item["continuity"]["following"] = _pick(check["following"], ("available",))
                if check.get("warning"):
                    item["continuity"]["warning"] = _short(check["warning"], 120)
            result.append(item)
        card["segments"] = result
        if job.get("intentional_repeats"):
            card["intentional_repeats"] = job["intentional_repeats"]
    return card


def _matches(row, kind: str, query: str) -> bool:
    if kind == "active" and row["status"] not in jobs.ACTIVE_STATES:
        return False
    if kind == "error" and row["status"] not in ("error", "cancelled", "unconfirmed", "paused") and not row.get("sync_error"):
        return False
    if kind == "video" and row.get("mode") in ("image", "training"):
        return False
    if kind in ("image", "training") and row.get("mode") != kind:
        return False
    if not query:
        return True
    if any(query in (row.get(k) or "").casefold() for k in (
        "id", "prompt", "final_prompt", "character_name", "project_name", "name",
        "edit_title", "restored_title", "local_file", "task", "trigger")):
        return True
    return any(query in (part.get("prompt") or "").casefold() for part in row.get("segments") or [])


def page(query: str, previous: str | None, connected: bool):
    try:
        params = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=5)
    except ValueError:
        raise ValueError("任务筛选参数无效。") from None
    if set(params) - {"page", "limit", "project", "kind", "q"} or any(len(values) != 1 for values in params.values()):
        raise ValueError("任务筛选参数无效。")
    values = {k: v[0] for k, v in params.items()}
    requested, limit = values.get("page", "1"), values.get("limit", "50")
    if not re.fullmatch(r"[1-9][0-9]{0,7}", requested) or not re.fullmatch(r"[1-9][0-9]?", limit) or int(limit) > 50:
        raise ValueError("请指定有效页码，每页最多 50 条。")
    project, kind = values.get("project", ""), values.get("kind", "all")
    search = values.get("q", "").strip().casefold()
    if (project and not _ID.fullmatch(project) or len(search) > 160
            or kind not in ("all", "active", "error", "image", "video", "training")):
        raise ValueError("任务筛选条件无效。")
    _, records, _, stamp = _snapshot()
    previous = (previous or "").strip().removeprefix("W/")
    idle_key = (stamp, query, connected)
    with _lock:
        if previous and _idle.get(idle_key) == previous:
            return previous, None
    rows = [j for j in records if (not project or j.get("project_id") == project) and _matches(j, kind, search)]
    limit = int(limit)
    pages = max(1, math.ceil(len(rows) / limit))
    number = min(int(requested), pages)
    offset = (number - 1) * limit
    times = [t for j in rows if type(t := j.get("worker_seconds")) in (int, float) and math.isfinite(t)]
    result = dict(ok=True, total=len(rows), page=number, pages=pages, limit=limit, timed=len(times),
                  worker_seconds=sum(times), ws_connected=connected, revision=stamp)
    # Filters and pagination may hide the affected job. Aggregate once per
    # worker, without sending any off-page prompts, errors or job identifiers.
    alerts = {}
    for record in records:
        if record["status"] not in jobs.REMOTE_STATES or not (url := record.get("colab_url")):
            continue
        if record.get("sync_error"):
            alerts[url] = "interrupted"
        elif record.get("sync_notice"):
            alerts.setdefault(url, "delayed")
    result["sync_alerts"] = alerts
    cards = [summary(j) for j in jobs.with_progress(rows[offset:offset + limit])]
    hashes = {j["id"]: _digest(j) for j in cards}
    scope = (project, kind, search, number, limit)
    tag = '"' + _digest((scope, result, hashes)) + '"'
    if previous == tag:
        return tag, None
    with _lock:
        base = _validators.get(previous)
        _validators[tag] = (scope, hashes)
        _validators.move_to_end(tag)
        while len(_validators) > 64:
            _validators.popitem(last=False)
        if not any(j["status"] in jobs.POLL_STATES for j in cards):
            _idle[idle_key] = tag
            while len(_idle) > 64:
                _idle.popitem(last=False)
    if base and base[0] == scope:
        # A client can have skipped any number of polls. Compare to its own
        # validator and include order so deletions and displacements are safe.
        result["order"] = list(hashes)
        result["delta"] = True
        cards = [j for j in cards if hashes[j["id"]] != base[1].get(j["id"])]
    return tag, dict(result, jobs=cards)


def details(request: dict) -> dict:
    """Look up only the items needed by an open dialog, across page boundaries."""
    if not isinstance(request, dict):
        raise ValueError("无效的任务选择。")
    _, rows, index, stamp = _snapshot()
    if request == {"catalog": "videos"}:
        items = [dict(_pick(j, _VIDEO), prompt=_short(j.get("prompt") or "", 40)) for j in rows
                 if j["status"] == "done" and j.get("local_file") and j.get("mode") not in ("image", "training")]
    elif set(request) == {"batch"} and isinstance(request["batch"], str) and _ID.fullmatch(request["batch"]):
        items = [summary(j) for j in rows if j.get("batch_id") == request["batch"]]
    else:
        ids = request.get("ids")
        if (set(request) - {"ids", "retakes"} or type(request.get("retakes", False)) is not bool
                or not isinstance(ids, list) or not 1 <= len(ids) <= 16
                or any(not isinstance(x, str) or not _ID.fullmatch(x) for x in ids)):
            raise ValueError("一次请选择 1–16 条任务。")
        items = [index[key] for key in dict.fromkeys(ids) if key in index]
        if request.get("retakes"):
            items.extend(j for j in rows if j.get("parent_id") in ids and j.get("retake_only")
                         and j["status"] == "done" and j["id"] not in ids)
    return {"ok": True, "jobs": items, "revision": stamp}
