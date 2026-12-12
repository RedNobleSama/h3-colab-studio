"""Prepare a private portrait dataset and move trained SD adapters between Studio and Colab."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import tempfile
import time
import uuid
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

from . import config, projects, training
from .comfy_client import COMFY, MONITOR, ComfyError

MAX_BYTES = 1024**3


def _worker(req: dict) -> str:
    url = config.normalize_url(req.get("colab_url", ""))
    if not url or not config.worker_token(url):
        raise ValueError("请先在新版 Colab ③ 开启访问口令，然后在工作台填写地址、口令并完成连接检测。")
    return url


def _catalog(url: str) -> dict:
    catalog = COMFY.request_json(url, "/object_info", timeout=40)
    if not isinstance(catalog, dict):
        raise ValueError("未能读取 ComfyUI 节点清单，请检查 Colab ③。")
    return catalog


def check(req: dict) -> dict:
    return training.capabilities(_catalog(_worker(req)))


def _prepare_image(path: Path, dest: Path, side: int) -> bytes:
    """Bake orientation, discard metadata, and preserve the full face/body in a square canvas."""
    try:
        with Image.open(path) as image:
            if image.width * image.height > 50_000_000 or getattr(image, "is_animated", False):
                raise ValueError("请使用不超过 5000 万像素的静态训练图。")
            im = ImageOps.exif_transpose(image)
            if "A" in im.getbands() or "transparency" in im.info:
                alpha = im.convert("RGBA")
                im = Image.new("RGB", alpha.size, "white")
                im.paste(alpha, mask=alpha.getchannel("A"))
            else:
                im = im.convert("RGB")
            size = (side, side)
            subject = ImageOps.contain(im, size, Image.Resampling.LANCZOS)
            if subject.size == size:
                canvas = subject
            else:
                canvas = ImageOps.fit(im, size, Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(side / 24))
                canvas.paste(subject, ((side - subject.width) // 2, (side - subject.height) // 2))
            canvas.info.clear()
            canvas.save(dest, format="PNG")
            return hashlib.sha256(canvas.tobytes()).digest()
    except (OSError, Image.DecompressionBombError, ZeroDivisionError) as exc:
        raise ValueError("训练图片损坏或无法解码，请替换后重试。") from exc


def _dataset(req: dict, params: dict, directory: Path, names: list[str]) -> dict:
    from . import jobs
    index = {a["id"]: a for a in jobs.list_assets()}
    character = req.get("character_id")
    result = {}
    if character is not None:
        if not isinstance(character, str) or not index.get(character, {}).get("character_profile"):
            raise ValueError("人物档案不存在，请刷新素材库。")
        if character not in [item["id"] for item in params["images"]]:
            raise ValueError("训练该人物时请包含档案主图。")
        result.update(character_id=character, character_name=index[character]["character_profile"]["name"])
    seen = set()
    side = training.SIDES[params["engine"]]
    for i, (item, name) in enumerate(zip(params["images"], names, strict=True), 1):
        path = jobs._library_image_path(index.get(item["id"], {}))
        if path is None:
            raise ValueError(f"第 {i} 张训练图已丢失或类型不正确，请刷新素材库。")
        digest = _prepare_image(path, directory / name, side)
        if digest in seen:
            raise ValueError(f"第 {i} 张训练图与前面的图片内容相同，请换一张。")
        seen.add(digest)
    return result


def submit(req: dict) -> dict:
    from . import jobs
    if req.get("consent") is not True:
        raise ValueError("请先确认有权使用所选图片，并同意上传到 Colab 进行训练。")
    params = training.options(req)
    url = _worker(req)
    project = projects.job_fields(req)
    run = uuid.uuid4().hex
    names = training.filenames(run, len(params["images"]))
    key = hashlib.sha256(url.encode()).hexdigest()
    config.ensure_dirs()
    with config.file_lock(config.TMP_DIR / f".train-{key}.lock", blocking=False) as acquired:
        if not acquired:
            raise ValueError("正在给此算力端提交训练，请勿重复点击。")
        for item in jobs._read_jobs():
            if (item.get("mode") == "training" and item.get("colab_url") == url and
                    item["status"] in jobs.REMOTE_STATES):
                raise ValueError("该地址已有训练在排队或运行，请先查看任务进度。")
        with tempfile.TemporaryDirectory(dir=config.TMP_DIR, prefix="lora-") as folder:
            directory = Path(folder)
            character = _dataset(req, params, directory, names)
            # Verify the graph, checkpoint and Drive availability before sending any images.
            graph = training.build(params, run, names, _catalog(url))
            for name in names:
                if COMFY.upload_file(url, directory / name, remote_name=name, force=True) != name:
                    raise ComfyError("训练图上传后的文件名不一致，已停止，未提交训练。")
        jobs._prepare_gpu(config.load_config(), url, "training", params["checkpoint"])
        try:
            pid = COMFY.queue_prompt(url, graph, MONITOR.client_id)
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", pid):
                raise ValueError("无法识别训练任务编号")
            info = {k: params[k] for k in (
                "engine", "checkpoint", "name", "trigger", "steps", "rank", "learning_rate", "seed", "backup", "images"
            )}
            job = dict(info, **project, **character, id=pid, mode="training", task="人物 LoRA 训练",
                       image_count=len(names), run_id=run, created=time.time(), colab_url=url, status="queued")
            jobs._record_job(job)
        except Exception as exc:
            raise ComfyError(f"训练提交未确认，请先核对远端队列，勿重复提交。{exc}") from exc
    return job


def _filename(job: dict) -> str:
    return f"{job['name']}_{job['run_id']}.safetensors"


def output_fields(job: dict, history: dict) -> dict:
    """Accept only the output node and filename derived from our own job."""
    filename = _filename(job)
    relative = f"{job['engine']}/{filename}"
    expected = {"filename": filename, "subfolder": "H3LoRA", "type": "output"}
    node = (history.get("outputs") or {}).get("save_lora")
    if not isinstance(node, dict):
        raise ValueError("训练结束但找不到 LoRA 成品，请检查 Colab 输出节点。")
    files = node.get("files")
    digest = node.get("sha256")
    if (not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict)
            or any(files[0].get(k) != v for k, v in expected.items())
            or node.get("lora_name") != [relative] or not isinstance(digest, list) or len(digest) != 1
            or not isinstance(digest[0], str) or not re.fullmatch("[a-f0-9]{64}", digest[0])):
        raise ValueError("LoRA 成品名称或完整性信息与本次训练不符，未下载。")
    saved = node.get("drive_saved") == [True]
    warning = "Google Drive 备份未确认，请保管本机权重文件。" if job["backup"] and not saved else ""
    return dict(remote_output=expected, lora_name=relative, sha256=digest[0], drive_saved=saved, warning=warning)


def _validate(path: Path, job: dict) -> None:
    if path.is_symlink() or not path.is_file() or not 8 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("LoRA 文件缺失或大小异常。")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        size = int.from_bytes(stream.read(8), "little")
        if not 2 <= size <= min(path.stat().st_size - 9, 16 * 1024**2):
            raise ValueError("无法识别 LoRA 文件头，请重试下载。")
        try:
            header = json.loads(stream.read(size))
        except (ValueError, RecursionError) as exc:
            raise ValueError("LoRA 文件头损坏。") from exc
        meta = header.get("__metadata__") if isinstance(header, dict) else None
        fields = ("engine", "name", "trigger", "checkpoint", "steps", "rank", "run_id")
        if (not isinstance(meta, dict) or len(header) < 2
                or any(meta.get("h3_" + k) != str(job[k]) for k in fields)):
            raise ValueError("LoRA 文件与本次训练的参数不符。")
        stream.seek(0)
        while data := stream.read(1024 * 1024):
            digest.update(data)
    if not hmac.compare_digest(job["sha256"], digest.hexdigest()):
        raise ValueError("LoRA 文件校验失败，请重试下载。")


def download(job: dict) -> str:
    dest = config.OUTPUTS_DIR / _filename(job)
    if dest.exists():
        _validate(dest, job)
        return dest.name
    with tempfile.TemporaryDirectory(dir=config.OUTPUTS_DIR, prefix=".lora-") as tmp:
        partial = Path(tmp) / dest.name
        COMFY.download_view(job["colab_url"], job["remote_output"], partial, max_bytes=MAX_BYTES)
        _validate(partial, job)
        partial.replace(dest)
    return dest.name


def install(req: dict) -> str:
    from . import jobs
    url = _worker(req)
    job = jobs._get_job(req.get("job_id"))
    if (job.get("mode") != "training" or job.get("status") != "done"
            or job.get("local_file") != _filename(job)):
        raise ValueError("请先选择已下载到本机的 LoRA 训练结果。")
    path = config.OUTPUTS_DIR / job["local_file"]
    _validate(path, job)
    return COMFY.install_lora(url, path, job)


def progress(job: dict, snapshot: dict | None) -> dict:
    state = job["status"]
    steps = job["steps"]
    samples = (snapshot or {}).get("steps") or []
    current = min(steps, max(0, samples[-1][1])) if samples else 0
    eta = None
    if state == "downloading":
        label, percent = "下载并校验 LoRA 权重", 98
    elif job.get("cancel_requested"):
        label, percent = "等待中止确认", 0
    elif state == "queued" and not snapshot:
        label, percent = "等待 LoRA 训练", 1
    elif not current:
        label, percent = "加载底模并编码训练图片", 3
    elif current == steps:
        label, percent = "保存 LoRA 权重", 96
    else:
        label, percent = f"人物 LoRA 训练 {current}/{steps} 步", round(4 + 91 * current / steps)
        if len(samples) > 1 and current > samples[0][1]:
            speed = (samples[-1][0] - samples[0][0]) / (current - samples[0][1])
            eta = round(speed * (steps - current))
    return dict(stage=state, label=label, percent=percent, eta=eta, live=bool(snapshot),
                step=current, max=steps)
