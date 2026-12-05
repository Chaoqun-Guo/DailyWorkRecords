from pathlib import Path
from fastapi.testclient import TestClient


def test_problem_three_sections_and_resolution(client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]):
    pr = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={
            "title": "SQLite 并发写入 database is locked",
            "phenomenon": "并发请求时偶发 OperationalError",
            "root_cause": "未开启 WAL 与 busy_timeout",
            "solution": "开启 WAL 并增加写互斥锁",
            "severity": "high",
        },
    )
    assert pr.status_code == 201
    prob_id = pr.json()["data"]["id"]
    md_path = isolated_env["worklog"] / f"problems/{prob_id}.md"
    assert md_path.is_file()
    raw = md_path.read_text(encoding="utf-8")
    assert "## 问题现象" in raw and "## 原因分析" in raw and "## 解决方案" in raw

    # Link a record
    client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "锁超时复现日志", "content": "压测复现步骤", "problem_id": prob_id},
    )
    recs = client.get(f"/api/v1/problems/{prob_id}/records", headers=auth_headers)
    assert recs.status_code == 200
    assert recs.json()["data"]["total"] == 1

    # Resolve
    res = client.patch(
        f"/api/v1/problems/{prob_id}/status",
        headers=auth_headers,
        json={"status": "resolved"},
    )
    assert res.status_code == 200
    assert res.json()["data"]["resolved_at"]
