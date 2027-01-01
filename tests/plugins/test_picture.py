"""picture plugin against a fake picture server (drawn pictures): presets, limits, the address guard, secrets."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

pytest.importorskip("PIL")

from tests.plugins.fakes.picture import FakePicture, jpeg  # noqa: E402
from tests.plugins.harness import SIZES, Harness, check_golden, view_of  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.plugin_api import AuthError  # noqa: E402
from ttywall.plugins import _picture  # noqa: E402
from ttywall.plugins.base import validate_options  # noqa: E402
from ttywall.plugins import picture as picture_module  # noqa: E402
from ttywall.plugins.picture import SMALL, PicturePlugin  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS  # noqa: E402

NOW = datetime(2026, 12, 22, 21, 30, tzinfo=timezone.utc).timestamp()
GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))
MARKER = "marker-secret-picture-token"


@pytest.fixture
async def fake():
    f = FakePicture()
    await f.start()
    yield f
    await f.stop()


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(fake, clock=None, secrets=None, interval=600.0, **config):
    if config.get("preset") == "custom":
        config.setdefault("credit", "Northfield Harbour Office")
        if not secrets:
            config.setdefault("url", fake.url + "/own")
    else:
        config.setdefault("mirror", fake.url)
    return Harness(PicturePlugin(now=clock or Clock()), config, secrets=secrets, interval=interval)


async def poll(h):
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_and_checks():
    jsonschema.Draft202012Validator.check_schema(PicturePlugin.config_schema)
    validate_options(PicturePlugin, {"id": "p", "type": "picture"})
    validate_options(PicturePlugin, {"id": "p", "type": "picture", "preset": "goes_west", "stale": "warn"})
    for bad in ({"preset": "live"}, {"preset": "custom"}, {"url": "https://example.com/a.jpg"},
                {"preset": "custom", "credit": "x", "url": "https://u:p@example.com/a.jpg"},
                {"preset": "custom", "credit": "x", "url": "https://example.com/a.jpg?token=abc"},
                {"preset": "custom", "credit": "x", "url": "file:///etc/passwd"}, {"max_bytes": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(PicturePlugin, {"id": "p", "type": "picture", **bad})
    assert PicturePlugin.check_config({}, interval=60.0) == (["interval"], "at-least-10-minutes")
    assert PicturePlugin.check_config({}, interval=600.0) is None


async def test_epic_is_the_default_and_takes_the_set_in_turn(fake):
    clock = Clock()
    h = make(fake, clock)
    seen = []
    try:
        for _ in range(5):
            snap = await h.plugin.poll(h.ctx)
            seen.append(snap.facts["taken"])
            photos = h.plugin.photos(h.ctx)
            assert len(photos) == 5 and photos[0].taken == snap.facts["taken"]
            clock.t += 600
        f = snap.facts
        assert f["preset"] == "epic" and f["credit"] == "NASA EPIC / DSCOVR" and f["credit_required"] is True
        assert f["view_lat"] == -23.5 and f["frames"] == 5 and f["old_after"] == 96 * 3600
        assert len(set(seen)) == 5
        assert fake.asked == [("GET", "/api/natural")]              # the list once an hour, no picture without a display
        first = h.plugin.photos(h.ctx)[0].id
        assert await h.plugin.picture(h.ctx, first) == fake.body
        await h.plugin.picture(h.ctx, first + SMALL)
        assert [p for _m, p in fake.asked[1:]] == [f"/archive/natural/2026/12/20/jpg/{first}.jpg",
                                                    f"/archive/natural/2026/12/20/thumbs/{first}.jpg"]
        with pytest.raises(ValueError):
            await h.plugin.picture(h.ctx, "../../etc/passwd")
        assert fake.violations == []
    finally:
        await h.sessions.close()


async def test_epic_keeps_the_last_list_while_nasa_does_not_answer(fake):
    clock = Clock()
    h = make(fake, clock)
    lists = lambda: [p for _m, p in fake.asked].count("/api/natural")  # noqa: E731
    try:
        await h.plugin.poll(h.ctx)
        for bad in ({"status": 503}, {"status": 200, "list": "not json"}):
            vars(fake).update(bad)
            clock.t += 3600
            before = lists()
            snap = await h.plugin.poll(h.ctx)
            assert snap.facts["frames"] == 5 and lists() == before + 1
            clock.t += 300
            await h.plugin.poll(h.ctx)
            assert lists() == before + 1                             # not asked again at once
        clock.t += 86400
        with pytest.raises(ValueError):                              # a day without an answer is a failure
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_epic_waits_longer_than_other_pictures(fake, monkeypatch):
    monkeypatch.setattr(picture_module, "WAIT", 0.05)
    monkeypatch.setattr(picture_module, "EPIC_LIST_WAIT", 5.0)
    monkeypatch.setattr(picture_module, "EPIC_PICTURE_WAIT", 5.0)
    fake.slow = 0.3
    h = make(fake, timeout=0.1)                                      # the session's own limit does not count for EPIC
    try:
        await h.plugin.poll(h.ctx)
        assert await h.plugin.picture(h.ctx, h.plugin.photos(h.ctx)[0].id) == fake.body
    finally:
        await h.sessions.close()
    with pytest.raises(TimeoutError, match="no answer"):
        await poll(make(fake, preset="goes_east"))
    monkeypatch.setattr(picture_module, "EPIC_LIST_WAIT", 0.1)
    with pytest.raises(TimeoutError, match="EPIC: no answer within 0.1 s"):
        await poll(make(fake))


async def test_epic_files_are_fetched_once_and_leave_with_the_set(fake):
    clock = Clock()
    h = make(fake, clock)
    try:
        await h.plugin.poll(h.ctx)
        first = h.plugin.photos(h.ctx)[0].id
        for _ in range(2):
            assert await h.plugin.picture(h.ctx, first) == fake.body
            await h.plugin.picture(h.ctx, first + SMALL)
        assert len([p for _m, p in fake.asked if "/archive/" in p]) == 2
        fake.list = [e for e in fake.list if e["image"] != first]
        clock.t += 3600
        await h.plugin.poll(h.ctx)
        assert h.plugin._files == {}
        with pytest.raises(ValueError):
            await h.plugin.picture(h.ctx, first)
    finally:
        await h.sessions.close()


async def test_the_test_button_says_that_nasa_is_slow(fake, monkeypatch):
    monkeypatch.setattr(picture_module, "TEST_WAIT", 0.05)
    fake.slow = 0.5
    h = make(fake)
    try:
        with pytest.raises(ConnectionError, match="NASA did not answer"):
            await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_goes_asks_the_head_and_changes_id_with_the_stamp(fake):
    h = make(fake, preset="goes_east")
    try:
        snap = await h.plugin.poll(h.ctx)
        one = h.plugin.photos(h.ctx)
        await h.plugin.poll(h.ctx)
        assert h.plugin.photos(h.ctx) is one                        # the same object while nothing changed
        fake.modified = "Tue, 22 Dec 2026 21:30:00 GMT"
        await h.plugin.poll(h.ctx)
        two = h.plugin.photos(h.ctx)
        assert two[0].id != one[0].id and two[0].taken - one[0].taken == 600
        assert {m for m, _p in fake.asked} == {"HEAD"}
        assert fake.asked[0][1] == "/GOES19/ABI/FD/GEOCOLOR/1808x1808.jpg"
        f = snap.facts
        assert f["view_lon"] == -75.2 and f["satellite"] == "GOES-19" and f["old_after"] == 3600
        assert f["credit"] == "NOAA / NESDIS / STAR" and snap.items == ()
    finally:
        await h.sessions.close()


async def test_a_server_without_head_or_stamp(fake):
    for status in (403, 405):                                       # no HEAD, or an address signed for GET only
        fake.head_status = status
        fake.asked.clear()
        snap = await poll(make(fake, preset="custom"))
        assert [m for m, _p in fake.asked] == ["HEAD", "GET"]
        assert snap.facts["taken"] and snap.facts["stamp"] == "published"
    fake.modified = ""
    h = make(fake, preset="custom")
    snap = await poll(h)
    assert "taken" not in snap.facts and "view_lon" not in snap.facts and h.plugin.photos(h.ctx)[0].taken == 0


async def test_old_picture_is_a_problem_only_when_asked_and_clears(fake):
    clock = Clock(NOW + 7200)
    assert (await poll(make(fake, clock, preset="goes_east"))).items == ()
    h = make(fake, clock, preset="goes_east", stale="warn")
    try:
        item = (await h.plugin.poll(h.ctx)).items[0]
        assert item.severity.label == "warn" and item.key == "picture/old"
        fake.modified = "Tue, 22 Dec 2026 23:25:00 GMT"
        assert (await h.plugin.poll(h.ctx)).items == ()             # the problem clears
    finally:
        await h.sessions.close()


async def test_errors(fake):
    fake.status = 401
    with pytest.raises(AuthError):
        await poll(make(fake))
    fake.status = 500
    with pytest.raises(ConnectionError):
        await poll(make(fake))
    fake.status = 200
    for bad in ("not json", [], [{"image": "../x", "date": "2026-12-20 00:00:00"}]):
        fake.list = bad
        with pytest.raises(ValueError):                             # malformed
            await poll(make(fake))
    unreachable = Harness(PicturePlugin(), {"mirror": "http://127.0.0.1:1"})
    with pytest.raises(ConnectionError):
        await poll(unreachable)


async def test_limits_before_decoding(fake):
    h = make(fake, preset="goes_east", max_bytes=10_000)
    await h.plugin.poll(h.ctx)
    pid = h.plugin.photos(h.ctx)[0].id
    fake.body = b"\xff" * 20_000
    with pytest.raises(ConnectionError, match="max_bytes"):
        await h.plugin.picture(h.ctx, pid)
    for body, word in ((b"<html></html>", "not a JPEG"), (jpeg(fmt="GIF"), "not a JPEG")):
        fake.body = body
        with pytest.raises(ConnectionError, match=word):
            await h.plugin.picture(h.ctx, pid)
    await h.sessions.close()
    h = make(fake, preset="goes_east", max_pixels=10_000)
    await h.plugin.poll(h.ctx)
    fake.body = jpeg(200, 200)
    with pytest.raises(ConnectionError, match="max_pixels"):
        await h.plugin.picture(h.ctx, h.plugin.photos(h.ctx)[0].id)
    await h.sessions.close()


async def test_redirects_are_followed_a_few_times(fake):
    fake.redirect = "/moved"
    h = make(fake, preset="custom")
    await poll(h)
    assert [p for _m, p in fake.asked] == ["/own", "/moved"]
    with pytest.raises(ConnectionError, match="too many redirects"):
        await poll(make(fake, preset="custom", url=fake.url + "/loop"))
    fake.redirect = "file:///etc/passwd"
    with pytest.raises(ConnectionError):
        await poll(make(fake, preset="custom"))


async def test_private_addresses(fake, monkeypatch):
    assert all(map(_picture.is_local_name, ("192.168.1.5", "127.0.0.1", "localhost", "nas.lan", "cam.local", "fd00::1")))
    assert not any(map(_picture.is_local_name, ("example.com", "evil.example.net")))

    async def inside(*a, **kw):
        return [(2, 1, 6, "", ("10.0.0.5", 0))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", inside)
    with pytest.raises(ConnectionError, match="private network"):
        await _picture._check_host("pictures.example.com", False)
    await _picture._check_host("nas.lan", True)
    monkeypatch.undo()
    # a public address that redirects into the private network: refused before the request is sent
    async def public_only(host, local_ok):
        if host == "127.0.0.1":
            raise ConnectionError("private network")

    monkeypatch.setattr(_picture, "_check_host", public_only)
    with pytest.raises(ConnectionError, match="private network"):
        await poll(make(fake, preset="custom"))
    assert fake.asked == []


async def test_a_password_in_the_secret_address_is_refused_with_the_way_out(fake):
    url = fake.url.replace("http://", f"http://user:{MARKER}@") + "/own"
    with pytest.raises(ConnectionError, match="secret headers") as e:
        await poll(make(fake, preset="custom", secrets={"private_url": url}))
    assert MARKER not in str(e.value) and fake.asked == []


async def test_secrets_stay_secret(fake, caplog):
    """A URL with a token and extra headers: sent to the server, in no fact, item, message or log line; headers do not
    follow a redirect to another host."""
    caplog.set_level(logging.DEBUG)
    url = f"{fake.url}/own?token={MARKER}"
    secrets = {"private_url": url, "headers": f"X-Token: {MARKER}\n"}
    h = make(fake, preset="custom", secrets=secrets)
    snap = await h.plugin.poll(h.ctx)
    await h.plugin.picture(h.ctx, h.plugin.photos(h.ctx)[0].id)
    assert all(x.get("X-Token") == MARKER for x in fake.headers)
    def ours() -> str:      # the fake server's own access log holds the request, of course
        return "".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")

    assert MARKER not in repr(snap) + repr(h.plugin.photos(h.ctx)) + ours()
    fake.status = 500
    with pytest.raises(ConnectionError) as e:
        await h.plugin.poll(h.ctx)
    assert MARKER not in str(e.value) + ours()
    await h.sessions.close()
    fake.status = 200
    other = FakePicture()
    await other.start()
    try:
        fake.redirect = other.url + "/elsewhere"
        await poll(make(fake, preset="custom", secrets={"private_url": fake.url + "/own", "headers": secrets["headers"]}))
        assert other.headers and "X-Token" not in other.headers[0]
    finally:
        await other.stop()
    with pytest.raises(ValueError) as bad:
        await poll(make(fake, preset="custom", secrets={"private_url": url, "headers": f"Host: {MARKER}"}))
    assert MARKER not in str(bad.value)


async def test_test_button(fake):
    h = make(fake)
    text = await h.plugin.test(h.ctx)
    await h.sessions.close()
    assert text.startswith("connected; 64x64 JPEG") and ", taken " in text
    h = make(fake, preset="goes_east")
    text = await h.plugin.test(h.ctx)
    await h.sessions.close()
    assert ", published " in text                                   # the file's stamp, not the time of the scan


async def test_camera_of_the_source(fake):
    h = make(fake, preset="goes_east")
    await h.plugin.poll(h.ctx)
    it = h.plugin.frames(h.ctx, "picture", interval=5)
    assert await it.__anext__() == fake.body
    await it.aclose()
    with pytest.raises(ValueError):
        await h.plugin.frames(h.ctx, "other", interval=5).__anext__()
    await h.sessions.close()


@pytest.mark.parametrize("name", ["info", "picture"])
async def test_golden(fake, name):
    snap = await poll(make(fake, preset="goes_east"))
    check_golden(f"picture_{name}", PicturePlugin.widgets[name](), view_of(snap, now=NOW), GOLDEN_SIZES)


async def test_info_says_old_and_not_updated(fake):
    from tests.plugins.harness import render

    snap = await poll(make(fake, preset="goes_east"))
    text = render(PicturePlugin.widgets["info"](), view_of(snap, now=NOW + 7200, state=SourceState.FAILED), 60, 10,
                  LINUX_BLOCKS)
    assert "OLD" in text and "not updated" in text and "NOAA / NESDIS / STAR" in text
