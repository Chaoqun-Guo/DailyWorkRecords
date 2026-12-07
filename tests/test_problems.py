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


def test_problem_filters_and_sorting(client: TestClient, auth_headers: dict[str, str]):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "FilterProj"},
    ).json()["data"]
    p1 = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={
            "title": "P1内存溢出",
            "phenomenon": "OOM crash",
            "root_cause": "连接池泄露",
            "solution": "限制连接上限",
            "severity": "critical",
            "status": "open",
            "project_id": proj["id"],
        },
    ).json()["data"]
    p2 = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={
            "title": "P2样式错位",
            "phenomenon": "移动端换行",
            "severity": "low",
            "status": "resolved",
        },
    ).json()["data"]

    # Keyword across root_cause / solution
    by_q = client.get("/api/v1/problems?q=连接池泄露", headers=auth_headers).json()["data"]["items"]
    assert [x["id"] for x in by_q] == [p1["id"]]

    # Severity + status filter
    by_sev = client.get("/api/v1/problems?severity=critical&status=open", headers=auth_headers).json()["data"]["items"]
    assert [x["id"] for x in by_sev] == [p1["id"]]

    # Project filter including __none__
    by_proj = client.get(f"/api/v1/problems?project_id={proj['id']}", headers=auth_headers).json()["data"]["items"]
    assert [x["id"] for x in by_proj] == [p1["id"]]
    no_proj = client.get("/api/v1/problems?project_id=__none__", headers=auth_headers).json()["data"]["items"]
    assert [x["id"] for x in no_proj] == [p2["id"]]

    # Date range filter (empty for future dates)
    empty_date = client.get(
        "/api/v1/problems?start_date=2099-01-01&end_date=2099-12-31", headers=auth_headers
    ).json()["data"]["items"]
    assert empty_date == []

    # Severity sort (-severity puts critical first; severity puts low first)
    desc_sev = client.get("/api/v1/problems?sort=-severity", headers=auth_headers).json()["data"]["items"]
    assert desc_sev[0]["id"] == p1["id"]
    asc_sev = client.get("/api/v1/problems?sort=severity", headers=auth_headers).json()["data"]["items"]
    assert asc_sev[0]["id"] == p2["id"]
