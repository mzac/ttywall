"""rooms plugin (#811) against fake ICS feeds and a fake frab schedule (synthetic rooms and events only)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.rooms import SCHEDULE, TOKEN, FakeRooms, ics
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.render.gfx import rooms_data
from ttywall.core.state import SourceState
from ttywall.core import boards as B
from ttywall.core import makerspaceopts
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._frab import NotSchedule
from ttywall.plugins._frab import parse as parse_schedule
from ttywall.plugins.base import validate_options
from ttywall.plugins.rooms import NowNextWidget, RoomsPlugin, RoomsWidget, board_def
from ttywall.render import resourcemodel as R
from ttywall.render import roomsmodel as M
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

NOW = datetime(2026, 11, 12, 14, 20, tzinfo=timezone.utc).timestamp()


def at(day: str, hm: str) -> float:
    return datetime.fromisoformat(f"{day}T{hm}+00:00").timestamp()


@pytest.fixture
async def fake():
    f = FakeRooms()
    await f.start()
    f.feeds["hall"] = ics(("yoga", "20261112T140000Z", "20261112T150000Z", "Yoga for beginners"),
                          ("choir", "20261112T190000Z", "20261112T203000Z", "Community choir"),
                          ("lift", "20261112", "20261113", "Lift out of order"))
    f.feeds["studio"] = ics(("art", "20261112T153000Z", "20261112T173000Z", "Life drawing"),
                            ("private", "20261113T100000Z", "20261113T110000Z", "Private tutoring"))
    yield f
    await f.stop()


def harness(fake, *names, plugin=None, secrets=None, **config):
    rooms = [n if isinstance(n, dict) else {"name": n} for n in names]
    if secrets is None:
        secrets = {f"url{i}": fake.url_of(r["name"].lower()) for i, r in enumerate(rooms, 1)
                   if r["name"].lower() in fake.feeds}
    return Harness(plugin or RoomsPlugin(now=lambda: NOW), {"rooms": rooms, **config} if rooms else config,
                   secrets=secrets)


async def poll(fake, *names, **kw):
    h = harness(fake, *names, **kw)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def board(snap, **kw):
    return M.board(view_of(snap, NOW, **kw))


def test_schema_secrets_and_check_config():
    jsonschema.Draft202012Validator.check_schema(RoomsPlugin.config_schema)
    validate_options(RoomsPlugin, {"id": "r", "type": "rooms", "rooms": [{"name": "Hall", "busy_only": True}],
                                   "soon_minutes": 15, "interval": "5m"})
    for bad in ({"rooms": [{}]}, {"rooms": [{"name": "Hall"}] * 25}, {"allday": "no"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(RoomsPlugin, {"id": "r", "type": "rooms", **bad})
    assert len(RoomsPlugin.secrets) == 24 and list(RoomsPlugin.secrets)[0] == "url1"
    with pytest.raises(ValueError):
        RoomsPlugin.check_config({}, interval=10)
    with pytest.raises(ValueError):
        RoomsPlugin.check_config({"rooms": [{"name": "Hall"}, {"name": "hall "}]})


async def test_feeds_one_row_per_room(fake):
    snap = await poll(fake, "Hall", "Studio")
    b = board(snap)
    assert [(r.name, r.state) for r in b.rows] == [("Hall", "busy"), ("Studio", "free")]
    hall, studio = b.rows
    assert hall.now.title == "Yoga for beginners" and hall.until == at("2026-11-12", "15:00")
    assert hall.next.title == "Community choir"
    assert studio.until == at("2026-11-12", "15:30") and studio.next.title == "Life drawing"
    assert b.notices == (("Hall", "Lift out of order"),)       # all day: a note, the state is from the timed events
    assert all(i.severity is Severity.OK for i in snap.items)
    assert fake.violations == []


async def test_all_day_as_booking(fake):
    fake.feeds["hall"] = ics(("hire", "20261112", "20261113", "Hired for a party"))
    b = board(await poll(fake, "Hall", allday="booking"))
    assert b.rows[0].state == "busy" and b.rows[0].now.detail == "all day" and not b.notices


@pytest.mark.parametrize("cfg", [{"busy_only": True}, {}])
async def test_busy_only_titles_never_leave_the_plugin(fake, cfg):
    rooms = ["Hall", "Studio"] if cfg else [{"name": "Hall", "busy_only": True}, {"name": "Studio"}]
    snap = await poll(fake, *rooms, **cfg)
    text = repr(snap)
    assert "Yoga" not in text and "Lift out" not in text and "In use" in text
    assert ("Life drawing" in text) is (not cfg)


async def test_addresses_stay_secret(fake, caplog):
    """Leak check: the marker token of the feed addresses is in no log, snapshot or error."""
    caplog.set_level(logging.DEBUG, "ttywall")
    snap = await poll(fake, "Hall", "Studio")
    assert TOKEN not in repr(snap)
    fake.status = {"hall": 500, "studio": 500}
    with pytest.raises(ConnectionError) as e:
        await poll(fake, "Hall", "Studio")
    assert TOKEN not in str(e.value) and TOKEN not in caplog.text
    fake.status = {"hall": 403, "studio": 500}
    with pytest.raises(AuthError):
        await poll(fake, "Hall", "Studio")


async def test_failed_feed_keeps_rows_then_marks_them_old(fake):
    clock = [NOW]
    h = harness(fake, "Hall", "Studio", plugin=RoomsPlugin(now=lambda: clock[0]), stale_after=2)
    try:
        await h.plugin.poll(h.ctx)
        fake.status = {"hall": 500}
        for n in (1, 2):
            clock[0] = NOW + 300 * n
            snap = await h.plugin.poll(h.ctx)
            hall = board(snap).rows[0]
            assert hall.now.title == "Yoga for beginners"
            assert hall.stale_since == (None if n == 1 else NOW)
        assert snap.facts["feeds_failing"] == 1
    finally:
        await h.sessions.close()


async def test_a_feed_never_read_is_unknown_not_free(fake):
    fake.status = {"hall": 500}
    b = board(await poll(fake, "Hall", "Studio"))
    assert b.rows[0].state == "unknown" and b.failing == 1


async def test_missing_address_is_named_by_position(fake):
    with pytest.raises(ValueError, match="room 2"):
        await poll(fake, "Hall", "Nowhere")
    with pytest.raises(ValueError):
        await poll(fake)


async def test_24_feeds_are_read_at_once(fake):
    names = [f"R{n}" for n in range(24)]
    for n in names:
        fake.feeds[n.lower()] = ics(("a", "20261112T140000Z", "20261112T150000Z", "Talk"))
    fake.delay = 0.3       # 24 x 0.3 s: more than the timeout if they waited for one another
    snap = await poll(fake, *names, timeout=1.0)
    assert snap.facts["rooms_total"] == 24 and len(snap.items) == 24 and snap.facts["feeds_failing"] == 0
    assert fake.max_inflight == 4


async def test_soon_and_hide_empty(fake):
    snap = await poll(fake, "Hall", "Studio", soon_minutes=90)
    assert {i.title for i in snap.items if i.severity is Severity.INFO} == {"Life drawing"}
    assert board(snap).rows[1].state == "soon"
    fake.feeds["studio"] = ics(("later", "20261113T100000Z", "20261113T110000Z", "Tomorrow only"))
    assert [r.name for r in board(await poll(fake, "Hall", "Studio", hide_empty_rooms=True)).rows] == ["Hall"]


def test_frab_two_days_room_change_and_clock_change():
    s = parse_schedule(SCHEDULE, speakers=True)
    assert s.title == "ExampleConf 2026" and s.rooms == ("Hall A", "Hall B", "Lab")
    talks = {t.title: t for t in s.talks}
    assert list(talks) == ["Opening", "Lightning talks", "Night hack", "Closing"]     # the broken one is left out
    assert talks["Lightning talks"].room == "Hall B"
    hack = talks["Night hack"]          # 01:30 summer time, two hours: ends 02:30 winter time
    assert hack.end - hack.start == 7200
    assert datetime.fromtimestamp(hack.end, M.zone("Europe/Berlin")).strftime("%H:%M") == "02:30"
    assert talks["Opening"].speakers == "Ada Example" and "biography" not in repr(s) and "never shown" not in repr(s)
    assert parse_schedule(SCHEDULE).talks[0].speakers == ""
    assert [t.title for t in parse_schedule(SCHEDULE, tracks=["main"]).talks] == ["Opening", "Closing"]
    with pytest.raises(NotSchedule):
        parse_schedule({"nothing": 1})


async def test_schedule_rooms_pick_order_and_credit(fake):
    plugin = RoomsPlugin(now=lambda: datetime(2026, 10, 24, 8, 30, tzinfo=timezone.utc).timestamp())
    snap = await poll(fake, plugin=plugin, schedule_url=fake.schedule_url, timezone="Europe/Berlin")
    assert [r["name"] for r in snap.facts["rooms"]] == ["Hall A", "Hall B", "Lab"]
    assert "Ada Example" not in repr(snap)
    assert snap.facts["credit"] == "ExampleConf 2026  https://talks.example.com/conf/schedule/"
    picked = await poll(fake, "hall b", "Hall A", plugin=plugin, schedule_url=fake.schedule_url)
    assert [r["name"] for r in picked.facts["rooms"]] == ["hall b", "Hall A"]
    assert {i.title for i in picked.items if i.labels["room"] == "0"} == {"Lightning talks", "Closing"}
    fake.schedule = "<html>"
    with pytest.raises(ValueError):
        await poll(fake, plugin=RoomsPlugin(), schedule_url=fake.schedule_url)


async def test_a_room_the_schedule_does_not_name_is_unknown(fake):
    plugin = RoomsPlugin(now=lambda: datetime(2026, 10, 24, 8, 30, tzinfo=timezone.utc).timestamp())
    snap = await poll(fake, "Hall A", "Hal B", plugin=plugin, schedule_url=fake.schedule_url)
    assert [r["read"] for r in snap.facts["rooms"]] == [True, False]
    h = harness(fake, "Hall A", "Hal B", plugin=plugin, schedule_url=fake.schedule_url)
    try:
        with pytest.raises(ValueError, match="room 2"):
            await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_busy_only_room_has_no_wordless_note(fake):
    assert not board(await poll(fake, "Hall", busy_only=True)).notices
    fake.feeds["hall"] = ics(("hire", "20261112", "20261113", "Hired for a party"))
    b = board(await poll(fake, "Hall", busy_only=True, allday="booking"))
    assert b.rows[0].state == "busy" and b.rows[0].now.title == "In use"


async def test_an_end_on_another_day_names_the_day(fake):
    fake.feeds["hall"] = ics(("expo", "20261112T080000Z", "20261114T170000Z", "Exhibition"))
    snap = await poll(fake, "Hall")
    for w, h in ((40, 8), (120, 20)):
        assert "Sat 17:00" in render(RoomsWidget(), view_of(snap, NOW), w, h, LINUX)
    b = board(snap)
    assert M.until(b.day_end + 3600, b) == "01:00"


async def test_test_button_names_a_broken_feed(fake):
    h = harness(fake, "Hall", "Studio")
    try:
        assert "2 room(s)" in await h.plugin.test(h.ctx)
        fake.status = {"studio": 500}
        with pytest.raises(ConnectionError, match="room 2"):
            await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_malformed_feed_is_an_error_that_quotes_nothing(fake):
    fake.feeds["hall"] = "<html>please sign in</html>"
    with pytest.raises(ValueError, match="calendar of room 1") as e:
        await poll(fake, "Hall")
    assert TOKEN not in str(e.value) and "sign in" not in str(e.value)


async def test_soon_mark_appears_and_clears_between_polls(fake, monkeypatch):
    clock = [at("2026-11-12", "15:19")]

    async def sleep(seconds):
        clock[0] += seconds

    h = harness(fake, "Studio", plugin=RoomsPlugin(now=lambda: clock[0]), soon_minutes=10)
    h.ctx.interval = 900.0
    try:
        snaps = h.plugin.collect(h.ctx)
        first = await anext(snaps)
        monkeypatch.setattr("ttywall.plugins.rooms.asyncio.sleep", sleep)
        marked = await anext(snaps)          # 15:20, ten minutes before the start
        cleared = await anext(snaps)         # 15:30, it has begun
    finally:
        monkeypatch.undo()
        await h.sessions.close()
    severity = [next(i for i in s.items if i.title == "Life drawing").severity for s in (first, marked, cleared)]
    assert severity == [Severity.OK, Severity.INFO, Severity.OK] and len(fake.requests) == 1


def test_row_model():
    res = R.Resource("Hall", (R.Slot(10, 20, "a"), R.Slot(30, 40, "b")))
    assert R.row(res, 15, day_end=100).state == "busy" and R.row(res, 15, day_end=100).next.title == "b"
    assert R.row(res, 25, day_end=100).until == 30 and R.row(res, 25, day_end=100, soon_s=10).state == "soon"
    assert R.row(res, 25, day_end=30).until is None
    assert R.row(R.Resource("x", known=False), 0, day_end=1).state == "unknown"


def widget_view(**kw):
    return rooms_data.view(notices=[(0, "Lift out of order")], **kw)


SIZES = tuple((f"{w}x{h}", w, h, (LINUX_BLOCKS,)) for w, h in ((160, 45), (240, 67))) \
    + tuple((f"{w}x{h}", w, h, (LINUX_BLOCKS, LINUX, XTERM)) for w, h in ((40, 8), (80, 24)))


@pytest.mark.parametrize("cls,name", [(RoomsWidget, "rooms_rooms"), (NowNextWidget, "rooms_now_next")])
def test_widget_goldens(cls, name):
    check_golden(name, cls(), widget_view(), SIZES)


def test_widgets_say_when_data_is_old_or_missing():
    old = render(RoomsWidget(), widget_view(state=SourceState.FAILED), 80, 12, LINUX)
    assert "~ Free" in old and "source failed" in old
    assert "waiting for data" in render(RoomsWidget(), view_of(type("S", (), {"items": (), "facts": {}})()), 40, 8, LINUX)
    part = render(RoomsWidget(), widget_view(unread=(0,)), 80, 12, LINUX)
    assert "not read" in part


# ---- shared instruments (#994) -------------------------------------------------------------------------------------

NAMES = ("Hall", "Studio")


@pytest.fixture
def engine():
    eng = B.BoardEngine(lambda: NOW)
    B.install(eng)
    yield eng
    B.install(B.BoardEngine())


async def test_instruments_hide_titles_unless_asked(fake):
    fake.feeds["hall"] = ics(("run", "20261112T140000Z", "20261112T150000Z", "Ada Example: samples"))
    snap = await poll(fake, *NAMES, kind="instruments")
    assert "Ada" not in repr(snap) and "Life drawing" not in repr(snap) and "In use" not in repr(snap)
    b = board(snap)
    assert b.kind == "instruments" and b.rows[0].now.title == "Busy" and b.rows[0].state == "busy"
    shown = board(await poll(fake, *NAMES, kind="instruments", show_titles=True))
    assert shown.rows[0].now.title == "Ada Example: samples"
    still = await poll(fake, *NAMES, kind="instruments", show_titles=True, busy_only=True)
    assert "Ada" not in repr(still)


async def test_out_of_order_keyword(fake):
    fake.feeds["hall"] = ics(("svc", "20261112", "20261113", "OUT OF ORDER: pump, Ada Example"),
                             ("run", "20261112T140000Z", "20261112T150000Z", "Run"))
    fake.feeds["studio"] = ics(("svc", "20261113T090000Z", "20261113T120000Z", "Out of order (service)"))
    snap = await poll(fake, *NAMES, kind="instruments", soon_minutes=120)
    assert "Ada" not in repr(snap) and "pump" not in repr(snap)
    hall, studio = board(snap).rows
    assert hall.state == "out" and hall.until == at("2026-11-13", "00:00") and hall.note == "" and hall.now is None
    assert studio.state == "free" and studio.next.title == "Out of order" and studio.next.out
    assert not board(snap).notices
    titled = board(await poll(fake, *NAMES, kind="instruments", show_titles=True)).rows[0]
    assert titled.note == "OUT OF ORDER: pump, Ada Example"
    # rooms have no keyword of their own: an all-day entry stays a note, unless a keyword is given
    assert board(await poll(fake, "Hall")).rows[0].state == "busy"
    assert board(await poll(fake, "Hall", out_keywords=["pump"])).rows[0].state == "out"


def test_the_out_of_order_board_and_undo(engine):
    d = board_def("inst", {"kind": "instruments", "rooms": [{"name": n} for n in NAMES]})
    engine.configure("inst", [d])

    def rows():
        return engine.value(engine.get("inst/out"), d.fields[0])

    assert engine.command("inst/out", "add", "out", ["hall", "laser"])["changed"]
    assert rows() == [["Hall", "laser"]]
    for bad in (["Hall", "again"], ["Garage", ""], ["", "no name"], ["Studio", "x" * 61]):
        with pytest.raises(B.BoardError):
            engine.command("inst/out", "add", "out", bad)
    with pytest.raises(B.BoardError):
        engine.command("inst/out", "set", "out", [["Studio", ""], ["studio", ""]])
    engine.command("inst/out", "add", "out", ["Studio", ""])
    engine.command("inst/out", "undo")
    assert rows() == [["Hall", "laser"]]
    # a resource renamed in the source: the stored row stays and does not empty the list
    engine.configure("inst", [board_def("inst", {"rooms": [{"name": "Studio"}]})])
    assert rows() == [["Hall", "laser"]]
    engine.command("inst/out", "add", "out", ["Studio", ""])
    engine.command("inst/out", "remove", "out", "Hall")
    assert rows() == [["Studio", ""]]


def test_a_name_in_another_script_can_be_marked(engine):
    engine.configure("inst", [board_def("inst", {"rooms": [{"name": "顕微鏡"}]})])
    assert engine.command("inst/out", "add", "out", ["顕微鏡", "lamp"])["value"] == [["顕微鏡", "lamp"]]


async def test_a_board_change_is_published_without_reading_the_feeds(fake, engine):
    fake.feeds["hall"] = ics(("run", "20261112T140000Z", "20261112T150000Z", "Run"),
                             ("two", "20261112T160000Z", "20261112T170000Z", "Run"))
    h = harness(fake, *NAMES, kind="instruments")
    h.ctx.interval = 300.0
    try:
        snaps = h.plugin.collect(h.ctx)
        first = await anext(snaps)
        assert board(first).rows[0].state == "busy" and len(engine.defs(h.ctx.id)) == 1
        asyncio.get_running_loop().call_later(
            0.05, engine.command, f"{h.ctx.id}/out", "add", "out", ["Hall", "laser"])
        marked = await asyncio.wait_for(anext(snaps), 5)
        hall = board(marked).rows[0]
        assert (hall.state, hall.note, hall.until) == ("out", "laser", None) and hall.next.title == "Busy"
        asyncio.get_running_loop().call_later(0.05, engine.command, f"{h.ctx.id}/out", "undo")
        assert board(await asyncio.wait_for(anext(snaps), 5)).rows[0].state == "busy"
        assert len(fake.requests) == 2
        await snaps.aclose()
        assert not engine.defs(h.ctx.id)
    finally:
        await h.sessions.close()


def instruments_view():
    return rooms_data.view(kind="instruments", rooms=[("Microscope", [("14:00", "15:00", "Busy")]),
                                                      ("Mass spec", [("16:00", "17:00", "Busy")]),
                                                      ("Cell sorter", [("18:00", "19:00", "Busy")])])


def test_widgets_with_an_instrument_out_of_order():
    view = instruments_view()
    view.facts["rooms"][1]["out"] = "detector"
    text = render(RoomsWidget(), view, 40, 8, LINUX)
    assert "out of order" in text and "detector" in text and "Microscope" in text
    wide = render(RoomsWidget(), view, 100, 8, LINUX)
    assert "INSTRUMENT" in wide and "detector" in wide
    assert "out of order" in render(NowNextWidget(), view, 60, 16, LINUX)


def test_pixel_box():
    pytest.importorskip("PIL")
    view = instruments_view()
    view.facts["rooms"][1]["out"] = "detector"
    widget = RoomsWidget()
    state = widget.pixel_state(view, None, rooms_data.NOW)
    assert state == widget.pixel_state(view, None, rooms_data.NOW + 5)
    for w, h in ((400, 128), (1600, 600)):
        assert widget.render_pixels(view, None, w, h, rooms_data.NOW).size == (w, h)
    assert RoomsWidget({"pixels": "off"}).pixel_state(view, None, rooms_data.NOW) is None


def test_pixel_box_keeps_titles_notes_and_notices(monkeypatch):
    pytest.importorskip("PIL")
    from ttywall.render.gfx import wxcanvas
    from ttywall.render.gfx.roomsbox import box_picture

    seen: list[str] = []
    text = wxcanvas.C.text
    monkeypatch.setattr(wxcanvas.C, "text", lambda self, x, y, s, *a, **k: (seen.append(s), text(self, x, y, s, *a, **k))[1])
    view = rooms_data.view(notices=((0, "Open day"),))
    view.facts["rooms"][2]["out"] = "floor"
    box_picture(M.board(view, now=rooms_data.NOW), 1280, 600)
    assert {"Toddler music group", "floor", "All day: Open day (Main Hall)", "Garden Café"} <= set(seen)
    seen.clear()
    box_picture(M.board(view, now=rooms_data.NOW), 640, 480)        # no "next" column: the note follows the state
    assert "floor" in seen
    seen.clear()
    many = rooms_data.view(rooms=[(f"Lab {n}", []) for n in range(1, 13)])
    box_picture(M.board(many, now=rooms_data.NOW), 640, 480)
    assert "Lab 12" in seen and not any("more" in s for s in seen)
    seen.clear()
    box_picture(M.board(many, now=rooms_data.NOW), 320, 128)
    assert any(s.startswith("+") and s.endswith("more") for s in seen)


def test_a_machine_of_the_makerspace_page_reads_out_of_order():
    from ttywall.render import machinesmodel as MM

    view = instruments_view()
    view.facts["rooms"][0]["out"] = "detector"
    row = makerspaceopts.Row(name="Scope", source="rooms", room="Microscope")
    assert MM._booking(row, view, rooms_data.NOW, "24h") == ("out", "detector")


async def test_the_board_stays_while_the_feeds_fail(fake, engine):
    fake.status = {"hall": 500}
    h = harness(fake, "Hall", kind="instruments")
    try:
        with pytest.raises(ConnectionError):
            await anext(h.plugin.collect(h.ctx))
        assert [d.key for d in engine.defs()] == [f"{h.ctx.id}/out"]
    finally:
        await h.sessions.close()
