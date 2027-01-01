"""Local-only browser with a disposable profile for isolated app tests."""
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer


def run_browser(tmp_path, handler, *, virtual_ms=12000):
    browser = (shutil.which("chromium") or shutil.which("google-chrome")
               or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            result = subprocess.run([
                browser, "--headless", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking", "--disable-sync", "--disable-component-update",
                "--disable-extensions", "--disable-breakpad", "--password-store=basic", "--use-mock-keychain",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                f"--user-data-dir={tmp_path / 'browser'}", f"--virtual-time-budget={virtual_ms}", "--dump-dom",
                f"http://127.0.0.1:{server.server_port}/",
            ], capture_output=True, text=True, timeout=45)
        finally:
            server.shutdown()
            worker.join()
    assert result.returncode == 0, result.stderr[-300:]
    assert 'data-result="passed"' in result.stdout, result.stdout[:500]
