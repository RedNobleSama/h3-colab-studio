"""Stream a trusted, private Colab environment archive to/from mounted Drive.

The digest detects interrupted transfers. It does not authenticate code in a
shared folder. Only restore archives from the user's own private Drive.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import uuid
import zlib


class _HashStream:
    def __init__(self, file):
        self.file = file
        self.hash = hashlib.sha256()

    def write(self, data):
        written = self.file.write(data)
        if written != len(data):
            raise OSError("环境缓存写入不完整。")
        self.hash.update(data)
        return written

    def read(self, size=-1):
        data = self.file.read(size)
        self.hash.update(data)
        return data

    def flush(self):
        self.file.flush()


def save_tree(source: Path, archive: Path, key: str, *, exclude=()) -> None:
    """Stream a single compressed bundle. Never archive the live Studio workspace."""
    source = source.resolve(strict=True)
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.resolve().is_relative_to(source):
        raise ValueError("缓存目录不能位于源目录中。")
    skip = {str(p).strip("/") for p in exclude}
    index = archive.with_name(archive.name + ".json")
    part = archive.with_name(f".{archive.name}.{uuid.uuid4().hex}.part")
    meta = part.with_suffix(".json.part")
    try:
        with part.open("xb") as raw:
            stream = _HashStream(raw)
            with gzip.GzipFile(fileobj=stream, mode="wb", compresslevel=1, mtime=0) as zipped, \
                    tarfile.open(fileobj=zipped, mode="w|", bufsize=1024 * 1024) as tar:
                for parent, dirs, files in os.walk(source, onerror=_raise):
                    for name in sorted(dirs + files):
                        path = Path(parent, name)
                        rel = path.relative_to(source).as_posix()
                        if name in (".git", "__pycache__") or rel in skip:
                            if name in dirs:
                                dirs.remove(name)
                            continue
                        # Store hard-linked files independently. Tar hardlinks
                        # would otherwise refer to potentially filtered paths.
                        tar.inodes.clear()
                        item = tar.gettarinfo(str(path), arcname=rel)
                        if item is None:
                            raise ValueError("环境目录存在特殊文件。")
                        if item.issym():
                            resolved = path.resolve(strict=False)
                            if not resolved.is_relative_to(source):
                                raise ValueError(f"环境链接指向目录外，已跳过保存：{rel}")
                            item.linkname = os.path.relpath(resolved, path.parent)
                        if item.isreg():
                            with path.open("rb") as data:
                                tar.addfile(item, data)
                        elif item.isdir() or item.issym():
                            tar.addfile(item)
                        else:
                            raise ValueError("环境目录存在特殊文件。")
        info = dict(version=1, key=key, size=part.stat().st_size, sha256=stream.hash.hexdigest())
        meta.write_text(json.dumps(info), encoding="utf8")
        part.replace(archive)
        meta.replace(index)
    finally:
        part.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)


def _raise(error):
    raise error


def _unpack(stream, root):
    links = {}
    with tarfile.open(fileobj=stream, mode="r|gz", bufsize=1024 * 1024) as tar:
        for item in tar:
            name = Path(item.name)
            if name.is_absolute() or not name.parts or ".." in name.parts:
                raise ValueError("环境归档路径无效。")
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if item.isdir():
                path.mkdir(exist_ok=True)
            elif item.isreg():
                with tar.extractfile(item) as data, path.open("xb") as out:
                    shutil.copyfileobj(data, out, 1024 * 1024)
                path.chmod(item.mode & 0o777)
            elif item.issym():
                target = Path(item.linkname)
                if target.is_absolute() or not (path.parent / target).resolve().is_relative_to(root):
                    raise ValueError("环境归档包含指向目录外的链接。")
                # Normalize before creating any link. Never write through a link.
                links[path] = os.path.relpath((path.parent / target).resolve(), path.parent)
            else:
                raise ValueError("环境归档包含特殊文件。")
    for path, target in links.items():
        path.symlink_to(target)


def snapshot_info(archive: Path, key: str) -> dict | None:
    """Cheap check for an interrupted backup without reading the archive."""
    index = archive.with_name(archive.name + ".json")
    if not (archive.is_file() and index.is_file()):
        return None
    if archive.is_symlink() or index.is_symlink() or index.stat().st_size > 32_768:
        return None
    try:
        info = json.loads(index.read_text(encoding="utf8"))
    except ValueError:
        return None
    if (not isinstance(info, dict) or info.get("version") != 1 or info.get("key") != key
            or not isinstance(info.get("sha256"), str) or len(info["sha256"]) != 64
            or info.get("size") != archive.stat().st_size):
        return None
    return info


def restore_tree(archive: Path, dest: Path, key: str) -> bool:
    """Only publish a complete matching snapshot, reading the Drive blob once."""
    info = snapshot_info(archive, key)
    if not info:
        return False
    if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
        raise ValueError("环境恢复需要空的本地目录。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".h3-restore-") as scratch:
        root = Path(scratch).resolve() / "payload"
        root.mkdir()
        with archive.open("rb") as raw:
            stream = _HashStream(raw)
            try:
                _unpack(stream, root)
            except (EOFError, tarfile.TarError, zlib.error) as exc:
                raise ValueError("环境归档不完整。") from exc
            while stream.read(1024 * 1024):
                pass
        if stream.hash.hexdigest() != info.get("sha256"):
            raise ValueError("环境归档 SHA-256 校验失败。")
        root.replace(dest)
    return True
