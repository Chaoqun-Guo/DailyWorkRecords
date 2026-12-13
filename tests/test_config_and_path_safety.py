"""Tests for Phase 2.1-B Batch 1: Settings strict validation, test/prod isolation, and high-risk path guards."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import (
    Settings,
    assert_safe_workspace_target,
    get_protected_production_paths,
    is_test_runtime,
    paths_overlap,
)
from app.database import Database
from app.exceptions import AppError
from app.services.backup_service import BackupService
from app.services.system_backup_service import SystemBackupService
from app.services.system_init_service import SystemInitService

REPO_ROOT = Path(__file__).resolve().parents[1]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# 1. Valid configuration loading
# ---------------------------------------------------------------------------


def test_valid_environment_loads_isolated(isolated_env: dict[str, Path]):
    settings = Settings()
    assert settings.root_path == isolated_env["worklog"].resolve()
    assert settings.data_path == isolated_env["data"].resolve()
    assert settings.db_path == (isolated_env["data"] / "worklog.db").resolve()
    assert not paths_overlap(settings.root_path, settings.data_path)
    for prot in get_protected_production_paths():
        assert not paths_overlap(settings.root_path, prot)
        assert not paths_overlap(settings.data_path, prot)


# ---------------------------------------------------------------------------
# 2 & 3. Unknown / wrong legacy parameters rejected
# ---------------------------------------------------------------------------


def test_unknown_settings_parameters_rejected(tmp_path: Path):
    wl = tmp_path / "worklog"
    data = tmp_path / "data"
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            WORKLOG_ROOT=str(wl),
            WORKLOG_DATA_DIR=str(data),
            unknown_extra_flag="should-fail",
        )


def test_legacy_wrong_params_root_dir_and_data_dir_rejected(tmp_path: Path):
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            root_dir=str(tmp_path / "wl"),
            data_dir=str(tmp_path / "data"),
        )


# ---------------------------------------------------------------------------
# 4 & 5. Missing / empty WORKLOG_ROOT and WORKLOG_DATA_DIR fail safely
# ---------------------------------------------------------------------------


def test_missing_or_empty_worklog_root_fails_safely(tmp_path: Path):
    data = str(tmp_path / "data")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, WORKLOG_DATA_DIR=data)

    for bad_val in ("", "   ", "\x00bad"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, WORKLOG_ROOT=bad_val, WORKLOG_DATA_DIR=data)


def test_missing_or_empty_worklog_data_dir_fails_safely(tmp_path: Path):
    wl = str(tmp_path / "worklog")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, WORKLOG_ROOT=wl)

    for bad_val in ("", "   ", "\x00bad"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, WORKLOG_ROOT=wl, WORKLOG_DATA_DIR=bad_val)


# ---------------------------------------------------------------------------
# 6. Test runtime rejects production paths (multi-signal detection)
# ---------------------------------------------------------------------------


def test_test_runtime_rejects_production_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    in_test, signals = is_test_runtime()
    assert in_test is True
    assert "pytest_module" in signals

    # Direct repo relative production paths
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            WORKLOG_ROOT=str(REPO_ROOT / "worklog"),
            WORKLOG_DATA_DIR=str(tmp_path / "iso_data"),
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            WORKLOG_ROOT=str(tmp_path / "iso_wl"),
            WORKLOG_DATA_DIR=str(REPO_ROOT / "data"),
        )

    # Canonical container production paths
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            WORKLOG_ROOT="/app/worklog",
            WORKLOG_DATA_DIR="/app/data",
        )

    # Multi-signal check even if PYTEST_CURRENT_TEST env var is cleared
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("WORKLOG_ENV", "test")
    s_safe = Settings(
        _env_file=None,
        WORKLOG_ROOT=str(tmp_path / "safe_wl"),
        WORKLOG_DATA_DIR=str(tmp_path / "safe_data"),
    )
    in_test2, signals2 = is_test_runtime(s_safe)
    assert in_test2 is True
    assert "worklog_env=test" in signals2


# ---------------------------------------------------------------------------
# 7. Overlapping, nested, and dangerous system paths rejected
# ---------------------------------------------------------------------------


def test_overlapping_and_nested_paths_rejected(tmp_path: Path):
    same_dir = tmp_path / "same"
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            WORKLOG_ROOT=str(same_dir),
            WORKLOG_DATA_DIR=str(same_dir),
        )

    parent_dir = tmp_path / "workspace"
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            WORKLOG_ROOT=str(parent_dir),
            WORKLOG_DATA_DIR=str(parent_dir / "data"),
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            WORKLOG_ROOT=str(parent_dir / "worklog"),
            WORKLOG_DATA_DIR=str(parent_dir),
        )

    # Plugins directory overlapping data or worklog
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            WORKLOG_ROOT=str(tmp_path / "wl"),
            WORKLOG_DATA_DIR=str(tmp_path / "data"),
            WORKLOG_PLUGINS_DIR=str(tmp_path / "data" / "plugins"),
        )

    # Dangerous system root paths
    for dangerous in ("/", "/etc", "/etc/worklog", "/tmp"):
        with pytest.raises(ValidationError):
            Settings(
                _env_file=None,
                WORKLOG_ROOT=dangerous,
                WORKLOG_DATA_DIR=str(tmp_path / "safe_data"),
            )


# ---------------------------------------------------------------------------
# 8. Invalid / production path cannot trigger production DB initialization
# ---------------------------------------------------------------------------


def test_invalid_or_prod_path_cannot_init_production_db():
    prod_db_path = REPO_ROOT / "data" / "worklog.db"
    existed_before = prod_db_path.is_file()
    before_sha = _sha256_file(prod_db_path) if existed_before else None

    db = Database(prod_db_path)
    with pytest.raises(AppError) as exc:
        db.init_schema()
    assert exc.value.status_code == 403
    assert exc.value.code == "E-4003"

    # Also block dangerous DB path outside temp workspace
    bad_db = Database(Path("/worklog.db"))
    with pytest.raises(ValueError):
        bad_db.init_schema()

    if existed_before:
        assert _sha256_file(prod_db_path) == before_sha


# ---------------------------------------------------------------------------
# 9. pytest --collect-only does not pollute production files or import app.main
# ---------------------------------------------------------------------------


def test_pytest_collect_only_does_not_pollute_production():
    test_d_src = (REPO_ROOT / "tests" / "test_subproject_d.py").read_text(encoding="utf-8")
    top_lines = test_d_src.splitlines()[:25]
    assert not any("from app.main import" in ln or "import app.main" in ln for ln in top_lines)

    prod_db = REPO_ROOT / "data" / "worklog.db"
    prod_log = REPO_ROOT / "data" / "logs" / "worklog.log"
    db_before = _sha256_file(prod_db) if prod_db.is_file() else None
    log_before = _sha256_file(prod_log) if prod_log.is_file() else None

    env = dict(os.environ)
    env.pop("WORKLOG_ROOT", None)
    env.pop("WORKLOG_DATA_DIR", None)
    env.pop("PYTEST_CURRENT_TEST", None)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_subproject_d.py", "--collect-only", "-q"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr

    if db_before is not None:
        assert _sha256_file(prod_db) == db_before
    if log_before is not None:
        assert _sha256_file(prod_log) == log_before


# ---------------------------------------------------------------------------
# 10 & 11. Normal production config and normal test config both work cleanly
# ---------------------------------------------------------------------------


def test_normal_production_config_boots_cleanly(tmp_path: Path):
    # (a) Validate host .env loads cleanly when not running under pytest/test signals
    if (REPO_ROOT / ".env").is_file():
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"PYTEST_CURRENT_TEST", "WORKLOG_ENV", "WORKLOG_ROOT", "WORKLOG_DATA_DIR"}
        }
        clean_env["PYTHONPATH"] = str(REPO_ROOT / "backend")
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "from app.config import Settings; s = Settings(); "
                "assert s.worklog_root and s.worklog_data_dir; print('OK')",
            ],
            cwd=str(REPO_ROOT),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "OK"

    # (b) Boot full FastAPI app with production-mode Settings inside isolated temp directories
    from app.main import create_app

    prod_sim_settings = Settings(
        _env_file=None,
        WORKLOG_ROOT=str(tmp_path / "prod_sim_worklog"),
        WORKLOG_DATA_DIR=str(tmp_path / "prod_sim_data"),
        WORKLOG_ENV="production",
        WORKLOG_SECRET_KEY="prod-sim-key-0123456789abcdef0123456789",
        WORKLOG_ADMIN_PASSWORD="StrongProdPassword!99",
    )
    app = create_app(prod_sim_settings)
    with TestClient(app) as tc:
        r = tc.get("/api/v1/system/health")
        assert r.status_code == 200
        assert app.state.settings.root_path == (tmp_path / "prod_sim_worklog").resolve()


def test_normal_test_config_runs_cleanly(client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]):
    assert client.app.state.settings.root_path == isolated_env["worklog"].resolve()
    assert client.app.state.settings.data_path == isolated_env["data"].resolve()

    r = client.get("/api/v1/system/health")
    assert r.status_code == 200

    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "Batch1 Path Guard Smoke", "content": "Isolated test body"},
    )
    assert rec.status_code in (200, 201)
    assert any((isolated_env["worklog"] / "records").rglob("*.md"))


# ---------------------------------------------------------------------------
# 12. High-risk workspace operation guards
# ---------------------------------------------------------------------------


def test_high_risk_operations_path_guards(isolated_env: dict[str, Path], tmp_path: Path):
    settings = Settings()
    db = Database(settings.db_path)
    db.init_schema()
    backup_svc = BackupService(db, settings)
    sys_backup_svc = SystemBackupService(db, settings)
    init_svc = SystemInitService(db, settings)

    # 1. restore_local_backup requires explicit target_worklog_dir
    seed_md = settings.root_path / "records" / "2026-12" / "seed-guard.md"
    seed_md.parent.mkdir(parents=True, exist_ok=True)
    seed_md.write_text(
        "---\nid: seed-guard\ntype: note\ntitle: Seed\ncreated_at: 2026-12-13T00:00:00Z\nupdated_at: 2026-12-13T00:00:00Z\n---\nbody\n",
        encoding="utf-8",
    )
    created = backup_svc.create_local_backup()
    fname = created["filename"]
    with pytest.raises(AppError) as exc_missing_target:
        backup_svc.restore_local_backup(fname)
    assert exc_missing_target.value.status_code == 400
    assert exc_missing_target.value.code == "E-4003"

    # 2. restore_local_backup rejects mismatched target_worklog_dir
    with pytest.raises(AppError) as exc_wrong_target:
        backup_svc.restore_local_backup(fname, target_worklog_dir=tmp_path / "other_wl")
    assert exc_wrong_target.value.status_code == 403
    assert exc_wrong_target.value.code == "E-4003"

    # 3. Valid explicit target succeeds in isolated workspace
    res_ok = backup_svc.restore_local_backup(fname, target_worklog_dir=settings.root_path)
    assert res_ok["extracted_files"] >= 0

    # 4. SystemBackupService.restore_system_backup rejects nested targets
    with pytest.raises(AppError) as exc_nested:
        sys_backup_svc.restore_system_backup(
            b"not-needed-yet",
            "Valid-Dummy-Passphrase-2026!",
            target_worklog_dir=tmp_path / "nested",
            target_data_dir=tmp_path / "nested" / "data",
        )
    assert exc_nested.value.status_code == 400
    assert exc_nested.value.code == "E-4003"

    # 5. Mutated settings pointing to production paths blocked across high-risk operations
    tampered = settings.model_copy(
        update={
            "worklog_root": str(REPO_ROOT / "worklog"),
            "worklog_data_dir": str(REPO_ROOT / "data"),
        }
    )
    tampered_backup = BackupService(db, tampered)
    tampered_init = SystemInitService(db, tampered)

    with pytest.raises(AppError) as e_imp:
        tampered_backup.import_zip(b"PK\x05\x06" + b"\x00" * 18)
    assert e_imp.value.status_code == 403

    with pytest.raises(AppError) as e_reb:
        tampered_backup.rebuild_index()
    assert e_reb.value.status_code == 403

    with pytest.raises(AppError) as e_init:
        tampered_init.initialize(["records"])
    assert e_init.value.status_code == 403

    with pytest.raises(AppError) as e_guard:
        assert_safe_workspace_target(
            tampered,
            operation="manual_check",
            allow_production_overwrite=False,
        )
    assert e_guard.value.status_code == 403
