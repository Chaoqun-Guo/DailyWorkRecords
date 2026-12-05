import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urljoin
import pytest
from fastapi.testclient import TestClient


def test_frontend_static_assets_and_imports_served(client: TestClient):
    idx = client.get("/")
    assert idx.status_code == 200
    assert "Worklog" in idx.text
    assert "theme-toggle-btn" in idx.text
    assert "worklog_theme" in idx.text

    graph_js = client.get("/js/components/graph-view.js")
    assert graph_js.status_code == 200
    assert "renderKnowledgeGraph" in graph_js.text

    frontend_js = Path(__file__).resolve().parents[1] / "frontend" / "js"
    import_re = re.compile(r'from\s+["\'](\.[^"\']+)["\']')

    for js_file in frontend_js.rglob("*.js"):
        rel = "/" + js_file.relative_to(frontend_js.parent).as_posix()
        resp = client.get(rel)
        assert resp.status_code == 200, f"Missing JS asset: {rel}"

        for imp in import_re.findall(js_file.read_text(encoding="utf-8")):
            resolved = urljoin(f"http://testserver{rel}", imp)
            path = resolved.replace("http://testserver", "")
            imp_resp = client.get(path)
            assert imp_resp.status_code == 200, f"Broken ES import {imp} in {rel} -> {path}"

    for path in (
        "/css/variables.css",
        "/css/layout.css",
        "/css/components.css",
        "/css/markdown.css",
        "/css/responsive.css",
        "/vendor/markdown-it.min.js",
        "/vendor/dompurify.min.js",
        "/vendor/highlight.min.js",
    ):
        resp = client.get(path)
        assert resp.status_code == 200, f"Missing static asset: {path}"


def test_frontend_ai_integrations_served(client: TestClient):
    search_js = client.get("/js/pages/search.js")
    assert search_js.status_code == 200
    assert "/knowledge/rag-ask" in search_js.text
    assert 'id="sr-q"' in search_js.text

    reports_js = client.get("/js/pages/reports.js")
    assert reports_js.status_code == 200
    assert "ai-polish" in reports_js.text

    problems_js = client.get("/js/pages/problems.js")
    assert problems_js.status_code == 200
    assert "ai-suggest" in problems_js.text

    css_resp = client.get("/css/components.css")
    assert css_resp.status_code == 200
    for cls in (
        ".rag-panel",
        ".rag-messages",
        ".polish-compare",
        ".ai-suggest-box",
        ".settings-row",
        ".settings-row-meta",
        ".code-block-copy",
    ):
        assert cls in css_resp.text


def test_frontend_settings_integrations_served(client: TestClient):
    settings_js = client.get("/js/pages/settings.js")
    assert settings_js.status_code == 200
    for expected in (
        "/tokens",
        "/ingest/inbox",
        "/notifications/channels",
        "/notifications/schedule",
        "set-token-new",
        "set-channel-add",
        "set-push-save-sched",
        "set-push-now-daily",
        "set-push-now-overdue",
        "set-push-logs",
        "remote-preview",
        "pull-merge",
        "conflicts/diff",
        "/backup/archives",
        "/backup/schedule",
        "/shares",
        "/plugins/order",
        "plugin-order-list",
        "plugin-drag-handle",
        "plugin-order-reset-btn",
    ):
        assert expected in settings_js.text

    loader_js = client.get("/js/plugin-loader.js")
    assert loader_js.status_code == 200
    for expected in ("nav-plugin-item", "nav-drag-handle", "/plugins/order", "ensureSidebarDragOrdering"):
        assert expected in loader_js.text


def test_frontend_share_and_diff_assets_served(client: TestClient):
    share_js = client.get("/js/pages/share.js")
    assert share_js.status_code == 200
    assert "public/shares" in share_js.text
    assert "openCreateShareModal" in share_js.text

    router_js = client.get("/js/router.js")
    assert router_js.status_code == 200
    assert '"share"' in router_js.text

    for page_path, btn_id in (
        ("/js/pages/notes.js", "det-share"),
        ("/js/pages/knowledge.js", "ka-share"),
        ("/js/pages/reports.js", "rd-share"),
    ):
        resp = client.get(page_path)
        assert resp.status_code == 200
        assert btn_id in resp.text

    css_resp = client.get("/css/components.css")
    assert css_resp.status_code == 200
    for cls in (
        ".share-wrap",
        ".share-card",
        ".diff-wrap",
        ".diff-line",
        ".diff-line--add",
        ".diff-line--del",
        ".diff-line--equal",
        ".diff-lno",
    ):
        assert cls in css_resp.text


def test_frontend_delete_and_cleanup_controls_served(client: TestClient):
    checks = {
        "/js/pages/reports.js": ["rd-delete", "data-rep-rb", "/rollback"],
        "/js/pages/projects.js": ["data-ms-edit", "data-ms-del", "pt-add", "data-pt-status"],
        "/js/pages/notes.js": ["trash-empty-all", "older_than_days=0"],
        "/js/pages/settings.js": [
            "data-delete-token",
            "set-tokens-clean",
            "/tokens/inactive",
            "data-delete-share",
            "set-shares-clean",
            "/shares/inactive",
            "push-logs-clear",
            "/notifications/logs",
            "#/notes?view=trash",
            "data-toggle-plugin",
            "data-config-plugin",
        ],
        "/js/plugin-loader.js": [
            "loadActivePlugins",
            "unloadAllPlugins",
            "mountDashboardWidgets",
            "/plugins/active",
            "nav-plugin-divider",
            "upload:",
        ],
        "/js/pages/dashboard.js": [
            "dash-plugin-widgets",
            "mountDashboardWidgets",
            "dash-modules-grid",
            "dash-customize-btn",
            "/dashboard/layout",
        ],
        "/js/app.js": [
            "loadActivePlugins",
            "unloadAllPlugins",
        ],
        "/js/pages/login.js": [
            "loadActivePlugins",
        ],
        "/plugins/web-clipper/frontend/index.js": [
            "registerRoute",
            "registerDashboardWidget",
            'uiCtx.api.post("preview"',
            'uiCtx.api.post("save"',
        ],
        "/plugins/web-clipper/frontend/style.css": [
            ".clipper-layout",
            ".clipper-history-item",
        ],
        "/plugins/plugin-scaffold/frontend/index.js": [
            "registerRoute",
            '"plugin-scaffold"',
            'uiCtx.api.post("download-zip"',
            "registerDashboardWidget",
        ],
        "/plugins/plugin-scaffold/frontend/style.css": [
            ".scaffold-layout",
            ".scaffold-code-pre",
        ],
        "/plugins/ocr-clipper/frontend/index.js": ["registerRoute", "ocr-clipper", "registerDashboardWidget"],
        "/plugins/ocr-clipper/frontend/style.css": ["."],
        "/plugins/doc-importer/frontend/index.js": ["registerRoute", "doc-importer", "registerDashboardWidget"],
        "/plugins/doc-importer/frontend/style.css": ["."],
        "/plugins/slide-brief-exporter/frontend/index.js": ["registerRoute", "slide-brief-exporter", "registerDashboardWidget"],
        "/plugins/slide-brief-exporter/frontend/style.css": ["."],
        "/plugins/daily-context-aggregator/frontend/index.js": ["registerRoute", "daily-context-aggregator", "registerDashboardWidget"],
        "/plugins/daily-context-aggregator/frontend/style.css": ["."],
        "/plugins/project-retro-aggregator/frontend/index.js": ["registerRoute", "project-retro-aggregator", "registerDashboardWidget"],
        "/plugins/project-retro-aggregator/frontend/style.css": ["."],
        "/plugins/problem-pattern-miner/frontend/index.js": ["registerRoute", "problem-pattern-miner", "registerDashboardWidget"],
        "/plugins/problem-pattern-miner/frontend/style.css": ["."],
        "/plugins/semantic-linker/frontend/index.js": ["registerRoute", "semantic-linker", "registerDashboardWidget"],
        "/plugins/semantic-linker/frontend/style.css": ["."],
        "/plugins/skill-radar-aggregator/frontend/index.js": ["registerRoute", "skill-radar-aggregator", "registerDashboardWidget"],
        "/plugins/skill-radar-aggregator/frontend/style.css": ["."],
        "/plugins/focus-timer/frontend/index.js": ["registerRoute", "focus-timer", "registerDashboardWidget"],
        "/plugins/focus-timer/frontend/style.css": ["."],
        "/plugins/snippet-vault/frontend/index.js": ["registerRoute", "snippet-vault", "registerDashboardWidget"],
        "/plugins/snippet-vault/frontend/style.css": ["."],
        "/plugins/rss-digest/frontend/index.js": ["registerRoute", "rss-digest", "registerDashboardWidget"],
        "/plugins/rss-digest/frontend/style.css": ["."],
        "/plugins/flashcard-review/frontend/index.js": ["registerRoute", "flashcard-review", "registerDashboardWidget"],
        "/plugins/flashcard-review/frontend/style.css": ["."],
        "/plugins/ical-agenda/frontend/index.js": ["registerRoute", "ical-agenda", "registerDashboardWidget"],
        "/plugins/ical-agenda/frontend/style.css": ["."],
        "/plugins/git-activity-sync/frontend/index.js": ["registerRoute", "git-activity-sync", "registerDashboardWidget"],
        "/plugins/git-activity-sync/frontend/style.css": ["."],
        "/plugins/vault-janitor/frontend/index.js": ["registerRoute", "vault-janitor", "registerDashboardWidget"],
        "/plugins/vault-janitor/frontend/style.css": ["."],
        "/plugins/job-tracker/frontend/index.js": ["registerRoute", "job-tracker", "registerDashboardWidget"],
        "/plugins/job-tracker/frontend/style.css": [".jt-board", ".jt-card"],
    }
    for path, needles in checks.items():
        resp = client.get(path)
        assert resp.status_code == 200
        for needle in needles:
            assert needle in resp.text


def test_all_frontend_and_plugin_js_syntax_valid():
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not installed")
    root = Path(__file__).resolve().parents[1]
    js_files = sorted(
        list((root / "frontend" / "js").rglob("*.js"))
        + list((root / "plugins").glob("*/frontend/**/*.js"))
    )
    assert js_files, "Expected frontend/plugin JS files"
    for js_file in js_files:
        proc = subprocess.run(
            [node_bin, "--check", str(js_file)],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"JS syntax error in {js_file}: {proc.stderr}"
