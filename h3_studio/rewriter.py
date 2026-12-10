"""External LLM prompt rewriter (Gemini & OpenAI-compatible) for MiniMax H3 & P-H3-Image."""
from __future__ import annotations

import base64
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from .config import DEFAULT_STATS, GUIDES_CACHE_DIR, GUIDES_DIR, STATS_PATH, STORAGE_LOCK, load_json, save_json
from .media import extract_sparse_frames, pad_square

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
HF_GUIDE_BASE = "https://huggingface.co/MiniMaxAI/MiniMax-H3/resolve/main/docs"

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

SYSTEM_REF = (
    "You enhance prompts for reference-conditioned video and audio generation (Ref2VA). "
    "Infer reference roles from the user's prompt and supplied media. "
    "Preserve intent and explicit constraints while adding relevant visual and sound details. "
    "Keep any spoken dialogue in its original language inside <d>[Language] ...</d> tags. "
    "Follow the guide below and return only its six sections in order, "
    "with plain-text headers on separate lines and no Markdown fences.\n\n"
)

SYSTEM_BASE = (
    "You enhance prompts for video and audio generation ({task}). "
    "Preserve intent and explicit constraints while adding relevant visual and sound details. "
    "Keep any spoken dialogue in its original language inside <d>[Language] ...</d> tags. "
    "Follow the guide below. Return the alignment instruction line if the task has one, then only the three core "
    "sections integrated_multimodal_description, overall_soundscape and non_diegetic_music, "
    "with plain-text headers and no Markdown fences.\n\n"
)

FALLBACK_GUIDE_REF = """MiniMax H3 Ref2VA Prompt Specification (Concise Built-in Fallback):
Output exactly six plain-text sections in this exact order (no markdown code fences):

subject_definitions:
Define each visual subject referenced from <Picture N> or <Video N> as <Subject 1>, <Subject 2>, etc. Describe exact appearance, hair, clothing, accessories, and setting faithfully matching the supplied images.

summary:
One concise paragraph summarizing the target video style, action, pacing, and audio tone.

retention_analysis:
List each <Subject N> and reference (<Picture N>, <Video N>, <Audio N>) with what must remain visually or acoustically preserved across shots.

detailed_description:
Break the video into timestamped shots ([Shot 1], [Shot 2], ...) spanning 0.00s to target duration. Describe camera framing, camera movement, visible actions, lighting, facial expressions, and spoken dialogue as: (S1) speaks: <d>[Chinese] exact dialogue</d>. Aim for 300-500 English words total.

overall_soundscape:
Describe ambient room tone, environmental sounds, and foley SFX.

non_diegetic_music:
Describe background score/music (or 'N/A' if no background music).
"""

FALLBACK_GUIDE_BASE = """MiniMax H3 Base (T2VA / I2VA / FL2VA / L2VA) Prompt Specification (Concise Built-in Fallback):
Output plain text with no markdown fences:
1. If I2VA, FL2VA, or L2VA, start with the exact alignment sentence on line 1.
2. Then output exactly three sections:

integrated_multimodal_description:
Describe global visual style, lighting, color palette, camera grammar, and a timestamped shot-by-shot timeline ([Shot 1, 0.0-Xs], ...) covering the exact target duration. Describe visible actions, camera moves, sound effects, and any spoken lines using <d>[Language] exact dialogue</d>. Aim for 280-450 English words.

overall_soundscape:
Describe environmental ambience and diegetic audio.

non_diegetic_music:
Describe background music (or 'N/A').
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
            req = urllib.request.Request(url, headers={"User-Agent": "H3-Colab-Studio/0.1"})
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
    shots = [int(n) for n in re.findall(r"\[Shot (\d+)\]", body)]
    out: list[str] = []
    head = alignment_line(task, duration, max(shots) if shots else 1)
    if head:
        out += [head, ""]
    out.append("integrated_multimodal_description: " + body)
    out.append("\noverall_soundscape: " + (parts.get("overall_soundscape") or "N/A"))
    out.append("\nnon_diegetic_music: " + (parts.get("non_diegetic_music") or "N/A"))
    return "\n".join(out)


def raw_video_prompt(tagged_text: str, task: str, duration: float, chosen: dict[str, list[dict[str, Any]]], extend_src: dict[str, Any] | None) -> str:
    if task == "Ref2VA":
        if extend_src:
            k = len(chosen.get("image", []))
            tagged_text += f"\n<Picture {k}> is the last frame of the previous clip; the video continues directly from it."
        return tagged_text
    head = alignment_line(task, duration)
    return (head + "\n\n" if head else "") + tagged_text


def replace_mentions(text: str, tray_by_kind: dict[str, list[dict[str, Any]]]) -> tuple[str, dict[str, list[dict[str, Any]]]]:
    """Convert @图片1 / @视频1 / @音频1 into <Picture 1> / <Video 1> / <Audio 1> and collect used items."""
    chosen: dict[str, list[dict[str, Any]]] = {"image": [], "video": [], "audio": []}
    seen: dict[tuple[str, int], int] = {}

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

    if MENTION_RE.search(text):
        tagged = MENTION_RE.sub(_sub, text)
    else:
        tagged = text
        for kind in ("image", "video", "audio"):
            chosen[kind] = list(tray_by_kind.get(kind, []))
    return tagged, chosen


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
        headers={"Content-Type": "application/json", "User-Agent": "H3-Colab-Studio/0.1", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (500, 502, 503) and retries > 0:
            time.sleep(2.5)
            return _http_json(url, payload, headers, timeout, retries - 1)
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
        raise RuntimeError(f"无法连接 LLM 接口：{exc.reason}") from exc


def _openai_endpoint(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("尚未填写 OpenAI 兼容接口地址（Base URL）。")
    return base if base.endswith("/chat/completions") else base + "/chat/completions"


def _call_gemini(gm: dict[str, Any], rw: dict[str, Any], system: str, parts: list[tuple[str, Any]], max_tokens: int | None = None) -> str:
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
    )
    try:
        return "".join(
            p.get("text", "") for p in out["candidates"][0]["content"]["parts"] if not p.get("thought")
        ).strip()
    except (KeyError, IndexError) as exc:
        raise RuntimeError("Gemini 未返回文本：" + json.dumps(out, ensure_ascii=False)[:400]) from exc


def _call_openai(oa: dict[str, Any], rw: dict[str, Any], system: str, parts: list[tuple[str, Any]], max_tokens: int | None = None) -> str:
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
        "model": (oa.get("model") or "").strip() or "gpt-4o-mini",
        "messages": messages,
        "temperature": float(rw.get("temperature", 0.7)),
        "top_p": float(rw.get("top_p", 0.85)),
        "max_tokens": int(max_tokens or rw.get("max_length", 8192)),
    }
    headers = {"Authorization": "Bearer " + oa["api_key"]} if oa.get("api_key") else {}
    out = _http_json(_openai_endpoint(oa.get("base_url", "")), payload, headers)
    try:
        text = out["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("OpenAI 接口未返回内容：" + json.dumps(out, ensure_ascii=False)[:400]) from exc
    if isinstance(text, list):
        text = "".join(c.get("text", "") for c in text if isinstance(c, dict))
    return re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.S).strip()


def rewrite_video_prompt(
    cfg: dict[str, Any],
    tagged_text: str,
    chosen: dict[str, list[dict[str, Any]]],
    task: str,
    duration: float,
    extend_src: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rw = cfg["rewriter"]
    provider = rw.get("provider", "gemini")
    side = int(rw.get("image_side", 768))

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

    parts: list[tuple[str, Any]] = []
    for kind in ("image", "video", "audio"):
        for idx, item in enumerate(chosen.get(kind, []), start=1):
            label = f"<{LABEL[kind]} {idx}>"
            text += f"{CHINESE_NAME[kind]}{idx} / reference {kind} {idx}: {label}."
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

    if task == "Ref2VA":
        system = SYSTEM_REF + get_guide_text("ref")
    else:
        system = SYSTEM_BASE.format(task=task) + get_guide_text("base")

    t0 = time.time()
    if provider == "openai":
        out = _call_openai(rw["openai"], rw, system.strip(), parts)
    else:
        out = _call_gemini(rw["gemini"], rw, system.strip(), parts)

    out = re.sub(r"^```\w*\n|\n```$", "", out.strip())
    if task != "Ref2VA":
        out = normalize_base(out, task, duration)

    used = round(time.time() - t0, 1)
    with STORAGE_LOCK:
        stats = load_json(STATS_PATH, DEFAULT_STATS)
        stats["rewrite"] = round(float(stats.get("rewrite", 8.0)) * 0.6 + used * 0.4, 1)
        save_json(STATS_PATH, stats)
    return {"prompt": out, "seconds_used": used, "task": task, "provider": provider}


def rewrite_image_prompt(cfg: dict[str, Any], tagged_text: str, refs: list[dict[str, Any]]) -> dict[str, Any]:
    rw = cfg["rewriter"]
    provider = rw.get("provider", "gemini")
    side = int(rw.get("image_side", 768))
    spec = (GUIDES_DIR / "p_h3_image_spec.txt").read_text(encoding="utf-8")
    system = spec + "\n\nReturn only the final rewritten prompt as plain text."
    parts: list[tuple[str, Any]] = [("text", f"User input: {tagged_text}\nNumber of input images: {len(refs)}")]
    for idx, item in enumerate(refs, start=1):
        lp = Path(item["local_path"])
        if lp.is_file():
            with Image.open(lp) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((side, side))
                parts += [("text", f"<Picture {idx}>:"), ("image", im.copy())]
    t0 = time.time()
    if provider == "openai":
        out = _call_openai(rw["openai"], rw, system, parts, max_tokens=2048)
    else:
        out = _call_gemini(rw["gemini"], rw, system, parts, max_tokens=2048)
    out = re.sub(r"^```\w*\n|\n```$", "", out.strip())
    m = re.search(r"\{.*\}", out, flags=re.S)
    if m:
        try:
            parsed = json.loads(m.group(0))
            out = str(parsed.get("rewritten_prompt") or parsed.get("prompt") or out).strip()
        except ValueError:
            pass
    return {"prompt": out, "seconds_used": round(time.time() - t0, 1), "task": "Edit" if refs else "T2I", "provider": provider}


def test_provider(cfg: dict[str, Any], provider: str, override: dict[str, Any] | None = None) -> dict[str, Any]:
    if provider not in ("gemini", "openai"):
        raise ValueError(f"不支持的改写后端：{provider}")
    conf = dict(cfg["rewriter"].get(provider) or {})
    for k, v in (override or {}).items():
        if v not in ("", None):
            conf[k] = v
    rw = dict(cfg["rewriter"], temperature=0.2, top_p=0.9)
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
