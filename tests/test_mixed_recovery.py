"""WM5. A single synthetic workspace crosses all four transaction boundaries."""
import signal

from fastapi.testclient import TestClient
from app.cli import migrate
from app.config import get_settings
from app.main import create_app
from app.services.import_tx_service import ImportTxService
from app.services.integrity_service import IntegrityService
from app.services.system_backup_service import SystemBackupService
from tests.test_notifications_reliability import legacy, CLI
from tests.test_plugin_zip_tx import ENTRY, setup_old, check_old, pack, upload
from tests.test_zip_import_tx_and_recovery import (
    _proof, _zip_from_files, _make_record_md, _run_crash_child, _fault_zip,
)


def test_mixed_recovery(legacy, tmp_path):
    settings = get_settings()
    folder = settings.root_path / "attachments"
    folder.mkdir(exist_ok=True)
    with legacy.transaction() as c:
        for i in range(14):
            (folder / f"{i}.png").write_bytes(b"image")
            c.execute("UPDATE attachments SET file_path=?,stored_name=? WHERE id=?",
                      (f"attachments/{i}.png", f"{i}.png", str(i)))

    def history():
        with legacy.read_conn() as c:
            return [tuple(r) for r in c.execute("SELECT * FROM attachments ORDER BY id")]

    before = history()
    assert migrate.main(CLI + ["--verify-only"]) == 2
    assert migrate.main(CLI) == 0
    archives = SystemBackupService(legacy, settings)
    name, blob = archives.read_system_backup(next((settings.data_path / "backups/system").glob("*.dwrbackup")).name)
    assert archives.inspect_system_backup(blob)["db_user_version"] == 0
    restore = tmp_path / "rehearsal"
    archives.restore_system_backup(blob, None, target_worklog_dir=restore / "worklog",
                                   target_data_dir=restore / "data")
    assert migrate.upgrade_restored_database_schema(restore / "data/worklog.db")["migrated"]
    svc = ImportTxService(legacy, settings)
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={"password": "test-pass-123"})
        headers = {"Authorization": "Bearer " + login.json()["data"]["access_token"]}
        good = _zip_from_files({"records/2026-12/kept.md": _make_record_md("kept", "kept", "MixedDrill").encode()})
        assert svc.run_zip_import(good)["status"] == "COMMITTED"
        setup_old(client.app.state.plugin_manager)
        broken = pack("2", ENTRY + "    raise RuntimeError()\n")
        assert upload(client, broken, headers).status_code == 500
        check_old(client, headers)
        assert history() == before
    proof = _proof(svc)
    assert _run_crash_child(settings, _fault_zip(), "AFTER_DB_COMMITTED") == -signal.SIGKILL
    with TestClient(create_app(settings)) as restarted:
        assert not restarted.app.state.maintenance_gate.is_recovery_locked()
        assert _proof(svc) == proof and history() == before
        check_old(restarted, headers)
        hits = restarted.get("/api/v1/search?q=MixedDrill", headers=headers).json()["data"]
        assert hits["total"] == 1
        assert IntegrityService(legacy, settings).check_strict()["is_consistent"]
        assert migrate.main(CLI + ["--verify-only"]) == 0
