"""Comprehensive API and functional tests for Phase 2 workflow & privacy plugins:
habit-okr, people-crm, expense-ledger, private-vault, and note-history.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import openpyxl
from fastapi.testclient import TestClient


def _local_dates() -> tuple[str, str]:
    now = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return now.isoformat(), (now - timedelta(days=1)).isoformat()


def test_phase2_plugins_auth_and_enable_guard(client: TestClient, auth_headers: dict[str, str]):
    endpoints = {
        "habit-okr": "state",
        "people-crm": "contacts",
        "expense-ledger": "summary",
        "private-vault": "vault/status",
        "note-history": "entities",
    }
    for pid, ep in endpoints.items():
        assert client.get(f"/api/v1/plugins/{pid}/{ep}").status_code == 401
        assert client.post(f"/api/v1/plugins/{pid}/disable", headers=auth_headers).status_code == 200
        assert client.get(f"/api/v1/plugins/{pid}/{ep}", headers=auth_headers).status_code == 403
        assert client.post(f"/api/v1/plugins/{pid}/enable", headers=auth_headers).status_code == 200
        assert client.get(f"/api/v1/plugins/{pid}/{ep}", headers=auth_headers).status_code == 200


def test_habit_okr_plugin_suite(client: TestClient, auth_headers: dict[str, str]):
    today, yesterday = _local_dates()

    # 1. Create habit & check in yesterday + today -> streak == 2
    h_resp = client.post(
        "/api/v1/plugins/habit-okr/habits",
        headers=auth_headers,
        json={"title": "每日复盘 15 分钟", "frequency": "daily", "target_per_week": 7, "category": "思考"},
    )
    assert h_resp.status_code == 200
    hid = h_resp.json()["data"]["id"]

    c1 = client.post(f"/api/v1/plugins/habit-okr/habits/{hid}/checkin", headers=auth_headers, json={"date": yesterday, "delta": 1})
    c2 = client.post(f"/api/v1/plugins/habit-okr/habits/{hid}/checkin", headers=auth_headers, json={"date": today, "delta": 1})
    assert c1.status_code == 200 and c2.status_code == 200
    assert c2.json()["data"]["current_streak"] >= 2

    # 2. Heatmap SVG rendered
    hm = client.get("/api/v1/plugins/habit-okr/heatmap", headers=auth_headers)
    assert hm.status_code == 200 and "<svg" in hm.json()["data"]["svg"]

    # 3. Create OKR & verify weighted progress
    okr_resp = client.post(
        "/api/v1/plugins/habit-okr/okrs",
        headers=auth_headers,
        json={
            "cycle": "2026-Q4",
            "title": "完成生态 2.0 升级",
            "key_results": [
                {"title": "新增插件数", "start_value": 0, "target_value": 10, "current_value": 5, "unit": "个", "weight": 60},
                {"title": "测试覆盖率", "start_value": 0, "target_value": 100, "current_value": 100, "unit": "%", "weight": 40},
            ],
        },
    )
    assert okr_resp.status_code == 200
    okr = okr_resp.json()["data"]
    assert abs(float(okr["progress_pct"]) - 70.0) < 0.2
    kr_id = okr["key_results"][0]["id"]

    # 4. KR -> Task & Export review
    t_resp = client.post(
        f"/api/v1/plugins/habit-okr/okrs/{okr['id']}/to-task",
        headers=auth_headers,
        json={"kr_id": kr_id, "priority": "P1"},
    )
    assert t_resp.status_code == 200
    task_id = t_resp.json()["data"]["task"]["id"]

    exp = client.post(
        "/api/v1/plugins/habit-okr/export-review",
        headers=auth_headers,
        json={"target": "record", "cycle": "2026-Q4"},
    )
    assert exp.status_code == 200
    rec_id = exp.json()["data"]["entity_id"]

    # Cleanup
    assert client.delete(f"/api/v1/tasks/{task_id}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/records/{rec_id}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/plugins/habit-okr/habits/{hid}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/plugins/habit-okr/okrs/{okr['id']}", headers=auth_headers).status_code == 200


def test_people_crm_plugin_suite(client: TestClient, auth_headers: dict[str, str]):
    stale_date = (datetime.now(ZoneInfo("Asia/Shanghai")).date() - timedelta(days=20)).isoformat()
    c_resp = client.post(
        "/api/v1/plugins/people-crm/contacts",
        headers=auth_headers,
        json={
            "name": "陈架构",
            "role": "技术总监",
            "relation": "manager",
            "followup_days": 14,
            "last_contact_date": stale_date,
        },
    )
    assert c_resp.status_code == 200
    cid = c_resp.json()["data"]["id"]

    overdue_list = client.get("/api/v1/plugins/people-crm/contacts?overdue_only=true", headers=auth_headers)
    assert overdue_list.status_code == 200
    assert any(x["id"] == cid for x in overdue_list.json()["data"]["items"])

    today, _ = _local_dates()
    inter = client.post(
        f"/api/v1/plugins/people-crm/contacts/{cid}/interactions",
        headers=auth_headers,
        json={
            "date": today,
            "topic": "Q4 架构演进 1v1",
            "summary": "对齐微内核插件稳定性目标与压测要求。",
            "commitments": ["本周输出全链路压测报告"],
            "sync_to_record": True,
        },
    )
    assert inter.status_code == 200
    idata = inter.json()["data"]
    assert idata["sync_record_id"]

    t_resp = client.post(
        f"/api/v1/plugins/people-crm/contacts/{cid}/commitment-to-task",
        headers=auth_headers,
        json={"commitment": "本周输出全链路压测报告", "priority": "P1"},
    )
    assert t_resp.status_code == 200
    tid = t_resp.json()["data"]["task"]["id"]

    brief = client.post(f"/api/v1/plugins/people-crm/contacts/{cid}/prep-brief", headers=auth_headers)
    assert brief.status_code == 200 and "陈架构" in brief.json()["data"]["brief"]

    assert client.delete(f"/api/v1/tasks/{tid}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/records/{idata['sync_record_id']}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/plugins/people-crm/contacts/{cid}", headers=auth_headers).status_code == 200


def test_expense_ledger_plugin_suite(client: TestClient, auth_headers: dict[str, str]):
    today, _ = _local_dates()

    # 1. Create a focus session in focus-timer then import idempotently
    ft = client.post(
        "/api/v1/plugins/focus-timer/sessions",
        headers=auth_headers,
        json={"duration_minutes": 60, "mode": "focus", "summary": "架构咨询工时"},
    )
    assert ft.status_code in (200, 201)

    imp1 = client.post("/api/v1/plugins/expense-ledger/billables/import-focus", headers=auth_headers, json={"hourly_rate": 400})
    imp2 = client.post("/api/v1/plugins/expense-ledger/billables/import-focus", headers=auth_headers, json={"hourly_rate": 400})
    assert imp1.status_code == 200 and imp1.json()["data"]["imported"] >= 1
    assert imp2.status_code == 200 and imp2.json()["data"]["imported"] == 0

    # 2. Add expense
    ex = client.post(
        "/api/v1/plugins/expense-ledger/expenses",
        headers=auth_headers,
        json={"title": "高铁差旅车票", "amount": 553.5, "category": "交通", "expense_date": today, "status": "pending"},
    )
    assert ex.status_code == 200
    ex_id = ex.json()["data"]["id"]

    # 3. Summary + SVG + XLSX export
    sm = client.get("/api/v1/plugins/expense-ledger/summary", headers=auth_headers)
    assert sm.status_code == 200 and sm.json()["data"]["expense_total"] >= 553.5
    assert "<svg" in sm.json()["data"]["chart_svg"]

    exp = client.post("/api/v1/plugins/expense-ledger/export", headers=auth_headers, json={"format": "xlsx"})
    assert exp.status_code == 200
    dl = client.get(exp.json()["data"]["download_url"], headers=auth_headers)
    assert dl.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(dl.content))
    assert len(wb.sheetnames) >= 2
    wb.close()

    # Cleanup
    assert client.delete(f"/api/v1/plugins/expense-ledger/expenses/{ex_id}", headers=auth_headers).status_code == 200
    for b in sm.json()["data"]["billables"]:
        client.delete(f"/api/v1/plugins/expense-ledger/billables/{b['id']}", headers=auth_headers)
    ft_items = client.get("/api/v1/plugins/focus-timer/sessions", headers=auth_headers).json()["data"].get("sessions", [])
    for s in ft_items:
        if s.get("summary") == "架构咨询工时":
            sid = s.get("session_id") or s.get("id")
            if sid:
                client.delete(f"/api/v1/plugins/focus-timer/sessions/{sid}", headers=auth_headers)


def test_private_vault_e2ee_plugin_suite(client: TestClient, auth_headers: dict[str, str]):
    st0 = client.get("/api/v1/plugins/private-vault/vault/status", headers=auth_headers).json()["data"]
    assert st0["initialized"] is False

    # Reject missing cipher payload
    bad_init = client.post("/api/v1/plugins/private-vault/vault/init", headers=auth_headers, json={})
    assert bad_init.status_code in (400, 422)

    init_resp = client.post(
        "/api/v1/plugins/private-vault/vault/init",
        headers=auth_headers,
        json={
            "kdf": {"alg": "PBKDF2-SHA256", "iterations": 200000, "salt_b64": "c2FsdDEyMzQ1Njc4"},
            "verifier": {"iv_b64": "aXYxMjM0NTY3ODkwMTI=", "ciphertext_b64": "Y2lwaGVydGV4dF92MQ=="},
        },
    )
    assert init_resp.status_code == 200

    # Create encrypted note (opaque blob containing no plaintext keywords)
    note_resp = client.post(
        "/api/v1/plugins/private-vault/vault/notes",
        headers=auth_headers,
        json={"iv_b64": "bm90ZV9pdl8xMjM=", "ciphertext_b64": "b3BhcXVlX2VuY3J5cHRlZF9wYXlsb2Fk"},
    )
    assert note_resp.status_code == 200
    nid = note_resp.json()["data"]["id"]

    # Must NOT leak into FTS5 core search
    sr = client.get("/api/v1/search?q=b3BhcXVlX2VuY3J5cHRlZF9wYXlsb2Fk", headers=auth_headers).json()["data"]
    assert sr["total"] == 0

    # Atomic rekey
    rk = client.post(
        "/api/v1/plugins/private-vault/vault/rekey",
        headers=auth_headers,
        json={
            "kdf": {"alg": "PBKDF2-SHA256", "iterations": 200000, "salt_b64": "bmV3X3NhbHRfMTIz"},
            "verifier": {"iv_b64": "bmV3X2l2X3Yx", "ciphertext_b64": "bmV3X3ZlcmlmaWVyX2V4"},
            "notes": [{"id": nid, "iv_b64": "cmVrZXlfaXZfMQ==", "ciphertext_b64": "cmVrZXlfaXRlbV8x"}],
        },
    )
    assert rk.status_code == 200

    # Cleanup
    assert client.delete(f"/api/v1/plugins/private-vault/vault/notes/{nid}", headers=auth_headers).status_code == 200
    assert client.delete("/api/v1/plugins/private-vault/vault/reset", headers=auth_headers).status_code == 200


def test_note_history_plugin_suite(client: TestClient, auth_headers: dict[str, str]):
    # 1. Knowledge article snapshots + diff + safe restore
    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"title": "快照对比测试文章", "type": "article", "content": "第一行\n第二行旧内容\n第三行"},
    ).json()["data"]
    aid = art["id"]

    snap1 = client.post(
        f"/api/v1/plugins/note-history/snapshots/knowledge/{aid}",
        headers=auth_headers,
        json={"note": "初始基线"},
    )
    assert snap1.status_code == 200

    assert (
        client.put(
            f"/api/v1/knowledge/articles/{aid}",
            headers=auth_headers,
            json={"content": "第一行\n第二行修改后\n第三行\n第四行新增"},
        ).status_code
        == 200
    )

    snaps = client.get(f"/api/v1/plugins/note-history/snapshots/knowledge/{aid}", headers=auth_headers).json()["data"]["items"]
    assert len(snaps) >= 1
    v1_id = snaps[-1]["version_id"]

    diff = client.post(
        "/api/v1/plugins/note-history/diff",
        headers=auth_headers,
        json={"entity_type": "knowledge", "entity_id": aid, "left_version": v1_id, "right_version": "current"},
    )
    assert diff.status_code == 200
    ddata = diff.json()["data"]
    assert ddata["stats"]["added"] >= 1
    assert any(ln["kind"] != "equal" for ln in ddata["lines"])

    rest = client.post(
        "/api/v1/plugins/note-history/rollback",
        headers=auth_headers,
        json={"entity_type": "knowledge", "entity_id": aid, "version_id": v1_id},
    )
    assert rest.status_code == 200
    reloaded = client.get(f"/api/v1/knowledge/articles/{aid}", headers=auth_headers).json()["data"]
    assert "第二行旧内容" in reloaded["content"]

    # 2. Record native version integration
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "版本测试记录", "type": "note", "content": "记录初版\nline B"},
    ).json()["data"]
    rid = rec["id"]
    client.put(f"/api/v1/records/{rid}", headers=auth_headers, json={"content": "记录新版\nline B\nline C"})
    rsnaps = client.get(f"/api/v1/plugins/note-history/snapshots/record/{rid}", headers=auth_headers)
    assert rsnaps.status_code == 200 and len(rsnaps.json()["data"]["items"]) >= 1

    # Cleanup
    assert client.delete(f"/api/v1/knowledge/articles/{aid}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/records/{rid}", headers=auth_headers).status_code == 200
