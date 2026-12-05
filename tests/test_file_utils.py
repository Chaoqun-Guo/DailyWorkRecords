import pytest
from pathlib import Path
from app.exceptions import AppError
from app.utils.file_utils import safe_join, atomic_write_text, atomic_write_bytes
from app.utils.security_utils import hash_password, verify_password, validate_attachment, mask_secret
from app.utils.time_utils import now_iso, today_str


def test_safe_join_allows_valid_relative_path(tmp_path: Path):
    target = safe_join(tmp_path, "records", "2026-11-30", "abc.md")
    assert target == (tmp_path / "records" / "2026-11-30" / "abc.md").resolve()


def test_safe_join_blocks_traversal(tmp_path: Path):
    with pytest.raises(AppError) as exc:
        safe_join(tmp_path, "..", "etc", "passwd")
    assert exc.value.code == "E-4003"
    assert exc.value.status_code == 403


def test_safe_join_blocks_absolute_escape(tmp_path: Path):
    with pytest.raises(AppError) as exc:
        safe_join(tmp_path, "/etc/passwd")
    assert exc.value.code == "E-4003"


def test_atomic_write_text_and_bytes_leave_no_tmp(tmp_path: Path):
    target = tmp_path / "nested" / "note.md"
    atomic_write_text(target, "# Hello 世界\n")
    assert target.read_text(encoding="utf-8") == "# Hello 世界\n"
    assert list(target.parent.glob("*.tmp*")) == []

    bin_target = tmp_path / "bin" / "data.bin"
    atomic_write_bytes(bin_target, b"\x89PNG\r\n\x1a\n1234")
    assert bin_target.read_bytes() == b"\x89PNG\r\n\x1a\n1234"
    assert list(bin_target.parent.glob("*.tmp*")) == []


def test_password_hash_and_verify():
    h = hash_password("secret123")
    assert h != "secret123"
    assert verify_password("secret123", h) is True
    assert verify_password("wrong", h) is False


def test_validate_attachment_magic_bytes_and_limits():
    png_header = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    ext, mime = validate_attachment("screenshot.PNG", "image/png", png_header, 1024 * 1024)
    assert ext == ".png"
    assert mime == "image/png"

    # Reject executable
    with pytest.raises(AppError) as exc_exe:
        validate_attachment("evil.exe", "application/octet-stream", b"MZ\x90\x00", 1024)
    assert exc_exe.value.code == "E-4001"

    # Reject spoofed PNG magic bytes
    with pytest.raises(AppError) as exc_spoof:
        validate_attachment("fake.png", "image/png", b"NOT_A_PNG_HEADER", 1024)
    assert exc_spoof.value.code == "E-4001"

    # Reject oversized
    with pytest.raises(AppError) as exc_size:
        validate_attachment("big.txt", "text/plain", b"a" * 200, 100)
    assert exc_size.value.code == "E-4002"
    assert exc_size.value.status_code == 413


def test_mask_secret():
    assert mask_secret("") == ""
    assert mask_secret("my-secret-password") == "●●●●●"


def test_time_utils_format():
    iso = now_iso("Asia/Shanghai")
    assert "+08:00" in iso
    day = today_str("Asia/Shanghai")
    assert len(day) == 10 and day[4] == "-" and day[7] == "-"
