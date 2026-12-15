"""Gemini and OpenAI-compatible prompt rewriting for H3, MiniMax-H3-Image and Stable Diffusion."""
from __future__ import annotations

import base64
import http.client
import io
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from . import USER_AGENT, action_logic as actions, sound_prompt
from .config import (DEFAULT_STATS, GUIDES_CACHE_DIR, GUIDES_DIR, STATS_PATH, load_json,
                     openai_binding, save_json, storage_transaction)
from .media import extract_sparse_frames, pad_square

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
HF_GUIDE_BASE = "https://huggingface.co/MiniMaxAI/MiniMax-H3/resolve/main/docs"
_DEEPSEEK_FLASH = {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"}
BILLING_ERROR = "改写服务返回 HTTP 402，请检查 API 账户余额和计费状态，或在设置中切换改写服务。"
RATE_ERROR = "改写服务返回 HTTP 429，已达到调用限制。请稍后手动重试，或检查服务配额。"
TIMEOUT_ERROR = "改写服务响应超时，可能已计费。请先核对服务用量，确认后再手动重试。"
CONNECTION_ERROR = "与改写服务的连接中断，请检查网络和接口地址。已停止请求，请核对后手动重试。"
SAFE_ERRORS = (BILLING_ERROR, RATE_ERROR, TIMEOUT_ERROR, CONNECTION_ERROR)


def for_vision(rw: dict) -> dict:
    """Route a visual request once, without changing the text provider or its key."""
    provider = rw.get("vision_provider", "same")
    if provider == "same":
        return rw
    if provider not in ("gemini", "openai") or not isinstance(rw.get(provider), dict):
        raise ValueError("请在设置中配置看图模型。")
    model = (rw.get("vision_model") or "").strip()
    conf = dict(rw[provider])
    if model:
        conf["model"] = model
    return {**rw, "provider": provider, provider: conf}

GUIDE_FILES = {
    "ref": "VIDEO_PROMPT_WRITING_GUIDE_ref_en.md",
    "base": "VIDEO_PROMPT_WRITING_GUIDE_base_en.md",
}

MENTION_RE = re.compile(r"@(圖片|图片|Image|影片|视频|Video|音訊|音频|Audio)\s?(\d+)", re.IGNORECASE)
MENTION_KIND = {
    "圖片": "image",
    "图片": "image",
    "image": "image",
    "影片": "video",
    "视频": "video",
    "video": "video",
    "音訊": "audio",
    "音频": "audio",
    "audio": "audio",
}
LABEL = {"image": "Picture", "video": "Video", "audio": "Audio"}
CHINESE_NAME = {"image": "图片", "video": "视频", "audio": "音频"}

BASE_SECTIONS = ("integrated_multimodal_description", "overall_soundscape", "non_diegetic_music")
REF_SECTIONS = ("subject_definitions", "summary", "retention_analysis", "detailed_description") + BASE_SECTIONS[1:]

STORY_STYLES: dict[str, str] = {
    "cinematic": (
        "Visual & narrative style: grounded cinematic realism with rich atmospheric lighting, "
        "layered foreground/midground/background depth, tactile material textures, nuanced facial "
        "micro-expressions, motivated camera movement, and natural spatial foley."
    ),
    "action": (
        "Visual & narrative style: kinetic action filmmaking with crisp beat-by-beat physical choreography, "
        "clear weight transfer and impact reactions, dynamic tracking/low-angle/whip-pan camera energy, "
        "wind/cloth/debris dynamics, and punchy rhythmic foley."
    ),
    "atmosphere": (
        "Visual & narrative style: unhurried atmospheric cinema prioritizing mood, lingering directional "
        "light and weather textures (mist, rain, golden hour, reflections), subtle eye-line and breathing "
        "micro-expressions, gentle dolly/rack-focus camera moves, and spacious room-tone ambience."
    ),
    "suspense": (
        "Visual & narrative style: taut dramatic suspense with high-contrast chiaroscuro lighting, "
        "tight close-ups and foreground framing that builds tension, deliberate pauses, guarded eye-lines, "
        "heightened micro-sounds (footsteps, breathing, creaks), and rising dramatic stakes."
    ),
    "anime": (
        "Visual & narrative style: refined theatrical animation direction with expressive silhouettes, "
        "luminous rim lighting and light bloom, wind-swept hair and fabric motion, bold perspective angles, "
        "crisp emotional beat accents, and vivid synchronized sound design."
    ),
}


def validate_story_style(value: object) -> str:
    if value is None or value == "":
        return "cinematic"
    if not isinstance(value, str) or value not in STORY_STYLES:
        raise ValueError("不支持的叙事与分镜风格。")
    return value


def story_style_instruction(style: str = "cinematic") -> str:
    return "\n" + STORY_STYLES[validate_story_style(style)] + "\n"


SYSTEM_REF = (
    "You enhance prompts for reference-conditioned video and audio generation (Ref2VA). "
    "Infer reference roles from the user's prompt and supplied media. "
    "Preserve intent, core plot, and explicit constraints while enriching the scene with vivid, film-grade "
    "visual and acoustic detail: timestamped sub-shots covering the exact duration, shot scale and motivated "
    "camera movement, directional lighting and color atmosphere, character micro-expressions and concrete "
    "hand-to-prop cause-and-effect, vocal tone/pacing around verbatim <d>[Language] ...</d> dialogue, and "
    "layered diegetic foley and ambience. "
    "Follow the guide below and return only its six sections in order, "
    "with plain-text headers on separate lines and no Markdown fences.\n\n"
)

SYSTEM_BASE = (
    "You enhance prompts for video and audio generation ({task}). "
    "Preserve intent, core plot, and explicit constraints while enriching the scene with vivid, film-grade "
    "visual and acoustic detail: timestamped sub-shots covering the exact duration, shot scale and motivated "
    "camera movement, directional lighting and color atmosphere, character micro-expressions and concrete "
    "hand-to-prop cause-and-effect, vocal tone/pacing around verbatim <d>[Language] ...</d> dialogue, and "
    "layered diegetic foley and ambience. "
    "Follow the guide below. Return the alignment instruction line if the task has one, then only the three core "
    "sections integrated_multimodal_description, overall_soundscape and non_diegetic_music, "
    "with plain-text headers and no Markdown fences.\n\n"
)

FALLBACK_GUIDE_REF = """MiniMax H3 Ref2VA Prompt Specification (Built-in Rich Fallback):
Output exactly six plain-text sections in this exact order (no markdown code fences):

subject_definitions:
Define each visual subject referenced from <Picture N> or <Video N> as <Subject 1>, <Subject 2>, etc. Describe exact facial features, hairstyle, clothing cut/fabric/color, accessories, build, and physical props faithfully matching the supplied images.

summary:
One vivid paragraph summarizing the film's visual style, lighting atmosphere, narrative arc, pacing, camera grammar, and audio mood.

retention_analysis:
List each <Subject N> and reference (<Picture N>, <Video N>, <Audio N>) with concrete visual, wardrobe, prop, and vocal traits that must remain strictly preserved across shots.

detailed_description:
Break the video into 2-4 timestamped shots ([Shot 1, 0.0-Xs], [Shot 2, X-Ys], ...) spanning 0.00s to the exact target duration. For each shot specify: shot size (ECU/CU/MCU/MS/WS/OTS), lens depth of field, motivated camera movement and speed, directional lighting and environment textures, facial micro-expressions, gaze shifts, step-by-step physical actions and prop interactions, synchronized diegetic foley, and vocal delivery around spoken lines formatted as: (S1) speaks: <d>[Chinese] exact dialogue</d>. Aim for 320-520 English words total.

overall_soundscape:
Describe layered foreground foley SFX synchronized to on-screen motion plus spatial room tone and environmental ambience.

non_diegetic_music:
Describe specific background score instrumentation, tempo, emotional progression, and dynamics (or 'N/A' if no background music).
"""

FALLBACK_GUIDE_BASE = """MiniMax H3 Base (T2VA / I2VA / FL2VA / L2VA) Prompt Specification (Built-in Rich Fallback):
Output plain text with no markdown fences:
1. If I2VA, FL2VA, or L2VA, start with the exact alignment sentence on line 1.
2. Then output exactly three sections:

integrated_multimodal_description:
Establish the global visual style, directional lighting, color palette, spatial depth, and lens feel, then write 2-4 timestamped shots ([Shot 1, 0.0-Xs], [Shot 2, X-Ys], ...) covering the exact target duration. For each shot specify shot scale, motivated camera movement, environment details, character micro-expressions, concrete step-by-step actions and prop physics, synchronized foley cues, and vocal delivery around any spoken lines using <d>[Language] exact dialogue</d>. Aim for 320-500 English words.

overall_soundscape:
Describe layered environmental ambience, spatial acoustics, and synchronized diegetic foley SFX.

non_diegetic_music:
Describe specific background music instrumentation, tempo, and mood shift (or 'N/A').
"""


def sync_official_guides(force: bool = False) -> dict[str, Any]:
    """Download official MiniMax H3 prompt writing guides from Hugging Face into local cache."""
    GUIDES_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {}
    for key, filename in GUIDE_FILES.items():
        dest = GUIDES_CACHE_DIR / filename
        if dest.is_file() and not force:
            results[key] = {"status": "cached", "path": str(dest), "bytes": dest.stat().st_size}
            continue
        url = f"{HF_GUIDE_BASE}/{filename}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            dest.write_bytes(data)
            results[key] = {"status": "downloaded", "path": str(dest), "bytes": len(data)}
        except Exception as exc:
            results[key] = {"status": "fallback", "error": str(exc)}
    return results


def get_guide_text(kind: str) -> str:
    filename = GUIDE_FILES[kind]
    cached = GUIDES_CACHE_DIR / filename
    if cached.is_file():
        return cached.read_text(encoding="utf-8")
    # Best-effort auto-fetch once
    sync_official_guides(force=False)
    if cached.is_file():
        return cached.read_text(encoding="utf-8")
    return FALLBACK_GUIDE_REF if kind == "ref" else FALLBACK_GUIDE_BASE


def guides_status() -> dict[str, Any]:
    out = {}
    for key, filename in GUIDE_FILES.items():
        p = GUIDES_CACHE_DIR / filename
        out[key] = {"cached": p.is_file(), "bytes": p.stat().st_size if p.is_file() else 0}
    return out


def alignment_line(task: str, duration: float, last_shot: int = 1) -> str:
    end = f"{duration:.2f}"
    if task == "I2VA":
        return "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced."
    if task == "FL2VA":
        return (
            "How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the "
            f"0.00-second mark of the target video; Picture 2 (from Shot {last_shot}) aligns with the "
            f"{end}-second mark of the target video."
        )
    if task == "L2VA":
        return (
            "How the reference pictures align with the target video — <Picture 1> (from "
            f"[Shot {last_shot}]) aligns with the {end}-second mark of the target video."
        )
    return ""


def normalize_base(text: str, task: str, duration: float) -> str:
    text = re.sub(r"^```\w*\n|\n```$", "", text.strip())
    keys = "|".join(REF_SECTIONS + BASE_SECTIONS[:1])
    parts: dict[str, str] = {}
    for m in re.finditer(rf"^\s*({keys})\s*:\s*(.*?)(?=^\s*(?:{keys})\s*:|\Z)", text, flags=re.S | re.M):
        parts[m.group(1)] = m.group(2).strip()
    body = parts.get("integrated_multimodal_description") or parts.get("detailed_description")
    if not body:
        body = text
        for line in text.splitlines():
            if line.startswith(("How the reference pictures", "For the target video")):
                body = text.replace(line, "", 1).strip()
    subjects: dict[str, str] = {}
    for m in re.finditer(r"<Subject (\d+)>\s+is\s+(.+)", parts.get("subject_definitions", "")):
        subjects[m.group(1)] = m.group(2).split(",")[0].strip().rstrip(".")
    body = re.sub(r"<Subject (\d+)>", lambda m: subjects.get(m.group(1), "the character"), body)
    shots = [int(n) for n in re.findall(r"\[Shot\s+(\d+)(?:\s*,[^\]\n]*)?\]", body, re.I)]
    out: list[str] = []
    head = alignment_line(task, duration, max(shots) if shots else 1)
    if head:
        out += [head, ""]
    out.append("integrated_multimodal_description: " + body)
    out.append("\noverall_soundscape: " + (parts.get("overall_soundscape") or "N/A"))
    out.append("\nnon_diegetic_music: " + (parts.get("non_diegetic_music") or "N/A"))
    return "\n".join(out)


CHARACTER_DIRECTION = (
    "Use <Picture 1> as the main character's identity reference. Preserve the same facial features, "
    "hair and build across shots. Follow the requested action, setting and camera angle independently "
    "of the portrait's pose and background."
)


def _identity_line(n: int, assigned: bool = False) -> str:
    return CHARACTER_DIRECTION if n == 1 and not assigned else (
        f"Match <Subject {n}> to <Picture {n}>. Keep this person's identity distinct from the other subjects."
    )


_LEAD_LABEL = " This is <Subject 1>."
_DETAILS = " Key appearance details to retain: "
_ROLE = " Story role: "
_IDENTITIES = (CHARACTER_DIRECTION, *(_identity_line(n, True) for n in (1, 2, 3)))


def _co_leads(images: list[dict]) -> bool:
    return sum(a.get("cast_role", {}).get("role") == "lead" for a in images) > 1


def _character_direction(item: dict[str, Any], n: int, *, multiple: bool = False, shared: bool = False) -> str:
    # The name is a local library label. Only appearance notes go to the models.
    role = item.get("cast_role", {})
    detail = role.get("appearance") or item.get("character_profile", {}).get("description")
    direction = _identity_line(n, bool(role))
    if role:
        billing = ("equal co-lead" if shared else "lead") if role["role"] == "lead" else "supporting character"
        direction += _ROLE + billing + ". Preserve face, hair, build and voice across shots."
        for key, label in (("outfit", "Wardrobe"), ("voice", "Voice"), ("personality", "Personality"),
                           ("action", "Story goal and movement")):
            if role.get(key):
                direction += f" {label}: {role[key]}."
    if item.get("supplements"):
        direction += f" For <Subject {n}> use " + ", ".join(item["supplements"]) + "."
    elif multiple and n == 1 and not role:
        direction += _LEAD_LABEL
    return direction + (_DETAILS + detail if detail else "")


def _remove_identity(line: str, current: list[str]) -> str:
    content = line.lstrip()
    if not content.startswith(_IDENTITIES):
        return line
    # An edit can move the dialogue onto the same line as a frozen identity
    # instruction. Strip that exact instruction, preserving the appended text.
    for cue in current:
        if content.startswith(cue):
            tail = content[len(cue):]
            # A shorter current profile can itself be a prefix of a stale one.
            if (_DETAILS in cue or _ROLE in cue) and not re.search(r'<d>|[“「"]', tail, re.I):
                break
            if tail.strip() and not tail.startswith((_DETAILS, _ROLE, _LEAD_LABEL, " For <Subject ")):
                return tail.lstrip()
    # A previous cast or profile can leave behind stale picture/voice labels.
    identity = next(prefix for prefix in _IDENTITIES if content.startswith(prefix))
    tail = content[len(identity):].removeprefix(_LEAD_LABEL)
    return "" if tail.startswith((_DETAILS, _ROLE, " For <Subject ")) else tail.lstrip()


def with_character_reference(text: str, chosen: dict[str, list[dict[str, Any]]],
                             *, active: set[int] | None = None) -> str:
    """Apply the same identity guidance to plain prompts and edited H3 sections."""
    if not chosen.get("image") or not chosen["image"][0].get("character"):
        return text
    people = [(i, item) for i, item in enumerate(chosen["image"], 1) if item.get("character")]
    shared = _co_leads(chosen["image"])
    directions = [_character_direction(item, i, multiple=len(people) > 1, shared=shared) for i, item in people
                  if active is None or i in active]
    # Older drafts and repeated edits may contain several separate generated
    # lines, including co-stars after a blank line or a user-written sentence.
    text = re.sub(r"(?im)^([ \t]*retention_analysis:)[ \t]*(?=\S)", r"\1\n", text, count=1)
    text = "".join(_remove_identity(line, directions) for line in text.splitlines(keepends=True))
    if not directions:
        return text
    section = re.search(r"(?im)^[ \t]*retention_analysis:[ \t]*\r?\n", text)
    pos = section.end() if section else 0
    return text[:pos] + "\n".join(directions) + "\n" + text[pos:]


def continuation_prompt(text: str, frame_number: int) -> str:
    line = f"<Picture {frame_number}> is the last frame of the previous clip; the video continues directly from it."
    sound = re.search(r"(?im)^[ \t]*(?:overall_soundscape|non_diegetic_music)[ \t]*:", text)
    if sound:
        head = text[:sound.start()].rstrip()
        tail = text[sound.start():]
        return f"{head}\n{line}\n\n{tail}"
    return f"{text}\n{line}"


_DIALOGUE_MASK = re.compile(r'<d\b[^<>]*>(?:(?!<d\b).)*?</d\s*>|“[^”]*”|「[^」]*」|『[^』]*』|"[^"\n]*"', re.S | re.I)
_RANGE_SEC_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*([-–])\s*(\d+(?:\.\d+)?)\s*s\b")
_BEAT_SEC_RE = re.compile(r"\b(at|by|around|from|to|until|after)\s+(\d+(?:\.\d+)?)\s*s\b", re.I)
_MMSS_RE = re.compile(r"\b(\d{2}):(\d{2})\.(\d{1,3})\b")


def shift_continuation_timestamps(text: str, offset_seconds: float) -> str:
    """Offset local visual timestamps by MotionContext's leading context duration."""
    if not text or not offset_seconds or offset_seconds <= 0:
        return text
    sound = re.search(r"(?im)^[ \t]*(?:overall_soundscape|non_diegetic_music)[ \t]*:", text)
    visual = text[:sound.start()] if sound else text
    suffix = text[sound.start():] if sound else ""

    saved: list[str] = []

    def mask(m: re.Match[str]) -> str:
        saved.append(m.group(0))
        return f"\ue001{len(saved) - 1}\ue002"

    def fmt_num(raw: str, value: float) -> str:
        decimals = len(raw.split(".")[1]) if "." in raw else 1
        return f"{value:.{decimals}f}"

    body = _DIALOGUE_MASK.sub(mask, visual)

    def shift_range(m: re.Match[str]) -> str:
        a, dash, b = m.group(1), m.group(2), m.group(3)
        return f"{fmt_num(a, float(a) + offset_seconds)}{dash}{fmt_num(b, float(b) + offset_seconds)}s"

    def shift_beat(m: re.Match[str]) -> str:
        prep, val = m.group(1), m.group(2)
        return f"{prep} {fmt_num(val, float(val) + offset_seconds)}s"

    def shift_mmss(m: re.Match[str]) -> str:
        mins, secs, frac = int(m.group(1)), int(m.group(2)), m.group(3)
        total = mins * 60 + secs + float("0." + frac) + offset_seconds
        new_m = int(total // 60)
        rem = total - new_m * 60
        width = len(frac)
        return f"{new_m:02d}:{rem:0{3 + width}.{width}f}"

    body = _RANGE_SEC_RE.sub(shift_range, body)
    body = _BEAT_SEC_RE.sub(shift_beat, body)
    body = _MMSS_RE.sub(shift_mmss, body)
    body = re.sub(r"\ue001(\d+)\ue002", lambda m: saved[int(m.group(1))], body)
    return body + suffix


def raw_video_prompt(tagged_text: str, task: str, duration: float, chosen: dict[str, list[dict[str, Any]]], extend_src: dict[str, Any] | None) -> str:
    if task == "Ref2VA":
        if extend_src:
            return continuation_prompt(tagged_text, len(chosen.get("image", [])))
        return tagged_text
    head = alignment_line(task, duration)
    return (head + "\n\n" if head else "") + tagged_text


def replace_mentions(
    text: str,
    tray_by_kind: dict[str, list[dict[str, Any]]],
    *,
    pin_first_image: bool = False,
    pinned_images: int = 0,
) -> tuple[str, dict[str, list[dict[str, Any]]]]:
    """Convert @图片1 / @视频1 / @音频1 into <Picture 1> / <Video 1> / <Audio 1> and collect used items."""
    chosen: dict[str, list[dict[str, Any]]] = {"image": [], "video": [], "audio": []}
    if not MENTION_RE.search(text):
        return text, {kind: list(tray_by_kind.get(kind, [])) for kind in chosen}

    seen: dict[tuple[str, int], int] = {}
    pinned = max(int(pin_first_image), pinned_images)
    for i, item in enumerate(tray_by_kind.get("image", [])[:pinned], 1):
        chosen["image"].append(item)
        seen[("image", i)] = i

    def _sub(match: re.Match[str]) -> str:
        raw_kind = match.group(1)
        idx = int(match.group(2))
        kind = MENTION_KIND.get(raw_kind) or MENTION_KIND.get(raw_kind.lower())
        if not kind:
            return match.group(0)
        pool = tray_by_kind.get(kind, [])
        if idx < 1 or idx > len(pool):
            raise ValueError(f"引用了 {match.group(0)}，但素材槽里只有 {len(pool)} 个{CHINESE_NAME[kind]}。")
        key = (kind, idx)
        if key not in seen:
            chosen[kind].append(pool[idx - 1])
            seen[key] = len(chosen[kind])
        return f"<{LABEL[kind]} {seen[key]}>"

    return MENTION_RE.sub(_sub, text), chosen


def _jpeg_b64(im: Image.Image) -> str:
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _http_json(url: str, payload: dict[str, Any] | None = None, headers: dict[str, str] | None = None, timeout: int = 300, retries: int = 2) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST" if data is not None else "GET",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    for name, value in (headers or {}).items():
        req.add_unredirected_header(name, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 402:
            exc.close()
            raise RuntimeError(BILLING_ERROR) from None
        if exc.code == 429:
            exc.close()
            raise RuntimeError(RATE_ERROR) from None
        if exc.code in (408, 504):
            exc.close()
            raise RuntimeError(TIMEOUT_ERROR) from None
        if exc.code in (500, 502, 503) and retries > 0 and payload is None:
            exc.close()
            time.sleep(2.5)
            return _http_json(url, payload, headers, timeout, retries - 1)
        if exc.code >= 500:
            exc.close()
            raise RuntimeError(f"改写服务返回 HTTP {exc.code}，服务暂不可用。请核对用量后手动重试。") from None
        detail = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(detail)
            if isinstance(parsed, list) and parsed:
                parsed = parsed[0]
            err = parsed.get("error", detail)
            detail = err.get("message", err) if isinstance(err, dict) else err
        except Exception:
            pass
        raise RuntimeError(f"LLM HTTP {exc.code}：{str(detail)[:600]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(TIMEOUT_ERROR if isinstance(exc.reason, TimeoutError) else CONNECTION_ERROR) from None
    except TimeoutError:
        raise RuntimeError(TIMEOUT_ERROR) from None
    except (http.client.HTTPException, OSError):
        raise RuntimeError(CONNECTION_ERROR) from None


def check_destination(rw: dict[str, Any], request: dict[str, Any]) -> None:
    """Reject a stale browser confirmation before sending any content to a model."""
    provider = rw.get("provider")
    if (provider not in ("gemini", "openai") or request.get("expected_provider") != provider
            or (provider == "openai" and request.get("expected_url") != rw[provider]["base_url"])
            or ("expected_model" in request and request["expected_model"] != rw[provider].get("model"))):
        raise ValueError("改写服务已改变，请刷新页面并重新确认。")


def _openai_endpoint(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("尚未填写 OpenAI 兼容接口地址（Base URL）。")
    return base if base.endswith("/chat/completions") else base + "/chat/completions"


def _call_gemini(gm: dict[str, Any], rw: dict[str, Any], system: str, parts: list[tuple[str, Any]],
                 max_tokens: int | None = None, *, automatic: bool = False) -> str:
    if not gm.get("api_key"):
        raise ValueError("尚未配置 Gemini API Key，请在「设置」中填写。")
    model = (gm.get("model") or "gemini-2.5-flash").strip()
    contents = [
        {"text": val} if kind == "text" else {"inline_data": {"mime_type": "image/jpeg", "data": _jpeg_b64(val)}}
        for kind, val in parts
    ]
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": contents}],
        "generationConfig": {
            "temperature": float(rw.get("temperature", 0.7)),
            "topP": float(rw.get("top_p", 0.85)),
            "maxOutputTokens": int(max_tokens or rw.get("max_length", 8192)),
        },
    }
    if system:
        payload["system_instruction"] = {"parts": [{"text": system}]}
    out = _http_json(
        f"{GEMINI_BASE}/models/{urllib.parse.quote(model)}:generateContent",
        payload,
        {"x-goog-api-key": gm["api_key"]},
        **({"retries": 0} if automatic else {}),
    )
    try:
        if automatic and out["candidates"][0].get("finishReason", "STOP") != "STOP":
            raise ValueError("AI 导演未返回完整分镜。")
        return "".join(
            p.get("text", "") for p in out["candidates"][0]["content"]["parts"] if not p.get("thought")
        ).strip()
    except (KeyError, IndexError) as exc:
        raise RuntimeError("Gemini 未返回文本：" + json.dumps(out, ensure_ascii=False)[:400]) from exc


def _call_openai(oa: dict[str, Any], rw: dict[str, Any], system: str, parts: list[tuple[str, Any]],
                 max_tokens: int | None = None, *, automatic: bool = False) -> str:
    endpoint = _openai_endpoint(oa.get("base_url", ""))
    url = urllib.parse.urlsplit(endpoint)
    deepseek = url.scheme == "https" and url.netloc.lower() in ("api.deepseek.com", "api.deepseek.com:443")
    model = (oa.get("model") or "").strip() or ("deepseek-flash" if deepseek else "gpt-4o-mini")
    if deepseek and model == "deepseek-v4-pro" and any(kind == "image" for kind, _ in parts):
        raise ValueError("deepseek-v4-pro 不支持图片输入，请在设置中改用 deepseek-flash。")
    content = [
        {"type": "text", "text": val}
        if kind == "text"
        else {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _jpeg_b64(val)}}
        for kind, val in parts
    ]
    messages: list[dict[str, Any]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": content})
    payload = {
        "model": model,
        "messages": messages,
        "temperature": float(rw.get("temperature", 0.7)),
        "top_p": float(rw.get("top_p", 0.85)),
        "max_tokens": int(max_tokens or rw.get("max_length", 8192)),
    }
    # The HTTP API accepts this at the top level. Generic compatible endpoints
    # may reject it, even if the model name happens to match.
    if deepseek and model in _DEEPSEEK_FLASH:
        payload["thinking"] = {"type": "disabled"}
    headers = {"Authorization": "Bearer " + oa["api_key"]} if oa.get("api_key") else {}
    out = _http_json(endpoint, payload, headers, **({"retries": 0} if automatic else {}))
    try:
        if automatic and out["choices"][0].get("finish_reason", "stop") != "stop":
            raise ValueError("AI 导演未返回完整分镜。")
        text = out["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("OpenAI 接口未返回内容：" + json.dumps(out, ensure_ascii=False)[:400]) from exc
    if isinstance(text, list):
        text = "".join(c.get("text", "") for c in text if isinstance(c, dict))
    return re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.S).strip()


def video_reference_parts(
    rw: dict[str, Any],
    text: str,
    chosen: dict[str, list[dict[str, Any]]],
    *,
    h3_sections: bool = True,
    vary_cast: bool = False,
    active: set[int] | None = None,
) -> list[tuple[str, Any]]:
    """Label references once, preserving the order used by the ComfyUI graph."""
    side = int(rw.get("image_side", 768))
    parts: list[tuple[str, Any]] = []
    shared = _co_leads(chosen.get("image", []))
    if shared and active is None:
        text += ("\nTreat all co-leads as equal protagonists. Give each meaningful initiative and reactions "
                 "across the story. Respect explicit shot and dialogue assignments. Keep faces, outfits, "
                 "actions and speaking voices tied to their own reference numbers.\n")
    for kind in ("image", "video", "audio"):
        for idx, item in enumerate(chosen.get(kind, []), start=1):
            if active is not None and item.get("cast_owner") and item["cast_owner"] not in active:
                continue
            label = f"<{LABEL[kind]} {idx}>"
            text += f"{CHINESE_NAME[kind]}{idx} / reference {kind} {idx}: {label}."
            if kind == "image" and item.get("character"):
                text += f" {_character_direction(item, idx, shared=shared)}\n"
                if h3_sections:
                    scope = "only in clips where this person appears" if vary_cast else "for every clip"
                    text += (f"Define this person as <Subject {idx}> in subject_definitions "
                             f"and link them to <Picture {idx}> in retention_analysis {scope}. ")
                text += "The portrait does not prescribe a starting frame.\n"
            local_path = Path(item["local_path"])
            if kind == "image" and local_path.is_file():
                with Image.open(local_path) as im:
                    parts += [("text", text), ("image", pad_square(im, side))]
                text = ""
            elif kind == "video" and local_path.is_file():
                src_dur, frames = extract_sparse_frames(local_path, int(rw.get("video_frames", 8)))
                text += f"{label} duration: {src_dur:.2f}s. Sparse frames follow in source order."
                for ts, im in frames:
                    text += f"{label} frame near {ts:.2f}s."
                    parts += [("text", text), ("image", pad_square(im, side))]
                    text = ""
    if text:
        parts.append(("text", text))
    return parts


def rewrite_video_prompt(
    cfg: dict[str, Any],
    tagged_text: str,
    chosen: dict[str, list[dict[str, Any]]],
    task: str,
    duration: float,
    extend_src: dict[str, Any] | None = None,
    *,
    action_logic: bool = True,
    action_notes: str = "",
    on_camera: list | None = None,
    sound_mode: str = "original",
    story_style: str = "cinematic",
) -> dict[str, Any]:
    logic = actions.options({"action_logic": action_logic, "action_notes": action_notes})
    rw = cfg["rewriter"]
    provider = rw.get("provider", "gemini")

    has_cjk = bool(re.search(r"[\u3400-\u9fff]", tagged_text))
    names = (
        {"Subject": "主体", "Picture": "图片", "Video": "视频", "Audio": "音频"}
        if has_cjk
        else {"Subject": "subject ", "Picture": "image ", "Video": "video ", "Audio": "audio "}
    )
    original = re.sub(r"<(Subject|Picture|Video|Audio)\s+(\d+)>", lambda m: names[m.group(1)] + m.group(2), tagged_text.strip())

    text = f"Target video duration: {duration:.6f} seconds.\n"
    if task == "Ref2VA":
        if chosen.get("image"):
            text += "Inspect the reference images labeled <Picture N> and use them according to the user's instructions.\n"
        if extend_src:
            k = len(chosen.get("image", []))
            text += (
                f"<Picture {k}> is the last frame of the previous clip. The target video is its direct continuation: "
                f"it starts exactly from <Picture {k}> and carries the same scene, characters and motion forward.\n"
            )
        if chosen.get("video"):
            text += "Video frames are sparse samples of their labeled <Video N>; timestamps refer to source time, not target cuts.\n"
        if chosen.get("audio"):
            text += (
                "The user has also provided reference audio, but you do not know its actual content and should not guess. "
                "Enhance the prompt according to the user's instructions.\n"
            )
    else:
        text += f"Task: {task}.\n"
        if task == "I2VA":
            text += "<Picture 1> is the actual first frame of the video at 0.00 seconds.\n"
        elif task == "FL2VA":
            text += f"<Picture 1> is the first frame at 0.00 seconds and <Picture 2> is the last frame at {duration:.2f} seconds.\n"
        elif task == "L2VA":
            text += f"<Picture 1> is the final frame of the video at {duration:.2f} seconds.\n"

    text += (
        "Choose shots that best express the original intent. "
        "Allocate shot durations and cut timing within the target duration according to content and pacing. "
        "Respect explicit shot requests, reference constraints and the guide's transition rules.\n"
        f"Original prompt:\n{original}\n"
    )

    if logic.get("action_notes"):
        text += f"action_notes: {logic['action_notes']}\n"
    if on_camera is not None:
        text += "On-camera assignments: " + json.dumps(on_camera, ensure_ascii=False) + "\n"
    active = None if on_camera is None else {row["subject"] for row in on_camera}
    parts = video_reference_parts(rw, text, chosen, active=active)

    if task == "Ref2VA":
        system = SYSTEM_REF + get_guide_text("ref")
    else:
        system = SYSTEM_BASE.format(task=task) + get_guide_text("base")
    system += story_style_instruction(story_style) + actions.instructions(logic) + sound_prompt.instruction(sound_mode)
    if on_camera is not None:
        system += ("\nUse only the specified performers, in order. An empty cast means an empty cutaway. "
                   "Keep original reference numbers even if there are gaps. Keep spoken words and speakers "
                   "exact. Do not repeat separately assigned lines.")

    t0 = time.time()
    if provider == "openai":
        out = _call_openai(rw["openai"], rw, system.strip(), parts)
    else:
        out = _call_gemini(rw["gemini"], rw, system.strip(), parts)

    out = re.sub(r"^```\w*\n|\n```$", "", out.strip())
    if task != "Ref2VA":
        out = normalize_base(out, task, duration)
    out = sound_prompt.apply(out, sound_mode)

    used = round(time.time() - t0, 1)
    with storage_transaction():
        stats = load_json(STATS_PATH, DEFAULT_STATS)
        stats["rewrite"] = round(float(stats.get("rewrite", 8.0)) * 0.6 + used * 0.4, 1)
        save_json(STATS_PATH, stats)
    return {"prompt": out, "seconds_used": used, "task": task, "provider": provider}


def _image_for_rewrite(path: Path, side: int) -> Image.Image:
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((side, side))
        return image


def _call_image_rewriter(
    rw: dict[str, Any], system: str, parts: list[tuple[str, Any]], task: str
) -> dict[str, Any]:
    provider = rw.get("provider", "gemini")
    if provider not in ("openai", "gemini"):
        raise ValueError(f"不支持的改写后端：{provider}")
    t0 = time.monotonic()
    if provider == "openai":
        out = _call_openai(rw["openai"], rw, system, parts, max_tokens=2048)
    else:
        out = _call_gemini(rw["gemini"], rw, system, parts, max_tokens=2048)
    out = re.sub(r"^```\w*\n|\n```$", "", out.strip())
    return {"prompt": out, "seconds_used": round(time.monotonic() - t0, 1), "task": task, "provider": provider}


def rewrite_image_prompt(cfg: dict[str, Any], tagged_text: str, refs: list[dict[str, Any]]) -> dict[str, Any]:
    rw = cfg["rewriter"]
    side = int(rw.get("image_side", 768))
    spec = (GUIDES_DIR / "h3_image_spec.txt").read_text(encoding="utf-8")
    system = spec + "\n\nReturn only the final rewritten prompt as plain text."
    parts: list[tuple[str, Any]] = [("text", f"User input: {tagged_text}\nNumber of input images: {len(refs)}")]
    for idx, item in enumerate(refs, start=1):
        path = Path(item["local_path"])
        if path.is_file():
            parts += [("text", f"<Picture {idx}>:"), ("image", _image_for_rewrite(path, side))]
    result = _call_image_rewriter(rw, system, parts, "Edit" if refs else "T2I")
    out = result["prompt"]
    m = re.search(r"\{.*\}", out, flags=re.S)
    if m:
        try:
            parsed = json.loads(m.group(0))
            out = str(
                parsed.get("expanded_caption")
                or parsed.get("rewritten_prompt")
                or parsed.get("prompt")
                or out
            ).strip()
        except ValueError:
            pass
    result["prompt"] = out
    return result


def strip_sd_references(text: str) -> str:
    """Stable Diffusion conditions on an image latent, so CLIP needs no numbered image labels."""
    text, count = re.subn(r"<\s*(?:Picture|Image)\s*\d+\s*>|@(?:图片|圖片|Image)\s*\d+", "", text, flags=re.I)
    if not count:
        return text.strip()
    text = re.sub(r"[,，](?:[ \t]*[,，])+", ",", text)
    return re.sub(r"[ \t]+", " ", text).strip(" \t\r\n,，")


def _sd_positive_prompt(raw: str) -> str:
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("SD 提示词改写返回的 JSON 不完整，请重试。") from exc
        raw = data.get("positive_prompt") or data.get("prompt") or data.get("rewritten_prompt") or ""
        if not isinstance(raw, str):
            raise ValueError("SD 提示词改写应返回英文正向提示词。")
    # Some providers add headings or a separate negative prompt despite the instruction.
    raw = re.split(r"(?:^|\s)\**(?:negative(?: prompt)?|负(?:向|面)提示词)\**\s*[:：]", raw, maxsplit=1, flags=re.I)[0]
    raw = re.sub(r"^\s*\**(?:positive(?: prompt)?|prompt|正向提示词)\**\s*[:：]\**", "", raw, flags=re.I)
    prompt = strip_sd_references(" ".join(raw.split()))
    if not re.search("[a-zA-Z]", prompt):
        raise ValueError("改写未返回有效的 SD 英文正向提示词，请重试或手动输入。")
    return prompt


def rewrite_sd_prompt(
    cfg: dict[str, Any], tagged_text: str, refs: list[dict[str, Any]], engine: str,
) -> dict[str, Any]:
    """Rewrite only the positive prompt when the caller explicitly requests it."""
    if len(refs) > 1:
        raise ValueError("Stable Diffusion 图生图仅支持一张输入图。")
    if engine == "sdxl":
        style = "Stable Diffusion XL. Use compact natural English phrases."
    elif engine == "sd15":
        style = "Stable Diffusion 1.5. Use short comma-separated visual tags."
    else:
        raise ValueError(f"不支持的 Stable Diffusion 引擎：{engine}")
    system = (
        "Write one concise English CLIP positive prompt for " + style + " "
        "Describe the final image. Prioritize the main subject, composition and requested changes, "
        "then lighting, setting, palette and style. Preserve explicit constraints, exact quoted text "
        "and LoRA trigger tokens verbatim. "
        "Use up to 45 words. Return a single plain-text line without headings, explanations, "
        "image placeholders, negative prompts or generation settings."
    )
    rw = cfg["rewriter"]
    request = strip_sd_references(tagged_text)
    if not request:
        raise ValueError("请先输入图片描述。")
    parts: list[tuple[str, Any]] = [("text", request)]
    if refs:
        path = Path(refs[0]["local_path"])
        if not path.is_file():
            raise ValueError("图生图输入图不存在，请重新导入素材。")
        system += " Keep the input image's recognizable features except where the user requests changes."
        parts.append(("image", _image_for_rewrite(path, int(rw.get("image_side", 768)))))
    result = _call_image_rewriter(rw, system, parts, "I2I" if refs else "T2I")
    result["prompt"] = _sd_positive_prompt(result["prompt"])
    return result


def test_provider(cfg: dict[str, Any], provider: str, override: dict[str, Any] | None = None, *,
                  vision: bool = False) -> dict[str, Any]:
    if provider not in ("gemini", "openai"):
        raise ValueError(f"不支持的改写后端：{provider}")
    conf = dict(cfg["rewriter"].get(provider) or {})
    if provider == "openai" and override and "base_url" in override:
        if openai_binding(override["base_url"]) != openai_binding(conf.get("base_url", "")):
            # Both the chat ping and the model list must use the same credentials.
            # Local servers may accept a test without an API key.
            conf.pop("api_key", None)
        conf["base_url"] = override["base_url"]
    for k, v in (override or {}).items():
        if k == "api_key":
            key = v.strip() if isinstance(v, str) else ""
            if key == "__CLEAR__":
                conf.pop(k, None)
            elif key:
                conf[k] = key
        elif v not in ("", None):
            conf[k] = v
    rw = {"temperature": 0.2, "top_p": 0.9}
    if vision:
        # A random pattern distinguishes a multimodal reply from a generic "OK".
        colors = {"R": "#ff0000", "B": "#0000ff", "Y": "#ffff00", "G": "#00ff00"}
        answer = "".join(secrets.SystemRandom().sample(list(colors), 4))
        picture = Image.new("RGB", (256, 96))
        for i, letter in enumerate(answer):
            picture.paste(colors[letter], (i * 64, 0, (i + 1) * 64, 96))
        question = "Read four vertical stripes from left to right. R=red B=blue Y=yellow G=green. Return only four letters."
        call = _call_gemini if provider == "gemini" else _call_openai
        started = time.monotonic()
        reply = call(conf, rw, "", [("text", question), ("image", picture)], max_tokens=256)
        if re.sub(r"[\s,，.。-]", "", reply).upper() != answer:
            raise ValueError("未能正确识别测试色条，请核对模型名称和看图能力。文字功能可单独验证。")
        return {"ok": True, "vision": True, "ms": int((time.monotonic() - started) * 1000)}
    ping = [("text", "Reply with the single word OK.")]
    t0 = time.time()
    models: list[str] = []
    if provider == "gemini":
        reply = _call_gemini(conf, rw, "", ping, max_tokens=256)
        try:
            listed = _http_json(
                f"{GEMINI_BASE}/models?pageSize=200",
                headers={"x-goog-api-key": conf["api_key"]},
                timeout=20,
            )
            models = [
                m["name"].split("/", 1)[-1]
                for m in listed.get("models", [])
                if "generateContent" in m.get("supportedGenerationMethods", []) and "gemini" in m["name"]
            ]
        except Exception:
            pass
    else:
        reply = _call_openai(conf, rw, "", ping, max_tokens=256)
        try:
            base = _openai_endpoint(conf.get("base_url", "")).rsplit("/chat/completions", 1)[0]
            headers = {"Authorization": "Bearer " + conf["api_key"]} if conf.get("api_key") else {}
            listed = _http_json(base + "/models", headers=headers, timeout=20)
            models = [str(m["id"]) for m in listed.get("data", []) if isinstance(m, dict) and "id" in m]
        except Exception:
            pass
    return {"ok": True, "reply": reply[:80], "ms": int((time.time() - t0) * 1000), "models": models}
