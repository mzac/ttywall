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
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from ttywall.core.messages import clean

TYPES = ("number", "text", "choice", "list")
ACTIONS = ("set", "inc", "dec", "next", "prev", "clear", "add", "remove", "reset", "undo")
BOARD_ACTIONS = ("reset", "undo")  # the ones without a field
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
    fields = [make_field(f) for f in raw_fields]
    if not 1 <= len(fields) <= MAX_FIELDS:
        raise ValueError(f"{bid}: a board has 1 to {MAX_FIELDS} fields")
    if len({f.id for f in fields}) != len(fields):
        raise ValueError(f"{bid}: duplicate-field")
    if {f.id for f in fields} & set(BOARD_ACTIONS):  # "undo" and "reset" are commands of the board (MQTT topics)
        raise ValueError(f"{bid}: a field cannot be called undo or reset")
    return BoardDef(source, bid, clean(raw.get("label") or bid, 60) or bid,
                    clean(raw.get("kind") or "generic", 30) or "generic", tuple(fields))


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


def _row(f: FieldDef, raw: Any) -> list[str]:
    """A list row: a list of cells, or one string (the first column)."""
    cells = [raw] if isinstance(raw, (str, int, float)) and not isinstance(raw, bool) else raw
    if not isinstance(cells, (list, tuple)) or any(isinstance(c, bool) or not isinstance(c, (str, int, float, type(None)))
                                                   for c in cells):
        raise BoardError("invalid", f"{f.id}: a row is a list of cells")
    if len(cells) > len(f.columns):
        raise BoardError("invalid", f"{f.id}: a row has at most {len(f.columns)} cell(s)")
    out = [clean("" if c is None else c, MAX_CELL) for c in cells]
    out += [""] * (len(f.columns) - len(out))
    if not any(out):
        raise BoardError("invalid", f"{f.id}: an empty row")
    return out


def _check_list(f: FieldDef, rows: list[list[str]]) -> list[list[str]]:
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
            if [c.strip().casefold() for c in cells] == [c.casefold() for c in f.columns]:
                notes.append(f"line {n}: taken as the header")
                continue
        if len(cells) > len(f.columns):
            notes.append(f"line {n}: {len(cells) - len(f.columns)} cell(s) too many were left out")
            cells = cells[: len(f.columns)]
        if any(len(c) > MAX_CELL for c in cells):
            notes.append(f"line {n}: cut at {MAX_CELL} characters")
        try:
            rows.append(_row(f, cells))
        except BoardError:
            notes.append(f"line {n}: nothing to show, left out")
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
                     "at": v.get("at") if isinstance(v.get("at"), (int, float)) else None}
            for k, v in (state or {}).items()
            if isinstance(v, Mapping) and isinstance(v.get("v") or {}, Mapping) and isinstance(v.get("u") or [], list)}
        self._wakers: list[Callable[[], None]] = []
        self._posts: dict[str, deque] = {}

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
            self._defs[new] = {i: BoardDef(new, d.id, d.label, d.kind, d.fields) for i, d in self._defs.pop(old).items()}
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
        try:
            return coerce(f, raw)
        except BoardError:
            return empty(f)

    def row(self, d: BoardDef) -> dict[str, Any]:
        st = self._state.get(d.key, {})
        return {"key": d.key, "source": d.source, "id": d.id, "label": d.label, "kind": d.kind,
                "fields": [{**f.public(), "value": self.value(d, f)} for f in d.fields],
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
        entry: dict[str, Any]
        updates: dict[str, Any]
        f: FieldDef | None = None
        if action == "undo":
            return self._undo(d, by, origin)
        if action == "reset":
            old = {x.id: self.value(d, x) for x in d.fields}
            old = {k: v for k, v in old.items() if v not in (None, "", [])}
            updates, entry = {k: None for k in old}, {"op": "reset", "old": old}
        else:
            f = d.field_def(field_id)
            cur = self.value(d, f)
            if action in ("set", "clear"):
                new = coerce(f, value) if action == "set" else empty(f)
                updates, entry = {f.id: new} if new != cur else {}, {"op": "set", "f": f.id, "old": cur}
            elif action in ("add", "remove"):
                if f.type != "list":
                    raise BoardError("invalid", f"{f.id}: {action} works on a list")
                if action == "add":
                    new = _check_list(f, [*cur, _row(f, value)])
                    updates, entry = {f.id: new}, {"op": "unadd", "f": f.id, "i": len(cur)}
                else:
                    i = self._index(f, cur, value)
                    if i is None:
                        updates, entry = {}, {}
                    else:
                        updates = {f.id: cur[:i] + cur[i + 1:]}
                        entry = {"op": "unremove", "f": f.id, "i": i, "row": cur[i]}
            else:
                new = self._step(f, cur, action, value)
                updates, entry = {f.id: new} if new != cur else {}, {"op": "set", "f": f.id, "old": cur}
        if updates:
            self._rate(f"{origin}:{by}")
            self._write(d, updates, by, entry)
        return {"key": d.key, "action": action, "field": f.id if f else None, "changed": bool(updates),
                "value": self.value(d, f) if f else None}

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

    def _write(self, d: BoardDef, updates: Mapping[str, Any], by: str, entry: Mapping[str, Any] | None) -> None:
        st = self._state.setdefault(d.key, {"v": {}, "u": [], "by": "", "at": None})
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
            else:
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
        self._write(d, updates, by, None)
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
            self._write(d, {f.id: new}, by, {"op": "set", "f": f.id, "old": cur})
        return {"key": d.key, "field": f.id, "columns": list(f.columns), "rows": rows[:50], "read": len(rows),
                "before": len(cur), "after": len(new), "notes": notes, "dry_run": dry_run,
                "changed": changed and not dry_run}

    def _persist(self) -> None:
        if self._save is not None:
            self._save({k: v for k, v in self._state.items() if v["v"] or v["u"]})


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
