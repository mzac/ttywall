"""Scoreboards (#813): the sport presets, the fields of a board of kind ``scoreboard``, the match clock and what the
words "next period" and "a running match" mean. The values, undo and the limits are those of every board
(``core/boards.py``); the clock is a stopwatch of ``core/timers.py`` (a count-down shows the period's length minus it),
so it runs on the server and survives a restart and a client reconnect. Pure Python."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping

from ttywall.core import timers as T

KIND = "scoreboard"
COLOURS = ("teal", "violet", "blue", "sky", "white")   # never amber, red or grey: those mean a state
SIDES = ("home", "away")
DEFAULT_NAMES = {"home": "Home", "away": "Guests"}
MAX_NAME = 24
HOLD_S = 2 * 3600.0          # a match nobody has touched for this long no longer holds the page


@dataclass(frozen=True)
class Rules:
    sport: str
    period: str                      # what a period is called
    clock: str = "none"              # up | down | none
    minutes: float = 0.0             # length of a period
    periods: int = 0                 # how many make a match (0: no end); sets: not used
    points: tuple[int, ...] = (1,)   # what one key can add
    fouls: int = 0                   # team fouls shown as marks (0: none); they start again each period
    timeouts: int = 0                # timeouts of a team (0: not counted)
    set_points: int = 0              # > 0: the match is played in sets
    best_of: int = 0
    decider: int = 0                 # points of the deciding set
    cap: int = 0                     # a set ends here whatever the lead
    serving: bool = False
    rally: bool = False              # whoever scores serves next
    horn: bool = False

    @property
    def sets(self) -> bool:
        return self.set_points > 0

    @property
    def need(self) -> int:
        return self.best_of // 2 + 1

    @property
    def length(self) -> float:
        return self.minutes * 60.0


PRESETS: dict[str, Rules] = {r.sport: r for r in (
    Rules("generic", "Round", points=(1, 2, 3)),
    Rules("football", "Half", "up", 45, 2),
    Rules("basketball", "Quarter", "down", 10, 4, (1, 2, 3), fouls=5, timeouts=3),
    Rules("handball", "Half", "up", 30, 2, timeouts=3),
    Rules("volleyball", "Set", timeouts=2, set_points=25, best_of=5, decider=15, serving=True, rally=True),
    Rules("table_tennis", "Game", timeouts=1, set_points=11, best_of=5, decider=11, serving=True),
    Rules("badminton", "Game", set_points=21, best_of=3, decider=21, cap=30, serving=True, rally=True),
)}
SPORTS = tuple(PRESETS)

# the options of a ``boards`` entry of kind scoreboard
OPTIONS = ("sport", "clock", "period_minutes", "periods", "set_points", "best_of", "horn")


def rules(raw: Mapping[str, Any]) -> Rules:
    """The rules of one ``boards`` entry: its sport's preset with the entry's own changes. ``ValueError`` on a bad one."""
    sport = str(raw.get("sport") or "generic")
    if sport not in PRESETS:
        raise ValueError(f"sport: one of {', '.join(SPORTS)}")
    r = PRESETS[sport]
    changes: dict[str, Any] = {"horn": bool(raw.get("horn", False))}
    clock = str(raw.get("clock") or "auto")
    if clock not in ("auto", "up", "down", "none"):
        raise ValueError("clock: auto, up, down or none")
    for key, attr, lo, hi in (("period_minutes", "minutes", 0.5, 200), ("periods", "periods", 1, 20),
                              ("set_points", "set_points", 1, 99), ("best_of", "best_of", 1, 9)):
        v = raw.get(key)
        if v is None or v == "":
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError(f"{key}: a number from {lo} to {hi}")
        changes[attr] = float(v) if attr == "minutes" else int(v)
    if r.sets:
        if clock in ("up", "down"):
            raise ValueError("clock: a sport played in sets has no clock")
        if "set_points" in changes:   # another length: the deciding set and the cap are no longer the preset's
            n = changes["set_points"]
            changes["decider"], changes["cap"] = n if r.decider == r.set_points else min(r.decider, n), 0
    else:
        changes.pop("set_points", None)
        changes.pop("best_of", None)
        if clock != "auto":
            changes["clock"] = clock
    r = replace(r, **changes)
    if r.clock != "none" and not r.minutes:
        r = replace(r, minutes=10.0)
    return r


def field_specs(r: Rules) -> list[dict[str, Any]]:
    """The fields of a scoreboard, as entries of the ``fields`` option (``core.boards.make_field``)."""
    def num(fid: str, label: str, hi: int = 999, lo: int = 0) -> dict[str, Any]:
        return {"id": fid, "label": label, "type": "number", "min": lo, "max": hi}

    out: list[dict[str, Any]] = [
        {"id": "home", "label": "Home name", "type": "text", "max_length": MAX_NAME},
        {"id": "away", "label": "Guests name", "type": "text", "max_length": MAX_NAME},
        num("home_score", "Home"), num("away_score", "Guests"),
        num("period", r.period, 99, 1),
    ]
    if r.sets:
        out += [num("home_sets", f"Home {r.period.lower()}s", r.need), num("away_sets", f"Guests {r.period.lower()}s", r.need)]
    if r.fouls:
        out += [num("home_fouls", "Home fouls", 99), num("away_fouls", "Guests fouls", 99)]
    if r.timeouts:
        out += [num("home_timeouts", "Home timeouts taken", r.timeouts),
                num("away_timeouts", "Guests timeouts taken", r.timeouts)]
    if r.serving:
        out.append({"id": "serving", "label": "Serving", "type": "choice", "choices": "home, away"})
    out += [{"id": "home_colour", "label": "Home colour", "type": "choice", "choices": ", ".join(COLOURS)},
            {"id": "away_colour", "label": "Guests colour", "type": "choice", "choices": ", ".join(COLOURS)},
            {"id": "history", "label": "Results", "type": "list", "columns": "Home, Guests"}]
    return out


KEPT_ON_RESET = ("home", "away", "home_colour", "away_colour")


def name_of(values: Mapping[str, Any], side: str) -> str:
    return str(values.get(side) or DEFAULT_NAMES[side])


def colour_of(values: Mapping[str, Any], side: str) -> str:
    return str(values.get(f"{side}_colour") or ("teal" if side == "home" else "violet"))


def num(values: Mapping[str, Any], fid: str) -> int:
    v = values.get(fid)
    return int(v) if isinstance(v, (int, float)) else 0


def period_of(values: Mapping[str, Any]) -> int:
    return max(1, num(values, "period"))


def history(values: Mapping[str, Any]) -> list[tuple[int, int]]:
    out = []
    for row in values.get("history") or []:
        try:
            out.append((int(row[0]), int(row[1])))
        except (ValueError, IndexError, TypeError):
            continue
    return out


def set_target(r: Rules, values: Mapping[str, Any]) -> int:
    decides = num(values, "home_sets") == num(values, "away_sets") == r.need - 1
    return r.decider if decides and r.best_of > 1 else r.set_points


def winner(r: Rules, values: Mapping[str, Any]) -> str:
    """The side that has won the match in sets, else ""."""
    if not r.sets:
        return ""
    return next((s for s in SIDES if num(values, f"{s}_sets") >= r.need), "")


# ---- the clock -------------------------------------------------------------------------------------------------

def elapsed(stored: Mapping[str, Any] | None, now: float) -> float:
    return float(T.describe({"kind": "stopwatch", **(stored or {})}, now)["value"])


@dataclass(frozen=True)
class Clock:
    state: str          # ready | running | stopped | ended (a count-down at zero)
    shown: float        # seconds on the face
    text: str
    over: bool          # past the period's length


def clock_at(r: Rules, stored: Mapping[str, Any] | None, now: float) -> Clock | None:
    if r.clock == "none":
        return None
    el = elapsed(stored, now)
    state = {"running": "running", "paused": "stopped"}.get(str((stored or {}).get("state")), "ready")
    over = el >= r.length - 1e-6
    if r.clock == "down":
        shown = max(0.0, r.length - el)
        if over:
            state = "ended"
        text = T.clock_text(shown)[0]
    else:
        shown = el
        text = T.clock_text(shown, ceil=False)[0]
    return Clock(state, shown, text, over)


def stopwatch(stored: Mapping[str, Any] | None, action: str, now: float) -> dict[str, Any]:
    """``start`` | ``pause`` | ``cancel`` of the clock's stopwatch; the new stored state ({} = at the start)."""
    eng = T.TimerEngine(lambda: now, state={"state": {"match/clock": dict(stored or {})}})
    eng.configure("match", [T.TimerDef("match", "clock", "Clock", kind="stopwatch")])
    was = (stored or {}).get("state")
    if action == "start" and was != "running":
        eng.command("match/clock", "resume" if was == "paused" else "start")
    elif action == "pause" and was == "running":
        eng.command("match/clock", "pause")
    elif action == "cancel":
        return {}
    return {k: v for k, v in eng.state("match/clock").items() if k in ("state", "since", "accum")}


def set_clock(r: Rules, stored: Mapping[str, Any] | None, shown: float, now: float) -> dict[str, Any]:
    """The clock put to ``shown`` seconds on its face; it keeps running or standing."""
    el = max(0.0, r.length - shown) if r.clock == "down" else max(0.0, shown)
    if (stored or {}).get("state") == "running":
        return {"state": "running", "since": now, "accum": el}
    return {"state": "paused", "since": None, "accum": el}


def running_match(r: Rules, values: Mapping[str, Any], stored: Mapping[str, Any] | None, at: float | None,
                  now: float) -> bool:
    """A match is on: it keeps its page (no rotation, no jump to a problem). The clock runs, or something has been
    counted, the match is not decided and somebody touched it in the last two hours."""
    c = clock_at(r, stored, now)
    if c is not None and c.state == "running" and (r.clock == "down" or not at or now - at < HOLD_S):
        return True
    if not at or now - at >= HOLD_S or winner(r, values):
        return False
    counted = any(num(values, f"{s}_{k}") for s in SIDES for k in ("score", "sets", "fouls", "timeouts")) \
        or bool(history(values)) or (c is not None and c.state != "ready")
    if c is not None and c.state == "ended" and r.periods and period_of(values) >= r.periods \
            and num(values, "home_score") != num(values, "away_score"):
        return False
    return counted


def status_word(r: Rules, values: Mapping[str, Any], c: Clock | None) -> str:
    """The clock's state in words ("" without a clock)."""
    if c is None:
        return ""
    return {"running": "running", "stopped": "stopped", "ready": "ready", "ended": "time"}[c.state]


def period_label(r: Rules, values: Mapping[str, Any]) -> str:
    return "Overtime" if not r.sets and r.periods and period_of(values) > r.periods else r.period


def period_short(r: Rules, n: int) -> str:
    """``Q3``, ``H2``, ``S4``: the head of a result column."""
    if not r.sets and r.periods and n > r.periods:
        return f"OT{n - r.periods}"
    return f"{r.period[0]}{n}"


def results(r: Rules, values: Mapping[str, Any]) -> list[tuple[int, int, int, bool]]:
    """``(number, home, away, current)`` of each period: the finished ones and, in a sport without sets, the one that
    is being played (the points since the last finished one)."""
    done = history(values)
    out = [(i + 1, a, b, False) for i, (a, b) in enumerate(done)]
    if not r.sets:
        out.append((period_of(values), num(values, "home_score") - sum(a for a, _ in done),
                    num(values, "away_score") - sum(b for _, b in done), True))
    return out


def describe_change(r: Rules, values: Mapping[str, Any], fid: str, old: Any, new: Any, c: Clock | None) -> str:
    """The last entry in words: what undo takes back. ``values``: after the change."""
    side, _, what = fid.partition("_")
    if side in SIDES and what and isinstance(new, (int, float, type(None))):
        who, d = name_of(values, side), int(new or 0) - int(old or 0)
        if what == "score":
            tail = f"{num(values, 'home_score')} : {num(values, 'away_score')}" if c is None else f"at {c.text}"
            return f"{d:+d}  {who}  {tail}"
        word = {"fouls": "Foul", "timeouts": "Timeout", "sets": r.period}.get(what)
        if word:
            return f"{word} {'taken back: ' if d < 0 else ''}{who}" if d < 0 else f"{word}  {who}"
    if fid == "serving":
        return f"Serve  {name_of(values, str(new)) if new in SIDES else '-'}"
    if fid == "period":
        return f"{r.period} {int(new or 1)}"
    if fid in SIDES:
        return f"Name  {name_of(values, fid)}"
    return f"{fid.replace('_', ' ').capitalize()} changed"


# ---- pages -----------------------------------------------------------------------------------------------------

def page_target(config: Any, page: str | None) -> tuple[str, str, bool] | None:
    """``(source, board id or "", hold)`` when ``page`` shows a scoreboard (the full-screen scene, or a ``score`` box
    of a board source), else None."""
    raw = config.pages.get(page) if page else None
    if not isinstance(raw, Mapping):
        return None
    g = raw.get("graphics")
    if isinstance(g, Mapping) and g.get("scene") == KIND:
        return str(g.get("source", "")).strip(), str(g.get("board") or "").strip(), bool(g.get("hold", True))
    boards = {p.id for p in config.plugins if p.type == "board"}
    for b in raw.get("boxes") or []:
        widget = str(b.get("widget", "")) if isinstance(b, Mapping) else ""
        source, _, name = widget.rpartition(".")
        if name == "score" and source in boards:
            return source, str((b.get("options") or {}).get("board") or ""), True
    return None
