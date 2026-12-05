from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import reset_settings_cache

REPO_ROOT = Path(__file__).resolve().parent.parent
GEN_PATH = REPO_ROOT / "plugins" / "plugin-scaffold" / "backend" / "generator.py"
CLI_PATH = REPO_ROOT / "scripts" / "new_plugin.py"


def _load_gen():
    spec = importlib.util.spec_from_file_location("test_scaffold_gen", GEN_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_cli():
    spec = importlib.util.spec_from_file_location("test_scaffold_cli", CLI_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------- Unit tests: validation, presets, compilation & XSS hardening ----------------


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"plugin_id": "InvalidUpper", "name": "Demo"},
        {"plugin_id": "../escape", "name": "Demo"},
        {"plugin_id": "all", "name": "Demo"},
        {"plugin_id": "valid-id", "name": ""},
        {"plugin_id": "valid-id", "name": "Demo", "include_backend": False, "include_frontend": False},
        {"plugin_id": "valid-id", "name": "Demo", "route_path": "settings"},
        {"plugin_id": "valid-id", "name": "Demo", "permissions": ["unknown:perm"]},
        {
            "plugin_id": "valid-id",
            "name": "Demo",
            "settings_schema": [{"key": "123bad", "label": "X", "type": "string"}],
        },
        {
            "plugin_id": "valid-id",
            "name": "Demo",
            "settings_schema": [{"key": "mode", "label": "Mode", "type": "select", "options": []}],
        },
        {
            "plugin_id": "valid-id",
            "name": "Demo",
            "settings_schema": [
                {"key": "dup", "label": "A", "type": "string"},
                {"key": "dup", "label": "B", "type": "string"},
            ],
        },
    ],
)
def test_scaffold_validation_rejects_invalid_specs(bad_payload: dict):
    gen = _load_gen()
    with pytest.raises(gen.ScaffoldValidationError):
        gen.validate_scaffold_spec(bad_payload)


def test_generated_python_and_js_pass_syntax_and_escape_metacharacters(tmp_path: Path):
    gen = _load_gen()
    # Special characters (backticks, ${}, HTML tags, quotes) must never break JS/Python syntax
    tricky_name = 'Tool `1` ${alert(1)} "<tag>"'
    for preset_key, preset in gen.PRESETS.items():
        pid = f"preset-{preset_key}"
        spec = gen.validate_scaffold_spec(
            {
                "plugin_id": pid,
                "name": tricky_name,
                "description": 'Desc `${evil}` <img onerror=1>',
                "include_backend": preset["include_backend"],
                "include_frontend": preset["include_frontend"],
                "include_route": preset["include_route"],
                "include_widget": preset["include_widget"],
                "include_style": preset["include_style"],
                "include_tests": preset["include_tests"],
                "permissions": list(preset["permissions"]),
                "settings_schema": [
                    {"key": "token", "label": "密钥", "type": "secret"},
                    {"key": "mode", "label": "模式", "type": "select", "options": ["fast", "deep"], "default": "deep"},
                    {"key": "limit", "label": "上限", "type": "number", "default": 10},
                ],
            }
        )
        files = gen.generate_plugin_files(spec)
        manifest = json.loads(files[f"{pid}/plugin.json"])
        assert manifest["id"] == pid

        for rel_path, content in files.items():
            if rel_path.endswith(".py"):
                compile(content, rel_path, "exec")
            elif rel_path.endswith(".js"):
                js_file = tmp_path / rel_path
                js_file.parent.mkdir(parents=True, exist_ok=True)
                js_file.write_text(content, encoding="utf-8")
                chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
                assert chk.returncode == 0, chk.stderr
                assert "uiCtx.escapeHtml(" in content


# ---------------- Integration tests: CLI generation -> live PluginManager mount ----------------


def test_cli_generated_plugin_loads_and_executes_in_fresh_app(
    isolated_env: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cli = _load_cli()
    plugins_dir = tmp_path / "gen_plugins"
    plugins_dir.mkdir()

    rc = cli.main(
        [
            "--id",
            "focus-demo",
            "--name",
            "专注演示",
            "--preset",
            "scheduler-worker",
            "--plugins-dir",
            str(plugins_dir),
        ]
    )
    assert rc == 0
    assert (plugins_dir / "focus-demo" / "plugin.json").is_file()
    assert (plugins_dir / "focus-demo" / "backend" / "entry.py").is_file()
    assert (plugins_dir / "focus-demo" / "frontend" / "index.js").is_file()
    assert (plugins_dir / "focus-demo" / "tests" / "test_focus_demo.py").is_file()

    # Boot a fresh app loading the newly generated plugin
    monkeypatch.setenv("WORKLOG_PLUGINS_DIR", str(plugins_dir))
    reset_settings_cache()
    from app.main import create_app

    app = create_app()
    with TestClient(app) as tc:
        tok = tc.post("/api/v1/auth/login", json={"password": "test-pass-123"}).json()["data"]["access_token"]
        hdr = {"Authorization": f"Bearer {tok}"}

        plugs = tc.get("/api/v1/plugins", headers=hdr).json()["data"]["items"]
        fd = next(p for p in plugs if p["id"] == "focus-demo")
        assert fd["load_error"] is None
        assert fd["enabled"] is True

        info = tc.get("/api/v1/plugins/focus-demo/info", headers=hdr)
        assert info.status_code == 200
        assert info.json()["data"]["state"]["runs"] == 0

        act = tc.post("/api/v1/plugins/focus-demo/action", headers=hdr, json={"note": "first run"})
        assert act.status_code == 200
        assert act.json()["data"]["state"]["runs"] == 1
        assert act.json()["data"]["knowledge_sdk_ready"] is True

        assert tc.get("/plugins/focus-demo/frontend/index.js").status_code == 200


# ---------------- API & Integration tests: Scaffold HTTP routes ----------------


def test_plugin_scaffold_api_meta_preview_zip_and_write_guards(
    client: TestClient, auth_headers: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    assert client.get("/api/v1/plugins/plugin-scaffold/meta").status_code == 401

    meta = client.get("/api/v1/plugins/plugin-scaffold/meta", headers=auth_headers)
    assert meta.status_code == 200
    mdata = meta.json()["data"]
    assert "web-clipper" in mdata["existing_plugins"]
    assert "plugin-scaffold" in mdata["existing_plugins"]

    # Conflict preview against existing plugin ID
    prev_conf = client.post(
        "/api/v1/plugins/plugin-scaffold/preview",
        headers=auth_headers,
        json={"plugin_id": "web-clipper", "name": "冲突检查"},
    )
    assert prev_conf.status_code == 200
    assert prev_conf.json()["data"]["conflict"] is True

    # ZIP download contains complete self-contained plugin folder
    payload = {
        "plugin_id": "habit-box",
        "name": "每日习惯盒",
        "permissions": ["records:write"],
        "settings_schema": [{"key": "goal", "label": "目标天数", "type": "number", "default": 21}],
    }
    zresp = client.post("/api/v1/plugins/plugin-scaffold/download-zip", headers=auth_headers, json=payload)
    assert zresp.status_code == 200
    assert "habit-box-plugin-scaffold.zip" in zresp.headers.get("content-disposition", "")
    zf = zipfile.ZipFile(io.BytesIO(zresp.content))
    names = set(zf.namelist())
    assert {
        "habit-box/plugin.json",
        "habit-box/backend/entry.py",
        "habit-box/frontend/index.js",
        "habit-box/frontend/style.css",
        "habit-box/tests/test_habit_box.py",
        "habit-box/README.md",
    } <= names

    # Writing over built-in plugin must be forbidden
    forbid = client.post(
        "/api/v1/plugins/plugin-scaffold/write",
        headers=auth_headers,
        json={"plugin_id": "web-clipper", "name": "恶意覆盖", "overwrite": True},
    )
    assert forbid.status_code == 403
    assert forbid.json()["code"] == "E-4003"

    # Simulated read-only plugins_dir returns 400 E-4003, and writable dir succeeds
    mod = sys.modules["worklog_plugin_plugin_scaffold"]
    with monkeypatch.context() as mp:
        mp.setattr(mod._gen, "is_plugins_dir_writable", lambda _p: False)
        ro_resp = client.post("/api/v1/plugins/plugin-scaffold/write", headers=auth_headers, json=payload)
        assert ro_resp.status_code == 400
        assert ro_resp.json()["code"] == "E-4003"

    writable_dir = tmp_path / "writable_plugins"
    writable_dir.mkdir()
    with monkeypatch.context() as mp:
        mp.setattr(
            client.app.state.plugin_manager.settings.__class__,
            "plugins_path",
            property(lambda _self: writable_dir),
        )
        w_ok = client.post("/api/v1/plugins/plugin-scaffold/write", headers=auth_headers, json=payload)
        assert w_ok.status_code == 201
        assert (writable_dir / "habit-box" / "plugin.json").is_file()

    # Disable plugin-scaffold -> route immediately enforces 403 E-4004, then re-enable
    assert client.post("/api/v1/plugins/plugin-scaffold/disable", headers=auth_headers).status_code == 200
    dis_res = client.get("/api/v1/plugins/plugin-scaffold/meta", headers=auth_headers)
    assert dis_res.status_code == 403
    assert dis_res.json()["code"] == "E-4004"
    assert client.post("/api/v1/plugins/plugin-scaffold/enable", headers=auth_headers).status_code == 200
