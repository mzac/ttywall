"""adsb plugin, input fr24_receiver: Digest, the tolerant flights.js parser, positions, privacy, health items."""

from __future__ import annotations

import json
import logging
import re
import time

import pytest

from tests.plugins.fakes.adsb import NOW0, FakeAdsb
from tests.plugins.fakes.fr24 import GPS_LAT, GPS_LON, PASSWORD, PRIVATE, USER, FakeFr24, flights_js, status_page
from tests.plugins.harness import Harness
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _adsb as A
from ttywall.plugins._fr24 import Digest, parse_challenges, parse_flights_js, parse_status
from ttywall.plugins.adsb import AdsbPlugin
from ttywall.plugins.base import validate_options


class Run:
    def __init__(self, fake, secrets=None, **config) -> None:
        self.fake = fake
        self.t = [NOW0]
        sec = {"password": PASSWORD, **(secrets or {})}
        self.h = Harness(AdsbPlugin(now=lambda: self.t[0]),
                         {"url": fake.url, "input": "fr24_receiver", "username": USER, "stream_port": 0, **config}, sec)

    async def poll(self):
        return await self.h.plugin.poll(self.h.ctx)

    async def tick(self, dt=2.0):
        self.t[0] += dt
        return await self.poll()


@pytest.fixture
async def fake():
    f = FakeFr24()
    await f.start()
    yield f
    await f.stop()


@pytest.fixture
async def run(fake):
    runs = []

    def make(secrets=None, **config):
        r = Run(fake, secrets, **config)
        runs.append(r)
        return r

    yield make
    for r in runs:
        await r.h.sessions.close()


def keys(snap):
    return {i.key: i for i in snap.items}


# ---- parser ---------------------------------------------------------------------------------------------------


def test_parser_sparse_arrays_and_missing_position():
    d = parse_flights_js(flights_js())
    assert len(d) == 5 and d["ABC000"][16] == "ZZZ100" and d["ABC001"][6] is None and d["DEF000"][14] is True
    assert d["DEF001"][16] is None  # "[..., 0,]" trailing empty slot
    assert parse_flights_js('fr24_callback({"A1":[,1,,]});')["A1"] == [None, 1, None, None]
    assert parse_flights_js(' fr24_callback( {} ) ;') == {}
    assert parse_flights_js('{"A1":["x,,y",,"a\\"[,]"]}')["A1"] == ["x,,y", None, 'a"[,]']
    assert parse_flights_js('fr24_callback({"A1":[], "A2":[ , 1 ,\n],});') == {"A1": [], "A2": [None, 1, None]}


def test_parsers_stay_fast_on_hostile_input():
    t = time.monotonic()
    for bad in ("," * 2_000_000, "{" + '"' * 2_000_000 + "}", "{" + "[," * 500_000 + "}"):
        with pytest.raises(ValueError):
            parse_flights_js(bad)
    for page in ("<script" * 80_000, "<" * 500_000, "<style>x</style>" * 30_000, "GPS " * 100_000):
        parse_status(page)
    assert time.monotonic() - t < 10
    assert parse_status("<SCRIPT>FR24 feeding NO</script >FR24 feeding YES") == {"feeding": True}


@pytest.mark.parametrize("bad", ["", "garbage", "fr24_callback(", "fr24_callback([1,2]);", "{{{{", "fr24_callback({\"a\":});",
                                 "\x00\xff" * 50, "[" * 100000])
def test_parser_garbage_is_a_clean_error(bad):
    with pytest.raises(ValueError):
        parse_flights_js(bad)


def test_parser_caps_and_ignores_non_lists():
    body = "fr24_callback({" + ",".join(f'"A{i}":["A{i}"]' for i in range(6000)) + ',"x":5});'
    assert len(parse_flights_js(body)) == 4000
    assert parse_flights_js('{"a":5,"b":[1]}') == {"b": [1]}


async def test_huge_answer_is_refused(fake, run):
    fake.flights = "fr24_callback({" + "x" * (3 * 1024 * 1024) + "});"
    with pytest.raises(ValueError, match="too large"):
        await run().poll()


def test_status_page_reads_only_the_listed_fields():
    st = parse_status(status_page())
    assert st == {"feeding": True, "uptime": "3 days, 04:05", "temp_c": 33.7, "gps_ok": True, "gps": (GPS_LAT, GPS_LON),
                  "antenna_ok": True, "sats": 9}
    assert not any(p in json.dumps(st) for p in PRIVATE)
    st = parse_status(status_page(feeding=False, gps_ok=False, antenna_ok=False))
    assert (st["feeding"], st["gps_ok"], st["antenna_ok"]) == (False, False, False)
    assert parse_status("<html>nothing</html>") == {} and parse_status("") == {}


# ---- digest ---------------------------------------------------------------------------------------------------


def test_digest_rfc7616_sha256_vector():
    """RFC 7616 section 3.9.1 (SHA-256, no userhash): the published response value."""
    d = Digest("Mufasa", "Circle of Life")
    assert d.accept(['Digest realm="http-auth@example.org", qop="auth, auth-int", algorithm=SHA-256, '
                     'nonce="7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v", opaque="FQhe/qaU925kfnzjCev0ciny7QMkPqMAFRtzCUYo5tdS"'])
    h = d.header("GET", "/dir/index.html", cnonce="f2/wE4q74E6zIJEtWaHKaf5wv/H5QzzpXusqGemxURZJ")
    assert 'response="753927fa0e85d155564e2e272a28d1802ca10daf4496794697cf8db5856cb6c1"' in h


def test_challenge_picks_sha256_over_md5():
    chs = parse_challenges(['Digest realm="a", nonce="n1", algorithm=MD5', 'Digest realm="a", nonce="n2", algorithm=SHA-256'])
    assert [c["nonce"] for c in chs] == ["n2", "n1"]
    assert parse_challenges(['Digest realm="a", nonce="n", algorithm=SHA-512-256']) == []


@pytest.mark.parametrize("alg,uh,qop", [("SHA-256", True, True), ("SHA-256", False, True), ("MD5", False, True),
                                        ("MD5", False, False), ("MD5", True, True)])
async def test_digest_variants_authenticate(alg, uh, qop):
    f = FakeFr24(alg, uh, qop)
    await f.start()
    r = Run(f)
    try:
        snap = await r.poll()
        assert snap.facts["count"] == 5
        n = f.authorised
        await r.tick()
        assert f.unauthorised == 1 and f.authorised > n  # the nonce is reused, one challenge only
    finally:
        await r.h.sessions.close()
        await f.stop()


async def test_wrong_password_is_auth_failed(fake, run):
    with pytest.raises(AuthError):
        await run({"password": "nope"}).poll()
    with pytest.raises(AuthError):
        await run({"password": ""}).poll()
    assert fake.authorised == 0


async def test_stale_nonce_is_renewed(fake, run):
    r = run()
    await r.poll()
    fake.expire_next = True
    snap = await r.tick()
    assert snap.facts["count"] == 5
    fake.forget_nonces()  # server restarted: the old nonce is unknown
    assert (await r.tick()).facts["count"] == 5


def _basic_fake():
    import base64
    from aiohttp import web
    from tests.plugins.fakes.base import FakeBase

    class Basic(FakeBase):
        async def handle(self, request):
            if request.headers.get("Authorization") != "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode():
                return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="x"'})
            return web.Response(text=flights_js())

    return Basic()


async def test_basic_only_over_https(tmp_path):
    from tests.plugins.fakes.base import self_signed

    b = _basic_fake()
    await b.start()  # plain http: the password would travel in clear, so it is never sent
    h = Harness(AdsbPlugin(), {"url": b.url, "input": "fr24_receiver", "username": USER}, {"password": PASSWORD})
    try:
        with pytest.raises(AuthError, match="only over https"):
            await h.plugin.poll(h.ctx)
        assert [r for r in b.requests] == [("GET", "/flights.js")]
    finally:
        await h.sessions.close()
        await b.stop()
    ctx, ca = self_signed(tmp_path)
    b = _basic_fake()
    await b.start(ssl_context=ctx)
    h = Harness(AdsbPlugin(), {"url": b.url, "input": "fr24_receiver", "username": USER, "ca_file": str(ca)},
                {"password": PASSWORD})
    try:
        assert (await h.plugin.poll(h.ctx)).facts["count"] == 5
    finally:
        await h.sessions.close()
        await b.stop()


async def test_expired_nonce_without_stale_flag_is_renewed_once(fake, run):
    """Some servers answer an expired nonce with a plain 401: a kept nonce gets one fresh challenge, not auth_failed."""
    fake.stale_flag = False
    r = run()
    await r.poll()
    fake.forget_nonces()
    assert (await r.tick()).facts["count"] == 5
    fake.password = "changed-on-the-box"  # a fresh challenge that fails again is a real login failure
    fake.forget_nonces()
    with pytest.raises(AuthError, match="rejected"):
        await r.tick()


async def test_nc_counts_and_the_password_never_travels(fake, run):
    r = run()
    for _ in range(4):
        await r.tick()
    ncs = [int(re.search(r"nc=([0-9a-f]{8})", h).group(1), 16) for h in fake.auth_headers]
    assert ncs == list(range(1, len(ncs) + 1)) and len(ncs) >= 6  # one nonce, counting, never repeated
    for h in fake.auth_headers:
        assert h.startswith("Digest ") and PASSWORD not in h and USER not in h  # userhash hides the name too
        assert 'username="' in h and "userhash=true" in h and "qop=auth" in h
    assert fake.violations == []


def test_same_nonce_keeps_counting():
    d = Digest("u", "p")
    ch = ['Digest realm="r", nonce="n1", qop="auth", algorithm=SHA-256']
    d.accept(ch)
    d.header("GET", "/")
    d.accept(ch)  # the same nonce again (a 401 without stale): nc must not restart at 1
    assert "nc=00000002" in d.header("GET", "/")
    d.accept(['Digest realm="r", nonce="n2", qop="auth", algorithm=SHA-256'])
    assert "nc=00000001" in d.header("GET", "/")


def test_challenge_quoted_escapes_and_combined_header():
    chs = parse_challenges(['Basic realm="b", Digest realm="a\\"b", nonce="n\\x", algorithm=MD5, qop="auth"'])
    assert chs and chs[0]["realm"] == 'a"b' and chs[0]["nonce"] == "nx"


async def test_aircraft_json_behind_digest():
    """The same login works for a decoder behind Digest."""
    f = FakeAdsb()
    await f.start()
    inner = f.handle
    fr = FakeFr24()

    async def guarded(request):
        why = fr.check(request)
        if why:
            return fr.challenge(stale=why == "stale")
        return await inner(request)

    f.handle = guarded  # type: ignore[method-assign]
    h = Harness(AdsbPlugin(), {"url": f.url, "username": USER}, {"password": PASSWORD, "location": "0,0"})
    try:
        assert (await h.plugin.poll(h.ctx)).facts["count"] == 8
    finally:
        await h.sessions.close()
        await f.stop()


# ---- polling --------------------------------------------------------------------------------------------------


async def test_poll_facts_items_and_requests(fake, run):
    r = run()
    snap = await r.poll()
    f = snap.facts
    assert (f["input"], f["count"], f["with_position"]) == ("fr24_receiver", 5, 3)
    assert f["feeding"] == "YES" and f["uptime"] == "3 days, 04:05" and f["temperature_c"] == 41.0 and f["satellites"] == 9
    assert f["messages_per_s"] == 150.0
    acs = {a.hex: a for a in A.decode(f)}
    a = acs["abc000"]
    assert a.flight == "ZZZ100" and (a.alt, a.gs, a.track, a.squawk) == (35325, 503, 224, 1200) and a.has_pos
    assert not acs["def000"].has_pos and acs["def000"].ground
    # positions relative to the box's GPS: aircraft 0.10,-0.20 vs 0.2468,-0.1357 -> south-west
    assert a.e < 0 and a.n < 0
    its = keys(snap)
    assert its["feeder/fr24"].severity == Severity.OK and its["receiver/gps"].severity == Severity.OK
    assert its["receiver/temp"].severity == Severity.OK and its["receiver/feed"].severity == Severity.OK
    assert {m for m, _ in fake.requests} == {"GET"} and fake.violations == []
    assert {p.split("?")[0] for _, p in fake.requests} == {"/flights.js", "/stats.json", "/"}


async def test_status_and_stats_are_polled_slowly(fake, run):
    r = run()
    await r.poll()
    for _ in range(5):
        await r.tick(2)
    paths = [p.split("?")[0] for m, p in fake.requests if p]
    assert paths.count("/") == 1 and paths.count("/stats.json") <= 2 and 6 <= paths.count("/flights.js") <= 7  # +1: the first answer is a 401 challenge
    await r.tick(70)
    assert [p.split("?")[0] for _, p in fake.requests].count("/") == 2


async def test_position_precedence_secret_over_gps(fake, run):
    gps = await run().poll()
    sec = await run({"location": "0.0,0.0"}).poll()
    a = {x.hex: x for x in A.decode(gps.facts)}["abc000"]
    b = {x.hex: x for x in A.decode(sec.facts)}["abc000"]
    assert a.e < 0 and a.n < 0 and b.e < 0 and b.n > 0
    assert (a.e, a.n) != pytest.approx((b.e, b.n), abs=1)


async def test_no_position_note_when_no_gps_and_no_secret(fake, run):
    fake.page = "<html>FR24 feeding YES</html>"
    snap = await run().poll()
    assert snap.facts["with_position"] == 0 and snap.facts["no_home"] is True and snap.facts["count"] == 5


async def test_aircraft_json_secret_wins_over_receiver_json():
    f = FakeAdsb(lat=5.0, lon=5.0)
    await f.start()
    # the decoder says 5/5; a secret of 5/6 wins and shifts every aircraft about 110 km west
    h1 = Harness(AdsbPlugin(), {"url": f.url}, {})
    h2 = Harness(AdsbPlugin(), {"url": f.url}, {"location": "5.0,6.0"})
    try:
        a1 = {a.hex: a for a in A.decode((await h1.plugin.poll(h1.ctx)).facts)}["a00001"]
        a2 = {a.hex: a for a in A.decode((await h2.plugin.poll(h2.ctx)).facts)}["a00001"]
        assert (a1.e, a1.n) == pytest.approx((20, 30), abs=0.5) and a2.e < -80
        assert sum("receiver.json" in p for _, p in f.requests) == 1  # only the first (no secret) read it
    finally:
        await h1.sessions.close()
        await h2.sessions.close()
        await f.stop()


# ---- health ---------------------------------------------------------------------------------------------------


async def test_health_items(fake, run):
    fake.page = status_page(feeding=False, gps_ok=False, antenna_ok=True)
    fake.temp = 75.0
    its = keys(await run().poll())
    assert its["feeder/fr24"].severity == Severity.WARN and "not feeding" in its["feeder/fr24"].detail
    assert its["receiver/gps"].severity == Severity.WARN and "GPS" in its["receiver/gps"].detail
    assert its["receiver/temp"].severity == Severity.WARN
    its = keys(await run(max_temp=80).poll())
    assert its["receiver/temp"].severity == Severity.OK
    fake.page = status_page(antenna_ok=False)
    assert "antenna" in keys(await run().poll())["receiver/gps"].detail


async def test_message_rate_drop_warns(fake, run):
    fake.stats_f1090 = [2.0, 3.0]
    its = keys(await run(min_message_rate=50).poll())
    assert its["receiver/feed"].severity == Severity.WARN and "message rate" in its["receiver/feed"].detail


async def test_unreachable_and_garbage_fail(fake, run):
    r = run()
    fake.flights = "<html>oops</html>"
    with pytest.raises(ValueError):
        await r.poll()
    await fake.stop()
    with pytest.raises(Exception):
        await run().poll()


async def test_test_button_text(fake, run):
    out = await run().h.plugin.test(run().h.ctx)
    assert out == "FR24 receiver: 5 aircraft (3 with position), feeding YES"
    assert not any(p in out for p in PRIVATE) and "0.2468" not in out
    with pytest.raises(AuthError):
        await run({"password": "x"}).h.plugin.test(run({"password": "x"}).h.ctx)


def test_schema_accepts_new_options():
    validate_options(AdsbPlugin, {"id": "a", "type": "adsb", "url": "http://192.0.2.10", "input": "fr24_receiver",
                                  "username": "u", "password_env": "P", "max_temp": 65})
    validate_options(AdsbPlugin, {"id": "a", "type": "adsb", "url": "http://192.0.2.10/tar1090"})  # old configs
    import jsonschema
    with pytest.raises(jsonschema.ValidationError):
        validate_options(AdsbPlugin, {"id": "a", "type": "adsb", "url": "http://x", "input": "other"})


# ---- privacy --------------------------------------------------------------------------------------------------


async def test_nothing_private_leaves_the_plugin(fake, run, caplog):
    caplog.set_level(logging.DEBUG)
    fake.page = status_page(feeding=False, gps_ok=False)
    fake.temp = 90

    r = run(severity={"emergency": "crit"})
    snaps = [await r.poll(), await r.tick(), await r.tick(70)]
    blob = json.dumps([[i.__dict__ for i in s.items] + [dict(s.facts)] for s in snaps], default=str) + caplog.text
    needles = [*PRIVATE, "0.2468", "-0.1357", "0.1357", "fake-password", "r7Qx2LmZ", str(GPS_LAT)]
    for n in needles:
        assert n not in blob, n
    # an error never names the position or the box's private fields either
    fake.flights = "garbage"
    with pytest.raises(ValueError) as e:
        await r.tick()
    assert not any(n in str(e.value) for n in needles)
    assert fake.violations == []


def test_private_fields_never_parsed():
    page = status_page().replace("</body>", "<p>Radar code ZQ-1234 Internal IP 10.9.8.7</p></body>")
    assert "ZQ-1234" not in json.dumps(parse_status(page), default=str)


# ---- widgets fed by this input --------------------------------------------------------------------------------


async def _view(page=None, **config):
    from tests.plugins.harness import view_of

    f = FakeFr24()
    await f.start()
    if page:
        f.page = page
    r = Run(f, **config)
    try:
        snap = await r.poll()
        for _ in range(3):
            snap = await r.tick()
        return view_of(snap, now=r.t[0])
    finally:
        await r.h.sessions.close()
        await f.stop()


async def test_widget_goldens_fr24_input():
    from tests.plugins.harness import ALL_SIZES, check_golden
    from ttywall.plugins import _adsb_scope as S

    v = await _view()
    for n in ("list", "stats", "radar"):
        S.clear_sticky()
        check_golden(f"adsb_fr24_{n}", AdsbPlugin.widgets[n]({}), v, **({"sizes": ALL_SIZES} if n == "radar" else {}))


async def test_radar_without_a_position_shows_the_note_and_no_target():
    from tests.plugins.harness import check_golden, render
    from ttywall.render.term import LINUX_BLOCKS

    v = await _view(page="<html>FR24 feeding NO</html>")
    w = AdsbPlugin.widgets["radar"]({})
    assert "set a location or use a receiver with GPS" in render(w, v, 120, 40, LINUX_BLOCKS)
    check_golden("adsb_fr24_radar_nopos", w, v)
    assert "set a location or use a receiver" in render(w, v, 40, 8, LINUX_BLOCKS)  # compact list fallback
    assert "0.2468" not in render(w, v, 120, 40, LINUX_BLOCKS)
