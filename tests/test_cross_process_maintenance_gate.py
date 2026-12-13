"""Step 2 tests: Cross-process flock maintenance gate, MaintenanceLease, single-worker guard, and lock order."""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, reset_settings_cache
from app.database import Database
from app.exceptions import AppError
from app.main import create_app
from app.plugins.manager import PluginManager
from app.services.backup_service import BackupService
from app.services.sync_service import SyncService
from app.services.system_backup_service import SystemBackupService
from app.utils.maintenance_gate import WorkspaceMaintenanceGate, get_maintenance_gate

REPO_ROOT = Path(__file__).resolve().parents[1]


def _spawn_gate_child(data_path: Path, code: str) -> subprocess.Popen[str]:
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT / "backend"),
    }
    return subprocess.Popen(
        [sys.executable, "-c", code, str(data_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def _make_settings(tmp_path: Path, key_file: Path | None = None) -> Settings:
    wl = tmp_path / "wl"
    data = tmp_path / "data"
    wl.mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)
    extra: dict[str, str] = {}
    if key_file is not None:
        extra["WORKLOG_BACKUP_KEY_FILE"] = str(key_file)
    return Settings(
        _env_file=None,
        WORKLOG_ROOT=str(wl),
        WORKLOG_DATA_DIR=str(data),
        WORKLOG_SECRET_KEY="test-secret-key-at-least-32-characters-long",
        WORKLOG_ADMIN_PASSWORD="test-pass-123",
        **extra,
    )


def test_cross_process_two_writers_and_maintenance_exclusion_and_drain(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    parent_gate = WorkspaceMaintenanceGate(data_dir)

    # 1. Two independent processes holding writer_guard() concurrently succeed (LOCK_SH)
    hold_script = (
        "import sys, time; from pathlib import Path; "
        "from app.utils.maintenance_gate import WorkspaceMaintenanceGate; "
        "g = WorkspaceMaintenanceGate(Path(sys.argv[1])); "
        "cm = g.writer_guard('child_writer'); cm.__enter__(); "
        "print('HELD', flush=True); "
        "time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 0.6); "
        "cm.__exit__(None, None, None)"
    )
    c1 = _spawn_gate_child(data_dir, hold_script)
    try:
        assert c1.stdout is not None and c1.stdout.readline().strip() == "HELD"
        with parent_gate.writer_guard("parent_concurrent_writer"):
            pass  # Concurrent LOCK_SH succeeds

        # 2. Maintenance initiated while c1 holds LOCK_SH drains c1 until c1 exits!
        t0 = time.monotonic()
        with parent_gate.maintenance_guard("parent_maint", drain_timeout=3.0) as lease:
            assert lease.holder == "parent_maint"
            # While parent holds L0-M, an independent process trying writer_guard must fail 409 E-4007 immediately!
            probe = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import sys; from pathlib import Path; "
                    "from app.exceptions import AppError; "
                    "from app.utils.maintenance_gate import WorkspaceMaintenanceGate; "
                    "g = WorkspaceMaintenanceGate(Path(sys.argv[1])); "
                    "\ntry:\n"
                    "  with g.writer_guard('blocked_writer'): pass\n"
                    "  sys.exit(2)\n"
                    "except AppError as e:\n"
                    "  assert e.code == 'E-4007' and e.status_code == 409\n"
                    "  print('BLOCKED_409')",
                    str(data_dir),
                ],
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "backend")},
                timeout=3.0,
            )
            assert probe.returncode == 0, probe.stderr
            assert "BLOCKED_409" in probe.stdout
        assert time.monotonic() - t0 >= 0.2  # waited for c1 drain before acquiring EX
    finally:
        c1.communicate(timeout=3.0)


def test_cross_process_maintenance_drain_timeout_and_sigkill_recovery(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    parent_gate = WorkspaceMaintenanceGate(data_dir)

    # 1. Long child writer causes drain_timeout -> 409, and intent lock is released cleanly afterwards
    long_writer = _spawn_gate_child(
        data_dir,
        "import sys, time\nfrom pathlib import Path\n"
        "from app.utils.maintenance_gate import WorkspaceMaintenanceGate\n"
        "g = WorkspaceMaintenanceGate(Path(sys.argv[1]))\n"
        "with g.writer_guard('long'):\n"
        "    print('READY', flush=True)\n"
        "    time.sleep(10)\n",
    )
    try:
        assert long_writer.stdout is not None and long_writer.stdout.readline().strip() == "READY"
        with pytest.raises(AppError) as exc_to:
            with parent_gate.maintenance_guard("timeout_test", drain_timeout=0.15):
                pass
        assert exc_to.value.code == "E-4007"
        assert exc_to.value.status_code == 409

        # SIGKILL writer -> OS kernel releases LOCK_SH -> maintenance_guard immediately succeeds
        os.kill(long_writer.pid, signal.SIGKILL)
        long_writer.wait(timeout=2.0)
        with parent_gate.maintenance_guard("after_writer_sigkill", drain_timeout=0.5):
            pass
    finally:
        if long_writer.poll() is None:
            os.kill(long_writer.pid, signal.SIGKILL)
            long_writer.wait(timeout=2.0)
        long_writer.communicate(timeout=2.0)

    # 2. SIGKILL maintenance holder -> OS releases .maintenance.intent & .maintenance.lock -> writes resume
    maint_child = _spawn_gate_child(
        data_dir,
        "import sys, time\nfrom pathlib import Path\n"
        "from app.utils.maintenance_gate import WorkspaceMaintenanceGate\n"
        "g = WorkspaceMaintenanceGate(Path(sys.argv[1]))\n"
        "with g.maintenance_guard('kill_me'):\n"
        "    print('MAINT_HELD', flush=True)\n"
        "    time.sleep(30)\n",
    )
    try:
        assert maint_child.stdout is not None and maint_child.stdout.readline().strip() == "MAINT_HELD"
        os.kill(maint_child.pid, signal.SIGKILL)
        maint_child.wait(timeout=2.0)
        with parent_gate.writer_guard("post_maint_kill_write"):
            pass
    finally:
        if maint_child.poll() is None:
            os.kill(maint_child.pid, signal.SIGKILL)
            maint_child.wait(timeout=2.0)
        maint_child.communicate(timeout=2.0)


def test_single_worker_startup_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings = _make_settings(tmp_path)
    monkeypatch.setenv("WORKLOG_ROOT", settings.worklog_root)
    monkeypatch.setenv("WORKLOG_DATA_DIR", settings.worklog_data_dir)
    monkeypatch.setenv("WORKLOG_SECRET_KEY", settings.worklog_secret_key)
    monkeypatch.setenv("WORKLOG_ADMIN_PASSWORD", settings.worklog_admin_password)

    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    with pytest.raises(AppError) as exc_wc:
        with TestClient(create_app(settings)):
            pass
    assert exc_wc.value.code == "E-5003"

    monkeypatch.delenv("WEB_CONCURRENCY")
    monkeypatch.setenv("UVICORN_WORKERS", "4")
    with pytest.raises(AppError) as exc_uw:
        with TestClient(create_app(settings)):
            pass
    assert exc_uw.value.code == "E-5003"

    monkeypatch.setenv("UVICORN_WORKERS", "1")
    with TestClient(create_app(settings)) as client:
        resp = client.get("/api/v1/system/health")
        assert resp.status_code == 200


def test_http_maintenance_routes_exempt_middleware_writer_and_still_acquire_maintenance_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sec_dir = tmp_path / "sec"
    sec_dir.mkdir(mode=0o700)
    key_file = sec_dir / "bak.key"
    key_file.write_text("Step2-Secret-Key-At-Least-12-Chars", encoding="utf-8")
    os.chmod(key_file, 0o600)
    settings = _make_settings(tmp_path, key_file=key_file)
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)

    app = create_app(settings)
    with TestClient(app) as client:
        login = client.post("/api/v1/auth/login", json={"password": "test-pass-123"})
        token = login.json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # POST /backup/system-archives must NOT fail on writer_depth=1 from HTTP middleware
        res_sys = client.post("/api/v1/backup/system-archives", headers=headers)
        assert res_sys.status_code == 201, res_sys.text

        # When another maintenance operation holds L0-M, maintenance route returns 409 E-4007
        with app.state.maintenance_gate.maintenance_guard("external_holder"):
            # Separate thread calls via TestClient -> hits cross-process / _maint_op_lock -> 409 E-4007
            holder: dict[str, int] = {}

            def _call_sys_bak() -> None:
                r = client.post("/api/v1/backup/system-archives", headers=headers)
                holder["status"] = r.status_code
                holder["code"] = r.json().get("code")

            t = threading.Thread(target=_call_sys_bak)
            t.start()
            t.join(timeout=2.0)
            assert holder["status"] == 409
            assert holder["code"] == "E-4007"

        # Normal non-exempt backup routes (/export) STILL run cleanly under writer_guard
        res_exp = client.post("/api/v1/backup/export", headers=headers)
        assert res_exp.status_code == 200


def test_system_backup_maintenance_lease_l3_ownership_and_plugin_exclusion(tmp_path: Path):
    sec_dir = tmp_path / "sec"
    sec_dir.mkdir(mode=0o700)
    key_file = sec_dir / "bak.key"
    key_file.write_text("Step2-Plugin-Backup-Key-123456", encoding="utf-8")
    os.chmod(key_file, 0o600)
    settings = _make_settings(tmp_path, key_file=key_file)
    db = Database(settings.db_path)
    db.init_schema()
    sys_bak = SystemBackupService(db, settings)
    bak = BackupService(db, settings)
    pm = PluginManager(db, settings)

    # Construct valid minimal plugin ZIP
    pbuf = io.BytesIO()
    with zipfile.ZipFile(pbuf, "w") as zf:
        zf.writestr(
            "demo-plug/plugin.json",
            json.dumps({"id": "demo-plug", "name": "Demo", "version": "1.0.0"}),
        )
    plugin_zip = pbuf.getvalue()

    # 1. MaintenanceLease valid in same continuous window + L3 uniquely owned by create_system_backup()
    with db.maintenance_gate.maintenance_guard("window") as lease:
        out = sys_bak.create_system_backup(maintenance_lease=lease)
        assert out["db_schema"]["integrity_check"] == "ok"

        # While L0-M holds, plugin install_zip and uninstall_plugin fail fast via L0 (across threads)
        err_holder: list[AppError] = []

        def _try_plugin_install() -> None:
            try:
                pm.install_zip(plugin_zip)
            except AppError as exc:
                err_holder.append(exc)

        t = threading.Thread(target=_try_plugin_install)
        t.start()
        t.join(timeout=2.0)
        assert len(err_holder) == 1 and err_holder[0].code == "E-4007"

        # Ordinary worklog backup (L0) is also blocked during L0-M system maintenance
        exp_holder: list[AppError] = []

        def _try_export() -> None:
            try:
                bak.export_zip()
            except AppError as exc:
                exp_holder.append(exc)

        t2 = threading.Thread(target=_try_export)
        t2.start()
        t2.join(timeout=2.0)
        assert len(exp_holder) == 1 and exp_holder[0].code == "E-4007"

    # Expired lease outside maintenance_guard must be rejected
    with pytest.raises(AppError) as exc_expired:
        sys_bak.create_system_backup(maintenance_lease=lease)
    assert exc_expired.value.code == "E-4007"

    # If external caller erroneously holds L3 BEFORE calling create_system_backup -> fail fast 409 (no silent RLock!)
    with sys_bak._exclusive_backup_lock():
        with pytest.raises(AppError) as exc_l3:
            sys_bak.create_system_backup()
        assert exc_l3.value.code == "E-4007"


def test_lock_order_no_abba_deadlock_stress(tmp_path: Path):
    sec_dir = tmp_path / "sec"
    sec_dir.mkdir(mode=0o700)
    key_file = sec_dir / "bak.key"
    key_file.write_text("Step2-ABBA-Stress-Key-123456", encoding="utf-8")
    os.chmod(key_file, 0o600)
    settings = _make_settings(tmp_path, key_file=key_file)
    db = Database(settings.db_path)
    db.init_schema()
    sys_bak = SystemBackupService(db, settings)
    bak = BackupService(db, settings)
    sync_svc = SyncService(db, settings)

    stop = threading.Event()
    unexpected: list[BaseException] = []

    def _writer_loop() -> None:
        while not stop.is_set():
            try:
                with db.maintenance_gate.writer_guard("stress.sync_write"):
                    with sync_svc._sync_lock("stress"):
                        with db.transaction() as conn:
                            conn.execute(
                                "INSERT OR IGNORE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                                ("stress:k", "1", "2026-12-13T00:00:00Z"),
                            )
            except AppError as exc:
                if exc.code != "E-4007":
                    unexpected.append(exc)
            except BaseException as exc:
                unexpected.append(exc)
                break

    def _maint_loop() -> None:
        for i in range(5):
            if stop.is_set():
                break
            try:
                with db.maintenance_gate.maintenance_guard(f"stress_maint_{i}", drain_timeout=2.0) as lease:
                    with sync_svc._sync_lock(f"maint_sync_{i}"):
                        sys_bak.create_system_backup(maintenance_lease=lease)
            except AppError as exc:
                if exc.code != "E-4007":
                    unexpected.append(exc)
            except BaseException as exc:
                unexpected.append(exc)
                break
            time.sleep(0.01)

    wt = threading.Thread(target=_writer_loop, daemon=True)
    mt = threading.Thread(target=_maint_loop, daemon=True)
    wt.start()
    mt.start()
    mt.join(timeout=20.0)
    stop.set()
    wt.join(timeout=3.0)
    assert not mt.is_alive(), "Potential ABBA deadlock in maintenance loop!"
    assert not wt.is_alive(), "Potential ABBA deadlock in writer loop!"
    assert not unexpected
    # Ordinary export_zip also works cleanly afterwards
    fname, _ = bak.export_zip()
    assert fname.endswith(".zip")


async def test_task_and_thread_isolation_and_lease_identity(tmp_path):
    import asyncio
    from dataclasses import replace
    import anyio

    gate = WorkspaceMaintenanceGate(tmp_path)
    other = WorkspaceMaintenanceGate(tmp_path / "other")

    def rejected():
        with pytest.raises(AppError):
            lease.verify_active(gate)
        with pytest.raises(AppError):
            with gate.writer_guard():
                pytest.fail("borrowed maintenance window")

    async def child():
        rejected()
        with pytest.raises(AppError):
            with gate.maintenance_guard():
                pytest.fail("inherited lease")

    with gate.maintenance_guard() as lease:
        lease.verify_active(gate)
        with gate.maintenance_guard() as nested, gate.writer_guard():
            assert nested is lease
        with pytest.raises(AppError):
            replace(lease).verify_active(gate)
        with pytest.raises(AppError):
            lease.verify_active(other)
        await asyncio.create_task(child())
        await anyio.to_thread.run_sync(rejected)
    with pytest.raises(AppError):
        lease.verify_active(gate)

    async def independent():
        with gate.writer_guard():
            assert gate.status()["active_writers"] == 2
    with gate.writer_guard():
        with gate.writer_guard():
            assert gate.status()["active_writers"] == 1
        await asyncio.create_task(independent())
    assert gate.status()["active_writers"] == 0


def test_startup_defers_side_effects_and_exact_maintenance_routes(tmp_path, monkeypatch):
    from app.main import _is_maintenance_write_route
    from app.services.import_tx_service import ImportTxService
    calls = []
    settings = _make_settings(tmp_path)
    original = ImportTxService.recover_on_startup

    def recover(self):
        calls.append("recover")
        return original(self)
    monkeypatch.setattr(ImportTxService, "recover_on_startup", recover)
    monkeypatch.setattr(PluginManager, "mount_plugins", lambda *a: calls.append("mount"))
    app = create_app(settings)
    assert calls == []
    with TestClient(app):
        assert calls == ["recover", "mount"]
    marker = settings.data_path / "import_tx/RECOVERY_REQUIRED.lock"
    marker.parent.mkdir(exist_ok=True)
    marker.write_text("{}")
    calls.clear()
    monkeypatch.setattr(Database, "init_schema", lambda *a: pytest.fail("frozen init"))
    with TestClient(create_app(settings)) as c:
        assert calls == ["recover"]
        assert c.get("/api/v1/system/health").status_code == 503
        assert c.post("/api/v1/backup/system-archives").status_code == 503
        assert c.post("/api/v1/backup/archives/x.zip/restore").status_code == 503
    assert not _is_maintenance_write_route("POST", "/api/v1/backup/archives/a/b/restore")
    assert _is_maintenance_write_route("POST", "/api/v1/backup/archives/a.zip/restore")
