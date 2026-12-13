"""Safe path resolution and atomic file persistence utilities."""

from __future__ import annotations

import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from app.exceptions import AppError

WORKLOG_SUBDIRS = (
    "records",
    "inbox",
    "tasks",
    "projects",
    "problems",
    "reports/daily",
    "reports/weekly",
    "reports/monthly",
    "knowledge/memory",
    "knowledge/articles",
    "attachments",
    "versions",
    "trash/records",
    "trash/tasks",
    "trash/projects",
    "trash/problems",
    "trash/knowledge",
)


def safe_join(base_dir: Path, *parts: str) -> Path:
    """Join path segments under base_dir and reject any path traversal or escape."""
    base_resolved = base_dir.resolve()
    cleaned_parts: list[str] = []
    for part in parts:
        if not part:
            continue
        p = Path(part)
        if p.is_absolute() or ".." in p.parts:
            raise AppError("E-4003", "检测到非法路径穿越", status_code=403, detail=str(part))
        cleaned_parts.append(part)

    target = (base_resolved.joinpath(*cleaned_parts)).resolve()
    if target != base_resolved and not target.is_relative_to(base_resolved):
        raise AppError("E-4003", "检测到非法路径穿越", status_code=403, detail=str(target))
    return target


def fsync_dir(dir_path: Path) -> None:
    """Flush directory entry updates to disk for crash-safe atomic renames."""
    fd = os.open(str(dir_path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_bytes(target: Path, data: bytes, *, sync_dir: bool = True) -> None:
    """Write bytes atomically using temp file + fsync + os.replace + parent dir fsync."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    tmp_path = target.parent / tmp_name
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
        if sync_dir:
            fsync_dir(target.parent)
    except Exception as exc:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise AppError("E-5001", "文件原子写入失败", status_code=500, detail=str(exc)) from exc


def atomic_write_text(target: Path, content: str, *, sync_dir: bool = True) -> None:
    """Write UTF-8 text atomically using temp file + fsync + os.replace + parent dir fsync."""
    atomic_write_bytes(target, content.encode("utf-8"), sync_dir=sync_dir)


def atomic_write_json(target: Path, payload: Any) -> None:
    """Persist JSON object atomically with file and directory fsync."""
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(target, raw, sync_dir=True)


def atomic_move(src: Path, dst: Path) -> None:
    """Safely move a file or directory to dst, ensuring parent exists."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        if dst.is_dir():
            shutil.rmtree(dst)
        else:
            dst.unlink()
    shutil.move(str(src), str(dst))


def ensure_worklog_dirs(worklog_root: Path) -> None:
    """Create standard worklog directory tree if missing."""
    worklog_root.mkdir(parents=True, exist_ok=True)
    for rel in WORKLOG_SUBDIRS:
        (worklog_root / rel).mkdir(parents=True, exist_ok=True)
