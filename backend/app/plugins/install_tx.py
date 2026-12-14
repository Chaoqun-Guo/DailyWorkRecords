"""Plugin-local undo journal. Always acquire L0 before L-PLG, before opening SQLite."""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import traceback
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from starlette.responses import JSONResponse

from app.config import Settings
from app.exceptions import AppError
from app.utils.file_utils import atomic_write_json, fsync_dir
from app.utils.safe_archive import ZipPolicy, validate_and_extract_zip

if TYPE_CHECKING:
    from app.plugins.manager import PluginManager

logger = logging.getLogger("worklog.plugins")
PLUGIN_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,47}\Z")
_FAILED = "插件恢复失败，已停用并冻结写入，请人工检查恢复记录"


def _busy() -> AppError:
    return AppError("E-4007", "插件正在使用或变更，请稍后重试", 409)


@contextmanager
def plugin_lock(settings: Settings, *, shared: bool) -> Iterator[None]:
    """Callers hold L0. SH pins routes, tasks and data. EX publishes one change."""
    root = settings.custom_plugins_path
    if root.is_symlink():
        raise AppError("E-4003", "插件目录不能为符号链接", 403)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / ".plugin_install.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise _busy() from exc
        yield
    finally:
        os.close(fd)


@contextmanager
def exclusive(mgr: PluginManager, operation: str) -> Iterator[None]:
    with mgr.db.maintenance_gate.writer_guard(operation):
        if not mgr._install_lock.acquire(blocking=False):
            raise _busy()
        try:
            with plugin_lock(mgr.settings, shared=False):
                yield
        finally:
            mgr._install_lock.release()


class PluginRuntimeGuard:
    """Keep the shared lease through response streaming and background callbacks."""

    def __init__(self, app, manager: PluginManager):
        self.app = app
        self.manager = manager

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "").rstrip("/")
        match = re.fullmatch(r"(?:/api/v1)?/plugins(?:/([^/]+)(/.*)?)?", path)
        if scope["type"] != "http" or not match:
            return await self.app(scope, receive, send)
        pid, rest = match.groups()
        method = scope["method"]
        # These handlers acquire EX themselves after authorization and parsing.
        if path.startswith("/api/") and (
            (method == "POST" and (rest == "/restore" or (pid == "install-zip" and not rest)))
            or (method == "DELETE" and pid and not rest and pid not in {"order", "preferences"})
        ):
            return await self.app(scope, receive, send)
        with ExitStack() as stack:
            try:
                stack.enter_context(self.manager.runtime_guard())
                if pid:
                    self.manager.check_available(pid)
            except AppError as exc:
                response = JSONResponse({"code": exc.code, "message": exc.message}, exc.status_code)
                return await response(scope, receive, send)
            return await self.app(scope, receive, send)


def _move(src: Path, dst: Path) -> None:
    if src.stat().st_dev != dst.parent.stat().st_dev or os.path.lexists(dst):
        raise OSError("unsafe plugin rename")
    os.replace(src, dst)
    fsync_dir(dst.parent)
    if dst.parent != src.parent:
        fsync_dir(src.parent)


def _digest(root: Path, *, flush: bool = False) -> str | None:
    """Include empty directories. Never follow links or open nonregular files."""
    if not os.path.lexists(root):
        return None
    if root.is_symlink() or not root.is_dir():
        raise ValueError("invalid plugin tree")
    h = hashlib.sha256()
    for item in sorted(root.iterdir()):
        if item.is_symlink():
            raise ValueError("link in plugin tree")
        h.update(os.fsencode(item.name) + b"\0")
        if item.is_dir():
            h.update(b"d" + _digest(item, flush=flush).encode())
        elif item.is_file():
            with item.open("rb") as f:
                digest = hashlib.sha256()
                for block in iter(lambda: f.read(131072), b""):
                    digest.update(block)
                if flush:
                    os.fsync(f.fileno())
            h.update(b"f" + digest.digest())
        else:
            raise ValueError("special file in plugin tree")
    if flush:
        fsync_dir(root)
    return h.hexdigest()


def _copy(src: Path, dst: Path, expected: str) -> None:
    shutil.copytree(src, dst, symlinks=True)
    if _digest(dst, flush=True) != expected:
        raise ValueError("plugin snapshot mismatch")
    fsync_dir(dst.parent)


def _restore_tree(backup: Path, target: Path, expected: str | None, token: str) -> None:
    # Keep undo immutable across restarts, including a crash in the old entrypoint.
    if target.is_symlink() or target.parent.is_symlink():
        raise ValueError("unsafe restore target")
    if _digest(target) == expected:
        return
    stage = target.parent / f".restore-{token}"
    if expected is not None:
        if _digest(backup) != expected:
            raise ValueError("missing plugin rollback evidence")
        target.parent.mkdir(parents=True, exist_ok=True)
        if stage.exists():
            shutil.rmtree(stage)
        _copy(backup, stage, expected)
    if target.exists():
        # Keep changes made by a failing entrypoint out of discovery.
        _move(target, target.parent / f".rejected-{token}-{uuid.uuid4().hex}")
    if expected is not None:
        _move(stage, target)
    if _digest(target) != expected:
        raise ValueError("plugin rollback verification failed")


def _diagnostic(exc: BaseException) -> dict:
    # Do not log source text, exception values, absolute paths or app_config.
    return {"type": type(exc).__name__, "frames": [
        [Path(f.filename).name, f.name, f.lineno] for f in traceback.extract_tb(exc.__traceback__)
    ]}


class InstallTransaction:
    """staging -> prepared -> switched -> committed, otherwise replay immutable undo."""

    def __init__(self, mgr: PluginManager, path: Path):
        self.mgr = mgr
        self.path = path
        self.root = path.parent
        self.token = path.name.split("-")[-1]
        self.state: dict[str, Any] = {}
        self.pid = ""

    @property
    def code(self) -> Path:
        return self.root / self.pid

    @property
    def data(self) -> Path:
        return self.mgr.settings.data_path / "plugins" / self.pid

    def save(self, phase: str) -> None:
        record = {**self.state, "phase": phase}
        atomic_write_json(self.path / "tx.json", record)
        self.state = record

    def cleanup(self) -> None:
        try:
            for parent in (self.root, self.data.parent):
                if parent.is_dir() and not parent.is_symlink():
                    for path in parent.glob(f".rejected-{self.token}-*"):
                        shutil.rmtree(path)
                    fsync_dir(parent)
            garbage = self.root / f".finished-{self.token}"
            _move(self.path, garbage)
            shutil.rmtree(garbage)
            fsync_dir(self.root)
        except Exception:
            logger.warning("Plugin transaction cleanup pending: %s", self.token)

    def config(self) -> list[list[str]]:
        with self.mgr.db.read_conn() as conn:
            return [list(row) for row in conn.execute(
                "SELECT key,value,updated_at FROM app_config WHERE key GLOB ? OR key=? ORDER BY key",
                (f"plugin:{self.pid}:*", self.mgr.UNINSTALLED_PLUGINS_KEY),
            )]

    def prepare(self, payload: bytes, overwrite: bool) -> None:
        staging = self.path / "staging"
        validate_and_extract_zip(payload, staging, ZipPolicy.for_plugin())
        children = list(staging.iterdir())
        if len(children) != 1 or not children[0].is_dir() or not PLUGIN_ID_RE.fullmatch(children[0].name):
            raise AppError("E-4001", "插件包必须只含一个合法插件目录", 400)
        self.pid = pid = children[0].name
        manifest = children[0] / "plugin.json"
        try:
            obj = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(obj, dict) or obj.get("id") != pid:
                raise ValueError
        except (FileNotFoundError, ValueError, IsADirectoryError) as exc:
            raise AppError("E-4001", "plugin.json 无效或与插件目录不匹配", 400) from exc
        self.mgr.check_available(pid)
        if (self.mgr.settings.plugins_path / pid).exists():
            raise AppError("E-4003", "禁止覆盖内置只读插件", 403)
        if self.code.exists() and not overwrite:
            raise AppError("E-3001", "插件已存在，如需升级请勾选覆盖", 409)
        if self.data.parent.is_symlink() or self.data.is_symlink() or self.code.is_symlink():
            raise AppError("E-4003", "插件目录不能为符号链接", 403)
        _digest(staging, flush=True)
        data_hash = _digest(self.data)
        if data_hash is not None:
            _copy(self.data, self.path / "pdata_backup", data_hash)
        self.state = {
            "pid": pid, "code": _digest(self.code), "data": data_hash, "config": self.config(),
            "mounted": pid in self.mgr._mounted_plugin_ids, "was_enabled": self.mgr.is_enabled(pid),
        }
        snapshot = self.mgr.runtime_snapshot(pid)
        self.state["runtime"] = {
            "routers": snapshot["routers"], "topics": sorted(snapshot["topics"]),
            "handler": pid in snapshot["handlers"], "job": snapshot["job"] is not None,
        }
        self.save("prepared")

    def switch(self) -> dict:
        mgr, pid = self.mgr, self.pid
        mgr.unload(pid)
        if self.state["code"] is not None:
            _move(self.code, self.path / "code_backup")
            if _digest(self.path / "code_backup") != self.state["code"]:
                raise ValueError("plugin code changed")
        self.save("publishing")
        _move(self.path / "staging" / pid, self.code)
        self.save("switched")
        uninstalled = mgr._get_uninstalled_map()
        if pid in uninstalled:
            uninstalled.pop(pid)
            mgr._save_uninstalled_map(uninstalled)
        mgr.scan_plugins()
        mgr.mount_single_plugin(pid)
        if pid not in mgr._mounted_plugin_ids:
            raise ValueError("plugin did not mount")
        info = mgr.get_plugin_info(pid)
        json.dumps(info, allow_nan=False)
        self.save("committed")
        return info

    def restore_persistent(self) -> None:
        _restore_tree(self.path / "code_backup", self.code, self.state["code"], self.token)
        _restore_tree(self.path / "pdata_backup", self.data, self.state["data"], self.token)
        rows = self.state["config"]
        if self.config() != rows:
            with self.mgr.db.transaction() as conn:
                conn.execute("DELETE FROM app_config WHERE key GLOB ? OR key=?",
                             (f"plugin:{self.pid}:*", self.mgr.UNINSTALLED_PLUGINS_KEY))
                conn.executemany("INSERT INTO app_config(key,value,updated_at) VALUES (?,?,?)", rows)
            if self.config() != rows:
                raise ValueError("plugin configuration mismatch")

    def rollback(self, *, startup=False) -> None:
        mgr, pid = self.mgr, self.pid
        try:
            self.save("rolling_back")
            mgr.unload(pid)
            self.restore_persistent()
            if self.state["mounted"] or (startup and self.state["code"] is not None):
                mgr.scan_plugins()
                mgr.mount_single_plugin(pid)
                if pid not in mgr._mounted_plugin_ids:
                    raise ValueError("previous plugin did not mount")
                if self.state["mounted"]:
                    actual = mgr.runtime_snapshot(pid)
                    if self.state["runtime"] != {
                        "routers": actual["routers"], "topics": sorted(actual["topics"]),
                        "handler": pid in actual["handlers"], "job": actual["job"] is not None,
                    }:
                        raise ValueError("incomplete plugin runtime")
                self.restore_persistent()
            self.save("rolled_back")
        except (Exception, SystemExit) as exc:
            mgr.unload(pid)
            self.state["recovery_error"] = _diagnostic(exc)
            try:
                self.restore_persistent()
            except Exception as final:
                self.state["restore_error"] = _diagnostic(final)
            self.freeze()
            return
        self.cleanup()

    def freeze(self) -> None:
        logger.error("Plugin recovery failed: %s %s", self.pid, self.token)
        self.mgr._failed_plugins.add(self.pid)
        directory = self.root / ".recovery_failed"
        if directory.is_symlink():
            raise ValueError("unsafe failure marker directory")
        directory.mkdir(mode=0o700, exist_ok=True)
        fsync_dir(self.root)
        atomic_write_json(directory / f"{self.pid}.json", {
            "id": self.pid, "status": "recovery_failed", "transaction": self.path.name,
            **{k: v for k, v in self.state.items() if k.endswith("_error")},
        })
        self.save("recovery_failed")


def install(mgr: PluginManager, payload: bytes, overwrite: bool) -> dict:
    with exclusive(mgr, "plugins.install_zip"):
        root = mgr.settings.custom_plugins_path
        tx = InstallTransaction(mgr, root / f".tx-{os.getpid()}-{uuid.uuid4().hex}")
        tx.path.mkdir(mode=0o700)
        try:
            fsync_dir(root)
            tx.prepare(payload, overwrite)
        except Exception as exc:
            tx.cleanup()
            if isinstance(exc, AppError) and exc.status_code != 500:
                raise
            logger.error("Plugin staging failed: %s", type(exc).__name__)
            raise AppError("E-5001", "插件安装准备失败", 500) from exc
        snapshot = mgr.runtime_snapshot(tx.pid)
        try:
            info = tx.switch()
        except (Exception, SystemExit) as exc:
            logger.warning("Plugin switch failed: %s %s", tx.pid, type(exc).__name__)
            tx.state["install_error"] = _diagnostic(exc)
            tx.rollback()
            mgr.restore_runtime(tx.pid, snapshot)
            mgr.scan_plugins()
            mgr.check_available(tx.pid)
            raise AppError("E-5001", "插件安装失败，已回滚", 500) from exc
        tx.cleanup()
        logger.info("Installed custom plugin: %s", tx.pid)
        return info


def recover(mgr: PluginManager) -> dict[str, InstallTransaction]:
    """Under EX before discovery. Unknown or malformed undo never authorizes removal."""
    root = mgr.settings.custom_plugins_path
    pending = {}
    markers = root / ".recovery_failed"
    if markers.is_symlink():
        raise ValueError("unsafe recovery directory")
    mgr._failed_plugins.update(p.stem for p in markers.glob("*.json") if PLUGIN_ID_RE.fullmatch(p.stem))
    for path in sorted(root.iterdir()):
        if re.fullmatch(r"\.finished-[a-f0-9]{32}", path.name):
            shutil.rmtree(path)
            continue
        if not re.fullmatch(r"\.tx-[0-9]+-[a-f0-9]{32}", path.name):
            continue
        tx = InstallTransaction(mgr, path)
        journal = path / "tx.json"
        if path.is_symlink() or journal.is_symlink():
            raise ValueError("unsafe plugin journal")
        if not journal.exists():
            if (path / "code_backup").exists():
                raise ValueError("missing plugin journal")
            tx.cleanup()
            continue
        tx.state = json.loads(journal.read_text(encoding="utf-8"))
        tx.pid = pid = tx.state["pid"]
        if not PLUGIN_ID_RE.fullmatch(pid):
            raise ValueError("invalid plugin journal")
        phase = tx.state["phase"]
        if phase in ("committed", "rolled_back"):
            tx.cleanup()
        elif phase == "recovery_failed" or pid in mgr._failed_plugins:
            tx.freeze()
        elif phase in ("prepared", "publishing", "switched", "rolling_back"):
            # Restore disk before discovery. Execute entrypoints only in normal mount order.
            try:
                tx.restore_persistent()
            except Exception as exc:
                tx.state["restore_error"] = _diagnostic(exc)
                tx.freeze()
                continue
            if tx.state["code"] is None:
                tx.save("rolled_back")
                tx.cleanup()
            else:
                pending[pid] = tx
        else:
            raise ValueError("unknown plugin transaction phase")
    return pending
