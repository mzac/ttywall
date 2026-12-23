"""#757: Settings in groups, and PATCH of the "general" section that several forms share: one never touches the keys
or secrets of another."""

from __future__ import annotations

import re

from tests.web.test_m10 import put  # noqa: F401

FULL = {"instance": "node1", "timezone": "Europe/Berlin", "time_format": "12h", "header_clock": "right",
        "header_date": False, "header_spinner": True, "allow_plaintext_displays": True, "self_source": False, "mcp": True,
        "session_idle_days": 3, "session_absolute_days": 20,
        "proxy_signin": {"enabled": True, "user_header": "X-Auth-User"},
        "oidc": {"enabled": True, "issuer": "https://id.example.com", "client_id": "ttywall"}}
SECRETS = {"metrics_token": "scrape-token-00001", "oidc_client_secret": "a-client-secret-value"}
# the keys of each form, and a change of each
FORMS = {
    "general": {"instance": "node2", "timezone": "UTC", "time_format": None},
    "display-defaults": {"header_clock": None, "header_date": None, "header_seconds": False, "header_spinner": None},
    "connection": {"allow_plaintext_displays": None},
    "sign-in": {"session_idle_days": None, "session_absolute_days": 40, "proxy_signin": None, "oidc": None},
    "self": {"self_source": None},
    "mcp": {"mcp": None},
}


async def patch(env, settings, secrets=None):
    body = {"settings": settings, **({"secrets": secrets} if secrets else {})}
    return await put(env, "settings/general", body, "patch")


def stored(env):
    got = env.settings.get_section("general")
    return got[0] if got else None


def names(env):
    return sorted(s["name"] for s in env.settings.secret_info("settings", "general"))


async def test_saving_one_form_keeps_the_values_of_the_others(env):
    assert (await put(env, "settings/general", {"settings": FULL, "secrets": SECRETS}))[0] == 200
    expect = dict(FULL)
    for form, changes in FORMS.items():
        status, doc = await patch(env, changes)
        assert status == 200, (form, doc)
        expect.update(changes)
        expect = {k: v for k, v in expect.items() if v is not None}
        assert stored(env) == expect, form
        assert names(env) == sorted(SECRETS), form
    assert env.settings.get_secret("settings", "general", "metrics_token") == SECRETS["metrics_token"]
    assert env.settings.get_secret("settings", "general", "oidc_client_secret") == SECRETS["oidc_client_secret"]


async def test_one_secret_alone_and_no_secret_in_any_answer(env):
    assert (await patch(env, {"instance": "node1"}, {"oidc_client_secret": SECRETS["oidc_client_secret"]}))[0] == 200
    status, doc = await patch(env, {}, {"metrics_token": SECRETS["metrics_token"]})
    assert status == 200 and stored(env) == {"instance": "node1"} and names(env) == sorted(SECRETS)
    page = await (await env.client.get("/settings")).text()
    for value in SECRETS.values():
        assert value not in str(doc) and value not in page
    # removing the last key keeps the section while it still holds secrets (deleting it would drop them)
    assert (await patch(env, {"instance": None}))[0] == 200
    assert stored(env) == {} and names(env) == sorted(SECRETS)


async def test_nothing_left_leaves_no_section(env):
    assert (await patch(env, {"allow_plaintext_displays": None}))[0] == 200 and stored(env) is None
    assert (await patch(env, {"header_spinner": True}))[0] == 200
    assert (await patch(env, {"header_spinner": None}))[0] == 200 and stored(env) is None


async def test_refused_changes_write_nothing(env):
    assert (await put(env, "settings/general", {"settings": FULL, "secrets": SECRETS}))[0] == 200
    for changes, secrets, field in (({"timezone": "Nowhere/Else"}, None, "timezone"),
                                    ({"session_idle_days": -1}, None, "session_idle_days"),
                                    ({"nonsense": 1}, None, None), ({"instance": "x"}, {"metrics_token": "short"}, "metrics_token"),
                                    ({"metrics_token_env": "HOME"}, None, None)):
        status, doc = await patch(env, changes, secrets)
        assert status == 422, (changes, status, doc)
        if field:
            assert doc["error"]["field"] == field
        assert stored(env) == FULL, changes
    assert (await put(env, "settings/mqtt", {"settings": {"host": "mqtt.example.net"}}, "patch"))[0] == 404
    assert (await put(env, "settings/general", {}, "patch"))[0] == 400


async def test_read_only_file_managed_and_roles(env):
    env.ctx.readonly = True
    assert (await patch(env, {"instance": "x"}))[0] == 409
    env.ctx.readonly = False
    env.settings.import_bootstrap({"general": {"instance": "from-file"}})
    status, doc = await patch(env, {"header_spinner": True}, {"metrics_token": SECRETS["metrics_token"]})
    assert status == 409 and doc["error"]["code"] == "managed_by_file"
    assert stored(env) == {"instance": "from-file"} and names(env) == []
    page = await (await env.client.get("/settings")).text()
    for form in ("general-form", "display-defaults-form", "connection-form", "signin-form", "mcp-form", "metrics-form"):
        assert re.search(rf'<form id="{form}" data-locked="yes"', page), form
    assert page.count("managed by the configuration file (its <code>general:</code>") == 6
    sources = await (await env.client.get("/sources")).text()
    assert 'data-act="builtin-off"' not in sources and "managed by the configuration file" in sources


async def test_patch_needs_an_administrator(env):
    r = await env.client.post("/api/v1/users", json={"name": "viewer1", "password": "viewer-password-42", "role": "viewer"},
                              headers=env.hdr())
    assert r.status in (200, 201), await r.text()
    env.client.session.cookie_jar.clear()
    await env.login("viewer1", "viewer-password-42")
    assert (await patch(env, {"instance": "x"}))[0] == 403


async def test_menu_groups_and_old_addresses(env):
    page = await (await env.client.get("/settings")).text()
    menu = page[page.index('<nav class="subtabs sidemenu"'):page.index("</nav>", page.index('<nav class="subtabs sidemenu"'))]
    assert re.findall(r'class="sidegrp" role="presentation">([^<]+)<', menu) == ["Server", "Access", "Integrations", "Data", "About"]
    assert re.findall(r'data-tab="([^"]+)"', menu) == ["general", "display-defaults", "display-connection", "users",
                                                      "sign-in", "tokens", "viewer-keys", "mqtt", "webhooks", "backup",
                                                      "import-export"]
    for path in ("/history", "/about"):
        assert "Display connection" in await (await env.client.get(path)).text()
    about = await (await env.client.get("/about")).text()
    assert "Display TLS certificate" not in about and 'id="tls-panel"' not in about
    assert about.index('id="log-tail"') < about.index('<details class="fold">')
