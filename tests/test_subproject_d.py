from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import reset_settings_cache


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _propfind_xml(entries: list[dict[str, Any]]) -> str:
    items = []
    for e in entries:
        is_dir = e.get("is_dir", False)
        res_type = "<D:collection/>" if is_dir else ""
        size_xml = f"<D:getcontentlength>{e['size']}</D:getcontentlength>" if "size" in e else ""
        etag_xml = f"<D:getetag>{e['etag']}</D:getetag>" if "etag" in e else ""
        lm_xml = f"<D:getlastmodified>{e['last_modified']}</D:getlastmodified>" if "last_modified" in e else ""
        items.append(
            f"""
            <D:response>
              <D:href>{e['href']}</D:href>
              <D:propstat>
                <D:prop>
                  <D:resourcetype>{res_type}</D:resourcetype>
                  {size_xml}
                  {etag_xml}
                  {lm_xml}
                </D:prop>
                <D:status>HTTP/1.1 200 OK</D:status>
              </D:propstat>
            </D:response>
            """
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<D:multistatus xmlns:D="DAV:">'
        + "".join(items)
        + "</D:multistatus>"
    )


class _FakeWebDAVTransport(httpx.BaseTransport):
    def __init__(
        self,
        propfind_map: dict[str, str],
        files_map: dict[str, bytes],
        raise_on_url: str | None = None,
        status_override: dict[str, int] | None = None,
    ) -> None:
        self.propfind_map = propfind_map
        self.files_map = files_map
        self.raise_on_url = raise_on_url
        self.status_override = status_override or {}
        self.requests: list[tuple[str, str, dict[str, str]]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append((request.method, path, dict(request.headers)))

        if self.raise_on_url and self.raise_on_url in str(request.url):
            raise httpx.ConnectError("connection failed pass=super-secret-dav-pass", request=request)

        if path in self.status_override:
            return httpx.Response(self.status_override[path], text="error", request=request)

        if request.method == "PROPFIND":
            xml_body = self.propfind_map.get(path)
            if xml_body is None and not path.endswith("/"):
                xml_body = self.propfind_map.get(path + "/")
            if xml_body is None:
                return httpx.Response(404, text="Not Found", request=request)
            return httpx.Response(
                207,
                content=xml_body.encode("utf-8"),
                headers={"Content-Type": "application/xml; charset=utf-8"},
                request=request,
            )

        if request.method == "GET":
            data = self.files_map.get(path)
            if data is None:
                return httpx.Response(404, text="Not Found", request=request)
            return httpx.Response(200, content=data, request=request)

        return httpx.Response(405, text="Method Not Allowed", request=request)


@pytest.fixture()
def webdav_env(isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SYNC_ENABLED", "true")
    monkeypatch.setenv("WEBDAV_URL", "https://dav.example.com/dav/worklog")
    monkeypatch.setenv("WEBDAV_USER", "davuser")
    monkeypatch.setenv("WEBDAV_PASS", "super-secret-dav-pass")
    reset_settings_cache()
    from app.main import create_app

    app = create_app()
    with TestClient(app) as tc:
        resp = tc.post("/api/v1/auth/login", json={"password": "test-pass-123"})
        assert resp.status_code == 200
        token = resp.json()["data"]["access_token"]
        yield tc, {"Authorization": f"Bearer {token}"}, isolated_env


_REAL_HTTPX_CLIENT = httpx.Client


def _patch_httpx_client(monkeypatch: pytest.MonkeyPatch, transport: httpx.BaseTransport) -> None:
    def _factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = transport
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _factory)


def test_webdav_disabled_returns_400(client: TestClient, auth_headers: dict[str, str]):
    r1 = client.get("/api/v1/sync/remote-preview", headers=auth_headers)
    assert r1.status_code == 400
    assert r1.json()["code"] == "E-3001"

    r2 = client.post("/api/v1/sync/pull-merge", headers=auth_headers, json={"confirm_text": "PULL"})
    assert r2.status_code == 400
    assert r2.json()["code"] == "E-3001"


def test_remote_preview_and_pull_merge_full_lifecycle(
    webdav_env, monkeypatch: pytest.MonkeyPatch
):
    tc, headers, env = webdav_env
    worklog = env["worklog"]
    logs_dir = env["data"] / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    rec_dir = worklog / "records" / "2026-11-30"
    rec_dir.mkdir(parents=True, exist_ok=True)

    # Local files setup
    same_bytes = b"---\nid: rec-same\ntitle: Same Note\ntype: note\ndate: 2026-11-30\ncreated_at: 2026-11-30T10:00:00+08:00\nupdated_at: 2026-11-30T10:00:00+08:00\n---\n\nSame body\n"
    (rec_dir / "same.md").write_bytes(same_bytes)

    old_upd_bytes = b"---\nid: rec-upd\ntitle: Old Title\ntype: note\ndate: 2026-11-30\ncreated_at: 2026-11-30T10:00:00+08:00\nupdated_at: 2026-11-30T10:00:00+08:00\n---\n\nOld body\n"
    new_upd_bytes = b"---\nid: rec-upd\ntitle: Updated Remote Title\ntype: note\ndate: 2026-11-30\ncreated_at: 2026-11-30T10:00:00+08:00\nupdated_at: 2026-11-30T11:00:00+08:00\n---\n\nUpdated remote body\n"
    (rec_dir / "remote-upd.md").write_bytes(old_upd_bytes)

    base_dual_bytes = b"line 1\nline 2\n"
    local_dual_bytes = b"line 1\nlocal edit\n"
    remote_dual_bytes = b"line 1\nremote edit\n"
    (rec_dir / "dual-edit.md").write_bytes(local_dual_bytes)

    local_only_bytes = b"local only content\n"
    (rec_dir / "local-only.md").write_bytes(local_only_bytes)

    remote_new_bytes = (
        "---\nid: rec-remote-new\ntitle: 远端新增记录\ntype: note\ndate: 2026-11-30\n"
        "created_at: 2026-11-30T12:00:00+08:00\nupdated_at: 2026-11-30T12:00:00+08:00\n---\n\n"
        "这是从 WebDAV 拉取并建立索引的内容\n"
    ).encode("utf-8")

    # Seed manifest baseline
    manifest = {
        "files": {
            "records/2026-11-30/same.md": {
                "remote_etag": '"etag-same-1"',
                "remote_size": len(same_bytes),
                "local_sha256": _sha256(same_bytes),
            },
            "records/2026-11-30/remote-upd.md": {
                "remote_etag": '"etag-upd-1"',
                "remote_size": len(old_upd_bytes),
                "local_sha256": _sha256(old_upd_bytes),
            },
            "records/2026-11-30/dual-edit.md": {
                "remote_etag": '"etag-dual-1"',
                "remote_size": len(base_dual_bytes),
                "local_sha256": _sha256(base_dual_bytes),
            },
        },
        "updated_at": "2026-11-30T10:00:00+08:00",
    }
    (logs_dir / "sync-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    propfind_map = {
        "/dav/worklog/": _propfind_xml(
            [
                {"href": "/dav/worklog/", "is_dir": True},
                {"href": "/dav/worklog/records/", "is_dir": True},
                {"href": "/dav/worklog/.sync/", "is_dir": True},
                {"href": "/dav/worklog/.DS_Store", "size": 6148, "etag": '"ds"'},
                {"href": "/dav/worklog/../../etc/passwd", "size": 100, "etag": '"bad"'},
                {"href": "/etc/passwd", "size": 100, "etag": '"bad2"'},
            ]
        ),
        "/dav/worklog/records/": _propfind_xml(
            [
                {"href": "/dav/worklog/records/", "is_dir": True},
                {"href": "/dav/worklog/records/2026-11-30/", "is_dir": True},
            ]
        ),
        "/dav/worklog/records/2026-11-30/": _propfind_xml(
            [
                {"href": "/dav/worklog/records/2026-11-30/", "is_dir": True},
                {
                    "href": "/dav/worklog/records/2026-11-30/same.md",
                    "size": len(same_bytes),
                    "etag": '"etag-same-1"',
                    "last_modified": "Mon, 30 Nov 2026 02:00:00 GMT",
                },
                {
                    "href": "/dav/worklog/records/2026-11-30/remote-upd.md",
                    "size": len(new_upd_bytes),
                    "etag": '"etag-upd-2"',
                    "last_modified": "Mon, 30 Nov 2026 03:00:00 GMT",
                },
                {
                    "href": "/dav/worklog/records/2026-11-30/dual-edit.md",
                    "size": len(remote_dual_bytes),
                    "etag": '"etag-dual-2"',
                    "last_modified": "Mon, 30 Nov 2026 03:05:00 GMT",
                },
                {
                    "href": "/dav/worklog/records/2026-11-30/remote%20new.md",
                    "size": len(remote_new_bytes),
                    "etag": '"etag-new-1"',
                    "last_modified": "Mon, 30 Nov 2026 04:00:00 GMT",
                },
                {
                    "href": "/dav/worklog/records/2026-11-30/.note.md.tmp.123.abcd",
                    "size": 10,
                    "etag": '"tmp1"',
                },
                {
                    "href": "/dav/worklog/records/2026-11-30/scratch.tmp",
                    "size": 10,
                    "etag": '"tmp2"',
                },
                {
                    "href": "/dav/worklog/records/2026-11-30/same.conflict-20261130101010.md",
                    "size": 10,
                    "etag": '"c1"',
                },
            ]
        ),
    }
    files_map = {
        "/dav/worklog/records/2026-11-30/same.md": same_bytes,
        "/dav/worklog/records/2026-11-30/remote-upd.md": new_upd_bytes,
        "/dav/worklog/records/2026-11-30/dual-edit.md": remote_dual_bytes,
        "/dav/worklog/records/2026-11-30/remote new.md": remote_new_bytes,
    }
    transport = _FakeWebDAVTransport(propfind_map, files_map)
    _patch_httpx_client(monkeypatch, transport)

    # 1. Remote Preview (read-only)
    prev_resp = tc.get("/api/v1/sync/remote-preview", headers=headers)
    assert prev_resp.status_code == 200
    prev = prev_resp.json()["data"]
    assert prev["summary"] == {
        "remote_only": 1,
        "remote_newer": 1,
        "local_only": 1,
        "conflicts_potential": 1,
    }
    assert [x["rel_path"] for x in prev["remote_only"]] == ["records/2026-11-30/remote new.md"]
    assert [x["rel_path"] for x in prev["remote_newer"]] == ["records/2026-11-30/remote-upd.md"]
    assert [x["rel_path"] for x in prev["local_only"]] == ["records/2026-11-30/local-only.md"]
    assert [x["rel_path"] for x in prev["conflicts_potential"]] == ["records/2026-11-30/dual-edit.md"]
    assert not (rec_dir / "remote new.md").exists()
    assert not any(m == "GET" for m, _, _ in transport.requests)

    # 2. Pull-Merge
    pull_resp = tc.post("/api/v1/sync/pull-merge", headers=headers, json={"confirm_text": "PULL"})
    assert pull_resp.status_code == 200
    pull = pull_resp.json()["data"]
    assert pull["pulled"] == 1
    assert pull["updated"] == 1
    assert pull["conflicted"] == 1
    assert pull["unchanged"] == 1
    assert pull["rebuilt"] is True
    assert len(pull["conflict_files"]) == 1
    conflict_rel = pull["conflict_files"][0]
    assert conflict_rel.startswith("records/2026-11-30/dual-edit.conflict-")
    assert conflict_rel.endswith(".md")

    # Verify files on disk
    assert (rec_dir / "remote new.md").read_bytes() == remote_new_bytes
    assert (rec_dir / "remote-upd.md").read_bytes() == new_upd_bytes
    assert (rec_dir / "dual-edit.md").read_bytes() == local_dual_bytes
    assert (worklog / conflict_rel).read_bytes() == remote_dual_bytes
    assert (rec_dir / "local-only.md").read_bytes() == local_only_bytes

    # Verify SQLite index was rebuilt for pulled remote-new record
    search_resp = tc.get("/api/v1/search?q=远端新增记录", headers=headers)
    assert search_resp.status_code == 200
    items = search_resp.json()["data"]["items"]
    assert any("远端新增记录" in (i.get("title") or "") for i in items)

    # Verify manifest baseline preserved local_sha256 for conflicted file
    saved_manifest = json.loads((logs_dir / "sync-manifest.json").read_text(encoding="utf-8"))
    assert saved_manifest["files"]["records/2026-11-30/dual-edit.md"]["local_sha256"] == _sha256(base_dual_bytes)
    assert saved_manifest["files"]["records/2026-11-30/remote new.md"]["local_sha256"] == _sha256(remote_new_bytes)


def test_pull_merge_mid_batch_failure_preserves_original_workspace_and_retry(
    webdav_env, monkeypatch: pytest.MonkeyPatch
):
    from app.config import get_settings
    from app.database import Database
    from app.exceptions import AppError
    from app.services.sync_service import SyncService

    tc, headers, env = webdav_env
    logs_dir = env["data"] / "logs"

    first_bytes = (
        "---\nid: rec-mid-1\ntitle: 中途失败首条记录\ntype: note\ndate: 2026-11-30\n"
        "created_at: 2026-11-30T10:00:00+08:00\nupdated_at: 2026-11-30T10:00:00+08:00\n---\n\n"
        "MidBatchFirst500\n"
    ).encode("utf-8")
    second_bytes = (
        "---\nid: rec-mid-2\ntitle: 中途失败次条记录\ntype: note\ndate: 2026-11-30\n"
        "created_at: 2026-11-30T10:05:00+08:00\nupdated_at: 2026-11-30T10:05:00+08:00\n---\n\n"
        "MidBatchSecondNetErr\n"
    ).encode("utf-8")

    # Case 1: 2 remote files; 1st succeeds, 2nd returns HTTP 500 during GET
    propfind_500 = {
        "/dav/worklog/": _propfind_xml(
            [
                {"href": "/dav/worklog/", "is_dir": True},
                {"href": "/dav/worklog/records/", "is_dir": True},
            ]
        ),
        "/dav/worklog/records/": _propfind_xml(
            [
                {"href": "/dav/worklog/records/", "is_dir": True},
                {"href": "/dav/worklog/records/2026-11-30/", "is_dir": True},
            ]
        ),
        "/dav/worklog/records/2026-11-30/": _propfind_xml(
            [
                {"href": "/dav/worklog/records/2026-11-30/", "is_dir": True},
                {
                    "href": "/dav/worklog/records/2026-11-30/a-first.md",
                    "size": len(first_bytes),
                    "etag": '"etag-mid-1"',
                },
                {
                    "href": "/dav/worklog/records/2026-11-30/b-second.md",
                    "size": len(second_bytes),
                    "etag": '"etag-mid-2"',
                },
            ]
        ),
    }
    transport_500 = _FakeWebDAVTransport(
        propfind_500,
        {"/dav/worklog/records/2026-11-30/a-first.md": first_bytes},
        status_override={"/dav/worklog/records/2026-11-30/b-second.md": 500},
    )
    _patch_httpx_client(monkeypatch, transport_500)

    settings = get_settings()
    svc = SyncService(Database(settings.db_path), settings)
    with pytest.raises(AppError) as exc_info:
        svc.pull_merge()
    assert exc_info.value.code == "E-5002"

    def assert_unchanged():
        assert not (logs_dir / "sync-manifest.json").exists()
        assert not list((env["worklog"] / "records").rglob("*.md"))
        for endpoint in ("records", "search?q=MidBatchFirst500", "search?q=MidBatchSecondNetErr"):
            response = tc.get("/api/v1/" + endpoint, headers=headers)
            assert response.status_code == 200
            assert response.json()["data"]["items"] == []

    assert_unchanged()

    # Case 2: 2nd file raises network error during GET via HTTP API
    propfind_net = {
        "/dav/worklog/": propfind_500["/dav/worklog/"],
        "/dav/worklog/records/": propfind_500["/dav/worklog/records/"],
        "/dav/worklog/records/2026-11-30/": _propfind_xml(
            [
                {"href": "/dav/worklog/records/2026-11-30/", "is_dir": True},
                {
                    "href": "/dav/worklog/records/2026-11-30/a-first.md",
                    "size": len(first_bytes),
                    "etag": '"etag-mid-1"',
                },
                {
                    "href": "/dav/worklog/records/2026-11-30/b-second.md",
                    "size": len(second_bytes),
                    "etag": '"etag-mid-2"',
                },
                {
                    "href": "/dav/worklog/records/2026-11-30/c-third.md",
                    "size": 12,
                    "etag": '"etag-mid-3"',
                },
            ]
        ),
    }
    transport_net = _FakeWebDAVTransport(
        propfind_net,
        {
            "/dav/worklog/records/2026-11-30/a-first.md": first_bytes,
            "/dav/worklog/records/2026-11-30/b-second.md": second_bytes,
        },
        raise_on_url="c-third.md",
    )
    _patch_httpx_client(monkeypatch, transport_net)

    resp = tc.post("/api/v1/sync/pull-merge", headers=headers, json={"confirm_text": "PULL"})
    assert resp.status_code == 502
    assert resp.json()["code"] == "E-5002"

    assert_unchanged()
    _patch_httpx_client(monkeypatch, _FakeWebDAVTransport(propfind_500, {
        "/dav/worklog/records/2026-11-30/a-first.md": first_bytes,
        "/dav/worklog/records/2026-11-30/b-second.md": second_bytes,
    }))
    assert svc.pull_merge()["pulled"] == 2
    assert svc.pull_merge()["unchanged"] == 2
    assert len(json.loads((logs_dir / "sync-manifest.json").read_text())["files"]) == 2
    for query, rid in (("MidBatchFirst500", "rec-mid-1"), ("MidBatchSecondNetErr", "rec-mid-2")):
        sr = tc.get("/api/v1/search?q=" + query, headers=headers)
        assert sr.status_code == 200 and any(i["id"] == rid for i in sr.json()["data"]["items"])


def test_webdav_loop_protection_and_error_redaction(
    webdav_env, monkeypatch: pytest.MonkeyPatch
):
    tc, headers, _env = webdav_env

    # Cyclic PROPFIND must terminate
    cyclic_propfind = {
        "/dav/worklog/": _propfind_xml(
            [
                {"href": "/dav/worklog/", "is_dir": True},
                {"href": "/dav/worklog/sub/", "is_dir": True},
            ]
        ),
        "/dav/worklog/sub/": _propfind_xml(
            [
                {"href": "/dav/worklog/sub/", "is_dir": True},
                {"href": "/dav/worklog/", "is_dir": True},
                {"href": "/dav/worklog/sub/", "is_dir": True},
            ]
        ),
    }
    transport = _FakeWebDAVTransport(cyclic_propfind, {})
    _patch_httpx_client(monkeypatch, transport)
    r = tc.get("/api/v1/sync/remote-preview", headers=headers)
    assert r.status_code == 200
    assert r.json()["data"]["summary"]["remote_only"] == 0

    # Password redaction on error
    err_transport = _FakeWebDAVTransport({}, {}, raise_on_url="dav.example.com")
    _patch_httpx_client(monkeypatch, err_transport)
    err_resp = tc.get("/api/v1/sync/remote-preview", headers=headers)
    assert err_resp.status_code == 502
    assert err_resp.json()["code"] == "E-5002"
    assert "super-secret-dav-pass" not in json.dumps(err_resp.json(), ensure_ascii=False)


def test_webdav_tolerates_trailing_text_after_multistatus(
    webdav_env, monkeypatch: pytest.MonkeyPatch
):
    tc, headers, _env = webdav_env
    raw_xml = _propfind_xml(
        [
            {"href": "/dav/worklog/", "is_dir": True},
            {"href": "/dav/worklog/inbox/quirk.md", "size": 12, "etag": '"q1"'},
        ]
    ) + "Internal Server Error"
    transport = _FakeWebDAVTransport({"/dav/worklog/": raw_xml}, {})
    _patch_httpx_client(monkeypatch, transport)
    r = tc.get("/api/v1/sync/remote-preview", headers=headers)
    assert r.status_code == 200
    assert [i["rel_path"] for i in r.json()["data"]["remote_only"]] == ["inbox/quirk.md"]


def test_conflict_diff_opcodes_binary_and_404(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    worklog = isolated_env["worklog"]
    rec_dir = worklog / "records" / "2026-11-30"
    rec_dir.mkdir(parents=True, exist_ok=True)

    # Missing -> 404 E-2001
    r404 = client.get(
        "/api/v1/sync/conflicts/diff?conflict_path=records/2026-11-30/missing.conflict-20261130120000.md",
        headers=auth_headers,
    )
    assert r404.status_code == 404
    assert r404.json()["code"] == "E-2001"

    # Path traversal -> 403 E-4003
    r403 = client.get(
        "/api/v1/sync/conflicts/diff?conflict_path=../../etc/passwd",
        headers=auth_headers,
    )
    assert r403.status_code == 403
    assert r403.json()["code"] == "E-4003"

    # Line-by-line text diff
    orig = rec_dir / "diff-test.md"
    conf = rec_dir / "diff-test.conflict-20261130120000.md"
    orig.write_text("alpha\nbeta\ngamma\ndelta\n", encoding="utf-8")
    conf.write_text("alpha\nbeta-mod\ngamma\nepsilon\n", encoding="utf-8")

    rdiff = client.get(
        "/api/v1/sync/conflicts/diff?conflict_path=records/2026-11-30/diff-test.conflict-20261130120000.md",
        headers=auth_headers,
    )
    assert rdiff.status_code == 200
    d = rdiff.json()["data"]
    assert d["is_binary"] is False
    assert d["original_exists"] is True
    assert d["original_path"] == "records/2026-11-30/diff-test.md"
    assert d["stats"] == {"equal": 2, "added": 2, "deleted": 2}
    kinds = [(line["kind"], line["orig_line"], line["conf_line"], line["text"]) for line in d["lines"]]
    assert kinds == [
        ("equal", 1, 1, "alpha"),
        ("del", 2, None, "beta"),
        ("add", None, 2, "beta-mod"),
        ("equal", 3, 3, "gamma"),
        ("del", 4, None, "delta"),
        ("add", None, 4, "epsilon"),
    ]

    # Binary conflict diff protection
    att_dir = worklog / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    bin_orig = att_dir / "img.png"
    bin_conf = att_dir / "img.conflict-20261130120000.png"
    bin_orig.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01")
    bin_conf.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x02\x03")

    rbin = client.get(
        "/api/v1/sync/conflicts/diff?conflict_path=attachments/img.conflict-20261130120000.png",
        headers=auth_headers,
    )
    assert rbin.status_code == 200
    bd = rbin.json()["data"]
    assert bd["is_binary"] is True
    assert bd["lines"] == []
    assert bd["orig_size"] == 10
    assert bd["conflict_size"] == 11


def test_resolve_conflict_keep_conflict_rebuilds_sqlite_index(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "冲突前标题", "content": "旧正文"},
    ).json()["data"]

    orig_rel = rec["file_path"]
    orig_path = isolated_env["worklog"] / orig_rel
    conflict_path = orig_path.with_name(f"{orig_path.stem}.conflict-20261130130000{orig_path.suffix}")
    conflict_rel = conflict_path.relative_to(isolated_env["worklog"]).as_posix()

    updated_md = orig_path.read_text(encoding="utf-8").replace("冲突前标题", "冲突采用新标题").replace("旧正文", "采用冲突后的正文")
    conflict_path.write_text(updated_md, encoding="utf-8")

    res = client.post(
        "/api/v1/sync/conflicts/resolve",
        headers=auth_headers,
        json={"conflict_path": conflict_rel, "keep": "conflict"},
    )
    assert res.status_code == 200
    assert res.json()["data"]["rebuilt"] is True
    assert not conflict_path.exists()

    # Verify SQLite search reflects adopted conflict content
    search_resp = client.get("/api/v1/search?q=冲突采用新标题", headers=auth_headers)
    assert search_resp.status_code == 200
    assert len(search_resp.json()["data"]["items"]) >= 1

    # Verify keep="original" deletes conflict and returns rebuilt=False
    conflict2 = orig_path.with_name(f"{orig_path.stem}.conflict-20261130130001{orig_path.suffix}")
    conflict2.write_text("discard me", encoding="utf-8")
    res2 = client.post(
        "/api/v1/sync/conflicts/resolve",
        headers=auth_headers,
        json={"conflict_path": conflict2.relative_to(isolated_env["worklog"]).as_posix(), "keep": "original"},
    )
    assert res2.status_code == 200
    assert res2.json()["data"]["rebuilt"] is False
    assert not conflict2.exists()


def test_share_links_create_all_types_validation_and_auth(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    # Admin routes require authentication
    assert client.get("/api/v1/shares").status_code == 401
    assert (
        client.post("/api/v1/shares", json={"entity_type": "record", "entity_id": "x"}).status_code
        == 401
    )

    proj = client.post("/api/v1/projects", headers=auth_headers, json={"name": "ShareProj"}).json()[
        "data"
    ]
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "",
            "content": "公开分享的记录正文",
            "record_date": "2026-11-30",
            "project_id": proj["id"],
            "tags": ["分享测试", "记录"],
        },
    ).json()["data"]
    art = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "article",
            "title": "知识库分享文档",
            "content": "知识库正文内容",
            "project_id": proj["id"],
            "tags": ["知识", "分享"],
        },
    ).json()["data"]
    rep = client.post(
        "/api/v1/reports/daily/generate",
        headers=auth_headers,
        json={"date": "2026-11-30", "force_new_version": False},
    ).json()["data"]

    # D08: only an intentionally empty password may create an unprotected link.
    rejected = client.post(
        "/api/v1/shares", headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec["id"], "password": "   "},
    )
    assert rejected.status_code == 422
    assert client.get("/api/v1/shares", headers=auth_headers).json()["data"]["total"] == 0
    s_rec = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec["id"], "password": ""},
    )
    assert s_rec.status_code == 201
    rec_share = s_rec.json()["data"]
    assert rec_share["entity_type"] == "record"
    assert rec_share["entity_id"] == rec["id"]
    assert rec_share["title_snapshot"] == "工作记录 (2026-11-30)"
    assert rec_share["has_password"] is False
    assert rec_share["is_active"] is True
    assert rec_share["share_path"] == f"#/share/{rec_share['share_code']}"
    assert "password_hash" not in rec_share

    # Create share for knowledge
    s_art = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "knowledge", "entity_id": art["id"], "expires_days": 7},
    )
    assert s_art.status_code == 201
    art_share = s_art.json()["data"]
    assert art_share["title_snapshot"] == "知识库分享文档"
    assert art_share["expires_at"] is not None
    assert "password_hash" not in art_share

    # Create share for report
    s_rep = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "report", "entity_id": rep["id"]},
    )
    assert s_rep.status_code == 201
    rep_share = s_rep.json()["data"]
    assert rep_share["title_snapshot"] == "DAILY · 2026-11-30"

    # List shares and filter by entity
    lst = client.get("/api/v1/shares", headers=auth_headers)
    assert lst.status_code == 200
    assert lst.json()["data"]["total"] == 3
    for item in lst.json()["data"]["items"]:
        assert "password_hash" not in item

    flt = client.get(
        f"/api/v1/shares?entity_type=knowledge&entity_id={art['id']}",
        headers=auth_headers,
    )
    assert flt.status_code == 200
    assert flt.json()["data"]["total"] == 1
    assert flt.json()["data"]["items"][0]["id"] == art_share["id"]

    # Missing entity -> 404 E-2001
    for etype in ("record", "knowledge", "report"):
        miss = client.post(
            "/api/v1/shares",
            headers=auth_headers,
            json={"entity_type": etype, "entity_id": "non-existent-id"},
        )
        assert miss.status_code == 404
        assert miss.json()["code"] == "E-2001"

    # Soft-deleted entity -> 404 E-2001
    del_rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "将被删除", "content": "内容"},
    ).json()["data"]
    assert client.delete(f"/api/v1/records/{del_rec['id']}", headers=auth_headers).status_code == 200
    r_del = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": del_rec["id"]},
    )
    assert r_del.status_code == 404
    assert r_del.json()["code"] == "E-2001"

    # Missing markdown file on disk -> 404 E-2001
    ghost_rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "磁盘文件缺失", "content": "内容"},
    ).json()["data"]
    (isolated_env["worklog"] / ghost_rec["file_path"]).unlink()
    r_ghost = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": ghost_rec["id"]},
    )
    assert r_ghost.status_code == 404
    assert r_ghost.json()["code"] == "E-2001"


def test_public_share_unpassworded_read_and_privacy_isolation(
    client: TestClient, auth_headers: dict[str, str]
):
    proj = client.post("/api/v1/projects", headers=auth_headers, json={"name": "PrivateProj"}).json()[
        "data"
    ]
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "公开只读笔记",
            "content": "## 详情\n\n这是公开内容",
            "record_date": "2026-11-30",
            "project_id": proj["id"],
            "tags": ["标签A", "标签B"],
        },
    ).json()["data"]

    share = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec["id"]},
    ).json()["data"]
    code = share["share_code"]

    # Anonymous GET without auth headers
    r1 = client.get(f"/api/v1/public/shares/{code}")
    assert r1.status_code == 200
    d1 = r1.json()["data"]
    assert d1["share_code"] == code
    assert d1["requires_password"] is False
    assert d1["unlocked"] is True
    assert d1["entity_type"] == "record"
    assert d1["title"] == "公开只读笔记"
    assert "## 详情" in d1["content"]
    assert sorted(d1["tags"]) == ["标签A", "标签B"]
    assert d1["view_count"] == 1
    assert "file_path" not in d1
    assert "project_id" not in d1
    assert "password_hash" not in d1

    # Second read increments view_count
    r2 = client.get(f"/api/v1/public/shares/{code}")
    assert r2.status_code == 200
    assert r2.json()["data"]["view_count"] == 2


def test_public_share_password_protection_and_cross_share_isolation(
    client: TestClient, auth_headers: dict[str, str]
):
    rec_a = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "加密文档A", "content": "机密内容A", "tags": ["机密A"]},
    ).json()["data"]
    rec_b = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "加密文档B", "content": "机密内容B", "tags": ["机密B"]},
    ).json()["data"]

    share_a = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec_a["id"], "password": "pass-A"},
    ).json()["data"]
    share_b = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec_b["id"], "password": "pass-B"},
    ).json()["data"]
    assert share_a["has_password"] is True
    code_a = share_a["share_code"]
    code_b = share_b["share_code"]

    # Locked GET hides content & tags & private fields
    locked = client.get(f"/api/v1/public/shares/{code_a}")
    assert locked.status_code == 200
    ld = locked.json()["data"]
    assert ld["share_code"] == code_a
    assert ld["requires_password"] is True
    assert ld["unlocked"] is False
    assert ld["entity_type"] == "record"
    assert ld["title"] == "加密文档A"
    assert "content" not in ld
    assert "tags" not in ld
    assert "file_path" not in ld
    assert "project_id" not in ld

    # Wrong password -> 401 E-1003
    bad_pw = client.post(
        f"/api/v1/public/shares/{code_a}/verify",
        json={"password": "wrong-password"},
    )
    assert bad_pw.status_code == 401
    assert bad_pw.json()["code"] == "E-1003"

    # Right password -> returns scoped share JWT
    ok_pw = client.post(
        f"/api/v1/public/shares/{code_a}/verify",
        json={"password": "pass-A"},
    )
    assert ok_pw.status_code == 200
    token_data = ok_pw.json()["data"]
    assert token_data["expires_in"] == 43200
    token_a = token_data["share_token"]

    # Token A unlocks Share A
    unlocked = client.get(
        f"/api/v1/public/shares/{code_a}",
        headers={"X-Share-Token": token_a},
    )
    assert unlocked.status_code == 200
    ud = unlocked.json()["data"]
    assert ud["requires_password"] is True
    assert ud["unlocked"] is True
    assert "机密内容A" in ud["content"]
    assert ud["tags"] == ["机密A"]
    assert ud["view_count"] == 1
    assert "file_path" not in ud
    assert "project_id" not in ud

    # Token A CANNOT unlock Share B!
    cross = client.get(
        f"/api/v1/public/shares/{code_b}",
        headers={"X-Share-Token": token_a},
    )
    assert cross.status_code == 200
    cd = cross.json()["data"]
    assert cd["unlocked"] is False
    assert "content" not in cd
    assert "tags" not in cd


def test_share_revoked_expired_soft_deleted_and_survives_rebuild_index(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    import sqlite3

    rec1 = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "可撤销记录", "content": "正文1"},
    ).json()["data"]
    rec2 = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "可过期记录", "content": "正文2"},
    ).json()["data"]
    art3 = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={"type": "article", "title": "将被软删知识", "content": "正文3"},
    ).json()["data"]
    rec4 = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "重建索引保留测试", "content": "正文4"},
    ).json()["data"]

    s1 = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec1["id"]},
    ).json()["data"]
    s2 = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec2["id"], "expires_days": 1},
    ).json()["data"]
    s3 = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "knowledge", "entity_id": art3["id"]},
    ).json()["data"]
    s4 = client.post(
        "/api/v1/shares",
        headers=auth_headers,
        json={"entity_type": "record", "entity_id": rec4["id"]},
    ).json()["data"]

    # 1. Revoke s1 -> 404 E-2001 on public GET & verify; revoking missing id -> 404 E-2001
    rev = client.delete(f"/api/v1/shares/{s1['id']}", headers=auth_headers)
    assert rev.status_code == 200
    assert rev.json()["data"]["is_active"] is False
    assert rev.json()["data"]["revoked_at"] is not None

    assert client.delete("/api/v1/shares/missing-share-id", headers=auth_headers).status_code == 404

    r1_get = client.get(f"/api/v1/public/shares/{s1['share_code']}")
    assert r1_get.status_code == 404
    assert r1_get.json()["code"] == "E-2001"
    r1_ver = client.post(f"/api/v1/public/shares/{s1['share_code']}/verify", json={"password": "x"})
    assert r1_ver.status_code == 404
    assert r1_ver.json()["code"] == "E-2001"

    # 2. Expired s2 -> 404 E-2001
    db_path = isolated_env["data"] / "worklog.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "UPDATE share_links SET expires_at = ? WHERE id = ?",
            ("2020-01-01T00:00:00+08:00", s2["id"]),
        )
        conn.commit()
    finally:
        conn.close()

    r2_get = client.get(f"/api/v1/public/shares/{s2['share_code']}")
    assert r2_get.status_code == 404
    assert r2_get.json()["code"] == "E-2001"
    r2_ver = client.post(f"/api/v1/public/shares/{s2['share_code']}/verify", json={"password": "x"})
    assert r2_ver.status_code == 404
    assert r2_ver.json()["code"] == "E-2001"

    # 3. Soft-deleted target art3 -> 404 E-2001
    assert (
        client.delete(f"/api/v1/knowledge/articles/{art3['id']}", headers=auth_headers).status_code
        == 200
    )
    r3_get = client.get(f"/api/v1/public/shares/{s3['share_code']}")
    assert r3_get.status_code == 404
    assert r3_get.json()["code"] == "E-2001"
    r3_ver = client.post(f"/api/v1/public/shares/{s3['share_code']}/verify", json={"password": "x"})
    assert r3_ver.status_code == 404
    assert r3_ver.json()["code"] == "E-2001"

    # 4. Read s4 once, rebuild index, verify s4 survives!
    assert client.get(f"/api/v1/public/shares/{s4['share_code']}").status_code == 200
    rb = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rb.status_code == 200

    lst_after = client.get("/api/v1/shares", headers=auth_headers)
    assert lst_after.status_code == 200
    ids_after = {item["id"] for item in lst_after.json()["data"]["items"]}
    assert s4["id"] in ids_after

    r4_after = client.get(f"/api/v1/public/shares/{s4['share_code']}")
    assert r4_after.status_code == 200
    assert r4_after.json()["data"]["view_count"] == 2


def test_share_permanent_delete_and_inactive_cleanup(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "分享清理测试", "content": "正文"},
    ).json()["data"]

    s_keep = client.post("/api/v1/shares", headers=auth_headers, json={"entity_type": "record", "entity_id": rec["id"]}).json()["data"]
    s_del = client.post("/api/v1/shares", headers=auth_headers, json={"entity_type": "record", "entity_id": rec["id"]}).json()["data"]
    s_rev = client.post("/api/v1/shares", headers=auth_headers, json={"entity_type": "record", "entity_id": rec["id"]}).json()["data"]
    s_exp = client.post("/api/v1/shares", headers=auth_headers, json={"entity_type": "record", "entity_id": rec["id"], "expires_days": 1}).json()["data"]

    # Permanent delete directly deletes row
    d_perm = client.delete(f"/api/v1/shares/{s_del['id']}?permanent=true", headers=auth_headers)
    assert d_perm.status_code == 200
    assert d_perm.json()["data"]["deleted"] is True

    # Revoke one and expire one
    assert client.delete(f"/api/v1/shares/{s_rev['id']}", headers=auth_headers).status_code == 200
    import sqlite3

    conn = sqlite3.connect(str(isolated_env["data"] / "worklog.db"))
    try:
        conn.execute("UPDATE share_links SET expires_at = ? WHERE id = ?", ("2020-01-01T00:00:00+08:00", s_exp["id"]))
        conn.commit()
    finally:
        conn.close()

    clr = client.delete("/api/v1/shares/inactive", headers=auth_headers)
    assert clr.status_code == 200
    assert clr.json()["data"]["removed"] == 2

    remaining = {s["id"] for s in client.get("/api/v1/shares", headers=auth_headers).json()["data"]["items"]}
    assert s_keep["id"] in remaining
    assert s_del["id"] not in remaining
    assert s_rev["id"] not in remaining
    assert s_exp["id"] not in remaining


def test_backup_archives_create_list_retention_and_validation(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    # Auth required
    assert client.get("/api/v1/backup/archives").status_code == 401
    assert client.get("/api/v1/backup/schedule").status_code == 401

    # Configure auto_backup_keep=2
    sched_put = client.put(
        "/api/v1/backup/schedule",
        headers=auth_headers,
        json={
            "auto_backup_enabled": False,
            "auto_backup_time": "03:00",
            "auto_backup_keep": 2,
        },
    )
    assert sched_put.status_code == 200
    assert sched_put.json()["data"]["auto_backup_keep"] == 2

    # Create 3 backups rapidly -> stored under data/backups (NOT worklog/), retention keeps 2 newest
    created_names: list[str] = []
    for i in range(3):
        client.post(
            "/api/v1/records",
            headers=auth_headers,
            json={"title": f"备份归档记录{i}", "content": f"归档内容{i}"},
        )
        resp = client.post("/api/v1/backup/archives", headers=auth_headers)
        assert resp.status_code == 201
        d = resp.json()["data"]
        assert d["filename"].startswith("worklog-backup-")
        assert d["filename"].endswith(".zip")
        assert d["size_bytes"] > 0
        created_names.append(d["filename"])
        if i == 2:
            assert created_names[0] in d["pruned"]

    backups_dir = isolated_env["data"] / "backups"
    assert backups_dir.is_dir()
    assert not (isolated_env["worklog"] / "backups").exists()

    # Only 2 newest remain on disk and in listing (newest first)
    lst = client.get("/api/v1/backup/archives", headers=auth_headers)
    assert lst.status_code == 200
    items = lst.json()["data"]["items"]
    assert lst.json()["data"]["total"] == 2
    assert [it["filename"] for it in items] == [created_names[2], created_names[1]]
    assert all(it["size_bytes"] > 0 and it["created_at"] for it in items)
    assert not (backups_dir / created_names[0]).exists()

    # Path traversal & invalid filename -> 400 E-4003
    for bad in ("..%2Fx.zip", "..%5Cx.zip", "evil.txt", "worklog-backup-bad.tar.gz"):
        dl_bad = client.get(f"/api/v1/backup/archives/{bad}/download", headers=auth_headers)
        assert dl_bad.status_code == 400
        assert dl_bad.json()["code"] == "E-4003"

        rs_bad = client.post(f"/api/v1/backup/archives/{bad}/restore", headers=auth_headers)
        assert rs_bad.status_code == 400
        assert rs_bad.json()["code"] == "E-4003"

        rm_bad = client.delete(f"/api/v1/backup/archives/{bad}", headers=auth_headers)
        assert rm_bad.status_code == 400
        assert rm_bad.json()["code"] == "E-4003"

    # Missing archive -> 404 E-2001
    missing = "worklog-backup-19990101-000000.zip"
    assert client.get(f"/api/v1/backup/archives/{missing}/download", headers=auth_headers).json()["code"] == "E-2001"
    assert client.get(f"/api/v1/backup/archives/{missing}/download", headers=auth_headers).status_code == 404
    assert client.post(f"/api/v1/backup/archives/{missing}/restore", headers=auth_headers).status_code == 404
    assert client.delete(f"/api/v1/backup/archives/{missing}", headers=auth_headers).status_code == 404


def test_backup_archive_download_restore_and_delete(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    import io
    import zipfile

    rec = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "快照恢复目标", "content": "包含唯一检索词 ArchiveRestoreMagic99"},
    ).json()["data"]
    rec_path = isolated_env["worklog"] / rec["file_path"]
    assert rec_path.is_file()

    created = client.post("/api/v1/backup/archives", headers=auth_headers)
    assert created.status_code == 201
    fname = created.json()["data"]["filename"]

    # Download ZIP
    dl = client.get(f"/api/v1/backup/archives/{fname}/download", headers=auth_headers)
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
        assert any(rec["id"] in n for n in zf.namelist())

    # Delete the record and purge trash + confirm missing from disk & search
    assert client.delete(f"/api/v1/records/{rec['id']}", headers=auth_headers).status_code == 200
    assert client.delete("/api/v1/backup/trash/cleanup?older_than_days=0", headers=auth_headers).status_code == 200
    assert not rec_path.exists()
    sr_before = client.get("/api/v1/search?q=ArchiveRestoreMagic99", headers=auth_headers)
    assert sr_before.status_code == 200
    assert sr_before.json()["data"]["total"] == 0

    # Restore from local archive -> restores file and rebuilds SQLite index
    rs = client.post(f"/api/v1/backup/archives/{fname}/restore", headers=auth_headers)
    assert rs.status_code == 200
    assert rs.json()["data"]["extracted_files"] >= 1
    assert rs.json()["data"]["rebuild"]["records"] >= 1
    assert rec_path.is_file()

    sr_after = client.get("/api/v1/search?q=ArchiveRestoreMagic99", headers=auth_headers)
    assert sr_after.status_code == 200
    assert sr_after.json()["data"]["total"] == 1

    # Delete archive
    rm = client.delete(f"/api/v1/backup/archives/{fname}", headers=auth_headers)
    assert rm.status_code == 200
    assert not (isolated_env["data"] / "backups" / fname).exists()


def test_backup_schedule_persistence_and_idempotent_runner(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.config import get_settings
    from app.database import Database
    from app.services.backup_service import BackupService

    # Default schedule
    g0 = client.get("/api/v1/backup/schedule", headers=auth_headers)
    assert g0.status_code == 200
    assert g0.json()["data"] == {
        "auto_backup_enabled": False,
        "auto_backup_time": "03:00",
        "auto_backup_keep": 7,
        "last_auto_backup_date": "",
    }

    # Validation checks on PUT /schedule
    assert (
        client.put(
            "/api/v1/backup/schedule",
            headers=auth_headers,
            json={"auto_backup_enabled": True, "auto_backup_time": "25:00", "auto_backup_keep": 7},
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/api/v1/backup/schedule",
            headers=auth_headers,
            json={"auto_backup_enabled": True, "auto_backup_time": "03:30", "auto_backup_keep": 0},
        ).status_code
        == 422
    )

    # Persist updated schedule
    p1 = client.put(
        "/api/v1/backup/schedule",
        headers=auth_headers,
        json={"auto_backup_enabled": True, "auto_backup_time": "03:30", "auto_backup_keep": 5},
    )
    assert p1.status_code == 200
    assert p1.json()["data"]["auto_backup_enabled"] is True
    assert p1.json()["data"]["auto_backup_time"] == "03:30"
    assert p1.json()["data"]["auto_backup_keep"] == 5

    settings = get_settings()
    svc = BackupService(Database(settings.db_path), settings)
    tz = ZoneInfo(settings.tz)

    # Before the scheduled time -> skipped
    r_wrong_time = svc.run_scheduled_backup(now_override=datetime(2026, 11, 30, 3, 29, tzinfo=tz))
    assert r_wrong_time["triggered"] is False

    # Matching time -> executes once
    r_hit = svc.run_scheduled_backup(now_override=datetime(2026, 11, 30, 3, 30, tzinfo=tz))
    assert r_hit["triggered"] is True
    assert r_hit["backup"]["filename"].startswith("worklog-backup-")

    # Second call same date & same HH:MM -> idempotent skip
    r_dup = svc.run_scheduled_backup(now_override=datetime(2026, 11, 30, 3, 30, tzinfo=tz))
    assert r_dup["triggered"] is False

    # Verify last_auto_backup_date persisted in schedule API
    g1 = client.get("/api/v1/backup/schedule", headers=auth_headers)
    assert g1.status_code == 200
    assert g1.json()["data"]["last_auto_backup_date"] == "2026-11-30"
    assert client.get("/api/v1/backup/archives", headers=auth_headers).json()["data"]["total"] == 1

    # Next day at target HH:MM -> triggers again
    r_next = svc.run_scheduled_backup(now_override=datetime(2026, 12, 1, 3, 30, tzinfo=tz))
    assert r_next["triggered"] is True
    assert client.get("/api/v1/backup/archives", headers=auth_headers).json()["data"]["total"] == 2

    # D13: a missed minute is eligible on the same day only.
    assert svc.run_scheduled_backup(datetime(2026, 12, 2, 3, 31, tzinfo=tz))["triggered"]
    assert not svc.run_scheduled_backup(datetime(2026, 12, 2, 22, tzinfo=tz))["triggered"]


def test_backup_catchup_retry_and_rotation(client, isolated_env, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timezone
    from app.services.backup_service import BackupService
    from app.services.sync_service import SyncService
    from app.exceptions import AppError

    state = client.app.state
    svc = BackupService(state.db, state.settings)
    late = datetime(2026, 12, 2, 15, 59, tzinfo=timezone.utc)  # 23:59 in Shanghai
    assert not svc.run_scheduled_backup(late)["triggered"]
    svc.update_backup_schedule(True, "03:30", 2)
    old = svc.create_local_backup()
    manual = svc.create_local_backup()
    before = svc.list_local_backups()
    assert not svc.run_scheduled_backup(datetime(2026, 12, 1, 19, 29, tzinfo=timezone.utc))["triggered"]
    with SyncService(state.db, state.settings)._sync_lock("test"):
        with pytest.raises(AppError) as busy:
            svc.run_scheduled_backup(late)
        assert busy.value.status_code == 409
    with monkeypatch.context() as patch:
        def fail(buf):
            buf.write(b"incomplete")
            raise OSError("disk full")
        patch.setattr(svc, "write_zip", fail)
        with pytest.raises(OSError, match="disk full"):
            svc.run_scheduled_backup(late)
    assert svc.list_local_backups() == before and not svc.get_backup_schedule()["last_auto_backup_date"]
    assert not list((isolated_env["data"] / "backups").glob("*.tmp"))

    def tick(_):
        return BackupService(state.db, state.settings).run_scheduled_backup(late)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(tick, range(2)))
    assert sum(row["triggered"] for row in results) == 1
    created = next(row["backup"] for row in results if row["triggered"])
    assert created["pruned"] == [old["filename"]]
    assert {r["filename"] for r in svc.list_local_backups()} == {manual["filename"], created["filename"]}
    svc.update_backup_schedule(True, "02:00", 2)
    assert not tick(0)["triggered"]
    assert svc.get_backup_schedule()["last_auto_backup_date"] == "2026-12-02"
    # No backfill for skipped days or an earlier clock reading.
    assert not svc.run_scheduled_backup(datetime(2026, 12, 1, 23))["triggered"]
    assert not svc.run_scheduled_backup(datetime(2026, 12, 5, 1, 59))["triggered"]
    assert svc.run_scheduled_backup(datetime(2026, 12, 5, 2, 1))["triggered"]
    assert svc.get_backup_schedule()["last_auto_backup_date"] == "2026-12-05"
    assert len(svc.list_local_backups()) == 2


def test_backup_reconciles_published_zip(client, isolated_env, monkeypatch):
    from datetime import datetime
    from app.database import Database
    from app.exceptions import AppError
    from app.repositories.notification_repo import NotificationRepo
    from app.services.backup_service import BackupService

    state = client.app.state
    svc = BackupService(state.db, state.settings)
    svc.update_backup_schedule(True, "03:30", 1)
    svc.create_local_backup()
    real = NotificationRepo.set_config_values

    def interrupt(conn, pairs, ts):
        if "last_auto_backup_date" in pairs:
            raise OSError("date write interrupted")
        return real(conn, pairs, ts)

    with monkeypatch.context() as patch:
        patch.setattr(NotificationRepo, "set_config_values", staticmethod(interrupt))
        with pytest.raises(OSError, match="date write interrupted"):
            svc.run_scheduled_backup(datetime(2026, 12, 1, 3, 30))
    assert not svc.get_backup_schedule()["last_auto_backup_date"]
    items = svc.list_local_backups()
    assert len(items) == 1
    path = isolated_env["data"] / "backups" / items[0]["filename"]
    original = path.read_bytes()
    path.write_bytes(b"bad")
    restarted = BackupService(Database(state.settings.db_path), state.settings)
    with pytest.raises(AppError) as invalid:
        restarted.run_scheduled_backup(datetime(2026, 12, 1, 3, 32))
    assert invalid.value.status_code == 409
    assert path.read_bytes() == b"bad" and not svc.get_backup_schedule()["last_auto_backup_date"]
    path.write_bytes(original)
    result = restarted.run_scheduled_backup(datetime(2026, 12, 1, 4))
    assert result["triggered"] is False and result["recovered"] is True
    assert svc.get_backup_schedule()["last_auto_backup_date"] == "2026-12-01"
    assert [r["filename"] for r in svc.list_local_backups()] == [path.name]
    assert not svc.run_scheduled_backup(datetime(2026, 12, 1, 23))["triggered"]
    with state.db.read_conn() as conn:
        assert not NotificationRepo.get_config_map(conn, ["auto_backup_pending_zip"])


def test_backup_unpublished_intent_and_retention_guards(client, monkeypatch, isolated_env):
    import os
    from datetime import datetime
    from app.exceptions import AppError
    from app.repositories.notification_repo import NotificationRepo
    from app.services.backup_service import BackupService

    state = client.app.state
    svc = BackupService(state.db, state.settings)
    svc.update_backup_schedule(True, "00:00", 1)
    now = datetime(2026, 12, 1, 12)
    old = svc.create_local_backup()
    folder = isolated_env["data"] / "backups"
    previous = folder / old["filename"]
    with state.db.transaction() as conn:
        NotificationRepo.set_config_values(conn, {"auto_backup_keep": "0"}, now.isoformat())
    with pytest.raises(AppError, match="保留份数"):
        svc.run_scheduled_backup(now)
    svc.update_backup_schedule(True, "00:00", 1)
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("publish failed")
        patch.setattr(os, "link", fail)
        with pytest.raises(OSError, match="publish failed"):
            svc.run_scheduled_backup(now)
    assert previous.exists() and len(svc.list_local_backups()) == 1
    assert not svc.get_backup_schedule()["last_auto_backup_date"]
    # A file dated in the future must not cause the newly published ZIP to delete itself.
    future = previous.stat().st_mtime + 86400
    os.utime(previous, (future, future))
    with pytest.raises(AppError, match="留存范围"):
        svc.run_scheduled_backup(now)
    assert previous.exists() and len(svc.list_local_backups()) == 2
    assert not svc.get_backup_schedule()["last_auto_backup_date"]
    os.utime(previous, (1, 1))
    assert svc.run_scheduled_backup(now)["recovered"]
    assert not previous.exists() and len(svc.list_local_backups()) == 1
    assert svc.get_backup_schedule()["last_auto_backup_date"] == "2026-12-01"


def test_pull_requires_explicit_consent(client, auth_headers, monkeypatch):
    def unexpected(*args):
        pytest.fail("unconfirmed request reached SyncService")
    monkeypatch.setattr("app.services.sync_service.SyncService.pull_merge", unexpected)
    for payload in (None, {}, {"confirm_text": True}, {"confirm_text": "cancel"}):
        response = client.post("/api/v1/sync/pull-merge", headers=auth_headers, json=payload)
        assert response.status_code == 422
