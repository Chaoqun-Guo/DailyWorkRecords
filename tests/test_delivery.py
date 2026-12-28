"""Synthetic delivery scenarios across recovery, maintenance and plugins."""
import io
import json
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.test_system_init import _reset

pytestmark = pytest.mark.integration
API = "/api/v1/"


def test_rehearsal_roundtrip_and_denial(client, auth_headers, isolated_env):
    archives = API + "backup/system-archives"
    check = API + "system/recovery/initialization-check"
    assert client.get(check).status_code == 401
    assert client.post(archives + "/fake/rehearse").status_code == 401
    client.headers.update(auth_headers)
    assert client.get(check).status_code == 409
    item = client.post(API + "records", json={"content": "test-only"}).json()["data"]
    created = client.post(archives).json()["data"]
    url = archives + "/" + created["filename"] + "/rehearse"
    assert client.put(API + "records/" + item["id"], json={"content": "newer"}).is_success
    report = client.post(url).json()["data"]
    assert report["isolated"] and report["verified"] and report["sha256"] == created["sha256"]
    assert report["restored_counts"]["worklog"] >= 1 and report["restored_counts"]["db"] == 1
    assert str(isolated_env["data"]) not in str(report)
    assert client.get(API + "records/" + item["id"]).json()["data"]["content"].strip() == "newer"
    target = isolated_env["data"] / "backups/system" / created["filename"]
    target.write_bytes(target.read_bytes()[:-2])
    assert client.post(url).status_code == 400


def test_frozen_initialization_rehearses_without_unlock(client, auth_headers, isolated_env, monkeypatch):
    from app.services import system_init_service as init

    client.headers.update(auth_headers)
    assert client.post(API + "records", json={"content": "before"}).is_success

    def fail(*args, **kwargs):
        raise OSError("fixture")

    monkeypatch.setattr(init, "_clear_dir_contents", fail)
    assert _reset(client, {}, "records").status_code == 503
    status = API + "system/recovery/status"
    check = API + "system/recovery/initialization-check"
    frozen = client.get(status).json()["data"]
    assert frozen["lock_info"]["operation"] == "system.initialize" and frozen["lock_info"]["check_available"]
    assert client.get(check).json()["data"]["verified"]
    target = isolated_env["data"] / "backups/system" / frozen["lock_info"]["snapshot_filename"]
    target.write_bytes(target.read_bytes()[:-2])
    assert client.get(check).status_code == 409
    assert client.get(status).json()["data"]["recovery_locked"]
    assert client.post(API + "tasks", json={"title": "still frozen"}).status_code == 503


def test_gate_scopes_are_private_and_nested(client, auth_headers):
    gate = client.app.state.db.maintenance_gate
    with gate.writer_guard("scheduler.backup"):
        with gate.writer_guard("http:PUT:/private/fixture"):
            with ThreadPoolExecutor(1) as pool:
                def capture():
                    with gate.writer_guard("http:PUT:/private/fixture"):
                        return client.get(API + "system/recovery/status", headers=auth_headers).json()["data"]["gate"]
                result = pool.submit(capture).result(timeout=10)
                assert result["active_writers"] == 2
                assert "fixture" not in str(result)
                assert {w["source"] for w in result["writers"]} == {"scheduler.backup", "http"}
                assert all(w["elapsed_ms"] >= 0 for w in result["writers"])
    assert not gate.status()["writers"]


def test_job_single_flight_and_retry(client, auth_headers):
    mgr = client.app.state.plugin_manager
    pid = "pdf-toolkit"
    started, finish = threading.Event(), threading.Event()
    calls = []

    def callback():
        calls.append(1)
        started.set()
        assert finish.wait(10)
        if len(calls) == 1:
            raise RuntimeError("fixture")

    mgr.register_scheduled_job(pid, 30, callback, "fixture")
    job = mgr._scheduled_jobs[-1]
    url = API + "plugins/scheduler/jobs/" + pid + "/run"
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(mgr.run_job_now, pid)
        try:
            assert started.wait(5)
            assert mgr.list_scheduled_jobs()[-1]["running"]
            assert client.post(url, headers=auth_headers).status_code == 409
            assert mgr._execute_job(job, time.monotonic() + 60) is None
            assert calls == [1]
        finally:
            finish.set()
        assert first.result(timeout=5)["status"] == "error"
    assert not mgr.list_scheduled_jobs()[-1]["running"]
    assert "fixture" not in job["last_error"]
    assert client.post(url, headers=auth_headers).json()["data"]["status"] == "ok"
    assert job["run_count"] == 2 and len(calls) == 2



def test_declared_event_lifecycle(client, auth_headers):
    from tests.test_plugin_zip_tx import upload

    mgr = client.app.state.plugin_manager
    pid = "event-probe"

    def install(handler="receive", version="1"):
        archive = io.BytesIO()
        code = """
def register(ctx):
    pass

def receive(ctx, topic, payload):
    return [ctx.manifest["version"], topic, payload["flag"]]
"""
        manifest = {"id": pid, "version": version, "backend": {
            "entry": "entry.py:register", "subscriptions": {"fixture.news": handler}}}
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(pid + "/plugin.json", json.dumps(manifest))
            z.writestr(pid + "/entry.py", code)
        return upload(client, archive.getvalue(), auth_headers)

    def send():
        return [o["result"] for o in mgr.emit_event("fixture.news", {"flag": "test"}, source="fixture")
                if o["plugin_id"] == pid]

    def status():
        return next(i for i in client.get(API + "plugins", headers=auth_headers).json()["data"]["items"]
                    if i["id"] == pid)

    assert install().status_code == 201
    assert send() == [["1", "fixture.news", "test"]]
    assert status()["event_topics"] == ["fixture.news"] and status()["mounted"]
    url = API + "plugins/" + pid
    assert client.post(url + "/disable", headers=auth_headers).is_success
    assert not send() and not status()["enabled"]
    assert client.post(url + "/enable", headers=auth_headers).is_success
    assert install("missing", "2").status_code == 500
    assert install("register", "2").status_code == 500
    assert send() == [["1", "fixture.news", "test"]]
    assert install(version="3").status_code == 201
    assert send() == [["3", "fixture.news", "test"]]
    assert client.delete(url, headers=auth_headers).is_success
    assert not send()


def test_parallel_events_do_not_consume_recursion_depth(client):
    mgr = client.app.state.plugin_manager
    ready = threading.Barrier(4)
    pid = "pdf-toolkit"

    def receive(topic, payload):
        ready.wait(4)
        return payload["index"]

    mgr.subscribe_event(pid, "fixture.parallel", receive)
    with ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(mgr.emit_event, "fixture.parallel", {"index": n}) for n in range(4)]
        assert [[r["result"] for r in f.result(timeout=8) if r["plugin_id"] == pid] for f in futures] == [
            [0], [1], [2], [3]]
    visits = []

    def recurse(topic, payload):
        visits.append(topic)
        mgr.emit_event(topic)

    mgr.subscribe_event(pid, "fixture.recursive", recurse)
    mgr.emit_event("fixture.recursive")
    assert len(visits) == 3


def test_rehearsal_rejects_inconsistent_data_and_cleans_up(client, auth_headers, monkeypatch):
    from app.services import system_backup_service as backups

    client.headers.update(auth_headers)
    item = client.post(API + "records", json={"content": "source"}).json()["data"]
    archives = API + "backup/system-archives"
    name = client.post(archives).json()["data"]["filename"]
    url = archives + "/" + name + "/rehearse"
    original = backups.SystemBackupService.restore_system_backup
    targets = []

    def lose_file(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        target = kwargs["target_worklog_dir"]
        assert target != self.settings.root_path and target.parent.name.startswith("dwr-rehearse-")
        targets.append(target)
        (target / item["file_path"]).unlink()
        return result

    monkeypatch.setattr(backups.SystemBackupService, "restore_system_backup", lose_file)
    assert client.post(url).status_code == 409
    assert len(targets) == 1 and not targets[0].parent.exists()
    assert client.get(API + "records/" + item["id"]).is_success
    with backups._REHEARSAL_LOCK:
        assert client.post(url).status_code == 409
