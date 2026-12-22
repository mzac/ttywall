"""Every page of the navigation has a help entry; its text is short and the links are relative."""

from pathlib import Path

from ttywall.web.help import DOCS, PAGE_HELP, help_for
from ttywall.web.pages import NAV


def test_every_nav_page_has_help():
    for href, label, _lvl in NAV:
        page = {"./": "overview", "displays#pages": "displays"}.get(href, href)  # Pages is a tab of the displays page
        assert help_for(page) is not None, label


def test_help_entries_are_short_and_relative():
    for page, h in PAGE_HELP.items():
        assert len(h["about"]) < 200 and 1 <= len(h["steps"]) <= 4, page
        for _label, href in h["links"]:
            assert "://" not in href and not href.startswith("/"), (page, href)
        assert (Path(__file__).parents[2] / "docs" / h["doc"]).is_file(), (page, h["doc"])
        assert help_for(page)["doc_url"] == DOCS + h["doc"]


def test_links_follow_the_users_navigation():
    viewer = {"./", "problems", "messages", "timers"}
    assert help_for("overview", viewer)["links"] == [("Problems", "problems")]
    assert ("Sources", "sources") in help_for("overview")["links"]


# --- bundled documentation (/help) and the first-run checklist (#560) ---

from ttywall.web import helpdocs  # noqa: E402


def test_markdown_is_escaped_and_links_are_safe():
    out = helpdocs.render_markdown("# T\n\n<script>alert(1)</script> [x](javascript:alert(1)) ![i](http://e.example.com/a.png)\n\n"
                                   "[ok](other.md#sec) [ext](https://example.com/) `a<b`\n\n| a | b |\n|---|---|\n| 1 | <i> |\n", "plugins/x")
    assert "<script" not in out and "javascript:" not in out and "<img" not in out and "&lt;i&gt;" in out
    assert 'href="help?doc=plugins/other#sec"' in out
    assert 'href="https://example.com/" target="_blank" rel="noopener noreferrer"' in out
    assert "<code>a&lt;b</code>" in out and "<table>" in out and '<h2 id="t">' in out


def test_search_finds_a_plugin_option_by_name():
    docs = helpdocs.load_docs()
    assert "plugins/camera" in docs and "plugins" in docs
    opt = next(k for k in ("interval", "snapshot_url", "url") if any(k in s[2] for s in docs["plugins/camera"].sections))
    assert any(h["slug"] == "plugins/camera" for h in helpdocs.search(docs, opt, limit=500))
    assert helpdocs.search(docs, "") == [] and helpdocs.search(docs, "zzzqqqxxnothing") == []


async def test_help_pages_render(env):
    c = env.client
    r = await c.get("/help")
    assert r.status == 200 and "help?doc=plugins/camera" in await r.text()
    r = await c.get("/help", params={"doc": "plugins/camera"})
    assert r.status == 200 and "<article" in await r.text()
    r = await c.get("/help", params={"q": "snapshot"})
    assert r.status == 200 and "result" in await r.text()
    assert (await c.get("/help", params={"doc": "../../etc/passwd"})).status == 404
    r = await c.get("/")
    assert 'id="checklist"' in await r.text()


def test_every_help_doc_is_bundled():
    docs = helpdocs.load_docs()
    for h in PAGE_HELP.values():
        assert h["doc"][:-3] in docs


def test_generated_markers_are_hidden_and_snippets_are_plain():
    out = helpdocs.render_markdown("Intro\n<!-- BEGIN GENERATED:options -->\n| a | b |\n|---|---|\n| `x` | **y** |\n<!-- END GENERATED:options -->\n")
    assert "GENERATED" not in out and "&lt;!--" not in out and "<table>" in out
    docs = {"d": helpdocs.Doc("d", "D", "", helpdocs._sections("# D\n<!-- BEGIN GENERATED:x -->\n| `interval` | **seconds** |\n"))}
    hit = helpdocs.search(docs, "interval")[0]
    assert "GENERATED" not in hit["snippet"] and "`" not in hit["snippet"] and "*" not in hit["snippet"] and "|" not in hit["snippet"]


def test_titles_keep_underscores_in_names():
    assert helpdocs._title("# HTTP snapshot plugin (`http_snapshot`)\n", "x") == "HTTP snapshot plugin (http_snapshot)"
    assert helpdocs._title("# _Weather_ and **wind**\n", "x") == "Weather and wind"


def test_every_page_template_has_help():
    import importlib.machinery
    import importlib.util

    path = str(Path(__file__).parents[2] / "scripts" / "plugin-check")
    loader = importlib.machinery.SourceFileLoader("plugin_check_mod", path)
    spec = importlib.util.spec_from_loader("plugin_check_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    got = mod.help_entries()
    assert len(got) >= 10 and all(ok for _p, ok in got), got
