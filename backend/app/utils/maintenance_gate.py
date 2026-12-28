"""Workspace maintenance gate with cross-process flock coordination and MaintenanceLease."""

from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from app.exceptions import AppError

logger = logging.getLogger("worklog.maintenance_gate")


def _execution_owner():
    # A copied context or reused pool thread must not confer a maintenance lease.
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return os.getpid(), threading.current_thread(), task


@dataclass
class MaintenanceLease:
    """Unforgeable runtime proof that the caller actively holds cross-process L0-M."""

    lease_id: str
    holder: str
    data_path: Path
    pid: int
    thread_id: int
    _gate: WorkspaceMaintenanceGate = field(repr=False)
    _active: bool = field(default=True, repr=False)

    def verify_active(self, gate: WorkspaceMaintenanceGate) -> None:
        if not self._active:
            raise AppError("E-4007", "维护窗口租约已失效", status_code=409, detail=self.holder)
        if gate is not self._gate or gate.data_path != self.data_path:
            raise AppError("E-4003", "维护窗口租约与目标数据目录不匹配", status_code=403)
        if os.getpid() != self.pid or threading.get_ident() != self.thread_id:
            raise AppError("E-4007", "禁止跨进程或跨线程复用维护窗口租约", status_code=409)
        active = gate.current_maintenance_lease()
        if active is not self:
            raise AppError("E-4007", "当前维护窗口尚未激活或租约已过期", status_code=409)


class WorkspaceMaintenanceGate:
    """Coordinate normal writers against maintenance operations across threads and processes.

    Cross-process protocol (Option B):
    - Lock acquisition order: `.maintenance.intent` -> `.maintenance.lock`
    - Lock release order: `.maintenance.lock` -> `.maintenance.intent`
    - Normal writers (L0):
      1. Fail fast (503 E-5003) if ``RECOVERY_REQUIRED.lock`` exists.
      2. Non-blocking ``LOCK_SH | LOCK_NB`` handshake on ``.maintenance.intent``.
      3. Non-blocking ``LOCK_SH | LOCK_NB`` held on ``.maintenance.lock`` for full write duration.
      4. Release ``.maintenance.intent`` handshake right after ``.maintenance.lock`` is held.
    - Maintenance (L0-M):
      1. Non-blocking ``LOCK_EX | LOCK_NB`` on ``.maintenance.intent`` (fast 409 if another
         maintenance caller already holds EX).
      2. Drain in-process ``_active_writers`` down to 0.
      3. Poll ``LOCK_EX | LOCK_NB`` on ``.maintenance.lock`` until all cross-process writers exit.
      4. Hold both locks for maintenance duration and yield ``MaintenanceLease``.
    """

    def __init__(self, data_path: Path) -> None:
        self.data_path = Path(data_path).resolve()
        self._cond = threading.Condition()
        self._writers: dict[tuple, tuple[str, float]] = {}
        self._maintenance_owner = None
        self._frozen = False
        self._maintenance_active = False
        self._maintenance_holder: str = ""
        self._active_writers = 0
        self._maint_op_lock = threading.Lock()
        self._active_lease: MaintenanceLease | None = None

    def _writer_depth(self) -> int:
        with self._cond:
            return int(_execution_owner() in self._writers)

    def _maintenance_depth(self) -> int:
        return int(self._maintenance_owner == _execution_owner())

    def freeze(self) -> None:
        self._frozen = True

    def clear_freeze(self, lease: MaintenanceLease) -> None:
        lease.verify_active(self)
        self._frozen = False

    def _recovery_lock_path(self) -> Path:
        return self.data_path / "import_tx" / "RECOVERY_REQUIRED.lock"

    def is_recovery_locked(self) -> bool:
        """Return True when manual recovery lock file is present on disk."""
        return self._frozen or os.path.lexists(self._recovery_lock_path())

    def has_pending_tx(self) -> bool:
        return os.path.lexists(self._recovery_lock_path().with_name("active_tx.json"))

    def current_maintenance_lease(self) -> MaintenanceLease | None:
        """Return active MaintenanceLease only for the owning maintenance thread."""
        lease = self._active_lease
        if (
            lease is not None
            and lease._active
            and lease.pid == os.getpid()
            and lease.thread_id == threading.get_ident()
            and self._maintenance_depth() > 0
        ):
            return lease
        return None

    def status(self) -> dict[str, object]:
        """Return snapshot of current gate state for diagnostics and tests."""
        with self._cond:
            return {
                "maintenance_active": self._maintenance_active,
                "maintenance_holder": self._maintenance_holder,
                "active_writers": self._active_writers,
                "writers": [
                    {"source": source, "elapsed_ms": int((time.monotonic() - started) * 1000)}
                    for source, started in self._writers.values()
                ],
                "recovery_locked": self.is_recovery_locked(),
            }

    @contextmanager
    def writer_guard(self, operation: str = "write") -> Iterator[None]:
        """Non-blocking L0 entry guard for CRUD, plugins, sync-merge, and scheduled writes."""
        owner = _execution_owner()
        if self.current_maintenance_lease() is not None or self._writer_depth():
            yield
            return

        if self.is_recovery_locked():
            raise AppError(
                "E-5003",
                "系统处于待人工恢复锁定状态，已冻结写操作，请先完成灾备恢复核验",
                status_code=503,
                detail=operation,
            )

        with self._cond:
            if self._maintenance_active:
                raise AppError(
                    "E-4007",
                    "系统正在执行维护或灾备操作，已拒绝并发写入，请稍后重试",
                    status_code=409,
                    detail=f"holder={self._maintenance_holder}, op={operation}",
                )

        self.data_path.mkdir(parents=True, exist_ok=True)
        intent_file = self.data_path / ".maintenance.intent"
        lock_file = self.data_path / ".maintenance.lock"
        intent_fh = None
        intent_locked = False
        lock_fh = None
        lock_locked = False

        try:
            intent_fh = intent_file.open("a+", encoding="utf-8")
            try:
                fcntl.flock(intent_fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                intent_locked = True
            except BlockingIOError as exc:
                raise AppError(
                    "E-4007",
                    "系统正在准备执行维护操作，已拒绝并发写入，请稍后重试",
                    status_code=409,
                    detail=operation,
                ) from exc

            lock_fh = lock_file.open("a+", encoding="utf-8")
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                lock_locked = True
            except BlockingIOError as exc:
                raise AppError(
                    "E-4007",
                    "跨进程维护锁正在持有中，已拒绝并发写入，请稍后重试",
                    status_code=409,
                    detail=operation,
                ) from exc
        except Exception:
            if lock_fh is not None:
                try:
                    if lock_locked:
                        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_fh.close()
            if intent_fh is not None:
                try:
                    if intent_locked:
                        fcntl.flock(intent_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    intent_fh.close()
            raise
        finally:
            # Release handshake intent lock once .maintenance.lock LOCK_SH is held.
            if intent_fh is not None and lock_locked:
                try:
                    if intent_locked:
                        fcntl.flock(intent_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    intent_fh.close()

        with self._cond:
            if self.is_recovery_locked() or (self.has_pending_tx() and not self._maintenance_active):
                lock_fh.close()
                raise AppError("E-5003", "工作区尚未完成恢复", status_code=503)
            if self._maintenance_active:
                try:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_fh.close()
                raise AppError(
                    "E-4007",
                    "系统正在执行维护或灾备操作，已拒绝并发写入，请稍后重试",
                    status_code=409,
                    detail=f"holder={self._maintenance_holder}, op={operation}",
                )
            self._active_writers += 1
            # HTTP paths and plugin-supplied operation strings may contain private data.
            known = {"scheduler.notification", "scheduler.backup", "scheduler.plugins",
                     "health.probe", "db.transaction", "plugins.runtime", "startup"}
            source = operation if operation in known else ("http" if operation.startswith("http:") else "other")
            self._writers[owner] = (source, time.monotonic())

        try:
            yield
        finally:
            with self._cond:
                del self._writers[owner]
                self._active_writers = max(0, self._active_writers - 1)
                if self._active_writers == 0:
                    self._cond.notify_all()
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            finally:
                lock_fh.close()

    @contextmanager
    def maintenance_guard(
        self,
        holder: str = "maintenance",
        *,
        drain_timeout: float = 10.0,
        allow_when_recovery_locked: bool = False,
    ) -> Iterator[MaintenanceLease]:
        """Close new cross-process writes, drain active writers to 0, and yield MaintenanceLease."""
        if not allow_when_recovery_locked and self.is_recovery_locked():
            raise AppError(
                "E-5003",
                "系统处于待人工恢复锁定状态，禁止启动新的维护或导入操作",
                status_code=503,
                detail=holder,
            )

        if self._writer_depth() > 0 and self._maintenance_depth() == 0:
            raise AppError(
                "E-4007",
                "不能在普通写操作上下文内部切换为维护门控",
                status_code=409,
                detail=holder,
            )

        if self._maintenance_depth() > 0:
            existing = self.current_maintenance_lease()
            if existing is None:
                raise AppError("E-4007", "重入维护门控缺少有效租约", status_code=409, detail=holder)
            yield existing
            return

        self.data_path.mkdir(parents=True, exist_ok=True)
        if not self._maint_op_lock.acquire(blocking=False):
            raise AppError(
                "E-4007",
                "已有维护任务正在执行，请勿并发发起",
                status_code=409,
                detail=holder,
            )

        intent_file = self.data_path / ".maintenance.intent"
        lock_file = self.data_path / ".maintenance.lock"
        intent_fh = None
        intent_locked = False
        fh = None
        locked = False
        lease: MaintenanceLease | None = None

        try:
            # 1. Acquire cross-process EX intent lock (small retry handles microsecond writer handshake)
            intent_fh = intent_file.open("a+", encoding="utf-8")
            handshake_deadline = time.monotonic() + 0.08
            while True:
                try:
                    fcntl.flock(intent_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    intent_locked = True
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= handshake_deadline:
                        raise AppError(
                            "E-4007",
                            "跨进程维护意向锁已被占用，已有维护任务正在运行",
                            status_code=409,
                            detail=holder,
                        ) from exc
                    time.sleep(0.005)

            # 2. Block in-process writers and drain active in-process writers
            deadline = time.monotonic() + max(0.0, float(drain_timeout))
            with self._cond:
                self._maintenance_active = True
                self._maintenance_holder = holder
                while self._active_writers > 0:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise AppError(
                            "E-4007",
                            f"等待在途写操作完成超时（仍有 {self._active_writers} 个活跃写操作）",
                            status_code=409,
                            detail=holder,
                        )
                    self._cond.wait(timeout=remaining)

            # 3. Poll cross-process .maintenance.lock until all external LOCK_SH writers exit
            fh = lock_file.open("a+", encoding="utf-8")
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise AppError(
                            "E-4007",
                            "等待跨进程在途写入者退出超时，未能获得排他维护锁",
                            status_code=409,
                            detail=holder,
                        ) from exc
                    time.sleep(0.01)

            try:
                fh.seek(0)
                fh.truncate()
                fh.write(
                    json.dumps(
                        {"pid": os.getpid(), "holder": holder},
                        ensure_ascii=False,
                    )
                )
                fh.flush()
            except OSError:
                pass

            if not allow_when_recovery_locked and (self.is_recovery_locked() or self.has_pending_tx()):
                raise AppError("E-5003", "待恢复事务禁止新维护操作", status_code=503)
            lease = MaintenanceLease(
                lease_id=uuid.uuid4().hex,
                holder=holder,
                data_path=self.data_path,
                pid=os.getpid(),
                thread_id=threading.get_ident(),
                _gate=self,
                _active=True,
            )
            self._active_lease = lease
            self._maintenance_owner = _execution_owner()
            logger.info(
                "Workspace maintenance gate entered",
                extra={"data": {"holder": holder, "data_path": str(self.data_path)}},
            )
            yield lease
        finally:
            if lease is not None:
                lease._active = False
            self._active_lease = None
            self._maintenance_owner = None
            if fh is not None:
                try:
                    if locked:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                finally:
                    fh.close()
            if intent_fh is not None:
                try:
                    if intent_locked:
                        fcntl.flock(intent_fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                finally:
                    intent_fh.close()
            with self._cond:
                self._maintenance_active = False
                self._maintenance_holder = ""
                self._cond.notify_all()
            self._maint_op_lock.release()


_REGISTRY_LOCK = threading.Lock()
_GATE_REGISTRY: dict[Path, WorkspaceMaintenanceGate] = {}


def get_maintenance_gate(data_path: Path) -> WorkspaceMaintenanceGate:
    """Return the process-wide WorkspaceMaintenanceGate bound to resolved data_path."""
    key = Path(data_path).resolve()
    with _REGISTRY_LOCK:
        gate = _GATE_REGISTRY.get(key)
        if gate is None:
            gate = WorkspaceMaintenanceGate(key)
            _GATE_REGISTRY[key] = gate
        return gate
