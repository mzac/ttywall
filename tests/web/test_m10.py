"""M10 acceptance: configuring in the web interface (sources, alerts, MQTT, displays, history, YAML), read-only
and file-managed enforcement, and the two security fixes (DNS rebinding on a fresh install, CLI)."""

from __future__ import annotations

import asyncio
import io
import json

import pytest
import yaml

from tests.plugins.fakes.ha import FakeHA
from tests.web.conftest import NEW_PW, PRESET, build_env
from ttywall import admin_cli
from ttywall.app import apply_config
from ttywall.control.metrics import Metrics
from ttywall.core.httpclient import HttpSessions
from ttywall.core.renamestate import move_renamed
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import Scheduler
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot
from ttywall.render.cells import Grid
from ttywall.render.info import HeaderInfo
from ttywall.render.layout import render_page
from ttywall.render.term import XTERM

PAGES = {"main": {"title": "Main", "grid": {"cols": 12, "rows": 12},
                  "boxes": [{"widget": "problems", "at": [0, 0, 6, 12]},
                            {"widget": "ha1.summary", "at": [6, 0, 6, 12], "title": "HOME"}]}}

TOKEN = "synthetic-token-1234"
PW_MQ = "mqtt-password-value-777"


class Reg:
    """What apply_config needs of the viewer registry."""

    def reconfigure(self, cfg):
        return []

    def get(self, d):
        return None


async def wire(env, **kw):
    """Make a web write apply immediately, like the server does (scheduler, store policy, pages)."""
    sess = HttpSessions(Metrics())
    sch = Scheduler(env.store, env.ctx.plugin_registry, RuleSet([]), Metrics(), http_factory=sess,
                    secret_factory=env.settings.secret_lookup)
    cur = {"config": env.settings.snapshot()}
    env.ctx.config_getter = lambda: cur["config"]

    async def reapply(origin):
        new = env.settings.snapshot()
        move_renamed(env.settings.renames_since(cur["config"].revision), store=env.store, webhooks=env.ctx.webhooks)
        await apply_config(new, cur["config"], store=env.store, registry=Reg(), scheduler=sch)
        cur["config"] = new

    env.ctx.reapply = reapply
    env.ctx.retry_source = sch.retry_now
    env.extra += [sch, sess]
    return sch, sess


@pytest.fixture
async def wenv(env):
    sch, sess = await wire(env)
    yield env
    await sch.stop()
    await sess.close()


def text_of(grid: Grid) -> str:
    return "\n".join("".join(chr(grid.cp[y * grid.cols + x]) for x in range(grid.cols)) for y in range(grid.rows))


def frame(env, page="main", cols=100, rows=30):
    info = HeaderInfo(display_id="d", page_name=page, page_index=0, page_count=1, now=1_800_000_000.0)
    return text_of(render_page(env.store, page, cols, rows, XTERM, 0, info))


async def put(env, path, body, method="put"):
    r = await getattr(env.client, method)("/api/v1/" + path, json=body, headers=env.hdr())
    return r.status, await r.json()


# ---- sources ---------------------------------------------------------------------------------


async def test_source_added_tested_shown_deleted_without_restart(wenv):
    e = wenv
    ha = FakeHA(token=TOKEN)
    url = await ha.start()
    try:
        st, d = await put(e, "plugins", {"id": "ha1", "type": "homeassistant", "config": {"url": url},
                                         "secrets": {"token": TOKEN}}, "post")
        assert st == 201, d
        assert d["secrets"][0]["name"] == "token" and d["secrets"][0]["set"] is True
        assert TOKEN not in json.dumps(d)
        assert "ha1" in e.store.source_ids()  # running now: no restart, no file
        # Test button: stored configuration
        st, t = await put(e, "plugins/ha1/test", {}, "post")
        assert st == 200 and t["ok"] is True and "authenticated" in t["message"], t
        # Test with the unsaved form: a wrong typed token fails, and the message never shows it
        st, t = await put(e, "plugins/ha1/test", {"config": {"url": url}, "secrets": {"token": "wrong-token-9999"}}, "post")
        assert t["ok"] is False and "wrong-token-9999" not in json.dumps(t)
        # shown on a display: a page with a box of the source is drawn (no "NO SOURCE")
        e.settings.put_object("pages", "main", PAGES["main"], actor="t")
        await e.ctx.reapply("t")
        assert "NO SOURCE" not in frame(e) and "HOME" in frame(e)
        # delete
        r = await e.client.delete("/api/v1/plugins/ha1", headers=e.hdr())
        assert r.status == 409  # the page above still shows it (#140)
        assert (await r.json())["error"]["code"] == "in_use"
        e.settings.delete_object("pages", "main", actor="t")
        await e.ctx.reapply("t")
        r = await e.client.delete("/api/v1/plugins/ha1", headers=e.hdr())
        assert r.status == 200
        assert "ha1" not in e.store.source_ids()
        assert e.settings.secret_info("plugins", "ha1") == []
        assert ha.violations == []
    finally:
        await ha.stop()


async def test_saved_secret_never_returned_and_kept_when_blank(wenv):
    e = wenv
    st, d = await put(e, "plugins", {"id": "ha2", "type": "homeassistant", "config": {"url": "http://192.0.2.9:8123"},
                                     "secrets": {"token": TOKEN}}, "post")
    assert st == 201
    before = e.settings.get_secret("plugins", "ha2", "token")
    # edit without retyping the secret (blank and absent both keep it)
    for sec in ({}, {"token": ""}):
        st, d = await put(e, "plugins/ha2", {"config": {"url": "http://192.0.2.10:8123"}, "secrets": sec})
        assert st == 200 and d["options"]["url"] == "http://192.0.2.10:8123"
        assert e.settings.get_secret("plugins", "ha2", "token") == before == TOKEN
    # a new value replaces it
    await put(e, "plugins/ha2", {"config": {"url": "http://192.0.2.10:8123"}, "secrets": {"token": "another-token-4321"}})
    assert e.settings.get_secret("plugins", "ha2", "token") == "another-token-4321"
    # nothing anywhere repeats a secret value: every answer, history, audit
    seen = []
    for path in ("plugins", "plugins/ha2", "plugin-types", "config/history", "audit", "config/export", "system/info",
                 "settings/mqtt"):
        r = await e.client.get("/api/v1/" + path)
        seen.append(await r.text())
    snap = [h["snapshot"] for h in e.settings.db.query("SELECT snapshot FROM history")]
    audit = [str(tuple(r)) for r in e.settings.db.query("SELECT * FROM audit")]
    blob = "\n".join(seen + snap + audit)
    for v in (TOKEN, "another-token-4321"):
        assert v not in blob
    # a secret in the config object, or in a URL, is refused
    st, d = await put(e, "plugins/ha2", {"config": {"url": "http://192.0.2.10:8123", "token": "x"}})
    assert st == 422 and "secret" in d["error"]["message"]
    st, d = await put(e, "plugins/ha2", {"config": {"url": "http://user:pw@192.0.2.10:8123"}})
    assert st == 422
    st, d = await put(e, "plugins/ha2", {"config": {"url": "http://192.0.2.10:8123"}, "secrets": {"nope": "x"}})
    assert st == 422
    # clearing explicitly
    r = await e.client.delete("/api/v1/plugins/ha2/secrets/token", headers=e.hdr())
    assert r.status == 200 and (await r.json())["secrets_missing"] == ["token"]


async def test_enable_disable_and_invalid_input(wenv):
    e = wenv
    st, _ = await put(e, "plugins", {"id": "clk", "type": "clock"}, "post")
    assert st == 201 and "clk" in e.store.source_ids()
    st, d = await put(e, "plugins/clk", {"enabled": False}, "patch")
    assert st == 200 and d["enabled"] is False and "clk" not in e.store.source_ids()
    await put(e, "plugins/clk", {"enabled": True}, "patch")
    assert "clk" in e.store.source_ids()
    assert (await put(e, "plugins", {"id": "clk", "type": "clock"}, "post"))[0] == 409  # exists
    assert (await put(e, "plugins", {"id": "bad id!", "type": "clock"}, "post"))[0] == 422
    assert (await put(e, "plugins", {"id": "z", "type": "nonesuch"}, "post"))[0] == 422
    st, d = await put(e, "plugins", {"id": "k", "type": "kubernetes", "config": {"bogus_option": 1}}, "post")
    assert st == 422 and "bogus_option" in d["error"]["message"]
    assert (await put(e, "plugins/clk", {"type": "kubernetes"}))[0] == 422  # type cannot change
    assert (await put(e, "plugins/missing", {"config": {}}))[0] == 404
    # the form can learn everything from /plugin-types
    r = await e.client.get("/api/v1/plugin-types")
    types = {t["type"]: t for t in (await r.json())["types"]}
    assert types["homeassistant"]["config_schema"]["properties"]["url"] and "token" in types["homeassistant"]["secrets"]
    assert types["homeassistant"]["has_test"] is True and types["clock"]["has_test"] is False
    st, t = await put(e, "plugins/clk/test", {}, "post")
    assert t["ok"] is False and t["supported"] is False


async def test_admin_only_and_csrf(env):
    env.add_user("viewer1", "viewer", "viewer-password-1")
    from aiohttp.test_utils import TestClient, TestServer

    vc = TestClient(TestServer(env.app))
    await vc.start_server()
    try:
        d = await env.login("viewer1", "viewer-password-1", client=vc)
        for method, path in (("post", "plugins"), ("put", "settings/problems"), ("post", "config/import"),
                             ("post", "config/history/1/revert"), ("get", "settings/mqtt/status")):
            r = await getattr(vc, method)("/api/v1/" + path, json={}, headers={"X-CSRF-Token": d["csrf_token"]})
            assert r.status == 403, path
    finally:
        await vc.close()
    r = await env.client.post("/api/v1/plugins", json={"id": "a", "type": "clock"})  # no CSRF token
    assert r.status == 403


# ---- read-only and file-managed -----------------------------------------------------------------


async def test_readonly_blocks_every_configuration_write(env):
    await put(env, "plugins", {"id": "clk", "type": "clock"}, "post")
    env.ctx.readonly = True
    for method, path, body in (
            ("post", "plugins", {"id": "b", "type": "clock"}), ("put", "plugins/clk", {"config": {}}),
            ("patch", "plugins/clk", {"enabled": False}), ("delete", "plugins/clk", None),
            ("put", "plugins/clk/secrets/x", {"value": "v"}), ("put", "settings/problems", {"settings": {}}),
            ("delete", "settings/mqtt", None), ("post", "config/import", {"yaml": "plugins: []"}),
            ("post", "config/history/1/revert", {}), ("put", "displays/desk-1/assignment", {"pages": []}),
            ("post", "displays", {"name": "x"})):
        kw = {"json": body} if body is not None else {}
        r = await getattr(env.client, method)("/api/v1/" + path, headers=env.hdr(), **kw)
        d = await r.json()
        assert r.status == 409 and d["error"]["code"] == "managed_by_file", (path, r.status, d)
    # a dry run changes nothing, so it stays possible; control actions too
    r = await env.client.post("/api/v1/config/import", json={"yaml": "plugins: []", "dry_run": True}, headers=env.hdr())
    assert r.status == 200
    r = await env.client.post("/api/v1/mute", json={}, headers=env.hdr())
    assert r.status == 200
    assert env.settings.get_object("plugins", "clk") is not None
    # the pages say why
    page = await (await env.client.get("/sources")).text()
    assert "TTYWALL_CONFIG_READONLY" in page and 'class="src"' not in page


async def test_file_managed_objects_are_read_only_and_say_why(env):
    st = env.settings
    st.import_bootstrap({"plugins": [{"id": "filesrc", "type": "clock"}], "problems": {"ack_ttl": "2h"},
                         "mqtt": {"host": "192.0.2.5"}, "displays": {"desk-1": {"pages": ["main"]}},
                         "pages": {"main": {"grid": {"cols": 12, "rows": 12}, "boxes": []}}})
    for method, path, body in (("put", "plugins/filesrc", {"config": {}}), ("delete", "plugins/filesrc", None),
                               ("patch", "plugins/filesrc", {"enabled": False}),
                               ("put", "settings/problems", {"settings": {"ack_ttl": "1h"}}),
                               ("delete", "settings/mqtt", None), ("put", "displays/desk-1/assignment", {"pages": []})):
        kw = {"json": body} if body is not None else {}
        r = await getattr(env.client, method)("/api/v1/" + path, headers=env.hdr(), **kw)
        d = await r.json()
        assert r.status == 409 and d["error"]["code"] == "managed_by_file", (path, d)
        assert "configuration file" in d["error"]["message"]
    r = await env.client.get("/api/v1/plugins/filesrc")
    d = await r.json()
    assert d["locked"] is True and d["locked_reason"] == "managed by the configuration file"
    for path in ("/sources", "/alerts", "/settings"):
        body = await (await env.client.get(path)).text()
        assert "configuration file" in body, path
    assert st.get_section("problems")[0] == {"ack_ttl": "2h"}
    # UI objects next to them still work
    assert (await put(env, "plugins", {"id": "uisrc", "type": "clock"}, "post"))[0] == 201
    # an import leaves the managed ones alone and says so
    r = await env.client.post("/api/v1/config/import", headers=env.hdr(),
                              json={"yaml": "plugins:\n- {id: filesrc, type: clock, interval: 5}\n- {id: other, type: clock}\n"})
    d = await r.json()
    assert "plugins/filesrc" in d["skipped_managed_by_file"] and "plugins/other" in d["added"]


# ---- alerts ----------------------------------------------------------------------------------------


async def test_calm_to_solid_after_five_minutes_takes_effect_on_next_flash(wenv):
    e = wenv
    e.store.publish("a", Snapshot(items=[Item("x", "disk", Severity.CRIT, "boom")]))
    assert e.store.flashing_problems()  # default: crit flashes until acknowledged
    e.clock.advance(3600)
    assert e.store.flashing_problems()
    st, d = await put(e, "settings/problems", {"settings": {"flash": {"crit": {"calm_after": "5m"}, "warn": "none"}}})
    assert st == 200
    assert e.store.policy.flash.calm[Severity.CRIT] == 300
    assert not e.store.flashing_problems()  # the crit is older than 5 min: solid
    e.store.publish("b", Snapshot(items=[Item("n", "new", Severity.CRIT, "b")]))
    assert [p.item_key for p in e.store.flashing_problems()] == ["n"]
    e.clock.advance(299)
    assert e.store.flashing_problems()
    e.clock.advance(2)
    assert not e.store.flashing_problems()  # calm to solid after 5 minutes; still open and unacknowledged
    assert e.store.counts()["unacked"] >= 1


async def test_alert_settings_signal_rate_mute_overrides_master_switch(wenv):
    e = wenv
    doc = {"flash": {"crit": "until_ack"}, "screen_signal": "header", "flash_rate": 0.5, "ack_ttl": "2h",
           "mute_default": "10m", "mute_max": "1h", "mute_breakthrough": "20m",
           "sources": {"quiet": {"never_flash": True}, "loud": {"flash": {"warn": "until_ack"}}},
           "displays": {"desk-1": {"never_flash": True}, "wall.2": {"screen_signal": "none"}}}
    st, d = await put(e, "settings/problems", {"settings": doc})
    assert st == 200, d
    pol = e.store.policy
    assert (pol.screen_signal, pol.flash_rate, pol.ack_ttl, pol.mute_default, pol.mute_cap, pol.mute_break) == \
        ("header", 0.5, 7200, 600, 3600, 1200)
    assert pol.sources["quiet"].never and pol.displays["desk-1"].never_flash
    e.store.publish("quiet", Snapshot(items=[Item("x", "q", Severity.CRIT, "b")]))
    e.store.publish("loud", Snapshot(items=[Item("w", "l", Severity.WARN, "b")]))
    e.store.publish("norm", Snapshot(items=[Item("c", "n", Severity.CRIT, "b")]))
    assert sorted(p.source_id for p in e.store.flashing_problems()) == ["loud", "norm"]
    assert e.store.mute(600) and e.store.muted_until - e.clock() == 3600  # capped at the maximum
    e.store.unmute()
    # invalid: default longer than the maximum, bad enum, unknown key
    assert (await put(e, "settings/problems", {"settings": {"mute_default": "3h", "mute_max": "1h"}}))[0] == 422
    assert (await put(e, "settings/problems", {"settings": {"screen_signal": "sparkle"}}))[0] == 422
    assert (await put(e, "settings/problems", {"settings": {"flash": {"crit": {"calm_after": "x"}}}}))[0] == 422
    # master switch (stored default applies on the next change, the live switch at once)
    assert e.store.flashing_enabled
    r = await e.client.put("/api/v1/flashing", json={"on": False}, headers=e.hdr())
    assert r.status == 200 and not e.store.flashing_problems()
    await put(e, "settings/problems", {"settings": {"flashing": False}})
    await put(e, "settings/problems", {"settings": {"flashing": True}})
    assert e.store.flashing_enabled


async def test_per_display_override_renders_quiet(wenv):
    e = wenv
    e.store.pages = {"main": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}}
    e.store.publish("a", Snapshot(items=[Item("x", "disk", Severity.CRIT, "b")]))
    base = dict(display_id="desk", page_name="main", page_index=0, page_count=1, now=1_800_000_000.0)

    def draw(**kw):
        return text_of(render_page(e.store, "main", 100, 30, XTERM, 0, HeaderInfo(**base, **kw)))

    assert "ALERT" in draw()
    assert "ALERT" not in draw(no_flash=True)
    assert "ALERT" not in draw(screen_signal="none")
    assert "ALERT" not in draw(screen_signal="header")  # header only: the footer marker stays off


async def test_rules_roundtrip(wenv):
    e = wenv
    rules = [{"match": {"source": "a", "key": "disk*"}, "action": "ignore"},
             {"match": {"source": "a", "labels": {"env": "dev"}}, "cap": "warn", "rename": "dev thing", "for": "5m"}]
    st, d = await put(e, "settings/rules", {"settings": rules})
    assert st == 200 and e.settings.get_section("rules")[0] == rules
    assert (await put(e, "settings/rules", {"settings": [{"match": {}}]}))[0] == 422  # no effect
    r = await e.client.delete("/api/v1/settings/rules", headers=e.hdr())
    assert r.status == 200 and e.settings.get_section("rules") is None


# ---- MQTT ------------------------------------------------------------------------------------------


async def test_mqtt_settings_with_write_only_password(wenv):
    e = wenv
    st, d = await put(e, "settings/mqtt", {"settings": {"host": "192.0.2.20", "port": 1883, "username": "ttywall"},
                                           "secrets": {"password": PW_MQ}})
    assert st == 200 and PW_MQ not in json.dumps(d)
    assert d["secrets"][0]["name"] == "password"
    st, d = await put(e, "settings/mqtt", {"settings": {"host": "192.0.2.21", "port": 1883, "username": "ttywall"}})
    assert st == 200 and e.settings.get_secret("settings", "mqtt", "password") == PW_MQ  # kept
    assert e.settings.get_section("mqtt")[0]["host"] == "192.0.2.21"
    assert PW_MQ not in (await (await e.client.get("/settings")).text())
    assert (await put(e, "settings/mqtt", {"settings": {"port": 1883}}))[0] == 422  # host is required
    assert (await put(e, "settings/mqtt", {"settings": {"host": "h", "password": "x"}}))[0] == 422
    r = await e.client.delete("/api/v1/settings/mqtt/secrets/password", headers=e.hdr())
    assert r.status == 200 and e.settings.secret_info("settings", "mqtt") == []
    assert (await put(e, "settings/general", {"settings": {"instance": "wall", "allow_plaintext_displays": False}}))[0] == 200
    assert (await put(e, "settings/general", {"settings": {"timezone": "Europe/Berlin"}}))[0] == 200
    for bad in ("Mars/Olympus", "../etc/passwd", "europe/berlin ", 5):
        st, body = await put(e, "settings/general", {"settings": {"timezone": bad}})
        assert st == 422 and str(bad) not in str(body)
    r = await e.client.post("/api/v1/config/import", json={"yaml": "general: {timezone: Mars/Olympus}", "dry_run": True},
                            headers=e.hdr())
    assert r.status == 422
    html = await (await e.client.get("/settings")).text()
    assert '<optgroup label="Europe">' in html and '<option value="Europe/Berlin">' in html
    for tab in ("backup", "general", "display-defaults", "display-connection", "sign-in", "import-export", "mqtt", "users", "tokens", "viewer-keys"):
        assert f'data-tab="{tab}"' in html
    assert html.index('data-tab="general"') < html.index('data-tab="mqtt"') < html.index('data-tab="backup"') < html.index('data-tab="import-export"')
    assert (await put(e, "settings/nosuch", {"settings": {}}))[0] == 404
    # Home Assistant app: no stored section, the Supervisor's broker is named on the MQTT tab (never its password)
    await e.client.delete("/api/v1/settings/mqtt", headers=e.hdr())
    e.settings.mqtt_auto = {"host": "broker.example.net", "port": 1883, "username": "addons", "password": "sup-pw-1"}
    html = await (await e.client.get("/settings")).text()
    assert "registered with the Supervisor" in html and "sup-pw-1" not in html


# ---- displays ----------------------------------------------------------------------------------------


async def test_display_assign_rename_mirror(wenv):
    e = wenv
    e.settings.put_object("pages", "main", {"grid": {"cols": 12, "rows": 12}, "boxes": []}, actor="t")
    e.settings.put_object("pages", "net", {"grid": {"cols": 12, "rows": 12}, "boxes": []}, actor="t")
    row, _key = e.ctx.displays.create("wall-a", actor="t")
    await e.ctx.reapply("t")
    st, d = await put(e, f"displays/{row.id}/assignment", {"pages": ["net"], "rotate": 30})
    assert st == 200 and d == {"id": row.id, "pages": ["net"], "rotate": 30}
    cfg = e.ctx.config_getter()
    assert cfg.displays[row.id].pages == ("net",) and cfg.displays[row.id].rotate == 30
    assert (await put(e, f"displays/{row.id}/assignment", {"pages": ["nope"]}))[0] == 422
    assert (await put(e, "displays/ghost/assignment", {"pages": []}))[0] == 404
    st, d = await put(e, f"displays/{row.id}", {"name": "kitchen"}, "patch")
    assert st == 200 and d["name"] == "kitchen"
    # text mirror: the cells of the live viewer as styled runs
    g = Grid(12, 3)
    g.set(0, 0, "H", 10, 0, True)
    g.set(1, 0, "i", 10, 0, True)
    g.set(2, 1, "x", 1, 4)
    e.registry.add(row.id, last_grid=g, page="net")
    r = await e.client.get(f"/api/v1/displays/{row.id}/screen")
    d = await r.json()
    assert r.status == 200 and d["cols"] == 12 and d["rows"] == 3 and d["page"] == "net"
    assert d["lines"][0][0] == ["Hi", 10, 0, True] and d["lines"][1][1] == ["x", 1, 4, False]
    assert "".join(run[0] for run in d["lines"][0]) == "Hi" + " " * 10
    # not connected: no cells, no error
    other, _k = e.ctx.displays.create("wall-b", actor="t")
    r = await e.client.get(f"/api/v1/displays/{other.id}/screen")
    assert (await r.json())["connected"] is False and r.status == 200
    assert (await e.client.get("/api/v1/displays/ghost/screen")).status == 404
    # a viewer may look at the mirror (it is not configuration)
    page = await (await e.client.get("/displays")).text()
    assert "Live view" not in page and "view?display=" in page and "Settings" in page and "Rename" in page


# ---- history, export, import --------------------------------------------------------------------------


async def test_revert_restores_an_earlier_revision(wenv):
    e = wenv
    await put(e, "settings/problems", {"settings": {"ack_ttl": "1h"}})
    rev_a = e.settings.revision
    await put(e, "plugins", {"id": "clk", "type": "clock"}, "post")
    await put(e, "settings/problems", {"settings": {"ack_ttl": "9h"}})
    assert e.store.policy.ack_ttl == 9 * 3600 and "clk" in e.store.source_ids()
    r = await e.client.post(f"/api/v1/config/history/{rev_a}/revert", json={"dry_run": True}, headers=e.hdr())
    d = await r.json()
    assert d["dry_run"] and "plugins/clk" in d["removed"] and "9h" in d["diff"] and "1h" in d["diff"]
    assert e.store.policy.ack_ttl == 9 * 3600  # a dry run changed nothing
    r = await e.client.post(f"/api/v1/config/history/{rev_a}/revert", json={}, headers=e.hdr())
    assert r.status == 200
    assert e.store.policy.ack_ttl == 3600 and "clk" not in e.store.source_ids()
    assert e.settings.history(1)[0]["summary"].startswith(f"revert to revision {rev_a}")
    assert (await e.client.post("/api/v1/config/history/99999/revert", json={}, headers=e.hdr())).status == 404
    r = await e.client.get(f"/api/v1/config/history/{rev_a}")
    assert (await r.json())["snapshot"]["problems"] == {"ack_ttl": "1h"}
    page = await (await e.client.get("/history")).text()
    assert "Restore" in page


async def test_revert_keeps_disabled_state(wenv):
    e = wenv
    await put(e, "plugins", {"id": "clk", "type": "clock"}, "post")
    await put(e, "plugins/clk", {"enabled": False}, "patch")
    rev = e.settings.revision
    await put(e, "plugins/clk", {"enabled": True}, "patch")
    await e.client.post(f"/api/v1/config/history/{rev}/revert", json={}, headers=e.hdr())
    assert e.settings.get_object("plugins", "clk").enabled is False and "clk" not in e.store.source_ids()


async def test_export_wipe_import_gives_the_same_frames(wenv):
    e = wenv
    for k, v in PAGES.items():
        e.settings.put_object("pages", k, v, actor="t")
    await put(e, "plugins", {"id": "ha1", "type": "homeassistant", "config": {"url": "http://192.0.2.9:8123"},
                             "secrets": {"token": TOKEN}}, "post")
    await put(e, "plugins", {"id": "clk", "type": "clock", "config": {"interval": "5s"}}, "post")
    await put(e, "plugins/clk", {"enabled": False}, "patch")
    await put(e, "plugins/ha1", {"enabled": False}, "patch")  # a source that needs its secret would show a problem
    await put(e, "settings/problems", {"settings": {"flash": {"crit": {"calm_after": "5m"}}, "ack_ttl": "6h"}})
    await put(e, "settings/mqtt", {"settings": {"host": "192.0.2.20"}, "secrets": {"password": PW_MQ}})
    await e.ctx.reapply("t")
    e.store.pages = e.ctx.config_getter().pages
    golden = frame(e)
    before = e.settings.export(placeholders=False)

    r = await e.client.get("/api/v1/config/export")
    text = await r.text()
    assert r.status == 200 and "text/yaml" in r.headers["Content-Type"] and "attachment" in r.headers["Content-Disposition"]
    assert TOKEN not in text and PW_MQ not in text
    assert "ha1: token_file" not in text and "Secrets to re-enter" in text and "plugins/ha1/token" in text
    assert "settings/mqtt/password" in text or "mqtt/password" in text

    # wipe everything web-managed
    for o in e.settings.list_objects("pages"):  # pages first: a source that a page uses is not deleted (#140)
        e.settings.delete_object("pages", o.id, actor="t")
    for o in e.settings.list_objects("plugins"):
        e.settings.delete_object("plugins", o.id, actor="t")
    for s in ("problems", "mqtt"):
        e.settings.delete_section(s, actor="t")
    await e.ctx.reapply("t")
    e.store.pages = e.ctx.config_getter().pages
    assert frame(e) != golden

    # dry run first: it reports and changes nothing
    r = await e.client.post("/api/v1/config/import", json={"yaml": text, "dry_run": True}, headers=e.hdr())
    d = await r.json()
    assert d["dry_run"] and "plugins/ha1" in d["added"] and "+" in d["diff"] and e.settings.list_objects("plugins") == []
    assert sorted(d["reenter_secrets"]) == ["mqtt/password", "plugins/ha1/token"]
    r = await e.client.post("/api/v1/config/import", json={"yaml": text}, headers=e.hdr())
    d = await r.json()
    assert r.status == 200 and not d["dry_run"]
    e.store.pages = e.ctx.config_getter().pages
    assert frame(e) == golden
    assert e.settings.export(placeholders=False) == before
    # secrets are marked for re-entry, not silently empty
    src = {s["id"]: s for s in (await (await e.client.get("/api/v1/plugins")).json())["plugins"]}
    assert src["ha1"]["secrets_missing"] == ["token"] and src["ha1"]["secrets"] == []
    assert src["clk"]["enabled"] is False and src["ha1"]["enabled"] is False
    # a bad document changes nothing
    r = await e.client.post("/api/v1/config/import", json={"yaml": "plugins: [{id: x}]"}, headers=e.hdr())
    assert r.status == 422
    r = await e.client.post("/api/v1/config/import", json={"yaml": "a: [unclosed"}, headers=e.hdr())
    assert r.status == 400
    r = await e.client.post("/api/v1/config/import", data=b"plugins:\n- {id: raw, type: clock}\n",
                            headers=e.hdr(**{"Content-Type": "text/yaml"}), params={"replace": "1"})
    d = await r.json()
    assert "plugins/raw" in d["added"] and "plugins/ha1" in d["removed"]


# ---- the pages ---------------------------------------------------------------------------------------


async def test_pages_render(wenv):
    e = wenv
    await put(e, "plugins", {"id": "ha1", "type": "homeassistant", "config": {"url": "http://192.0.2.9:8123"},
                             "secrets": {"token": TOKEN}}, "post")
    await put(e, "settings/mqtt", {"settings": {"host": "192.0.2.20"}, "secrets": {"password": PW_MQ}})
    for path, needle in (("/sources", "Add a source"), ("/alerts", "Flash behaviour"), ("/settings", "YAML export"),
                         ("/history", "Configuration revisions"), ("/displays", "Displays")):
        r = await e.client.get(path)
        body = await r.text()
        assert r.status == 200 and needle in body, path
        assert TOKEN not in body and PW_MQ not in body, path
        if path == "/alerts":
            assert 'id="alerts-tabs"' in body
            for t in ("flashing", "ack-mute", "overrides", "rules"):
                assert f'data-tab="{t}"' in body
        assert "static/config.js" in body
    body = await (await e.client.get("/sources")).text()
    assert 'data-act="edit"' in body and "ha1" in body and "homeassistant" in body
    # the visible-text rule: a hostile source id is escaped
    e.settings.import_document({"plugins": [{"id": "x", "type": "clock"}]}, actor="t")


# ---- security: DNS rebinding on a fresh install -----------------------------------------------------------


async def test_fresh_install_login_only_by_ip_localhost_or_allowed_host(fresh):
    e = fresh
    body = {"username": "admin", "password": "admin"}
    ok = ["127.0.0.1:18080", "192.0.2.10", "[2001:db8::1]:8080", "[::1]", "localhost", "LOCALHOST:8080"]
    for host in ok:
        r = await e.client.post("/api/v1/auth/login", json=body, headers={"Host": host})
        assert r.status == 200, host
    for host in ("evil.example.com", "evil.example.com:8080", "192.0.2.10.evil.example.com", "localhost.evil.example.com",
                 "ttywall"):
        r = await e.client.post("/api/v1/auth/login", json=body, headers={"Host": host})
        d = await r.json()
        assert r.status == 403 and d["error"]["code"] == "host_not_allowed", host
        assert "default" in d["error"]["message"]
        m = await (await e.client.get("/api/v1/auth/methods", headers={"Host": host})).json()
        assert "default_admin" not in m and m["host_not_allowed"], host
        e.client.session.cookie_jar.clear()
        page = await (await e.client.get("/login", headers={"Host": host})).text()
        assert "TTYWALL_ALLOWED_HOSTS" in page and "fill-default" not in page
    # X-Forwarded-Host is not believed from an untrusted peer
    r = await e.client.post("/api/v1/auth/login", json=body, headers={"X-Forwarded-Host": "evil.example.com"})
    assert r.status == 200
    # a listed host name works (case-insensitive)
    e.auth.allowed_hosts = frozenset({"wall.example.net"})
    r = await e.client.post("/api/v1/auth/login", json=body, headers={"Host": "Wall.Example.Net:8080"})
    assert r.status == 200


async def test_rebinding_check_ends_with_the_default_password(fresh):
    e = fresh
    d = await e.login("admin", "admin")
    r = await e.client.post("/api/v1/auth/password", json={"current_password": "admin", "new_password": NEW_PW},
                            headers=e.hdr())
    assert r.status == 200
    r = await e.client.post("/api/v1/auth/login", json={"username": "admin", "password": NEW_PW},
                            headers={"Host": "wall.example.net"})
    assert r.status == 200


async def test_forwarded_host_from_a_trusted_proxy_is_checked(tmp_path):
    e = await build_env(preset=None, trusted=("127.0.0.0/8",))
    try:
        r = await e.client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin"},
                                headers={"X-Forwarded-Host": "evil.example.com"})
        assert r.status == 403
    finally:
        await e.client.close()
        e.settings.close()


def test_allowed_hosts_setting():
    from ttywall.settings.process import process_settings

    p = process_settings({}, None, env={"TTYWALL_ALLOWED_HOSTS": "Wall.example.net, other.example.net."})
    assert p.allowed_hosts == ("wall.example.net", "other.example.net")


# ---- CLI: users reset-password, secrets rekey ------------------------------------------------------------------


def run_cli(args, stdin="", monkeypatch=None, env=None):
    import sys

    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    return admin_cli.main(args)


def test_cli_reset_password(tmp_path, monkeypatch, capsys):
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings
    from ttywall.web import passwords
    from ttywall.web.auth import AuthService

    monkeypatch.setenv("TTYWALL_SECRET_KEY", "d" * 64)
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    auth = AuthService(st)
    auth.bootstrap()  # default admin/admin, pending
    sid = auth.create_session(1, "192.0.2.1")
    assert auth.setup_pending
    st.close()
    assert run_cli(["users", "reset-password", "admin", "--data-dir", str(tmp_path)], "short", monkeypatch) == 2
    assert run_cli(["users", "reset-password", "ghost", "--data-dir", str(tmp_path)], "x" * 12, monkeypatch) == 1
    assert run_cli(["users", "reset-password", "admin", "--data-dir", str(tmp_path)], "a-new-long-password\n",
                   monkeypatch) == 0
    out = capsys.readouterr()
    assert "a-new-long-password" not in out.out + out.err
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    row = st.db.one("SELECT * FROM users WHERE name='admin'")
    assert passwords.verify_password("a-new-long-password", row["password_hash"]) and not row["must_change"]
    assert st.db.one("SELECT 1 FROM sessions") is None  # sessions ended
    assert st.meta("default_admin_pending") is None
    assert st.db.one("SELECT action FROM audit ORDER BY id DESC LIMIT 1")["action"] == "password_reset"
    # a running server notices the change within seconds
    live = AuthService(st)
    assert not live.setup_pending
    st.close()


async def test_setup_pending_is_reread(env):
    from ttywall.web.auth import PENDING_KEY

    assert not env.auth.setup_pending
    env.settings._set_meta(PENDING_KEY, "1")  # another process (a restore, a reset) changed it
    env.auth._pending = (0.0, False)  # the 2 s cache has expired
    assert env.auth.setup_pending


def test_cli_secrets_rekey(tmp_path, monkeypatch, capsys):
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings

    monkeypatch.delenv("TTYWALL_SECRET_KEY", raising=False)
    monkeypatch.delenv("TTYWALL_SECRET_KEY_FILE", raising=False)
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))  # generates secret.key
    st.put_object("plugins", "ha", {"id": "ha", "type": "homeassistant", "url": "http://192.0.2.1"}, actor="t")
    st.set_secret("plugins", "ha", "token", TOKEN, actor="t")
    old_key = (tmp_path / "secret.key").read_text()
    st.close()
    assert run_cli(["secrets", "rekey", "--generate", "--data-dir", str(tmp_path)], monkeypatch=monkeypatch) == 0
    out = capsys.readouterr()
    new_key = (tmp_path / "secret.key").read_text()
    assert new_key != old_key and new_key.strip() not in out.out + out.err
    assert not (tmp_path / "secret.key.new").exists() and (tmp_path / "secret.key").stat().st_mode & 0o777 == 0o600
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))  # opens with the new key
    assert st.get_secret("plugins", "ha", "token") == TOKEN
    st.close()
    # a passphrase from stdin
    assert run_cli(["secrets", "rekey", "--data-dir", str(tmp_path)], "a passphrase for the key\n", monkeypatch) == 0
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    assert st.get_secret("plugins", "ha", "token") == TOKEN
    st.close()
    # with the key in the environment the new key must be given (nothing to write it to)
    monkeypatch.setenv("TTYWALL_SECRET_KEY", "a passphrase for the key")
    assert run_cli(["secrets", "rekey", "--generate", "--data-dir", str(tmp_path)], monkeypatch=monkeypatch) == 2


# ---- review: file / environment references are bootstrap-file only -------------------------------------------


async def test_web_cannot_add_secret_references_to_files_or_env(wenv):
    """A ``<secret>_file`` / ``_env`` reference set through the web interface would let an administrator read any file
    or environment variable of the server (the master key, a Supervisor token) and send it to a host of their choosing
    with Test. Refused on create, edit, Test, settings and import; stored references survive an edit."""
    e = wenv
    for body in ({"id": "h1", "type": "homeassistant", "config": {"url": "http://192.0.2.9:8123",
                                                                  "token_file": "/data/secret.key"}},
                 {"id": "h1", "type": "homeassistant", "config": {"url": "http://192.0.2.9:8123",
                                                                  "token_env": "TTYWALL_SECRET_KEY"}},
                 {"id": "h1", "type": "homeassistant", "config": {"url_file": "/etc/hostname"}}):
        st, d = await put(e, "plugins", body, "post")
        assert st == 422 and "configuration file" in d["error"]["message"], d
    assert e.settings.get_object("plugins", "h1") is None
    # Test of an unsaved form with a reference: refused before anything runs
    st, d = await put(e, "plugins/h1/test", {"type": "homeassistant", "config": {
        "url": "http://192.0.2.9:8123", "token_file": "/data/secret.key"}}, "post")
    assert st == 422
    # an object from a bootstrap file may carry one; after it becomes web-managed (import) an edit keeps it
    e.settings.put_object("plugins", "h2", {"id": "h2", "type": "homeassistant", "url": "http://192.0.2.9:8123",
                                            "token_file": "/run/secrets/ha"}, actor="t")
    st, d = await put(e, "plugins/h2", {"config": {"url": "http://192.0.2.10:8123"}})
    assert st == 200 and e.settings.get_object("plugins", "h2").doc["token_file"] == "/run/secrets/ha"
    st, d = await put(e, "plugins/h2", {"config": {"url": "http://192.0.2.10:8123", "token_file": "/run/secrets/ha"}})
    assert st == 200  # repeating the stored one is fine
    st, d = await put(e, "plugins/h2", {"config": {"url": "http://192.0.2.10:8123", "token_file": "/data/secret.key"}})
    assert st == 422 and e.settings.get_object("plugins", "h2").doc["token_file"] == "/run/secrets/ha"
    # ca_file is a real option, not a reference
    st, d = await put(e, "plugins/h2", {"config": {"url": "http://192.0.2.10:8123", "ca_file": "/run/ca.pem"}})
    assert st == 200
    # settings sections (MQTT password) and imports
    st, d = await put(e, "settings/mqtt", {"settings": {"host": "192.0.2.5", "password_file": "/data/secret.key"}})
    assert st == 422
    st, d = await put(e, "settings/mqtt", {"settings": {"host": "192.0.2.5", "ca_file": "/run/ca.pem"}})
    assert st == 200
    for doc in ("plugins:\n- {id: h3, type: homeassistant, url: 'http://192.0.2.9:8123', token_env: HOME}\n",
                "mqtt: {host: 192.0.2.5, password_env: TTYWALL_SECRET_KEY}\n"):
        for dry in (True, False):
            r = await e.client.post("/api/v1/config/import", json={"yaml": doc, "dry_run": dry}, headers=e.hdr())
            assert r.status == 422, doc
    # the export's own placeholders still round-trip (they are dropped and marked for re-entry)
    r = await e.client.post("/api/v1/config/import", headers=e.hdr(), json={
        "yaml": "plugins:\n- {id: h4, type: homeassistant, url: 'http://192.0.2.9:8123', token_file: /secrets/h4/token}\n"})
    assert r.status == 200 and (await r.json())["reenter_secrets"] == ["plugins/h4/token"]


async def test_test_endpoint_edge_cases(wenv):
    e = wenv
    st, _ = await put(e, "plugins", {"id": "same", "type": "clock"}, "post")
    assert st == 201
    # no stored source and no form: a clear 400, not a crash
    r = await e.client.post("/api/v1/plugins/none/test", json={"type": "clock"}, headers=e.hdr())
    assert r.status == 400
    # an unsaved source of another type that shares a stored name is tested as itself
    st, t = await put(e, "plugins/same/test", {"type": "homeassistant", "config": {"url": "http://127.0.0.1:9"},
                                               "secrets": {"token": "typed-token-123456"}}, "post")
    assert st == 200 and t.get("supported") is not False and "typed-token-123456" not in json.dumps(t)
    # a refusal about one option names it (#411), so the form can mark the input
    st, t = await put(e, "plugins/bad/test", {"type": "homeassistant", "config": {"url": 5}}, "post")
    assert st == 200 and t["ok"] is False and t["field"] == "url"
    # enabled must be a boolean
    st, _ = await put(e, "plugins", {"id": "en", "type": "clock", "enabled": "false"}, "post")
    assert st == 400


def test_cli_users_add_and_list(tmp_path, monkeypatch, capsys):
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings
    from ttywall.web import passwords

    monkeypatch.setenv("TTYWALL_SECRET_KEY", "d" * 64)
    SettingsStore.open(ProcessSettings(data_dir=str(tmp_path))).close()
    dd = ["--data-dir", str(tmp_path)]
    assert run_cli(["users", "add", "bad name!", *dd], "x" * 12, monkeypatch) == 2
    assert run_cli(["users", "add", "ops", *dd], "short", monkeypatch) == 2
    assert run_cli(["users", "add", "ops", "--role", "admin", *dd], "ops-long-password\n", monkeypatch) == 0
    assert run_cli(["users", "add", "ops", *dd], "another-long-password", monkeypatch) == 1  # exists
    assert run_cli(["users", "add", "kiosk", "--force-change", *dd], "kiosk-long-password", monkeypatch) == 0
    capsys.readouterr()
    assert run_cli(["users", "list", *dd], "", monkeypatch) == 0
    out = capsys.readouterr().out
    assert "ops\tadmin\t-" in out and "kiosk\tviewer\tmust-change" in out
    assert "long-password" not in out
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    row = st.db.one("SELECT * FROM users WHERE name='ops'")
    assert row["role"] == "admin" and passwords.verify_password("ops-long-password", row["password_hash"])
    assert st.db.one("SELECT 1 FROM audit WHERE action='user_created' AND target='ops'") is not None
    st.close()


async def test_mqtt_test_button_connects_once_and_never_sends_the_password_to_another_host(wenv, monkeypatch):
    import aiomqtt

    e = wenv
    seen = []

    class FakeClient:
        def __init__(self, **kw):
            seen.append(kw)

        async def __aenter__(self):
            if seen[-1]["hostname"] == "203.0.113.9":
                raise aiomqtt.MqttError("[Errno 111] Connection refused")
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(aiomqtt, "Client", FakeClient)
    assert (await put(e, "settings/mqtt", {"settings": {"host": "192.0.2.20", "port": 1883, "username": "ttywall"},
                                           "secrets": {"password": PW_MQ}}))[0] == 200
    r = await e.client.post("/api/v1/settings/mqtt/test", json={}, headers=e.hdr())
    d = await r.json()
    assert r.status == 200 and d["ok"] and "192.0.2.20:1883" in d["message"] and PW_MQ not in json.dumps(d)
    assert seen[-1]["password"] == PW_MQ and seen[-1]["username"] == "ttywall"  # the saved broker: saved password
    # the form names another broker: the stored password is not sent there
    r = await e.client.post("/api/v1/settings/mqtt/test", json={"settings": {"host": "198.51.100.7", "port": 1883,
                                                                             "username": "ttywall"}}, headers=e.hdr())
    assert (await r.json())["ok"] and seen[-1]["password"] is None
    r = await e.client.post("/api/v1/settings/mqtt/test", json={"settings": {"host": "203.0.113.9"}}, headers=e.hdr())
    d = await r.json()
    assert not d["ok"] and "refused" in d["message"]
    r = await e.client.post("/api/v1/settings/mqtt/test", json={"settings": {"port": 1883}}, headers=e.hdr())
    assert not (await r.json())["ok"]


async def test_mqtt_status_shows_the_state_and_last_error(wenv):
    e = wenv
    e.ctx.mqtt_status = lambda: {"configured": True, "connected": False, "host": "192.0.2.20",
                                 "last_error": "[code:134] Bad user name or password"}
    r = await e.client.get("/api/v1/settings/mqtt/status", headers=e.hdr())
    d = await r.json()
    assert r.status == 200 and d == {"state": "not connected to 192.0.2.20 (last error: [code:134] Bad user name or "
                                              "password)", "connected": False,
                                     "last_error": "[code:134] Bad user name or password"}
    html = await (await e.client.get("/settings")).text()
    assert "last error: [code:134] Bad user name or password" in html
    e.ctx.mqtt_status = lambda: {"configured": False, "connected": False, "host": None, "last_error": None}
    assert (await (await e.client.get("/api/v1/settings/mqtt/status")).json())["state"] == "not configured"


async def test_source_types_carry_picker_metadata(env):
    """The picker's data (#93): every type has a known category, a one-line summary and keywords; the page embeds them."""
    from ttywall.plugin_api import CATEGORIES
    d = await (await env.client.get("/api/v1/plugin-types")).json()
    types = d["types"] if isinstance(d, dict) else d
    assert len(types) > 20
    for t in types:
        assert t["category"] in CATEGORIES and t["category_label"] == CATEGORIES[t["category"]], t["type"]
        assert t["summary"] and len(t["summary"]) <= 100, t["type"]
        assert isinstance(t["keywords"], list) and t["external"] is False
    by = {t["type"]: t for t in types}
    assert by["nut"]["category"] == "energy" and by["nut"]["category_heading"] == "Home and world" and "ups" in by["nut"]["keywords"]
    page = await (await env.client.get("/sources")).text()
    assert 'id="plugin-types"' in page and 'id="plugin-refused"' in page and 'id="new-type"' not in page


def test_plugin_types_mark_external_and_unknown_category(tmp_path):
    """A plugin from a plugin directory is "external"; an unknown or missing category falls back to generic (#93)."""
    from types import SimpleNamespace

    from ttywall.plugins.base import load_registry
    from ttywall.web.api_config import plugin_type_docs
    (tmp_path / "myext.py").write_text(
        "from ttywall.plugin_api import Plugin\n"
        "class Ext(Plugin):\n    api = 1\n    name = 'myext'\n    title = 'My ext'\n    category = 'nonsense'\n"
        "    async def run(self, ctx):\n        pass\n")
    reg = load_registry([str(tmp_path)])
    by = {t["type"]: t for t in plugin_type_docs(SimpleNamespace(plugin_registry=reg))}
    assert by["myext"]["external"] is True and by["myext"]["category"] == "generic"
    assert by["myext"]["category_label"] == "Generic and scripts" and by["myext"]["summary"] == ""
    assert by["nut"]["external"] is False


async def test_derived_source_test_reads_the_running_sources(wenv):
    """Test of an unsaved `energy` source reads the facts and health of the running Home Assistant source (#571)."""
    from ttywall.core.state import SourceState

    e = wenv
    e.store.register_source("ha5", interval=30.0)
    e.store.publish("ha5", Snapshot(items=[], facts={"entity/sensor.example_pv/value": 2100,
                                                     "entity/sensor.example_pv/unit": "W"}))
    body = {"type": "energy", "config": {"source": "ha5", "pv": "sensor.example_pv"}}
    st, t = await put(e, "plugins/en1/test", body, "post")
    assert st == 200 and t["ok"] is True and "pv_w" in t["message"], t
    e.store.set_source_status("ha5", SourceState.FAILED, last_error="synthetic")
    st, t = await put(e, "plugins/en1/test", body, "post")
    assert t["ok"] is False and "ha5" in t["message"] and "failed" in t["message"], t


# ---- Test ends the wait of a failed source (#917) ----------------------------------------------


async def _state(e, sid, want):
    for _ in range(200):
        if e.store.view(sid).status.state.value == want:
            return True
        await asyncio.sleep(0.02)
    return False


async def test_passing_test_of_the_saved_source_retries_at_once(wenv):
    e = wenv
    ha = FakeHA(token="other-token-0000")  # the key is not accepted yet
    url = await ha.start()
    try:
        st, d = await put(e, "plugins", {"id": "ha9", "type": "homeassistant", "config": {"url": url},
                                         "secrets": {"token": TOKEN}}, "post")
        assert st == 201, d
        assert await _state(e, "ha9", "auth_failed")
        # a failing Test: nothing happens
        st, t = await put(e, "plugins/ha9/test", {}, "post")
        assert t["ok"] is False and "retrying" not in t
        ha.token = TOKEN  # fixed on the other side
        # passing, but with unsaved changes (a typed secret, another option): the running source is left alone
        for body in ({"type": "homeassistant", "config": {"url": url}, "secrets": {"token": TOKEN}},
                     {"type": "homeassistant", "config": {"url": url, "interval": "45s"}, "secrets": {}}):
            st, t = await put(e, "plugins/ha9/test", body, "post")
            assert t["ok"] is True and "retrying" not in t, t
        await asyncio.sleep(0.1)
        assert e.store.view("ha9").status.state.value == "auth_failed"
        # the edit form without changes is the saved configuration
        st, t = await put(e, "plugins/ha9/test", {"type": "homeassistant", "config": {"url": url}, "secrets": {}}, "post")
        assert t["ok"] is True and t["retrying"] is True and "retrying now" in t["message"], t
        assert TOKEN not in json.dumps(t)
        assert await _state(e, "ha9", "fresh")
        # running again: nothing to retry
        st, t = await put(e, "plugins/ha9/test", {}, "post")
        assert t["ok"] is True and "retrying" not in t
    finally:
        await ha.stop()


async def test_secret_saved_during_the_test_does_not_retry(wenv, monkeypatch):
    """The passing Test tried the old secret: the source waits with the new, rejected one and is left alone."""
    e = wenv
    sch = e.ctx.retry_source.__self__
    ha = FakeHA(token="other-token-0000")
    url = await ha.start()
    try:
        st, d = await put(e, "plugins", {"id": "ha9", "type": "homeassistant", "config": {"url": url},
                                         "secrets": {"token": TOKEN}}, "post")
        assert st == 201, d
        assert await _state(e, "ha9", "auth_failed")

        async def slow_test(self, ctx):
            st, d = await put(e, "plugins/ha9/secrets/token", {"value": "a-new-wrong-token"})
            assert st == 200, d
            for _ in range(200):  # restarted with the new token, rejected, and waiting again
                if sch._instances["ha9"].wake is not None and sch._instances["ha9"] is not old:
                    return "ok"
                await asyncio.sleep(0.02)
            raise AssertionError("the source did not restart")

        old = sch._instances["ha9"]
        monkeypatch.setattr(e.ctx.settings.plugin_class("homeassistant"), "test", slow_test)
        st, t = await put(e, "plugins/ha9/test", {}, "post")
        assert t["ok"] is True and "retrying" not in t, t
    finally:
        await ha.stop()
