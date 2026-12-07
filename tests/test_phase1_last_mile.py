from __future__ import annotations

import io
import json
import sys
import types
import zipfile
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def _make_zip_bytes(entries: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            raw = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, raw)
    return buf.getvalue()


def test_zip_hot_install_scheduler_monitor_and_uninstall(
    client: TestClient, auth_headers: dict[str, str], isolated_env: dict[str, Path]
):
    # 1. Reject path traversal / bad manifest / builtin overwrite
    bad_zip = _make_zip_bytes({"../evil/plugin.json": "{}"})
    r_bad = client.post(
        "/api/v1/plugins/install-zip",
        headers=auth_headers,
        files={"file": ("evil.zip", bad_zip, "application/zip")},
    )
    assert r_bad.status_code == 400
    assert r_bad.json()["code"] == "E-4003"

    builtin_zip = _make_zip_bytes(
        {
            "web-clipper/plugin.json": json.dumps({"id": "web-clipper", "name": "Hijack", "version": "9.9.9"}),
        }
    )
    r_builtin = client.post(
        "/api/v1/plugins/install-zip",
        headers=auth_headers,
        files={"file": ("web-clipper.zip", builtin_zip, "application/zip")},
    )
    assert r_builtin.status_code == 403
    assert r_builtin.json()["code"] == "E-4003"

    # Built-in plugins can also be uninstalled and restored cleanly
    del_builtin = client.delete("/api/v1/plugins/web-clipper", headers=auth_headers)
    assert del_builtin.status_code == 200
    assert del_builtin.json()["data"]["uninstalled"] is True
    assert client.post("/api/v1/plugins/web-clipper/restore", headers=auth_headers).status_code == 200

    # 2. Scaffold ZIP from plugin-scaffold with scheduler:register -> hot-install without restart
    spec_payload = {
        "plugin_id": "hot-sched-demo",
        "name": "热装定时示例",
        "permissions": ["scheduler:register", "records:read"],
        "include_backend": True,
        "include_frontend": True,
        "include_route": True,
        "include_widget": False,
        "include_tests": False,
    }
    zresp = client.post("/api/v1/plugins/plugin-scaffold/download-zip", headers=auth_headers, json=spec_payload)
    assert zresp.status_code == 200

    inst = client.post(
        "/api/v1/plugins/install-zip",
        headers=auth_headers,
        files={"file": ("hot-sched-demo.zip", zresp.content, "application/zip")},
        data={"overwrite": "true"},
    )
    assert inst.status_code == 201
    idata = inst.json()["data"]
    assert idata["source"] == "custom"
    assert idata["removable"] is True
    assert idata["enabled"] is True

    # Immediately accessible without restart (backend API + frontend ESM static route)
    assert client.get("/api/v1/plugins/hot-sched-demo/info", headers=auth_headers).status_code == 200
    act = client.post("/api/v1/plugins/hot-sched-demo/action", headers=auth_headers, json={"note": "hot"})
    assert act.status_code == 200
    assert act.json()["data"]["state"]["runs"] == 1
    assert client.get("/plugins/hot-sched-demo/frontend/index.js").status_code == 200

    # Scheduler monitor lists job, manual trigger runs it, and logs capture execution
    jobs = client.get("/api/v1/plugins/scheduler/jobs", headers=auth_headers)
    assert jobs.status_code == 200
    assert any(j["plugin_id"] == "hot-sched-demo" for j in jobs.json()["data"]["items"])

    run_now = client.post("/api/v1/plugins/scheduler/jobs/hot-sched-demo/run", headers=auth_headers)
    assert run_now.status_code == 200
    assert run_now.json()["data"]["status"] == "ok"

    logs = client.get("/api/v1/plugins/scheduler/logs", headers=auth_headers)
    assert logs.status_code == 200
    assert any(lg["plugin_id"] == "hot-sched-demo" and lg["trigger"] == "manual" for lg in logs.json()["data"]["items"])

    # Integrity check ignores data/custom_plugins/
    assert client.get("/api/v1/system/integrity-check", headers=auth_headers).json()["data"]["is_consistent"] is True

    # Uninstall custom plugin cleanly -> routes & static assets return 404
    uninst = client.delete("/api/v1/plugins/hot-sched-demo", headers=auth_headers)
    assert uninst.status_code == 200
    assert uninst.json()["data"]["uninstalled"] is True
    assert client.get("/plugins/hot-sched-demo/frontend/index.js").status_code == 404
    assert client.get("/api/v1/plugins/hot-sched-demo/info", headers=auth_headers).status_code == 404


def test_doc_importer_tounicode_cmap_pdf_and_ocr_tesseract_fallback(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    # FlateDecode PDF with ToUnicode CMap mapping 0001 -> 中, 0002 -> 文
    cmap_src = (
        b"/CIDInit /ProcSet findresource begin\n"
        b"begincmap\n"
        b"2 beginbfchar\n"
        b"<0001> <4E2D>\n"
        b"<0002> <6587>\n"
        b"endbfchar\n"
        b"endcmap\n"
    )
    content_src = b"BT /F1 12 Tf <00010002> Tj ET"
    c1 = zlib.compress(cmap_src)
    c2 = zlib.compress(content_src)
    pdf_bytes = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Length " + str(len(c1)).encode() + b" /Filter /FlateDecode >>\nstream\n" + c1 + b"\nendstream\nendobj\n"
        b"2 0 obj << /Length " + str(len(c2)).encode() + b" /Filter /FlateDecode >>\nstream\n" + c2 + b"\nendstream\nendobj\n%%EOF"
    )
    res_pdf = client.post(
        "/api/v1/plugins/doc-importer/parse",
        headers=auth_headers,
        files={"file": ("cjk.pdf", pdf_bytes, "application/pdf")},
        data={"split_mode": "whole"},
    )
    assert res_pdf.status_code == 200
    assert "中文" in res_pdf.json()["data"]["sections"][0]["content"]

    # OCR Clipper local tesseract fallback when Vision API unconfigured
    mod = sys.modules["worklog_plugin_ocr_clipper"]
    monkeypatch.setattr(mod.shutil, "which", lambda exe: "/usr/bin/tesseract" if exe == "tesseract" else None)
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *args, **kwargs: types.SimpleNamespace(returncode=0, stdout="本地 Tesseract 识别文本", stderr=""),
    )
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 24
    ext = client.post(
        "/api/v1/plugins/ocr-clipper/extract",
        headers=auth_headers,
        files={"file": ("local_ocr.png", png_bytes, "image/png")},
        data={"use_ai": "false"},
    )
    assert ext.status_code == 200
    assert ext.json()["data"]["ocr_used"] is True
    assert "本地 Tesseract 识别文本" in ext.json()["data"]["markdown"]


def test_frontend_last_mile_wiring_served(client: TestClient):
    checks = {
        "/js/plugin-loader.js": ["mountEntityActions", "pluginEntityAction"],
        "/js/router.js": ["worklog_post_login_hash"],
        "/js/pages/login.js": ["worklog_post_login_hash"],
        "/js/pages/notes.js": ["mountEntityActions", "det-plugin-actions"],
        "/js/pages/knowledge.js": ["mountEntityActions", "ka-plugin-actions"],
        "/js/pages/problems.js": ["mountEntityActions", "pd-plugin-actions"],
        "/js/pages/reports.js": ["mountEntityActions", "rd-plugin-actions"],
        "/js/pages/projects.js": ["mountEntityActions", "ph-plugin-actions"],
        "/js/pages/settings.js": ["plugin-zip-input", "plugin-sched-btn", "data-uninstall-plugin"],
        "/plugins/web-clipper/frontend/index.js": ["wc-bookmarklet-link", "wc-copy-bookmarklet"],
        "/plugins/semantic-linker/frontend/index.js": ["registerEntityAction"],
        "/plugins/slide-brief-exporter/frontend/index.js": ["registerEntityAction", "report_id"],
        "/plugins/problem-pattern-miner/frontend/index.js": ["registerEntityAction"],
        "/plugins/project-retro-aggregator/frontend/index.js": ["registerEntityAction"],
        "/plugins/plugin-scaffold/frontend/index.js": ["sc-install-btn", "/plugins/install-zip"],
    }
    for path, needles in checks.items():
        resp = client.get(path)
        assert resp.status_code == 200
        for needle in needles:
            assert needle in resp.text, f"{needle} missing in {path}"
