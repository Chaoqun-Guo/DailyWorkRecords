"""Run via quality.py webdav. Only synthetic requests cross the container's stdin."""
import base64
import hashlib
import io
import os
import runpy
import secrets
import subprocess
import sys
from http.client import HTTPResponse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx


# No published port, bind mount, shared network, or application credentials.
# One line per HTTP exchange, using the cached image's own loopback interface.
SERVER = r"""
set -eu
export HOME=/tmp
mkdir /tmp/dav
rclone version | head -1
rclone serve webdav /tmp/dav --config /dev/null --addr 127.0.0.1:19981 >/tmp/server.log 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
sleep 1
kill -0 "$pid"
while read -r -t 20 frame; do
    printf '%s' "$frame" | base64 -d | nc -w 3 127.0.0.1 19981 | base64 | tr -d '\n'
    echo
done
"""


def exchange(process, request):
    headers = request.headers.copy()
    headers["Connection"] = "close"
    headers["Accept-Encoding"] = "identity"
    wire = [request.method.encode() + b" " + request.url.raw_path + b" HTTP/1.1"]
    wire.extend(name + b": " + value for name, value in headers.raw)
    raw = b"\r\n".join(wire) + b"\r\n\r\n" + request.content
    process.stdin.write(base64.b64encode(raw) + b"\n")
    process.stdin.flush()
    payload = base64.b64decode(process.stdout.readline().strip(), validate=True)
    response = HTTPResponse(SimpleNamespace(makefile=lambda *args: io.BytesIO(payload)))
    response.begin()
    return httpx.Response(response.status, headers=response.getheaders(), content=response.read())


def verify(wd):
    probe = runpy.run_path("tests/test_system_e2e_live.py")["_locked_probe"]
    path = "/probe.md"
    wd.put("/other.md", content=b"preserve").raise_for_status()
    try:
        with probe(wd, "/other.md", b"replacement"):
            raise AssertionError("Existing object accepted")
    except AssertionError as exc:
        if "already exists" not in str(exc):
            raise
    with probe(wd, path, b"test probe"):
        assert wd.put(path, content=b"change").status_code == 423
        assert wd.delete(path).status_code == 423
        assert wd.delete(path, headers={"If": "(<urn:uuid:wrong>)"}).status_code == 412
        assert wd.get(path).content == b"test probe"
    assert wd.get(path).status_code == 404
    assert wd.get("/other.md").content == b"preserve"
    # Reuse the path after the probe's finally block to check actual release.
    with probe(wd, path, b"next probe"):
        assert wd.get(path).content == b"next probe"
    assert wd.get(path).status_code == 404


def verify_pull(wd, transport):
    """Use the real services and a fresh temporary database. Replace only HTTP transport."""
    root = Path.cwd()
    if not root.name.startswith("dwr-qa-") or (root / ".git").exists():
        raise SystemExit("Expected an isolated quality workspace")
    sys.path.insert(0, str(root / "backend"))
    from app.config import Settings
    from app.database import Database
    from app.services.record_service import RecordService
    from app.services.search_service import SearchService
    from app.services.sync_service import SyncService

    settings = Settings(_env_file=None, SYNC_ENABLED=True, WEBDAV_URL=str(wd.base_url.join("/fixture/")),
                        WORKLOG_BACKUP_KEY_FILE=str(root / "secrets/isolated.key"),
                        WORKLOG_ROOT=str(root / "mock-worklog"), WORKLOG_DATA_DIR=str(root / "mock-data"),
                        WORKLOG_PLUGINS_DIR=str(root / "plugins"))
    assert settings.root_path == root / "mock-worklog" and not any(settings.root_path.iterdir())
    assert settings.db_path == root / "mock-data/worklog.db" and not settings.db_path.exists()
    assert not settings.webdav_user and not settings.webdav_pass
    db = Database(settings.db_path)
    db.init_schema()
    sync = SyncService(db, settings)
    rid = "bef50a5b-c660-4eee-a9f4-a943ec107018"
    relative = f"records/2026-12-15/{rid}.md"
    body = (f"---\nid: {rid}\ntype: note\ntitle: Test\nrecord_date: '2026-12-15'\n"
            "status: active\nsource: manual\ncreated_at: '2026-12-15T09:00:00+08:00'\n"
            "updated_at: '2026-12-15T09:00:00+08:00'\n---\n\n隔离测试 DavFixtureWord\n").encode()
    for directory in ("/fixture", "/fixture/records", "/fixture/records/2026-12-15"):
        wd.request("MKCOL", directory).raise_for_status()
    probe = runpy.run_path("tests/test_system_e2e_live.py")["_locked_probe"]
    client = httpx.Client
    with patch("app.services.sync_service.httpx.Client",
               lambda **kw: client(transport=transport, trust_env=False, **kw)):
        assert not sync.remote_preview()["remote_only"]
        with probe(wd, "/fixture/" + relative, body):
            assert [x["rel_path"] for x in sync.remote_preview()["remote_only"]] == [relative]
            result = sync.pull_merge()
            assert result["pulled"] == 1 and result["rebuilt"] and not result["conflicted"]
            assert (settings.root_path / relative).read_bytes() == body
            assert not any(sync.remote_preview()["summary"].values())
            assert sync.pull_merge()["unchanged"] == 1
    assert wd.get("/fixture/" + relative).status_code == 404
    with db.read_conn() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert "DavFixtureWord" in RecordService(db, settings).get_record(rid)["content"]
    assert SearchService(db).search("DavFixtureWord")[1] == 1
    print("WebDAV preview, merge, repeat, Markdown bytes, SQLite and FTS OK")
    verify_local_recovery(wd, settings, db, rid, relative, body)


def verify_local_recovery(wd, settings, db, rid, relative, body):
    """Exercise transport and restore locally. Never accept a configurable destination."""
    from app.config import Settings
    from app.database import Database
    from app.exceptions import AppError
    from app.services.record_service import RecordService
    from app.services.search_service import SearchService
    from app.services.system_backup_service import SystemBackupService, database_fingerprint

    root = Path.cwd()
    assert settings.worklog_env == "test" and settings.data_path == root / "mock-data"
    assert settings.root_path == root / "mock-worklog" and settings.plugins_path == root / "plugins"
    assert settings.backup_key_file_path == root / "secrets/isolated.key"
    assert str(wd.base_url).rstrip("/") == "http://127.0.0.1:19981"
    with settings.backup_key_file_path.open("xb") as key:
        os.fchmod(key.fileno(), 0o600)
        key.write(secrets.token_hex(32).encode())
    plugin = Path("plugins/fixture/state.bin")
    marker = secrets.token_bytes(128)
    (settings.data_path / plugin).parent.mkdir(parents=True)
    (settings.data_path / plugin).write_bytes(marker)
    service = SystemBackupService(db, settings)
    with db.read_conn() as conn:
        expected = database_fingerprint(conn)
    archive = service.create_system_backup()
    encrypted = Path(archive["path"]).read_bytes()
    assert marker not in encrypted and body not in encrypted
    probe = runpy.run_path("tests/test_system_e2e_live.py")["_locked_probe"]
    path = "/local-drill.dwrbackup"
    with probe(wd, path, encrypted):
        downloaded = wd.get(path).raise_for_status().content
        assert hashlib.sha256(downloaded).hexdigest() == archive["sha256"]
    assert wd.get(path).status_code == 404 and wd.get("/other.md").content == b"preserve"

    # Restore from the returned bytes only. The sibling workspace starts empty.
    destination = root / "recovery"
    destination.mkdir(mode=0o700)
    targets = dict(target_worklog_dir=destination / "worklog", target_data_dir=destination / "data")
    damaged = downloaded[:-1] + bytes([downloaded[-1] ^ 1])
    try:
        service.restore_system_backup(damaged, None, **targets)
    except AppError as exc:
        assert exc.code == "E-4005"
    else:
        raise AssertionError("Damaged archive accepted")
    assert not any(destination.rglob("*"))
    report = service.inspect_system_backup(downloaded)
    assert report["valid"] and report["logical_sha256"] == expected
    restored = service.restore_system_backup(downloaded, None, **targets)
    assert restored["restore_status"] == "verified_full_data_external_env_required"
    recovered = Settings(_env_file=None, WORKLOG_ROOT=str(destination / "worklog"),
                         WORKLOG_DATA_DIR=str(destination / "data"), WORKLOG_PLUGINS_DIR=str(root / "plugins"))
    assert recovered.root_path == destination / "worklog" and recovered.data_path == destination / "data"
    restored_db = Database(recovered.db_path)
    with restored_db.read_conn() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert database_fingerprint(conn) == expected
    assert (recovered.root_path / relative).read_bytes() == body
    assert (recovered.data_path / plugin).read_bytes() == marker
    assert "DavFixtureWord" in RecordService(restored_db, recovered).get_record(rid)["content"]
    assert SearchService(restored_db).search("DavFixtureWord")[1] == 1
    print("Local encrypted WebDAV round trip, corruption rejection, isolated DB, files and FTS OK. Offsite NOT_RUN")


def main(host):
    if not host.startswith("unix://") or os.getenv("WORKLOG_ENV") != "test" or not __debug__:
        raise SystemExit("Run quality.py webdav with local Docker and assertions enabled")
    docker = ["docker", "--host", host]
    image = subprocess.check_output([*docker, "image", "inspect", "rclone/rclone@sha256:7cbeec24a44f206067597c0368be4de90ae19a64d5113c7d1938bd737a81e466",
                                     "--format", "{{.Id}}"], text=True).strip()
    command = [*docker, "run", "--pull=never", "--rm", "-i", "--network=none", "--read-only",
               "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
               "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=16m", "--entrypoint=/bin/sh", image, "-c", SERVER]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        version = process.stdout.readline().decode().strip()
        if not version.startswith("rclone v"):
            raise SystemExit("No rclone version from isolated container")
        print(version, image)
        transport = httpx.MockTransport(lambda req: exchange(process, req))
        with httpx.Client(transport=transport, trust_env=False, base_url="http://127.0.0.1:19981") as wd:
            verify(wd)
            verify_pull(wd, transport)
    if process.returncode:
        raise SystemExit(f"Container exited with {process.returncode}")
    print("WebDAV lock, competing writes, collision, cleanup and reuse OK")


if __name__ == "__main__":
    main(sys.argv[1])
