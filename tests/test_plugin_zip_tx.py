"""SEC-PLG-01..08 and WM2-05. Only test fixtures and generated plugin code."""

import io
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.database import Database
from app.exceptions import AppError
from app.main import create_app
from app.plugins import install_tx
from app.services.backup_service import BackupService

API = "/api/v1/plugins"
PID = "tx-probe"
ENTRY = """
def register(ctx):
    version = ctx.manifest['version']
    router = ctx.create_router()
    @router.get('/probe')
    def read():
        return {'version': version}
    ctx.include_router(router)
    ctx.subscribe_event('probe', lambda *_: version)
    ctx.register_im_bot_handler(lambda _: version)
    if version == '2':
        ctx.config.update({'value': 'changed'})
        (ctx.data_dir / 'item').write_bytes(b'changed')
    ctx.register_scheduler(60, lambda: version)
"""


def pack(version="1", code=ENTRY, extras=None, pid=PID):
    manifest = {
        "id": pid, "version": version, "backend": {"entry": "entry.py:register"},
        "permissions": ["scheduler:register"], "settings_schema": [{"key": "value", "type": "string"}],
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{pid}/plugin.json", json.dumps(manifest))
        z.writestr(f"{pid}/entry.py", code)
        for name, payload in (extras or {}).items():
            z.writestr(name, payload)
    return out.getvalue()


def upload(client, payload, headers):
    return client.post(f"{API}/install-zip", headers=headers, files={"file": ("probe.zip", payload)},
                       data={"overwrite": "true"})


def assert_error(status, fn, *args):
    with pytest.raises(AppError) as exc:
        fn(*args)
    assert exc.value.status_code == status


@pytest.fixture
def mgr(client):
    return client.app.state.plugin_manager


def test_sec_plg_limits(client, auth_headers, mgr):
    mgr.settings.backup_key_file_path.unlink()
    link = zipfile.ZipInfo("tx-probe/link")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    large = b"".join(os.urandom(400) + bytes(3696) for _ in range(2304))
    total_limit = pack(extras={f"tx-probe/{i}": large for i in range(4)})
    assert len(total_limit) < 5 * 2**20
    assert upload(client, total_limit, auth_headers).status_code == 400
    cases = [
        {"tx-probe/../../evil.py": "x"}, {link: "x"}, {"tx-probe/ENTRY.py": "x"},
        {"tx-probe/n.zip": "x"}, {"tx-probe/n.tar": "x"},
        {"tx-probe/bomb": b"0" * 2**20},
        {f"tx-probe/{i}": "" for i in range(301)},
    ]
    for case in cases:
        result = upload(client, pack(extras=case), auth_headers)
        assert result.status_code in (400, 413), result.text
    assert upload(client, b"0" * (5 * 2**20 + 1), auth_headers).status_code == 413
    assert upload(client, pack(pid="web-clipper"), auth_headers).status_code == 403
    assert not list(mgr.settings.custom_plugins_path.glob(".tx-*"))
    assert upload(client, pack(), auth_headers).status_code == 201
    assert upload(client, pack("2"), auth_headers).status_code == 201
    assert client.get(f"{API}/{PID}/probe", headers=auth_headers).json()["version"] == "2"
    mgr.uninstall_plugin(PID)
    assert client.get(f"{API}/{PID}/probe", headers=auth_headers).status_code == 404
    assert "worklog_plugin_tx_probe" not in sys.modules
    assert PID not in mgr._contexts and PID not in mgr._event_subscribers.get("probe", {})
    assert not any(j["plugin_id"] == PID for j in mgr._scheduled_jobs)


def setup_old(mgr):
    mgr.install_zip(pack())
    mgr.update_settings(PID, {"value": "original"})
    (mgr._contexts[PID].data_dir / "item").write_bytes(b"original")
    mgr.run_job_now(PID)


def check_old(client, auth_headers):
    mgr = client.app.state.plugin_manager
    assert client.get(f"{API}/{PID}/probe", headers=auth_headers).json() == {"version": "1"}
    assert mgr._event_subscribers["probe"][PID](None, None) == "1"
    assert mgr.dispatch_im_bot({}) == "1"
    assert [j["fn"]() for j in mgr._scheduled_jobs if j["plugin_id"] == PID] == ["1"]
    assert (mgr.settings.data_path / "plugins" / PID / "item").read_bytes() == b"original"
    with Database(mgr.settings.db_path).read_conn() as conn:
        value = conn.execute("SELECT value FROM app_config WHERE key='plugin:tx-probe:config'").fetchone()[0]
        assert json.loads(value) == {"value": "original"}
    assert not list(mgr.settings.custom_plugins_path.glob(".tx-*"))


@pytest.mark.parametrize("failure", ["stage", "move", "syntax", "route", "job", "register"])
def test_upgrade_rollback(mgr, client, auth_headers, monkeypatch, failure):
    def fail(*args, **kwargs):
        raise OSError("test")

    if failure == "stage":
        with monkeypatch.context() as patch:
            patch.setattr(install_tx, "validate_and_extract_zip", fail)
            assert_error(500, mgr.install_zip, pack())
        assert not (mgr.settings.custom_plugins_path / PID).exists()
    setup_old(mgr)
    code = ENTRY
    if failure == "stage":
        monkeypatch.setattr(install_tx, "validate_and_extract_zip", fail)
    if failure == "syntax":
        code = "bad syntax"
    if failure == "register":
        code += "    raise RuntimeError()\n"
    if failure == "move":
        old = install_tx._move

        def move(src, dst):
            if src.parent.name == "staging":
                fail()
            old(src, dst)

        monkeypatch.setattr(install_tx, "_move", move)
    if failure in ("route", "job"):
        target, attr = (client.app, "include_router") if failure == "route" else (mgr, "register_scheduled_job")
        old = getattr(target, attr)

        def register(*args, **kwargs):
            old(*args, **kwargs)
            if mgr._discovered[PID]["manifest"]["version"] == "2":
                fail()

        monkeypatch.setattr(target, attr, register)
    assert upload(client, pack("2", code), auth_headers).status_code == 500
    check_old(client, auth_headers)
    assert next(j for j in mgr._scheduled_jobs if j["plugin_id"] == PID)["run_count"] == 1


def test_failed_first_then_double_fault(mgr, client, auth_headers, monkeypatch):
    broken = pack("2", ENTRY + "    raise RuntimeError('do-not-log')\n")
    assert_error(500, mgr.install_zip, broken)
    assert PID not in mgr._contexts and "worklog_plugin_tx_probe" not in sys.modules
    assert not (mgr.settings.data_path / "plugins" / PID).exists()
    setup_old(mgr)
    monkeypatch.setattr(mgr, "mount_single_plugin", lambda _: 1 / 0)
    assert upload(client, broken, auth_headers).status_code == 503
    root = mgr.settings.custom_plugins_path
    assert (root / ".recovery_failed" / f"{PID}.json").is_file()
    assert next(root.glob(".tx-*/code_backup/entry.py")).read_text() == ENTRY
    check_frozen(client, auth_headers)
    with TestClient(create_app()) as restarted:
        check_frozen(restarted, auth_headers)


def check_frozen(tc, headers):
    manager = tc.app.state.plugin_manager
    info = next(p for p in manager.list_plugins() if p["id"] == PID)
    assert info["recovery_failed"] and not info["enabled"] and not info["removable"]
    assert_error(503, manager.run_job_now, PID)
    assert_error(503, manager.uninstall_plugin, PID)
    assert_error(503, manager.install_zip, pack(), True)
    assert tc.get(f"{API}/{PID}/probe", headers=headers).status_code == 503
    assert tc.post(f"{API}/{PID}/enable", headers=headers).status_code == 503
    assert not any(j["plugin_id"] == PID for j in manager._scheduled_jobs)


@pytest.mark.parametrize("phase", ["prepared", "publishing", "switched", "mount", "committed"])
def test_sigkill_recovery(mgr, auth_headers, phase):
    setup_old(mgr)
    script = """
import os, signal, sys
from app.config import get_settings
from app.database import Database
from app.plugins.install_tx import InstallTransaction
from app.plugins.manager import PluginManager
from fastapi import FastAPI
s = get_settings()
assert str(s.data_path) == sys.argv[2]
m = PluginManager(Database(s.db_path), s)
m.mount_plugins(FastAPI())
old = InstallTransaction.save
def save(self, phase):
    old(self, phase)
    if phase == sys.argv[1]:
        os.kill(os.getpid(), signal.SIGKILL)
InstallTransaction.save = save
m.install_zip(sys.stdin.buffer.read(), True)
"""
    code = ENTRY
    if phase == "mount":
        code += "    import os, signal\n    os.kill(os.getpid(), signal.SIGKILL)\n"
    result = subprocess.run([sys.executable, "-B", "-c", script, phase, str(mgr.settings.data_path)],
                            input=pack("2", code), timeout=25,
                            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend")})
    assert result.returncode == -signal.SIGKILL
    with TestClient(create_app()) as restarted:
        if phase == "committed":
            assert restarted.get(f"{API}/{PID}/probe", headers=auth_headers).json()["version"] == "2"
            assert not list(mgr.settings.custom_plugins_path.glob(".tx-*"))
        else:
            check_old(restarted, auth_headers)


def test_concurrent_install_and_backups(mgr, monkeypatch, client, auth_headers):
    setup_old(mgr)
    backup = BackupService(mgr.db, mgr.settings)
    backup.update_backup_schedule(True, "03:00", 7)
    now = datetime(2026, 1, 1, 3)
    entered, release = threading.Event(), threading.Event()
    old = mgr.mount_single_plugin

    def pause(pid):
        entered.set()
        assert release.wait(15)
        old(pid)

    monkeypatch.setattr(mgr, "mount_single_plugin", pause)
    with ThreadPoolExecutor() as pool:
        f = pool.submit(mgr.install_zip, pack("2"), True)
        try:
            assert entered.wait(5)
            assert_error(409, mgr.install_zip, pack(), True)
            assert_error(409, backup.run_scheduled_backup, now)
            # A different process cannot share the in-memory instance lock.
            probe = subprocess.run(
                [sys.executable, "-B", "-c",
                 "import fcntl,sys; f=open(sys.argv[1]); fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)",
                 str(mgr.settings.custom_plugins_path / ".plugin_install.lock")],
                capture_output=True, timeout=5,
            )
            assert probe.returncode and b"BlockingIOError" in probe.stderr
            assert client.get(f"{API}/{PID}/probe", headers=auth_headers).status_code == 409
            pending = pool.submit(backup.create_system_backup)
            with pytest.raises(TimeoutError):
                pending.result(timeout=0.15)
        finally:
            release.set()
        assert f.result()["version"] == "2"
        assert pending.result()["filename"]
    assert backup.run_scheduled_backup(now)["triggered"]
