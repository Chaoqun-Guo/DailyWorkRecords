import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.database import Database
from app.utils.security_utils import decrypt_secret, encrypt_secret, hash_api_token


def test_hash_api_token_deterministic_and_sha256_hex():
    token = "dwr_tok_example_1234567890"
    digest1 = hash_api_token(token)
    digest2 = hash_api_token(token)

    assert digest1 == digest2
    assert len(digest1) == 64
    assert all(ch in "0123456789abcdef" for ch in digest1)
    assert hash_api_token("dwr_tok_different") != digest1


def test_encrypt_decrypt_secret_roundtrip_variants():
    master_key = "test-master-secret-key"

    # Empty string returns empty string for both encrypt and decrypt
    assert encrypt_secret("", master_key) == ""
    assert decrypt_secret("", master_key) == ""

    # Short ASCII
    ascii_secret = "whsec_ascii_secret_value"
    enc_ascii = encrypt_secret(ascii_secret, master_key)
    assert enc_ascii.startswith("enc_v1$")
    assert enc_ascii != ascii_secret
    assert decrypt_secret(enc_ascii, master_key) == ascii_secret

    # Long multi-block (> 32 bytes) to exercise keystream counter increment
    long_secret = "https://open.feishu.cn/open-apis/bot/v2/hook/" + ("a1b2c3d4" * 10)
    enc_long = encrypt_secret(long_secret, master_key)
    assert decrypt_secret(enc_long, master_key) == long_secret

    # Chinese UTF-8
    cn_secret = "飞书机器人密钥-测试中文字符🔐"
    enc_cn = encrypt_secret(cn_secret, master_key)
    assert decrypt_secret(enc_cn, master_key) == cn_secret


def test_encrypt_secret_distinct_ciphertext_per_call():
    master_key = "test-master-secret-key"
    plaintext = "same-plaintext-secret"

    c1 = encrypt_secret(plaintext, master_key)
    c2 = encrypt_secret(plaintext, master_key)

    assert c1 != c2
    assert decrypt_secret(c1, master_key) == plaintext
    assert decrypt_secret(c2, master_key) == plaintext


def test_decrypt_secret_rejects_tampering_and_wrong_key():
    master_key = "correct-master-key"
    stored = encrypt_secret("sensitive-webhook-token", master_key)

    # Wrong master key
    with pytest.raises(ValueError):
        decrypt_secret(stored, "wrong-master-key")

    # Tampered interior ciphertext character (triggers HMAC compare_digest failure)
    prefix, payload = stored.split("$", 1)
    idx = 24
    tampered_char = "A" if payload[idx] != "A" else "B"
    tampered = f"{prefix}${payload[:idx]}{tampered_char}{payload[idx + 1:]}"
    with pytest.raises(ValueError):
        decrypt_secret(tampered, master_key)

    # Invalid format / missing prefix / truncated / malformed base64 payload
    with pytest.raises(ValueError):
        decrypt_secret("plain_not_encrypted", master_key)
    with pytest.raises(ValueError):
        decrypt_secret("enc_v1$AAAA", master_key)
    with pytest.raises(ValueError):
        decrypt_secret("enc_v1$!!!!", master_key)


def test_database_init_schema_creates_subproject_c_tables_and_constraints(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    db.init_schema()

    with db.read_conn() as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {"api_tokens", "notification_channels", "notification_logs"}.issubset(tables)

        indexes = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "idx_api_tokens_hash" in indexes
        assert "idx_notification_logs_created" in indexes

    # CHECK constraint on notification_channels.channel_type
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO notification_channels
                (id, name, channel_type, config_json, is_enabled, created_at, updated_at)
                VALUES ('ch1', 'Invalid', 'sms', '{}', 1, '2026-11-30T10:00:00+08:00', '2026-11-30T10:00:00+08:00')
                """
            )

    # Valid channel_type works
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO notification_channels
            (id, name, channel_type, config_json, is_enabled, created_at, updated_at)
            VALUES ('ch1', 'Feishu', 'feishu', '{}', 1, '2026-11-30T10:00:00+08:00', '2026-11-30T10:00:00+08:00')
            """
        )

    # CHECK constraint on notification_logs.event_type
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO notification_logs
                (id, channel_id, channel_name, event_type, status, summary, error_message, created_at)
                VALUES ('log1', 'ch1', 'Feishu', 'unknown_event', 'success', '', '', '2026-11-30T10:00:00+08:00')
                """
            )


def _create_ingest_token(
    client: TestClient, auth_headers: dict[str, str], name: str = "iOS Shortcut", expires_days: int | None = 30
) -> dict:
    payload: dict = {"name": name}
    if expires_days is not None:
        payload["expires_days"] = expires_days
    resp = client.post("/api/v1/tokens", headers=auth_headers, json=payload)
    assert resp.status_code == 201
    return resp.json()["data"]


def test_token_creation_and_listing_excludes_plaintext_and_hash(
    client: TestClient, auth_headers: dict[str, str]
):
    assert client.get("/api/v1/tokens").status_code == 401
    assert client.post("/api/v1/tokens", json={"name": "unauth"}).status_code == 401

    created = _create_ingest_token(client, auth_headers, name="Raycast", expires_days=90)
    raw_token = created["token"]
    assert raw_token.startswith("wl_")
    assert created["token_prefix"] == raw_token[:12]
    assert created["scope"] == "ingest:write"
    assert created["is_active"] is True
    assert created["expires_at"] is not None
    assert "token_hash" not in created

    listed = client.get("/api/v1/tokens", headers=auth_headers)
    assert listed.status_code == 200
    body = listed.json()["data"]
    assert body["total"] == 1
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["id"] == created["id"]
    assert item["name"] == "Raycast"
    assert item["token_prefix"] == created["token_prefix"]
    assert item["scope"] == "ingest:write"
    assert item["is_active"] is True
    assert "token" not in item
    assert "token_hash" not in item
    assert raw_token not in listed.text


def test_ingest_inbox_with_worklog_token_aliases_tags_and_disk_file(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    tok = _create_ingest_token(client, auth_headers, name="Webhook")
    raw_token = tok["token"]

    # 1. X-Worklog-Token with `text` alias, inline #tag, and source_url
    resp1 = client.post(
        "/api/v1/ingest/inbox",
        headers={"X-Worklog-Token": raw_token},
        json={
            "text": "随手记一条 #自动化测试 内容",
            "source_url": "https://example.com/article",
        },
    )
    assert resp1.status_code == 201
    rec1 = resp1.json()["data"]
    assert rec1["source"] == "inbox"
    assert rec1["status"] == "inbox"
    assert "自动化测试" in rec1["tags"]
    assert "[来源链接](https://example.com/article)" in rec1["content"]

    md_path = isolated_env["worklog"] / rec1["file_path"]
    assert md_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    assert "source: inbox" in md_text
    assert "随手记一条" in md_text

    # 2. Authorization: Bearer wl_... with `body` alias and explicit title -> active status
    resp2 = client.post(
        "/api/v1/ingest/inbox",
        headers={"Authorization": f"Bearer {raw_token}"},
        json={
            "title": "会议速记",
            "body": "使用 body 别名测试 #会议",
        },
    )
    assert resp2.status_code == 201
    rec2 = resp2.json()["data"]
    assert rec2["source"] == "inbox"
    assert rec2["status"] == "active"
    assert "会议" in rec2["tags"]

    # 3. Admin JWT also allowed on ingest endpoint
    resp3 = client.post(
        "/api/v1/ingest/inbox",
        headers=auth_headers,
        json={"content": "管理员直接投递"},
    )
    assert resp3.status_code == 201
    assert resp3.json()["data"]["source"] == "inbox"

    # 4. source_url already in content is not duplicated
    resp4 = client.post(
        "/api/v1/ingest/inbox",
        headers={"X-Worklog-Token": raw_token},
        json={
            "content": "参考 https://example.com/dup",
            "source_url": "https://example.com/dup",
        },
    )
    assert resp4.status_code == 201
    assert resp4.json()["data"]["content"].count("https://example.com/dup") == 1

    # 5. Unsafe or degenerate source_url rejected with 400 E-3001
    for bad_source_url in (
        "javascript:alert(1)",
        "https://",
        "https://example.com/has space",
    ):
        bad_url = client.post(
            "/api/v1/ingest/inbox",
            headers={"X-Worklog-Token": raw_token},
            json={"content": "bad url", "source_url": bad_source_url},
        )
        assert bad_url.status_code == 400
        assert bad_url.json()["code"] == "E-3001"

    # 6. last_used_at was updated
    listed = client.get("/api/v1/tokens", headers=auth_headers).json()["data"]["items"]
    assert listed[0]["last_used_at"] is not None


def test_ingest_inbox_project_id_validation_and_orphan_protection(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    raw_token = _create_ingest_token(client, auth_headers, name="ProjIngest")["token"]
    worklog_root = isolated_env["worklog"]

    # Create a valid active project and a soft-deleted project
    p_valid = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "Valid Project"},
    )
    assert p_valid.status_code == 201
    valid_pid = p_valid.json()["data"]["id"]

    p_deleted = client.post(
        "/api/v1/projects",
        headers=auth_headers,
        json={"name": "Deleted Project"},
    )
    assert p_deleted.status_code == 201
    deleted_pid = p_deleted.json()["data"]["id"]
    del_resp = client.delete(f"/api/v1/projects/{deleted_pid}", headers=auth_headers)
    assert del_resp.status_code == 200

    # Valid project_id creates an "active" record under records/... linked to that project
    ok_resp = client.post(
        "/api/v1/ingest/inbox",
        headers={"X-Worklog-Token": raw_token},
        json={
            "content": "项目关联采集内容",
            "project_id": f" {valid_pid} ",
        },
    )
    assert ok_resp.status_code == 201
    rec = ok_resp.json()["data"]
    assert rec["status"] == "active"
    assert rec["project_id"] == valid_pid
    assert rec["file_path"].startswith("records/")
    assert (worklog_root / rec["file_path"]).is_file()

    md_files_before = sorted(worklog_root.rglob("*.md"))

    # Non-existent or soft-deleted project_id returns 404 E-2001 and writes zero orphan .md files
    for bad_pid in ("proj-does-not-exist", deleted_pid):
        bad_resp = client.post(
            "/api/v1/ingest/inbox",
            headers={"X-Worklog-Token": raw_token},
            json={"content": "should not write md", "project_id": bad_pid},
        )
        assert bad_resp.status_code == 404
        assert bad_resp.json()["code"] == "E-2001"
        assert sorted(worklog_root.rglob("*.md")) == md_files_before


def test_ingest_inbox_empty_payload_and_missing_auth_rejected(
    client: TestClient, auth_headers: dict[str, str]
):
    unauth = client.post("/api/v1/ingest/inbox", json={"content": "hello"})
    assert unauth.status_code == 401
    assert unauth.json()["code"] == "E-1001"

    tok = _create_ingest_token(client, auth_headers)["token"]
    empty1 = client.post("/api/v1/ingest/inbox", headers={"X-Worklog-Token": tok}, json={})
    assert empty1.status_code == 400
    assert empty1.json()["code"] == "E-3001"

    empty2 = client.post(
        "/api/v1/ingest/inbox",
        headers={"X-Worklog-Token": tok},
        json={"title": "   ", "content": "   "},
    )
    assert empty2.status_code == 400
    assert empty2.json()["code"] == "E-3001"


def test_token_scope_isolation_cannot_access_admin_endpoints(
    client: TestClient, auth_headers: dict[str, str]
):
    raw_token = _create_ingest_token(client, auth_headers)["token"]

    for endpoint in ("/api/v1/records", "/api/v1/system/config", "/api/v1/tokens"):
        r_bearer = client.get(endpoint, headers={"Authorization": f"Bearer {raw_token}"})
        assert r_bearer.status_code == 401
        r_header = client.get(endpoint, headers={"X-Worklog-Token": raw_token})
        assert r_header.status_code == 401

    r_post = client.post(
        "/api/v1/tokens",
        headers={"Authorization": f"Bearer {raw_token}"},
        json={"name": "escalate"},
    )
    assert r_post.status_code == 401


def test_revoked_and_expired_tokens_rejected(
    client: TestClient, auth_headers: dict[str, str]
):
    tok1 = _create_ingest_token(client, auth_headers, name="RevokeMe")
    raw1 = tok1["token"]

    ok_before = client.post(
        "/api/v1/ingest/inbox",
        headers={"X-Worklog-Token": raw1},
        json={"content": "before revoke"},
    )
    assert ok_before.status_code == 201

    revoked = client.delete(f"/api/v1/tokens/{tok1['id']}", headers=auth_headers)
    assert revoked.status_code == 200
    assert revoked.json()["data"]["is_active"] is False
    original_revoked_at = revoked.json()["data"]["revoked_at"]
    assert original_revoked_at is not None

    # Repeated revoke preserves original revoked_at audit timestamp
    from app.repositories.token_repo import TokenRepo

    with client.app.state.db.transaction() as conn:
        TokenRepo.revoke_token(conn, tok1["id"], "2099-12-31T23:59:59+08:00")
        refetched = TokenRepo.get_by_id(conn, tok1["id"])
    assert refetched is not None
    assert refetched["revoked_at"] == original_revoked_at

    missing_del = client.delete("/api/v1/tokens/non-existent-id", headers=auth_headers)
    assert missing_del.status_code == 404
    assert missing_del.json()["code"] == "E-2001"

    after_revoke = client.post(
        "/api/v1/ingest/inbox",
        headers={"X-Worklog-Token": raw1},
        json={"content": "after revoke"},
    )
    assert after_revoke.status_code == 401
    assert after_revoke.json()["code"] == "E-1002"

    # Expired token
    tok2 = _create_ingest_token(client, auth_headers, name="ExpireMe", expires_days=1)
    with client.app.state.db.transaction() as conn:
        conn.execute(
            "UPDATE api_tokens SET expires_at = ? WHERE id = ?",
            ("2020-01-01T00:00:00+00:00", tok2["id"]),
        )

    listed = client.get("/api/v1/tokens", headers=auth_headers).json()["data"]["items"]
    expired_item = next(item for item in listed if item["id"] == tok2["id"])
    assert expired_item["is_active"] is False

    after_expire = client.post(
        "/api/v1/ingest/inbox",
        headers={"Authorization": f"Bearer {tok2['token']}"},
        json={"content": "expired"},
    )
    assert after_expire.status_code == 401
    assert after_expire.json()["code"] == "E-1002"


def test_token_survives_rebuild_index(
    client: TestClient, auth_headers: dict[str, str]
):
    tok = _create_ingest_token(client, auth_headers, name="Persistent")

    rebuild = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rebuild.status_code == 200

    listed = client.get("/api/v1/tokens", headers=auth_headers)
    assert listed.status_code == 200
    items = listed.json()["data"]["items"]
    assert any(item["id"] == tok["id"] and item["is_active"] is True for item in items)

    ingest = client.post(
        "/api/v1/ingest/inbox",
        headers={"X-Worklog-Token": tok["token"]},
        json={"content": "after rebuild index"},
    )
    assert ingest.status_code == 201


def _fake_http_response(status_code: int = 200, json_body: dict | None = None):
    class _Resp:
        def __init__(self) -> None:
            self.status_code = status_code
            self._json = json_body if json_body is not None else {}
            self.text = ""

        def json(self):
            return self._json

    return _Resp()


def test_notification_channels_crud_validation_masking_and_secret_retention(
    client: TestClient, auth_headers: dict[str, str]
):
    assert client.get("/api/v1/notifications/channels").status_code == 401

    # Invalid webhook URL
    bad_url = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "BadFeishu",
            "channel_type": "feishu",
            "config": {"webhook_url": "ftp://invalid.example.com/hook", "secret": "s1"},
        },
    )
    assert bad_url.status_code == 400
    assert bad_url.json()["code"] == "E-3001"

    # Invalid email config (missing smtp_pass on create / invalid port)
    bad_email = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "BadEmail",
            "channel_type": "email",
            "config": {
                "smtp_host": "smtp.example.com",
                "smtp_port": 70000,
                "smtp_user": "bot@example.com",
                "smtp_pass": "",
                "to_email": "me@example.com",
            },
        },
    )
    assert bad_email.status_code == 400
    assert bad_email.json()["code"] == "E-3001"

    # Create Feishu channel with secret
    feishu_resp = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "FeishuBot",
            "channel_type": "feishu",
            "config": {
                "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/abc",
                "secret": "feishu-top-secret-123",
            },
            "is_enabled": True,
        },
    )
    assert feishu_resp.status_code == 201
    assert "feishu-top-secret-123" not in feishu_resp.text
    feishu = feishu_resp.json()["data"]
    assert feishu["config"]["secret_masked"] == "●●●●●"
    assert feishu["config"]["secret_configured"] is True
    assert "secret" not in feishu["config"]

    # Verify DB stores encrypted secret
    with client.app.state.db.read_conn() as conn:
        row = conn.execute(
            "SELECT config_json FROM notification_channels WHERE id = ?", (feishu["id"],)
        ).fetchone()
        assert row is not None
        assert "feishu-top-secret-123" not in row["config_json"]
        assert "enc_v1$" in row["config_json"]
        enc_before = row["config_json"]

    # Create Email channel
    email_resp = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "MailAlert",
            "channel_type": "email",
            "config": {
                "smtp_host": "smtp.example.com",
                "smtp_port": 465,
                "smtp_user": "sender@example.com",
                "smtp_pass": "smtp-secret-pw",
                "to_email": "owner@example.com",
                "use_ssl": True,
            },
        },
    )
    assert email_resp.status_code == 201
    assert "smtp-secret-pw" not in email_resp.text
    email_ch = email_resp.json()["data"]
    assert email_ch["config"]["smtp_pass_masked"] == "●●●●●"
    assert email_ch["config"]["smtp_pass_configured"] is True
    assert email_ch["config"]["from_email"] == "sender@example.com"
    assert "smtp_pass" not in email_ch["config"]

    # List channels
    listed = client.get("/api/v1/notifications/channels", headers=auth_headers)
    assert listed.status_code == 200
    assert listed.json()["data"]["total"] == 2
    assert "feishu-top-secret-123" not in listed.text
    assert "smtp-secret-pw" not in listed.text

    # Update with masked/empty/omitted secret preserves existing encrypted secret
    for keep_val in ("●●●●●", "", None):
        cfg = {"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/abc"}
        if keep_val is not None:
            cfg["secret"] = keep_val
        upd = client.put(
            f"/api/v1/notifications/channels/{feishu['id']}",
            headers=auth_headers,
            json={"name": "FeishuRenamed", "config": cfg},
        )
        assert upd.status_code == 200
        assert upd.json()["data"]["config"]["secret_configured"] is True
        with client.app.state.db.read_conn() as conn:
            row = conn.execute(
                "SELECT config_json FROM notification_channels WHERE id = ?", (feishu["id"],)
            ).fetchone()
            assert row["config_json"] == enc_before

    # Update with new secret re-encrypts
    upd_new = client.put(
        f"/api/v1/notifications/channels/{feishu['id']}",
        headers=auth_headers,
        json={
            "config": {
                "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/abc",
                "secret": "brand-new-secret",
            }
        },
    )
    assert upd_new.status_code == 200
    with client.app.state.db.read_conn() as conn:
        row = conn.execute(
            "SELECT config_json FROM notification_channels WHERE id = ?", (feishu["id"],)
        ).fetchone()
        assert row["config_json"] != enc_before
        assert "brand-new-secret" not in row["config_json"]

    # Reject channel_type change
    bad_type = client.put(
        f"/api/v1/notifications/channels/{feishu['id']}",
        headers=auth_headers,
        json={"channel_type": "webhook"},
    )
    assert bad_type.status_code == 400
    assert bad_type.json()["code"] == "E-3001"

    # Delete channel + 404 on missing
    del_ok = client.delete(f"/api/v1/notifications/channels/{feishu['id']}", headers=auth_headers)
    assert del_ok.status_code == 200
    del_missing = client.delete("/api/v1/notifications/channels/no-such-id", headers=auth_headers)
    assert del_missing.status_code == 404
    assert del_missing.json()["code"] == "E-2001"


def test_notification_dispatchers_signatures_feishu_dingtalk_webhook(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    import base64
    import hashlib
    import hmac
    import json
    import urllib.parse

    import httpx

    # Create sample worklog data for daily summary
    client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={"title": "通知日报测试记录", "content": "完成核心开发"},
    )

    feishu_secret = "feishu-sign-key"
    ding_secret = "SECdingtalksecret"
    hook_secret = "wh-hmac-secret"

    c_feishu = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "Feishu",
            "channel_type": "feishu",
            "config": {"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/1", "secret": feishu_secret},
        },
    ).json()["data"]
    c_ding = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "DingTalk",
            "channel_type": "dingtalk",
            "config": {"webhook_url": "https://oapi.dingtalk.com/robot/send?access_token=xyz", "secret": ding_secret},
        },
    ).json()["data"]
    c_hook = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "Webhook",
            "channel_type": "webhook",
            "config": {"webhook_url": "https://hooks.example.com/worklog", "secret": hook_secret},
        },
    ).json()["data"]

    calls: list[dict] = []

    def mock_post(url: str, **kwargs):
        calls.append({"url": url, "kwargs": kwargs})
        return _fake_http_response(200, {"code": 0, "errcode": 0})

    monkeypatch.setattr(httpx, "post", mock_post)

    trig = client.post(
        "/api/v1/notifications/trigger",
        headers=auth_headers,
        json={"event_type": "daily_summary"},
    )
    assert trig.status_code == 200
    res = trig.json()["data"]
    assert res["total_channels"] == 3
    assert res["sent_count"] == 3
    assert res["failed_count"] == 0
    assert len(calls) == 3

    # Verify Feishu signature
    feishu_call = next(c for c in calls if "feishu.cn" in c["url"])
    f_body = feishu_call["kwargs"]["json"]
    assert f_body["msg_type"] == "text"
    assert "通知日报测试记录" in f_body["content"]["text"]
    f_ts = f_body["timestamp"]
    expected_f_sign = base64.b64encode(
        hmac.new(f"{f_ts}\n{feishu_secret}".encode("utf-8"), b"", hashlib.sha256).digest()
    ).decode("utf-8")
    assert f_body["sign"] == expected_f_sign

    # Verify DingTalk signature in query params
    ding_call = next(c for c in calls if "dingtalk.com" in c["url"])
    parsed_q = urllib.parse.parse_qs(urllib.parse.urlsplit(ding_call["url"]).query)
    assert parsed_q["access_token"] == ["xyz"]
    d_ts = parsed_q["timestamp"][0]
    expected_d_sign = base64.b64encode(
        hmac.new(
            ding_secret.encode("utf-8"),
            f"{d_ts}\n{ding_secret}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
    ).decode("utf-8")
    assert parsed_q["sign"][0] == expected_d_sign
    assert ding_call["kwargs"]["json"]["msgtype"] == "markdown"

    # Verify Webhook HMAC header over serialized JSON bytes
    hook_call = next(c for c in calls if "hooks.example.com" in c["url"])
    raw_bytes = hook_call["kwargs"]["content"]
    assert isinstance(raw_bytes, bytes)
    hook_json = json.loads(raw_bytes.decode("utf-8"))
    assert hook_json["event"] == "daily_summary"
    expected_sig = "sha256=" + hmac.new(hook_secret.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest()
    assert hook_call["kwargs"]["headers"]["X-Worklog-Signature"] == expected_sig

    # Verify non-zero Feishu API response marks failure and redacts secret
    def mock_post_err(url: str, **kwargs):
        return _fake_http_response(200, {"code": 19021, "msg": f"sign invalid secret={feishu_secret}"})

    monkeypatch.setattr(httpx, "post", mock_post_err)
    test_fail = client.post(
        f"/api/v1/notifications/channels/{c_feishu['id']}/test",
        headers=auth_headers,
    )
    assert test_fail.status_code == 200
    assert test_fail.json()["data"]["ok"] is False
    assert feishu_secret not in test_fail.text

    logs = client.get("/api/v1/notifications/logs", headers=auth_headers)
    assert logs.status_code == 200
    assert logs.json()["data"]["total"] >= 4
    assert feishu_secret not in logs.text
    assert ding_secret not in logs.text
    assert hook_secret not in logs.text

    # Verify DingTalk access_token in network error message is redacted to ***
    def mock_ding_network_err(url: str, **kwargs):
        raise RuntimeError(f"Connection failed for {url}")

    monkeypatch.setattr(httpx, "post", mock_ding_network_err)
    ding_fail = client.post(
        f"/api/v1/notifications/channels/{c_ding['id']}/test",
        headers=auth_headers,
    )
    assert ding_fail.status_code == 200
    assert ding_fail.json()["data"]["ok"] is False
    assert "access_token=xyz" not in ding_fail.text
    assert "access_token=***" in ding_fail.json()["data"]["message"]
    assert ding_secret not in ding_fail.text

    ding_logs = client.get("/api/v1/notifications/logs", headers=auth_headers).json()["data"]["items"]
    latest_ding_log = ding_logs[0]
    assert latest_ding_log["channel_id"] == c_ding["id"]
    assert latest_ding_log["status"] == "failed"
    assert "access_token=xyz" not in latest_ding_log["error_message"]
    assert "access_token=***" in latest_ding_log["error_message"]


def test_notification_corrupt_channel_secret_does_not_abort_subsequent_channels(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    import json
    import httpx

    bad_ch = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "CorruptSecretCh",
            "channel_type": "webhook",
            "config": {"webhook_url": "https://hooks.example.com/bad", "secret": "s1"},
        },
    ).json()["data"]
    good_ch = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "HealthyCh",
            "channel_type": "webhook",
            "config": {"webhook_url": "https://hooks.example.com/good"},
        },
    ).json()["data"]

    with client.app.state.db.transaction() as conn:
        conn.execute(
            "UPDATE notification_channels SET config_json = ? WHERE id = ?",
            (json.dumps({"webhook_url": "https://hooks.example.com/bad", "secret": "enc_v1$corrupt"}), bad_ch["id"]),
        )

    monkeypatch.setattr(httpx, "post", lambda url, **kwargs: _fake_http_response(200, {"ok": True}))
    trig = client.post(
        "/api/v1/notifications/trigger",
        headers=auth_headers,
        json={"event_type": "daily_summary"},
    )
    assert trig.status_code == 200
    res = trig.json()["data"]
    assert res["total_channels"] == 2
    assert res["failed_count"] == 1
    assert res["sent_count"] == 1
    assert any(r["channel_id"] == good_ch["id"] and r["status"] == "success" for r in res["results"])
    assert any(r["channel_id"] == bad_ch["id"] and r["status"] == "failed" for r in res["results"])


def test_notification_email_dispatcher_ssl_starttls_and_password_redaction(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    import smtplib

    smtp_pass = "SuperSecretMailPass!99"
    ch = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "EmailCh",
            "channel_type": "email",
            "config": {
                "smtp_host": "smtp.example.com",
                "smtp_port": 465,
                "smtp_user": "bot@example.com",
                "smtp_pass": smtp_pass,
                "to_email": "user@example.com",
                "use_ssl": True,
            },
        },
    ).json()["data"]

    events: list[tuple] = []

    class FakeSMTPSSL:
        def __init__(self, host, port, timeout=None):
            events.append(("ssl_init", host, port, timeout))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, password):
            events.append(("ssl_login", user, password))

        def send_message(self, msg):
            events.append(("ssl_send", msg["Subject"], msg["From"], msg["To"]))

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    r_ssl = client.post(f"/api/v1/notifications/channels/{ch['id']}/test", headers=auth_headers)
    assert r_ssl.status_code == 200
    assert r_ssl.json()["data"]["ok"] is True
    assert ("ssl_login", "bot@example.com", smtp_pass) in events
    assert ("ssl_send", "Worklog 通知测试", "bot@example.com", "user@example.com") in events

    # Switch to STARTTLS
    client.put(
        f"/api/v1/notifications/channels/{ch['id']}",
        headers=auth_headers,
        json={
            "config": {
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "smtp_user": "bot@example.com",
                "to_email": "user@example.com",
                "use_ssl": False,
            }
        },
    )

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            events.append(("smtp_init", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            events.append(("smtp_starttls",))

        def login(self, user, password):
            events.append(("smtp_login", user, password))

        def send_message(self, msg):
            events.append(("smtp_send", msg["To"]))

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    r_tls = client.post(f"/api/v1/notifications/channels/{ch['id']}/test", headers=auth_headers)
    assert r_tls.status_code == 200
    assert r_tls.json()["data"]["ok"] is True
    assert ("smtp_starttls",) in events
    assert ("smtp_login", "bot@example.com", smtp_pass) in events

    # Failure redacts smtp_pass in response and logs
    class FailingSMTP(FakeSMTP):
        def login(self, user, password):
            raise RuntimeError(f"535 Authentication failed with password={password}")

    monkeypatch.setattr(smtplib, "SMTP", FailingSMTP)
    r_fail = client.post(f"/api/v1/notifications/channels/{ch['id']}/test", headers=auth_headers)
    assert r_fail.status_code == 200
    assert r_fail.json()["data"]["ok"] is False
    assert smtp_pass not in r_fail.text
    assert "***" in r_fail.json()["data"]["message"]

    logs = client.get("/api/v1/notifications/logs", headers=auth_headers)
    assert smtp_pass not in logs.text


def test_notification_schedule_idempotency_and_overdue_skip(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import httpx

    from app.services.notification_service import NotificationService

    # Default schedule
    sched = client.get("/api/v1/notifications/schedule", headers=auth_headers)
    assert sched.status_code == 200
    assert sched.json()["data"]["daily_summary_time"] == "21:00"
    assert sched.json()["data"]["overdue_reminder_time"] == "09:30"
    assert sched.json()["data"]["daily_summary_enabled"] is False
    assert sched.json()["data"]["overdue_reminder_enabled"] is False

    # Invalid HH:MM rejected
    bad_sched = client.put(
        "/api/v1/notifications/schedule",
        headers=auth_headers,
        json={
            "daily_summary_enabled": True,
            "daily_summary_time": "25:99",
            "overdue_reminder_enabled": True,
            "overdue_reminder_time": "09:30",
        },
    )
    assert bad_sched.status_code == 422
    assert bad_sched.json()["code"] == "E-3001"

    # Enable schedules
    upd_sched = client.put(
        "/api/v1/notifications/schedule",
        headers=auth_headers,
        json={
            "daily_summary_enabled": True,
            "daily_summary_time": "21:00",
            "overdue_reminder_enabled": True,
            "overdue_reminder_time": "09:30",
        },
    )
    assert upd_sched.status_code == 200

    client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "SchedHook",
            "channel_type": "webhook",
            "config": {"webhook_url": "https://hooks.example.com/sched"},
        },
    )

    sent_payloads: list[dict] = []

    def mock_post(url: str, **kwargs):
        import json

        sent_payloads.append(json.loads(kwargs["content"].decode("utf-8")))
        return _fake_http_response(200, {"ok": True})

    monkeypatch.setattr(httpx, "post", mock_post)

    svc = NotificationService(client.app.state.db, client.app.state.settings)
    tz = ZoneInfo("Asia/Shanghai")

    # 1. No overdue/today tasks on 2026-11-30 09:30 -> skip sending noise, still record date
    svc.run_pending_schedules(now_override=datetime(2026, 11, 30, 9, 30, tzinfo=tz))
    assert len(sent_payloads) == 0
    s_after_skip = client.get("/api/v1/notifications/schedule", headers=auth_headers).json()["data"]
    assert s_after_skip["last_overdue_push_date"] == "2026-11-30"

    # 2. Add overdue task (2026-11-29) and today-due task (2026-12-01), run on 2026-12-01 09:30
    client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "逾期任务A", "priority": "P0", "due_date": "2026-11-29"},
    )
    client.post(
        "/api/v1/tasks",
        headers=auth_headers,
        json={"title": "今日到期任务B", "priority": "P1", "due_date": "2026-12-01"},
    )

    svc.run_pending_schedules(now_override=datetime(2026, 12, 1, 9, 30, tzinfo=tz))
    assert len(sent_payloads) == 1
    assert sent_payloads[0]["event"] == "overdue_reminder"
    assert "逾期任务A" in sent_payloads[0]["markdown"]
    assert "今日到期任务B" in sent_payloads[0]["markdown"]

    # Second call same minute & same day is idempotent (skipped)
    svc.run_pending_schedules(now_override=datetime(2026, 12, 1, 9, 30, tzinfo=tz))
    assert len(sent_payloads) == 1

    # 3. Daily summary at 2026-12-01 21:00 fires once, second call skips
    svc.run_pending_schedules(now_override=datetime(2026, 12, 1, 21, 0, tzinfo=tz))
    assert len(sent_payloads) == 2
    assert sent_payloads[1]["event"] == "daily_summary"

    svc.run_pending_schedules(now_override=datetime(2026, 12, 1, 21, 0, tzinfo=tz))
    assert len(sent_payloads) == 2

    # 4. Manual trigger overdue_reminder always sends even if already pushed today
    trig = client.post(
        "/api/v1/notifications/trigger",
        headers=auth_headers,
        json={"event_type": "overdue_reminder"},
    )
    assert trig.status_code == 200
    assert trig.json()["data"]["sent_count"] == 1
    assert len(sent_payloads) == 3


def test_notifications_survive_rebuild_index(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    import httpx

    ch = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "SurviveHook",
            "channel_type": "webhook",
            "config": {"webhook_url": "https://hooks.example.com/keep", "secret": "keep-secret"},
        },
    ).json()["data"]

    client.put(
        "/api/v1/notifications/schedule",
        headers=auth_headers,
        json={
            "daily_summary_enabled": True,
            "daily_summary_time": "20:45",
            "overdue_reminder_enabled": False,
            "overdue_reminder_time": "09:30",
        },
    )

    monkeypatch.setattr(httpx, "post", lambda url, **kwargs: _fake_http_response(200, {"ok": True}))
    client.post(f"/api/v1/notifications/channels/{ch['id']}/test", headers=auth_headers)

    rebuild = client.post("/api/v1/backup/rebuild-index", headers=auth_headers)
    assert rebuild.status_code == 200

    channels = client.get("/api/v1/notifications/channels", headers=auth_headers).json()["data"]["items"]
    assert any(item["id"] == ch["id"] and item["config"]["secret_configured"] is True for item in channels)

    sched = client.get("/api/v1/notifications/schedule", headers=auth_headers).json()["data"]
    assert sched["daily_summary_enabled"] is True
    assert sched["daily_summary_time"] == "20:45"

    logs = client.get("/api/v1/notifications/logs", headers=auth_headers).json()["data"]["items"]
    assert any(log["channel_id"] == ch["id"] and log["event_type"] == "test" for log in logs)


def test_token_permanent_delete_and_inactive_cleanup(
    client: TestClient, auth_headers: dict[str, str]
):
    tok_keep = _create_ingest_token(client, auth_headers, name="KeepActive")
    tok_del = _create_ingest_token(client, auth_headers, name="PermanentDel")
    tok_rev = _create_ingest_token(client, auth_headers, name="RevokedOne")
    tok_exp = _create_ingest_token(client, auth_headers, name="ExpiredOne", expires_days=1)

    # Permanent delete removes record completely even before revoke
    d_perm = client.delete(
        f"/api/v1/tokens/{tok_del['id']}?permanent=true",
        headers=auth_headers,
    )
    assert d_perm.status_code == 200
    assert d_perm.json()["data"]["deleted"] is True

    # Revoke one + expire one
    assert client.delete(f"/api/v1/tokens/{tok_rev['id']}", headers=auth_headers).status_code == 200
    with client.app.state.db.transaction() as conn:
        conn.execute(
            "UPDATE api_tokens SET expires_at = ? WHERE id = ?",
            ("2020-01-01T00:00:00+00:00", tok_exp["id"]),
        )

    # Cleanup inactive removes revoked & expired while preserving active token
    clr = client.delete("/api/v1/tokens/inactive", headers=auth_headers)
    assert clr.status_code == 200
    assert clr.json()["data"]["removed"] == 2

    remaining_ids = {t["id"] for t in client.get("/api/v1/tokens", headers=auth_headers).json()["data"]["items"]}
    assert tok_keep["id"] in remaining_ids
    assert tok_del["id"] not in remaining_ids
    assert tok_rev["id"] not in remaining_ids
    assert tok_exp["id"] not in remaining_ids


def test_notification_logs_clear(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    import httpx

    ch = client.post(
        "/api/v1/notifications/channels",
        headers=auth_headers,
        json={
            "name": "ClearLogsHook",
            "channel_type": "webhook",
            "config": {"webhook_url": "https://hooks.example.com/logs"},
        },
    ).json()["data"]
    monkeypatch.setattr(httpx, "post", lambda url, **kwargs: _fake_http_response(200, {"ok": True}))
    client.post(f"/api/v1/notifications/channels/{ch['id']}/test", headers=auth_headers)

    before = client.get("/api/v1/notifications/logs", headers=auth_headers).json()["data"]["items"]
    assert len(before) >= 1

    clr = client.delete("/api/v1/notifications/logs", headers=auth_headers)
    assert clr.status_code == 200
    assert clr.json()["data"]["removed"] >= 1

    after = client.get("/api/v1/notifications/logs", headers=auth_headers).json()["data"]["items"]
    assert after == []


def test_inactive_cleanup_low_limit_and_rollback():
    from app.repositories.token_repo import TokenRepo
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE api_tokens (id TEXT PRIMARY KEY, expires_at TEXT, revoked_at TEXT)")
        with conn:
            conn.executemany("INSERT INTO api_tokens VALUES (?, NULL, 'revoked')", [(str(i),) for i in range(1200)])
            conn.execute("INSERT INTO api_tokens VALUES ('active', NULL, NULL)")
            conn.execute("INSERT INTO api_tokens VALUES ('expired', '2000-01-01', NULL)")
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 32)
        conn.execute("""CREATE TRIGGER reject_delete BEFORE DELETE ON api_tokens
                        WHEN (SELECT count(*) FROM api_tokens) < 1100
                        BEGIN SELECT RAISE(ABORT, 'rollback test'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="rollback test"), conn:
            TokenRepo.delete_inactive_tokens(conn)
        assert conn.execute("SELECT count(*) FROM api_tokens").fetchone()[0] == 1202
        conn.execute("DROP TRIGGER reject_delete")
        with conn:
            assert TokenRepo.delete_inactive_tokens(conn) == 1201
            assert TokenRepo.delete_inactive_tokens(conn) == 0
        assert [r["id"] for r in conn.execute("SELECT id FROM api_tokens")] == ["active"]
