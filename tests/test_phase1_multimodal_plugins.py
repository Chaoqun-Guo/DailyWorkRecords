"""Comprehensive API and functional tests for Phase 1 multimodal plugins:
audio-transcriber, data-studio, and diagram-studio.
"""

from __future__ import annotations

import io
import json
import struct
import wave
from typing import Any

import openpyxl
from fastapi.testclient import TestClient


def _make_wav_bytes(duration_sec: float = 0.25, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    n_frames = int(duration_sec * sample_rate)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack("<" + "h" * n_frames, *([0] * n_frames)))
    return buf.getvalue()


def _make_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "研发工时"
    ws1.append(["模块", "负责人", "工时", "状态"])
    ws1.append(["后端API", "张伟", 12.5, "完成"])
    ws1.append(["后端API", "李敏", 7.5, "完成"])
    ws1.append(["前端页面", "王磊", 10.0, "进行中"])
    ws1.append(["测试验证", "李敏", 5.0, "完成"])

    ws2 = wb.create_sheet("缺陷统计")
    ws2.append(["级别", "数量"])
    ws2.append(["P0", 2])
    ws2.append(["P1", 6])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_phase1_plugins_auth_and_enable_guard(client: TestClient, auth_headers: dict[str, str]):
    for pid in ("audio-transcriber", "data-studio", "diagram-studio"):
        assert client.get(f"/api/v1/plugins/{pid}/history").status_code == 401
        assert client.post(f"/api/v1/plugins/{pid}/disable", headers=auth_headers).status_code == 200
        assert client.get(f"/api/v1/plugins/{pid}/history", headers=auth_headers).status_code == 403
        assert client.post(f"/api/v1/plugins/{pid}/enable", headers=auth_headers).status_code == 200
        assert client.get(f"/api/v1/plugins/{pid}/history", headers=auth_headers).status_code == 200


def test_audio_transcriber_plugin_suite(client: TestClient, auth_headers: dict[str, str], monkeypatch):
    wav_bytes = _make_wav_bytes(duration_sec=0.5, sample_rate=16000)

    # 1. Offline WAV upload without Whisper API -> metadata fallback + audio stream
    up = client.post(
        "/api/v1/plugins/audio-transcriber/transcribe",
        headers=auth_headers,
        files={"file": ("standup.wav", wav_bytes, "audio/wav")},
        data={"title": "晨会录音测试", "language": "zh", "auto_refine": "true"},
    )
    assert up.status_code == 200
    udata = up.json()["data"]
    assert udata["source_mode"] == "audio_metadata_only"
    assert abs(float(udata["duration_seconds"]) - 0.5) < 0.05
    job_wav = udata["job_id"]

    media_resp = client.get(f"/api/v1/plugins/audio-transcriber/media/{job_wav}", headers=auth_headers)
    assert media_resp.status_code == 200
    assert media_resp.content[:4] == b"RIFF"

    # 2. Parse SRT/VTT subtitles + local rule refine
    srt_text = (
        "1\n"
        "00:00:01,000 --> 00:00:04,500\n"
        "张伟: 决定本周五前完成多模态插件联调。\n\n"
        "2\n"
        "00:00:05,000 --> 00:00:09,200\n"
        "李敏: 需要补充 openpyxl 导出单元测试 TODO @李敏\n"
    )
    parsed = client.post(
        "/api/v1/plugins/audio-transcriber/parse-transcript",
        headers=auth_headers,
        data={"title": "评审会字幕整理", "raw_text": srt_text, "format_hint": "srt", "auto_refine": "true"},
    )
    assert parsed.status_code == 200
    pdata = parsed.json()["data"]
    assert pdata["source_mode"] == "subtitle_parse"
    assert len(pdata["segments"]) == 2
    assert pdata["segments"][0]["speaker"] == "张伟"
    assert "本周五前完成多模态插件联调" in pdata["transcript"]
    assert len(pdata["action_items"]) >= 1
    job_srt = pdata["job_id"]

    # 3. SSRF protection for invalid internal Whisper URL
    cfg_bad = client.put(
        "/api/v1/plugins/audio-transcriber/settings",
        headers=auth_headers,
        json={"config": {"stt_api_url": "http://127.0.0.1:9000/v1"}},
    )
    assert cfg_bad.status_code == 200
    bad_req = client.post(
        "/api/v1/plugins/audio-transcriber/transcribe",
        headers=auth_headers,
        files={"file": ("standup.wav", wav_bytes, "audio/wav")},
        data={"title": "SSRF检查"},
    )
    assert bad_req.status_code == 400

    # 4. Mock external Whisper API happy path
    import httpx

    class _FakeResp:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {
                "text": "本次会议确认新版本周五发布，需要完成压测。",
                "language": "zh",
                "duration": 12.4,
                "segments": [{"start": 0.0, "end": 6.0, "text": "本次会议确认新版本周五发布，需要完成压测。"}],
            }

        @property
        def text(self) -> str:
            return json.dumps(self.json(), ensure_ascii=False)

    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("93.184.216.34", 443))])
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request",
                        lambda self, request: httpx.Response(200, json=_FakeResp().json()))
    client.put(
        "/api/v1/plugins/audio-transcriber/settings",
        headers=auth_headers,
        json={"config": {"stt_api_url": "https://api.example.com/v1", "stt_api_key": "sk-test-whisper"}},
    )
    w_resp = client.post(
        "/api/v1/plugins/audio-transcriber/transcribe",
        headers=auth_headers,
        files={"file": ("review.wav", wav_bytes, "audio/wav")},
        data={"title": "Whisper 模拟转写", "auto_refine": "true"},
    )
    assert w_resp.status_code == 200
    wdata = w_resp.json()["data"]
    assert wdata["source_mode"] == "whisper_api"
    assert "新版本周五发布" in wdata["transcript"]
    job_whisper = wdata["job_id"]

    # Reset plugin config back to clean default
    client.put(
        "/api/v1/plugins/audio-transcriber/settings",
        headers=auth_headers,
        json={"config": {"stt_api_url": "", "stt_api_key": ""}},
    )

    # 5. AI refine & save-to-vault with audio attachment
    refined = client.post(
        "/api/v1/plugins/audio-transcriber/ai-refine",
        headers=auth_headers,
        json={"job_id": job_whisper, "transcript": wdata["transcript"], "title": "Whisper 模拟转写"},
    )
    assert refined.status_code == 200
    assert refined.json()["data"]["refined_markdown"]

    saved = client.post(
        "/api/v1/plugins/audio-transcriber/save-to-vault",
        headers=auth_headers,
        json={
            "job_id": job_whisper,
            "target": "record",
            "title": "音频转写归档测试",
            "content": wdata["refined_markdown"],
            "include_audio": True,
            "tags": ["会议录音"],
        },
    )
    assert saved.status_code == 200
    sdata = saved.json()["data"]
    assert sdata["entity_type"] == "record"
    assert sdata["attachment_id"]

    # Cleanup
    assert client.delete(f"/api/v1/records/{sdata['entity_id']}", headers=auth_headers).status_code == 200
    assert client.delete("/api/v1/plugins/audio-transcriber/history", headers=auth_headers).status_code == 200
    hist = client.get("/api/v1/plugins/audio-transcriber/history", headers=auth_headers).json()["data"]
    assert hist["total"] == 0
    assert job_srt and job_wav


def test_data_studio_plugin_suite(client: TestClient, auth_headers: dict[str, str]):
    xlsx_bytes = _make_xlsx_bytes()

    # 1. Import multi-sheet XLSX
    imp = client.post(
        "/api/v1/plugins/data-studio/import",
        headers=auth_headers,
        files={
            "file": (
                "workload.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"title": "研发工时统计"},
    )
    assert imp.status_code == 200
    idata = imp.json()["data"]
    job_id = idata["job_id"]
    assert idata["sheets"] == ["研发工时", "缺陷统计"]
    assert idata["row_count"] == 4
    assert len(idata["columns"]) == 4

    # 2. Pivot + filter + SVG bar/line/pie chart
    for chart_type in ("bar", "line", "pie"):
        piv = client.post(
            "/api/v1/plugins/data-studio/pivot",
            headers=auth_headers,
            json={
                "job_id": job_id,
                "sheet_name": "研发工时",
                "group_by": "模块",
                "value_col": "工时",
                "agg": "sum",
                "chart_type": chart_type,
            },
        )
        assert piv.status_code == 200
        pdata = piv.json()["data"]
        totals = {r["group"]: r["value"] for r in pdata["rows"]}
        assert totals["后端API"] == 20.0
        assert totals["前端页面"] == 10.0
        assert "<svg" in pdata["chart_svg"]

    # 3. Switch sheet
    piv2 = client.post(
        "/api/v1/plugins/data-studio/pivot",
        headers=auth_headers,
        json={"job_id": job_id, "sheet_name": "缺陷统计", "group_by": "级别", "value_col": "数量", "agg": "sum"},
    )
    assert piv2.status_code == 200
    assert {r["group"]: r["value"] for r in piv2.json()["data"]["rows"]}["P1"] == 6.0

    # 4. Export XLSX / CSV / MD / SVG and verify download
    for fmt in ("xlsx", "csv", "md", "svg"):
        exp = client.post(
            "/api/v1/plugins/data-studio/export",
            headers=auth_headers,
            json={"job_id": job_id, "format": fmt, "use_pivot": True, "group_by": "模块", "value_col": "工时", "agg": "sum", "sheet_name": "研发工时"},
        )
        assert exp.status_code == 200
        dl = client.get(f"/api/v1/plugins/data-studio/files/{job_id}?format={fmt}", headers=auth_headers)
        assert dl.status_code == 200
        if fmt == "xlsx":
            wb = openpyxl.load_workbook(io.BytesIO(dl.content))
            assert wb.active.max_row >= 2
            wb.close()
        elif fmt == "svg":
            assert b"<svg" in dl.content

    # 5. Vault Markdown table discovery + import
    kn_resp = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "title": "接口耗时基准表",
            "type": "article",
            "content": "| 接口 | P95_ms |\n| --- | --- |\n| /login | 35 |\n| /search | 80 |\n",
        },
    )
    assert kn_resp.status_code in (200, 201)
    kn = kn_resp.json()["data"]
    vs = client.get("/api/v1/plugins/data-studio/vault-sources", headers=auth_headers)
    assert vs.status_code == 200
    assert any(it["id"] == kn["id"] for it in vs.json()["data"]["items"])
    vsrc = client.get(f"/api/v1/plugins/data-studio/vault-source/knowledge/{kn['id']}", headers=auth_headers)
    assert vsrc.status_code == 200

    # 6. Save to vault with SVG chart
    saved = client.post(
        "/api/v1/plugins/data-studio/save-to-vault",
        headers=auth_headers,
        json={
            "job_id": job_id,
            "target": "knowledge",
            "title": "研发工时透视分析",
            "group_by": "模块",
            "value_col": "工时",
            "agg": "sum",
            "sheet_name": "研发工时",
            "attach_svg": True,
        },
    )
    assert saved.status_code == 200
    sdata = saved.json()["data"]
    assert sdata["attachment_id"]

    # Cleanup
    assert client.delete(f"/api/v1/knowledge/articles/{kn['id']}", headers=auth_headers).status_code == 200
    assert client.delete(f"/api/v1/knowledge/articles/{sdata['entity_id']}", headers=auth_headers).status_code == 200
    assert client.delete("/api/v1/plugins/data-studio/history", headers=auth_headers).status_code == 200


def test_diagram_studio_plugin_suite(client: TestClient, auth_headers: dict[str, str]):
    # 1. Templates list
    tpl = client.get("/api/v1/plugins/diagram-studio/templates", headers=auth_headers)
    assert tpl.status_code == 200
    assert len(tpl.json()["data"]["items"]) >= 4

    # 2. Render 4 diagram types + verify PNG + XSS escape
    samples = {
        "flowchart": "flowchart LR\n  A[用户请求] --> B{鉴权检查}\n  B -->|通过| C[(SQLite库)]\n  B -->|拒绝| D(<script>alert(1)</script>)",
        "sequence": "sequenceDiagram\n  participant 用户\n  participant 网关\n  用户->>网关: 发送登录请求\n  网关-->>用户: 返回JWT令牌",
        "er": "erDiagram\n  PROJECT {\n    string id\n    string name\n  }\n  TASK {\n    string id\n    string project_id\n  }\n  PROJECT ||--o{ TASK : contains",
        "mindmap": "mindmap\n  root((Worklog系统))\n    多模态生态\n      录音转写\n      数据透视\n      架构白板\n    知识图谱",
    }
    last_job = ""
    for kind, code in samples.items():
        res = client.post(
            "/api/v1/plugins/diagram-studio/render",
            headers=auth_headers,
            json={"title": f"测试-{kind}", "code": code, "theme": "slate"},
        )
        assert res.status_code == 200
        data = res.json()["data"]
        assert "<svg" in data["svg"]
        assert "<script>" not in data["svg"]
        last_job = data["job_id"]
        png_dl = client.get(f"/api/v1/plugins/diagram-studio/files/{last_job}?format=png", headers=auth_headers)
        assert png_dl.status_code == 200
        assert png_dl.content[:8] == b"\x89PNG\r\n\x1a\n"

    # 3. Offline AI-generate fallback
    gen = client.post(
        "/api/v1/plugins/diagram-studio/ai-generate",
        headers=auth_headers,
        json={"prompt": "展示用户登录鉴权到查询数据库的流程", "diagram_type": "sequence"},
    )
    assert gen.status_code == 200
    assert gen.json()["data"]["code"].strip()

    # 4. Whiteboard Canvas JSON -> SVG & PNG persistence
    wb_payload = {
        "title": "系统架构白板草图",
        "whiteboard": {
            "width": 900,
            "height": 540,
            "background": "#ffffff",
            "elements": [
                {"id": "1", "type": "rect", "x": 80, "y": 120, "w": 180, "h": 70, "text": "Web前端", "stroke": "#2563eb", "fill": "#eff6ff"},
                {"id": "2", "type": "diamond", "x": 360, "y": 115, "w": 160, "h": 80, "text": "FastAPI网关", "stroke": "#7c3aed", "fill": "#f5f3ff"},
                {"id": "3", "type": "arrow", "x1": 260, "y1": 155, "x2": 360, "y2": 155, "stroke": "#334155"},
                {"id": "4", "type": "pen", "points": [[100, 300], [160, 320], [220, 295]], "stroke": "#ef4444"},
            ],
        },
    }
    wb_res = client.post("/api/v1/plugins/diagram-studio/save-whiteboard", headers=auth_headers, json=wb_payload)
    assert wb_res.status_code == 200
    wb_data = wb_res.json()["data"]
    assert "<svg" in wb_data["svg"]
    assert "Web前端" in wb_data["svg"]
    wb_job = wb_data["job_id"]
    json_dl = client.get(f"/api/v1/plugins/diagram-studio/files/{wb_job}?format=json", headers=auth_headers)
    assert json_dl.status_code == 200
    assert len(json_dl.json()["elements"]) == 4

    # 5. Save diagram to Vault
    saved = client.post(
        "/api/v1/plugins/diagram-studio/save-to-vault",
        headers=auth_headers,
        json={"job_id": last_job, "target": "knowledge", "title": "思维导图归档", "attach_format": "png"},
    )
    assert saved.status_code == 200
    sdata = saved.json()["data"]
    assert sdata["attachment_id"]

    # Cleanup
    assert client.delete(f"/api/v1/knowledge/articles/{sdata['entity_id']}", headers=auth_headers).status_code == 200
    assert client.delete("/api/v1/plugins/diagram-studio/history", headers=auth_headers).status_code == 200
