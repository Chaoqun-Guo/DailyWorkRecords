"""Report navigation and draft integration contracts in a disposable application."""
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from tests.browser import run_browser



pytestmark=pytest.mark.integration
@pytest.mark.parametrize("flow",["switch","regen","tab","identity","repeat","generate","versions"])
def test_report_editor(tmp_path, client, auth_headers, flow):
    errors=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/":
                return self.reply(200, "text/html; charset=utf-8", Path(__file__).with_name("audit.html").read_bytes().replace(b"TEST_FLOW",flow.encode()))
            if self.path.startswith(("/api/v1/", "/js/", "/css/", "/plugins/", "/vendor/")):
                return self.forward()
            self.send_error(404)

        def forward(self):
            if self.command != "GET" and not self.path.startswith("/api/v1/reports/"):
                errors.append(self.path)
                return self.send_error(403)
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            headers = {"content-type": self.headers.get("Content-Type", "application/json")}
            headers.update(auth_headers)
            response = client.request(self.command, self.path, content=body, headers=headers)
            if response.status_code >= 400:
                errors.append((self.path, response.status_code))
            self.reply(response.status_code, response.headers.get("content-type", "text/plain"), response.content)

        do_POST = do_PUT = forward

        def reply(self, status, mime, data):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    run_browser(tmp_path, Handler, virtual_ms=24000)
    assert not errors
