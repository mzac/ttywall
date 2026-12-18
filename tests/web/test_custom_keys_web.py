"""Custom keys (#155) through the web API: dashboards, display assignment, page rename, import."""

from __future__ import annotations

import yaml

from tests.web.test_m11 import call, seed, wenv  # noqa: F401


async def test_dashboard_keys_validated_on_write(wenv):
    e = wenv
    await seed(e)
    st, d = await call(e, "put", "dashboards/day", {"pages": ["main", "net"], "keys": {"k": "net", "w": {"screen": "toggle"}}})
    assert st == 200 and d["doc"]["keys"]["k"] == "net"
    assert e.ctx.config_getter().dashboards["day"].keys["k"].arg == "net"
    st, d = await call(e, "put", "dashboards/day", {"pages": ["main", "net"], "keys": {"n": "net"}})
    assert st == 422 and "n is built in (next page)" in d["error"]["message"]
    st, d = await call(e, "put", "dashboards/day", {"pages": ["main"], "keys": {"k": "net"}})
    assert st == 422 and "not one of the pages" in d["error"]["message"]
    st, d = await call(e, "put", "dashboards/day", {"pages": ["main", "net"], "keys": {"k": "nope"}})
    assert st == 422 and "unknown page" in d["error"]["message"]
    # the stored binding is unchanged by the refused writes
    assert e.settings.get_object("dashboards", "day").doc["keys"]["k"] == "net"


async def test_display_keys_via_assignment_and_rename_follows(wenv):
    e = wenv
    await seed(e)
    row, _ = e.ctx.displays.create("wall-k", actor="t")
    await e.ctx.reapply("t")
    st, d = await call(e, "put", "dashboards/day", {"pages": ["main", "net"], "keys": {"k": "net"}})
    assert st == 200
    st, d = await call(e, "put", f"displays/{row.id}/assignment",
                       {"dashboard": "day", "keyboard": {"keys": {"h": {"page": "main"}, "k": {"identify": True}}}})
    assert st == 200 and d["keyboard"]["keys"]["h"] == {"page": "main"}
    st, d = await call(e, "put", f"displays/{row.id}/assignment", {"keyboard": {"keys": {"q": "main"}}})
    assert st == 422 and "q is built in" in d["error"]["message"]
    await e.ctx.reapply("t")
    st, d = await call(e, "post", "pages/net/rename", {"to": "network"})
    assert st == 200
    assert e.settings.get_object("dashboards", "day").doc["keys"]["k"] == "network"
    st, d = await call(e, "get", "displays")
    kb = next(x for x in d["displays"] if x["id"] == row.id)["keyboard"]
    assert kb["keys"]["k"] == {"identify": True}


async def test_import_refuses_a_reserved_key(wenv):
    e = wenv
    await seed(e)
    doc = {"dashboards": {"imp": {"pages": ["main"], "keys": {"a": "main"}}}}
    r = await e.client.post("/api/v1/config/import", json={"yaml": yaml.safe_dump(doc)}, headers=e.hdr())
    assert r.status == 422 and "a is built in" in (await r.json())["error"]["message"]
    assert e.settings.get_object("dashboards", "imp") is None
