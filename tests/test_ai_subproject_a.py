from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings, reset_settings_cache
from app.schemas.knowledge import RagAskRequest, RagMessage
from app.schemas.report import ReportPolishRequest
from app.services.llm_service import LLMService, parse_json_object
from app.services.problem_service import _clean_str_list


def test_llm_chat_offline_fallback(isolated_env: dict[str, Path]):
    svc = LLMService(Settings(LLM_API_KEY=""))
    result = svc.chat([{"role": "user", "content": "hello"}])
    assert result["available"] is False
    assert result["content"] is None
    assert "LLM_API_KEY" in result["message"]


def test_llm_chat_success_and_max_tokens(
    isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    captured: dict = {}

    def fake_post(url: str, *, headers: dict, json: dict, timeout: float):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        captured["timeout"] = timeout
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {
            "choices": [{"message": {"content": "  你好，这是回复  "}}]
        }
        return resp

    monkeypatch.setattr(httpx, "post", fake_post)

    svc = LLMService(Settings(LLM_API_KEY="sk-secret-value"))
    messages = [{"role": "user", "content": "hi"}]
    res = svc.chat(messages, temperature=0.2, timeout=12.0)

    assert res == {"available": True, "content": "你好，这是回复", "message": "ok"}
    assert captured["url"] == "https://api.deepseek.com/chat/completions"
    assert captured["headers"] == {"Authorization": "Bearer sk-secret-value"}
    assert captured["json"] == {
        "model": "deepseek-chat",
        "messages": messages,
        "temperature": 0.2,
    }
    assert "max_tokens" not in captured["json"]
    assert captured["timeout"] == 12.0

    res_with_max = svc.chat(messages, max_tokens=256)
    assert res_with_max["available"] is True
    assert captured["json"]["max_tokens"] == 256


def test_llm_chat_timeout_fallback_does_not_leak_secret(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    def fake_post(url: str, *, headers: dict, json: dict, timeout: float):
        raise httpx.TimeoutException("Request timed out for sk-super-secret-key")

    monkeypatch.setattr(httpx, "post", fake_post)
    caplog.set_level(logging.WARNING, logger="worklog.services.llm")

    svc = LLMService(Settings(LLM_API_KEY="sk-super-secret-key"))
    res = svc.chat([{"role": "user", "content": "hi"}])

    assert res == {
        "available": False,
        "content": None,
        "message": "LLM 服务暂不可用，已自动降级。",
    }
    assert "sk-super-secret-key" not in caplog.text


def test_llm_assist_delegates_to_chat(
    isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    svc = LLMService(Settings(LLM_API_KEY=""))
    offline = svc.assist("suggest_tags", "python fastapi")
    assert offline["available"] is False
    assert offline["action"] == "suggest_tags"
    assert offline["result"] is None

    def fake_post(url: str, *, headers: dict, json: dict, timeout: float):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {
            "choices": [{"message": {"content": "#Python, FastAPI，后端"}}]
        }
        return resp

    monkeypatch.setattr(httpx, "post", fake_post)
    svc_online = LLMService(Settings(LLM_API_KEY="sk-test"))
    tags_res = svc_online.assist("suggest_tags", "python fastapi")
    assert tags_res == {
        "available": True,
        "action": "suggest_tags",
        "result": ["Python", "FastAPI", "后端"],
        "message": "ok",
    }

    sum_res = svc_online.assist("summarize", "some long doc")
    assert sum_res == {
        "available": True,
        "action": "summarize",
        "result": "#Python, FastAPI，后端",
        "message": "ok",
    }


def test_parse_json_object():
    assert parse_json_object('{"a": 1, "b": "ok"}') == {"a": 1, "b": "ok"}
    assert parse_json_object('```json\n{"key": "val"}\n```') == {"key": "val"}
    assert parse_json_object('```\n{"key": 2}\n```') == {"key": 2}
    assert parse_json_object('Here is the JSON:\n{"items": [1, 2]}\nThanks!') == {
        "items": [1, 2]
    }
    assert parse_json_object("not json at all") is None
    assert parse_json_object("[1, 2, 3]") is None
    assert parse_json_object("") is None


def test_rag_ask_request_schema_validation():
    req = RagAskRequest(question="今天完成了什么？")
    assert req.question == "今天完成了什么？"
    assert req.history == []
    assert req.project_id is None
    assert req.types is None
    assert req.top_k == 6

    req_full = RagAskRequest(
        question="总结一下",
        history=[
            RagMessage(role="user", content="hi"),
            RagMessage(role="assistant", content="hello"),
        ],
        project_id="proj-1",
        types="record,knowledge",
        top_k=10,
    )
    assert len(req_full.history) == 2
    assert req_full.top_k == 10

    with pytest.raises(ValidationError):
        RagAskRequest(question="")

    with pytest.raises(ValidationError):
        RagAskRequest(question="q", top_k=0)

    with pytest.raises(ValidationError):
        RagAskRequest(question="q", top_k=11)

    with pytest.raises(ValidationError):
        RagAskRequest(
            question="q",
            history=[{"role": "system", "content": "invalid role"}],
        )


def test_report_polish_request_schema_validation():
    req = ReportPolishRequest()
    assert req.style == "concise"
    assert req.instructions == ""

    req_exec = ReportPolishRequest(style="executive", instructions="突出风险")
    assert req_exec.style == "executive"
    assert req_exec.instructions == "突出风险"

    req_tech = ReportPolishRequest(style="technical")
    assert req_tech.style == "technical"

    with pytest.raises(ValidationError):
        ReportPolishRequest(style="casual")

    with pytest.raises(ValidationError):
        ReportPolishRequest(instructions="x" * 501)


def _create_online_client(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, dict[str, str]]:
    from app.main import create_app

    monkeypatch.setenv("LLM_API_KEY", "sk-rag-test")
    reset_settings_cache()
    app = create_app()
    tc = TestClient(app)
    tc.__enter__()
    resp = tc.post("/api/v1/auth/login", json={"password": "test-pass-123"})
    assert resp.status_code == 200
    token = resp.json()["data"]["access_token"]
    return tc, {"Authorization": f"Bearer {token}"}


def test_rag_ask_offline_fallback_and_excludes_deleted(
    client: TestClient, auth_headers: dict[str, str]
):
    rec_resp = client.post(
        "/api/v1/records",
        headers=auth_headers,
        json={
            "title": "SQLite WAL 调优记录",
            "content": "开启 SQLite WAL 模式后，读写并发性能提升明显。",
            "type": "log",
            "record_date": "2026-11-20",
        },
    )
    assert rec_resp.status_code == 201
    rec_id = rec_resp.json()["data"]["id"]

    art_resp = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "article",
            "title": "SQLite FTS5 索引说明",
            "content": "通过 SQLite FTS5 虚表索引本地 Markdown 正文以支持检索。",
        },
    )
    assert art_resp.status_code == 201
    art_id = art_resp.json()["data"]["id"]

    del_resp = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "article",
            "title": "已删除的 SQLite 笔记",
            "content": "这条 SQLite 文档将被软删除，不应出现在 RAG 引用中。",
        },
    )
    assert del_resp.status_code == 201
    deleted_id = del_resp.json()["data"]["id"]
    rm_resp = client.delete(f"/api/v1/knowledge/articles/{deleted_id}", headers=auth_headers)
    assert rm_resp.status_code == 200

    resp = client.post(
        "/api/v1/knowledge/rag-ask",
        headers=auth_headers,
        json={"question": "SQLite 怎么优化？"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["available"] is False
    assert len(data["citations"]) == 2
    citation_ids = {c["id"] for c in data["citations"]}
    assert citation_ids == {rec_id, art_id}
    assert deleted_id not in citation_ids
    for idx, citation in enumerate(data["citations"], start=1):
        assert citation["index"] == idx
        assert set(citation.keys()) >= {
            "index",
            "entity_type",
            "id",
            "title",
            "date",
            "project_id",
            "snippet",
        }
    assert "SQLite WAL 调优记录" in data["answer"]
    assert "SQLite FTS5 索引说明" in data["answer"]
    assert "已删除的 SQLite 笔记" not in data["answer"]


def test_rag_ask_multi_keyword_retrieval_reads_disk_markdown(
    client: TestClient, auth_headers: dict[str, str]
):
    art_resp = client.post(
        "/api/v1/knowledge/articles",
        headers=auth_headers,
        json={
            "type": "article",
            "title": "容器化部署指南",
            "content": "使用 FastAPI 构建服务时，建议在 Docker 多阶段构建中固定依赖版本并配置健康检查端口。",
        },
    )
    assert art_resp.status_code == 201
    art_id = art_resp.json()["data"]["id"]

    resp = client.post(
        "/api/v1/knowledge/rag-ask",
        headers=auth_headers,
        json={"question": "FastAPI 部署 Docker 问题怎么排查"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["available"] is False
    assert len(data["citations"]) == 1
    assert data["citations"][0]["id"] == art_id
    assert "容器化部署指南" in data["answer"]
    assert "Docker" in data["citations"][0]["snippet"] or "FastAPI" in data["citations"][0]["snippet"]


def test_rag_ask_online_llm_with_history_and_disk_excerpt(
    isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    tc, headers = _create_online_client(monkeypatch)
    try:
        rec_resp = tc.post(
            "/api/v1/records",
            headers=headers,
            json={
                "title": "部署排障日志",
                "content": "真实磁盘 Markdown 正文：FastAPI 启动报错通常由于工作目录未挂载导致。",
                "type": "log",
                "record_date": "2026-11-22",
            },
        )
        assert rec_resp.status_code == 201

        captured: dict = {}

        def fake_post(url: str, *, headers: dict, json: dict, timeout: float):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            captured["timeout"] = timeout
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = {
                "choices": [{"message": {"content": "根据 [1]，请检查工作目录挂载情况。"}}]
            }
            return resp

        monkeypatch.setattr(httpx, "post", fake_post)

        resp = tc.post(
            "/api/v1/knowledge/rag-ask",
            headers=headers,
            json={
                "question": "FastAPI 启动报错怎么办",
                "history": [
                    {"role": "user", "content": "之前部署遇到问题"},
                    {"role": "assistant", "content": "请提供具体报错场景"},
                ],
            },
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["available"] is True
        assert data["message"] == "ok"
        assert data["answer"] == "根据 [1]，请检查工作目录挂载情况。"
        assert len(data["citations"]) == 1

        sent_messages = captured["json"]["messages"]
        assert sent_messages[0]["role"] == "system"
        assert "[1]" in sent_messages[0]["content"] or "编号" in sent_messages[0]["content"]
        assert sent_messages[1] == {"role": "user", "content": "之前部署遇到问题"}
        assert sent_messages[2] == {"role": "assistant", "content": "请提供具体报错场景"}
        assert sent_messages[3]["role"] == "user"
        assert "[1]" in sent_messages[3]["content"]
        assert "真实磁盘 Markdown 正文：FastAPI 启动报错通常由于工作目录未挂载导致。" in sent_messages[3]["content"]
        assert "用户问题：FastAPI 启动报错怎么办" in sent_messages[3]["content"]
    finally:
        tc.__exit__(None, None, None)


def test_rag_ask_empty_retrieval_skips_llm(
    isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    tc, headers = _create_online_client(monkeypatch)
    try:
        called = False

        def fake_post(*args, **kwargs):
            nonlocal called
            called = True
            raise AssertionError("httpx.post should not be called when retrieval is empty")

        monkeypatch.setattr(httpx, "post", fake_post)

        resp = tc.post(
            "/api/v1/knowledge/rag-ask",
            headers=headers,
            json={"question": "量子纠缠实验步骤是什么"},
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["available"] is True
        assert data["citations"] == []
        assert data["message"] == "未命中本地资料"
        assert "未检索到" in data["answer"]
        assert called is False
    finally:
        tc.__exit__(None, None, None)


def test_report_ai_polish_not_found(client: TestClient, auth_headers: dict[str, str]):
    resp = client.post(
        "/api/v1/reports/nonexistent-report-id/ai-polish",
        headers=auth_headers,
        json={},
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "E-2001"


def test_report_ai_polish_offline_and_online_preserves_manual_edit(
    isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    # 1. Offline mode: create daily report, edit it manually (status='edited', version=2)
    from app.main import create_app

    monkeypatch.setenv("LLM_API_KEY", "")
    reset_settings_cache()
    app = create_app()
    with TestClient(app) as tc:
        token = tc.post("/api/v1/auth/login", json={"password": "test-pass-123"}).json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        target_date = "2026-11-28"
        gen = tc.post(
            "/api/v1/reports/daily/generate",
            headers=headers,
            json={"date": target_date, "force_new_version": False},
        )
        assert gen.status_code == 200
        report_id = gen.json()["data"]["id"]

        edited_body = "## 今日完成\n\n- 人工精修内容：完成核心接口联调与压测\n\n## 进行中与卡点\n\n- 无\n\n## 明日预设\n\n- 上线回归"
        edit = tc.put(
            f"/api/v1/reports/{report_id}",
            headers=headers,
            json={"content": edited_body},
        )
        assert edit.status_code == 200
        edited_data = edit.json()["data"]
        assert edited_data["status"] == "edited"
        assert edited_data["version"] == 2

        report_file = isolated_env["worklog"] / edited_data["file_path"]
        bytes_before = report_file.read_bytes()

        # Empty JSON body {} and omitted JSON body both work cleanly
        offline_resp = tc.post(
            f"/api/v1/reports/{report_id}/ai-polish",
            headers=headers,
            json={},
        )
        assert offline_resp.status_code == 200
        offline_data = offline_resp.json()["data"]
        assert offline_data["available"] is False
        assert offline_data["report_id"] == report_id
        assert offline_data["style"] == "concise"
        assert offline_data["original_content"] == edited_body
        assert offline_data["polished_content"] == edited_body
        assert "LLM" in offline_data["message"]

        omitted_resp = tc.post(
            f"/api/v1/reports/{report_id}/ai-polish",
            headers=headers,
        )
        assert omitted_resp.status_code == 200
        assert omitted_resp.json()["data"]["style"] == "concise"

        # Verify untouched on disk and DB after offline polish
        assert report_file.read_bytes() == bytes_before
        after_offline = tc.get(f"/api/v1/reports/{report_id}", headers=headers).json()["data"]
        assert after_offline["status"] == "edited"
        assert after_offline["version"] == 2
        assert after_offline["content"] == edited_body
        versions_before = len(after_offline["versions"])

    # 2. Online mode: verify mocked LLM call, prompt style/instructions, and DB/disk untouched
    tc_on, on_headers = _create_online_client(monkeypatch)
    try:
        captured: dict = {}

        def fake_post(url: str, *, headers: dict, json: dict, timeout: float):
            captured["json"] = json
            captured["timeout"] = timeout
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = {
                "choices": [{"message": {"content": "## 领导摘要\n\n- 完成核心接口联调与压测"}}]
            }
            return resp

        monkeypatch.setattr(httpx, "post", fake_post)

        online_resp = tc_on.post(
            f"/api/v1/reports/{report_id}/ai-polish",
            headers=on_headers,
            json={"style": "executive", "instructions": "突出风险与里程碑"},
        )
        assert online_resp.status_code == 200
        online_data = online_resp.json()["data"]
        assert online_data["available"] is True
        assert online_data["report_id"] == report_id
        assert online_data["style"] == "executive"
        assert online_data["original_content"] == edited_body
        assert online_data["polished_content"] == "## 领导摘要\n\n- 完成核心接口联调与压测"
        assert online_data["message"] == "ok"

        sent_messages = captured["json"]["messages"]
        assert "领导" in sent_messages[0]["content"] or "摘要" in sent_messages[0]["content"]
        assert "突出风险与里程碑" in sent_messages[1]["content"]
        assert "人工精修内容：完成核心接口联调与压测" in sent_messages[1]["content"]

        # Verify untouched on disk and DB after online polish
        assert report_file.read_bytes() == bytes_before
        after_online = tc_on.get(f"/api/v1/reports/{report_id}", headers=on_headers).json()["data"]
        assert after_online["status"] == "edited"
        assert after_online["version"] == 2
        assert after_online["content"] == edited_body
        assert len(after_online["versions"]) == versions_before
    finally:
        tc_on.__exit__(None, None, None)


def test_problem_ai_suggest_not_found(client: TestClient, auth_headers: dict[str, str]):
    resp = client.post(
        "/api/v1/problems/nonexistent-problem-id/ai-suggest",
        headers=auth_headers,
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "E-2001"


def test_problem_ai_suggest_offline_fallback(client: TestClient, auth_headers: dict[str, str]):
    pr = client.post(
        "/api/v1/problems",
        headers=auth_headers,
        json={
            "title": "生产环境连接池耗尽",
            "phenomenon": "高峰期接口大量 504 超时",
            "severity": "critical",
            "status": "investigating",
        },
    )
    assert pr.status_code == 201
    prob_id = pr.json()["data"]["id"]

    resp = client.post(f"/api/v1/problems/{prob_id}/ai-suggest", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["available"] is False
    assert data["problem_id"] == prob_id
    assert isinstance(data["root_cause_suggestions"], list)
    assert len(data["root_cause_suggestions"]) >= 1
    assert isinstance(data["action_items"], list)
    assert len(data["action_items"]) >= 1
    assert "### 可能根因假设" in data["summary_markdown"]
    assert "### 推荐行动项" in data["summary_markdown"]
    assert "LLM" in data["message"]


def test_problem_ai_suggest_online_context_and_json_parse(
    isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    tc, headers = _create_online_client(monkeypatch)
    try:
        proj = tc.post("/api/v1/projects", headers=headers, json={"name": "Apollo"}).json()["data"]

        # Historical resolved problem in the same project
        hist = tc.post(
            "/api/v1/problems",
            headers=headers,
            json={
                "title": "历史 Redis 连接超时",
                "phenomenon": "偶发 ReadTimeout",
                "root_cause": "连接池最大连接数过小且未开启 keepalive",
                "solution": "调大 max_connections 并启用 socket_keepalive",
                "status": "resolved",
                "project_id": proj["id"],
                "severity": "high",
            },
        )
        assert hist.status_code == 201

        # Current open problem
        curr = tc.post(
            "/api/v1/problems",
            headers=headers,
            json={
                "title": "缓存穿透导致延迟飙升",
                "phenomenon": "特定空 key 请求激增，P99 达到 2.3s",
                "status": "open",
                "project_id": proj["id"],
                "severity": "high",
            },
        )
        assert curr.status_code == 201
        curr_id = curr.json()["data"]["id"]

        # Related record
        rec = tc.post(
            "/api/v1/records",
            headers=headers,
            json={
                "title": "慢查询抓包记录",
                "content": "观测到大量 user:null 查询直接穿透到主库。",
                "problem_id": curr_id,
                "project_id": proj["id"],
            },
        )
        assert rec.status_code == 201

        captured: dict = {}

        def fake_post(url: str, *, headers: dict, json: dict, timeout: float):
            captured["json"] = json
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": '```json\n{"root_cause_suggestions": ["空值未缓存导致请求直达数据库", "缺少布隆过滤器拦截非法 key"], "action_items": ["为空查询增加短 TTL 缓存", "在网关或服务层引入布隆过滤器"]}\n```'
                        }
                    }
                ]
            }
            return resp

        monkeypatch.setattr(httpx, "post", fake_post)

        resp = tc.post(f"/api/v1/problems/{curr_id}/ai-suggest", headers=headers)
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["available"] is True
        assert data["problem_id"] == curr_id
        assert data["message"] == "ok"
        assert data["root_cause_suggestions"] == [
            "空值未缓存导致请求直达数据库",
            "缺少布隆过滤器拦截非法 key",
        ]
        assert data["action_items"] == [
            "为空查询增加短 TTL 缓存",
            "在网关或服务层引入布隆过滤器",
        ]
        assert "### 可能根因假设" in data["summary_markdown"]
        assert "### 推荐行动项" in data["summary_markdown"]
        assert "空值未缓存导致请求直达数据库" in data["summary_markdown"]

        user_prompt = captured["json"]["messages"][1]["content"]
        assert "特定空 key 请求激增，P99 达到 2.3s" in user_prompt
        assert "观测到大量 user:null 查询直接穿透到主库。" in user_prompt
        assert "历史 Redis 连接超时" in user_prompt
        assert "调大 max_connections 并启用 socket_keepalive" in user_prompt

        # Non-JSON plain text bullet fallback preserves suggestions instead of dropping output
        def fake_post_plain(url: str, *, headers: dict, json: dict, timeout: float):
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": "可能根因：\n- 空 key 未命中缓存直接回源\n\n推荐行动：\n1. 对空结果设置短 TTL 缓存"
                        }
                    }
                ]
            }
            return resp

        monkeypatch.setattr(httpx, "post", fake_post_plain)
        plain_resp = tc.post(f"/api/v1/problems/{curr_id}/ai-suggest", headers=headers)
        assert plain_resp.status_code == 200
        plain_data = plain_resp.json()["data"]
        assert plain_data["available"] is True
        assert plain_data["root_cause_suggestions"] == ["空 key 未命中缓存直接回源"]
        assert plain_data["action_items"] == ["对空结果设置短 TTL 缓存"]
    finally:
        tc.__exit__(None, None, None)


def test_clean_str_list_skips_none():
    assert _clean_str_list([None, "  ", "有效原因", None, "  排查连接池  "]) == [
        "有效原因",
        "排查连接池",
    ]
    assert _clean_str_list(None) == []
    assert _clean_str_list("  单条建议  ") == ["单条建议"]


def test_system_llm_runtime_config_encryption_hydration_and_probe(
    isolated_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
):
    """Runtime UI/API LLM settings persist encrypted in app_config, hydrate at startup, and probe cleanly."""
    import sqlite3
    import httpx
    from unittest.mock import MagicMock
    from app.main import create_app

    reset_settings_cache()
    app1 = create_app()
    with TestClient(app1) as tc1:
        tok = tc1.post("/api/v1/auth/login", json={"password": "test-pass-123"}).json()["data"]["access_token"]
        hdrs = {"Authorization": f"Bearer {tok}"}

        g0 = tc1.get("/api/v1/system/llm-config", headers=hdrs)
        assert g0.status_code == 200
        d0 = g0.json()["data"]
        assert d0["configured"] is False
        assert d0["key_source"] == "none"

        put_res = tc1.put(
            "/api/v1/system/llm-config",
            headers=hdrs,
            json={
                "api_url": "https://api.siliconflow.cn/v1/",
                "model": "Qwen/Qwen2.5-72B-Instruct",
                "api_key": "sk-runtime-secret-123456",
            },
        )
        assert put_res.status_code == 200
        pd = put_res.json()["data"]
        assert pd["configured"] is True
        assert pd["key_source"] == "database"
        assert pd["has_db_key"] is True
        assert pd["api_url"] == "https://api.siliconflow.cn/v1"
        assert pd["model"] == "Qwen/Qwen2.5-72B-Instruct"
        assert "123456" not in pd["api_key_masked"]

        # Verify raw DB stores enc_v1 ciphertext rather than plaintext key
        with sqlite3.connect(isolated_env["data"] / "worklog.db") as conn:
            row = conn.execute("SELECT value FROM app_config WHERE key = 'system:llm_config'").fetchone()
        assert row is not None
        assert "sk-runtime-secret-123456" not in row[0]
        assert "enc_v1$" in row[0]

        # Probe connectivity endpoint with mocked httpx.post
        captured: dict[str, object] = {}

        def fake_probe(url: str, *, headers: dict, json: dict, timeout: float):
            captured["url"] = url
            captured["auth"] = headers.get("Authorization")
            captured["model"] = json.get("model")
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = {"choices": [{"message": {"content": "OK"}}]}
            return resp

        monkeypatch.setattr(httpx, "post", fake_probe)
        probe_res = tc1.post("/api/v1/system/llm-config/test", headers=hdrs, json={})
        assert probe_res.status_code == 200
        pr = probe_res.json()["data"]
        assert pr["ok"] is True
        assert pr["reply"] == "OK"
        assert captured["url"] == "https://api.siliconflow.cn/v1/chat/completions"
        assert captured["auth"] == "Bearer sk-runtime-secret-123456"
        assert captured["model"] == "Qwen/Qwen2.5-72B-Instruct"

    # Restart simulation: fresh create_app() hydrates persisted encrypted LLM config
    reset_settings_cache()
    app2 = create_app()
    with TestClient(app2) as tc2:
        tok2 = tc2.post("/api/v1/auth/login", json={"password": "test-pass-123"}).json()["data"]["access_token"]
        hdrs2 = {"Authorization": f"Bearer {tok2}"}

        g2 = tc2.get("/api/v1/system/llm-config", headers=hdrs2)
        assert g2.status_code == 200
        d2 = g2.json()["data"]
        assert d2["configured"] is True
        assert d2["key_source"] == "database"
        assert d2["model"] == "Qwen/Qwen2.5-72B-Instruct"

        clr = tc2.put("/api/v1/system/llm-config", headers=hdrs2, json={"clear_api_key": True})
        assert clr.status_code == 200
        assert clr.json()["data"]["configured"] is False
        assert clr.json()["data"]["has_db_key"] is False
