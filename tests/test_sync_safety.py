"""Isolated sync safety tests for sync/sync.sh and SyncService (Phase 2.1-A)."""

from __future__ import annotations

import fcntl
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import Database
from app.exceptions import AppError
from app.services.sync_service import SyncService

ROOT_DIR = Path(__file__).resolve().parents[1]
SYNC_SH = ROOT_DIR / "sync" / "sync.sh"
FILTER_RULES = ROOT_DIR / "sync" / "filter-rules.txt"


def _make_executable(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _setup_sync_harness(tmp_path: Path) -> dict[str, Any]:
    """Create completely isolated source, logs, stub rclone, flock, and timeout binaries."""
    src_dir = tmp_path / "worklog"
    log_dir = tmp_path / "logs"
    bin_dir = tmp_path / "bin"
    remote_dir = tmp_path / "remote"
    rclone_state = tmp_path / "rclone_behavior.json"
    calls_log = tmp_path / "rclone_calls.log"
    mounts_file = tmp_path / "mounts"

    for d in (src_dir / "records", src_dir / "knowledge", bin_dir, log_dir, remote_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Seed valid mount table entry for src_dir
    mounts_file.write_text(f"/dev/mock {src_dir} ext4 ro 0 0\n", encoding="utf-8")
    rclone_state.write_text(
        json.dumps(
            {
                "remote_files": ["records/r1.md", "knowledge/k1.md"],
                "dry_run_deletes": 0,
                "sync_exit": 0,
                "sync_stdout": "Transferred: 0 / 0\nErrors: 0\n",
                "lsf_exit": 0,
                "dry_exit": 0,
                "sleep_sec": 0,
            }
        ),
        encoding="utf-8",
    )

    # Real POSIX fcntl.flock shim supporting -n and -w <sec> <fd>
    _make_executable(
        bin_dir / "flock",
        f"""#!{sys.executable}
import fcntl, os, sys, time

nonblock = False
wait_sec = 0.0
args = sys.argv[1:]
idx = 0
while idx < len(args):
    a = args[idx]
    if a == "-n":
        nonblock = True
    elif a == "-w":
        idx += 1
        wait_sec = float(args[idx])
    elif a.isdigit():
        fd = int(a)
        break
    idx += 1
else:
    sys.exit(2)

deadline = time.monotonic() + wait_sec
while True:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sys.exit(0)
    except BlockingIOError:
        if nonblock or time.monotonic() >= deadline:
            sys.exit(1)
        time.sleep(0.05)
""",
    )

    # Timeout wrapper preserving exit 124 on expiry
    _make_executable(
        bin_dir / "timeout",
        f"""#!{sys.executable}
import subprocess, sys
sec = float(sys.argv[1])
cmd = sys.argv[2:]
try:
    p = subprocess.run(cmd, timeout=sec)
    sys.exit(p.returncode)
except subprocess.TimeoutExpired:
    sys.exit(124)
""",
    )

    # Configurable rclone stub recording exact invocations
    _make_executable(
        bin_dir / "rclone",
        f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path

state = json.loads(Path(os.environ["MOCK_RCLONE_STATE"]).read_text(encoding="utf-8"))
calls_log = Path(os.environ["MOCK_RCLONE_CALLS"])
with calls_log.open("a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")

sub = sys.argv[1] if len(sys.argv) > 1 else ""
if sub == "obscure":
    print("OBSCURED_SECRET_VALUE")
    sys.exit(0)
if sub == "lsf":
    if calls_log.read_text().count("lsf -R") > 1:
        if state.get("fail_postcheck"):
            sys.exit(1)
        if state.get("shrink_postcheck"):
            state["remote_files"] = state["remote_files"][:-1]
    rc = int(state.get("lsf_exit", 0))
    if rc != 0:
        sys.exit(rc)
    for item in state.get("remote_files", []):
        print(item)
    sys.exit(0)
if sub in ("sync", "copy"):
    is_dry = "--dry-run" in sys.argv
    if is_dry:
        rc = int(state.get("dry_exit", 0))
        if "dry_custom_stdout" in state:
            print(state["dry_custom_stdout"])
            sys.exit(rc)
        dels = int(state.get("dry_run_deletes", 0))
        dir_dels = int(state.get("dry_run_dir_deletes", 0))
        for i in range(dels):
            print(f"2026/12/13 12:00:00 NOTICE: old_{{i}}.md: Skipped delete as --dry-run is set (size 10)")
        for j in range(dir_dels):
            print(f"2026/12/13 12:00:00 NOTICE: old_dir_{{j}}: Skipped remove directory as --dry-run is set")
        if dels > 0 or dir_dels > 0:
            print(f"Deleted:                {{dels}} (files), {{dir_dels}} (dirs), 0 B (freed)")
        else:
            print("Transferred:   \t          0 B / 0 B, -, 0 B/s, ETA -")
            print("Checks:                 2 / 2, 100%, Listed 2")
        sys.exit(rc)
    sleep_s = float(state.get("sleep_sec", 0))
    if sleep_s > 0:
        time.sleep(sleep_s)
    log_path = None
    if "--log-file" in sys.argv:
        log_path = Path(sys.argv[sys.argv.index("--log-file") + 1])
    out = state.get("sync_stdout", "")
    if log_path is not None:
        log_path.write_text(out, encoding="utf-8")
    else:
        print(out, end="")
    sys.exit(int(state.get("sync_exit", 0)))
sys.exit(0)
""",
    )

    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}:{env.get('PATH', '')}",
            "SYNC_ENABLED": "true",
            "WEBDAV_URL": "http://127.0.0.1:18081",
            "WEBDAV_USER": "syncuser",
            "WEBDAV_PASS": "super-secret-webdav-pass",
            "SYNC_SOURCE_DIR": str(src_dir),
            "SYNC_LOG_DIR": str(log_dir),
            "SYNC_FILTER_FILE": str(FILTER_RULES),
            "SYNC_RCLONE_CONF": str(tmp_path / "rclone.conf"),
            "SYNC_MOUNTS_FILE": str(mounts_file),
            "SYNC_REQUIRE_MOUNT": "true",
            "SYNC_RUN_ONCE": "true",
            "SYNC_LOCK_WAIT_SEC": "0",
            "SYNC_MIN_SOURCE_FILES": "1",
            "SYNC_MAX_SHRINK_RATIO": "50",
            "SYNC_MAX_DELETE": "5",
            "SYNC_MAX_DELETE_RATIO": "50",
            "SYNC_TIMEOUT_SEC": "10",
            "MOCK_RCLONE_STATE": str(rclone_state),
            "MOCK_RCLONE_CALLS": str(calls_log),
        }
    )

    return {
        "src_dir": src_dir,
        "log_dir": log_dir,
        "bin_dir": bin_dir,
        "remote_dir": remote_dir,
        "rclone_state": rclone_state,
        "calls_log": calls_log,
        "mounts_file": mounts_file,
        "env": env,
    }


def _run_sync(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/sh", str(SYNC_SH)],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )


def _read_state(log_dir: Path) -> dict[str, Any]:
    return json.loads((log_dir / "sync-state.json").read_text(encoding="utf-8"))


def test_sync_normal_success_and_recovery_after_failure(tmp_path: Path) -> None:
    h = _setup_sync_harness(tmp_path)
    (h["src_dir"] / "records" / "r1.md").write_text("# r1", encoding="utf-8")
    (h["src_dir"] / "knowledge" / "k1.md").write_text("# k1", encoding="utf-8")

    # 1. Normal sync succeeds
    res = _run_sync(h["env"])
    assert res.returncode == 0
    st = _read_state(h["log_dir"])
    assert st["status"] == "success"
    assert st["files_synced"] == 2
    assert st["files_failed"] == 0
    assert st["source_files_before"] == 2
    assert st["remote_files_before"] == 2
    assert st["remote_files_after"] == 2
    assert st["lock_acquired"] is True
    assert st["checks_passed"] is True
    assert "super-secret-webdav-pass" not in st["command_summary"]
    assert json.loads((h["log_dir"] / "sync-baseline.json").read_text())["last_success_file_count"] == 2

    # 8. Rclone non-zero exit fails explicitly
    cfg = json.loads(h["rclone_state"].read_text())
    cfg["sync_exit"] = 1
    h["rclone_state"].write_text(json.dumps(cfg), encoding="utf-8")
    fail_res = _run_sync(h["env"])
    assert fail_res.returncode != 0
    st_fail = _read_state(h["log_dir"])
    assert st_fail["status"] == "failed"
    assert st_fail["error_code"] == "RCLONE_FAILED"
    assert st_fail["exit_code"] == 1

    # 12. Recovery sync completes cleanly after condition cleared
    cfg["sync_exit"] = 0
    h["rclone_state"].write_text(json.dumps(cfg), encoding="utf-8")
    rec_res = _run_sync(h["env"])
    assert rec_res.returncode == 0
    assert _read_state(h["log_dir"])["status"] == "success"


def test_sync_blocks_missing_unmounted_empty_and_shrunk_source(tmp_path: Path) -> None:
    h = _setup_sync_harness(tmp_path)

    # 2. Missing source directory
    env_missing = dict(h["env"], SYNC_SOURCE_DIR=str(tmp_path / "nonexistent_worklog"))
    r2 = _run_sync(env_missing)
    assert r2.returncode == 2
    assert _read_state(h["log_dir"])["error_code"] == "SOURCE_MISSING"
    calls2 = h["calls_log"].read_text(encoding="utf-8") if h["calls_log"].exists() else ""
    assert "sync " not in calls2 and "lsf " not in calls2

    # 3. Unmounted source directory
    h["mounts_file"].write_text("/dev/other /other ext4 rw 0 0\n", encoding="utf-8")
    r3 = _run_sync(h["env"])
    assert r3.returncode == 3
    assert _read_state(h["log_dir"])["error_code"] == "MOUNT_INVALID"
    calls3 = h["calls_log"].read_text(encoding="utf-8") if h["calls_log"].exists() else ""
    assert "sync " not in calls3 and "lsf " not in calls3

    # Restore valid mount; 4. Empty source directory blocked
    h["mounts_file"].write_text(f"/dev/mock {h['src_dir']} ext4 ro 0 0\n", encoding="utf-8")
    r4 = _run_sync(h["env"])
    assert r4.returncode == 5
    assert _read_state(h["log_dir"])["error_code"] == "SOURCE_EMPTY"
    calls4 = h["calls_log"].read_text(encoding="utf-8") if h["calls_log"].exists() else ""
    assert "sync " not in calls4 and "lsf " not in calls4

    # 5. Anomalous file count shrinkage blocked (baseline 10 -> current 2)
    (h["log_dir"] / "sync-baseline.json").write_text(
        json.dumps({"last_success_file_count": 10, "last_success_at": "2026-12-13T12:00:00+08:00"}),
        encoding="utf-8",
    )
    (h["src_dir"] / "records" / "r1.md").write_text("1", encoding="utf-8")
    (h["src_dir"] / "records" / "r2.md").write_text("2", encoding="utf-8")
    r5 = _run_sync(h["env"])
    assert r5.returncode == 6
    assert _read_state(h["log_dir"])["error_code"] == "SOURCE_ANOMALOUS_SHRINK"
    calls5 = h["calls_log"].read_text(encoding="utf-8") if h["calls_log"].exists() else ""
    assert "sync " not in calls5 and "lsf " not in calls5


def test_sync_partial_failure_and_remote_delete_threshold_block(tmp_path: Path) -> None:
    h = _setup_sync_harness(tmp_path)
    (h["src_dir"] / "records" / "r1.md").write_text("# r1", encoding="utf-8")

    # 10. Remote excessive delete risk triggers fail-closed BEFORE real rclone sync
    cfg = json.loads(h["rclone_state"].read_text())
    cfg["remote_files"] = [f"records/f{i}.md" for i in range(10)]
    cfg["dry_run_deletes"] = 7  # > SYNC_MAX_DELETE=5 and > 50%
    h["rclone_state"].write_text(json.dumps(cfg), encoding="utf-8")

    r10 = _run_sync(h["env"])
    assert r10.returncode == 9
    assert _read_state(h["log_dir"])["error_code"] == "REMOTE_DELETE_THRESHOLD_EXCEEDED"
    calls = h["calls_log"].read_text(encoding="utf-8")
    assert "--dry-run" in calls
    # Real sync without --dry-run was never executed
    assert not any(line.startswith("sync ") and "--dry-run" not in line for line in calls.splitlines())

    # 10c. Unparseable dry-run output triggers fail-closed DRY_RUN_UNPARSEABLE (exit 10)
    h["calls_log"].unlink(missing_ok=True)
    cfg["dry_custom_stdout"] = "UNEXPECTED GARBAGE OUTPUT WITH NO STATS OR DELETED SUMMARY"
    h["rclone_state"].write_text(json.dumps(cfg), encoding="utf-8")
    r_unp = _run_sync(h["env"])
    assert r_unp.returncode == 10
    assert _read_state(h["log_dir"])["error_code"] == "DRY_RUN_UNPARSEABLE"
    calls_unp = h["calls_log"].read_text(encoding="utf-8")
    assert not any(line.startswith("sync ") and "--dry-run" not in line for line in calls_unp.splitlines())
    cfg.pop("dry_custom_stdout", None)

    # 10b. Directory deletions exceeding SYNC_MAX_DELETE also blocked
    h["calls_log"].unlink(missing_ok=True)
    cfg["dry_run_deletes"] = 0
    cfg["dry_run_dir_deletes"] = 7
    h["rclone_state"].write_text(json.dumps(cfg), encoding="utf-8")
    r_dir = _run_sync(h["env"])
    assert r_dir.returncode == 9
    assert _read_state(h["log_dir"])["error_code"] == "REMOTE_DELETE_THRESHOLD_EXCEEDED"
    cfg["dry_run_dir_deletes"] = 0

    # 9. Partial failure (exit 0 despite ERROR lines in rclone log) is flagged as failed
    h["calls_log"].unlink(missing_ok=True)
    cfg["dry_run_deletes"] = 0
    cfg["remote_files"] = ["records/r1.md"]
    cfg["sync_exit"] = 0
    cfg["sync_stdout"] = (
        "2026/12/13 12:00:00 ERROR : attachment.pdf: Failed to copy: timeout\n"
        "Transferred: 1 / 2, 50%\nErrors: 1\n"
    )
    h["rclone_state"].write_text(json.dumps(cfg), encoding="utf-8")

    r9 = _run_sync(h["env"])
    assert r9.returncode == 1
    st9 = _read_state(h["log_dir"])
    assert st9["status"] == "failed"
    assert st9["error_code"] == "PARTIAL_FAILURE"
    assert st9["files_failed"] >= 1


def test_sync_concurrency_abnormal_exit_and_stale_lock_recovery(tmp_path: Path) -> None:
    h = _setup_sync_harness(tmp_path)
    (h["src_dir"] / "records" / "r1.md").write_text("# r1", encoding="utf-8")

    # 6. Slow active sync holds flock -> second concurrent sync is rejected with exit 75
    cfg = json.loads(h["rclone_state"].read_text())
    cfg["sleep_sec"] = 2.0
    h["rclone_state"].write_text(json.dumps(cfg), encoding="utf-8")

    p1 = subprocess.Popen(
        ["/bin/sh", str(SYNC_SH)],
        env=h["env"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    # Wait until p1 acquires lock
    for _ in range(40):
        if (h["log_dir"] / "sync.lock.meta").is_file():
            break
        time.sleep(0.05)

    p2 = _run_sync(h["env"])
    assert p2.returncode == 75
    assert "LOCK_CONTENDED" in p2.stdout

    # 7. Abnormally kill entire p1 process group mid-sync (SIGKILL) -> OS releases flock automatically
    os.killpg(p1.pid, signal.SIGKILL)
    p1.wait(timeout=5)
    assert (h["log_dir"] / "sync.lock").exists()  # lock file left behind on disk

    # 11. Stale lock.meta + lock file present on disk, NOT unlocked -> next sync succeeds without rm -f lock!
    (h["log_dir"] / "sync.lock.meta").write_text('{"holder":"dead-pid"}', encoding="utf-8")
    cfg["sleep_sec"] = 0
    h["rclone_state"].write_text(json.dumps(cfg), encoding="utf-8")

    r_after = _run_sync(h["env"])
    assert r_after.returncode == 0
    assert _read_state(h["log_dir"])["status"] == "success"

    # Timeout triggers exit 124 -> SYNC_TIMEOUT marked failed cleanly
    cfg["sleep_sec"] = 2.0
    h["rclone_state"].write_text(json.dumps(cfg), encoding="utf-8")
    r_timeout = _run_sync(dict(h["env"], SYNC_TIMEOUT_SEC="0.3"))
    assert r_timeout.returncode != 0
    st_to = _read_state(h["log_dir"])
    assert st_to["status"] == "failed"
    assert st_to["error_code"] == "SYNC_TIMEOUT"


def test_backend_sync_service_lock_toctou_and_redaction(
    client: TestClient,
    auth_headers: dict[str, str],
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SYNC_ENABLED", "true")
    monkeypatch.setenv("WEBDAV_URL", "http://webdav.local:8081")
    monkeypatch.setenv("WEBDAV_USER", "alice_admin")
    monkeypatch.setenv("WEBDAV_PASS", "TopSecretPass99")
    monkeypatch.setenv("LLM_API_KEY", "sk-secret-llm-key")

    from app.config import reset_settings_cache

    reset_settings_cache()
    settings = Settings(
        _env_file=None,
        WORKLOG_ROOT=str(isolated_env["worklog"]),
        WORKLOG_DATA_DIR=str(isolated_env["data"]),
        SYNC_ENABLED=True,
        WEBDAV_URL="http://webdav.local:8081",
        WEBDAV_USER="alice_admin",
        WEBDAV_PASS="TopSecretPass99",
        LLM_API_KEY="sk-secret-llm-key",
    )
    svc = SyncService(Database(settings.db_path), settings)

    # Redaction masks webdav_user, webdav_pass, and llm_api_key
    (settings.logs_path / "sync.log").parent.mkdir(parents=True, exist_ok=True)
    (settings.logs_path / "sync.log").write_text(
        "user=alice_admin pass=TopSecretPass99 key=sk-secret-llm-key\n",
        encoding="utf-8",
    )
    masked = "\n".join(svc.get_logs(10))
    assert "alice_admin" not in masked
    assert "TopSecretPass99" not in masked
    assert "sk-secret-llm-key" not in masked

    # Holding sync.lock blocks pull_merge, resolve_conflict, and trigger_sync with 409 E-4007
    lock_file = settings.logs_path / "sync.lock"
    with lock_file.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(AppError) as e_pull:
                svc.pull_merge()
            assert e_pull.value.status_code == 409 and e_pull.value.code == "E-4007"

            with pytest.raises(AppError) as e_trig:
                svc.trigger_sync()
            assert e_trig.value.status_code == 409 and e_trig.value.code == "E-4007"
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    # Lock release exception in finally does not crash caller
    with patch("app.services.sync_service.fcntl.flock") as m_flock:
        m_flock.side_effect = [None, OSError("simulated unlock failure")]
        with svc._sync_lock("unlock-test"):
            pass

    # TOCTOU protection in pull_merge: if local file changes during pull, create conflict copy instead of clobbering
    rec_dir = isolated_env["worklog"] / "records" / "2026-12-13"
    rec_dir.mkdir(parents=True, exist_ok=True)
    target = rec_dir / "note1.md"
    target.write_text("base-content", encoding="utf-8")
    base_sha = svc._list_local_files()["records/2026-12-13/note1.md"]["sha256"]
    svc._write_manifest({"files": {"records/2026-12-13/note1.md": {"remote_etag": "e1", "remote_size": 12, "local_sha256": base_sha}}})

    def _fake_get(*_args: Any, **_kwargs: Any) -> httpx.Response:
        # Simulate local file mutated concurrently AFTER initial scan
        target.write_text("concurrent-local-edit", encoding="utf-8")
        return httpx.Response(200, content=b"remote-new-content")

    with patch.object(svc, "_list_remote_files", return_value={"records/2026-12-13/note1.md": {"rel_path": "records/2026-12-13/note1.md", "size": 18, "etag": "e2", "last_modified": ""}}):
        with patch.object(httpx.Client, "get", side_effect=_fake_get):
            res = svc.pull_merge()

    assert res["conflicted"] == 1
    assert target.read_text(encoding="utf-8") == "concurrent-local-edit"
    assert (isolated_env["worklog"] / res["conflict_files"][0]).read_bytes() == b"remote-new-content"


def test_pending_workspace_transaction_blocks_sync(tmp_path):
    harness = _setup_sync_harness(tmp_path)
    pending = harness["log_dir"] / "files-pending.json"
    pending.write_text("{}")
    result = _run_sync(harness["env"])
    assert result.returncode == 75
    assert pending.read_text() == "{}"
    assert not (harness["log_dir"] / "sync-baseline.json").exists()


def test_copy_mode_preserves_mirror_baseline_after_workspace_reset(tmp_path):
    h = _setup_sync_harness(tmp_path)
    mirror = h["log_dir"] / "sync-baseline.json"
    mirror.write_text(json.dumps({"last_success_file_count": 28}), encoding="utf-8")
    original = mirror.read_bytes()
    (h["src_dir"] / "records" / "new.md").write_text("new")
    state = json.loads(h["rclone_state"].read_text())
    state["remote_files"] = [f"records/old-{i}.md" for i in range(28)]
    h["rclone_state"].write_text(json.dumps(state))

    assert _run_sync(h["env"]).returncode == 6
    assert _read_state(h["log_dir"])["error_code"] == "SOURCE_ANOMALOUS_SHRINK"
    copy_env = {**h["env"], "SYNC_MODE": "copy"}
    result = _run_sync(copy_env)
    assert result.returncode == 0, result.stderr
    status = _read_state(h["log_dir"])
    assert status["status"] == "success" and status["remote_files_before"] == 28
    assert " copy " in status["command_summary"]
    calls = h["calls_log"].read_text().splitlines()
    assert not any(c.startswith("sync ") for c in calls)
    copies = [c for c in calls if c.startswith("copy ")]
    assert len(copies) == 2 and "--dry-run" in copies[0] and "--dry-run" not in copies[1]
    assert all("--backup-dir webdav:/.sync/archive" in c and "--update" in c for c in copies)
    assert "--max-delete 0" in copies[1]
    assert json.loads((h["log_dir"] / "sync-copy-baseline.json").read_text())["last_success_file_count"] == 1
    assert _run_sync(h["env"]).returncode == 11
    assert _read_state(h["log_dir"])["error_code"] == "SYNC_MODE_REQUIRED"
    assert _run_sync({**h["env"], "SYNC_MODE": "mirror"}).returncode == 6
    assert mirror.read_bytes() == original


def test_copy_mode_refuses_unsafe_or_unverified_operations(tmp_path):
    h = _setup_sync_harness(tmp_path)
    env = {**h["env"], "SYNC_MODE": "copy"}
    assert _run_sync(env).returncode == 5
    assert _read_state(h["log_dir"])["error_code"] == "SOURCE_EMPTY"
    (h["src_dir"] / "records" / "new.md").write_text("new")
    for mode in ["", "cop", "COPY", "copy --delete-excluded"]:
        assert _run_sync({**env, "SYNC_MODE": mode}).returncode != 0
        assert _read_state(h["log_dir"])["error_code"] == "SYNC_MODE_INVALID"
    assert not (h["log_dir"] / "sync-copy-baseline.json").exists()
    state = json.loads(h["rclone_state"].read_text())
    state["dry_run_deletes"] = 1
    h["rclone_state"].write_text(json.dumps(state))
    assert _run_sync(env).returncode == 9
    assert _read_state(h["log_dir"])["error_code"] == "REMOTE_DELETE_THRESHOLD_EXCEEDED"
    assert not (h["log_dir"] / "sync-copy-baseline.json").exists()
    calls = h["calls_log"].read_text().splitlines()
    assert not any(c.startswith("sync ") or c.startswith("copy ") and "--dry-run" not in c for c in calls)
    baseline = h["log_dir"] / "sync-copy-baseline.json"
    baseline.write_text('{"last_success_file_count": 10}')
    assert _run_sync(env).returncode == 6
    assert _read_state(h["log_dir"])["error_code"] == "SOURCE_ANOMALOUS_SHRINK"


@pytest.mark.parametrize("error,after", [("fail_postcheck", -1), ("shrink_postcheck", 1)])
def test_copy_postcheck_failure_keeps_baseline(tmp_path, error, after):
    h = _setup_sync_harness(tmp_path)
    (h["src_dir"] / "records" / "new.md").write_text("new")
    h["rclone_state"].write_text(json.dumps({error: True, "remote_files": ["one", "two"]}))
    assert _run_sync({**h["env"], "SYNC_MODE": "copy"}).returncode == 12
    state = _read_state(h["log_dir"])
    assert state["status"] == "failed" and state["error_code"] == "REMOTE_VERIFY_FAILED"
    assert state["remote_files_after"] == after
    assert not (h["log_dir"] / "sync-copy-baseline.json").exists()


def test_sync_message_after_workspace_reset(tmp_path, client, auth_headers, isolated_env):
    h = _setup_sync_harness(tmp_path / "script")
    (h["src_dir"] / "records" / "new.md").write_text("new")
    (h["log_dir"] / "sync-baseline.json").write_text('{"last_success_file_count": 28}')
    labels = []
    for mode, code in [("mirror", 6), ("copy", 0)]:
        assert _run_sync({**h["env"], "SYNC_MODE": mode}).returncode == code
        state = _read_state(h["log_dir"])
        (isolated_env["data"] / "logs" / "sync-state.json").write_text(json.dumps(state))
        result = client.get("/api/v1/sync/status", headers=auth_headers).json()["data"]
        assert result["status"] == state["status"] and result["error_code"] == state["error_code"]
        labels.append({**result, "sync_enabled": True})
    js = """
        import {syncStatusLabel} from './frontend/js/utils.js';
        import assert from 'node:assert/strict';
        const [blocked, ok] = JSON.parse(process.argv[1]);
        assert.equal(syncStatusLabel(blocked), '已暂停（文件骤减）');
        assert.equal(syncStatusLabel(ok), '同步成功');
        assert.equal(syncStatusLabel({...blocked, sync_enabled:false}), '本地模式');
        assert.equal(syncStatusLabel({...blocked, error_code:'RCLONE_FAILED'}), '同步失败');
    """
    subprocess.run(["node", "--input-type=module", "-e", js, json.dumps(labels)], cwd=ROOT_DIR, check=True)
