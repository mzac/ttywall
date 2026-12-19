"""``displays.<id>.keyboard`` (17.8): the bootstrap schema, the assignment API, the Displays page document."""

from __future__ import annotations

import pytest

from tests.web.test_m10 import put, wenv  # noqa: F401  (fixtures and helper of the M10 tests)
from ttywall.config import ConfigError, build_config


def test_defaults_and_parsing():
    c = build_config({"displays": {"a": {}, "b": {"keyboard": {"mode": "operate", "hints": "always", "idle": "2m",
                                                              "hold": "10m", "wake": False, "wake_for": 0,
                                                              "dashboards": ["x", "y", "x"]}}},
                      "pages": {"p": {"boxes": []}},
                      "dashboards": {"x": {"pages": ["p"]}, "y": {"pages": ["p"]}}})
    a, b = c.displays["a"].keyboard, c.displays["b"].keyboard
    assert (a.mode, a.hints, a.idle, a.hold, a.wake, a.wake_for, a.dashboards) == ("navigate", "auto", 60, 300, True, 0, ())
    assert (b.mode, b.hints, b.idle, b.hold, b.wake, b.wake_for, b.dashboards) == ("operate", "always", 120, 600, False, 0, ("x", "y"))


@pytest.mark.parametrize("bad", [{"mode": "root"}, {"hints": "sometimes"}, {"nope": 1}, {"idle": "x"}, {"wake": "yes please"},
                                 {"idle": 5}, {"idle": "11m"}, {"hold": "2h"}, {"wake_for": "2d"}, {"hold": -1},
                                 {"dashboards": ["x"] * 65},
                                 "navigate"])
def test_schema_rejects(bad):
    with pytest.raises(ConfigError):
        build_config({"displays": {"a": {"keyboard": bad}}})


async def test_assignment_api_keyboard_roundtrip_and_validation(wenv):
    e = wenv
    row, _ = e.ctx.displays.create("wall-k", actor="t")
    await e.ctx.reapply("t")
    st, d = await put(e, f"displays/{row.id}/assignment", {"keyboard": {"mode": "operate", "hints": "always", "idle": 30}})
    assert st == 200 and d["keyboard"] == {"mode": "operate", "hints": "always", "idle": 30}
    kb = e.ctx.config_getter().displays[row.id].keyboard
    assert (kb.mode, kb.hints, kb.idle) == ("operate", "always", 30)
    st, d = await put(e, f"displays/{row.id}/assignment", {"keyboard": {"mode": "root"}})
    assert st == 422
    st, d = await put(e, f"displays/{row.id}/assignment", {"keyboard": {"surprise": 1}})
    assert st == 422
    st, d = await put(e, f"displays/{row.id}/assignment", {"keyboard": {"mode": None}})  # back to the defaults
    assert st == 200 and "keyboard" not in d
    assert e.ctx.config_getter().displays[row.id].keyboard.mode == "navigate"
    # the mode is configuration: the audit log has the assignment, and there is no command for it
    assert (await put(e, f"displays/{row.id}/command", {"command": "keyboard", "mode": "operate"}, "post"))[0] in (400, 404, 422)


async def test_display_document_says_whether_the_client_can_send_keys(wenv):
    e = wenv
    row, _ = e.ctx.displays.create("wall-d", actor="t")
    await e.ctx.reapply("t")
    r = await e.client.get("/api/v1/displays")
    doc = next(x for x in (await r.json())["displays"] if x["id"] == row.id)
    kb = doc["keyboard"]
    assert kb["mode"] == "navigate" and kb["capable"] is False and kb["last_key"] is None and kb["active"] is False


async def test_assignment_errors_name_the_field(wenv):
    """#321: a refused value comes back with the setting's name, so the dialog marks the right section."""
    e = wenv
    row, _ = e.ctx.displays.create("wall-f", actor="t")
    await e.ctx.reapply("t")
    for body, field in (({"fps": 99}, "fps"), ({"bell": "loud"}, "bell"), ({"keyboard": {"idle": 5}}, "keyboard.idle"),
                        ({"keyboard": {"surprise": 1}}, "keyboard")):
        st, d = await put(e, f"displays/{row.id}/assignment", body)
        assert st == 422 and d["error"]["field"] == field, (body, d)


async def test_displays_table_shows_keyboard_state_as_plain_text(wenv):
    """The keyboard mode and a locked console show in the Displays table as plain text, not as links (owner, #340)."""
    e = wenv
    row, _ = e.ctx.displays.create("wall-l", actor="t")
    await e.ctx.reapply("t")
    st, _d = await put(e, f"displays/{row.id}/assignment", {"lock_vt": True, "keyboard": {"mode": "operate"}})
    assert st == 200
    page = await (await e.client.get("/displays")).text()
    assert "keyboard operate &middot; console locked</span>" in page or "keyboard operate · console locked</span>" in page
    assert f'href="#display={row.id}&amp;section=keyboard"' not in page


async def test_other_write_endpoints_name_the_field(wenv):
    """#329: sources, general settings and users answer a refused value with the form's field."""
    e = wenv

    for method, path, body, field in (
            ("post", "plugins", {"id": "bad id", "type": "clock"}, "id"),
            ("post", "plugins", {"id": "ok", "type": 5}, "type"),
            ("put", "settings/general", {"settings": {"timezone": "Mars/Base"}}, "timezone"),
            ("put", "settings/general", {"settings": {}, "secrets": {"metrics_token": "short"}}, "metrics_token"),
            ("post", "users", {"name": "x y", "password": "long-enough-password"}, "name"),
            ("post", "users", {"name": "bob", "password": "long-enough-password", "role": "root"}, "role"),
            ("post", "users", {"name": "bob", "password": "x"}, "password")):
        st, d = await put(e, path, body, method)
        assert st == 422 and d["error"]["field"] == field, (path, body, d)


async def test_source_alert_rule_and_page_errors_name_the_field(wenv):
    """#373: a bad source option, alerts setting, rule and page box name the refused input."""
    e = wenv
    st, d = await put(e, "plugins", {"id": "clk", "type": "clock", "config": {"interval": "soon"}}, "post")
    assert st == 422 and d["error"]["field"] == "interval", d
    st, d = await put(e, "settings/problems", {"settings": {"ack_ttl": "soon"}}, "put")
    assert st == 422 and d["error"].get("field") == "ack_ttl", d
    st, d = await put(e, "settings/problems", {"settings": {"flash": {"crit": "zzz"}}}, "put")
    assert st == 422 and d["error"]["field"].startswith("flash.crit"), d
    st, d = await put(e, "settings/rules", {"settings": [{"match": {"source": "a"}, "cap": "zzz"}]}, "put")
    assert st == 422 and d["error"]["field"] == "0.cap", d
    st, d = await put(e, "pages/pg", {"boxes": [{"widget": "clock", "at": [0, 0, 20, 2]}], "grid": {"cols": 12, "rows": 6}}, "put")
    assert st == 422 and d["error"]["field"] == "boxes.0", d
    st, d = await put(e, "pages/pg", {"boxes": [{"widget": "clock", "at": [0, 0, 4, 2], "options": {"collapse": "zzz"}}]}, "put")
    assert st == 422 and d["error"]["field"] == "boxes.0.options.collapse", d


async def test_error_field_names_the_written_object_only(wenv):
    """#373: the field is the path inside the source being written (by id, not its position in the list), a bad
    "then solid after" duration names its severity, and a path about another object gives no field."""
    from ttywall.web.api_write import _path_field
    from ttywall.config import ConfigError

    e = wenv
    for pid in ("one", "two"):
        st, d = await put(e, "plugins", {"id": pid, "type": "clock", "config": {}}, "post")
        assert st == 201, d
    st, d = await put(e, "plugins/two", {"config": {"interval": "soon"}}, "put")
    assert st == 422 and d["error"]["field"] == "interval", d
    st, d = await put(e, "settings/problems", {"settings": {"flash": {"crit": {"calm_after": "soon"}}}}, "put")
    assert st == 422 and d["error"]["field"].startswith("flash.crit"), d
    assert _path_field(ConfigError("x", path=("plugins", "one", "interval")), ("plugins", "two")) is None
    assert _path_field(ConfigError("x", path=("pages", "p", "boxes", 1, "at")), ("pages", "p")) == "boxes.1.at"
    assert _path_field(ConfigError("x", path=("problems",)), ("problems",)) is None
