"""#461: the built-in self source as a read-only row on the Sources page."""

from __future__ import annotations

from tests.web.test_m10 import put  # noqa: F401


def _row(page: str) -> bool:
    return 'data-builtin="yes"' in page


async def test_builtin_row_shown_readonly_off_and_replaced(env):
    page = await (await env.client.get("/sources")).text()
    assert _row(page) and 'data-act="builtin-edit"' in page and 'href="settings#g-selfsource"' in page
    assert "no sources yet" not in page
    # read-only configuration: the row stays, without the Make editable button
    env.ctx.readonly = True
    page = await (await env.client.get("/sources")).text()
    assert _row(page) and 'data-act="builtin-edit"' not in page
    env.ctx.readonly = False
    # turned off in Settings > General: no row
    assert (await put(env, "settings/general", {"settings": {"self_source": False}}))[0] == 200
    page = await (await env.client.get("/sources")).text()
    assert not _row(page) and "no sources yet" in page
    assert (await put(env, "settings/general", {"settings": {}}))[0] == 200
    # Make editable = a stored self source: the built-in row gives way to the stored one
    assert (await put(env, "plugins", {"id": "self", "type": "self", "config": {"mqtt_alert": False}}, "post"))[0] in (200, 201)
    page = await (await env.client.get("/sources")).text()
    assert not _row(page) and 'data-id="self"' in page
    # disabled again: the built-in one runs, its row comes back, but the id is taken (no Make editable)
    assert (await put(env, "plugins/self", {"enabled": False}, "patch"))[0] == 200
    page = await (await env.client.get("/sources")).text()
    assert _row(page) and 'data-act="builtin-edit"' not in page
