"""Local, shot-scoped portrait previews for optional visual continuity review."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import NamedTuple

from PIL import Image

from . import config, media, performance, rewriter

CHANGED = "人物主图或出场安排已改变，请重新查看并确认。"
UNAVAILABLE = "无法读取人物主图，请检查素材库，或取消对照人物主图。"
ISSUES = {"appearance", "role_swap", "actor_target", "presence", "interaction"}

INSTRUCTIONS = """
The numbered samples are followed by individually labeled costume/character reference stills.
They describe fictional roles only. Never count or cite these stills as video samples. Compare
only visible character design, clothing and distinguishing details, role assignment, entrances,
who acts on whom and object ownership. Do not identify real people or infer personal traits.
Check for a merged or swapped appearance, two roles becoming one, a reversed handoff, or an
action performed by the wrong character. Reference images alone do not require everyone to be
in every frame. Respect deliberate changes, lighting, pose, occlusion and the shot plan.
Return TWO ADDITIONAL fields in the same JSON object:
"issue": for mismatch use exactly one of "appearance" (visual drift or blended details),
"role_swap" (exchanged roles), "actor_target" (wrong actor or recipient), "presence" (clearly
wrong cast), "interaction" (other physical conflict). Otherwise use the verdict as the issue.
"subjects": the distinct integer Subject numbers implicated in this mismatch, drawn ONLY from
the labeled references. Require two or more for role_swap and at least one for appearance or
actor_target. Use [] for other verdicts. Include visible distinguishing details in the evidence
and positive fix instead of labels. If the evidence does not distinguish the roles, use uncertain.
"""


class Portrait(NamedTuple):
    subject: int
    aid: str
    digest: str
    image: Image.Image
    version: tuple

    def binding(self) -> dict:
        return {"subject": self.subject, "id": self.aid, "digest": self.digest}

    def preview(self) -> dict:
        return {**self.binding(), "jpeg": rewriter._jpeg_b64(self.image)}


def _version(path: Path) -> tuple:
    info = path.stat()
    return path.name, info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def unchanged(portraits: list[Portrait]) -> bool:
    if not portraits:
        return True
    from . import jobs

    assets = {a["id"]: a for a in jobs.list_assets()}
    try:
        for p in portraits:
            asset = assets.get(p.aid, {})
            if asset.get("kind") != "image" or _version(media.managed_file(
                    config.LIBRARY_DIR, asset.get("file"), config.IMAGE_EXT)) != p.version:
                return False
    except (OSError, ValueError):
        return False
    return True


def load_people(items: list[dict]) -> list[Portrait]:
    from . import jobs

    if not isinstance(items, list) or not 1 <= len(items) <= 3:
        raise ValueError("请选取 1–3 位人物的主图。")
    assets = {a["id"]: a for a in jobs.list_assets()}
    seen, portraits = set(), []
    for item in items:
        if (not isinstance(item, dict) or item.keys() != {"subject", "id"}
                or type(item["subject"]) is not int or not 1 <= item["subject"] <= 3
                or (portraits and item["subject"] <= portraits[-1].subject)
                or not isinstance(item["id"], str) or item["id"] in seen):
            raise ValueError(CHANGED)
        aid = item["id"]
        seen.add(aid)
        asset = assets.get(aid, {})
        if asset.get("kind") != "image":
            raise ValueError(UNAVAILABLE)
        try:
            path = media.managed_file(config.LIBRARY_DIR, asset.get("file"), config.IMAGE_EXT)
            version = _version(path)
            image = rewriter._image_for_rewrite(path, 448)
            image.info.clear()
            digest = hashlib.sha256(rewriter._jpeg_b64(image).encode("ascii")).hexdigest()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise ValueError(UNAVAILABLE) from None
        portraits.append(Portrait(item["subject"], aid, digest, image, version))
    if not unchanged(portraits):
        raise ValueError(CHANGED)
    return portraits


def preview(req: dict) -> dict:
    """Prepare only local thumbnails. The browser must still approve their exact per-shot use."""
    if not isinstance(req, dict) or req.keys() != {"people"}:
        raise ValueError(CHANGED)
    return {"portraits": [p.preview() for p in load_people(req["people"])]}


def people(job: dict, index: int) -> list[dict]:
    """Never derive permissions from tray positions, auxiliary views or model output."""
    if not job.get("character_id") or job.get("mode") != "ref":
        return []
    ids = [job["character_id"], *job.get("co_star_ids", [])]
    active = performance.visible(performance.at(job, index))
    return [{"subject": n, "id": aid} for n, aid in enumerate(ids, 1)
            if active is None or n in active]


def load(job: dict, index: int) -> list[Portrait]:
    return load_people(items) if (items := people(job, index)) else []


def bindings(job: dict, indices: list[int]) -> list[list[dict]]:
    rows = [people(job, i) for i in indices]
    included = {person["subject"]: person for row in rows for person in row}
    if not included:
        raise ValueError("所选片段没有人物主图，请取消对照人物主图。")
    images = load_people([included[i] for i in sorted(included)])
    by_subject = {p.subject: p.binding() for p in images}
    return [[by_subject[item["subject"]] for item in row] for row in rows]


def same(requested: object, expected: list) -> bool:
    # JSON booleans and floats must not be accepted as integer subject numbers.
    return json.dumps(requested, sort_keys=True) == json.dumps(expected, sort_keys=True)


def bind(job: dict, approval: dict, policy: dict, indices: list[int]) -> None:
    if "portraits" not in approval:
        return
    expected = bindings(job, indices)
    if not same(approval["portraits"], expected * approval["shots"] if len(indices) == 1 else expected):
        raise ValueError(CHANGED)
    # Unselected historical clips remain unapproved, even if their cast happens to match.
    slots = [None] * len(policy["checks"])
    for i, row in zip(indices, expected):
        slots[i] = row
    policy.update(compare_cast=True, portraits=slots)


def approved(job: dict, index: int) -> list[Portrait]:
    policy = job["action_review"]
    if "portraits" not in policy and "compare_cast" not in policy:
        return []
    rows = policy.get("portraits")
    if policy.get("compare_cast") is not True or not isinstance(rows, list) or not 0 <= index < len(rows):
        raise ValueError(CHANGED)
    images = load(job, index)
    if not same(rows[index], [p.binding() for p in images]):
        raise ValueError(CHANGED)
    return images


def add_references(parts: list, portraits: list[Portrait]) -> None:
    for p in portraits:
        parts.extend([("text", f"Reference still for Subject {p.subject} only. Not a sample."),
                      ("image", p.image)])


def assessment(data: dict, portraits: list[Portrait]) -> dict:
    numbers = [p.subject for p in portraits]
    issue, people = data["issue"], data["subjects"]
    if (not isinstance(people, list) or not isinstance(issue, str)
            or any(type(i) is not int or i not in numbers for i in people)
            or len(set(people)) != len(people)):
        raise ValueError
    if data["verdict"] == "mismatch":
        if issue not in ISSUES or len(people) < {"role_swap": 2, "appearance": 1, "actor_target": 1}.get(issue, 0):
            raise ValueError
    elif issue != data["verdict"] or people:
        raise ValueError
    return {"issue": issue, "subjects": people, "compared": numbers}
