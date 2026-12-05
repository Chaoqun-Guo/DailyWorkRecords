"""Multi-layer integration, API contract, unit JS, and regression test suite."""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[1]


@pytest.mark.unit
def test_frontend_utils_and_auth_node_esm() -> None:
    """Execute pure frontend ESM helper modules directly in Node.js."""
    script = f"""
const store = new Map();
globalThis.localStorage = {{
  getItem: (k) => store.has(k) ? store.get(k) : null,
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
}};
const auth = await import({json.dumps((ROOT_DIR / "frontend/js/auth.js").as_uri())});
const utils = await import({json.dumps((ROOT_DIR / "frontend/js/utils.js").as_uri())});

if (auth.isAuthenticated() !== false) throw new Error("expected unauthenticated initially");
auth.setToken("jwt-abc");
if (!auth.isAuthenticated() || auth.getToken() !== "jwt-abc") throw new Error("token roundtrip failed");
if (utils.authMediaUrl("/api/v1/attachments/att1") !== "/api/v1/attachments/att1?token=jwt-abc") {{
  throw new Error("authMediaUrl failed");
}}
auth.clearToken();
if (auth.isAuthenticated() !== false) throw new Error("clearToken failed");

if (utils.escapeHtml("<script>alert('x')</script>") !== "&lt;script&gt;alert(&#39;x&#39;)&lt;/script&gt;") {{
  throw new Error("escapeHtml failed");
}}
if (utils.entityHref("knowledge", "k1") !== "#/knowledge/k1") throw new Error("entityHref failed");
if (utils.formatTimeShort("2026-12-01T10:15:30+08:00") !== "2026-12-01 10:15") throw new Error("formatTimeShort failed");
const wb = utils.currentWeekBounds();
if (!/^\\d{{4}}-\\d{{2}}-\\d{{2}}$/.test(wb.start) || !/^\\d{{4}}-\\d{{2}}-\\d{{2}}$/.test(wb.end)) {{
  throw new Error("currentWeekBounds invalid");
}}
console.log("NODE_ESM_OK");
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    assert "NODE_ESM_OK" in proc.stdout


@pytest.mark.api
def test_api_contract_auth_and_error_matrix(client: TestClient, auth_headers: dict[str, str]) -> None:
    """Verify auth enforcement, envelope structure, 404/400/422 error codes, and path security."""
    protected_gets = [
        "/api/v1/dashboard/today",
        "/api/v1/records",
        "/api/v1/tasks",
        "/api/v1/projects",
        "/api/v1/problems",
        "/api/v1/reports",
        "/api/v1/knowledge/articles",
        "/api/v1/knowledge/graph",
        "/api/v1/search?q=test",
        "/api/v1/tokens",
        "/api/v1/notifications/channels",
        "/api/v1/shares",
        "/api/v1/backup/archives",
        "/api/v1/system/config",
        "/api/v1/system/integrity-check",
    ]
    for path in protected_gets:
        resp = client.get(path)
        assert resp.status_code == 401, f"{path} returned {resp.status_code}"
        body = resp.json()
        assert body["code"] == "E-1001"
        assert "request_id" in body

    # Not found error code contract
    for missing_path in (
        "/api/v1/records/missing-id",
        "/api/v1/tasks/missing-id",
        "/api/v1/projects/missing-id",
        "/api/v1/problems/missing-id",
        "/api/v1/reports/missing-id",
        "/api/v1/knowledge/articles/missing-id",
    ):
        r404 = client.get(missing_path, headers=auth_headers)
        assert r404.status_code == 404, f"{missing_path} -> {r404.status_code}"
        assert r404.json()["code"] == "E-2001"

    # Schema validation (422) & path traversal guard (400 E-4003)
    bad_task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": ""},
    )
    assert bad_task.status_code == 422

    bad_archive = client.get(
        "/api/v1/backup/archives/..%2F..%2Fetc%2Fpasswd/download",
        headers=auth_headers,
    )
    assert bad_archive.status_code == 400
    assert bad_archive.json()["code"] == "E-4003"


@pytest.mark.integration
def test_integration_cross_module_workflow(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
) -> None:
    """Exercise full integrated lifecycle across projects, tasks, notes, problems, knowledge, reports, search & backup."""
    # 1. Project + Milestone
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "集成测试项目", "slug": "integ-proj"},
    ).json()["data"]
    ms = client.post(
        f"/api/v1/projects/{proj['id']}/milestones",
        headers=auth_headers,
        json={"title": "里程碑Alpha", "target_date": "2026-12-10"},
    ).json()["data"]
    client.put(
        f"/api/v1/projects/{proj['id']}/milestones/{ms['id']}",
        headers=auth_headers,
        json={"status": "completed"},
    )

    # 2. Task completed on backfill date -> feeds daily report
    task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "完成核心集成链路", "priority": "P1", "due_date": "2026-11-22", "project_id": proj["id"]},
    ).json()["data"]
    client.patch(f"/api/v1/tasks/{task['id']}/status", headers=auth_headers, json={"status": "done"})

    # 3. Knowledge article + forward wikilink + problem resolution
    art_src = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"title": "集成前置文档", "type": "memory", "project_id": proj["id"], "content": "详见 [[集成目标文档]]"},
    ).json()["data"]
    art_tgt = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"title": "集成目标文档", "type": "article", "project_id": proj["id"], "content": "UniqueIntegToken99"},
    ).json()["data"]
    prob = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={"title": "集成测试问题", "project_id": proj["id"], "phenomenon": "现象X", "root_cause": "根因Y", "solution": "方案Z"},
    ).json()["data"]
    client.patch(f"/api/v1/problems/{prob['id']}/status", headers=auth_headers, json={"status": "resolved"})

    # 4. Attachment + backfill record -> versions & rollback
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 16
    att = client.post(
        "/api/v1/attachments/upload",
        headers=auth_headers,
        files={"file": ("integ.png", png_bytes, "image/png")},
    ).json()["data"]
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "集成补记记录",
            "content": f"记录正文 v1 ![img](/api/v1/attachments/{att['id']})",
            "record_date": "2026-11-22",
            "project_id": proj["id"],
            "task_id": task["id"],
            "problem_id": prob["id"],
            "attachments": [att["id"]],
        },
    ).json()["data"]

    # 5. Report + graph + FTS search + ZIP export + rebuild + integrity
    rep = client.post("/api/v1/reports/daily/generate", headers=auth_headers, json={"date": "2026-11-22"}).json()["data"]
    assert "集成补记记录" in rep["content"]

    graph = client.get("/api/v1/knowledge/graph", headers=auth_headers).json()["data"]
    edges = {(e["source"], e["target"], e["kind"]) for e in graph["edges"]}
    assert (f"knowledge:{art_src['id']}", f"knowledge:{art_tgt['id']}", "wikilink") in edges

    sr = client.get("/api/v1/search?q=UniqueIntegToken99", headers=auth_headers).json()["data"]
    assert sr["total"] == 1

    exp_zip = client.post("/api/v1/backup/export", headers=auth_headers)
    assert exp_zip.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(exp_zip.content))
    assert any(rec["id"] in name for name in zf.namelist())

    rb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rb.status_code == 200
    integ = client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]
    assert integ["is_consistent"] is True


@pytest.mark.regression
def test_regression_sync_conflict_loop_and_share_polling_guards() -> None:
    """Ensure fixed infrastructure & SPA regressions remain intact."""
    sync_sh = (ROOT_DIR / "sync" / "sync.sh").read_text(encoding="utf-8")
    assert "--backup-dir webdav:/.sync/archive" in sync_sh
    assert "--use-server-modtime" in sync_sh
    assert "--update" in sync_sh

    filter_rules = (ROOT_DIR / "sync" / "filter-rules.txt").read_text(encoding="utf-8")
    assert "- *.conflict-*" in filter_rules

    app_js = (ROOT_DIR / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert '#/share' in app_js
    assert "refreshSyncIndicator" in app_js
