"""rss plugin against a fake feed server (invented headlines)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.rss import NOW, CITY, WORLD, FakeFeeds, atom, rss
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.core.state import Severity, Snapshot, SourceState, SourceStatus, SourceView
from ttywall.plugin_api import AuthError
from ttywall.plugins._news_boxes import FeatureWidget, HeadlinesWidget, TickerWidget
from ttywall.plugins.base import validate_options
from ttywall.plugins._feed import plain  # noqa: E402
from ttywall.plugins.rss import RssPlugin, clean_link, cut, parse
from ttywall.render import newsmodel as M
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM


@pytest.fixture
async def fake():
    f = FakeFeeds()
    await f.start()
    yield f
    await f.stop()


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def three(fake) -> list[dict]:
    return [fake.row("/world.xml", name="World desk"), fake.row("/city.atom", name="City news"),
            fake.row("/science.json", name="Science")]


def harness(fake, feeds=None, secrets=None, clock=None, plugin=None, **config):
    clock = clock or Clock()
    plugin = plugin or RssPlugin(now=clock, clock=clock)
    h = Harness(plugin, {"feeds": three(fake) if feeds is None else feeds, **config}, secrets or {})
    h.clock = clock
    return h


async def poll(h):
    return await h.plugin.poll(h.ctx)


def titles(snap):
    return [s["title"] for s in snap.facts["stories"]]


async def test_three_formats_cleaned_deduplicated_and_read_only(fake):
    h = harness(fake)
    snap = await poll(h)
    await h.stop()
    assert titles(snap) == ["Night trains return to the coast line", "Library stays open until midnight",
                            "Fishing villages agree on a winter harbour", "Deep-sea camera films a squid"]
    first = snap.facts["stories"][0]
    assert first["summary"] == "The first sleeper leaves on Friday."       # no mark-up, no script
    assert first["link"] == "https://example.com/night-trains?id=7"         # tracking parameters dropped
    assert first["at"] == NOW - 720 and first["feed"] == 0
    assert [f["name"] for f in snap.facts["feeds"]] == ["World desk", "City news", "Science"]
    assert [f["colour"] for f in snap.facts["feeds"]] == ["blue", "teal", "violet"]
    assert all(f["ok"] for f in snap.facts["feeds"]) and [len(f["marks"]) for f in snap.facts["feeds"]] == [2, 1, 1]
    assert snap.items == () and not fake.violations
    assert fake.seen_headers[0]["User-Agent"].startswith("ttywall (")


async def test_filters_age_cap_and_watched_words(fake):
    h = harness(fake, include=["library", "trains", "squid"], exclude=["squid"], max_age_hours=1,
                watch=["midnight"], watch_severity="warn")
    snap = await poll(h)
    await h.stop()
    assert titles(snap) == ["Night trains return to the coast line", "Library stays open until midnight"]
    assert [(i.title, i.severity) for i in snap.items] == [("Library stays open until midnight", Severity.WARN)]
    h = harness(fake, per_feed=1)
    snap = await poll(h)
    await h.stop()
    assert len(snap.facts["stories"]) == 3 and [len(f["marks"]) for f in snap.facts["feeds"]][0] == 2


async def test_etag_ttl_and_polite_back_off(fake):
    fake.docs["/world.xml"] = ("application/rss+xml", rss(WORLD, ttl=60))
    h = harness(fake)
    await poll(h)
    n = len(fake.requests)
    h.clock.t += 1200
    snap = await poll(h)
    assert len(fake.requests) == n + 2                       # the feed with a ttl of an hour is left alone
    assert titles(snap)[0] == "Night trains return to the coast line"
    assert fake.seen_headers[-1].get("If-None-Match")
    fake.status["/city.atom"] = 429
    fake.headers["/city.atom"] = {"Retry-After": "7200"}
    h.clock.t += 1200
    snap = await poll(h)
    feeds = snap.facts["feeds"]
    assert [f["ok"] for f in feeds] == [True, False, True] and "429" in feeds[1]["error"]
    assert "Library stays open until midnight" in titles(snap)        # its last stories stay
    n = len([r for r in fake.requests if r[1] == "/city.atom"])
    h.clock.t += 3000
    await poll(h)
    assert len([r for r in fake.requests if r[1] == "/city.atom"]) == n     # Retry-After
    await h.stop()


async def test_one_broken_feed_does_not_hide_the_others_and_all_broken_fails(fake):
    fake.docs["/city.atom"] = ("text/html", "<!DOCTYPE html><html></html>")
    h = harness(fake)
    snap = await poll(h)
    assert [f["ok"] for f in snap.facts["feeds"]] == [True, False, True] and len(titles(snap)) == 3
    fake.status = {p: 500 for p in fake.docs}
    h2 = harness(fake)
    with pytest.raises(ConnectionError, match="no feed could be read"):
        await poll(h2)
    await h.stop()
    await h2.stop()


async def test_no_feeds(fake):
    h = harness(fake, feeds=[])
    snap = await poll(h)
    assert not snap.facts["feeds"] and await h.plugin.test(h.ctx) == "no feeds yet: add one"
    await h.stop()


async def test_test_names_the_broken_feed(fake):
    h = harness(fake)
    assert await h.plugin.test(h.ctx) == "connected; 3 feed(s), 4 story(ies)"
    h = harness(fake, feeds=[fake.row("/world.xml"), fake.row("/nothing.xml")])
    with pytest.raises(ConnectionError, match="feed 2: "):
        await h.plugin.test(h.ctx)
    await h.stop()


async def test_secret_address_never_leaks(fake, caplog):
    marker = "s3cr3tmarker0123456789"
    fake.docs[f"/private/{marker}.xml"] = ("application/rss+xml", rss(
        [("A private story", 5, "x", f"https://example.com/a?feed={marker}"),
         ("Another one", 6, "y", "https://example.com/b?token=abc123")]))
    url = f"{fake.url}/private/{marker}.xml"
    caplog.set_level(logging.DEBUG, logger="ttywall")
    h = harness(fake, feeds=[{}], secrets={"url1": url})
    snap = await poll(h)
    assert snap.facts["feeds"][0]["name"] == "Feed 1"
    assert [s["link"] for s in snap.facts["stories"]] == ["", "https://example.com/b"]
    fake.status[f"/private/{marker}.xml"] = 403
    h.clock.t += 1200
    with pytest.raises(AuthError) as err:
        await poll(h)
    await h.stop()
    dump = json.dumps([dict(s) for s in snap.facts["stories"]]) + str(snap.items) + str(err.value) + caplog.text
    assert marker not in dump


async def test_a_changed_address_forgets_the_old_stories(fake):
    h = harness(fake, feeds=[{}], secrets={})
    plugin = h.plugin
    h = harness(fake, feeds=[fake.row("/world.xml")], plugin=plugin)
    assert len(titles(await poll(h))) == 2
    await h.stop()
    h = harness(fake, feeds=[fake.row("/nothing.xml")], plugin=plugin)
    with pytest.raises(ConnectionError):
        await poll(h)
    await h.stop()


@pytest.mark.parametrize("doc", [
    b'<!DOCTYPE rss [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>',
    '<!DOCTYPE rss SYSTEM "x"><rss/>'.encode("utf-16"),
    b"<html><body>hello</body></html>", b"<sitemap/>", b"not a feed", b'{"version": "1", "items": []}', b"<rss>",
])
def test_refused_documents(doc):
    with pytest.raises(ValueError):
        parse(doc)


def test_parse_details():
    entries, ttl = parse(atom(CITY).encode())
    assert entries[0]["title"] == "Library stays open until midnight"      # not the picture's media:title
    assert entries[0]["link"] == "https://example.net/library" and ttl == 0
    entries, _ = parse(rss([("t" * 500, None, "word " * 200, "javascript:alert(1)"),
                            ("Same text", 1, "Same text.", "https://example.com/x")]).encode())
    assert len(entries[0]["title"]) <= 200 and len(entries[0]["summary"]) <= 280
    assert entries[0]["summary"].endswith("…") and entries[0]["at"] is None and entries[1]["summary"] == ""
    assert clean_link("javascript:alert(1)") == "" and clean_link("https://user:pw@example.com/") == ""
    assert clean_link("https://example.com/" + "a" * 500) == ""
    assert cut("one two three", 9) == "one two…"


async def test_undated_entries_keep_their_first_seen_time(fake):
    fake.docs["/world.xml"] = ("application/rss+xml", rss([("No date", None, "", "https://example.com/n")]))
    h = harness(fake, feeds=[fake.row("/world.xml")])
    first = (await poll(h)).facts["stories"][0]["at"]
    h.clock.t += 1200
    assert (await poll(h)).facts["stories"][0]["at"] == first == NOW
    await h.stop()


async def test_rejected_credentials_and_malformed_answers(fake):
    fake.status["/world.xml"] = 401
    h = harness(fake, feeds=[fake.row("/world.xml")])
    with pytest.raises(AuthError, match="401"):          # the source becomes auth_failed
        await poll(h)
    del fake.status["/world.xml"]
    fake.docs["/world.xml"] = ("application/rss+xml", "<rss><channel>")          # malformed answer
    h = harness(fake, feeds=[fake.row("/world.xml")])
    with pytest.raises(ConnectionError, match="not a valid feed"):
        await poll(h)
    await h.stop()


async def test_watched_item_appears_and_clears(fake):
    h = harness(fake, watch=["trains"], watch_hours=1)
    assert [i.severity for i in (await poll(h)).items] == [Severity.INFO]
    h.clock.t += 3600
    assert (await poll(h)).items == ()                       # the problem clears with the story's age
    await h.stop()


def test_schema_and_check_config():
    assert list(RssPlugin.secrets) == [f"url{n}" for n in range(1, 9)]
    validate_options(RssPlugin, {"id": "n", "type": "rss", "feeds": [{"url": "https://example.com/feed.xml"}]})
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"feeds": [{}] * 9}, RssPlugin.config_schema)
    assert RssPlugin.check_config({"feeds": [{"url": "https://example.com/?author=a"}, {}]}, interval=1200) is None
    for bad in ("https://example.com/f?token=x", "https://u:p@example.com/f", "ftp://example.com/f"):
        path, _rule = RssPlugin.check_config({"feeds": [{"url": bad}]})
        assert path == ["feeds", 0, "url"]
    with pytest.raises(ValueError):
        RssPlugin.check_config({}, interval=60)


# ---- widgets -------------------------------------------------------------------------------------------------------

async def snapshot(fake) -> Snapshot:
    h = harness(fake)
    snap = await poll(h)
    await h.stop()
    return snap


@pytest.mark.parametrize("name,widget", [("headlines", HeadlinesWidget), ("feature", FeatureWidget),
                                         ("ticker", TickerWidget)])
async def test_golden(fake, name, widget):
    sizes = SIZES if name != "ticker" else (("40x1", 40, 1, (LINUX_BLOCKS, LINUX, XTERM)), *SIZES)
    check_golden(f"rss_{name}", widget(), view_of(await snapshot(fake), NOW), sizes)


async def test_widgets_in_every_state(fake):
    snap = await snapshot(fake)
    none = SourceView("t1", (), {}, SourceStatus(state=SourceState.STALE), NOW)
    empty = view_of(Snapshot(facts={"feeds": [], "stories": []}), NOW)
    old = view_of(snap, NOW, state=SourceState.FAILED)
    for widget in (HeadlinesWidget(), FeatureWidget({"feed": "nobody"}), TickerWidget()):
        for view in (none, empty, old, view_of(snap, NOW)):
            for w, h in ((40, 8), (40, 1), (100, 20)):
                render(widget, view, w, h, LINUX)
    assert "no feeds yet" in render(HeadlinesWidget(), empty, 40, 8, XTERM)
    assert "failed: old headlines" in render(HeadlinesWidget(), old, 40, 8, XTERM)
    assert "failed" in render(TickerWidget(), old, 80, 1, XTERM)
    only = render(HeadlinesWidget({"feed": "science"}), view_of(snap, NOW), 80, 8, LINUX_BLOCKS)
    assert "squid" in only and "trains" not in only
    # the ticker changes by headline
    a = render(TickerWidget({"seconds": 10}), view_of(snap, NOW), 80, 1, XTERM)
    b = render(TickerWidget({"seconds": 10}), view_of(snap, NOW + 10), 80, 1, XTERM)
    assert a.split("\n")[0] != b.split("\n")[0]


async def test_feed_colours_are_never_a_state_colour(fake):
    for name, (rgb, console) in M.COLOURS.items():
        assert console not in (1, 3, 9, 11), name


async def test_pixel_box(fake):
    view = view_of(await snapshot(fake), NOW)
    w = FeatureWidget()
    assert w.pixel_state(view, None, NOW) and FeatureWidget({"pixels": "off"}).pixel_state(view, None, NOW) is None
    for size in ((320, 160), (960, 540), (1900, 300)):
        assert w.render_pixels(view, None, *size, NOW).size == size


async def test_entries_of_one_feed_may_share_a_link_or_a_title(fake):
    same = "https://example.com/"
    fake.docs["/world.xml"] = ("application/rss+xml", rss([
        ("Release 2", 5, "", same), ("Release 1", 50, "", same), ("Daily news", 60, "", same + "b"),
        ("Daily news", 90, "", same + "a"), ("Daily news", 91, "", same + "a")]))
    h = harness(fake, feeds=[fake.row("/world.xml")])
    assert titles(await poll(h)) == ["Release 2", "Release 1", "Daily news", "Daily news"]
    await h.stop()


async def test_a_story_over_the_cap_does_not_hide_its_copy(fake):
    fake.docs["/world.xml"] = ("application/rss+xml", rss([
        ("First", 5, "", "https://example.com/1"), ("Second", 50, "", "https://example.com/2")]))
    fake.docs["/city.atom"] = ("application/atom+xml", atom([("Second", 40, "", "https://example.net/2")]))
    h = harness(fake, feeds=[fake.row("/world.xml"), fake.row("/city.atom")], per_feed=1)
    assert titles(await poll(h)) == ["First", "Second"]
    await h.stop()


async def test_a_date_in_the_future_counts_from_the_first_sight(fake):
    fake.docs["/world.xml"] = ("application/rss+xml", rss([("Ahead", -60, "", "https://example.com/n")]))
    h = harness(fake, feeds=[fake.row("/world.xml")])
    for later in (0, 1200, 7200):       # also once the date has passed
        h.clock.t = NOW + later
        assert (await poll(h)).facts["stories"][0]["at"] == NOW
    await h.stop()


def test_plain_text():
    assert plain("<p>A <a href='x'><b>harbour</b></a>, and</p><p>more</p>") == "A harbour, and more"
    assert plain("<!-- wp:paragraph <p>no</p> -->Yes &amp; <!-- cut") == "Yes &"
    assert plain('Words <img src="data:' + "a" * 30_000 + '"> after') == "Words"
    assert parse(rss([("A", 1, "", "")]).replace("<channel>", "<channel><ttl>²</ttl>").encode())[1] == 0
