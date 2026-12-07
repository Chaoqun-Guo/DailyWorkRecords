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

    knowledge_js = client.get("/js/pages/knowledge.js")
    assert knowledge_js.status_code == 200
    for expected in ("ka-manual-link-btn", "ka-proj", "ka-outgoing-list", "/links"):
        assert expected in knowledge_js.text

    # Audit regression: no silent 300/120/140 char truncation on version snapshots, retro cards, or agenda descriptions
    assert ".slice(0, 300)" not in client.get("/js/pages/notes.js").text
    assert ".slice(0, 300)" not in reports_js.text
    assert ".slice(0, 120)" not in client.get("/plugins/project-retro-aggregator/frontend/index.js").text
    assert ".slice(0, 140)" not in client.get("/plugins/ical-agenda/frontend/index.js").text
    assert "limit=0" in client.get("/plugins/rss-digest/frontend/index.js").text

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
        ".settings-module-card",
        ".share-filter-bar",
        ".share-batch-bar",
    ):
        assert cls in css_resp.text

    modal_js = client.get("/js/components/modal.js")
    assert modal_js.status_code == 200
    for token in ("dualVerifyHtml", "bindDualVerify", "verify-password", "confirm-word-input", "confirm-pw-input"):
        assert token in modal_js.text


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
        "/system/llm-config",
        "llm-config-card",
        "llm-save-btn",
        "llm-test-btn",
        "/plugins/uninstalled",
        "plugin-restore-btn",
        "plg-uninstall-purge",
        "/restore",
        "sys-init-card",
        "sys-init-run",
        "/system/initialize",
        "settings-module-card",
        "settings-expand-all",
        "settings-collapse-all",
        "share-filter-q",
        "share-filter-status",
        "share-batch-revoke",
        "share-batch-delete",
        "/shares/batch",
        'requireWord: "INIT"',
        'requireWord: "RESTORE"',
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
        "/plugins/doc-importer/frontend/index.js": [
            "registerRoute",
            "doc-importer",
            "registerDashboardWidget",
            "di-toggle-preview",
            "di-sec-content",
            "di-settings-btn",
        ],
        "/plugins/doc-importer/frontend/style.css": [".docimp-sections-list", ".di-sec-content"],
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
        "/plugins/daily-hotspots/frontend/index.js": [
            "registerRoute",
            "daily-hotspots",
            "registerDashboardWidget",
            "renderPagination",
            "uiCtx.api.patch",
            "hs-toggle-sidebar-btn",
            "hs-filter-bar",
            "hs-filter-source",
            "hs-filter-type",
            "hs-filter-match",
            "hs-filter-sort",
            "hs-src-batch-bar",
            "hs-items-batch-bar",
            "hs-batch-save-know",
            "hs-batch-delete",
        ],
        "/plugins/daily-hotspots/frontend/style.css": [".hs-layout", ".hs-layout--collapsed", ".hs-sidebar-head", ".hs-batch-bar", ".hs-topic-chip"],
        "/plugins/meeting-action-extractor/frontend/index.js": [
            "registerRoute",
            "meeting-extractor",
            "registerDashboardWidget",
            "mae-extract-btn",
        ],
        "/plugins/meeting-action-extractor/frontend/style.css": [".mae-"],
        "/plugins/obsidian-notion-bridge/frontend/index.js": [
            "registerRoute",
            "bridge-sync",
            "registerDashboardWidget",
            "onb-export-btn",
        ],
        "/plugins/obsidian-notion-bridge/frontend/style.css": [".onb-"],
        "/plugins/reading-tracker/frontend/index.js": [
            "registerRoute",
            "reading-tracker",
            "registerDashboardWidget",
            "rt-add-btn",
        ],
        "/plugins/reading-tracker/frontend/style.css": [".rt-"],
        "/plugins/secret-redactor/frontend/index.js": [
            "registerRoute",
            "secret-redactor",
            "registerDashboardWidget",
            "sr-scan-btn",
        ],
        "/plugins/secret-redactor/frontend/style.css": [".sr-"],
        "/plugins/automation-rules/frontend/index.js": [
            "registerRoute",
            "automation-rules",
            "registerDashboardWidget",
            "ar-run-all-btn",
            "ar-filter-bar",
            "ar-batch-bar",
            "ar-expand-all-btn",
            "ar-batch-enable",
            "ar-batch-delete",
        ],
        "/plugins/automation-rules/frontend/style.css": [".ar-", ".ar-rule-summary", ".ar-rule-body", ".ar-batch-bar"],
        "/js/plugin-loader.js": ["patch:", "renderPagination"],
        "/js/pages/settings.js": [
            "plugin-filter-q",
            "plugin-filter-status",
            "plugin-filter-source",
            "plugin-filter-cat",
            "plugin-filter-reset",
            "matchesPluginFilter",
        ],
        "/js/pages/knowledge.js": [
            "ka-filter-q",
            "ka-filter-tag",
            "ka-filter-source",
            "ka-filter-start",
            "ka-filter-end",
            "ka-sort",
            "ka-filter-reset",
        ],
        "/js/pages/notes.js": [
            "notes-group-mode",
            "getIsoWeekGroup",
            "notes-expand-all",
            "notes-collapse-all",
            "det-manual-link-btn",
            "det-outgoing-list",
            "data-rec-unlink",
            "/links",
        ],
        "/js/pages/projects.js": [
            "ms-mark-btn",
            "data-ms-mark",
            "pk-manual-link-btn",
            "data-pk-unlink",
        ],
        "/js/components/manual-link-modal.js": [
            "openManualLinkPicker",
            "renderOutgoingLinksHtml",
            "ml-link-q",
        ],
        "/js/pages/tasks.js": [
            'data-tview="history"',
            "task-status-filter",
            "task-due-after",
            "task-due-before",
            "task-sort-filter",
            "task-filter-reset",
        ],
        "/plugins/slide-brief-exporter/frontend/index.js": [
            "clearActiveDeck",
            "activeHistoryId",
            "data-del-deck",
            'dangerLevel: "high"',
        ],
        "/js/pages/problems.js": [
            "prob-q-filter",
            "prob-status-filter",
            "prob-sev-filter",
            "prob-proj-filter",
            "prob-start-date",
            "prob-end-date",
            "prob-sort-filter",
            "prob-filter-reset",
        ],
        "/js/pages/reports.js": [
            "rep-q-filter",
            "rep-status-filter",
            "rep-proj-filter",
            "rep-start-date",
            "rep-end-date",
            "rep-sort-filter",
            "rep-filter-reset",
        ],
    }
    for path, needles in checks.items():
        resp = client.get(path)
        assert resp.status_code == 200
        for needle in needles:
            assert needle in resp.text


def test_all_confirm_dialog_calls_pass_options_object():
    root = Path(__file__).resolve().parents[1]
    js_files = sorted(
        list((root / "frontend" / "js").rglob("*.js"))
        + list((root / "plugins").glob("*/frontend/**/*.js"))
    )
    call_re = re.compile(r"\bconfirmDialog\(\s*([^\s\{])")
    for js_file in js_files:
        if js_file.name in ("modal.js", "plugin-loader.js"):
            continue
        text = js_file.read_text(encoding="utf-8")
        bad = call_re.findall(text)
        assert not bad, f"Positional confirmDialog() call in {js_file}: expected confirmDialog({{ ... }})"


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
