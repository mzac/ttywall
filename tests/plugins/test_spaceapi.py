"""Source ``spaceapi`` (#823) against a fake endpoint, and the core ``machines`` box."""
from __future__ import annotations

import json
import logging

import pytest
import pytest_asyncio

from tests.plugins.fakes import spaceapi as F
from tests.plugins.harness import SIZES, T0, Harness, check_golden, render, view_of
from tests.render.gfx import makerspace_data as D
from ttywall.core import makerspaceopts as O
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.spaceapi import SpaceApiPlugin
from ttywall.render import machinesmodel as MM
from ttywall.render.machineswidget import draw_machines
from ttywall.render.term import LINUX_BLOCKS

GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))
PRIVATE = (*F.PEOPLE, "12.3456", "36.9876", "door@example.com", "Example Lane")


def logged(caplog) -> str:
    """What ttywall logged (not the fake server's own access log)."""
    return " ".join(r.getMessage() for r in caplog.records if not r.name.startswith("aiohttp.access"))


@pytest_asyncio.fixture
async def fake():
    server = await F.Fake().start()
    yield server
    await server.close()


def harness(url: str, **config) -> Harness:
    return Harness(SpaceApiPlugin(now=lambda: T0), {"url": url, **config})


async def poll(fake, **config):
    h = harness(fake.url, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


@pytest.mark.parametrize("version", ["13", "14", "15"])
async def test_schema_versions(fake, version):
    fake.doc = F.document(version)
    f = (await poll(fake)).facts
    assert (f["space"], f["open"], f["since"]) == ("The Tool Shed", True, F.CHANGED)
    assert f["message"] == "Open evening until 22:00" and f["tz"] == "Europe/Berlin"


@pytest.mark.parametrize("open_,word", [(True, "open"), (False, "closed"), (None, "unknown")])
async def test_unknown_is_never_closed(fake, open_, word):
    fake.doc = F.document(open_=open_)
    snap = await poll(fake, open_info=True)
    assert snap.facts["open"] is open_ and snap.items[0].detail == word
    assert snap.items[0].severity is (Severity.INFO if open_ else Severity.OK)
    assert (await poll(fake)).items[0].severity is Severity.OK      # info is opt-in


async def test_read_only_and_no_name_position_or_address_is_kept(fake, caplog):
    caplog.set_level(logging.DEBUG)
    h = harness(fake.url, sensors=["temperature", "people_now_present"], events=True)
    h.start()
    await h.until(lambda: h.snaps)
    assert "The Tool Shed: open" in await h.plugin.test(h.ctx)
    await h.stop()
    f = h.last.facts
    assert [r["value"] for r in f["readings"]] == ["20.5", "3"]
    assert [e["name"] for e in f["events"]] == ["Laser cutter"]         # check-ins and check-outs are people
    everything = json.dumps([f, str(h.last.items)], default=dict) + logged(caplog)
    assert not any(w in everything for w in PRIVATE)
    assert fake.violations == [] and {m for m, _p in fake.requests} == {"GET"}
    assert (await poll(fake)).facts["events"] == []                    # off by default


async def test_unreachable_refused_and_malformed(fake, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-7391"
    url = fake.url + f"?key={marker}"
    for status, error in ((401, AuthError), (500, ConnectionError)):        # auth_failed and failed
        fake.status = status
        with pytest.raises(error) as e:
            await poll(type("U", (), {"url": url}))
        assert marker not in str(e.value)
    fake.status = 0
    fake.garbage = True
    with pytest.raises(ValueError, match="not JSON"):
        await poll(fake)                                                    # malformed
    fake.garbage, fake.doc = False, ["a list"]
    with pytest.raises(ValueError, match="not a SpaceAPI"):
        await poll(fake)
    with pytest.raises(ConnectionError) as e:                               # unreachable
        await poll(type("U", (), {"url": f"http://127.0.0.1:1/{marker}"}))
    assert marker not in str(e.value) + logged(caplog)


async def test_the_open_info_problem_appears_and_clears(fake):
    assert (await poll(fake, open_info=True)).items[0].severity is Severity.INFO     # problem appears
    fake.doc = F.document(open_=False)
    assert (await poll(fake, open_info=True)).items[0].severity is Severity.OK       # and clears


def test_options():
    validate_options(SpaceApiPlugin, {"url": "https://example.com/spaceapi.json", "sensors": ["humidity"]})
    assert SpaceApiPlugin.check_config({"url": "file:///etc/passwd"})


# ---- machines ------------------------------------------------------------------------------------------------------

def states(raw, **views):
    return [m.state for m in MM.evaluate(O.rows(raw), views.get, D.NOW)]


def row(**kw):
    return {"name": "Saw", "source": "shed", **kw}


def test_machine_states_and_what_cannot_be_told_is_unknown():
    shed = D.shed({"v": "ON", "n": 0, "b": False, "x": "warming up"})
    assert states([row(fact=k) for k in ("v", "n", "b", "x", "gone")], shed=shed) == \
        ["busy", "free", "free", "unknown", "unknown"]
    assert states([row(fact="x", busy="warming up")], shed=shed) == ["busy"]
    # a switch that is on while the machine is free: the row's own words come before the usual ones
    assert states([row(fact="v", free="on"), row(fact="b", busy="false"), row(fact="n", out="0")], shed=shed) == \
        ["free", "busy", "out"]
    assert states([row(fact="v")]) == ["unknown"]                                   # no such source
    assert states([row(fact="v")], shed=D.shed({"v": "off"}, SourceState.STALE)) == ["unknown"]


def test_booked_room():
    from tests.render.gfx import rooms_data
    from ttywall.render import roomsmodel

    view = rooms_data.view()
    board = roomsmodel.board(view)
    rows = O.rows([{"name": r.name, "source": "rooms", "room": r.name} for r in board.rows])
    got = MM.evaluate(rows, lambda s: view, rooms_data.NOW)
    assert {m.state for m in got} == {"busy", "free"}
    assert all(m.note.startswith("until ") for m in got if m.state == "busy")
    titles = {it.title for it in view.items}
    assert not any(t in m.note for t in titles for m in got)                        # never what it is booked for


@pytest.mark.parametrize("bad", [[{"name": "Saw"}], [row()], [row(fact="a", item="b")], [row(fact="a", free=True)],
                                 [row(fact="a", colour="red")], "saw", [row(fact="a")] * 25])
def test_machine_rows_are_checked(bad):
    with pytest.raises(ValueError):
        O.rows(bad)


# ---- widgets -------------------------------------------------------------------------------------------------------

def demo():
    doc = F.document()
    doc["state"]["lastchange"] = int(D.at(18, 17, 30))
    for n, event in enumerate(doc["events"]):
        event["timestamp"] = int(D.at(18, 18, n))
    return view_of(D.space(options={"sensors": ["temperature"], "events": True}, doc=doc), now=D.NOW)


@pytest.mark.parametrize("name", ["state", "events"])
def test_golden(name):
    check_golden(f"spaceapi_{name}", SpaceApiPlugin.widgets[name](), demo(), GOLDEN_SIZES)


def test_state_widget_says_unknown_when_old():
    text = render(SpaceApiPlugin.widgets["state"](), view_of(D.space(), now=D.NOW, state=SourceState.FAILED), 30, 8,
                  LINUX_BLOCKS)
    assert "UNKNOWN" in text and "no news since" in text and "OPEN" not in text


class _Store:
    def source_ids(self):
        return ["shed"]

    def view(self, sid):
        return D.shed()


class _Machines:
    def render(self, view, canvas, caps):
        draw_machines(canvas, _Store(), {"rows": D.rows()}, D.NOW)


def test_golden_machines():
    check_golden("machines_box", _Machines(), D.shed(), GOLDEN_SIZES)
