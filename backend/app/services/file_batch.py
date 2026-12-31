"""Small file undo journal. Callers own L0/L0-M and the cross-process L2 lock."""
from contextlib import contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import uuid

from app.exceptions import AppError
from app.utils.file_utils import atomic_write_bytes, atomic_write_json, fsync_dir, safe_join
from app.utils.markdown_utils import dump_markdown
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.services.file_batch")
KEY = "files:last_commit"


def sha(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def read(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("unsafe file")
    return path.read_bytes()


def persist(path, data):
    if data is None:
        path.unlink()
        fsync_dir(path.parent)
    else:
        atomic_write_bytes(path, data)


def validate_links(conn, row, previous=None):
    """Check newly selected relations inside the same writer transaction."""
    for field, table in (("project_id", "projects"), ("problem_id", "problems"), ("task_id", "tasks")):
        value = row.get(field)
        if not value or (previous and previous.get(field) == value):
            continue
        if not conn.execute(f"SELECT 1 FROM {table} WHERE id=? AND is_deleted=0", (value,)).fetchone():
            raise AppError("E-3001", f"关联目标不存在或已删除 ({field})", status_code=422)


def check_project_links(conn, row, previous, confirmed, *, target=None):
    """Only new conflicts need consent. Check both directions inside the writer."""
    project = row.get("project_id")
    if not project or confirmed:
        return
    previous = previous or {}
    moved = project != previous.get("project_id")
    if target:
        if not moved:
            return
        column = {"task": "task_id", "problem": "problem_id"}[target]
        conflict = conn.execute(
            f"SELECT 1 FROM records WHERE {column}=? AND is_deleted=0 "
            "AND project_id IS NOT NULL AND project_id<>'' AND project_id<>? LIMIT 1",
            (row["id"], project),
        ).fetchone()
    else:
        conflict = False
        for field, table in (("task_id", "tasks"), ("problem_id", "problems")):
            ref = row.get(field)
            if not ref or (not moved and ref == previous.get(field)):
                continue
            conflict = conn.execute(
                f"SELECT 1 FROM {table} WHERE id=? AND is_deleted=0 "
                "AND project_id IS NOT NULL AND project_id<>'' AND project_id<>?",
                (ref, project),
            ).fetchone()
            if conflict:
                break
    if conflict:
        raise AppError("E-CROSS-PROJECT", "本次操作会产生跨项目关联。记录与任务或问题将分别计入各自项目。", 409)


class FileBatch:
    def __init__(self, db, settings):
        self.db = db
        self.settings = settings
        self.marker = settings.logs_path / "files-pending.json"
        self.tx = uuid.uuid4().hex
        self.changes = {}

    def target(self, rel):
        if rel == ":retro-history:":
            # A fixed journal destination. Never accept a plugin-provided path.
            root = self.settings.data_path
            path = root / "plugins/project-retro-aggregator/retros.json"
            if path.resolve() != path:
                raise ValueError("unsafe history destination")
            return path
        if rel is None:
            return self.settings.logs_path / "sync-manifest.json"
        root = self.settings.root_path
        if not rel or safe_join(root, rel) != root / rel:
            raise ValueError("unsafe path")
        return root / rel

    def put(self, rel, data):
        path = self.target(rel)
        if rel in self.changes:
            raise ValueError("duplicate file operation")
        before = read(path)
        if before != data:
            self.changes[rel] = (before, data)

    def entity(self, rel, meta, body):
        self.put(rel, dump_markdown(meta, body).encode())

    def move_to_trash(self, source, folder, key):
        target = f"trash/{folder}/{key}.md"
        if self.target(target).exists():
            raise AppError("E-4007", "回收站已有同名文件", status_code=409)
        content = read(self.target(source))
        if content is None:
            raise AppError("E-4007", "原始文件不存在，已停止删除", status_code=409)
        self.put(target, content)
        self.put(source, None)
        return target

    def _undo(self, tx):
        if not re.fullmatch("[a-f0-9]{32}", tx):
            raise ValueError("invalid transaction")
        path = self.settings.data_path / "file_undo" / tx
        if path.resolve() != path:
            raise ValueError("unsafe undo path")
        return path

    def _apply(self, conn):
        undo = self._undo(self.tx)
        undo.mkdir(parents=True, mode=0o700)
        fsync_dir(undo.parent)
        fsync_dir(undo.parent.parent)
        entries = []
        for i, (rel, (before, after)) in enumerate(self.changes.items()):
            if before is not None:
                atomic_write_bytes(undo / str(i), before)
            entries.append([rel, sha(before), sha(after)])
        journal = {"tx": self.tx, "entries": entries}
        atomic_write_json(self.marker, dict(journal, digest=sha(json.dumps(journal).encode())))
        for rel, (before, after) in self.changes.items():
            path = self.target(rel)
            if read(path) != before:
                raise AppError("E-4007", "文件已被并发修改", status_code=409)
            persist(path, after)
            if read(path) != after:
                raise ValueError("file verification failed")
        conn.execute("INSERT OR REPLACE INTO app_config(key,value,updated_at) VALUES (?,?,?)",
                     (KEY, self.tx, now_iso(self.settings.tz)))

    def _freeze_initialization(self, journal):
        self.db.maintenance_gate.freeze()
        lock = self.settings.data_path / "import_tx/RECOVERY_REQUIRED.lock"
        if not os.path.lexists(lock):
            atomic_write_json(lock, {
                "operation": "system.initialize", "state": "FAILED_NEEDS_MANUAL_RECOVERY",
                "snapshot_filename": journal.get("snapshot_filename"),
                "snapshot_sha256": journal.get("snapshot_sha256"),
                "reason": "初始化未完成，请保留现场和加密恢复点并在隔离环境核对",
            })

    @contextmanager
    def initialization(self, snapshot, digest=None):
        """L0-M, import and sync locks held. sync.sh also honors this durable barrier."""
        if os.path.lexists(self.marker):
            raise AppError("E-5003", "有未完成的文件操作，禁止初始化", 503)
        journal = {"operation": "system.initialize", "tx": self.tx, "snapshot_filename": snapshot,
                   "snapshot_sha256": digest}
        try:
            atomic_write_json(self.marker, journal)
            yield
            if json.loads(read(self.marker)) != journal:
                raise ValueError("initialization journal changed")
            self.marker.unlink()
            fsync_dir(self.marker.parent)
        except BaseException as exc:
            # An uncertain outcome must survive both a process restart and the next sync tick.
            self._freeze_initialization(journal)
            if not os.path.lexists(self.marker):
                atomic_write_json(self.marker, journal)
            if not isinstance(exc, Exception):
                raise
            raise AppError("E-5003", "初始化未完成，写入已冻结。请保留现场与恢复点，切勿重复执行", 503) from exc

    def recover(self):
        try:
            raw = read(self.marker)
            if raw is None:
                return
            journal = json.loads(raw)
            if journal.get("operation") == "system.initialize":
                self._freeze_initialization(journal)
                raise ValueError("interrupted initialization")
            digest = journal.pop("digest")
            if digest != sha(json.dumps(journal).encode()):
                raise ValueError("damaged journal")
            tx = journal["tx"]
            undo = self._undo(tx)
            with self.db.read_conn() as conn:
                row = conn.execute("SELECT value FROM app_config WHERE key=?", (KEY,)).fetchone()
                committed = bool(row and row[0] == tx)
            actions = []
            for i, (rel, before, after) in enumerate(journal["entries"]):
                path = self.target(rel)
                current = sha(read(path))
                if current == (after if committed else before):
                    continue
                if committed or current != after:
                    raise ValueError("unexpected file evidence")
                data = read(undo / str(i)) if before is not None else None
                if sha(data) != before:
                    raise ValueError("damaged undo file")
                actions.append((path, data))
            for path, data in reversed(actions):
                persist(path, data)
                if read(path) != data:
                    raise ValueError("undo verification failed")
            self.marker.unlink()
            fsync_dir(self.marker.parent)
            shutil.rmtree(undo, ignore_errors=True)
            logger.info("File transaction reconciled", extra={"data": {"committed": committed}})
        except Exception as exc:
            self.db.maintenance_gate.freeze()
            lock = self.settings.data_path / "import_tx/RECOVERY_REQUIRED.lock"
            if not os.path.lexists(lock):
                atomic_write_json(lock, {"operation": "file_batch", "state": "FAILED_NEEDS_MANUAL_RECOVERY"})
            raise AppError("E-5003", "文件事务证据不足，写入已冻结", status_code=503) from exc

    @contextmanager
    def transaction(self, after_apply=None):
        if os.path.lexists(self.marker):
            raise AppError("E-5003", "上次文件操作尚未恢复", status_code=503)
        try:
            with self.db.transaction() as conn:
                yield conn
                if self.changes:
                    self._apply(conn)
                if after_apply:
                    after_apply(conn)
        finally:
            self.recover()


@contextmanager
def mutation(service, operation):
    from app.services.sync_service import SyncService
    with service.db.maintenance_gate.writer_guard(operation):
        with SyncService(service.db, service.settings)._sync_lock(operation):
            yield FileBatch(service.db, service.settings)
