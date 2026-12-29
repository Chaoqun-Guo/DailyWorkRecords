from __future__ import annotations

import json
import socket
import sys

import httpx
import pytest
from fastapi.testclient import TestClient


@pytest.mark.unit
@pytest.mark.api
def test_daily_hotspots_ssrf_and_parsers(client: TestClient, auth_headers: dict[str, str]):
    mod = sys.modules["worklog_plugin_daily_hotspots"]

    # SSRF rejections for custom sources
    for bad_url in (
        "file:///etc/passwd",
        "http://localhost:8080/api/v1/system/health",
        "http://127.0.0.1:8081/test",
        "http://192.168.1.50/rss.xml",
        "http://10.0.0.5/api",
        "http://internal.local/feed",
    ):
        resp = client.post(
            "/api/v1/plugins/daily-hotspots/sources",
            headers=auth_headers,
            json={"name": "BadSource", "source_type": "rss", "url": bad_url, "topic_id": "tech"},
        )
        assert resp.status_code in (400, 403), f"Expected rejection for {bad_url}, got {resp.status_code}"

    # Atom XML parser
    atom = """<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>Tech Feed</title>
      <entry>
        <title>开源大模型推理提速 3 倍</title>
        <link href="https://example.org/ai-speedup" rel="alternate"/>
        <summary>&lt;p&gt;芯片算力优化实战&lt;/p&gt;</summary>
        <published>2026-12-05T09:00:00Z</published>
      </entry>
    </feed>"""
    atom_items = mod.parse_rss_or_atom(atom, max_items=10)
    assert len(atom_items) == 1
    assert atom_items[0]["title"] == "开源大模型推理提速 3 倍"
    assert atom_items[0]["link"] == "https://example.org/ai-speedup"
    assert "芯片算力优化实战" in atom_items[0]["summary"]

    # Custom nested JSON Feed parser
    raw_json = json.dumps(
        {
            "code": 0,
            "data": {
                "list": [
                    {
                        "headline": "A股半导体板块午后拉升",
                        "href": "https://finance.example.org/stock-1",
                        "desc": "芯片龙头股成交放量。",
                        "pubDate": "2026-12-05",
                    },
                    {
                        "headline": "Unsafe JS link",
                        "href": "javascript:alert(1)",
                        "desc": "dropped href",
                    },
                ]
            },
        },
        ensure_ascii=False,
    )
    json_items = mod.parse_json_feed(
        raw_json,
        items_path="data.list",
        title_field="headline",
        url_field="href",
        summary_field="desc",
    )
    assert len(json_items) == 2
    assert json_items[0]["title"] == "A股半导体板块午后拉升"
    assert json_items[0]["link"] == "https://finance.example.org/stock-1"
    assert json_items[1]["link"] == ""

    # HTML headline parser
    raw_html = """
    <html><body>
      <nav><a href="/home">首页导航</a></nav>
      <main>
        <a href="/news/military-carrier-2026">新型航母编队完成远海联合演习训练</a>
        <a href="javascript:void(0)">忽略脚本链接</a>
        <a href="/short">短</a>
      </main>
    </body></html>
    """
    html_items = mod.parse_html_headlines(raw_html, base_url="https://mil.example.org/", max_items=10)
    assert len(html_items) == 1
    assert html_items[0]["title"] == "新型航母编队完成远海联合演习训练"
    assert html_items[0]["link"] == "https://mil.example.org/news/military-carrier-2026"


@pytest.mark.api
@pytest.mark.integration
def test_daily_hotspots_full_workflow_focus_sources_fetch_briefing_and_save(
    client: TestClient,
    auth_headers: dict[str, str],
    isolated_env,
    monkeypatch: pytest.MonkeyPatch,
):
    mod = sys.modules["worklog_plugin_daily_hotspots"]

    # 1. Overview initializes default focus topics (tech/finance/military) and preset sources
    ov0 = client.get("/api/v1/plugins/daily-hotspots/overview", headers=auth_headers)
    assert ov0.status_code == 200
    d0 = ov0.json()["data"]
    topic_ids = [t["id"] for t in d0["focus"]["topics"]]
    assert {"tech", "finance", "military"}.issubset(set(topic_ids))
    assert len(d0["sources"]) >= 5

    # Disable presets during offline mocked test so we only fetch deterministic custom sources
    for src in d0["sources"]:
        if src["enabled"]:
            client.patch(
                f"/api/v1/plugins/daily-hotspots/sources/{src['id']}",
                headers=auth_headers,
                json={"enabled": False},
            )

    # 2. Mock DNS + HTTP fetch for custom RSS, JSON API, and HTML links sources
    monkeypatch.setattr(
        mod.socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )

    rss_xml = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel><title>TechRSS</title>
      <item>
        <title>新一代 AI Agent 框架发布</title>
        <link>https://news.example.com/ai-agent</link>
        <description>支持多智能体协同推理与开源部署。</description>
      </item>
      <item>
        <title>商业广告推广软文（应被屏蔽词过滤）</title>
        <link>https://news.example.com/ad-spam</link>
        <description>广告促销。</description>
      </item>
    </channel></rss>"""

    json_payload = json.dumps(
        {
            "items": [
                {
                    "title": "芯片ETF 与 A股科技指数同步走强",
                    "url": "https://fin.example.com/chip-etf",
                    "summary": "国产算力芯片与半导体板块成交额创新高。",
                }
            ]
        },
        ensure_ascii=False,
    )

    html_board = """
    <html><body>
      <a href="https://mil.example.com/carrier-drill">海军航母编队与舰载战机开展全天候演习</a>
    </body></html>
    """

    class FakeStreamResp:
        def __init__(self, text: str, ctype: str):
            self._bytes = text.encode("utf-8")
            self.status_code = 200
            self.headers = {"content-type": ctype}
            self.encoding = "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield self._bytes

    class FakeHttpxClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method: str, url: str, headers=None):
            if "rss" in url:
                return FakeStreamResp(rss_xml, "application/rss+xml")
            if "json" in url:
                return FakeStreamResp(json_payload, "application/json")
            return FakeStreamResp(html_board, "text/html")

    monkeypatch.setattr(mod.httpx, "Client", FakeHttpxClient)

    # Create custom RSS, JSON API, HTML links, and Manual stream sources
    s_rss = client.post(
        "/api/v1/plugins/daily-hotspots/sources",
        headers=auth_headers,
        json={"name": "自定义RSS", "source_type": "rss", "url": "https://news.example.com/rss.xml", "topic_id": "tech"},
    )
    assert s_rss.status_code == 201

    s_json = client.post(
        "/api/v1/plugins/daily-hotspots/sources",
        headers=auth_headers,
        json={"name": "自定义热榜JSON", "source_type": "json_feed", "url": "https://fin.example.com/hot.json", "topic_id": "finance"},
    )
    assert s_json.status_code == 201

    s_html = client.post(
        "/api/v1/plugins/daily-hotspots/sources",
        headers=auth_headers,
        json={"name": "军事榜单页", "source_type": "html_links", "url": "https://mil.example.com/board", "topic_id": "military"},
    )
    assert s_html.status_code == 201

    s_manual = client.post(
        "/api/v1/plugins/daily-hotspots/sources",
        headers=auth_headers,
        json={"name": "私人情报群快讯", "source_type": "manual_stream", "topic_id": "tech"},
    )
    assert s_manual.status_code == 201
    manual_id = s_manual.json()["data"]["id"]

    # 3. Fetch all enabled sources
    fetched = client.post("/api/v1/plugins/daily-hotspots/fetch", headers=auth_headers, json={})
    assert fetched.status_code == 200
    fdata = fetched.json()["data"]
    assert fdata["failed_sources"] == 0
    assert fdata["new_items"] == 4

    # 4. Update focus: add custom topic & mute keyword to verify live rescoring & mute filter
    topics_updated = list(d0["focus"]["topics"])
    topics_updated.append(
        {
            "id": "semiconductor",
            "name": "半导体供应链",
            "icon": "🔬",
            "enabled": True,
            "builtin": False,
            "keywords": ["芯片", "半导体", "光刻机"],
        }
    )
    upd_focus = client.put(
        "/api/v1/plugins/daily-hotspots/focus",
        headers=auth_headers,
        json={
            "topics": topics_updated,
            "boost_keywords": ["半导体"],
            "mute_keywords": ["广告推广"],
        },
    )
    assert upd_focus.status_code == 200

    # Add a custom manual item directly
    m_item = client.post(
        f"/api/v1/plugins/daily-hotspots/sources/{manual_id}/manual-item",
        headers=auth_headers,
        json={
            "title": "内部情报：某厂新一代 3nm 芯片流片成功",
            "link": "https://chip.example.com/3nm",
            "summary": "国产芯片算力能效大幅提升。",
            "topic_id": "semiconductor",
        },
    )
    assert m_item.status_code == 201
    assert "semiconductor" in m_item.json()["data"]["matched_topics"]

    ov1 = client.get("/api/v1/plugins/daily-hotspots/overview", headers=auth_headers).json()["data"]
    titles = [it["title"] for it in ov1["items"]]
    assert all("广告推广" not in t for t in titles)
    assert any("AI Agent" in t for t in titles)
    assert any("海军航母" in t for t in titles)
    assert any("3nm 芯片" in t for t in titles)

    # Filter by custom topic
    ov_semi = client.get("/api/v1/plugins/daily-hotspots/overview?topic=semiconductor", headers=auth_headers).json()["data"]
    assert len(ov_semi["items"]) >= 2

    # Pagination verification: seed additional manual items to span multiple pages
    for idx in range(1, 10):
        client.post(
            f"/api/v1/plugins/daily-hotspots/sources/{manual_id}/manual-item",
            headers=auth_headers,
            json={"title": f"分页热点测试条目 #{idx}", "topic_id": "tech"},
        )
    p1 = client.get("/api/v1/plugins/daily-hotspots/overview?page=1&page_size=5", headers=auth_headers).json()["data"]
    p2 = client.get("/api/v1/plugins/daily-hotspots/overview?page=2&page_size=5", headers=auth_headers).json()["data"]
    p_oob = client.get("/api/v1/plugins/daily-hotspots/overview?page=99&page_size=5", headers=auth_headers).json()["data"]
    assert p1["page"] == 1 and p1["page_size"] == 5 and len(p1["items"]) == 5
    assert p2["page"] == 2 and len(p2["items"]) == 5
    assert p1["total_filtered"] >= 13 and p1["total_pages"] >= 3
    assert {it["id"] for it in p1["items"]}.isdisjoint({it["id"] for it in p2["items"]})
    assert p_oob["page"] == p_oob["total_pages"]

    # Widget backward compatibility with ?limit=4
    w_ov = client.get("/api/v1/plugins/daily-hotspots/overview?limit=4", headers=auth_headers).json()["data"]
    assert len(w_ov["items"]) == 4

    # 5. Generate offline briefing & save to Knowledge and Record
    brief = client.post("/api/v1/plugins/daily-hotspots/briefing", headers=auth_headers, json={"use_ai": False})
    assert brief.status_code == 200
    bmd = brief.json()["data"]["briefing_markdown"]
    assert "今日热点" in bmd

    sk = client.post(
        "/api/v1/plugins/daily-hotspots/save",
        headers=auth_headers,
        json={
            "target": "knowledge",
            "title": "今日热点测试存档-知识",
            "content": bmd,
            "link": "https://chip.example.com/3nm",
            "tags": ["半导体"],
            "source_name": "今日热点聚合",
        },
    )
    assert sk.status_code == 201
    assert sk.json()["data"]["target"] == "knowledge"

    sr = client.post(
        "/api/v1/plugins/daily-hotspots/save",
        headers=auth_headers,
        json={
            "target": "record",
            "title": "今日热点测试存档-记录",
            "content": "重点关注航母演习与半导体指数。",
            "tags": ["股票", "军事"],
        },
    )
    assert sr.status_code == 201
    assert sr.json()["data"]["target"] == "record"

    # 6. Edit source metadata/URL (clears stale error & updates cached items) + SSRF validation on edit
    rss_id = s_rss.json()["data"]["id"]
    bad_edit = client.patch(
        f"/api/v1/plugins/daily-hotspots/sources/{rss_id}",
        headers=auth_headers,
        json={"url": "http://127.0.0.1:9999/evil.xml"},
    )
    assert bad_edit.status_code in (400, 403)
    empty_name_edit = client.patch(
        f"/api/v1/plugins/daily-hotspots/sources/{rss_id}",
        headers=auth_headers,
        json={"name": "   "},
    )
    assert empty_name_edit.status_code == 400
    good_edit = client.patch(
        f"/api/v1/plugins/daily-hotspots/sources/{rss_id}",
        headers=auth_headers,
        json={"name": "更新后的科技RSS", "url": "https://news.example.com/v2/rss.xml", "topic_id": "semiconductor"},
    )
    assert good_edit.status_code == 200
    assert good_edit.json()["data"]["name"] == "更新后的科技RSS"
    assert good_edit.json()["data"]["last_error"] == ""

    # 7. Delete custom source & verify integrity remains consistent (data isolated from worklog/)
    del_s = client.delete(f"/api/v1/plugins/daily-hotspots/sources/{manual_id}", headers=auth_headers)
    assert del_s.status_code == 200

    assert (isolated_env["data"] / "plugins" / "daily-hotspots" / "sources.json").is_file()
    integ = client.get("/api/v1/system/integrity-check", headers=auth_headers)
    assert integ.status_code == 200
    assert integ.json()["data"]["is_consistent"] is True


def test_daily_hotspots_unlimited_briefing_and_configurable_limits(
    client: TestClient, auth_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
):
    """Verify briefing avoids silent 20-item / 240-char / 1000-token truncation by default and honors user settings."""
    from app.services.llm_service import LLMService

    # Create a custom manual source and seed 25 items with long (>700 chars) summaries
    s_manual = client.post(
        "/api/v1/plugins/daily-hotspots/sources",
        headers=auth_headers,
        json={"name": "长文本热点测试源", "source_type": "manual_stream", "topic_id": "tech"},
    )
    assert s_manual.status_code == 201
    sid = s_manual.json()["data"]["id"]

    tail_marker = "TAIL_UNTRUNCATED_END_MARKER_9981"
    long_summary = ("这是用于验证今日热点早报不会被中间截断的完整长摘要内容。" * 25) + tail_marker
    assert len(long_summary) > 700

    for idx in range(1, 26):
        res_it = client.post(
            f"/api/v1/plugins/daily-hotspots/sources/{sid}/manual-item",
            headers=auth_headers,
            json={
                "title": f"热点条目-{idx:02d}",
                "link": f"https://hot.example.com/item/{idx}",
                "summary": long_summary if idx == 1 else f"第 {idx} 条完整摘要内容",
                "topic_id": "tech",
            },
        )
        assert res_it.status_code == 201

    # 1. Default config (0 = unlimited): offline briefing keeps all 25 items and full summary tail
    ov_all = client.get("/api/v1/plugins/daily-hotspots/overview?page=1&page_size=30", headers=auth_headers).json()["data"]
    item1 = next(it for it in ov_all["items"] if it["title"] == "热点条目-01")
    assert tail_marker in item1["summary"]

    off_brief = client.post(
        "/api/v1/plugins/daily-hotspots/briefing",
        headers=auth_headers,
        json={"use_ai": False},
    )
    assert off_brief.status_code == 200
    off_data = off_brief.json()["data"]
    assert off_data["item_count"] == 25
    assert off_data["total_candidates"] == 25
    assert off_data["truncated"] is False
    assert "热点条目-01" in off_data["briefing_markdown"]
    assert "热点条目-25" in off_data["briefing_markdown"]
    assert tail_marker in off_data["briefing_markdown"]

    # 2. Default config with AI enabled: sends all 25 items, full summary, and max_tokens=None
    captured: dict[str, object] = {}

    def fake_chat(self, messages, **kwargs):
        captured["messages"] = messages
        captured["max_tokens"] = kwargs.get("max_tokens")
        return {"available": True, "content": "## 今日热点早报\n\n完整 AI 输出", "message": "ok"}

    monkeypatch.setattr(LLMService, "is_configured", lambda self: True)
    monkeypatch.setattr(LLMService, "chat", fake_chat)

    ai_brief = client.post(
        "/api/v1/plugins/daily-hotspots/briefing",
        headers=auth_headers,
        json={"use_ai": True},
    )
    assert ai_brief.status_code == 200
    assert captured["max_tokens"] is None
    user_prompt = captured["messages"][1]["content"]
    assert "热点条目-25" in user_prompt
    assert tail_marker in user_prompt

    # 3. Custom limits configured in plugin settings are strictly respected
    cfg_upd = client.put(
        "/api/v1/plugins/daily-hotspots/settings",
        headers=auth_headers,
        json={
            "config": {
                "briefing_max_items": 5,
                "max_summary_chars": 40,
                "briefing_max_tokens": 350,
            }
        },
    )
    assert cfg_upd.status_code == 200

    captured.clear()
    ai_limited = client.post(
        "/api/v1/plugins/daily-hotspots/briefing",
        headers=auth_headers,
        json={"use_ai": True},
    )
    assert ai_limited.status_code == 200
    lim_data = ai_limited.json()["data"]
    assert lim_data["item_count"] == 5
    assert lim_data["total_candidates"] == 25
    assert lim_data["truncated"] is True
    assert captured["max_tokens"] == 350
    assert tail_marker not in captured["messages"][1]["content"]


def test_daily_hotspots_concurrent_fetch_does_not_clobber_sources_or_manual_items(client, auth_headers, monkeypatch):
    entry_mod = sys.modules["worklog_plugin_daily_hotspots"]
    created_during_fetch: dict[str, str] = {}

    def fake_fetch(ctx, url: str, accept: str, **kwargs):
        assert "network:outbound" in ctx.permissions
        if "concurrent-guard" not in created_during_fetch:
            created_during_fetch["concurrent-guard"] = "1"
            cs = client.post(
                "/api/v1/plugins/daily-hotspots/sources",
                headers=auth_headers,
                json={"name": "并发保护自定义源", "source_type": "manual_stream", "topic_id": "tech"},
            )
            assert cs.status_code == 201
            sid = cs.json()["data"]["id"]
            created_during_fetch["sid"] = sid
            mi = client.post(
                f"/api/v1/plugins/daily-hotspots/sources/{sid}/manual-item",
                headers=auth_headers,
                json={"title": "并发抓取期间写入的手工热点", "topic_id": "tech"},
            )
            assert mi.status_code == 201
        rss_xml = """<?xml version="1.0"?><rss version="2.0"><channel><title>Concurrent</title>
        <item><title>并发RSS新条目</title><link>https://news.example.com/conc1</link></item>
        </channel></rss>"""
        return rss_xml, url

    monkeypatch.setattr(entry_mod, "fetch_url_text_safely", fake_fetch)

    res = client.post("/api/v1/plugins/daily-hotspots/fetch", headers=auth_headers, json={})
    assert res.status_code == 200

    ov = client.get("/api/v1/plugins/daily-hotspots/overview?page_size=50", headers=auth_headers).json()["data"]
    source_ids = {s["id"] for s in ov["sources"]}
    item_titles = {it["title"] for it in ov["items"]}
    assert created_during_fetch["sid"] in source_ids
    assert "并发抓取期间写入的手工热点" in item_titles
    assert "并发RSS新条目" in item_titles


def test_daily_hotspots_filters_and_sorting(client, auth_headers, monkeypatch):
    import json
    from pathlib import Path
    from app.config import get_settings

    entry_mod = sys.modules["worklog_plugin_daily_hotspots"]
    monkeypatch.setattr(
        entry_mod.socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )

    # Create a manual_stream source and an rss source
    man_res = client.post(
        "/api/v1/plugins/daily-hotspots/sources",
        headers=auth_headers,
        json={"name": "测试手工流", "source_type": "manual_stream", "topic_id": "tech"},
    )
    assert man_res.status_code == 201
    man_sid = man_res.json()["data"]["id"]

    rss_res = client.post(
        "/api/v1/plugins/daily-hotspots/sources",
        headers=auth_headers,
        json={"name": "测试RSS源", "source_type": "rss", "url": "https://news.example.com/filter-rss.xml", "topic_id": "other"},
    )
    assert rss_res.status_code == 201
    rss_sid = rss_res.json()["data"]["id"]

    # Configure a boost keyword so Beta reaches score >= 10 (2 topic keywords +8, boost +5) while Alpha stays score=0
    client.put(
        "/api/v1/plugins/daily-hotspots/focus",
        headers=auth_headers,
        json={
            "topics": [
                {"id": "tech", "name": "科技AI", "icon": "🤖", "enabled": True, "builtin": True, "keywords": ["AI大模型", "发布"]},
            ],
            "boost_keywords": ["深度突破"],
            "mute_keywords": [],
        },
    )

    def fake_fetch(ctx, url: str, accept: str, **kwargs):
        assert "network:outbound" in ctx.permissions
        return (
            """<?xml version="1.0"?><rss version="2.0"><channel><title>FilterFeed</title>
            <item><title>Alpha 普通资讯</title><link>https://news.example.com/a1</link><description>无关日常简讯</description></item>
            <item><title>Beta AI大模型 深度突破发布</title><link>https://news.example.com/b2</link><description>AI大模型实现深度突破</description></item>
            </channel></rss>""",
            url,
        )

    monkeypatch.setattr(entry_mod, "fetch_url_text_safely", fake_fetch)
    assert client.post("/api/v1/plugins/daily-hotspots/fetch", headers=auth_headers, json={"source_id": rss_sid}).status_code == 200

    # Add a manual item with different date to test date range & fetched_at sorting
    assert (
        client.post(
            f"/api/v1/plugins/daily-hotspots/sources/{man_sid}/manual-item",
            headers=auth_headers,
            json={"title": "Gamma AI大模型 行业评论", "summary": "观察笔记", "topic_id": "tech"},
        ).status_code
        == 201
    )

    # Adjust fetched_at timestamps in items.json for deterministic date & sort assertions
    items_file = Path(get_settings().worklog_data_dir) / "plugins" / "daily-hotspots" / "items.json"
    saved_items = json.loads(items_file.read_text(encoding="utf-8"))
    for it in saved_items:
        if "Alpha" in it["title"]:
            it["fetched_at"] = "2026-12-01T08:00:00+08:00"
        elif "Beta" in it["title"]:
            it["fetched_at"] = "2026-12-03T12:00:00+08:00"
        elif "Gamma" in it["title"]:
            it["fetched_at"] = "2026-12-05T15:00:00+08:00"
    items_file.write_text(json.dumps(saved_items, ensure_ascii=False, indent=2), encoding="utf-8")

    # 1. source_type filter
    only_manual = client.get("/api/v1/plugins/daily-hotspots/overview?source_type=manual_stream&page_size=50", headers=auth_headers).json()["data"]["items"]
    assert [it["title"] for it in only_manual] == ["Gamma AI大模型 行业评论"]

    # 2. match_status filter (high vs unmatched vs matched)
    high_items = client.get("/api/v1/plugins/daily-hotspots/overview?match_status=high&page_size=50", headers=auth_headers).json()["data"]["items"]
    assert len(high_items) == 1 and "Beta" in high_items[0]["title"]

    unmatched_items = client.get("/api/v1/plugins/daily-hotspots/overview?match_status=unmatched&page_size=50", headers=auth_headers).json()["data"]["items"]
    assert len(unmatched_items) == 1 and "Alpha" in unmatched_items[0]["title"]

    # 3. date range filter
    mid_range = client.get("/api/v1/plugins/daily-hotspots/overview?start_date=2026-12-02&end_date=2026-12-04&page_size=50", headers=auth_headers).json()["data"]["items"]
    assert [it["title"] for it in mid_range] == ["Beta AI大模型 深度突破发布"]

    # 4. keyword search matches matched_keywords / title
    q_res = client.get("/api/v1/plugins/daily-hotspots/overview?q=深度突破&page_size=50", headers=auth_headers).json()["data"]["items"]
    assert len(q_res) == 1 and "Beta" in q_res[0]["title"]

    # 5. sorting (-fetched_at vs fetched_at vs title)
    desc_items = client.get(
        f"/api/v1/plugins/daily-hotspots/overview?source_id={rss_sid}&sort=-fetched_at&page_size=50",
        headers=auth_headers,
    ).json()["data"]["items"]
    assert [it["title"] for it in desc_items] == ["Beta AI大模型 深度突破发布", "Alpha 普通资讯"]

    asc_items = client.get(
        f"/api/v1/plugins/daily-hotspots/overview?source_id={rss_sid}&sort=fetched_at&page_size=50",
        headers=auth_headers,
    ).json()["data"]["items"]
    assert [it["title"] for it in asc_items] == ["Alpha 普通资讯", "Beta AI大模型 深度突破发布"]

    title_items = client.get(
        f"/api/v1/plugins/daily-hotspots/overview?source_id={rss_sid}&sort=title&page_size=50",
        headers=auth_headers,
    ).json()["data"]["items"]
    assert [it["title"] for it in title_items] == ["Alpha 普通资讯", "Beta AI大模型 深度突破发布"]


def test_daily_hotspots_batch_sources_items_and_selected_briefing(client, auth_headers):
    # Create two custom manual sources
    s1 = client.post(
        "/api/v1/plugins/daily-hotspots/sources",
        headers=auth_headers,
        json={"name": "批量测试源1", "source_type": "manual_stream", "topic_id": "tech"},
    )
    assert s1.status_code == 201
    sid1 = s1.json()["data"]["id"]

    s2 = client.post(
        "/api/v1/plugins/daily-hotspots/sources",
        headers=auth_headers,
        json={"name": "批量测试源2", "source_type": "manual_stream", "topic_id": "tech"},
    )
    assert s2.status_code == 201
    sid2 = s2.json()["data"]["id"]

    # Add 3 hotspot items
    item_ids: list[str] = []
    for idx in range(1, 4):
        sid = sid1 if idx <= 2 else sid2
        r = client.post(
            f"/api/v1/plugins/daily-hotspots/sources/{sid}/manual-item",
            headers=auth_headers,
            json={"title": f"批量热点-{idx}", "summary": f"摘要内容-{idx}", "topic_id": "tech"},
        )
        assert r.status_code == 201
        item_ids.append(r.json()["data"]["id"])

    # 1. Batch disable & re-enable sources
    dis_res = client.post(
        "/api/v1/plugins/daily-hotspots/sources/batch",
        headers=auth_headers,
        json={"ids": [sid1, sid2], "action": "disable"},
    )
    assert dis_res.status_code == 200 and dis_res.json()["data"]["affected"] == 2
    ov_dis = client.get("/api/v1/plugins/daily-hotspots/overview", headers=auth_headers).json()["data"]["sources"]
    assert all(not s["enabled"] for s in ov_dis if s["id"] in {sid1, sid2})

    en_res = client.post(
        "/api/v1/plugins/daily-hotspots/sources/batch",
        headers=auth_headers,
        json={"ids": [sid1, sid2], "action": "enable"},
    )
    assert en_res.status_code == 200 and en_res.json()["data"]["affected"] == 2

    # 2. Briefing restricted to selected item_ids
    brief_sel = client.post(
        "/api/v1/plugins/daily-hotspots/briefing",
        headers=auth_headers,
        json={"use_ai": False, "item_ids": [item_ids[0], item_ids[2]]},
    )
    assert brief_sel.status_code == 200
    bdata = brief_sel.json()["data"]
    assert bdata["item_count"] == 2
    assert "批量热点-1" in bdata["briefing_markdown"]
    assert "批量热点-3" in bdata["briefing_markdown"]
    assert "批量热点-2" not in bdata["briefing_markdown"]

    # 3. Batch save selected items to Knowledge and Records
    save_k = client.post(
        "/api/v1/plugins/daily-hotspots/items/batch",
        headers=auth_headers,
        json={"ids": [item_ids[0], item_ids[1]], "action": "save_knowledge"},
    )
    assert save_k.status_code == 200 and save_k.json()["data"]["affected"] == 2
    k_titles = {a["title"] for a in client.get("/api/v1/knowledge/articles?page_size=50", headers=auth_headers).json()["data"]["items"]}
    assert {"批量热点-1", "批量热点-2"}.issubset(k_titles)

    save_r = client.post(
        "/api/v1/plugins/daily-hotspots/items/batch",
        headers=auth_headers,
        json={"ids": [item_ids[2]], "action": "save_record"},
    )
    assert save_r.status_code == 200 and save_r.json()["data"]["affected"] == 1
    r_titles = {rec["title"] for rec in client.get("/api/v1/records?limit=50", headers=auth_headers).json()["data"]["items"]}
    assert "批量热点-3" in r_titles

    # 4. Batch delete items & confirm source item_count drops accurately
    del_items = client.post(
        "/api/v1/plugins/daily-hotspots/items/batch",
        headers=auth_headers,
        json={"ids": [item_ids[0], item_ids[1]], "action": "delete"},
    )
    assert del_items.status_code == 200 and del_items.json()["data"]["affected"] == 2
    ov_after_del = client.get("/api/v1/plugins/daily-hotspots/overview?page_size=50", headers=auth_headers).json()["data"]
    rem_titles = {it["title"] for it in ov_after_del["items"]}
    assert "批量热点-1" not in rem_titles and "批量热点-2" not in rem_titles and "批量热点-3" in rem_titles
    s1_meta = next(s for s in ov_after_del["sources"] if s["id"] == sid1)
    assert s1_meta["item_count"] == 0

    # 5. Batch delete sources also removes their cached items
    del_src = client.post(
        "/api/v1/plugins/daily-hotspots/sources/batch",
        headers=auth_headers,
        json={"ids": [sid1, sid2], "action": "delete"},
    )
    assert del_src.status_code == 200 and del_src.json()["data"]["affected"] == 2
    ov_final = client.get("/api/v1/plugins/daily-hotspots/overview?page_size=50", headers=auth_headers).json()["data"]
    assert all(s["id"] not in {sid1, sid2} for s in ov_final["sources"])
    assert all(it["title"] != "批量热点-3" for it in ov_final["items"])


@pytest.mark.integration
def test_36kr_preset_upgrade_and_non_feed_response(client, auth_headers, isolated_env, monkeypatch):
    mod = sys.modules["worklog_plugin_daily_hotspots"]
    prefix = "/api/v1/plugins/daily-hotspots"
    old = "https://36kr.com/feed"
    new = "https://www.36kr.com/feed"

    def overview():
        return client.get(prefix + "/overview?matched_only=false", headers=auth_headers).json()["data"]

    def fetch():
        return client.post(prefix + "/fetch", headers=auth_headers, json={}).json()["data"]

    src = next(s for s in overview()["sources"] if s["id"] == "preset-36kr")
    assert src["url"] == new
    store = isolated_env["data"] / "plugins" / "daily-hotspots" / "sources.json"
    legacy = dict(src, url=old, enabled=False, name="保留名称", topic_id="finance")
    custom = dict(src, id="custom-36kr", url=old, builtin=False)
    store.write_text(json.dumps([legacy, custom]), encoding="utf-8")
    before = store.read_bytes()
    assert overview()["sources"] == [dict(legacy, url=new), custom]
    assert store.read_bytes() == before
    for override in ({"url": old + "?custom=1"}, {"source_type": "html_links"}, {"builtin": False}):
        changed = dict(legacy, **override)
        store.write_text(json.dumps([changed]), encoding="utf-8")
        assert overview()["sources"] == [changed]

    store.write_text(json.dumps([dict(legacy, enabled=True), custom]), encoding="utf-8")
    broken = set()
    calls = []

    def read(ctx, url, *args, **kwargs):
        calls.append(url)
        if url in broken:
            return "\ufeff  <!DOCTYPE html>\n<html><body>unclosed", url
        return f"<rss><channel><item><title>测试快讯</title><link>{url}/1</link></item></channel></rss>", url

    monkeypatch.setattr(mod, "fetch_url_text_safely", read)
    assert fetch()["new_items"] == 2
    assert calls == [new, old]
    broken.add(new)
    result = fetch()
    assert (result["failed_sources"], result["fetched_sources"], result["new_items"]) == (1, 1, 0)
    snapshot = overview()
    assert "HTML" in snapshot["sources"][0]["last_error"]
    assert {item["source_id"] for item in snapshot["items"]} == {"custom-36kr", "preset-36kr"}
    broken.clear()
    assert fetch()["new_items"] == 0
    assert not overview()["sources"][0]["last_error"]
