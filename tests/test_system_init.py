"""Tests for selective system initialization preview and resource reset."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def test_system_init_auth_and_validation(client: TestClient, auth_headers: dict[str, str]):
    assert client.get("/api/v1/system/initialize/preview").status_code == 401
    assert client.post("/api/v1/system/initialize", json={"resources": ["records"]}).status_code == 401

    empty_resp = client.post(
        "/api/v1/system/initialize", headers=auth_headers, json={"resources": []}
    )
    assert empty_resp.status_code == 422

    bad_resp = client.post(
        "/api/v1/system/initialize", headers=auth_headers, json={"resources": ["nonexistent"]}
    )
    assert bad_resp.status_code == 422


def test_selective_init_preserves_unchecked_and_fk_consistency(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    proj = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "InitProj", "slug": "init-proj"},
    ).json()["data"]
    pid = proj["id"]
    client.post(
        f"/api/v1/projects/{pid}/milestones",
        headers=auth_headers,
        json={"title": "InitM1", "target_date": "2026-12-20"},
    )
    task = client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "InitTask", "project_id": pid},
    ).json()["data"]
    rec_keep = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "KeepRecord",
            "content": "保留下来的记录",
            "project_id": pid,
            "task_id": task["id"],
            "tags": ["init-keep"],
            "record_date": "2026-12-06",
        },
    ).json()["data"]
    rec_trash = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "TrashRecord", "content": "回收站测试", "record_date": "2026-12-06"},
    ).json()["data"]
    client.delete(f"/api/v1/records/{rec_trash['id']}", headers=auth_headers)

    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "memory", "title": "KeepMemory", "content": "保留知识", "project_id": pid},
    ).json()["data"]
    prob = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={"title": "KeepProblem", "phenomenon": "问题现象", "project_id": pid},
    ).json()["data"]
    rep = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": "2026-12-06"},
    ).json()["data"]

    prev = client.get("/api/v1/system/initialize/preview", headers=auth_headers)
    assert prev.status_code == 200
    prev_map = {r["id"]: r["count"] for r in prev.json()["data"]["resources"]}
    assert prev_map["projects"] == 1
    assert prev_map["tasks"] == 1
    assert prev_map["records"] == 1
    assert prev_map["trash"] == 1
    assert prev_map["knowledge"] == 1
    assert prev_map["problems"] == 1
    assert prev_map["reports"] == 1

    # Selectively initialize ONLY projects and tasks
    res = client.post(
        "/api/v1/system/initialize",
        headers=auth_headers,
        json={"resources": ["projects", "tasks"], "confirm_text": "INIT", "admin_password": "test-pass-123"},
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["initialized"] == ["projects", "tasks"]
    assert data["removed_counts"]["projects"] == 1
    assert data["removed_counts"]["tasks"] == 1
    assert data["integrity"]["is_consistent"] is True

    # Projects and active tasks cleared; unchecked entities intact with FK cleanly nulled
    assert client.get("/api/v1/projects", headers=auth_headers).json()["data"]["total"] == 0
    assert client.get("/api/v1/tasks", headers=auth_headers).json()["data"]["total"] == 0

    kept_rec = client.get(f"/api/v1/records/{rec_keep['id']}", headers=auth_headers).json()["data"]
    assert kept_rec["title"] == "KeepRecord"
    assert kept_rec["project_id"] is None
    assert kept_rec["task_id"] is None

    kept_art = client.get(f"/api/v1/knowledge/articles/{art['id']}", headers=auth_headers).json()["data"]
    assert kept_art["project_id"] is None

    kept_prob = client.get(f"/api/v1/problems/{prob['id']}", headers=auth_headers).json()["data"]
    assert kept_prob["project_id"] is None
    assert client.get("/api/v1/reports/daily/2026-12-06", headers=auth_headers).status_code == 200
    assert client.get("/api/v1/records/trash", headers=auth_headers).json()["data"]["total"] == 1

    # Subsequent 16-step rebuild must succeed without foreign-key constraint errors (1 active + 1 trashed)
    rb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rb.status_code == 200
    assert rb.json()["data"]["records"] == 2
    assert client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]["is_consistent"] is True


def test_full_selective_init_clears_plugins_backups_integrations_and_keeps_auth(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    # Seed records, knowledge, trash, backup archive, token, dashboard layout & plugin data
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "ToWipeRec", "content": "待清理记录", "record_date": "2026-12-06"},
    ).json()["data"]
    client.post("/api/v1/tokens", headers=auth_headers, json={"name": "init-token"})
    client.post("/api/v1/shares", headers=auth_headers, json={"entity_type": "record", "entity_id": rec["id"]})
    client.post("/api/v1/backup/archives", headers=auth_headers)
    client.put(
        "/api/v1/dashboard/layout",
        headers=auth_headers,
        json={"modules": [{"id": "core-briefing", "visible": False, "order": 0}]},
    )

    pdata_file = isolated_env["data"] / "plugins" / "web-clipper" / "history.json"
    pdata_file.parent.mkdir(parents=True, exist_ok=True)
    pdata_file.write_text('{"items":[1]}', encoding="utf-8")

    uninst = client.delete(
        "/api/v1/plugins/rss-digest?purge_data=false",
        headers=auth_headers,
    )
    assert uninst.status_code == 200

    res = client.post(
        "/api/v1/system/initialize",
        headers=auth_headers,
        json={
            "confirm_text": "INIT",
            "admin_password": "test-pass-123",
            "resources": [
                "records",
                "trash",
                "plugins_data",
                "plugins_config",
                "backups",
                "integrations",
                "system_prefs",
            ]
        },
    )
    assert res.status_code == 200
    d = res.json()["data"]
    assert d["integrity"]["is_consistent"] is True
    assert d["integrity"]["total_md_files"] == 0

    assert client.get("/api/v1/records", headers=auth_headers).json()["data"]["total"] == 0
    assert client.get("/api/v1/tokens", headers=auth_headers).json()["data"]["total"] == 0
    assert client.get("/api/v1/shares", headers=auth_headers).json()["data"]["total"] == 0
    assert client.get("/api/v1/backup/archives", headers=auth_headers).json()["data"]["total"] == 0
    assert not pdata_file.exists()
    assert client.get("/api/v1/plugins/uninstalled", headers=auth_headers).json()["data"]["total"] == 0

    # Admin auth session remains valid
    cfg = client.get("/api/v1/system/config", headers=auth_headers)
    assert cfg.status_code == 200


def test_verify_password_and_system_init_dual_check(
    client: TestClient, auth_headers: dict[str, str]
):
    assert client.post("/api/v1/auth/verify-password", json={"password": "test-pass-123"}).status_code == 401

    bad = client.post(
        "/api/v1/auth/verify-password",
        headers=auth_headers,
        json={"password": "wrong-password"},
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == "E-1004"

    good = client.post(
        "/api/v1/auth/verify-password",
        headers=auth_headers,
        json={"password": "test-pass-123"},
    )
    assert good.status_code == 200
    assert good.json()["data"]["verified"] is True

    bad_word = client.post(
        "/api/v1/system/initialize",
        headers=auth_headers,
        json={"resources": ["backups"], "confirm_text": "DELETE", "admin_password": "test-pass-123"},
    )
    assert bad_word.status_code == 400

    bad_pw = client.post(
        "/api/v1/system/initialize",
        headers=auth_headers,
        json={"resources": ["backups"], "confirm_text": "INIT", "admin_password": "wrong"},
    )
    assert bad_pw.status_code == 400

    ok_init = client.post(
        "/api/v1/system/initialize",
        headers=auth_headers,
        json={"resources": ["backups"], "confirm_text": "INIT", "admin_password": "test-pass-123"},
    )
    assert ok_init.status_code == 200


def test_plugin_history_is_selective_and_runtime_is_fresh(client, auth_headers, isolated_env):
    manager = client.app.state.plugin_manager
    pid = "pdf-toolkit"
    manager.update_plugin_preferences({"pinned": [pid], "record_recent": pid, "hidden": ["workflow-pipelines"]})
    ctx = manager._contexts[pid]
    marker = ctx.data_dir / "old.json"
    marker.write_text("[]")
    manager.emit_event("fixture.history")
    manager._scheduler_logs.append({"plugin_id": pid})
    jobs = manager._scheduled_jobs
    assert jobs
    jobs[0].update(last_error="old", run_count=1)
    mounted = set(manager._mounted_plugin_ids)
    routes = len(client.app.router.routes)

    def initialize(resource):
        response = client.post("/api/v1/system/initialize", headers=auth_headers, json={
            "resources": [resource], "confirm_text": "INIT", "admin_password": "test-pass-123"})
        assert response.status_code == 200, response.text
        assert response.json()["data"]["recovery_point"]

    initialize("tasks")
    assert marker.exists() and manager.list_recent_events() and manager.list_scheduler_logs()
    assert manager.get_plugin_preferences()["recent"] == [pid]
    initialize("plugins_data")
    prefs = manager.get_plugin_preferences()
    assert prefs["recent"] == [] and prefs["pinned"] == [pid] and prefs["hidden"] == ["workflow-pipelines"]
    assert not marker.exists() and not manager.list_recent_events() and not manager.list_scheduler_logs()
    assert manager._contexts[pid] is not ctx and mounted == manager._mounted_plugin_ids
    assert routes == len(client.app.router.routes)
    assert len(jobs) == len(manager._scheduled_jobs)
    assert all(j["run_count"] == 0 and not j["last_error"] and j["last_run"] > 0 for j in manager._scheduled_jobs)
    assert client.get("/api/v1/plugins/pdf-toolkit/history", headers=auth_headers).status_code == 200


@pytest.mark.parametrize("data,config", [(True, False), (False, True), (True, True)])
def test_plugin_reset_boundaries(client, auth_headers, data, config):
    manager = client.app.state.plugin_manager
    pid = "pdf-toolkit"
    marker = manager._contexts[pid].data_dir / "keep.bin"
    marker.write_bytes(b"private history")
    manager.update_settings(pid, {"max_file_mb": 87})
    manager.update_settings("ocr-clipper", {"vision_api_key": "fixture-value"})
    manager.update_settings("automation-rules", {"poll_interval_minutes": 33})
    manager.set_enabled("image-studio", False)
    manager.set_plugin_order([pid])
    manager.uninstall_plugin("rss-digest", purge_data=False)
    manager.update_plugin_preferences({"pinned": [pid], "record_recent": pid})
    manager.emit_event("fixture.history")
    manager._scheduler_logs.append({"plugin_id": "automation-rules"})
    job = next(j for j in manager._scheduled_jobs if j["plugin_id"] == "automation-rules")
    job.update(last_status="error", last_error="old", run_count=3, last_duration_ms=77)
    previous_fn = job["fn"]
    url = "/api/v1/system/initialize"

    def preview():
        result = client.get(url + "/preview", headers=auth_headers)
        assert result.status_code == 200
        return {r["id"]: r["count"] for r in result.json()["data"]["resources"]}

    before = preview()
    chosen = (["plugins_data"] if data else []) + (["plugins_config"] if config else [])
    payload = {"resources": chosen + chosen, "confirm_text": "INIT", "admin_password": "test-pass-123"}
    denied = client.post(url, headers=auth_headers, json={**payload, "admin_password": "bad"})
    assert denied.status_code == 400
    assert marker.exists() and preview() == before
    result = client.post(url, headers=auth_headers, json=payload)
    assert result.status_code == 200, result.text
    body = result.json()["data"]
    assert body["initialized"] == chosen
    assert body["recovery_point"] and body["integrity"]["is_consistent"]
    assert manager._contexts[pid].config.get("max_file_mb") == (50 if config else 87)
    assert manager._contexts["ocr-clipper"].config.get("vision_api_key") == ("" if config else "fixture-value")
    assert manager.is_enabled("image-studio") == config
    assert ("rss-digest" in manager._mounted_plugin_ids) == config
    assert manager.get_plugin_order()[:1] == ([] if config else [pid])
    prefs = manager.get_plugin_preferences()
    assert prefs["pinned"] == [pid] and prefs["recent"] == ([] if data else [pid])
    if data:
        assert not marker.exists()
    else:
        assert marker.read_bytes() == b"private history"
    assert bool(manager.list_recent_events()) == bool(manager.list_scheduler_logs()) == (not data)
    job, = [j for j in manager._scheduled_jobs if j["plugin_id"] == "automation-rules"]
    assert job["fn"] is not previous_fn and job["interval"] == (15 if config else 33) * 60
    assert job["run_count"] == (0 if data else 3)
    assert job["last_error"] == ("" if data else "old")
    assert job["last_duration_ms"] == (0 if data else 77)
    assert before["plugins_config"] == 6 and before["plugins_data"] > 0
    assert body["removed_counts"] == {key: before[key] for key in chosen}
    after = preview()
    assert after["plugins_config"] == (0 if config else before["plugins_config"])
    if not data:
        assert after["plugins_data"] == before["plugins_data"]
