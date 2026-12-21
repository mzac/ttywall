"""#79: /api/v1/openapi.json (behind sign-in), every route summarised, docs/api.md not stale."""
from __future__ import annotations

import json
import re
from pathlib import Path

from tests.web.conftest import build_env, env  # noqa: F401
from ttywall.web import openapi
from ttywall.web.openapi_schemas import NON_JSON, PENDING, REQUESTS, RESPONSES

ROOT = Path(__file__).resolve().parents[2]


async def test_needs_sign_in(fresh):
    r = await fresh.client.get("/api/v1/openapi.json")
    assert r.status in (401, 403)


async def test_served_and_complete(env):  # noqa: F811
    r = await env.client.get("/api/v1/openapi.json")
    assert r.status == 200
    d = await r.json()
    assert d["openapi"].startswith("3.")
    assert "/messages" in d["paths"] and d["paths"]["/messages"]["post"]["x-ttywall-role"] == "control"
    assert d["paths"]["/auth/login"]["post"]["x-ttywall-role"] == "none"
    missing = [f"{m} {p}" for p, ops in d["paths"].items() for m, op in ops.items() if not op["summary"]]
    assert not missing, f"add a summary in web/openapi.py SUMMARIES: {missing}"
    stale = set(openapi.SUMMARIES) - {f"{m.upper()} {p}" for p, ops in d["paths"].items() for m in ops}
    assert not stale, f"summaries for routes that no longer exist: {stale}"


def test_api_md_is_current():
    want = openapi.render_markdown(openapi.offline_spec())
    have = (ROOT / "docs" / "api.md").read_text()
    assert have == want, "docs/api.md is stale: run scripts/gen-api-docs.py"


async def test_every_route_has_a_response_schema_or_is_pending(env):  # noqa: F811
    d = await (await env.client.get("/api/v1/openapi.json")).json()
    ops = {f"{m.upper()} {p}": op for p, o in d["paths"].items() for m, op in o.items()}
    typed, pending, other = set(RESPONSES), set(PENDING), set(NON_JSON)
    assert not (typed & pending or typed & other or pending & other), "a route is in two of RESPONSES/NON_JSON/PENDING"
    loose = set(ops) - typed - pending - other
    assert not loose, f"add a response schema in web/openapi_schemas.py RESPONSES, NON_JSON or list in PENDING: {sorted(loose)}"
    stale = (typed | pending | other | set(REQUESTS)) - set(ops)
    assert not stale, f"schemas for routes that no longer exist: {sorted(stale)}"
    for key in typed:
        content = [r for c, r in ops[key]["responses"].items() if c[0] == "2"][0]["content"]
        assert content["application/json"]["schema"]


def test_refs_resolve():
    spec = openapi.offline_spec()
    text = json.dumps(spec)
    for name in set(re.findall(r"#/components/schemas/(\w+)", text)):
        assert name in spec["components"]["schemas"], name


async def test_state_alias_is_registered(env):  # noqa: F811
    routes = {(r.method, r.resource.canonical): r.handler for r in env.client.app.router.routes() if r.resource}
    assert routes[("GET", "/api/state")] is routes[("GET", "/api/v1/state")]
    r = await env.client.get("/api/state")
    assert r.status == 200
    assert (await r.json()).keys() == (await (await env.client.get("/api/v1/state")).json()).keys()


async def test_no_example_values(env):  # noqa: F811
    text = json.dumps(await (await env.client.get("/api/v1/openapi.json")).json())
    assert '"example"' not in text and '"examples"' not in text


async def test_request_bodies_are_typed_and_the_special_answers_described(env):  # noqa: F811
    d = await (await env.client.get("/api/v1/openapi.json")).json()
    ops = {f"{m.upper()} {p}": op for p, o in d["paths"].items() for m, op in o.items()}
    body = ops["POST /auth/login"]["requestBody"]
    assert body["required"] is True
    sch = body["content"]["application/json"]["schema"]
    assert sch["required"] == ["username", "password"] and sch["properties"]["username"] == {"type": "string"}
    assert ops["POST /mute"]["requestBody"]["required"] is False
    assert "text/event-stream" in ops["GET /events"]["responses"]["200"]["content"]
    assert "image/png" in ops["GET /fonts/{name}/preview.png"]["responses"]["200"]["content"]
    assert "101" in ops["GET /display/ws"]["responses"]
    assert "multipart/form-data" in ops["POST /system/restore"]["requestBody"]["content"]
    assert not PENDING, f"still without a response schema: {sorted(PENDING)}"
