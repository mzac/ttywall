"""#79: /api/v1/openapi.json (behind sign-in), every route summarised, docs/api.md not stale."""
from __future__ import annotations

from pathlib import Path

from tests.web.conftest import build_env, env  # noqa: F401
from ttywall.web import openapi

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
