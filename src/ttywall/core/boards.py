"""Boards (issue #812): a small local state that somebody in the room operates (a score, a number, a list), the engine
behind the ``board`` source. docs/plugins/board.md, docs/INTERFACES.md 38.

A board has fields of four types: ``number``, ``text``, ``choice`` and ``list`` (rows of text cells). The definitions
are the ``boards`` and ``fields`` options of ``board`` sources (two flat lists, so the generated source form can edit
them); the values live in ``state`` and are saved through ``save`` (the
settings database, ``Store.boards_state``). Nothing is invented: a field nobody has set is empty (a lost state is
harmless). Every change can be undone (``UNDO_STEPS`` per board), is limited per origin, and goes through
``StoreController.board_command`` whatever it comes from (keys, MQTT, API, web).
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import time
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from ttywall.core import counter as C
from ttywall.core import duedates as D
from ttywall.core import household as H
from ttywall.core import scoreboard as S
from ttywall.core import timers as T
from ttywall.core.messages import clean

TYPES = ("number", "text", "choice", "list")
ACTIONS = ("set", "inc", "dec", "next", "prev", "clear", "add", "remove", "reset", "undo", "clock", "next_period",
           *C.ACTIONS, "done", "swap")
# the ones without a field (``done`` also of due dates, #993)
BOARD_ACTIONS = ("reset", "undo", "clock", "next_period", *C.ACTIONS, "done", "swap")
CLOCK_ACTIONS = ("start", "stop", "toggle", "reset")  # or a time for the face: "07:30"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}\Z")

MAX_BOARDS = 20           # per source
MAX_FIELDS = 30           # per board
MAX_TEXT = 200            # characters of a text field (a field may ask for less)
MAX_CHOICES = 50
MAX_CHOICE = 40           # characters of one choice
MAX_COLUMNS = 6           # of a list
MAX_CELL = 120            # characters of one cell
MAX_ROWS = 500            # of a list
MAX_LIST_BYTES = 48 * 1024
MAX_NUMBER = 1e12
MAX_IMPORT = 128 * 1024   # characters of pasted or uploaded text
MAX_OUT_NOTE = 60         # characters of an "out of order" note (#994)
UNDO_STEPS = 20           # kept per board ...
UNDO_MIN = 10             # ... and never fewer than this, even when long lists make them large
UNDO_BYTES = 128 * 1024
RATE_COUNT = 120          # changes per origin ...
RATE_WINDOW = 60.0        # ... per this many seconds


class BoardError(Exception):
    """A change that is refused; ``code`` is the API error code, ``status`` its HTTP status."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


@dataclass(frozen=True)
class FieldDef:
    id: str
    label: str
    type: str
    choices: tuple[str, ...] = ()
    columns: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    step: float = 1
    max_length: int = MAX_TEXT
    numbers: bool = False  # a list of order numbers (#818): digits only, no number twice
    times: bool = False  # a timetable (#822): rows of start, end, label, kind, plan (core/schoolday.py)
    today: bool = False  # a value for today only (#822): it reads as empty from the next local midnight
    dinner: bool = False  # the dinner list of a household (#825): day, dish, cook, time (core/household.py)
    due: bool = False  # the list of a due_dates source (#993): name, date, repeat, warn, critical (core/duedates.py)
    verbatim: bool = False  # a list that keeps letters no text cell holds, such as CJK (the word wall, #828)
    outages: bool = False  # the "out of order" list of a rooms source (#994): name, note
    resources: tuple[str, ...] = ()  # ... the names its rows may have (empty: any, they come from a schedule)

    def public(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "label": self.label, "type": self.type}
        if self.type == "number":
            out.update(step=_num(self.step), min=_num(self.minimum), max=_num(self.maximum))
        elif self.type == "text":
            out["max_length"] = self.max_length
        elif self.type == "choice":
            out["choices"] = list(self.choices)
        else:
            out["columns"] = list(self.columns)
        return out


@dataclass(frozen=True)
class BoardDef:
    source: str
    id: str
    label: str
    kind: str
    fields: tuple[FieldDef, ...] = field(default_factory=tuple)
    score: S.Rules | None = None  # a board of kind scoreboard (#813, core/scoreboard.py)
    counter: C.Options | None = None  # a board of kind counter (#818, core/counter.py)
    tz: str = "UTC"  # whose midnight ends the ``today`` fields
    home: H.Home | None = None  # the board of a household source (#825): the rota and who may be named
    due: D.Due | None = None  # the board of a due_dates source (#993): the rows of its options

    @property
    def key(self) -> str:
        return f"{self.source}/{self.id}"

    def field_def(self, fid: Any) -> FieldDef:
        for f in self.fields:
            if f.id == fid:
                return f
        raise BoardError("unknown_field", f"board {self.key} has no field {clean(fid, 60)!r}", 404)


def _num(v: float | None) -> int | float | None:
    """A whole number as an int (``3``, not ``3.0``)."""
    if v is None:
        return None
    return int(v) if float(v).is_integer() else round(float(v), 6)


def _finite(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        try:
            v = float(v.strip().replace(",", "."))
        except ValueError:
            return None
    if not isinstance(v, (int, float)):
        return None
    v = float(v) if abs(v) <= MAX_NUMBER else math.nan
    return v if math.isfinite(v) else None


def names(raw: Any) -> list[str]:
    """``choices`` and ``columns``: "red, blue" (a list is taken too)."""
    if raw is None or raw == "":
        return []
    return [x.strip() for x in raw.split(",")] if isinstance(raw, str) else [str(x).strip() for x in raw]


def make_field(raw: Mapping[str, Any]) -> FieldDef:
    """One entry of the ``fields`` option. Raises ``ValueError(<what is wrong>)``."""
    fid = str(raw.get("id", ""))
    if not ID_RE.match(fid):
        raise ValueError("field-id")
    ftype = str(raw.get("type", "number"))
    if ftype not in TYPES:
        raise ValueError(f"{fid}: type")
    label = clean(raw.get("label") or fid, 60) or fid
    choices = tuple(dict.fromkeys(c for c in (clean(x, MAX_CHOICE) for x in names(raw.get("choices"))) if c))
    columns = tuple(clean(x, 40) for x in names(raw.get("columns")))
    lo = _finite(raw["min"]) if raw.get("min") is not None else None
    hi = _finite(raw["max"]) if raw.get("max") is not None else None
    step = _finite(raw.get("step", 1))
    if ftype == "choice" and not 1 <= len(choices) <= MAX_CHOICES:
        raise ValueError(f"{fid}: choices")
    if ftype == "list":
        columns = columns or (label,)
        if len(columns) > MAX_COLUMNS or not all(columns):
            raise ValueError(f"{fid}: columns")
    if ftype == "number":
        if step is None or step <= 0:
            raise ValueError(f"{fid}: step")
        if lo is not None and hi is not None and lo > hi:
            raise ValueError(f"{fid}: min")
    length = raw.get("max_length", MAX_TEXT)
    if not isinstance(length, int) or isinstance(length, bool) or not 1 <= length <= MAX_TEXT:
        length = MAX_TEXT
    return FieldDef(fid, label, ftype, choices=choices if ftype == "choice" else (),
                    columns=columns if ftype == "list" else (), minimum=lo, maximum=hi, step=step or 1,
                    max_length=length)


def make_def(source: str, raw: Mapping[str, Any], raw_fields: list[Any]) -> BoardDef:
    """A ``BoardDef`` from one entry of ``boards`` and the entries of ``fields`` that name it. Raises ``ValueError``."""
    bid = str(raw.get("id", ""))
    if not ID_RE.match(bid):
        raise ValueError("id")
    kind = clean(raw.get("kind") or "generic", 30) or "generic"
    score = None
    if kind == S.KIND:
        if raw_fields:
            raise ValueError(f"{bid}: a scoreboard has its own fields; give it none")
        score = S.rules(raw)
        raw_fields = S.field_specs(score)
    counter = None
    if kind == C.KIND:
        if raw_fields:
            raise ValueError(f"{bid}: a counter has its own fields; give it none")
        counter = C.options(raw)
        raw_fields = C.field_specs()
    fields = [make_field(f) for f in raw_fields]
    if counter:
        fields = [replace(f, numbers=f.id in C.LISTS) for f in fields]
    if not 1 <= len(fields) <= MAX_FIELDS:
        raise ValueError(f"{bid}: a board has 1 to {MAX_FIELDS} fields")
    if len({f.id for f in fields}) != len(fields):
        raise ValueError(f"{bid}: duplicate-field")
    if {f.id for f in fields} & {"undo", "reset"}:  # "undo" and "reset" are commands of the board (MQTT topics)
        raise ValueError(f"{bid}: a field cannot be called undo or reset")
    return BoardDef(source, bid, clean(raw.get("label") or bid, 60) or bid, kind, tuple(fields), score, counter)


def _fields_of(options: Mapping[str, Any], board: str) -> list[Any]:
    return [f for f in options.get("fields") or [] if isinstance(f, Mapping) and str(f.get("board", "")) == board]


def parse_defs(source: str, options: Mapping[str, Any]) -> list[BoardDef]:
    """Every valid board of the options; an invalid one is skipped (``check_config`` reports it)."""
    out: list[BoardDef] = []
    seen: set[str] = set()
    for raw in (options.get("boards") or [])[:MAX_BOARDS]:
        try:
            d = make_def(source, raw, _fields_of(options, str(raw.get("id", ""))))
        except (ValueError, AttributeError, TypeError):
            continue
        if d.id not in seen:
            seen.add(d.id)
            out.append(d)
    return out


def check_options(options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
    """What is wrong with a source's options: ``(path, reason)``, or None."""
    seen: set[str] = set()
    for i, raw in enumerate(options.get("boards") or []):
        try:
            d = make_def("x", raw, _fields_of(options, str(raw.get("id", ""))))
        except (ValueError, TypeError, AttributeError) as e:
            return ["boards", i, str(e)], f"invalid-{e}"
        if d.id in seen:
            return ["boards", i, "id"], "duplicate-id"
        seen.add(d.id)
    for i, raw in enumerate(options.get("fields") or []):
        if not isinstance(raw, Mapping) or str(raw.get("board", "")) not in seen:
            return ["fields", i, "board"], "unknown-board"
    return None


# ---- values ---------------------------------------------------------------------------------------------------


def empty(f: FieldDef) -> Any:
    return [] if f.type == "list" else None if f.type in ("number", "choice") else ""


def letters(s: Any, limit: int) -> str:
    """As ``clean``, but every printable letter stays as typed: whoever draws it decides what it can show."""
    t = " ".join("".join(c if c.isprintable() else " " for c in str(s)).split())
    return t if len(t) <= limit else t[: max(0, limit - 1)] + "~"


def _row(f: FieldDef, raw: Any) -> list[str]:
    """A list row: a list of cells, or one string (the first column)."""
    cells = [raw] if isinstance(raw, (str, int, float)) and not isinstance(raw, bool) else raw
    if not isinstance(cells, (list, tuple)) or any(isinstance(c, bool) or not isinstance(c, (str, int, float, type(None)))
                                                   for c in cells):
        raise BoardError("invalid", f"{f.id}: a row is a list of cells")
    if len(cells) > len(f.columns):
        raise BoardError("invalid", f"{f.id}: a row has at most {len(f.columns)} cell(s)")
    keep = letters if f.verbatim else clean
    out = [keep("" if c is None else c, MAX_CELL) for c in cells]
    out += [""] * (len(f.columns) - len(out))
    if f.numbers:
        n = C.number(out[0])
        if n is None:
            raise BoardError("invalid", f"{f.id}: an order number from 1 to {C.MAX_NUMBER}, never a name")
        out[0] = n
    if not any(out):
        raise BoardError("invalid", f"{f.id}: an empty row")
    if f.dinner:
        try:
            return H.check_row(out)
        except ValueError as e:
            raise BoardError("invalid", f"{f.id}: {e}") from None
    if f.due:
        try:
            return D.check_row(out)
        except ValueError as e:
            raise BoardError("invalid", f"{f.id}: {e}") from None
    if f.times:
        from ttywall.core.schoolday import check_row

        try:
            return check_row(out)
        except ValueError as e:
            raise BoardError("invalid", f"{f.id}: {e}") from None
    return out


def _check_outages(f: FieldDef, rows: list[list[str]], old: list[list[str]]) -> list[list[str]]:
    """New "out of order" rows (#994) name a resource of the source, in its spelling, each one once. Only on a change:
    a stored row whose resource was renamed since does not empty the list."""
    known = {n.casefold(): n for n in f.resources}
    out: list[list[str]] = []
    seen: set[str] = set()
    for row in rows:
        name, note = row[0], row[1]
        if row not in old:
            if known:
                if name.casefold() not in known:
                    raise BoardError("invalid", f"{f.id}: one of {', '.join(f.resources)}")
                name = known[name.casefold()]
            if not name:
                raise BoardError("invalid", f"{f.id}: a name first")
            if len(note) > MAX_OUT_NOTE:
                raise BoardError("invalid", f"{f.id}: a note of at most {MAX_OUT_NOTE} characters")
        if name.casefold() in seen:
            raise BoardError("invalid", f"{f.id}: {name} is marked already (remove that row first)")
        seen.add(name.casefold())
        out.append([name, note])
    return out


def _check_list(f: FieldDef, rows: list[list[str]]) -> list[list[str]]:
    if f.due and len(rows) > D.MAX_ITEMS:
        raise BoardError("full", f"{f.id}: at most {D.MAX_ITEMS} rows", 409)
    if f.numbers:
        if len(rows) > C.MAX_ORDERS:
            raise BoardError("full", f"{f.id}: at most {C.MAX_ORDERS} numbers", 409)
        if len({r[0] for r in rows}) != len(rows):
            raise BoardError("invalid", f"{f.id}: that number is there already")
    if len(rows) > MAX_ROWS:
        raise BoardError("full", f"{f.id}: at most {MAX_ROWS} rows", 409)
    if len(json.dumps(rows, ensure_ascii=False).encode()) > MAX_LIST_BYTES:
        raise BoardError("full", f"{f.id}: at most {MAX_LIST_BYTES // 1024} KiB in one list", 409)
    return rows


def coerce(f: FieldDef, value: Any) -> Any:
    """``value`` as the field holds it; raises ``BoardError`` for one it cannot hold."""
    if value is None or (value == "" and f.type != "list"):
        return empty(f)
    if f.type == "number":
        v = _finite(value)
        if v is None:
            raise BoardError("invalid", f"{f.id}: a number")
        if (f.minimum is not None and v < f.minimum) or (f.maximum is not None and v > f.maximum):
            raise BoardError("invalid", f"{f.id}: a number from {_num(f.minimum)} to {_num(f.maximum)}")
        return _num(v)
    if f.type == "text":
        if not isinstance(value, str):
            raise BoardError("invalid", f"{f.id}: text")
        text = " ".join(clean(value, MAX_IMPORT).split())
        if len(text) > f.max_length:
            raise BoardError("invalid", f"{f.id}: at most {f.max_length} characters")
        return text
    if f.type == "choice":
        if value not in f.choices:
            raise BoardError("invalid", f"{f.id}: one of {', '.join(f.choices)}")
        return value
    if not isinstance(value, (list, tuple)):
        raise BoardError("invalid", f"{f.id}: a list of rows")
    if len(value) > MAX_ROWS:
        raise BoardError("full", f"{f.id}: at most {MAX_ROWS} rows", 409)
    return _check_list(f, [_row(f, r) for r in value])


def parse_lines(f: FieldDef, text: Any) -> tuple[list[list[str]], list[str]]:
    """Pasted or uploaded plain lines or CSV as rows of a list, and what was left out. A list of one column takes each
    line whole; with more columns the separator is a tab, a semicolon or a comma (whichever the first line has, in
    that order) and quotes work as in CSV. A first line that repeats the column names is a header."""
    if f.type != "list":
        raise BoardError("invalid", f"{f.id}: only a list can be filled from lines")
    if not isinstance(text, str):
        raise BoardError("invalid", "text: lines of text")
    if len(text) > MAX_IMPORT:
        raise BoardError("invalid", f"text: at most {MAX_IMPORT // 1024} KiB")
    text = text.lstrip("\ufeff")
    if len(f.columns) == 1:
        raw = [[line] for line in text.splitlines()]
    else:
        first = next((ln for ln in text.splitlines() if ln.strip()), "")
        sep = "\t" if "\t" in first else ";" if ";" in first else ","
        try:
            raw = list(csv.reader(io.StringIO(text), delimiter=sep, skipinitialspace=True))
        except csv.Error as e:
            raise BoardError("invalid", f"text: not readable as CSV ({clean(e, 80)})") from None
    rows: list[list[str]] = []
    notes: list[str] = []
    seen_first = False
    for n, cells in enumerate(raw, 1):
        if not any(c.strip() for c in cells):
            continue
        if not seen_first:
            seen_first = True
            names_ = [c.strip().casefold() for c in cells]
            if names_ and names_ == [c.casefold() for c in f.columns][: max(len(names_), min(2, len(f.columns)))]:
                notes.append(f"line {n}: taken as the header")
                continue
        if len(cells) > len(f.columns):
            notes.append(f"line {n}: {len(cells) - len(f.columns)} cell(s) too many were left out")
            cells = cells[: len(f.columns)]
        if any(len(c) > MAX_CELL for c in cells):
            notes.append(f"line {n}: cut at {MAX_CELL} characters")
        try:
            rows.append(_row(f, cells))
        except BoardError as e:
            why = e.message.partition(": ")[2] if f.times or f.dinner or f.due else "nothing to show"
            notes.append(f"line {n}: {why}, left out")
    if len(notes) > 20:
        notes = notes[:20] + [f"and {len(notes) - 20} more notes"]
    return rows, notes


# ---- the engine -----------------------------------------------------------------------------------------------


class BoardEngine:
    def __init__(self, clock: Callable[[], float] = time.time, *, state: Mapping[str, Any] | None = None,
                 save: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.clock = clock
        self._save = save
        self._defs: dict[str, dict[str, BoardDef]] = {}
        self._state: dict[str, dict[str, Any]] = {
            str(k): {"v": dict(v.get("v") or {}), "u": list(v.get("u") or []), "by": clean(v.get("by", ""), 80),
                     "c": dict(v["c"]) if isinstance(v.get("c"), Mapping) else {},
                     **({"m": dict(v["m"])} if isinstance(v.get("m"), Mapping) else {}),
                     "at": v.get("at") if isinstance(v.get("at"), (int, float)) else None}
            for k, v in (state or {}).items()
            if isinstance(v, Mapping) and isinstance(v.get("v") or {}, Mapping) and isinstance(v.get("u") or [], list)}
        self._wakers: list[Callable[[], None]] = []
        self._posts: dict[str, deque] = {}
        self._listeners: list[Callable[[Any], None]] = []
        self._horned: dict[str, float] = {}  # board -> the clock's period end that has sounded

    # ---- definitions ------------------------------------------------------------------------------------------
    def configure(self, source: str, defs: list[BoardDef]) -> None:
        self._defs[source] = {d.id: d for d in defs}
        gone = [k for k in self._state if k.partition("/")[0] == source and k.partition("/")[2] not in self._defs[source]]
        for k in gone:  # a deleted board takes its values with it
            del self._state[k]
        if gone:
            self._persist()
        self._wake()

    def forget_source(self, source: str) -> None:
        """The source stopped (restart, reload, shutdown): its definitions go, the values stay."""
        self._defs.pop(source, None)

    def rename_source(self, old: str, new: str) -> None:
        if old in self._defs:
            self._defs[new] = {i: replace(d, source=new) for i, d in self._defs.pop(old).items()}
        self._state = {(f"{new}/{k.partition('/')[2]}" if k.partition("/")[0] == old else k): v
                       for k, v in self._state.items()}
        self._persist()

    def add_waker(self, fn: Callable[[], None]) -> None:
        self._wakers.append(fn)

    def remove_waker(self, fn: Callable[[], None]) -> None:
        if fn in self._wakers:
            self._wakers.remove(fn)

    def _wake(self) -> None:
        for fn in list(self._wakers):
            fn()

    def defs(self, source: str | None = None) -> list[BoardDef]:
        return [d for s in sorted(self._defs) if source is None or s == source for d in self._defs[s].values()]

    def get(self, key: Any) -> BoardDef:
        source, _, bid = str(key).partition("/")
        d = self._defs.get(source, {}).get(bid)
        if d is None:
            raise BoardError("unknown_board", f"no board {clean(key, 80)!r}", 404)
        return d

    # ---- reading ----------------------------------------------------------------------------------------------
    def value(self, d: BoardDef, f: FieldDef) -> Any:
        """The stored value, or empty when there is none or it no longer fits the definition."""
        raw = self._state.get(d.key, {}).get("v", {}).get(f.id)
        if f.today and self.clock_state(d).get("day") != self._today(d):
            return empty(f)
        try:
            return coerce(f, raw)
        except BoardError:
            return empty(f)

    def _today(self, d: BoardDef) -> str:
        return datetime.fromtimestamp(self.clock(), ZoneInfo(d.tz)).date().isoformat()

    def values(self, d: BoardDef) -> dict[str, Any]:
        return {f.id: self.value(d, f) for f in d.fields}

    # ---- households (#825): what may leave the server ----------------------------------------------------------
    def privacy(self, d: BoardDef) -> str:
        """The level of a household board: what was chosen on the board, else the source's option."""
        assert d.home is not None
        chosen = self.value(d, d.field_def("privacy"))
        return chosen if chosen in H.LEVELS else d.home.privacy

    def people(self, d: BoardDef) -> tuple[str, ...]:
        """Every name of a household: the options' and the cooks of the dinner list."""
        assert d.home is not None
        cooks = (n for r in self.value(d, d.field_def("dinner")) for n in H.names_in(r[H.NAME_COLUMN]))
        return H.people_of(d.home.people, cooks)

    def public_value(self, d: BoardDef, f: FieldDef) -> Any:
        """``value`` as it may be shown outside the engine (API, MQTT): a household's names follow its privacy."""
        if d.home is not None:
            if f.id == "privacy":
                return self.privacy(d)
            if f.dinner:
                return H.public_rows(self.value(d, f), self.people(d), self.privacy(d))
        return self.value(d, f)

    def turns(self, d: BoardDef) -> list[dict[str, Any]]:
        """Today's turns of a household, names as the privacy allows."""
        assert d.home is not None
        level, people = self.privacy(d), self.people(d)
        today = datetime.fromtimestamp(self.clock(), ZoneInfo(d.tz)).date()
        return [{"task": H.scrub(t.task, people, level), **H.person(who, people, level), "done": done,
                 "swapped": swapped, "every": t.every}
                for t, who, done, swapped in H.turns_on(d.home.turns, today, self.clock_state(d))]

    def _turn_command(self, d: BoardDef, action: str, value: Any, by: str, origin: str) -> bool:
        """``done``: this period's turn of a task is done (again: not done). ``swap``: this period's person changes
        places with the next one's (again: back)."""
        assert d.home is not None
        t = H.find_turn(d.home.turns, value)
        if t is None:
            raise BoardError("invalid", "value: the number or the name of a task")
        today = datetime.fromtimestamp(self.clock(), ZoneInfo(d.tz)).date()
        period = H.period_of(t, today)
        meta = self.clock_state(d)
        key = "done" if action == "done" else "swap"
        marks = dict(meta.get(key) or {})
        if action == "swap":
            marks[t.task] = H.toggle_swap(H.swaps_of(meta, t), period)
        elif marks.get(t.task) == period:
            del marks[t.task]
        else:
            marks[t.task] = period
        self._rate(f"{origin}:{by}")
        self._write(d, {}, by, {"op": "reset", "old": {}, "c": meta}, clock={**meta, key: marks})
        return True

    # ---- due dates (#993) -------------------------------------------------------------------------------------
    def due_rows(self, d: BoardDef) -> list[dict[str, Any]]:
        """Every row as it stands today in the source's time zone: open ones by date, then the done ones."""
        assert d.due is not None
        rows = d.due.rows(self.value(d, d.field_def("items")))
        return D.evaluate(rows, self.clock_state(d).get("done") or {}, date.fromisoformat(self._today(d)))

    def _due_done(self, d: BoardDef, value: Any, by: str, origin: str) -> bool:
        """A row is done: a repeating one moves to its next date (a one-off done already is due again)."""
        assert d.due is not None
        rows = d.due.rows(self.value(d, d.field_def("items")))
        meta = self.clock_state(d)
        marks = meta.get("done") if isinstance(meta.get("done"), Mapping) else {}
        today = date.fromisoformat(self._today(d))
        row = D.find(rows, marks, value, today)
        if row is None:
            raise BoardError("invalid", "value: the name of a row")
        new = D.mark_done(row, marks, today)
        keep = {r.id for r in rows}  # marks of rows that are gone go too
        self._rate(f"{origin}:{by}")
        self._write(d, {}, by, {"op": "reset", "old": {}, "c": meta},
                    clock={**meta, "done": {k: v for k, v in new.items() if k in keep}})
        return True

    def clock_state(self, d: BoardDef) -> dict[str, Any]:
        return dict(self._state.get(d.key, {}).get("c") or {})

    def memory(self, d: BoardDef) -> dict[str, Any]:
        """What a board's source remembers beside the values (the cards a word wall has shown); no undo step."""
        return dict(self._state.get(d.key, {}).get("m") or {})

    def remember(self, d: BoardDef, memory: Mapping[str, Any]) -> None:
        self._state.setdefault(d.key, {"v": {}, "u": [], "by": "", "at": None})["m"] = dict(memory)
        self._persist()

    def scoreboard(self, source: str, board: str = "") -> BoardDef | None:
        """The scoreboard ``board`` of a source ("" = its first one)."""
        return next((d for d in self._defs.get(source, {}).values() if d.score and (not board or d.id == board)), None)

    def counter(self, source: str, board: str = "") -> BoardDef | None:
        """The counter ``board`` of a source ("" = its first one)."""
        return next((d for d in self._defs.get(source, {}).values() if d.counter and (not board or d.id == board)), None)

    def match_running(self, source: str, board: str = "") -> bool:
        d = self.scoreboard(source, board)
        return d is not None and S.running_match(d.score, self.values(d), self.clock_state(d),
                                                 self._state.get(d.key, {}).get("at"), self.clock())

    def row(self, d: BoardDef) -> dict[str, Any]:
        st = self._state.get(d.key, {})
        sb = {} if d.score is None else {"score": {
            "sport": d.score.sport, "rules": asdict(d.score), "clock": self.clock_state(d),
            "last": str((st.get("u") or [{}])[-1].get("t", ""))}}
        if d.counter:
            meta = self.clock_state(d)
            sb = {"counter": {"called": str(meta.get("called") or ""), "since": meta.get("since"),
                              "prefix": d.counter.prefix,
                              "last": str((st.get("u") or [{}])[-1].get("t", ""))}}
        if d.home is not None:
            sb = {"household": {"turns": self.turns(d), "privacy": self.privacy(d)}}
        if d.due is not None:
            sb = {"due": {"rows": self.due_rows(d)}}
        return {**sb, "key": d.key, "source": d.source, "id": d.id, "label": d.label, "kind": d.kind,
                "fields": [{**f.public(), "value": self.public_value(d, f)} for f in d.fields],
                "undo": len(st.get("u") or []), "by": st.get("by", ""), "at": st.get("at")}

    def rows(self, source: str | None = None) -> list[dict[str, Any]]:
        return [self.row(d) for d in self.defs(source)]

    # ---- changing ---------------------------------------------------------------------------------------------
    def _rate(self, origin: str) -> None:
        now = self.clock()
        q = self._posts.setdefault(origin, deque())
        while q and now - q[0] > RATE_WINDOW:
            q.popleft()
        if len(q) >= RATE_COUNT:
            raise BoardError("rate_limited", f"at most {RATE_COUNT} changes a minute from one origin; try again in "
                                             f"{int(RATE_WINDOW - (now - q[0])) + 1} s", 429)
        q.append(now)
        if len(self._posts) > 200:
            for k in [k for k, d in self._posts.items() if not d or now - d[-1] > RATE_WINDOW]:
                self._posts.pop(k, None)

    def command(self, key: str, action: str, field_id: str | None = None, value: Any = None, *,
                by: str = "", origin: str = "api") -> dict[str, Any]:
        """One change. ``changed`` is False (and nothing is recorded) when there was nothing to change."""
        d = self.get(key)
        if action not in ACTIONS:
            raise BoardError("invalid", "action: " + ", ".join(ACTIONS))
        if action in ("clock", "next_period"):
            if d.score is None:
                raise BoardError("invalid", f"{action}: only a scoreboard has it")
            changed = (self._clock_command(d, value, by, origin) if action == "clock"
                       else self._next_period(d, by, origin))
            return {"key": d.key, "action": action, "field": None, "changed": changed, "value": None}
        if action in C.ACTIONS:
            if not d.counter:
                raise BoardError("invalid", f"{action}: only a counter has it")
            n = self._counter_command(d, action, value, by, origin)
            return {"key": d.key, "action": action, "field": None, "changed": n is not None, "value": n}
        if action == "done" and d.due is not None:
            return {"key": d.key, "action": action, "field": None, "changed": self._due_done(d, value, by, origin),
                    "value": None}
        if action in ("done", "swap"):
            if d.home is None:
                raise BoardError("invalid", f"{action}: only a household has it")
            return {"key": d.key, "action": action, "field": None,
                    "changed": self._turn_command(d, action, value, by, origin), "value": None}
        entry: dict[str, Any]
        updates: dict[str, Any]
        f: FieldDef | None = None
        if action == "undo":
            return self._undo(d, by, origin)
        if action == "reset":
            old = {x.id: self.value(d, x) for x in d.fields}
            old = {k: v for k, v in old.items() if v not in (None, "", [])}
            if d.score is not None:  # the names and colours stay
                old = {k: v for k, v in old.items() if k not in S.KEPT_ON_RESET}
            if d.counter:  # the specials and hours stay
                old = {k: v for k, v in old.items() if k not in C.KEPT_ON_RESET}
            if d.kind == "schoolday":  # the pasted timetable stays: reset is "today as timetabled"
                from ttywall.core.schoolday import KEPT_ON_RESET

                old = {k: v for k, v in old.items() if k not in KEPT_ON_RESET}
            if d.home is not None:
                old = {k: v for k, v in old.items() if k not in H.KEPT_ON_RESET}
            if d.due is not None:  # the imported list stays: reset is "the original dates again"
                old = {}
            updates, entry = {k: None for k in old}, {"op": "reset", "old": old}
        else:
            f = d.field_def(field_id)
            cur = self.value(d, f)
            if action in ("set", "clear"):
                new = coerce(f, value) if action == "set" else empty(f)
                if f.outages:
                    new = _check_outages(f, new, cur)
                updates, entry = {f.id: new} if new != cur else {}, {"op": "set", "f": f.id, "old": cur}
            elif action in ("add", "remove"):
                if f.type != "list":
                    raise BoardError("invalid", f"{f.id}: {action} works on a list")
                if action == "add":
                    new = _check_list(f, [*cur, _row(f, value)])
                    if f.outages:
                        new = _check_outages(f, new, cur)
                    updates, entry = {f.id: new}, {"op": "unadd", "f": f.id, "i": len(cur)}
                else:
                    if f.dinner and isinstance(value, list) and value not in cur:
                        shown = self.public_value(d, f)  # the row as the board shows it, names reduced
                        value = cur[shown.index(value)] if value in shown else value
                    i = self._index(f, cur, value)
                    if i is None:
                        updates, entry = {}, {}
                    else:
                        updates = {f.id: cur[:i] + cur[i + 1:]}
                        entry = {"op": "unremove", "f": f.id, "i": i, "row": cur[i]}
            else:
                new = self._step(f, cur, action, value)
                updates, entry = {f.id: new} if new != cur else {}, {"op": "set", "f": f.id, "old": cur}
        clock = None
        if d.home is not None or d.due is not None:
            if action == "reset" and self.clock_state(d):  # done and swapped marks go
                clock, entry = {}, {**entry, "c": self.clock_state(d)}
            elif f is not None and f.id == "privacy":
                entry = None  # "undo" never shows a hidden name again
        if d.score is not None:
            if action == "reset":
                if self.clock_state(d):
                    clock, entry = {}, {**entry, "c": self.clock_state(d), "t": "Reset"}
                else:
                    entry = {**entry, "t": "Reset"}
            elif updates and f is not None:
                updates, entry = self._score_entry(d, f, cur, updates, entry)
        if d.counter:
            if action == "reset":
                if self.clock_state(d):  # numbering starts again
                    clock, entry = {}, {**entry, "c": self.clock_state(d)}
                entry = {**entry, "t": "Reset"}
            elif updates and f is not None:
                updates, entry, clock = self._counter_entry(d, updates, entry, f)
        if updates or clock is not None:
            self._rate(f"{origin}:{by}")
            arrived = bool(d.counter) and bool(set(C.numbers(updates.get("ready")))
                                                - set(C.numbers(self.value(d, d.field_def("ready")))))
            self._write(d, updates, by, entry, clock=clock)
            if arrived:
                self._ring(d)
            return {"key": d.key, "action": action, "field": f.id if f else None, "changed": True,
                    "value": self.public_value(d, f) if f else None}
        return {"key": d.key, "action": action, "field": f.id if f else None, "changed": bool(updates),
                "value": self.public_value(d, f) if f else None}

    @staticmethod
    def _index(f: FieldDef, rows: list[list[str]], value: Any) -> int | None:
        """``value``: None = the last row, an int = its position (from 0), a string = the first row that starts so, a
        list of cells = the first row that is exactly this (safe when somebody else may have changed the list)."""
        if value is None:
            return len(rows) - 1 if rows else None
        if isinstance(value, int) and not isinstance(value, bool):
            if not 0 <= value < len(rows):
                raise BoardError("invalid", f"{f.id}: no row {value}")
            return value
        if isinstance(value, str):
            hit = next((i for i, r in enumerate(rows) if r and r[0] == value), None)
            if hit is None:
                raise BoardError("invalid", f"{f.id}: no such row")
            return hit
        if isinstance(value, list):
            if value not in rows:
                raise BoardError("gone", f"{f.id}: that row is no longer in the list", 409)
            return rows.index(value)
        raise BoardError("invalid", f"{f.id}: a row number, the first cell of a row or the whole row")

    @staticmethod
    def _step(f: FieldDef, cur: Any, action: str, value: Any) -> Any:
        if f.type == "choice":
            d = 1 if action in ("inc", "next") else -1
            if cur not in f.choices:
                return f.choices[0 if d > 0 else -1]
            return f.choices[(f.choices.index(cur) + d) % len(f.choices)]
        if f.type != "number" or action in ("next", "prev"):
            raise BoardError("invalid", f"{f.id}: {action} does not work on a {f.type}")
        by = f.step if value is None else _finite(value)
        if by is None:
            raise BoardError("invalid", f"{f.id}: a number to add")
        v = (cur if cur is not None else 0) + (by if action == "inc" else -by)
        if f.minimum is not None:
            v = max(v, f.minimum)
        if f.maximum is not None:
            v = min(v, f.maximum)
        return _num(max(-MAX_NUMBER, min(MAX_NUMBER, v)))

    # ---- counters (#818) ----------------------------------------------------------------------------------------
    def _counter_entry(self, d: BoardDef, updates: Mapping[str, Any], entry: Mapping[str, Any],
                       f: FieldDef) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
        """One undo step for a change of a counter's field, with what goes along: a number added to one list leaves
        the other, and the newest ready number and the last one given out are remembered."""
        out, old = dict(updates), {f.id: self.value(d, f)}
        clock = None
        if f.numbers:
            meta = self.clock_state(d)
            before = set(C.numbers(old[f.id]))
            added = [n for n in C.numbers(out[f.id]) if n not in before]
            if added:
                other = d.field_def("preparing" if f.id == "ready" else "ready")
                cur = self.value(d, other)
                left = [r for r in cur if r[0] not in added]
                if left != cur:
                    old[other.id], out[other.id] = cur, left
                if f.id == "ready":
                    meta = self._arrived(d, meta, added)
                seen = C.numbers(self.value(d, d.field_def("preparing"))) + C.numbers(self.value(d, d.field_def("ready")))
                if f.id == "preparing" or not set(added) <= set(seen):
                    meta = {**meta, "last": added[-1]}
                clock = meta
        step = {"op": "reset", "old": old, "t": f"{f.label} changed", "f": entry.get("f", f.id)}
        if clock is not None:
            step["c"] = self.clock_state(d)
        return out, step, clock

    def _counter_command(self, d: BoardDef, action: str, value: Any, by: str, origin: str) -> str | None:
        """``order``: a number starts being prepared (no value: the next one). ``call``: a number is ready (no value:
        the one waiting longest). ``collect``: it leaves the board (no value: the one ready longest). Returns the number,
        or None when there was nothing to do."""
        preparing_f, ready_f = d.field_def("preparing"), d.field_def("ready")
        preparing, ready = self.value(d, preparing_f), self.value(d, ready_f)
        waiting, done = C.numbers(preparing), C.numbers(ready)
        meta = self.clock_state(d)
        if value is None or value == "":
            if action == "order":
                n = C.next_number(meta.get("last"), waiting + done)
            else:
                source = waiting if action == "call" else done
                if not source:
                    return None
                n = source[0]
        else:
            n = C.number(value)
            if n is None:
                raise BoardError("invalid", f"value: an order number from 1 to {C.MAX_NUMBER}, never a name")
        clock: dict[str, Any] | None = None
        updates: dict[str, Any] = {}
        if action == "order":
            if n in waiting or n in done:
                raise BoardError("invalid", f"number {n} is on the board already", 409)
            updates["preparing"] = _check_list(preparing_f, [*preparing, [n]])
            clock, text = {**meta, "last": n}, f"Order {n}"
        elif action == "call":
            if n in done:
                return None
            if n in waiting:
                updates["preparing"] = [r for r in preparing if r[0] != n]
            # a full list loses the number that has waited longest
            updates["ready"] = [*ready, [n]][-C.MAX_ORDERS:]
            clock = self._arrived(d, meta, [n])
            if n not in waiting:
                clock["last"] = n
            text = f"Number {n} ready"
        else:
            if n in done:
                updates["ready"] = [r for r in ready if r[0] != n]
            elif n in waiting:
                updates["preparing"] = [r for r in preparing if r[0] != n]
            else:
                raise BoardError("gone", f"number {n} is not on the board", 409)
            text = f"Number {n} collected"
        old = {k: self.value(d, d.field_def(k)) for k in updates}
        entry: dict[str, Any] = {"op": "reset", "old": old, "t": text}
        if clock is not None:
            entry["c"] = meta
        self._rate(f"{origin}:{by}")
        self._write(d, updates, by, entry, clock=clock)
        if action == "call":
            self._ring(d)
        return n

    def _arrived(self, d: BoardDef, meta: Mapping[str, Any], added: list[str]) -> dict[str, Any]:
        """``meta`` with ``added`` as ready since now (the times are what ``ready_keep_minutes`` counts). Only numbers
        still on the board keep their time: the state is saved with every change and copied into the undo steps."""
        now, ready = self.clock(), set(C.numbers(self.value(d, d.field_def("ready"))))
        at = {n: t for n, t in (meta.get("at") or {}).items() if n in ready}
        return {**meta, "called": added[-1], "since": now, "at": {**at, **{n: now for n in added}}}

    def _ring(self, d: BoardDef) -> None:
        if d.counter and d.counter.bell:
            self._emit(d)

    def _expire(self, d: BoardDef, now: float) -> None:
        """Ready numbers older than ``ready_keep_minutes`` leave by themselves (no undo step: they would only leave
        again)."""
        at = self.clock_state(d).get("at") or {}
        cur = self.value(d, d.field_def("ready"))
        left = [r for r in cur if not (isinstance(at.get(r[0]), (int, float)) and now - at[r[0]] >= d.counter.keep)]
        if left != cur:
            self._write(d, {"ready": left}, "", None)

    # ---- scoreboards (#813) -------------------------------------------------------------------------------------
    def _score_entry(self, d: BoardDef, f: FieldDef, cur: Any, updates: Mapping[str, Any],
                     entry: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """One undo step for a change of a scoreboard field, with what goes along (a rally point moves the serve) and
        the words of it."""
        assert d.score is not None
        out, old = dict(updates), {f.id: cur}
        new = out.get(f.id, cur)
        side, _, what = f.id.partition("_")
        if d.score.rally and what == "score" and (new or 0) > (cur or 0):
            serving = d.field_def("serving")
            if self.value(d, serving) != side:
                old["serving"], out["serving"] = self.value(d, serving), side
        after = {**self.values(d), **out}
        text = S.describe_change(d.score, after, f.id, cur, new, S.clock_at(d.score, self.clock_state(d), self.clock()))
        return out, {"op": "reset", "old": old, "t": text, "f": entry.get("f", f.id)}

    def _clock_command(self, d: BoardDef, value: Any, by: str, origin: str) -> bool:
        r, now = d.score, self.clock()
        assert r is not None
        if r.clock == "none":
            raise BoardError("invalid", "this scoreboard has no clock")
        stored = self.clock_state(d)
        face = S.clock_at(r, stored, now)
        assert face is not None
        what = str(value or "toggle")
        entry = None
        if what == "toggle":
            what = "stop" if face.state == "running" else "start"
        if what == "start":
            if face.state == "ended":
                raise BoardError("invalid", f"the time is up: set the clock, or go to the next {r.period.lower()}")
            new = S.stopwatch(stored, "start", now)
        elif what == "stop":
            new = S.stopwatch(stored, "pause", now)
            if face.state == "ended":
                new = stored
        elif what == "reset":
            new, entry = {}, {"op": "reset", "old": {}, "c": stored, "t": f"Clock reset (was {face.text})"}
        else:
            try:
                seconds = T.parse_seconds(what if ":" in what else float(what))
            except ValueError:
                raise BoardError("invalid", "value: " + ", ".join(CLOCK_ACTIONS) + " or a time like 07:30") from None
            new = S.set_clock(r, stored, seconds, now)
            entry = {"op": "reset", "old": {}, "c": stored, "t": f"Clock set (was {face.text})"}
        if new == stored:
            return False
        self._rate(f"{origin}:{by}")
        self._write(d, {}, by, entry, clock=new)
        return True

    def _next_period(self, d: BoardDef, by: str, origin: str) -> bool:
        r, now = d.score, self.clock()
        assert r is not None
        values = self.values(d)
        stored = self.clock_state(d)
        face = S.clock_at(r, stored, now)
        if face is not None and face.state == "running":
            raise BoardError("invalid", "stop the clock first")
        home, away = S.num(values, "home_score"), S.num(values, "away_score")
        period = S.period_of(values)
        done = [[str(a), str(b)] for a, b in S.history(values)]
        updates: dict[str, Any] = {}
        clock: dict[str, Any] | None = None
        if r.sets:
            if S.winner(r, values):
                raise BoardError("invalid", "the match is over: reset for a new one")
            if home == away:
                raise BoardError("invalid", f"the {r.period.lower()} is level")
            side = "home" if home > away else "away"
            updates[f"{side}_sets"] = S.num(values, f"{side}_sets") + 1
            updates["history"] = [*done, [str(home), str(away)]]
            text = f"{r.period} {period} to {S.name_of(values, side)}  {home} : {away}"
            if updates[f"{side}_sets"] < r.need:  # the match goes on: the points start again
                updates.update(home_score=None, away_score=None, period=period + 1)
                if r.timeouts:
                    updates.update(home_timeouts=None, away_timeouts=None)
        else:
            _n, a, b, _cur = S.results(r, values)[-1]
            updates["history"] = [*done, [str(a), str(b)]]
            updates["period"] = period + 1
            if r.fouls:
                updates.update(home_fouls=None, away_fouls=None)
            if stored:
                clock = {}
            text = f"{r.period} {period} ended  {home} : {away}"
        if len(updates["history"]) > 40:
            raise BoardError("full", "at most 40 periods", 409)
        old = {k: self.value(d, d.field_def(k)) for k in updates}
        entry: dict[str, Any] = {"op": "reset", "old": old, "t": text}
        if clock is not None:
            entry["c"] = stored
        self._rate(f"{origin}:{by}")
        self._write(d, updates, by, entry, clock=clock)
        return True

    def add_listener(self, fn: Callable[[Any], None]) -> None:
        """``fn(timers.Event)`` when a period's time is up on a board with ``horn``, or a number becomes ready on a counter
        with ``bell`` (the display bell, #135)."""
        self._listeners.append(fn)

    def next_end(self, source: str) -> float | None:
        """Seconds until the first running clock of ``source`` reaches its period's end (None: none)."""
        out: list[float] = []
        for d in self._defs.get(source, {}).values():
            stored = self.clock_state(d)
            if d.score and d.score.clock != "none" and stored.get("state") == "running":
                left = d.score.length - S.elapsed(stored, self.clock())
                if left > 0 or (d.score.clock == "down" or self._crosses(d.score, stored)) \
                        and self._horned.get(d.key) != stored.get("since"):
                    out.append(max(0.0, left))
        return min(out) if out else None

    def running(self, source: str) -> bool:
        return any(d.score is not None and d.score.clock != "none" and self.clock_state(d).get("state") == "running"
                   for d in self._defs.get(source, {}).values())

    @staticmethod
    def _crosses(r: S.Rules, stored: Mapping[str, Any]) -> bool:
        """The clock was started before its period's end: a start in stoppage time does not sound the horn again."""
        return float(stored.get("accum") or 0.0) < r.length

    def tick(self, source: str) -> None:
        """A clock that reached its end: a count-down stops there, and the horn sounds once."""
        now = self.clock()
        for d in list(self._defs.get(source, {}).values()):
            if d.counter and d.counter.keep:
                self._expire(d, now)
            r, stored = d.score, self.clock_state(d)
            if r is None or r.clock == "none" or stored.get("state") != "running":
                continue
            left = r.length - S.elapsed(stored, now)
            if left > 0 or self._horned.get(d.key) == stored.get("since"):
                continue
            self._horned[d.key] = stored.get("since")
            if r.clock == "down":
                self._state[d.key]["c"] = {"state": "paused", "since": None, "accum": r.length}
                self._persist()
                self._wake()
            if r.horn and left > -T.LATE_EVENT and self._crosses(r, stored):
                self._emit(d)

    def bell(self, key: str) -> None:
        """Ring the display bell for a board (the school bell, #822)."""
        self._emit(self.get(key))

    def _emit(self, d: BoardDef) -> None:
        ev = T.Event(d.key, d.source, d.id, d.label, "timer", self.clock(), bell=True)
        for fn in list(self._listeners):
            fn(ev)

    def _write(self, d: BoardDef, updates: Mapping[str, Any], by: str, entry: Mapping[str, Any] | None, *,
               clock: Mapping[str, Any] | None = None, stamp: bool = True) -> None:
        st = self._state.setdefault(d.key, {"v": {}, "u": [], "by": "", "at": None})
        if clock is not None:
            st["c"] = dict(clock)
        today = {f.id for f in d.fields if f.today}
        if stamp and today & set(updates):  # a value for today: what is left of another day goes
            day, meta = self._today(d), dict(st.get("c") or {})
            if meta.get("day") != day:
                for k in today - set(updates):
                    st["v"].pop(k, None)
                if entry is not None:
                    entry = {**entry, "c": meta}
                st["c"] = {**meta, "day": day}
        for k, v in updates.items():
            if v in (None, "", []):
                st["v"].pop(k, None)
            else:
                st["v"][k] = v
        if entry is not None:
            u = [*st["u"], dict(entry)][-UNDO_STEPS:]
            while len(u) > UNDO_MIN and len(json.dumps(u)) > UNDO_BYTES:
                u.pop(0)
            st["u"] = u
        st["by"], st["at"] = clean(by, 80), self.clock()
        self._persist()
        self._wake()

    def _undo(self, d: BoardDef, by: str, origin: str) -> dict[str, Any]:
        st = self._state.get(d.key)
        if not st or not st["u"]:
            raise BoardError("nothing_to_undo", "nothing to undo", 409)
        self._rate(f"{origin}:{by}")
        updates: dict[str, Any] = {}
        entry = st["u"].pop()
        try:
            if entry["op"] == "reset":
                for fid, old in entry["old"].items():
                    updates[fid] = coerce(d.field_def(fid), old)
                if "c" in entry:
                    st["c"] = dict(entry["c"])
            else:
                if "c" in entry:  # the first change of a day (#822)
                    st["c"] = dict(entry["c"])
                f = d.field_def(entry["f"])
                if entry["op"] == "set":
                    updates[f.id] = coerce(f, entry["old"])
                else:
                    rows = [list(r) for r in self.value(d, f)]
                    i = int(entry["i"])
                    if entry["op"] == "unadd":
                        del rows[i]
                    else:
                        rows.insert(i, _row(f, entry["row"]))
                    updates[f.id] = rows
        except (BoardError, KeyError, IndexError, TypeError, ValueError, AttributeError):
            self._persist()  # the definition changed under this step: it is dropped
            self._wake()
            raise BoardError("nothing_to_undo", "that change no longer fits the board; it was dropped", 409) from None
        self._write(d, updates, by, None, stamp=False)
        return {"key": d.key, "action": "undo", "field": entry.get("f"), "changed": True, "value": None}

    def import_rows(self, key: str, field_id: str, text: Any, *, mode: str = "replace", dry_run: bool = True,
                    by: str = "", origin: str = "api") -> dict[str, Any]:
        """Fill a list from lines or CSV; ``dry_run`` only says what would happen. One step to undo."""
        d = self.get(key)
        f = d.field_def(field_id)
        if mode not in ("replace", "append"):
            raise BoardError("invalid", "mode: replace or append")
        rows, notes = parse_lines(f, text)
        cur = self.value(d, f)
        new = _check_list(f, [*cur, *rows] if mode == "append" else rows)
        if not rows:
            raise BoardError("invalid", "text: no rows found")
        changed = new != cur
        if not dry_run and changed:
            self._rate(f"{origin}:{by}")
            entry = {"op": "set", "f": f.id, "old": cur}
            if d.score is not None:
                entry["t"] = f"{f.label} changed"
            updates, clock = {f.id: new}, None
            if d.counter:
                updates, entry, clock = self._counter_entry(d, updates, entry, f)
            self._write(d, updates, by, entry, clock=clock)
        return {"key": d.key, "field": f.id, "columns": list(f.columns),
                "rows": H.public_rows(rows[:50], self.people(d), self.privacy(d)) if f.dinner else rows[:50],
                "read": len(rows),
                "before": len(cur), "after": len(new), "notes": notes, "dry_run": dry_run,
                "changed": changed and not dry_run}

    def _persist(self) -> None:
        if self._save is not None:
            self._save({k: v for k, v in self._state.items() if v["v"] or v["u"] or v.get("c") or v.get("m")})


_ENGINE: BoardEngine | None = None


def install(engine: BoardEngine | None) -> None:
    global _ENGINE
    _ENGINE = engine


def engine() -> BoardEngine:
    """The installed engine; an in-memory one (nothing saved) until the application installs its own."""
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = BoardEngine()
    return _ENGINE
