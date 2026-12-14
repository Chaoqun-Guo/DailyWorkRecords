from __future__ import annotations

import os
from pathlib import Path
from typing import Generator

import pytest
from fastapi.testclient import TestClient

from app.config import reset_settings_cache


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("DailyWorkRecords live verification")
    group.addoption("--dwr-live-config", help="Explicit private settings file for an approved loopback target")
    group.addoption("--dwr-live-writes", action="store_true", help="Allow write tests on an approved disposable stack")


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    worklog_dir = tmp_path / "worklog"
    data_dir = tmp_path / "data"
    secrets_dir = tmp_path / ".test_secrets"
    worklog_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    secrets_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_file = secrets_dir / "system-backup.key"
    key_file.write_text("Test-Isolated-Backup-Key-2026-AtLeast32Chars!", encoding="utf-8")
    os.chmod(key_file, 0o600)

    monkeypatch.setenv("WORKLOG_ROOT", str(worklog_dir))
    monkeypatch.setenv("WORKLOG_DATA_DIR", str(data_dir))
    monkeypatch.setenv("WORKLOG_BACKUP_KEY_FILE", str(key_file))
    monkeypatch.setenv("WORKLOG_SECRET_KEY", "test-secret-key-at-least-32-characters-long")
    monkeypatch.setenv("WORKLOG_ADMIN_PASSWORD", "test-pass-123")
    monkeypatch.setenv("TZ", "Asia/Shanghai")
    monkeypatch.setenv("SYNC_ENABLED", "false")
    monkeypatch.setenv("WEBDAV_URL", "")
    monkeypatch.setenv("WEBDAV_PASS", "")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_API_URL", "")

    reset_settings_cache()
    yield {"worklog": worklog_dir, "data": data_dir}
    reset_settings_cache()


@pytest.fixture()
def client(isolated_env: dict[str, Path]) -> Generator[TestClient, None, None]:
    from app.main import create_app

    app = create_app()
    with TestClient(app) as tc:
        yield tc


@pytest.fixture()
def auth_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"password": "test-pass-123"})
    assert resp.status_code == 200
    token = resp.json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Assign pyramid layer markers across existing test modules without altering signatures."""
    file_markers = {
        "test_file_utils.py": ("unit",),
        "test_markdown_utils.py": ("unit", "integration"),
        "test_auth.py": ("api", "smoke"),
        "test_health.py": ("api", "smoke"),
        "test_frontend_smoke.py": ("smoke", "regression"),
        "test_attachments.py": ("api", "integration"),
        "test_records.py": ("api", "integration"),
        "test_tasks.py": ("api", "integration"),
        "test_projects.py": ("api", "integration"),
        "test_problems.py": ("api", "integration"),
        "test_reports.py": ("api", "integration", "regression"),
        "test_reports_search_and_llm.py": ("integration",),
        "test_knowledge_search_dashboard.py": ("api", "integration"),
        "test_knowledge_graph.py": ("api", "integration", "regression"),
        "test_trash_all_entities.py": ("integration",),
        "test_backup_rebuild.py": ("integration",),
        "test_batch2a_foundation.py": ("unit", "api", "integration", "regression"),
        "test_config_and_path_safety.py": ("unit", "integration", "regression"),
        "test_system_backup.py": ("unit", "api", "integration", "regression"),
        "test_integrity_sync.py": ("integration", "regression"),
        "test_sync_safety.py": ("unit", "integration", "regression"),
        "test_sync_and_milestones.py": ("integration", "regression"),
        "test_ai_subproject_a.py": ("unit", "api", "integration"),
        "test_subproject_c.py": ("unit", "api", "integration"),
        "test_subproject_d.py": ("api", "integration", "regression"),
        "test_plugins_and_web_clipper.py": ("unit", "api", "integration", "smoke"),
        "test_plugin_scaffold.py": ("unit", "api", "integration", "smoke"),
        "test_new_plugins_suite.py": ("unit", "api", "integration", "smoke"),
        "test_phase1_last_mile.py": ("unit", "api", "integration", "smoke"),
        "test_phase2_ecosystem_plugins.py": ("unit", "api", "integration", "smoke"),
    }
    for item in items:
        filename = Path(str(item.fspath)).name
        for mark_name in file_markers.get(filename, ()):
            item.add_marker(getattr(pytest.mark, mark_name))
