import io
import zipfile
from pathlib import Path
from fastapi.testclient import TestClient


def test_zip_export_import_and_16_step_sqlite_rebuild(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    # Populate diverse data
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "重建测试项目", "slug": "rebuild-proj", "description": "desc"},
    ).json()["data"]
    client.post(
        "/api/v1/projects/" + proj["id"] + "/milestones",
        headers=auth_headers,
        json={"title": "M1", "target_date": "2026-12-31"},
    )
    task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "重建任务", "project_id": proj["id"], "status": "doing", "priority": "P1"},
    ).json()["data"]
    prob = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={
            "title": "重建问题",
            "phenomenon": "现象A",
            "root_cause": "原因B",
            "solution": "方案C",
            "project_id": proj["id"],
            "status": "resolved",
        },
    ).json()["data"]
    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "memory", "title": "记忆文档", "content": "核心经验", "project_id": proj["id"], "tags": ["记忆"]},
    ).json()["data"]
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 16
    att = client.post(
        "/api/v1/attachments/upload",
        headers=auth_headers,
        files={"file": ("shot.png", png_bytes, "image/png")},
    ).json()["data"]
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "重建测试记录",
            "content": "包含 [[记忆文档]] 与唯一关键词 RebuildMagicToken",
            "project_id": proj["id"],
            "task_id": task["id"],
            "problem_id": prob["id"],
            "attachments": [att["id"]],
            "tags": ["测试标签"],
        },
    ).json()["data"]
    client.post("/api/v1/reports/daily/generate", headers=auth_headers, json={"date": "2026-11-30"})

    # Export ZIP
    exp = client.post("/api/v1/backup/export", headers=auth_headers)
    assert exp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(exp.content))
    names = zf.namelist()
    assert any(rec["id"] in n for n in names)
    assert not any(".tmp" in n for n in names)

    # Wipe SQLite DB completely and recreate empty schema, then rebuild index (Constraint B-12)
    db_file = isolated_env["data"] / "worklog.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_file) + suffix)
        if p.exists():
            p.unlink()

    rb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rb.status_code == 200
    rb_data = rb.json()["data"]
    assert rb_data["records"] >= 1
    assert rb_data["tasks"] >= 1
    assert rb_data["projects"] >= 1
    assert rb_data["problems"] >= 1
    assert rb_data["knowledge_articles"] >= 1

    # Search must find RebuildMagicToken after rebuild
    sr = client.get("/api/v1/search?q=RebuildMagicToken", headers=auth_headers)
    assert sr.status_code == 200
    assert sr.json()["data"]["total"] == 1

    # Import ZIP works cleanly
    imp = client.post(
        "/api/v1/backup/import",
        headers=auth_headers,
        files={"file": ("backup.zip", exp.content, "application/zip")},
    )
    assert imp.status_code == 200
    assert imp.json()["data"]["rebuild"]["records"] >= 1
