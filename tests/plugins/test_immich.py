"""The ``immich`` source against a fake server answering as v3.4 and v4.0 (#905 step 2)."""

from __future__ import annotations

import logging

import pytest

from tests.plugins.fakes import immich as fake
from tests.plugins.fakes.base import self_signed
from tests.plugins.harness import LINUX, Harness, check_golden, render, view_of
from ttywall.core.photos import PhotoHub, decode
from ttywall.core.scheduler import PhotoSource
from ttywall.plugin_api import AuthError, Severity, Snapshot
from ttywall.plugins.base import validate_options
from ttywall.plugins.immich import ImmichError, ImmichPlugin, LibraryWidget, _check_request, parse_asset

A1, A2 = fake.uid(1, 2), fake.uid(2, 2)


class Clock:
    t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture(params=["3.4", "4.0"])
async def server(request):
    srv = fake.FakeImmich(request.param)
    srv.add_album(1, [fake.asset(n) for n in range(5)])
    srv.add_album(2, [fake.asset(n) for n in (4, 10)])
    await srv.start()
    yield srv
    assert srv.violations == []
    await srv.stop()


@pytest.fixture
async def make(server):
    made: list[Harness] = []

    def build(key: str = fake.KEY, clock: Clock | None = None, **config):
        config.setdefault("url", server.url)
        config.setdefault("albums", [A1, A2])
        plugin = ImmichPlugin(clock=clock or Clock())
        h = Harness(plugin, config, {"api_key": key}, interval=300.0)
        made.append(h)
        return plugin, h

    yield build
    for h in made:
        await h.stop()


def everything(snap, photos=()) -> str:
    return repr((snap.items, dict(snap.facts), photos))


async def test_lists_the_albums_and_leaks_nothing_private(server, make, caplog):
    caplog.set_level(logging.DEBUG)
    plugin, h = make()
    assert plugin.photos(h.ctx) is None
    snap = await plugin.poll(h.ctx)
    photos = plugin.photos(h.ctx)
    assert sorted(p.id for p in photos) == sorted(fake.uid(n, 1) for n in (0, 1, 2, 3, 4, 10))
    assert snap.items == ()                      # nothing is a problem
    assert snap.facts["albums"] == 2 and snap.facts["photos"] == 6 and snap.facts["new"] == 0
    assert snap.facts["server_version"] == ".".join(map(str, server.version)) and snap.facts["last_change"] > 0
    assert set(snap.facts) == {"albums", "photos", "new", "last_change", "server_version"}
    assert all(p.taken > 0 and p.added > 0 and p.width == 1440 and not p.place and not p.people for p in photos)
    text = everything(snap, photos) + caplog.text
    for secret in (fake.FILE_NAME, "SECRET-PATH", str(fake.LATITUDE), "SECRET-CITY", fake.ALBUM_NAME,
                   "SECRET-DESCRIPTION", "example.com", fake.KEY):
        assert secret not in text
    body = server.searches[0]
    assert body["filter"] == {"albumIds": {"any": [A1, A2]}, "type": {"eq": "IMAGE"},
                              "visibility": {"eq": "timeline"}, "isOffline": {"eq": False}}
    assert body["orderBy"] == {"field": "fileCreatedAt", "direction": "desc"} and "withExif" not in body


@pytest.mark.parametrize("flags", [{"type": "VIDEO"}, {"type": "OTHER"}, {"visibility": "archive"},
                                   {"visibility": "hidden"}, {"visibility": "locked"}, {"visibility": None},
                                   {"isArchived": True}, {"isTrashed": True}, {"isOffline": True},
                                   {"id": "../albums"}])
async def test_what_must_not_be_shown(server, make, flags):
    server.change(A1, [fake.asset(0), fake.asset(1, **flags)])
    plugin, h = make(albums=[A1])
    await plugin.poll(h.ctx)
    assert [p.id for p in plugin.photos(h.ctx)] == [fake.uid(0, 1)]
    assert parse_asset(fake.asset(1, **flags)) is None


async def test_cursor_paging_maximum_and_favourites(server, make):
    server.page_limit = 3
    server.change(A1, [fake.asset(n, isFavorite=n % 2 == 0) for n in range(10)])
    plugin, h = make(albums=[A1])
    await plugin.poll(h.ctx)
    assert len(plugin.photos(h.ctx)) == 10 and [b.get("cursor") for b in server.searches] == [None, "3", "6", "9"]

    server.searches.clear()
    plugin, h = make(albums=[A1], max_photos=4)
    await plugin.poll(h.ctx)
    assert len(plugin.photos(h.ctx)) == 4 and len(server.searches) == 2

    server.searches.clear()
    plugin, h = make(albums=[A1], favourites_only=True)
    await plugin.poll(h.ctx)
    assert len(plugin.photos(h.ctx)) == 5 and server.searches[0]["filter"]["isFavorite"] == {"eq": True}


async def test_listed_again_on_a_change_and_after_an_hour(server, make):
    clock = Clock()
    plugin, h = make(albums=[A1], clock=clock)
    await plugin.poll(h.ctx)
    first = plugin.photos(h.ctx)
    clock.t += 300
    await plugin.poll(h.ctx)
    assert len(server.searches) == 1 and plugin.photos(h.ctx) is first

    server.change(A1, [fake.asset(n) for n in (1, 2, 3, 4, 7)])       # one removed, one new: same count
    snap = await plugin.poll(h.ctx)
    assert len(server.searches) == 2 and snap.facts["new"] == 1
    assert fake.uid(7, 1) in {p.id for p in plugin.photos(h.ctx)}
    assert fake.uid(0, 1) not in {p.id for p in plugin.photos(h.ctx)}

    same = plugin.photos(h.ctx)
    clock.t += 3600
    snap = await plugin.poll(h.ctx)
    assert len(server.searches) == 3 and plugin.photos(h.ctx) is same and snap.facts["new"] == 0


async def test_missing_albums(server, make):
    plugin, h = make(albums=[A1, fake.uid(77, 2)])
    snap = await plugin.poll(h.ctx)
    assert snap.facts["albums"] == 1 and [i.severity for i in snap.items] == [Severity.INFO]
    assert server.searches[0]["filter"]["albumIds"] == {"any": [A1]}

    server.albums.clear()
    with pytest.raises(ImmichError, match="none of the chosen albums"):
        await plugin.poll(h.ctx)
    assert plugin.photos(h.ctx) == ()                  # no longer shared: nothing stays on the wall


async def test_album_ids_in_capitals_are_the_same_album(server, make):
    aid = server.add_album(0xABC, [fake.asset(1)])
    plugin, h = make(albums=[aid.upper(), aid])
    snap = await plugin.poll(h.ctx)
    assert snap.facts["albums"] == 1 and snap.items == () and len(plugin.photos(h.ctx)) == 1
    assert "1 of 1 chosen albums readable" in await plugin.test(h.ctx)


async def test_no_album_chosen_never_searches(server, make):
    plugin, h = make(albums=[])
    with pytest.raises(ImmichError, match="no album chosen"):
        await plugin.poll(h.ctx)
    assert server.searches == [] and plugin.photos(h.ctx) is None


@pytest.mark.parametrize("version", ["2.7.5", "3.1.0"])
async def test_too_old(server, make, version):
    server.version = tuple(map(int, version.split(".")))
    plugin, h = make()
    with pytest.raises(ImmichError, match=f"{version} is too old: ttywall needs 3.2 or newer"):
        await plugin.poll(h.ctx)
    assert [p for _m, p in server.requests] == ["/api/server/version"]     # the key was not even sent


async def test_refused_key_and_missing_permissions(server, make):
    plugin, h = make(key="SYNTHETIC-WRONG-KEY")
    with pytest.raises(AuthError, match="refused"):
        await plugin.poll(h.ctx)
    for gone in fake.READ_KEY:
        server.permissions = [p for p in fake.READ_KEY if p != gone]
        plugin, h = make()
        with pytest.raises(AuthError, match=gone.replace(".", r"\.")):
            await plugin.poll(h.ctx)
        with pytest.raises(AuthError, match=gone.replace(".", r"\.")):
            await plugin.test(h.ctx)


async def test_test_line_and_warnings(server, make):
    plugin, h = make()
    line = await plugin.test(h.ctx)
    assert "2 of 2 chosen albums readable, 7 items" in line and "WARNING" not in line
    assert fake.ALBUM_NAME not in line
    server.permissions = fake.READ_KEY + ["asset.delete", "album.update", "server.about", "asset.download"]
    line = await plugin.test(h.ctx)
    assert "WARNING: the key can change things (album.update, asset.delete)" in line
    server.permissions = ["all"]
    assert "'all' permissions" in await plugin.test(h.ctx)
    plugin, h = make(albums=[])
    server.permissions = list(fake.READ_KEY)
    assert "2 albums readable, none chosen yet" in await plugin.test(h.ctx)


async def test_choices(server, make):
    plugin, h = make(albums=[])
    got = await plugin.choices(h.ctx, "albums")
    assert [c["value"] for c in got] == [A1, A2] and got[0]["label"] == fake.ALBUM_NAME and got[0]["detail"] == "5 items"
    with pytest.raises(NotImplementedError):
        await plugin.choices(h.ctx, "people")


async def test_picture(server, make):
    plugin, h = make()
    data = await plugin.picture(h.ctx, fake.uid(3, 1))
    assert decode(data).size == (640, 480)
    with pytest.raises(ImmichError):
        await plugin.picture(h.ctx, "../../albums")
    with pytest.raises(ImmichError, match="not found"):
        await plugin.picture(h.ctx, fake.uid(99, 1))
    server.pictures[fake.uid(3, 1)] = (b"x" * (16 * 1024 * 1024 + 1), "image/jpeg")
    with pytest.raises(ImmichError, match="too large"):
        await plugin.picture(h.ctx, fake.uid(3, 1))
    server.pictures[fake.uid(3, 1)] = (b"jxl", "image/jxl")
    with pytest.raises(ImmichError, match="not a JPEG"):
        await plugin.picture(h.ctx, fake.uid(3, 1))
    snap = await plugin.poll(h.ctx)
    assert "JPEG or WebP" in snap.items[0].detail and snap.items[0].severity is Severity.INFO
    server.permissions = ["album.read", "asset.read"]
    with pytest.raises(AuthError, match="asset.view"):
        await plugin.picture(h.ctx, fake.uid(3, 1))


async def test_server_errors_and_nonsense(server, make):
    plugin, h = make()
    await plugin.poll(h.ctx)
    kept = plugin.photos(h.ctx)
    server.status["/api/server/version"] = 503
    with pytest.raises(ConnectionError, match="503") as e:
        await plugin.poll(h.ctx)
    assert "SECRET-ERROR-BODY" not in str(e.value) and plugin.photos(h.ctx) is kept
    server.status["/api/server/version"] = 302
    with pytest.raises(ImmichError, match="302"):
        await plugin.poll(h.ctx)
    server.status.clear()
    for raw in ("<html>", "[]", "{}", '{"major": "4"}'):
        server.raw = raw
        with pytest.raises(ImmichError, match="unexpected answer"):
            await plugin.poll(h.ctx)


async def test_the_photo_hub_shows_new_photos_and_drops_removed_ones(server, make):
    """End to end with the hub of the photo page: list, picture, a new photo next, a removed one gone."""
    clock = Clock()
    plugin, h = make(albums=[A1], clock=clock)
    await plugin.poll(h.ctx)
    hub = PhotoHub(lambda sid: PhotoSource(plugin, h.ctx, "cfg"), clock=clock, autorun=False)
    key = ("t1", "newest", 30.0)
    state = hub.want(*key)
    await hub.tick(key)
    assert state.count == 5 and state.frame is not None and not state.frame.new
    server.change(A1, [fake.asset(n) for n in range(6)])
    await plugin.poll(h.ctx)
    for _ in range(2):          # the picture already prepared, then the new one
        clock.t += 30
        hub.want(*key)
        await hub.tick(key)
        if state.frame.new:
            break
    assert state.count == 6 and state.frame.photo.id == fake.uid(5, 1) and state.frame.new
    server.change(A1, [fake.asset(n) for n in range(5)])
    await plugin.poll(h.ctx)
    hub.want(*key)
    await hub.tick(key)
    assert state.count == 5 and state.frame.photo.id != fake.uid(5, 1)
    await hub.close()


@pytest.mark.parametrize("method,path,params,body", [
    ("DELETE", f"/assets/{fake.uid(1, 1)}", None, None),
    ("GET", f"/assets/{fake.uid(1, 1)}/original", None, None),
    ("GET", f"/assets/{fake.uid(1, 1)}/thumbnail", None, None),
    ("GET", f"/assets/{fake.uid(1, 1)}/thumbnail", {"size": "fullsize", "edited": "true"}, None),
    ("GET", f"/assets/{fake.uid(1, 1)}/thumbnail", {"size": "preview"}, None),       # would show the unedited photo
    ("PATCH", f"/albums/{A1}", None, {}),
    ("PUT", f"/albums/{A1}/assets", None, {}),
    ("POST", "/albums", None, {}),
    ("POST", "/search/random", None, {}),
    ("GET", "/albums/../api-keys", None, None),
    ("GET", "/albums", {"isShared": "true"}, None),
    ("GET", "/albums", None, {}),
    ("POST", "/search/metadata", None, {"filter": {"visibility": {"eq": "timeline"}}}),
    ("POST", "/search/metadata", None, {"filter": {"albumIds": {"any": []}, "visibility": {"eq": "timeline"}}}),
    ("POST", "/search/metadata", None, {"filter": {"albumIds": {"any": [A1]}}}),
    ("POST", "/search/metadata", None, {"filter": {"albumIds": {"any": [A1]}, "visibility": {"ne": "locked"}}}),
])
async def test_nothing_else_can_be_sent(server, make, method, path, params, body):
    plugin, h = make()
    with pytest.raises(RuntimeError):
        _check_request(method, path, params, body)
    with pytest.raises(RuntimeError):
        await plugin._request(h.ctx, method, path, params=params, body=body)
    assert server.requests == []


async def test_url_ending_in_api_and_tls(tmp_path):
    srv = fake.FakeImmich()
    srv.add_album(1, [fake.asset(1)])
    context, cert = self_signed(tmp_path)
    await srv.start(ssl_context=context)
    try:
        for config in ({"url": srv.url + "/api/", "ca_file": str(cert)}, {"url": srv.url}):
            h = Harness(ImmichPlugin(), {"albums": [A1], **config}, {"api_key": fake.KEY})
            try:
                if "ca_file" in config:
                    await h.plugin.poll(h.ctx)
                    assert len(h.plugin.photos(h.ctx)) == 1
                else:
                    with pytest.raises(Exception, match="(?i)certificate"):
                        await h.plugin.poll(h.ctx)
            finally:
                await h.stop()
        assert srv.violations == []
    finally:
        await srv.stop()


@pytest.mark.parametrize("extra,path", [
    ({"interval": "30s"}, "interval"), ({"url": "https://u:p@photos.example.com"}, "url"),
    ({"url": "ftp://photos.example.com"}, "url"), ({"albums": ["Wall"]}, "albums"),
])
def test_refused_options(extra, path):
    import jsonschema

    raw = {"id": "i1", "type": "immich", "url": "https://photos.example.com", **extra}
    with pytest.raises(jsonschema.ValidationError) as e:
        validate_options(ImmichPlugin, raw)
    assert str(e.value.absolute_path[0]) == path


def test_accepted_options():
    for extra in ({}, {"interval": "1m", "albums": [A1], "max_photos": 10, "favourites_only": True}):
        validate_options(ImmichPlugin, {"id": "i1", "type": "immich", "url": "https://photos.example.com", **extra})


def test_library_golden():
    snap = Snapshot(facts={"photos": 348, "albums": 2, "new": 3, "server_version": "4.0.1"})
    check_golden("immich_library", LibraryWidget(), view_of(snap))


async def test_favourites_need_no_album_and_leave_partners_out(server, make):
    server.permissions = ["asset.read", "asset.view"]
    server.library = [fake.asset(20, isFavorite=True), fake.asset(21, isFavorite=True, visibility="archive"),
                      fake.asset(22), fake.asset(23, isFavorite=False)]
    server.partners = {fake.uid(23, 1)}                 # the search finds it; the answer says: not a favourite
    plugin, h = make(show="favourites", albums=[])
    snap = await plugin.poll(h.ctx)
    assert [p.id for p in plugin.photos(h.ctx)] == [fake.uid(20, 1)]
    assert snap.facts["photos"] == 1 and "albums" not in snap.facts and snap.items == ()
    assert server.searches[0]["filter"] == {"type": {"eq": "IMAGE"}, "visibility": {"eq": "timeline"},
                                            "isOffline": {"eq": False}, "isFavorite": {"eq": True}}
    assert "1 favourite photos" in await plugin.test(h.ctx)
    server.library.append(fake.asset(24, isFavorite=True))       # no album to watch: asked at every check
    assert (await plugin.poll(h.ctx)).facts["new"] == 1 and plugin.marks_new
    assert (await plugin.picture(h.ctx, fake.uid(20, 1)))[:2] == b"\xff\xd8"


def memory(*assets, kind="on_this_day"):
    return {"id": fake.uid(1, 8), "type": kind, "data": {"year": 2020, "personName": "SECRET-PERSON"},
            "assets": list(assets)}


async def test_memories_of_today_in_the_chosen_time_zone(server, make):
    server.permissions = ["memory.read", "asset.view"]
    server.memories = {
        "2027-01-01": [memory(fake.asset(30), fake.asset(31, isTrashed=True)),
                       memory(fake.asset(32), kind="birthday")],
        "2027-01-02": [memory(fake.asset(33), fake.asset(34, isFavorite=True))]}
    now = [1_798_858_800.0]                                  # 2027-01-02 03:00 UTC, still the 1st in New York
    plugin, h = make(show="memories", albums=[], timezone="America/New_York")
    plugin._wall = lambda: now[0]
    snap = await plugin.poll(h.ctx)
    assert server.memory_queries[-1] == {"for": "2027-01-01", "type": "on_this_day"}
    assert [p.id for p in plugin.photos(h.ctx)] == [fake.uid(30, 1)]
    assert not plugin.marks_new and snap.facts["new"] == 0
    assert "SECRET-PERSON" not in everything(snap, plugin.photos(h.ctx))
    now[0] += 86400.0
    assert (await plugin.poll(h.ctx)).facts["new"] == 0      # another day's photos are not "new"
    assert [p.id for p in plugin.photos(h.ctx)] == [fake.uid(33, 1), fake.uid(34, 1)]
    assert server.searches == []                             # memories never search
    only, h2 = make(show="memories", albums=[], timezone="America/New_York", favourites_only=True)
    only._wall = lambda: now[0]
    await only.poll(h2.ctx)
    assert [p.id for p in only.photos(h2.ctx)] == [fake.uid(34, 1)]
    now[0] += 86400.0
    assert "no memories today" in await only.test(h2.ctx)
    assert (await only.poll(h2.ctx)).facts["photos"] == 0    # a day without memories is not a failure


@pytest.mark.parametrize("show,have,missing", [
    ("memories", ["asset.view", "album.read", "asset.read"], "memory.read"),
    ("memories", ["memory.read"], "asset.view"),
    ("favourites", ["asset.view"], "asset.read")])
async def test_a_missing_permission_is_named(server, make, show, have, missing):
    server.permissions = have
    plugin, h = make(show=show, albums=[])
    for call in (plugin.poll, plugin.test):
        with pytest.raises(AuthError, match=f"lacks the permission {missing}, needed to show {show}"):
            await call(h.ctx)


@pytest.mark.parametrize("method,path,params,body", [
    ("GET", "/memories", None, None),
    ("GET", "/memories", {"for": "2027-01-01"}, None),
    ("GET", "/memories", {"for": "2027-01-01", "type": "birthday"}, None),
    ("POST", "/memories", {"for": "2027-01-01", "type": "on_this_day"}, None),
    ("POST", "/search/metadata", None, {"filter": {"visibility": {"eq": "timeline"}}}),
    ("POST", "/search/metadata", None, {"filter": {"visibility": {"eq": "timeline"}, "isFavorite": {"eq": False}}}),
    ("POST", "/search/metadata", None, {"filter": {"visibility": {"eq": "timeline"}, "isFavorite": {"eq": True},
                                                   "or": [{}]}})])
def test_favourites_and_memories_keep_the_allow_list_closed(method, path, params, body):
    with pytest.raises(RuntimeError):
        _check_request(method, path, params, body)


def test_the_library_box_has_no_album_row_without_albums():
    snap = Snapshot(facts={"photos": 12, "new": 0, "server_version": "4.0.1"})
    text = render(LibraryWidget(), view_of(snap), 40, 8, LINUX)
    assert "Photos" in text and "Albums" not in text


def test_photo_box_goldens():
    """The text version: no hub, no picture, no name. With a hub: tests/plugins/test_photo_boxes.py."""
    for name in ("photo", "strip"):
        check_golden(f"immich_{name}", ImmichPlugin.widgets[name]({}), view_of(Snapshot()))
