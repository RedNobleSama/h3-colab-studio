"""Model staging and Drive reuse. This module is embedded in notebook cell ②."""
import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(8 * 1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _valid(path, checks, digest=None):
    if path.is_symlink() or not path.is_file() or not path.stat().st_size:
        return False
    if path.name in checks:
        size, expected = checks[path.name]
        return path.stat().st_size == size and (digest or _sha256(path)) == expected
    # The H3 models have no pinned digests. Inspect the full tensor index
    # without allocating their tensors and pin a digest on first cache use.
    from safetensors import SafetensorError, safe_open
    try:
        with safe_open(str(path), framework="pt", device="cpu") as weights:
            return bool(weights.keys())
    except (SafetensorError, OSError):
        return False


def _publish(staged, dest):
    """Never open an existing destination for writing, even if it is a broken link."""
    preserved = None
    if not dest.is_symlink() and dest.exists():
        if not dest.is_file():
            raise OSError(f"模型路径被占用：{dest}")
        preserved = dest.with_name(f"{dest.name}.{uuid.uuid4().hex}.previous")
        dest.rename(preserved)
        print(f"⚠️ 原文件已保留：{preserved}")
    try:
        staged.replace(dest)
    except OSError:
        if preserved and not os.path.lexists(dest):
            preserved.rename(dest)
        raise


def _cached_digest(path, checks, force):
    if path.is_symlink() or not path.is_file():
        return None
    stat = path.stat()
    if not stat.st_size or path.name in checks and stat.st_size != checks[path.name][0]:
        return None
    stamp = path.with_name("." + path.name + ".h3-verified.json")
    fingerprint = {"version": 1, "name": path.name, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    old = {}
    try:
        if not stamp.is_symlink() and stamp.is_file() and stamp.stat().st_size <= 4096:
            record = json.loads(stamp.read_text(encoding="utf-8"))
            if isinstance(record, dict) and record.get("name") == path.name and record.get("version") == 1:
                old = record
    except (OSError, ValueError):
        pass
    previous = old.get("sha256")
    if not isinstance(previous, str) or not re.fullmatch(r"[0-9a-f]{64}", previous):
        previous = None
    expected = checks[path.name][1] if path.name in checks else previous
    if not force and previous and previous == expected and old == dict(fingerprint, sha256=previous):
        return previous
    print(f"[Drive] 校验 {path.name}")
    digest = _sha256(path)
    if (expected and digest != expected) or not _valid(path, checks, digest):
        return None
    _write_stamp(stamp, dict(fingerprint, sha256=digest))
    return digest


def _write_stamp(stamp, record):
    try:
        with tempfile.TemporaryDirectory(dir=stamp.parent) as tmp:
            part = Path(tmp) / "verified.json"
            part.write_text(json.dumps(record), encoding="utf-8")
            part.replace(stamp)
    except OSError as exc:
        print(f"⚠️ 无法保存校验记录，下次将重新校验：{exc}")


def _copy(source, dest, checks, expected):
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        part = Path(tmp) / dest.name
        shutil.copyfile(source, part)
        if _sha256(part) != expected or not _valid(part, checks, expected):
            raise ValueError(f"模型校验失败：{dest.name}")
        _publish(part, dest)


def _backup(source, cached, checks):
    if cached.is_symlink():
        raise OSError("Drive 中的同名文件是软链接，已跳过。")
    print(f"[Drive] 备份 {source.name}")
    digest = checks[source.name][1] if source.name in checks else _sha256(source)
    _copy(source, cached, checks, digest)
    stat = cached.stat()
    stamp = cached.with_name("." + cached.name + ".h3-verified.json")
    _write_stamp(stamp, {"version": 1, "name": cached.name, "size": stat.st_size,
                         "mtime_ns": stat.st_mtime_ns, "sha256": digest})


def _link(source, dest):
    if source.is_symlink() or not source.is_file():
        raise OSError("Drive 模型已不可用。")
    if dest.is_symlink() and dest.readlink() == source:
        return
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        link = Path(tmp) / dest.name
        link.symlink_to(source)
        _publish(link, dest)


def _install_one(repo, filename, dest, local, cached, digest, checks, direct, persistent, before_download):
    if local:
        # Don't discard a validated local copy when the user enables direct mode.
        if cached and not digest:
            try:
                _backup(dest, cached, checks)
            except (OSError, ValueError) as exc:
                if persistent:
                    raise RuntimeError("Drive 模型写入失败，已保留本地副本并暂停后续下载，请检查剩余空间。") from exc
                print(f"⚠️ 本地模型可用，Drive 备份未完成：{exc}")
        return "local"
    if digest:
        if direct:
            try:
                _link(cached, dest)
                return "linked"
            except OSError as exc:
                print(f"⚠️ 直连失败，尝试复制到本地：{exc}")
        try:
            print(f"[Drive] 恢复 {dest.name}")
            _copy(cached, dest, checks, digest)
            return "copied"
        except (OSError, ValueError) as exc:
            if persistent and isinstance(exc, OSError):
                raise RuntimeError("无法复制缓存，请检查 Drive 连接和本地剩余空间，已暂停下载。") from exc
            print(f"⚠️ 缓存不可用，将从 Hugging Face 下载：{exc}")

    if before_download:
        before_download()
    from huggingface_hub import hf_hub_download
    print(f"[HF] 下载 {repo} :: {filename}")
    # Only one model at a time needs local staging space in direct mode.
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        got = Path(hf_hub_download(repo_id=repo, filename=filename, local_dir=tmp))
        if got.name != dest.name or not _valid(got, checks):
            raise RuntimeError(f"{dest.name} 校验失败，请检查下载源或重新运行 ②。")
        if cached:
            try:
                _backup(got, cached, checks)
            except (OSError, ValueError) as exc:
                if persistent:
                    _publish(got, dest)
                    raise RuntimeError("Drive 模型写入失败，已保留本地副本并暂停后续下载，请检查剩余空间。") from exc
                print(f"⚠️ Drive 备份失败，保留本地模型：{exc}")
            else:
                if direct:
                    try:
                        _link(cached, dest)
                        return "downloaded"
                    except OSError as exc:
                        print(f"⚠️ Drive 直连失败，保留本地模型：{exc}")
        _publish(got, dest)
    return "downloaded"


def install_models(comfy, models, checks, cache, direct, verify, h3_gb, *, persistent=False, before_download=None,
                   report=None):
    report = {} if report is None else report
    report.update(files=[], downloaded_bytes=0, reused_bytes=0)
    if comfy.is_symlink():
        raise RuntimeError("ComfyUI 必须位于本机目录。")
    if persistent and not cache:
        raise RuntimeError("Drive 模型目录不可用，已暂停下载。请检查挂载和目录权限。")
    direct = bool(cache and direct)
    plan = []
    installed_h3 = needed = staged = 0
    missing_h3 = False
    for repo, filename, folder in models:
        if Path(folder).is_absolute() or ".." in Path(folder).parts:
            raise ValueError("无效的模型目录。")
        dest = comfy / "models" / folder / Path(filename).name
        parent = dest.parent
        while parent != comfy:
            if parent.is_symlink():
                raise RuntimeError(f"模型目录不可为软链接：{parent}")
            parent = parent.parent
        local = _valid(dest, checks)
        cached = cache / dest.name if cache else None
        digest, cached_size = None, 0
        if cached:
            try:
                digest = _cached_digest(cached, checks, verify)
                if digest:
                    cached_size = cached.stat().st_size
                elif cached.exists():
                    print(f"⚠️ Drive 缓存校验失败，将保留原文件并尝试恢复：{cached.name}")
            except OSError as exc:
                if persistent:
                    raise RuntimeError("无法读取 Drive 模型缓存，请检查挂载。已暂停下载。") from exc
                print(f"⚠️ 无法读取 Drive 缓存，将使用本地文件或重新下载：{exc}")
                cached = digest = None
        plan.append((repo, filename, dest, local, cached, digest))
        size = checks[dest.name][0] if dest.name in checks else 0
        if local or direct and digest:
            if not size:
                installed_h3 += dest.stat().st_size if local else cached_size
        elif not size and digest:
            installed_h3 += cached_size
            needed += cached_size
        elif not size:
            missing_h3 = True
        elif direct and cached:
            staged = max(staged, size)
        else:
            needed += size

    if persistent:
        missing = [entry[2].name for entry in plan if not entry[5]]
        known = sum(checks[name][0] for name in missing if name in checks)
        if known and shutil.disk_usage(cache).free < known:
            raise RuntimeError("Drive 空间不足以缓存所选模型，请释放空间或减少模型选项。")
        print(f"[Drive] 已验证 {len(plan) - len(missing)}/{len(plan)} 个模型，"
              f"需从 Hugging Face 获取 {sum(not e[3] and not e[5] for e in plan)} 个。")
    required = needed + staged
    estimate = max(0, h3_gb * 10**9 - installed_h3) if missing_h3 else 0
    needed += max(staged, estimate) if direct else estimate
    free = shutil.disk_usage(comfy).free
    print(f"预计本地新增或临时占用约 {needed/2**30:.1f} GiB，可用 {free/2**30:.1f} GiB。")
    if free < required or (missing_h3 and free <= 0):
        raise RuntimeError("剩余空间不足以添加所选模型，请释放空间或取消勾选后重跑 ②。")
    if needed and free < needed + 3 * 2**30:
        print("⚠️ 磁盘空间紧张，请为成品和临时文件预留空间，可取消不需要的套件。")
    total = 0
    for entry in plan:
        dest = entry[2]
        dest.parent.mkdir(parents=True, exist_ok=True)
        reason = ""
        if not entry[3] and not entry[5]:
            if not cache:
                reason = "未开启 Drive 缓存"
            elif not entry[4]:
                reason = "Drive 读取失败"
            elif entry[4].exists():
                reason = "Drive 文件未通过校验"
            else:
                reason = "Drive 中还没有该文件"
            print(f"[模型 {len(report['files']) + 1}/{len(plan)}] {dest.name} · {reason}")
        if not entry[3] and not entry[5] and dest.name in checks and shutil.disk_usage(comfy).free < checks[dest.name][0]:
            raise RuntimeError(f"剩余空间不足以下载 {dest.name}，请释放空间或取消勾选后重跑 ②。")
        source = _install_one(*entry, checks, direct, persistent, before_download)
        size = dest.stat().st_size
        if source == "downloaded" and not reason:
            reason = "Drive 缓存恢复失败"
        report["files"].append(dict(name=dest.name, source=source, bytes=size, reason=reason))
        report["downloaded_bytes" if source == "downloaded" else "reused_bytes"] += size
        total += size
        location = "Drive 直连" if dest.is_symlink() else "本地"
        print(f"  ✓ [{location}] {dest.name} {size / 2**30:.2f} GiB")
    return total, needed
