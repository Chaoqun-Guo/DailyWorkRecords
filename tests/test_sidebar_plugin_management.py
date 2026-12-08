"""Tests for sidebar plugin categorization and navigation preferences API."""

from __future__ import annotations

from fastapi.testclient import TestClient


EXPECTED_DEFAULT_PINNED = [
    "daily-hotspots",
    "web-clipper",
    "focus-timer",
    "pdf-toolkit",
    "image-studio",
    "habit-okr",
    "workflow-pipelines",
]
EXPECTED_CATEGORIES = ["capture", "media", "knowledge", "personal", "automation"]


def test_plugins_include_valid_category_metadata(client: TestClient, auth_headers: dict[str, str]):
    res = client.get("/api/v1/plugins", headers=auth_headers)
    assert res.status_code == 200
    items = res.json()["data"]["items"]
    assert len(items) >= 38

    for p in items:
        assert p.get("category") in EXPECTED_CATEGORIES, f"{p['id']} missing valid category: {p.get('category')}"
        assert p.get("category_label")
        assert p.get("category_icon")

    active_res = client.get("/api/v1/plugins/active", headers=auth_headers)
    assert active_res.status_code == 200
    active_items = active_res.json()["data"]["items"]
    assert len(active_items) >= 38
    assert all(p.get("category") in EXPECTED_CATEGORIES for p in active_items)


def test_plugin_preferences_defaults_lifecycle_and_decoupled_execution(
    client: TestClient, auth_headers: dict[str, str]
):
    # Auth required
    assert client.get("/api/v1/plugins/preferences").status_code == 401

    # Reset first for deterministic baseline
    client.delete("/api/v1/plugins/preferences", headers=auth_headers)

    # 1. Defaults check
    dres = client.get("/api/v1/plugins/preferences", headers=auth_headers)
    assert dres.status_code == 200
    prefs = dres.json()["data"]
    assert prefs["customized"] is False
    assert prefs["pinned"] == EXPECTED_DEFAULT_PINNED
    assert prefs["hidden"] == []
    assert prefs["collapsed_groups"] == EXPECTED_CATEGORIES
    assert prefs["recent"] == []
    assert [c["id"] for c in prefs["categories"]] == EXPECTED_CATEGORIES

    # 2. Hide plugins from sidebar (must stay enabled and callable)
    hres = client.put(
        "/api/v1/plugins/preferences",
        headers=auth_headers,
        json={"hidden": ["vault-janitor", "secret-redactor", "unknown-plugin-id"]},
    )
    assert hres.status_code == 200
    hdata = hres.json()["data"]
    assert hdata["customized"] is True
    assert hdata["hidden"] == ["vault-janitor", "secret-redactor"]
    assert hdata["pinned"] == EXPECTED_DEFAULT_PINNED

    # Hidden plugin stays active & executable
    scan_res = client.post(
        "/api/v1/plugins/secret-redactor/text-check",
        headers=auth_headers,
        json={"text": "token=ghp_1234567890abcdefghij1234567890abcd"},
    )
    assert scan_res.status_code == 200
    assert scan_res.json()["data"]["findings_count"] >= 1

    # 3. Pinning a hidden plugin automatically removes it from hidden
    pres = client.put(
        "/api/v1/plugins/preferences",
        headers=auth_headers,
        json={"pinned": ["daily-hotspots", "vault-janitor"]},
    )
    assert pres.status_code == 200
    pdata = pres.json()["data"]
    assert pdata["pinned"] == ["daily-hotspots", "vault-janitor"]
    assert pdata["hidden"] == ["secret-redactor"]

    # 4. Explicitly clearing pinned list persists customized=[] without reverting to defaults
    #    and collapsing/expanding 'pinned' group is persisted cleanly
    cres = client.put(
        "/api/v1/plugins/preferences",
        headers=auth_headers,
        json={"pinned": [], "collapsed_groups": ["media", "pinned"]},
    )
    assert cres.status_code == 200
    cdata = cres.json()["data"]
    assert cdata["customized"] is True
    assert cdata["pinned"] == []
    assert cdata["collapsed_groups"] == ["media", "pinned"]

    reread = client.get("/api/v1/plugins/preferences", headers=auth_headers).json()["data"]
    assert reread["customized"] is True
    assert reread["pinned"] == []
    assert reread["collapsed_groups"] == ["media", "pinned"]

    # Re-expanding 'pinned' removes it cleanly
    exp_res = client.put(
        "/api/v1/plugins/preferences",
        headers=auth_headers,
        json={"collapsed_groups": ["media"]},
    )
    assert exp_res.status_code == 200
    assert exp_res.json()["data"]["collapsed_groups"] == ["media"]

    # 5. Recent tracking deduplicates & caps at 5 items
    for pid in ["pdf-toolkit", "image-studio", "habit-okr", "data-studio", "diagram-studio", "pdf-toolkit", "focus-timer"]:
        rec_res = client.put(
            "/api/v1/plugins/preferences",
            headers=auth_headers,
            json={"record_recent": pid},
        )
        assert rec_res.status_code == 200
    recent = rec_res.json()["data"]["recent"]
    assert recent == ["focus-timer", "pdf-toolkit", "diagram-studio", "data-studio", "habit-okr"]

    # 6. DELETE resets back to recommended defaults
    del_res = client.delete("/api/v1/plugins/preferences", headers=auth_headers)
    assert del_res.status_code == 200
    reset_data = del_res.json()["data"]
    assert reset_data["customized"] is False
    assert reset_data["pinned"] == EXPECTED_DEFAULT_PINNED
    assert reset_data["hidden"] == []
    assert reset_data["collapsed_groups"] == EXPECTED_CATEGORIES
