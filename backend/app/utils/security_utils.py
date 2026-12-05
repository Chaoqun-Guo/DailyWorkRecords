"""Security helpers: password hashing, credential masking, attachment validation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from pathlib import Path

from app.exceptions import AppError

ALLOWED_ATTACHMENT_MIMES: dict[str, set[str]] = {
    ".png": {"image/png"},
    ".jpg": {"image/jpeg"},
    ".jpeg": {"image/jpeg"},
    ".webp": {"image/webp"},
    ".gif": {"image/gif"},
    ".pdf": {"application/pdf"},
    ".txt": {"text/plain"},
    ".md": {"text/markdown", "text/plain", "application/octet-stream"},
}

DEFAULT_MIME_BY_EXT: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
}


def hash_password(password: str) -> str:
    """Hash password with PBKDF2-HMAC-SHA256 and random 16-byte salt."""
    salt = os.urandom(16)
    iterations = 200_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify plaintext password against stored PBKDF2 hash in constant time."""
    try:
        algo, iter_s, salt_hex, hash_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except Exception:
        return False

    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def mask_secret(value: str) -> str:
    """Return masked placeholder if value is non-empty."""
    return "●●●●●" if value else ""


def hash_api_token(raw_token: str) -> str:
    """Return lowercase SHA-256 hex digest of a raw API token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _derive_secret_keys(master_key: str) -> tuple[bytes, bytes]:
    """Derive independent encryption and MAC keys from master_key via domain separation."""
    key_bytes = master_key.encode("utf-8")
    enc_key = hashlib.sha256(b"enc:" + key_bytes).digest()
    mac_key = hashlib.sha256(b"mac:" + key_bytes).digest()
    return enc_key, mac_key


def _xor_keystream(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    """XOR data with SHA-256 counter-mode keystream blocks."""
    out = bytearray(len(data))
    for offset in range(0, len(data), 32):
        counter = offset // 32
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk = data[offset : offset + 32]
        for idx, b in enumerate(chunk):
            out[offset + idx] = b ^ block[idx]
    return bytes(out)


def encrypt_secret(plaintext: str, master_key: str) -> str:
    """Encrypt plaintext secret using authenticated SHA-256 CTR + HMAC-SHA256."""
    if not plaintext:
        return ""
    enc_key, mac_key = _derive_secret_keys(master_key)
    nonce = os.urandom(16)
    ciphertext = _xor_keystream(enc_key, nonce, plaintext.encode("utf-8"))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    encoded = base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")
    return f"enc_v1${encoded}"


def decrypt_secret(stored: str, master_key: str) -> str:
    """Verify MAC and decrypt secret produced by encrypt_secret."""
    if not stored:
        return ""
    if not stored.startswith("enc_v1$"):
        raise ValueError("Invalid encrypted secret")
    payload = stored[len("enc_v1$") :]
    try:
        blob = base64.urlsafe_b64decode(payload.encode("ascii"))
    except Exception as exc:
        raise ValueError("Invalid encrypted secret") from exc
    if len(blob) < 16 + 32:
        raise ValueError("Invalid encrypted secret")

    nonce = blob[:16]
    tag = blob[-32:]
    ciphertext = blob[16:-32]
    enc_key, mac_key = _derive_secret_keys(master_key)
    expected_tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(expected_tag, tag):
        raise ValueError("Invalid encrypted secret")

    plaintext_bytes = _xor_keystream(enc_key, nonce, ciphertext)
    try:
        return plaintext_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Invalid encrypted secret") from exc


def _check_magic_bytes(ext: str, data: bytes) -> bool:
    if ext == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in {".jpg", ".jpeg"}:
        return data.startswith(b"\xff\xd8\xff")
    if ext == ".gif":
        return data.startswith(b"GIF87a") or data.startswith(b"GIF89a")
    if ext == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if ext == ".pdf":
        return data.startswith(b"%PDF-")
    if ext in {".txt", ".md"}:
        if b"\x00" in data[:1024]:
            return False
        try:
            data.decode("utf-8")
            return True
        except UnicodeDecodeError:
            return False
    return False


def validate_attachment(
    filename: str,
    content_type: str | None,
    data: bytes,
    max_size: int,
) -> tuple[str, str]:
    """Validate uploaded attachment size, extension, MIME, and magic bytes."""
    if len(data) > max_size:
        raise AppError(
            "E-4002",
            f"附件大小超出上限（最大 {max_size} 字节）",
            status_code=413,
            detail=f"size={len(data)}",
        )

    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_ATTACHMENT_MIMES:
        raise AppError(
            "E-4001",
            f"不支持的附件扩展名: {ext or '无'}",
            status_code=400,
            detail=filename,
        )

    normalized_ct = (content_type or "").split(";")[0].strip().lower()
    if normalized_ct and normalized_ct not in ALLOWED_ATTACHMENT_MIMES[ext]:
        raise AppError(
            "E-4001",
            f"附件 MIME 类型不匹配: {normalized_ct}",
            status_code=400,
            detail=f"ext={ext}, content_type={normalized_ct}",
        )

    if not _check_magic_bytes(ext, data):
        raise AppError(
            "E-4001",
            "文件内容签名与扩展名不匹配或包含非法二进制内容",
            status_code=400,
            detail=f"ext={ext}",
        )

    return ext, DEFAULT_MIME_BY_EXT[ext]
