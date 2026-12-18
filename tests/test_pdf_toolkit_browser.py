"""PDF toolbox processing, errors and artifact round trips in the isolated app."""
import json
import os
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pymupdf

from tests.browser import run_browser

BASE = "/api/v1/plugins/pdf-toolkit"


def sample_pdf():
    with pymupdf.open() as doc:
        doc.new_page().insert_text((40, 50), "sample")
        return doc.tobytes()


def test_inspect_corrupt_pdf(client, auth_headers):
    response = client.post(f"{BASE}/inspect", headers=auth_headers,
                           files={"file": ("broken.pdf", b"%PDF-1.7\nbroken", "application/pdf")})
    assert response.status_code == 400
    assert "PDF" in response.json()["message"]


def test_chinese_output(client, auth_headers):
    for stem in ("示例", "中文报告" * 18):
        response = client.post(f"{BASE}/organize", headers=auth_headers,
                               files={"files": (stem + ".pdf", sample_pdf(), "application/pdf")},
                               data={"action": "extract", "page_spec": "1"})
        assert response.status_code == 200
        job = response.json()["data"]
        assert "中文" in job["filename"] or "示例" in job["filename"]
        assert len(job["filename"].encode("utf-8")) <= 200 and job["filename"].endswith(".pdf")
        compact = client.get(f"{BASE}/history?compact=true", headers=auth_headers).json()["data"]["items"][0]
        full = client.get(f"{BASE}/history", headers=auth_headers).json()["data"]["items"][0]
        assert compact["job_id"] == full["job_id"] == job["job_id"]
        assert "thumbs" not in compact and full["thumbs"] == job["thumbs"]
        download = client.get(job["download_url"], headers=auth_headers)
        assert download.status_code == 200
        assert "filename*=utf-8''" in download.headers["content-disposition"].lower()
        with pymupdf.open(stream=download.content, filetype="pdf") as output:
            assert len(output) == 1 and "sample" in output[0].get_text()


def test_required_page_range(client, auth_headers):
    for action in ("extract", "delete_pages"):
        response = client.post(f"{BASE}/organize", headers=auth_headers,
                               files={"files": ("doc.pdf", sample_pdf(), "application/pdf")},
                               data={"action": action, "page_spec": " "})
        assert response.status_code == 400
        assert "页码" in response.json()["message"]
    assert client.get(f"{BASE}/history", headers=auth_headers).json()["data"]["total"] == 0


def test_browser_pdf_retry(tmp_path, isolated_env, client, auth_headers):
    assert os.environ["WORKLOG_ENV"] == "test" and isolated_env["data"].is_relative_to(tmp_path)
    pdf = sample_pdf()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/":
                return self.reply(200, "text/html; charset=utf-8", Path(__file__).with_name("pdf_toolkit.html").read_bytes())
            if self.path == "/sample.pdf":
                return self.reply(200, "application/pdf", pdf)
            if not self.path.startswith(("/js/", "/plugins/pdf-toolkit/frontend/", BASE + "/history",
                                         "/api/v1/plugins/active", "/api/v1/plugins/preferences")):
                return self.send_error(404)
            self.forward()

        def do_POST(self):
            if self.path not in (BASE + "/organize", BASE + "/inspect", BASE + "/convert/text-to-pdf"):
                return self.send_error(404)
            self.forward()

        def forward(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            response = client.request(self.command, self.path, content=body,
                                      headers={**auth_headers, "content-type": self.headers.get("Content-Type", "")})
            data = response.content
            if self.path == "/api/v1/plugins/active":
                payload = response.json()
                items = payload["data"]["items"]
                payload["data"]["items"] = [item for item in items if item["id"] == "pdf-toolkit"]
                data = json.dumps(payload).encode()
            self.reply(response.status_code, response.headers.get("content-type", "text/plain"), data)

        def reply(self, status, mime, data):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    run_browser(tmp_path, Handler)
    items = client.get(f"{BASE}/history", headers=auth_headers).json()["data"]["items"]
    assert [item["tool"] for item in items] == ["text_to_pdf", "extract"]
    for item in items:
        download = client.get(item["download_url"], headers=auth_headers)
        with pymupdf.open(stream=download.content, filetype="pdf") as result:
            assert len(result) == 1
