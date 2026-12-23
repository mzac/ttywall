"""#461: the built-in self source as a read-only row on the Sources page."""

from __future__ import annotations

from tests.web.test_m10 import put  # noqa: F401


def _row(page: str) -> bool:
    return 'data-builtin="yes"' in page


async def test_builtin_row_shown_readonly_off_and_replaced(env):
    page = await (await env.client.get("/sources")).text()
    assert _row(page) and 'data-act="builtin-edit"' in page and 'data-act="builtin-off"' in page
    assert "no sources yet" not in page
    # read-only configuration: the row stays, without the Make editable button
    env.ctx.readonly = True
    page = await (await env.client.get("/sources")).text()
    assert _row(page) and 'data-act="builtin-edit"' not in page
    assert 'data-act="builtin-off"' not in page
    env.ctx.readonly = False
    # turned off: the row stays, greyed, with Enable
    assert (await put(env, "settings/general", {"settings": {"self_source": False}}, "patch"))[0] == 200
    page = await (await env.client.get("/sources")).text()
    assert _row(page) and 'data-act="builtin-on"' in page and 'data-act="builtin-off"' not in page
    assert 'data-state="disabled"' in page
    assert (await put(env, "settings/general", {"settings": {"self_source": None}}, "patch"))[0] == 200
    page = await (await env.client.get("/sources")).text()
    assert 'data-act="builtin-off"' in page and 'data-act="builtin-on"' not in page
    # Make editable = a stored self source: the built-in row gives way to the stored one
    assert (await put(env, "plugins", {"id": "self", "type": "self", "config": {"mqtt_alert": False}}, "post"))[0] in (200, 201)
    page = await (await env.client.get("/sources")).text()
    assert not _row(page) and 'data-id="self"' in page
    # disabled again: the built-in one runs, its row comes back, but the id is taken (no Make editable)
    assert (await put(env, "plugins/self", {"enabled": False}, "patch"))[0] == 200
    page = await (await env.client.get("/sources")).text()
    assert _row(page) and 'data-act="builtin-edit"' not in page
    # and turned off next to the disabled stored one, it can still be turned on again
    assert (await put(env, "settings/general", {"settings": {"self_source": False}}, "patch"))[0] == 200
    page = await (await env.client.get("/sources")).text()
    assert _row(page) and 'data-act="builtin-on"' in page


async def test_builtin_self_in_plugins_api(env):
    d = await (await env.client.get("/api/v1/plugins")).json()
    row = d["plugins"][0]
    assert row["id"] == "self" and row["origin"] == "builtin" and row["locked"] is True and row["builtin"] is True
    assert row["secrets"] == [] and row["secrets_missing"] == [] and row["enabled"] is True
    assert (await env.client.get("/api/v1/plugins/self")).status == 404
    ex = await (await env.client.get("/api/v1/export")).text()
    assert "type: self" not in ex and '"self"' not in ex
    assert (await put(env, "settings/general", {"settings": {"self_source": False}}))[0] == 200
    d = await (await env.client.get("/api/v1/plugins")).json()
    assert not [r for r in d["plugins"] if r["id"] == "self"]
    assert (await put(env, "settings/general", {"settings": {}}))[0] == 200
    assert (await put(env, "plugins", {"id": "self", "type": "self", "config": {"mqtt_alert": False}}, "post"))[0] in (200, 201)
    rows = [r for r in (await (await env.client.get("/api/v1/plugins")).json())["plugins"] if r["id"] == "self"]
    assert len(rows) == 1 and rows[0]["origin"] == "ui" and not rows[0].get("builtin")
