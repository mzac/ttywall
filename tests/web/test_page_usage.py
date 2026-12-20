"""Issue #220: where each page is used (dashboards, displays, custom keys, schedules), computed, never stored."""

from __future__ import annotations

from types import SimpleNamespace

from tests.web.test_m10 import wenv  # noqa: F401  (fixture)
from ttywall.web.api_layout import page_usage

PAGE = {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}


def seed(s):
    for n in ("home", "net", "keyed", "dkey", "own", "night", "lonely", "off"):
        s.put_object("pages", n, PAGE, actor="t")
    s.put_object("dashboards", "spare", {"pages": ["home"]}, actor="t")
    # a key's page must be one the dashboard shows (build_config): the key is listed as well, with its key
    s.put_object("dashboards", "main", {"pages": ["home", "net", "keyed", "dkey"], "keys": {"r": "keyed", "f6": {"page": "net"},
                                                                        "f7": {"dashboard": "spare"}}}, actor="t")
    s.put_object("dashboards", "old", {"pages": ["off"]}, enabled=False, actor="t")
    # a display on a dashboard: its own page list is not what it shows, so it does not count
    s.put_object("display_configs", "pi1", {"dashboard": "main", "pages": ["lonely"],
                                            "keyboard": {"keys": {"f8": "dkey", "f9": {"screen": "toggle"}}}}, actor="t")
    s.put_object("display_configs", "pi2", {"pages": ["own"]}, actor="t")
    s.put_object("display_configs", "pi3", {}, actor="t")  # shows every page: not counted
    s.put_object("schedules", "eve", {"start": "22:00", "end": "06:00", "set": {"page": "night"}}, actor="t")
    s.put_object("schedules", "dark", {"start": "23:00", "end": "05:00", "set": {"screen": "off"}}, actor="t")


def test_page_usage_every_kind(wenv):  # noqa: F811
    seed(wenv.settings)
    use = page_usage(SimpleNamespace(settings=wenv.settings))
    ref = lambda p: sorted((r["kind"], r["id"], r["detail"]) for r in use.get(p, []))  # noqa: E731
    # used twice: two dashboards, and the display through its dashboard (once, not once per dashboard entry)
    assert ref("home") == [("dashboard", "main", "dashboard main"), ("dashboard", "spare", "dashboard spare"),
                           ("display", "pi1", "display pi1 (dashboard main)")]
    assert ("key", "main", "key f6 on dashboard main") in ref("net")
    assert ("key", "main", "key r on dashboard main") in ref("keyed")
    assert ("key", "pi1", "key f8 on display pi1") in ref("dkey")
    assert [r["kind"] for r in use["net"]] == ["dashboard", "key", "display"]
    assert ref("own") == [("display", "pi2", "display pi2")]
    assert ref("night") == [("schedule", "eve", "schedule eve")]
    assert ref("off") == [("dashboard", "old", "dashboard old (disabled)")]
    assert ref("lonely") == []  # pi1 shows its dashboard, not its own list
    assert "spare" not in use  # a key to a dashboard names no page


async def test_api_pages_used_by(wenv):  # noqa: F811
    e = wenv
    seed(e.settings)
    r = await e.client.get("/api/v1/pages", headers=e.hdr())
    assert r.status == 200
    by = {p["id"]: p["used_by"] for p in (await r.json())["pages"]}
    assert by["lonely"] == []
    assert {"kind": "schedule", "id": "eve", "detail": "schedule eve"} in by["night"]
    assert by["keyed"] and all(set(x) == {"kind", "id", "detail"} for x in by["keyed"])


async def test_bulk_delete_unused_pages(wenv):  # noqa: F811
    """Issue #299: unused pages go as ONE change; a page in use, missing or managed by the file is kept and says why."""
    e = wenv
    seed(e.settings)
    r = await e.client.post("/api/v1/pages/delete", json={"ids": ["lonely", "lonely"]}, headers=e.hdr())
    body = await r.json()
    assert r.status == 200, body
    assert body["deleted"] == [] and body["skipped"]["lonely"] == "still in the page list of display pi1"
    e.settings.put_object("pages", "spare1", PAGE, actor="t")
    rev = e.settings.revision
    r = await e.client.post("/api/v1/pages/delete", json={"ids": ["spare1", "night", "ghost", "off"]}, headers=e.hdr())
    body = await r.json()
    assert body["deleted"] == ["spare1"]
    assert body["skipped"]["night"] == "used by schedule eve"
    assert body["skipped"]["ghost"] == "no such page"
    assert body["skipped"]["off"].startswith("used by dashboard old")
    assert e.settings.get_object("pages", "spare1") is None and e.settings.get_object("pages", "night") is not None
    assert e.settings.revision == rev + 1
    # several at once: one revision, one history row
    e.settings.put_object("pages", "x1", PAGE, actor="t")
    e.settings.put_object("pages", "x2", PAGE, actor="t")
    rev = e.settings.revision
    r = await e.client.post("/api/v1/pages/delete", json={"ids": ["x1", "x2"]}, headers=e.hdr())
    assert (await r.json())["deleted"] == ["x1", "x2"] and e.settings.revision == rev + 1
    assert e.settings.history(1)[0]["summary"].startswith("delete 2 pages")
    e.settings.revert(rev, actor="t")  # one revert brings both back
    assert e.settings.get_object("pages", "x1") is not None and e.settings.get_object("pages", "x2") is not None
    rev = e.settings.revision
    # nothing deleted: no new revision
    r = await e.client.post("/api/v1/pages/delete", json={"ids": ["night"]}, headers=e.hdr())
    assert (await r.json())["deleted"] == [] and e.settings.revision == rev
    for bad in ({}, {"ids": []}, {"ids": [1]}, {"ids": "x"}):
        r = await e.client.post("/api/v1/pages/delete", json=bad, headers=e.hdr())
        assert r.status == 422


def test_webhook_rules_count_and_follow_a_rename(wenv):  # noqa: F811
    """#525: a webhook rule that shows a page counts as a use and is renamed with the page."""
    s = wenv.settings
    s.put_object("pages", "door", PAGE, actor="t")
    s.put_object("webhooks", "protect", {"rules": [
        {"name": "p", "when": ["a exists"], "do": {"page": "door"}, "for": "3m"},
        {"name": "m", "when": ["b exists"], "do": {"message": "x"}}]}, actor="t")
    use = page_usage(SimpleNamespace(settings=s))
    assert use["door"] == [{"kind": "webhook", "id": "protect", "detail": "webhook protect"}]
    refs = s.rename_page("door", "front", actor="t")
    assert "webhooks/protect" in refs
    doc = s.get_object("webhooks", "protect").doc
    assert doc["rules"][0]["do"]["page"] == "front" and doc["rules"][1]["do"] == {"message": "x"}
    assert "front" in page_usage(SimpleNamespace(settings=s))
