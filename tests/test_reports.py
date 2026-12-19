from pathlib import Path
from fastapi.testclient import TestClient


def test_daily_report_pure_and_never_overwrites_manual_edit(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    from app.utils.time_utils import today_str
    target_date = today_str(client.app.state.settings.tz)
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "完成数据层", "content": "原始工作记录内容", "record_date": target_date},
    ).json()["data"]
    rec_file = isolated_env["worklog"] / rec["file_path"]
    rec_bytes_before = rec_file.read_bytes()

    task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "实现日报纯函数", "status": "done"},
    ).json()["data"]
    assert task["completed_at"].startswith(target_date)

    # Generate daily report
    gen = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": target_date, "force_new_version": False},
    )
    assert gen.status_code == 200
    report = gen.json()["data"]
    assert "## 今日完成" in report["content"]
    assert "## 进行中与卡点" in report["content"]
    assert "## 明日预设" in report["content"]
    assert "完成数据层" in report["content"]
    assert "实现日报纯函数" in report["content"]

    # Constraint B-5: original record must be untouched
    assert rec_file.read_bytes() == rec_bytes_before

    # Manual edit
    edit = client.put(
        f"/api/v1/reports/daily/{target_date}",
        headers=auth_headers,
        json={"content": "## 今日完成\n\n- 人工精修版本\n\n## 进行中与卡点\n\n无\n\n## 明日预设\n\n继续开发"},
    )
    assert edit.status_code == 200
    assert edit.json()["data"]["status"] == "edited"
    assert edit.json()["data"]["version"] == 2

    # Regenerate without force_new_version asks confirmation (Constraint B-6)
    regen_ask = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": target_date, "force_new_version": False},
    )
    assert regen_ask.status_code == 200
    assert regen_ask.json()["data"]["confirm_required"] is True

    # Regenerate with force_new_version creates v3 and snapshots v2
    regen_ok = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": target_date, "force_new_version": True},
    )
    assert regen_ok.status_code == 200
    assert regen_ok.json()["data"]["version"] == 3

    vers = client.get(f"/api/v1/reports/{report['id']}/versions", headers=auth_headers)
    assert vers.status_code == 200
    assert len(vers.json()["data"]["items"]) >= 2

    # Export markdown
    exp = client.get(f"/api/v1/reports/{report['id']}/export", headers=auth_headers)
    assert exp.status_code == 200
    assert "attachment" in exp.headers.get("content-disposition", "")


def test_weekly_monthly_and_project_reports(client: TestClient, auth_headers: dict[str, str]):
    proj = client.post("/api/v1/projects", headers=auth_headers, json={"name": "Alpha"}).json()["data"]
    client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "周内工作", "content": "推进核心功能", "record_date": "2026-11-30", "project_id": proj["id"]},
    )

    wk = client.post(
        "/api/v1/reports/weekly/generate",
        headers=auth_headers,
        json={"start_date": "2026-11-30", "end_date": "2026-12-06"},
    )
    assert wk.status_code == 200
    assert "## 本周概要" in wk.json()["data"]["content"]

    mo = client.post(
        "/api/v1/reports/monthly/generate",
        headers=auth_headers,
        json={"month": "2026-11"},
    )
    assert mo.status_code == 200
    assert "## 月度概要" in mo.json()["data"]["content"]

    pr = client.post(f"/api/v1/reports/project/{proj['id']}/generate", headers=auth_headers)
    assert pr.status_code == 200
    assert "Alpha" in pr.json()["data"]["content"]


def test_delete_report_removes_files_versions_shares_and_fts(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    gen = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": "2026-11-28"},
    )
    assert gen.status_code == 200
    rep = gen.json()["data"]

    # Edit once so versions/{id}/v1.md and record_versions exist
    edited = client.put(
        f"/api/v1/reports/{rep['id']}",
        headers=auth_headers,
        json={"content": "## 修改后的日报\n\n- 唯一报告检索关键字DeleteReportCheck"},
    )
    assert edited.status_code == 200

    # Attach a share link targeting the report
    sh = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "report", "entity_id": rep["id"]},
    ).json()["data"]

    assert (isolated_env["worklog"] / rep["file_path"]).is_file()
    assert (isolated_env["worklog"] / "versions" / rep["id"]).is_dir()

    deleted = client.delete(f"/api/v1/reports/{rep['id']}", headers=auth_headers)
    assert deleted.status_code == 200
    assert deleted.json()["data"]["deleted"] is True

    # Missing report returns 404
    assert client.get(f"/api/v1/reports/{rep['id']}", headers=auth_headers).status_code == 404
    assert client.delete(f"/api/v1/reports/{rep['id']}", headers=auth_headers).status_code == 404

    # Disk file, version directory, share link, and FTS entry removed
    assert not (isolated_env["worklog"] / rep["file_path"]).exists()
    assert not (isolated_env["worklog"] / "versions" / rep["id"]).exists()
    shares_after = client.get("/api/v1/shares", headers=auth_headers).json()["data"]["items"]
    assert all(s["id"] != sh["id"] for s in shares_after)
    srch = client.get("/api/v1/search?q=DeleteReportCheck", headers=auth_headers).json()["data"]["items"]
    assert not srch
    chk = client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]
    assert chk["is_consistent"] is True


def test_report_version_rollback(client: TestClient, auth_headers: dict[str, str]):
    gen = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": "2026-11-29"},
    ).json()["data"]
    orig_content = gen["content"]

    v2 = client.put(
        f"/api/v1/reports/{gen['id']}",
        headers=auth_headers,
        json={"content": "## 第二版手动修改内容"},
    ).json()["data"]
    assert v2["version"] == 2

    rb = client.post(
        f"/api/v1/reports/{gen['id']}/versions/1/rollback",
        headers=auth_headers,
    )
    assert rb.status_code == 200
    rb_data = rb.json()["data"]
    assert rb_data["version"] == 3
    assert rb_data["content"] == orig_content

    assert client.post(
        f"/api/v1/reports/{gen['id']}/versions/999/rollback",
        headers=auth_headers,
    ).status_code == 404


def test_report_filters_and_sorting(client: TestClient, auth_headers: dict[str, str]):
    r1 = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": "2026-12-01"},
    ).json()["data"]
    r2 = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": "2026-12-05"},
    ).json()["data"]
    client.put(
        f"/api/v1/reports/{r2['id']}",
        headers=auth_headers,
        json={"content": "## 独有关键字_REPORT_FILTER_MARKER"},
    )

    # Filter by status=edited vs draft
    edited = client.get("/api/v1/reports?type=daily&status=edited", headers=auth_headers).json()["data"]["items"]
    assert [x["id"] for x in edited] == [r2["id"]]
    drafts = client.get("/api/v1/reports?type=daily&status=draft", headers=auth_headers).json()["data"]["items"]
    assert [x["id"] for x in drafts] == [r1["id"]]

    # Filter by date range
    ranged = client.get(
        "/api/v1/reports?type=daily&start_date=2026-12-02&end_date=2026-12-06",
        headers=auth_headers,
    ).json()["data"]["items"]
    assert [x["id"] for x in ranged] == [r2["id"]]

    # Filter by FTS keyword q
    by_q = client.get(
        "/api/v1/reports?type=daily&q=REPORT_FILTER_MARKER", headers=auth_headers
    ).json()["data"]["items"]
    assert [x["id"] for x in by_q] == [r2["id"]]

    # Sort ascending vs descending by report_date
    asc = client.get("/api/v1/reports?type=daily&sort=report_date", headers=auth_headers).json()["data"]["items"]
    assert [x["id"] for x in asc] == [r1["id"], r2["id"]]
    desc = client.get("/api/v1/reports?type=daily&sort=-report_date", headers=auth_headers).json()["data"]["items"]
    assert [x["id"] for x in desc] == [r2["id"], r1["id"]]
