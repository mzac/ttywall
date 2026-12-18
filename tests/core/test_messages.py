"""The message board (#130): checks, expiry, targets, persistence, rate limit."""
from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from ttywall.config import build_config
from ttywall.core import messages as M
from ttywall.core.state import Store


@pytest.fixture
def board():
    clock = FakeClock()
    return M.MessageBoard(clock=clock), clock


def test_post_cleans_text_and_defaults(board):
    b, clock = board
    m = b.post("  Dinner\x1b[31m is\nready\t ", title="Hello\x00", by="admin", origin="web")
    assert m.text == "Dinner [31m is ready" and m.title == "Hello"
    assert m.severity == "info" and m.expires == clock() + M.DEFAULT_TTL and m.target == "all" and not m.flash
    assert b.post("x" * 1000).text.endswith("~") and len(b.post("x" * 1000).text) == M.MAX_TEXT


def test_severity_crit_flashes_by_default_and_flag_overrides(board):
    b, _ = board
    assert b.post("a", severity="crit").flash is True
    assert b.post("a", severity="crit", flash=False).flash is False
    assert b.post("a", severity="warn", flash=True).flash is True


@pytest.mark.parametrize("kw", [{"text": ""}, {"text": "   "}, {"text": 5}, {"text": "a", "severity": "bad"},
                                {"text": "a", "ttl": 0}, {"text": "a", "ttl": -5}, {"text": "a", "ttl": True},
                                {"text": "a", "ttl": M.MAX_TTL + 1}, {"text": "a", "flash": "yes"},
                                {"text": "a", "ttl": 5, "until": 1}, {"text": "a", "until": "tomorrow"},
                                {"text": "a", "until": 1.0}, {"text": "a", "target": "everyone"},
                                {"text": "a", "target": {"display": ""}}])
def test_refused(board, kw):
    b, _ = board
    with pytest.raises(M.MessageRefused) as e:
        b.post(kw.pop("text"), **kw)
    assert e.value.status == 422 and e.value.code == "invalid"


def test_expiry_and_prune(board):
    b, clock = board
    b.post("short", ttl=30)
    b.post("long", ttl=300)
    assert [m.text for m in b.active()] == ["long", "short"]
    clock.advance(31)
    assert [m.text for m in b.active()] == ["long"]
    assert b.prune() is True and len(b._items) == 1 and b.prune() is False


def test_until_iso_in_server_time_zone():
    clock = FakeClock()
    b = M.MessageBoard(clock=clock, timezone="America/Toronto")
    t0 = clock()
    m = b.post("a", until=_iso(t0 + 7200, "America/Toronto"))
    assert abs(m.expires - (int(t0 + 7200))) <= 1


def _iso(ts: float, tz: str) -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.fromtimestamp(ts, ZoneInfo(tz)).strftime("%Y-%m-%dT%H:%M:%S")


def test_newest_first_and_delete(board):
    b, clock = board
    a = b.post("first")
    clock.advance(1)
    c = b.post("second")
    assert [m.id for m in b.active()] == [c.id, a.id]
    assert b.delete(a.id).text == "first" and b.delete(a.id) is None
    assert b.clear() == 1 and b.active() == []


def test_targets(board):
    b, _ = board
    cfg = build_config({"pages": {"p": {"boxes": []}}, "dashboards": {"ops": {"pages": ["p"]}},
                        "displays": {"wall": {}, "desk": {}}})
    allm = b.post("all")
    d = b.post("d", target={"display": "wall"}, config=cfg)
    k = b.post("k", target="dashboard:ops", config=cfg)
    assert allm.matches("desk", None) and not d.matches("desk", None) and d.matches("wall", None)
    assert k.matches("wall", "ops") and not k.matches("wall", "other") and not k.matches("wall", None)
    for bad in ({"display": "nope"}, "dashboard:nope"):
        with pytest.raises(M.MessageRefused):
            b.post("x", target=bad, config=cfg)


def test_rate_limit_per_origin(board):
    b, clock = board
    for _ in range(M.RATE_COUNT):
        b.post("n", origin="api", by="token:a")
    with pytest.raises(M.MessageRefused) as e:
        b.post("n", origin="api", by="token:a")
    assert e.value.status == 429
    b.post("n", origin="api", by="token:b")          # another origin has its own allowance
    clock.advance(M.RATE_WINDOW + 1)
    b.post("n", origin="api", by="token:a")


def test_board_full(board):
    b, clock = board
    for i in range(M.MAX_ACTIVE):
        b.post(f"m{i}", origin="x", by=str(i))
    with pytest.raises(M.MessageRefused) as e:
        b.post("one more", origin="x", by="z")
    assert e.value.status == 409


def test_survives_a_restart(tmp_path):
    clock = FakeClock()
    p = tmp_path / "state.json"
    s = Store(path=p, clock=clock)
    m = s.messages.post("Washing machine done", title="Laundry", severity="warn", ttl=600, target={"display": "wall"})
    s2 = Store(path=p, clock=clock)
    got = s2.messages.active()
    assert [(x.id, x.text, x.title, x.severity, x.target) for x in got] == [(m.id, "Washing machine done", "Laundry", "warn", "display:wall")]
    clock.advance(601)
    assert Store(path=p, clock=clock).messages.active() == []


def test_broken_saved_entries_are_skipped():
    b = M.MessageBoard(clock=FakeClock())
    b.load([{"id": "a"}, "nonsense", {"id": "b", "text": "ok", "created": 1e12, "expires": 2e12}])
    assert [m.id for m in b.active(1.5e12)] == ["b"]


def test_banner_for_picks_most_severe_then_newest_and_flash_rules(board):
    b, clock = board
    a = b.post("old warn", severity="warn")
    clock.advance(1)
    c = b.post("new info")
    d = b.post("crit", severity="crit", title="T")
    ban = M.banner_for(b.active(), clock(), flash_ok=True)
    assert ban[:5] == ("crit", "T", "crit", True, 2) and ban[5] == d.id
    assert M.banner_for(b.active(), clock(), flash_ok=False)[3] is False
    clock.advance(M.FLASH_FOR + 1)
    assert M.banner_for(b.active(), clock(), flash_ok=True)[3] is False
    assert M.banner_for([], clock(), flash_ok=True) == ()
