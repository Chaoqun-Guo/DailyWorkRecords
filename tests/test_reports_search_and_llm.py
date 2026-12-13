from pathlib import Path
from fastapi.testclient import TestClient

from app.config import Settings
from app.services.llm_service import LLMService


def test_llm_deepseek_defaults(isolated_env: dict[str, Path]):
    s = Settings(LLM_API_KEY=" sk-test-123 ")
    svc = LLMService(s)
    assert svc.is_configured() is True
    assert svc.api_key == "sk-test-123"
    assert svc.api_url == "https://api.deepseek.com"
    assert svc.model_name == "deepseek-chat"


def test_search_covers_reports_and_survives_rebuild(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "UniqueReportKeyword99", "content": "Report body seed", "record_date": "2026-11-30"},
    )
    rep = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": "2026-11-30"},
    )
    assert rep.status_code == 200

    # Search specifically for type=report
    sr = client.get("/api/v1/search?q=UniqueReportKeyword99&types=report", headers=auth_headers)
    assert sr.status_code == 200
    assert sr.json()["data"]["total"] == 1
    assert sr.json()["data"]["items"][0]["entity_type"] == "report"
    assert "<mark>" in sr.json()["data"]["items"][0]["snippet"]

    # Wipe DB and rebuild -> report still searchable
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(isolated_env["data"] / "worklog.db") + suffix)
        if p.exists():
            p.unlink()
    rb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rb.status_code == 200

    sr2 = client.get("/api/v1/search?q=UniqueReportKeyword99&types=report", headers=auth_headers)
    assert sr2.status_code == 200
    assert sr2.json()["data"]["total"] == 1
