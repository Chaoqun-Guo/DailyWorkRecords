"""Interleave plugin HTTP requests while the upstream transport is waiting."""
import socket
import sys

import pytest

pytestmark = pytest.mark.integration
RSS = "/api/v1/plugins/rss-digest"
HOT = "/api/v1/plugins/daily-hotspots"


@pytest.fixture
def api(client, auth_headers, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("93.184.216.34", 443))])

    def request(method, path, **data):
        result = client.request(method, path, headers=auth_headers, json=data or None)
        assert result.is_success, (path, result.status_code)
        return result.json()["data"]

    return request


def xml(name):
    return f"<rss><channel><item><title>{name}</title><link>https://test.example/{name}</link></item></channel></rss>"


def test_rss_refresh_preserves_edits_and_cache_deletion(api, monkeypatch):
    rss = sys.modules["worklog_plugin_rss_digest"]
    fid = api("POST", RSS + "/feeds", url="https://test.example/rss")["id"]
    monkeypatch.setattr(rss, "fetch_feed_xml_safely", lambda ctx, url, **kw: (xml("old"), url))
    assert api("POST", RSS + "/fetch")["new_items"] == 1
    iid = api("GET", RSS + "/items")["items"][0]["id"]

    def edit(ctx, url, **kw):
        api("POST", RSS + "/feeds", url="https://test.example/new")
        api("PATCH", RSS + "/feeds/" + fid, name="renamed", tags=["new"])
        api("POST", RSS + "/items/batch", action="delete", ids=[iid])
        return xml("old").replace("</channel>", "<item><title>fresh</title></item></channel>"), url

    monkeypatch.setattr(rss, "fetch_feed_xml_safely", edit)
    result = api("POST", RSS + "/fetch", feed_id=fid)
    assert result["new_items"] == 1 and result["failed_feeds"] == 0
    assert len(api("GET", RSS + "/feeds")["items"]) == 2
    item, = api("GET", RSS + "/items")["items"]
    assert (item["title"], item["feed_name"], item["tags"]) == ("fresh", "renamed", ["new"])
    api("POST", RSS + "/items/batch", action="delete", ids=[item["id"]])
    assert all(f["item_count"] == 0 for f in api("GET", RSS + "/feeds")["items"])


@pytest.mark.parametrize("base", [RSS, HOT])
@pytest.mark.parametrize("operation", ["delete", "change", "overlap"])
def test_obsolete_response_never_overwrites_current_source(api, monkeypatch, base, operation):
    if base == RSS:
        mod = sys.modules["worklog_plugin_rss_digest"]
        fn, kind, resource = "fetch_feed_xml_safely", "feeds", "/feeds"
        sid = api("POST", RSS + resource, url="https://test.example/first")["id"]
        args = {"feed_id": sid}
    else:
        mod = sys.modules["worklog_plugin_daily_hotspots"]
        fn, kind, resource = "fetch_url_text_safely", "sources", "/sources"
        sid = "preset-36kr"
        args = {"source_id": sid}

    def delayed(ctx, url, *a, **kw):
        if operation == "delete":
            api("DELETE", base + resource + "/" + sid)
            if base == HOT:
                api("POST", HOT + "/sources/restore-presets")
        elif operation == "change":
            api("PATCH", base + resource + "/" + sid, url="https://test.example/changed")
        else:
            monkeypatch.setattr(mod, fn, lambda ctx, url, *a, **kw: (xml("new"), url))
            assert api("POST", base + "/fetch", **args)["new_items"] == 1
        return xml("obsolete"), url

    monkeypatch.setattr(mod, fn, delayed)
    result = api("POST", base + "/fetch", **args)
    if base == RSS:
        sources = api("GET", RSS + "/feeds")["items"]
        items = api("GET", RSS + "/items")["items"]
        if operation == "delete":
            assert not sources
    else:
        snapshot = api("GET", HOT + "/overview?matched_only=false")
        sources, items = snapshot["sources"], snapshot["items"]
    if operation == "change":
        current = next(s for s in sources if s["id"] == sid)
        assert current["url"].endswith("/changed") and not current.get("last_fetched_at")
    assert [i["title"] for i in items] == (["new"] if operation == "overlap" else [])
    assert result["discarded_" + kind] == 1
    assert result["new_items"] == result["fetched_" + kind] == result["failed_" + kind] == 0


def test_empty_hotspots_stay_empty_until_restored(api, monkeypatch):
    sources = api("GET", HOT + "/overview")["sources"]
    ids = [s["id"] for s in sources]
    assert api("POST", HOT + "/sources/batch", ids=ids, action="delete")["affected"] == len(ids)
    assert api("GET", HOT + "/overview")["sources"] == []
    calls = []
    monkeypatch.setattr(sys.modules["worklog_plugin_daily_hotspots"], "fetch_url_text_safely",
                        lambda *a, **kw: calls.append(1))
    assert api("POST", HOT + "/fetch")["fetched_sources"] == 0
    assert not calls
    assert api("POST", HOT + "/sources/restore-presets")["added"] == len(ids)


def test_disable_while_refreshing_discards_failure_and_skips_queued_source(api, monkeypatch):
    hot = sys.modules["worklog_plugin_daily_hotspots"]
    sources = api("GET", HOT + "/overview")["sources"]
    ids = [s["id"] for s in sources if s["enabled"]]
    calls = []

    def disable(ctx, url, *a, **kw):
        calls.append(url)
        api("POST", HOT + "/sources/batch", ids=ids, action="disable")
        raise TimeoutError

    monkeypatch.setattr(hot, "fetch_url_text_safely", disable)
    result = api("POST", HOT + "/fetch")
    assert len(ids) > 1 and len(calls) == 1
    assert result["discarded_sources"] == len(ids) and result["failed_sources"] == 0
    assert all(not s["last_error"] and not s["enabled"] for s in api("GET", HOT + "/overview")["sources"])


def test_rss_batch_unknown_action_is_not_delete(api, client, auth_headers):
    feed = api("POST", RSS + "/feeds", url="https://test.example/first")
    res = client.post(RSS + "/feeds/batch", headers=auth_headers, json={"ids": [feed["id"]], "action": "typo"})
    assert res.status_code == 400
    assert api("GET", RSS + "/feeds")["items"] == [feed]


@pytest.mark.parametrize("plugin,filename,content", [
    ("daily-hotspots", "sources.json", b"null"),
    ("daily-hotspots", "items.json", b"{}"),
    ("rss-digest", "feeds.json", b"["),
    ("rss-digest", "items.json", b"[null]"),
])
def test_corrupt_store_refuses_refresh(client, auth_headers, isolated_env, plugin, filename, content):
    path = isolated_env["data"] / "plugins" / plugin / filename
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(content)
    r = client.post(f"/api/v1/plugins/{plugin}/fetch", headers=auth_headers, json={})
    assert r.status_code == 500 and r.json()["code"] == "E-5001"
    assert path.read_bytes() == content


@pytest.mark.parametrize("base", [RSS, HOT])
def test_latest_failure_survives_older_success_and_retry_clears_it(api, monkeypatch, base):
    if base == RSS:
        mod = sys.modules["worklog_plugin_rss_digest"]
        fn, kind = "fetch_feed_xml_safely", "feeds"
        args = {"feed_id": api("POST", RSS + "/feeds", url="https://test.example/rss")["id"]}
    else:
        mod = sys.modules["worklog_plugin_daily_hotspots"]
        fn, kind = "fetch_url_text_safely", "sources"
        args = {"source_id": "preset-36kr"}

    def snapshot():
        if base == RSS:
            return api("GET", RSS + "/feeds")["items"][0], api("GET", RSS + "/items")["items"]
        overview = api("GET", HOT + "/overview?matched_only=false")
        source = next(s for s in overview["sources"] if s["id"] == args["source_id"])
        return source, overview["items"]

    def timeout(ctx, url, *a, **kw):
        raise TimeoutError()

    newer = {}

    def delayed(ctx, url, *a, **kw):
        monkeypatch.setattr(mod, fn, timeout)
        newer.update(api("POST", base + "/fetch", **args))
        return xml("obsolete"), url

    monkeypatch.setattr(mod, fn, delayed)
    previous = api("POST", base + "/fetch", **args)
    assert newer["failed_" + kind] == 1 and newer["fetched_" + kind] == 0
    source, items = snapshot()
    assert previous["discarded_" + kind] == 1 and not items
    assert "TimeoutError" in source["last_error"]
    monkeypatch.setattr(mod, fn, lambda ctx, url, *a, **kw: (xml("retry"), url))
    assert api("POST", base + "/fetch", **args)["new_items"] == 1
    source, items = snapshot()
    assert not source["last_error"] and [i["title"] for i in items] == ["retry"]
