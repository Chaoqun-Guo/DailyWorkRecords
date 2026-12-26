"""Unified, streaming ZIP validation and safe extraction primitives (Batch 2-A)."""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import stat
import time
import unicodedata
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from app.exceptions import AppError

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_NESTED_ARCHIVE_SUFFIXES = (".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".whl")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class ZipPolicy:
    """Resource and structural constraints for validating untrusted ZIP archives."""

    name: str
    max_archive_bytes: int
    max_single_file_bytes: int
    max_total_uncompressed_bytes: int
    max_files: int
    max_compression_ratio: float
    max_path_bytes: int = 512
    max_segment_bytes: int = 200
    max_depth: int | None = None
    max_seconds: float = 60.0
    require_non_empty: bool = True
    allowed_compress_types: frozenset[int] = field(
        default_factory=lambda: frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
    )
    allow_nested_archives: bool = False
    nested_archive_allowed_prefixes: tuple[str, ...] = ()
    forbidden_top_segments: frozenset[str] = field(
        default_factory=lambda: frozenset({".sync"})
    )

    @classmethod
    def for_worklog(cls) -> ZipPolicy:
        """Default safe policy for worklog content ZIP archives."""
        return cls(
            name="worklog",
            max_archive_bytes=256 * 1024 * 1024,
            max_single_file_bytes=64 * 1024 * 1024,
            max_total_uncompressed_bytes=512 * 1024 * 1024,
            max_files=10_000,
            max_compression_ratio=100.0,
            max_path_bytes=512,
            max_segment_bytes=200,
            max_depth=16,
            max_seconds=60.0,
            require_non_empty=True,
            allow_nested_archives=False,
            nested_archive_allowed_prefixes=("attachments/",),
            forbidden_top_segments=frozenset({".sync", ".git"}),
        )

    @classmethod
    def for_plugin(cls) -> ZipPolicy:
        """Dedicated tighter policy for custom plugin installation ZIPs."""
        return cls(
            name="plugin",
            max_archive_bytes=5 * 1024 * 1024,
            max_single_file_bytes=10 * 1024 * 1024,
            max_total_uncompressed_bytes=32 * 1024 * 1024,
            max_files=300,
            max_compression_ratio=50.0,
            max_path_bytes=512,
            max_segment_bytes=200,
            max_depth=12,
            max_seconds=15.0,
            require_non_empty=True,
            allow_nested_archives=False,
            nested_archive_allowed_prefixes=(),
            forbidden_top_segments=frozenset({".git", "__pycache__"}),
        )


@dataclass(frozen=True)
class ValidatedZipEntry:
    """Metadata of a validated extracted file in staging."""

    rel_path: str
    size_bytes: int
    sha256: str
    compress_size: int


@dataclass(frozen=True)
class ValidatedArchiveResult:
    """Summary of a validated and extracted ZIP archive."""

    policy_name: str
    archive_bytes: int
    total_uncompressed_bytes: int
    file_count: int
    entries: tuple[ValidatedZipEntry, ...]


async def read_upload_bounded(upload_file: Any, max_bytes: int, chunk_size: int = 65536) -> bytes:
    """Read FastAPI UploadFile incrementally and reject oversized uploads before loading all bytes."""
    buf = bytearray()
    total = 0
    while True:
        chunk = await upload_file.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise AppError(
                "E-4001",
                f"上传文件体积超出安全上限 ({max_bytes} bytes)",
                status_code=413,
            )
        buf.extend(chunk)
    return bytes(buf)


def _validate_member_path(raw_name: str, *, is_dir: bool, policy: ZipPolicy) -> tuple[str, tuple[str, ...]]:
    """Strictly normalize and validate a ZIP member name against traversal, OS tricks, and collisions."""
    if not isinstance(raw_name, str) or not raw_name:
        raise AppError("E-4003", "压缩包包含空文件名条目", status_code=400)

    if _CONTROL_CHARS_RE.search(raw_name):
        raise AppError("E-4003", "压缩包文件名包含非法控制字符", status_code=400, detail=repr(raw_name))

    if raw_name.startswith("/") or raw_name.startswith("\\"):
        raise AppError("E-4003", "压缩包禁止包含绝对路径或 UNC 路径", status_code=400, detail=raw_name)

    if "\\" in raw_name:
        raise AppError("E-4003", "压缩包路径禁止使用反斜杠", status_code=400, detail=raw_name)

    if _WINDOWS_DRIVE_RE.match(raw_name):
        raise AppError("E-4003", "压缩包禁止包含 Windows 盘符路径", status_code=400, detail=raw_name)

    if "%" in raw_name:
        decoded = urllib.parse.unquote(raw_name)
        if (
            _CONTROL_CHARS_RE.search(decoded)
            or decoded.startswith(("/", "\\"))
            or ".." in decoded.replace("\\", "/").split("/")
        ):
            raise AppError("E-4003", "压缩包包含疑似 URL 编码路径穿越", status_code=400, detail=raw_name)

    stripped = raw_name.rstrip("/") if is_dir else raw_name
    if not stripped:
        raise AppError("E-4003", "压缩包包含根目录项", status_code=400, detail=raw_name)

    nfc_raw = unicodedata.normalize("NFC", stripped)
    raw_parts = nfc_raw.split("/")
    for seg in raw_parts:
        if seg in ("", ".", ".."):
            raise AppError("E-4003", "压缩包包含非法路径段 (空/./..)", status_code=400, detail=raw_name)
        if _WINDOWS_DRIVE_RE.match(seg):
            raise AppError("E-4003", "压缩包路径段包含非法盘符", status_code=400, detail=raw_name)
        if ".tmp" in seg or ".conflict-" in seg:
            raise AppError("E-4003", "压缩包禁止包含系统临时或冲突文件", status_code=400, detail=raw_name)
        if len(seg.encode("utf-8")) > policy.max_segment_bytes:
            raise AppError("E-4004", "压缩包单级文件名过长", status_code=400, detail=seg[:64])

    if raw_parts[0] in policy.forbidden_top_segments:
        raise AppError("E-4003", f"压缩包禁止写入受保护目录 {raw_parts[0]}", status_code=400, detail=raw_name)

    if policy.max_depth is not None and len(raw_parts) > policy.max_depth:
        raise AppError("E-4004", f"压缩包目录深度超过限制 ({policy.max_depth})", status_code=400, detail=raw_name)

    norm_rel = "/".join(raw_parts)
    if len(norm_rel.encode("utf-8")) > policy.max_path_bytes:
        raise AppError("E-4004", "压缩包路径总长度超过限制", status_code=400, detail=norm_rel[:80])

    return norm_rel, tuple(raw_parts)


def _check_external_attr(info: zipfile.ZipInfo) -> None:
    """Reject symlinks, FIFOs, sockets, and device entries encoded in ZIP external attributes."""
    unix_mode = (info.external_attr >> 16) & 0o170000
    if unix_mode == 0:
        return
    if stat.S_ISLNK(unix_mode):
        raise AppError("E-4003", f"安全限制：压缩包禁止包含符号链接 {info.filename}", status_code=400)
    if info.is_dir():
        if not stat.S_ISDIR(unix_mode):
            raise AppError("E-4003", f"压缩包目录条目文件类型异常: {info.filename}", status_code=400)
        return
    if not stat.S_ISREG(unix_mode):
        raise AppError("E-4003", f"安全限制：压缩包禁止包含特殊文件类型 {info.filename}", status_code=400)


def _assert_no_symlink_ancestors(base_dir: Path, target_path: Path) -> None:
    """Verify no directory component between base_dir and target_path is a symlink (TOCTOU guard)."""
    base_resolved = base_dir.resolve()
    rel = target_path.relative_to(base_resolved)
    cur = base_resolved
    for part in rel.parts[:-1]:
        cur = cur / part
        if cur.exists() or os.path.lexists(cur):
            if os.path.islink(cur):
                raise AppError("E-4003", "安全限制：目标路径包含符号链接目录", status_code=403, detail=str(cur))
            if not cur.is_dir():
                raise AppError("E-4004", "目标父路径与已有文件发生名称冲突", status_code=400, detail=str(cur))
    if os.path.lexists(target_path):
        if os.path.islink(target_path):
            raise AppError("E-4003", "安全限制：目标文件为符号链接", status_code=403, detail=str(target_path))
        if target_path.is_dir():
            raise AppError("E-4004", "目标文件路径与目录发生冲突", status_code=400, detail=str(target_path))


def archive_size(data: bytes | BinaryIO, policy: ZipPolicy) -> int:
    """Inspect the actual seekable source, independent of request headers."""
    if isinstance(data, bytes):
        size = len(data)
    else:
        size = data.seek(0, os.SEEK_END)
        data.seek(0)
    if not size:
        raise AppError("E-4004", "上传的 ZIP 文件为空", status_code=400)
    if size > policy.max_archive_bytes:
        raise AppError("E-4001", f"压缩包大小超出上限 ({policy.max_archive_bytes} bytes)", status_code=413)
    return size


def archive_digest(data: bytes | BinaryIO, size: int) -> str:
    if isinstance(data, bytes):
        return hashlib.sha256(data).hexdigest()
    digest = hashlib.sha256()
    remaining = size
    data.seek(0)
    try:
        while remaining:
            chunk = data.read(min(65536, remaining))
            if not chunk:
                raise AppError("E-4009", "读取过程中压缩包被截断", status_code=409)
            remaining -= len(chunk)
            digest.update(chunk)
        if data.read(1):
            raise AppError("E-4009", "读取过程中压缩包大小变化", status_code=409)
        return digest.hexdigest()
    finally:
        data.seek(0)


def validate_and_extract_zip(
    zip_data: bytes | BinaryIO,
    dest_dir: Path,
    policy: ZipPolicy,
    *,
    chunk_size: int = 65536,
) -> ValidatedArchiveResult:
    """Validate ZIP security/structure and stream-extract entries safely into an isolated staging dir."""
    size = archive_size(zip_data, policy)

    started_at = time.monotonic()
    if Path(dest_dir).is_symlink():
        raise AppError("E-4003", "staging 目标目录不能是符号链接", status_code=403)
    dest_resolved = Path(dest_dir).resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    if any(dest_resolved.iterdir()):
        raise AppError("E-4003", "拒绝向非空 staging 目录解包", status_code=403)

    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_data) if isinstance(zip_data, bytes) else zip_data, "r")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
        raise AppError("E-4004", "无效或已损坏的 ZIP 压缩包", status_code=400, detail=str(exc)) from exc

    extracted_paths: list[Path] = []
    try:
        with zf:
            infos = zf.infolist()
            if len(infos) > policy.max_files * 2 + 64:
                raise AppError("E-4004", f"压缩包条目总数超出安全上限 ({policy.max_files})", status_code=400)

            seen_files_exact: set[str] = set()
            seen_files_casefold: set[str] = set()
            seen_explicit_dirs: set[str] = set()
            seen_parent_dirs: set[str] = set()
            file_items: list[tuple[zipfile.ZipInfo, str, tuple[str, ...]]] = []

            for info in infos:
                if info.flag_bits & 0x1:
                    raise AppError("E-4004", f"安全限制：不支持加密 ZIP 条目 {info.filename}", status_code=400)
                if not info.is_dir() and info.compress_type not in policy.allowed_compress_types:
                    raise AppError(
                        "E-4004",
                        f"不支持的 ZIP 压缩算法 ({info.compress_type}): {info.filename}",
                        status_code=400,
                    )
                if info.orig_filename != info.filename:
                    raise AppError("E-4003", "ZIP 文件名含截断字符或路径分隔符", status_code=400)
                _check_external_attr(info)

                is_dir = info.is_dir()
                norm_rel, parts = _validate_member_path(info.filename, is_dir=is_dir, policy=policy)

                if is_dir:
                    seen_explicit_dirs.add(norm_rel)
                    continue

                cf = norm_rel.casefold()
                if norm_rel in seen_files_exact or cf in seen_files_casefold:
                    raise AppError(
                        "E-4004",
                        f"压缩包存在重复或大小写/Unicode 规范化冲突文件: {norm_rel}",
                        status_code=400,
                    )
                seen_files_exact.add(norm_rel)
                seen_files_casefold.add(cf)

                for i in range(1, len(parts)):
                    seen_parent_dirs.add("/".join(parts[:i]))

                lower_name = parts[-1].lower()
                if lower_name.endswith(_NESTED_ARCHIVE_SUFFIXES) and not policy.allow_nested_archives:
                    allowed = any(norm_rel.startswith(pfx) for pfx in policy.nested_archive_allowed_prefixes)
                    if not allowed:
                        raise AppError(
                            "E-4003",
                            f"安全限制：该路径禁止嵌套压缩包 {norm_rel}",
                            status_code=400,
                        )

                if len(file_items) >= policy.max_files:
                    raise AppError("E-4004", f"压缩包文件数量超过安全上限 ({policy.max_files})", status_code=400)
                file_items.append((info, norm_rel, parts))

            # File vs directory name collision checks (case-exact and casefold)
            all_dir_paths = seen_explicit_dirs | seen_parent_dirs
            collisions = seen_files_exact & all_dir_paths
            if not collisions:
                all_dirs_cf = {d.casefold() for d in all_dir_paths}
                collisions = {f for f in seen_files_exact if f.casefold() in all_dirs_cf}
            if collisions:
                raise AppError(
                    "E-4004",
                    f"压缩包内存在文件与目录名称冲突: {sorted(collisions)[0]}",
                    status_code=400,
                )

            if policy.require_non_empty and not file_items:
                raise AppError("E-4004", "压缩包中不包含任何有效文件", status_code=400)

            total_uncompressed = 0
            total_compressed = 0
            validated_entries: list[ValidatedZipEntry] = []

            for info, norm_rel, parts in file_items:
                if time.monotonic() - started_at > policy.max_seconds:
                    raise AppError("E-4004", "压缩包校验超时，疑似畸形或膨胀归档", status_code=408)

                if info.file_size > policy.max_single_file_bytes:
                    raise AppError(
                        "E-4004",
                        f"单文件声明体积超出上限 ({policy.max_single_file_bytes} bytes): {norm_rel}",
                        status_code=400,
                    )

                target_path = (dest_resolved.joinpath(*parts)).resolve()
                if not target_path.is_relative_to(dest_resolved):
                    raise AppError("E-4003", "检测到非法路径穿越", status_code=403, detail=norm_rel)

                _assert_no_symlink_ancestors(dest_resolved, target_path)
                target_path.parent.mkdir(parents=True, exist_ok=True)
                _assert_no_symlink_ancestors(dest_resolved, target_path)

                file_hash = hashlib.sha256()
                file_actual_bytes = 0
                comp_size = max(0, int(info.compress_size))
                total_compressed += comp_size

                try:
                    with zf.open(info, "r") as src, target_path.open("wb") as dst:
                        while True:
                            chunk = src.read(chunk_size)
                            if not chunk:
                                break
                            file_actual_bytes += len(chunk)
                            total_uncompressed += len(chunk)

                            if file_actual_bytes > policy.max_single_file_bytes:
                                raise AppError(
                                    "E-4004",
                                    f"单文件真实解压体积超出上限 ({policy.max_single_file_bytes} bytes): {norm_rel}",
                                    status_code=400,
                                )
                            if total_uncompressed > policy.max_total_uncompressed_bytes:
                                raise AppError(
                                    "E-4004",
                                    f"压缩包总解压体积超出上限 ({policy.max_total_uncompressed_bytes} bytes)",
                                    status_code=400,
                                )
                            if file_actual_bytes >= 65536:
                                ratio = file_actual_bytes / max(comp_size, 1)
                                if ratio > policy.max_compression_ratio:
                                    raise AppError(
                                        "E-4004",
                                        f"检测到高压缩比 ZIP 炸弹风险 ({ratio:.1f}:1 > {policy.max_compression_ratio}:1): {norm_rel}",
                                        status_code=400,
                                    )
                            if time.monotonic() - started_at > policy.max_seconds:
                                raise AppError("E-4004", "压缩包解压超出时间限制", status_code=408)

                            file_hash.update(chunk)
                            dst.write(chunk)
                        dst.flush()
                except AppError:
                    target_path.unlink(missing_ok=True)
                    raise
                except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, OSError) as exc:
                    target_path.unlink(missing_ok=True)
                    raise AppError(
                        "E-4004",
                        f"压缩包解压或 CRC 校验失败 ({norm_rel}): {exc}",
                        status_code=400,
                    ) from exc

                extracted_paths.append(target_path)

                if file_actual_bytes != info.file_size:
                    raise AppError(
                        "E-4004",
                        f"ZIP 头部声明大小与真实解压字节不一致: {norm_rel} (header={info.file_size}, actual={file_actual_bytes})",
                        status_code=400,
                    )

                validated_entries.append(
                    ValidatedZipEntry(
                        rel_path=norm_rel,
                        size_bytes=file_actual_bytes,
                        sha256=file_hash.hexdigest(),
                        compress_size=comp_size,
                    )
                )

            if total_uncompressed >= 65536:
                global_ratio = total_uncompressed / max(total_compressed, 1)
                if global_ratio > policy.max_compression_ratio:
                    raise AppError(
                        "E-4004",
                        f"全包压缩比异常 ({global_ratio:.1f}:1 > {policy.max_compression_ratio}:1)",
                        status_code=400,
                    )

            return ValidatedArchiveResult(
                policy_name=policy.name,
                archive_bytes=size,
                total_uncompressed_bytes=total_uncompressed,
                file_count=len(validated_entries),
                entries=tuple(validated_entries),
            )
    except Exception:
        for p in reversed(extracted_paths):
            if p.is_file():
                p.unlink(missing_ok=True)
        for child in list(dest_resolved.iterdir()):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
        raise
