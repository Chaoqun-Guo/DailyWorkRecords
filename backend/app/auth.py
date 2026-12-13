"""Single-user JWT authentication and password management."""

from __future__ import annotations

import hmac
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import Depends, Header, Query, Request

from app.config import Settings, get_settings
from app.database import Database, get_db
from app.exceptions import AppError
from app.repositories.token_repo import TokenRepo, is_token_expired
from app.utils.security_utils import hash_api_token, hash_password, verify_password
from app.utils.time_utils import now_iso

logger = logging.getLogger("worklog.auth")

TOKEN_EXPIRE_SECONDS = 7 * 24 * 3600
ALGORITHM = "HS256"


def ensure_auth_initialized(db: Database, settings: Settings) -> None:
    """Ensure admin_password_hash and token_version exist in app_config."""
    try:
        with db.read_conn() as conn:
            row = conn.execute(
                "SELECT value FROM app_config WHERE key = 'admin_password_hash'"
            ).fetchone()
            ver_row = conn.execute(
                "SELECT value FROM app_config WHERE key = 'token_version'"
            ).fetchone()
        if row is not None and ver_row is not None:
            return
    except sqlite3.OperationalError:
        pass

    with db.transaction() as conn:
        row = conn.execute(
            "SELECT value FROM app_config WHERE key = 'admin_password_hash'"
        ).fetchone()
        if row is None:
            pw_hash = hash_password(settings.worklog_admin_password)
            conn.execute(
                "INSERT INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                ("admin_password_hash", pw_hash, now_iso(settings.tz)),
            )

        ver_row = conn.execute(
            "SELECT value FROM app_config WHERE key = 'token_version'"
        ).fetchone()
        if ver_row is None:
            conn.execute(
                "INSERT INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
                ("token_version", "1", now_iso(settings.tz)),
            )


def get_token_version(db: Database) -> int:
    try:
        with db.read_conn() as conn:
            row = conn.execute("SELECT value FROM app_config WHERE key = 'token_version'").fetchone()
            return int(row["value"]) if row else 1
    except sqlite3.OperationalError:
        # Handle wiped/corrupted SQLite DB so rebuild-index endpoint can recover
        return 1


def create_access_token(settings: Settings, token_version: int) -> tuple[str, int]:
    now_utc = datetime.now(timezone.utc)
    exp = now_utc + timedelta(seconds=TOKEN_EXPIRE_SECONDS)
    payload = {
        "sub": "owner",
        "ver": token_version,
        "iat": int(now_utc.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, settings.worklog_secret_key, algorithm=ALGORITHM)
    return token, TOKEN_EXPIRE_SECONDS


def authenticate_user(db: Database, settings: Settings, password: str) -> tuple[str, int]:
    ensure_auth_initialized(db, settings)
    with db.read_conn() as conn:
        row = conn.execute(
            "SELECT value FROM app_config WHERE key = 'admin_password_hash'"
        ).fetchone()
        ver_row = conn.execute(
            "SELECT value FROM app_config WHERE key = 'token_version'"
        ).fetchone()
    if row is None or not verify_password(password, row["value"]):
        logger.warning("Failed login attempt", extra={"data": {"action": "login_failed"}})
        raise AppError("E-1003", "登录密码错误", status_code=401)
    ver = int(ver_row["value"]) if ver_row else 1
    logger.info("User logged in", extra={"data": {"action": "login_success"}})
    return create_access_token(settings, ver)


def invalidate_tokens(db: Database, settings: Settings) -> int:
    with db.transaction() as conn:
        row = conn.execute("SELECT value FROM app_config WHERE key = 'token_version'").fetchone()
        new_ver = (int(row["value"]) if row else 1) + 1
        conn.execute(
            "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
            ("token_version", str(new_ver), now_iso(settings.tz)),
        )
        return new_ver


def verify_admin_password(db: Database, settings: Settings, password: str) -> bool:
    """Verify the admin password for high-risk confirmations without issuing or rotating tokens."""
    ensure_auth_initialized(db, settings)
    with db.read_conn() as conn:
        row = conn.execute(
            "SELECT value FROM app_config WHERE key = 'admin_password_hash'"
        ).fetchone()
    if row is None or not verify_password(password, row["value"]):
        logger.warning(
            "High-risk admin password verification failed",
            extra={"data": {"action": "verify_password_failed"}},
        )
        raise AppError("E-1004", "管理员密码校验失败", status_code=400)
    return True


def change_admin_password(
    db: Database, settings: Settings, old_password: str, new_password: str
) -> None:
    ensure_auth_initialized(db, settings)
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT value FROM app_config WHERE key = 'admin_password_hash'"
        ).fetchone()
        if row is None or not verify_password(old_password, row["value"]):
            raise AppError("E-1004", "旧密码校验失败", status_code=400)
        new_hash = hash_password(new_password)
        ts = now_iso(settings.tz)
        conn.execute(
            "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
            ("admin_password_hash", new_hash, ts),
        )
        ver_row = conn.execute(
            "SELECT value FROM app_config WHERE key = 'token_version'"
        ).fetchone()
        new_ver = (int(ver_row["value"]) if ver_row else 1) + 1
        conn.execute(
            "INSERT OR REPLACE INTO app_config (key, value, updated_at) VALUES (?, ?, ?)",
            ("token_version", str(new_ver), ts),
        )
    logger.info("Admin password changed", extra={"data": {"action": "change_password"}})


def _extract_bearer_token(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


def _decode_and_verify_jwt(raw_token: str, settings: Settings, db: Database) -> dict[str, Any]:
    """Decode JWT and verify signature, expiration, and current token_version."""
    try:
        payload = jwt.decode(raw_token, settings.worklog_secret_key, algorithms=[ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise AppError("E-1002", "Token 已过期，请重新登录", status_code=401) from exc
    except jwt.PyJWTError as exc:
        raise AppError("E-1001", "无效的认证凭据", status_code=401, detail=str(exc)) from exc

    current_ver = get_token_version(db)
    if payload.get("ver") != current_ver:
        raise AppError("E-1002", "会话已失效，请重新登录", status_code=401)

    return payload


def require_auth(
    request: Request,
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Validate Bearer JWT or query token and verify token_version."""
    settings: Settings = request.app.state.settings
    raw_token = _extract_bearer_token(authorization)
    if not raw_token and token:
        raw_token = token.strip() or None

    if not raw_token:
        raise AppError("E-1001", "未提供认证凭据", status_code=401)

    return _decode_and_verify_jwt(raw_token, settings, db)


def parse_token_scopes(scope_val: str | None) -> set[str]:
    """Parse comma- or space-separated token scopes into a normalized set."""
    if not scope_val:
        return set()
    return {tok.strip() for tok in scope_val.replace(" ", ",").split(",") if tok.strip()}


def authenticate_scoped_token(
    request: Request,
    db: Database,
    raw_token: str | None,
    accepted_scopes: set[str],
) -> dict[str, Any]:
    """Validate an admin JWT or a scoped wl_ API token against required scopes."""
    settings: Settings = request.app.state.settings
    if not raw_token:
        raise AppError("E-1001", "未提供认证凭据", status_code=401)

    if raw_token.startswith("wl_"):
        token_hash = hash_api_token(raw_token)
        with db.read_conn() as conn:
            row = TokenRepo.get_by_hash(conn, token_hash)
        if (
            row is None
            or not hmac.compare_digest(row["token_hash"], token_hash)
            or row.get("revoked_at")
            or is_token_expired(row.get("expires_at"))
        ):
            raise AppError("E-1002", "API Token 无效或已过期", status_code=401)

        token_scopes = parse_token_scopes(row.get("scope"))
        if accepted_scopes and "*" not in token_scopes and not (token_scopes & accepted_scopes):
            raise AppError("E-1003", "API Token 缺少所需权限 Scope", status_code=403)

        with db.transaction() as conn:
            TokenRepo.touch_last_used(conn, row["id"], now_iso(settings.tz))
        return {
            "sub": f"token:{row['id']}",
            "scope": row.get("scope") or "",
            "scopes": sorted(token_scopes),
            "token_id": row["id"],
            "is_admin": False,
        }

    claims = _decode_and_verify_jwt(raw_token, settings, db)
    return {**claims, "scopes": ["*"], "is_admin": True}


def require_scoped_auth(*accepted_scopes: str):
    """FastAPI dependency factory allowing admin JWT or wl_ token with any accepted scope."""
    scope_set = set(accepted_scopes)

    def _dep(
        request: Request,
        authorization: str | None = Header(default=None),
        x_worklog_token: str | None = Header(default=None, alias="X-Worklog-Token"),
        db: Database = Depends(get_db),
    ) -> dict[str, Any]:
        raw_token = (x_worklog_token or "").strip() or _extract_bearer_token(authorization)
        return authenticate_scoped_token(request, db, raw_token, scope_set)

    return _dep


def require_ingest_auth(
    request: Request,
    authorization: str | None = Header(default=None),
    x_worklog_token: str | None = Header(default=None, alias="X-Worklog-Token"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    """Validate scoped wl_ API token (ingest:write) or admin JWT for ingest."""
    raw_token = (x_worklog_token or "").strip() or _extract_bearer_token(authorization)
    return authenticate_scoped_token(request, db, raw_token, {"ingest:write"})
