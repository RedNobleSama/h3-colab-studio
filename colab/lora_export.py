"""ComfyUI character adapter output and offline-safe Drive restoration helpers."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile

MAX_BYTES = 1024 * 1024 * 1024
ENGINES = ("sdxl", "sd15")
RANKS = (4, 8, 16, 32)


def filename(engine, name, run_id):
    if (engine not in ENGINES or not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", name)
            or not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id)):
        raise ValueError("人物 LoRA 的引擎、名称或训练编号无效。")
    return f"{name}_{run_id}.safetensors"


def metadata(engine, name, run_id, trigger, checkpoint, steps, rank):
    filename(engine, name, run_id)
    if not isinstance(trigger, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,31}", trigger):
        raise ValueError("LoRA 触发词请用英文字母开头的 2–32 位字母、数字或下划线。")
    if (not isinstance(checkpoint, str) or not checkpoint.lower().endswith(".safetensors")
            or not checkpoint.isprintable() or any(p in ("", ".", "..") for p in checkpoint.split("/"))
            or ":" in checkpoint or "\\" in checkpoint):
        raise ValueError("LoRA 训练底模名称无效。")
    if type(steps) is not int or not 10 <= steps <= 2000 or type(rank) is not int or rank not in RANKS:
        raise ValueError("LoRA 的步数或秩无效。")
    return {"h3_engine": engine, "h3_name": name, "h3_run_id": run_id, "h3_trigger": trigger,
            "h3_checkpoint": checkpoint, "h3_steps": str(steps), "h3_rank": str(rank)}


def verify(path, engine, name, run_id):
    """Check the safetensors index, metadata and native LoRA projections without loading tensors."""
    from safetensors import SafetensorError, safe_open
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("无效或超过 1024 MiB 的 LoRA 文件。")
    try:
        with safe_open(str(path), framework="pt", device="cpu") as f:
            meta = f.metadata() or {}
            rank = int(meta["h3_rank"])
            expected = metadata(engine, name, run_id, meta["h3_trigger"], meta["h3_checkpoint"],
                                int(meta["h3_steps"]), rank)
            if any(meta.get(k) != v for k, v in expected.items()):
                raise ValueError("训练记录与 LoRA 元数据不符。")
            keys = set(f.keys())
            downs = {k.removesuffix(".lora_down.weight") for k in keys if k.endswith(".lora_down.weight")}
            ups = {k.removesuffix(".lora_up.weight") for k in keys if k.endswith(".lora_up.weight")}
            if not downs or downs != ups or "" in downs:
                raise ValueError("未找到完整的 LoRA 投影对。")
            for prefix in downs:
                down = f.get_slice(prefix + ".lora_down.weight").get_shape()
                up = f.get_slice(prefix + ".lora_up.weight").get_shape()
                if len(down) < 2 or len(up) < 2 or down[0] != rank or up[1] != rank or min(*down, *up) < 1:
                    raise ValueError("LoRA 张量形状与训练记录不符。")
    except (SafetensorError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError("无法识别人物 LoRA 文件，请使用工作台训练生成的原始文件。") from exc


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as src:
        while block := src.read(1024 * 1024):
            sha.update(block)
    return sha.hexdigest()


def model_dir(root, engine):
    if engine not in ENGINES:
        raise ValueError("未知的 LoRA 引擎。")
    path = Path(root) / "loras" / engine
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("人物 LoRA 目录不支持符号链接。")
    path.mkdir(exist_ok=True, parents=True)
    return path


def drive_ready(path):
    try:
        return (path is not None and not path.is_symlink() and path.is_dir()
                and all((path / e).is_dir() and not (path / e).is_symlink() for e in ENGINES))
    except OSError:
        return False


def drive_root():
    configured = os.environ.get("H3_CHARACTER_LORA_DRIVE")
    path = Path(configured) if configured else None
    return path if drive_ready(path) else None


def backup_to_drive(src, dest, checksum):
    # Drive mounts can lack hard links. Reserve this run's staging name exclusively
    # before copying, then publish the verified file with a rename.
    partial = dest.with_suffix(".part")
    handle = partial.open("xb")
    try:
        with handle, src.open("rb") as data:
            shutil.copyfileobj(data, handle, 1024 * 1024)
        if digest(partial) != checksum:
            raise OSError("Drive 备份校验失败。")
        if os.path.lexists(dest):
            raise FileExistsError("Drive 已存在同名文件。")
        partial.rename(dest)
    finally:
        partial.unlink(missing_ok=True)


def restore_from_drive(root, models):
    """Called before the worker starts. Restore only adapters produced by this node."""
    restored = skipped = 0
    if not drive_ready(root):
        raise OSError("Drive 人物 LoRA 目录暂不可用。")
    for engine in ENGINES:
        target = model_dir(models, engine)
        for src in (root / engine).glob("*.safetensors"):
            try:
                name, run_id = src.stem.rsplit("_", 1)
                dest = target / filename(engine, name, run_id)
                if os.path.lexists(dest):
                    skipped += 1
                    continue
                if src.is_symlink() or not src.is_file() or src.stat().st_size > MAX_BYTES:
                    raise ValueError("不支持此文件。")
                with tempfile.TemporaryDirectory(dir=target) as temp:
                    part = Path(temp) / "model.part"
                    shutil.copyfile(src, part)
                    verify(part, engine, name, run_id)
                    os.link(part, dest)
                restored += 1
            except (ValueError, OSError):
                skipped += 1
    return restored, skipped


class H3SaveCharacterLoRA:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "lora": ("LORA_MODEL",), "engine": (list(ENGINES),), "name": ("STRING",),
            "trigger": ("STRING",), "checkpoint": ("STRING",),
            "steps": ("INT", {"min": 10, "max": 2000, "default": 300}),
            "rank": ("INT", {"min": 4, "max": 32, "default": 8}),
            "run_id": ("STRING",), "backup": ("BOOLEAN", {"default": drive_root() is not None}),
        }}

    RETURN_TYPES = ()
    FUNCTION = "save"
    OUTPUT_NODE = True
    CATEGORY = "H3 Studio"

    def save(self, lora, engine, name, trigger, checkpoint, steps, rank, run_id, backup):
        import folder_paths
        from safetensors.torch import save_file

        meta = metadata(engine, name, run_id, trigger, checkpoint, steps, rank)
        file = filename(engine, name, run_id)
        out_dir = Path(folder_paths.get_output_directory()) / "H3LoRA"
        if out_dir.is_symlink():
            raise ValueError("不支持输出到符号链接。")
        out_dir.mkdir(parents=True, exist_ok=True)
        output = out_dir / file
        local = model_dir(folder_paths.models_dir, engine) / file
        if os.path.lexists(output) or os.path.lexists(local):
            raise FileExistsError("本次训练编号已存在，请核对已生成的 LoRA。")
        if not isinstance(lora, dict) or not lora:
            raise ValueError("未得到训练后的 LoRA 张量。")
        # Both local directories are on the same Colab volume. Hard links
        # publish complete files exclusively and do not duplicate model bytes.
        with tempfile.TemporaryDirectory(dir=out_dir) as directory:
            staged = Path(directory) / "model.part"
            tensors = {k: value.detach().to(device="cpu", copy=True).contiguous() for k, value in lora.items()}
            save_file(tensors, str(staged), metadata=meta)
            verify(staged, engine, name, run_id)
            checksum = digest(staged)
            os.link(staged, output)
            try:
                os.link(staged, local)
            except OSError:
                output.unlink(missing_ok=True)
                raise

        saved, warning = False, ""
        if backup:
            root = drive_root()
            try:
                if not root:
                    raise OSError("Drive 未挂载。")
                backup_to_drive(local, root / engine / file, checksum)
                saved = True
            except OSError:
                warning = "LoRA 已在当前算力端安装，Drive 备份未完成。请下载保留本地副本并检查 Drive 设置和可用空间。"
        return {"ui": {"files": [{"filename": file, "subfolder": "H3LoRA", "type": "output"}],
                       "lora_name": [engine + "/" + file], "drive_saved": [saved], "warning": [warning],
                       "sha256": [checksum]}}


NODE_CLASS_MAPPINGS = {"H3SaveCharacterLoRA": H3SaveCharacterLoRA}
