"""museum plugin against a fake museum server (invented works, drawn pictures): the public-domain mark, the family
preset, the options, the daily list, the changes, the address guard and the widgets."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import jsonschema
import pytest
from aiohttp import web

pytest.importorskip("PIL")

from tests.plugins.fakes.museum import FakeMuseum  # noqa: E402
from tests.plugins.harness import SIZES, Harness, check_golden, view_of  # noqa: E402
from ttywall.core.credit import credit_of  # noqa: E402
from ttywall.plugins import _museum as M  # noqa: E402
from ttywall.plugins.base import validate_options  # noqa: E402
from ttywall.plugins.museum import MuseumPlugin  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

NOW = datetime(2026, 12, 22, 14, 27, tzinfo=timezone.utc).timestamp()
GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))


@pytest.fixture
async def fake():
    f = FakeMuseum()
    await f.start()
    yield f
    await f.stop()


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(fake, clock=None, **config):
    config.setdefault("mirror", fake.url)
    config.setdefault("timezone", "UTC")
    return Harness(MuseumPlugin(now=clock or Clock()), config, interval=60.0)


async def poll(h):
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def picture(h):
    try:
        return await h.plugin.picture(h.ctx, h.plugin.photos(h.ctx)[0].id)
    finally:
        await h.sessions.close()


def pictures_asked(fake) -> set[str]:
    return {p.rsplit("/", 1)[1] for p in fake.asked if p.startswith("/img/")}


def test_schema_and_checks():
    jsonschema.Draft202012Validator.check_schema(MuseumPlugin.config_schema)
    validate_options(MuseumPlugin, {"id": "m", "type": "museum"})
    validate_options(MuseumPlugin, {"id": "m", "type": "museum", "provider": "met", "department": "European Paintings",
                                    "change": "daily", "exclude": ["storm"]})
    for bad in ({"provider": "chicago"}, {"change": "weekly"}, {"change": "30"},
                {"provider": "met", "department": "Paintings"}, {"from_year": 1900, "to_year": 1800}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(MuseumPlugin, {"id": "m", "type": "museum", **bad})
    assert MuseumPlugin.config_schema["properties"]["family"]["default"] is True


@pytest.mark.parametrize("flag", [False, None, "true", 1, "missing"])
async def test_a_met_work_without_the_public_domain_mark_is_never_fetched(fake, flag):
    fake.met_add(1, isPublicDomain=flag)
    if flag == "missing":
        del fake.met[1]["isPublicDomain"]
    fake.met_add(2)
    clock = Clock()
    h = make(fake, clock, provider="met", change="60")
    for _ in range(5):
        snap = await poll(h)
        assert snap.facts["title"] == "Meadow number 2"
        await picture(h)
        clock.t += 60
    assert pictures_asked(fake) == {"met2.jpg"}


@pytest.mark.parametrize("flag", ["Copyrighted", None, "cc0", "", "missing"])
async def test_a_cleveland_work_without_cc0_is_never_fetched(fake, flag):
    fake.cleveland_add(1, share_license_status=flag)
    if flag == "missing":
        del fake.cleveland[0]["share_license_status"]
    fake.cleveland_add(2)
    clock = Clock()
    h = make(fake, clock, change="60")
    for _ in range(5):
        await poll(h)
        await picture(h)
        clock.t += 60
    assert pictures_asked(fake) == {"cle2.jpg"}


async def test_nothing_marked_is_an_error_and_no_picture(fake):
    fake.met_add(1, isPublicDomain=False)
    h = make(fake, provider="met")
    with pytest.raises(ValueError, match="no work"):
        await poll(h)
    assert h.plugin.photos(h.ctx) is None and not pictures_asked(fake)


async def test_the_facts_and_requests(fake):
    fake.cleveland_add(7, title="<i>Quay</i> &amp; boats")
    h = make(fake, kind="prints", keyword="quay", from_year=1800, to_year=1900, department="Prints")
    snap = await poll(h)
    f = snap.facts
    assert (f["title"], f["artist"], f["date"], f["medium"]) == ("Quay & boats", "Ilse Korvanen", "1924",
                                                                 "tempera on board")
    assert f["museum"] == "The Cleveland Museum of Art" and f["next_at"] == NOW + 33 * 60 and not snap.items
    assert credit_of(f).line == "Picture and data: The Cleveland Museum of Art, Open Access (CC0)"
    assert "url" not in " ".join(f) and fake.url not in str(f)
    q = parse_qs(urlsplit(fake.asked[0]).query)
    assert q["cc0"] == ["1"] and q["type"] == ["Print"] and q["q"] == ["quay"] and q["department"] == ["Prints"]
    assert q["created_after"] == ["1800"] and q["created_before"] == ["1900"]
    assert fake.headers[0]["User-Agent"].startswith("ttywall (+https://github.com/")
    assert not fake.violations


async def test_met_search_and_one_record_per_change(fake):
    for n in (1, 2, 3):
        fake.met_add(n)
    clock = Clock()
    h = make(fake, clock, provider="met", department="european paintings")
    await poll(h)
    clock.t += 120
    await poll(h)
    q = parse_qs(urlsplit(fake.asked[0]).query)
    assert q["departmentId"] == ["11"] and q["medium"] == ["Paintings"] and q["isPublicDomain"] == ["true"]
    assert len(fake.asked) == 2                          # the list and one record; the same hour asks nothing


async def test_the_work_changes_and_the_list_is_daily(fake):
    for n in (1, 2, 3, 4):
        fake.cleveland_add(n)
    clock = Clock()
    h = make(fake, clock)
    seen = []
    for _ in range(4):
        seen.append((await poll(h)).facts["title"])
        clock.t += 3600
    assert len(set(seen)) == 4 and sum("/api/artworks/" in p for p in fake.asked) == 1
    clock.t += 86400
    await poll(h)
    assert sum("/api/artworks/" in p for p in fake.asked) == 2


async def test_a_failed_renewal_keeps_yesterdays_list(fake):
    fake.cleveland_add(1)
    clock = Clock()
    h = make(fake, clock)
    await poll(h)
    fake.status, clock.t = 500, clock.t + 90000
    assert (await poll(h)).facts["title"] == "Harbour number 1"


def test_daily_change_is_at_midnight_of_the_time_zone():
    p = MuseumPlugin(now=Clock())
    h = Harness(p, {"change": "daily", "timezone": "Europe/Berlin"})
    _n, next_at = p.slot(h.ctx)
    assert datetime.fromtimestamp(next_at, timezone.utc).strftime("%d %H:%M") == "22 23:00"


@pytest.mark.parametrize("field,value", [("title", "Nude by the window"), ("title", "The Bathers"),
                                         ("title", "Skull and candle"), ("tags", [{"term": "Nudes"}]),
                                         ("department", "Arms and Armor")])
def test_the_family_preset(field, value):
    record = {"objectID": 1, "isPublicDomain": True, "title": "Meadow", "tags": [], field: value,
              "primaryImageSmall": "https://images.metmuseum.org/a.jpg"}
    work = M.met_work(record)
    assert not M.allowed(work, {}) and M.allowed(work, {"family": False})


def test_filters(fake=None):
    record = {"objectID": 1, "isPublicDomain": True, "title": "Deadwood river", "medium": "Oil on canvas",
              "primaryImageSmall": "https://images.metmuseum.org/a.jpg",
              "measurements": [{"elementName": "Overall", "elementMeasurements": {"Width": 40, "Height": 60}}]}
    work = M.met_work(record)
    assert M.allowed(work, {})                           # whole words only
    assert not M.allowed(work, {"exclude": ["river"]}) and M.allowed(work, {"exclude": ["rive", ""]})
    assert M.allowed(work, {"orientation": "portrait"}) and not M.allowed(work, {"orientation": "landscape"})
    assert not M.allowed(M.met_work({**record, "measurements": None}), {"orientation": "portrait"})


def test_a_picture_must_be_on_the_museums_host():
    for bad in ("http://images.metmuseum.org/a.jpg", "https://example.com/a.jpg", "https://192.0.2.1/a.jpg",
                "https://images.metmuseum.org@example.com/a.jpg", "https://[broken/a.jpg", "file:///etc/passwd", 5):
        assert M.met_work({"objectID": 1, "isPublicDomain": True, "primaryImageSmall": bad}) is None
    assert M.image_ok("https://openaccess-cdn.clevelandart.org/a.jpg", "cleveland")


@pytest.mark.parametrize("provider", ["met", "cleveland"])
async def test_refused_unreachable_and_malformed(fake, provider):
    """There are no credentials: a refusal (403) is a failure with back-off, never ``AuthError``."""
    fake.status = 403
    with pytest.raises(ConnectionError, match="403"):
        await poll(make(fake, provider=provider))
    with pytest.raises(OSError):
        await poll(make(fake, provider=provider, mirror="http://127.0.0.1:9"))
    fake.status = 200

    async def bad(request):
        return web.Response(text="<html>a challenge page</html>")

    fake.handle = bad
    with pytest.raises(ValueError, match="not JSON"):
        await poll(make(fake, provider=provider))


async def test_a_gone_met_record_is_skipped(fake):
    fake.met_add(1)
    fake.met_add(2)
    gone = dict(fake.met)
    fake.met = {1: gone[1], 2: gone[2]}
    h = make(fake, provider="met")
    handle = fake.handle

    async def some(request):
        return web.Response(status=404) if request.path.endswith("/objects/1") else await handle(request)

    fake.handle = some
    assert (await poll(h)).facts["title"] == "Meadow number 2"


async def test_no_picture_address_in_logs_or_facts(fake, caplog):
    """The marker stands for anything in a picture address: it reaches neither the snapshot nor the log."""
    marker = "marker-picture-address"
    fake.cleveland_add(1, images={"web": {"url": f"{fake.url}/img/{marker}.jpg", "width": "9", "height": "6"}})
    caplog.set_level(logging.DEBUG, logger="ttywall")
    h = make(fake)
    snap = await poll(h)
    assert await picture(h)
    assert marker not in str(snap) and marker not in caplog.text and not fake.violations


async def test_no_problem_appears_or_clears(fake):
    fake.cleveland_add(1)
    assert (await poll(make(fake))).items == ()


async def test_the_widgets(fake):
    fake.cleveland_add(3)
    snap = await poll(make(fake))
    check_golden("museum_label", MuseumPlugin.widgets["label"](), view_of(snap, now=NOW), GOLDEN_SIZES)
    check_golden("museum_work", MuseumPlugin.widgets["work"](), view_of(snap, now=NOW), GOLDEN_SIZES)
