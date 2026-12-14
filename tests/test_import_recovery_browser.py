"""Run the real ES modules in an empty headless profile against an isolated FastAPI TestClient."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def test_browser_import_and_recovery(tmp_path, isolated_env, client, auth_headers):
    assert os.environ["WORKLOG_ENV"] == "test" and isolated_env["data"].is_relative_to(tmp_path)
    browser = (shutil.which("chromium") or shutil.which("google-chrome")
               or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as archive:
        archive.writestr("records/2026-12/browser.md", """---
id: browser
type: note
title: Browser
status: active
source: manual
record_date: '2026-12-13'
created_at: 2026-12-13T10:00:00+08:00
updated_at: 2026-12-13T10:00:00+08:00
---

Browser test
""")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/":
                return self.reply(200, "text/html; charset=utf-8", Path(__file__).with_name("import_recovery.html").read_bytes())
            if self.path == "/sample.zip":
                return self.reply(200, "application/zip", zipped.getvalue())
            if not self.path.startswith(("/js/", "/api/v1/")):
                return self.send_error(404)
            self.forward()

        def do_POST(self):
            if not self.path.startswith(("/api/v1/auth/verify-password", "/api/v1/backup/import?",
                                         "/api/v1/system/initialize", "/api/v1/notifications/channels")):
                return self.send_error(404)
            self.forward()

        def forward(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            result = client.request(self.command, self.path, content=body,
                                    headers={**auth_headers, "content-type": self.headers.get("Content-Type", "")})
            self.reply(result.status_code, result.headers.get("content-type", "text/plain"), result.content)

        def reply(self, code, mime, data):
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            result = subprocess.run([
                browser, "--headless", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking", "--disable-sync", "--disable-component-update",
                "--disable-extensions", "--disable-breakpad", "--password-store=basic", "--use-mock-keychain",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                f"--user-data-dir={tmp_path / 'browser'}", "--virtual-time-budget=12000", "--dump-dom",
                f"http://127.0.0.1:{server.server_port}/",
            ], capture_output=True, text=True, timeout=45)
        finally:
            server.shutdown()
            worker.join()
    assert result.returncode == 0, result.stderr[-300:]
    assert 'data-result="passed"' in result.stdout, result.stdout[:350]
    assert (isolated_env["worklog"] / "records/2026-12/browser.md").is_file()
    channels = client.get("/api/v1/notifications/channels", headers=auth_headers).json()["data"]["items"]
    assert len(channels) == 1 and not channels[0]["is_enabled"]
    assert not channels[0]["config"]["use_starttls"]
    assert len(list((isolated_env["data"] / "backups/system").glob("*.dwrbackup"))) >= 2
