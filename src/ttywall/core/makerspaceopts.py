"""Options of the makerspace page (#823): ``graphics: {scene: makerspace, source, title, subtitle, welcome, machines,
calendar, printer, tz, hour_format, alerts}``, and the machine rows the page and the core ``machines`` box share.
Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping, NamedTuple

HOUR_FORMATS = ("inherit", "24h", "12h")
MAX_MACHINES = 24
FREE_VALUES = "free, idle, off, finished, cancelled, false, 0"
BUSY_VALUES = "in use, busy, on, printing, paused, true, 1"
OUT_VALUES = "out of order, error, shutdown, broken"


def _text(title: str, n: int, description: str = "") -> dict[str, Any]:
    d = {"type": "string", "maxLength": n, "title": title}
    return {**d, "description": description} if description else d


ROW_PROPERTIES: dict[str, Any] = {
    "name": {**_text("Name", 40, "Of the machine. Never a person's name"), "minLength": 1},
    "source": {**_text("Source", 64, "Id of the source that knows its state"), "minLength": 1},
    "fact": _text("Fact", 200, "A fact of the source, such as state (3D printer) or entity/switch.laser/state"),
    "item": _text("Item", 200, "Or an item of the source, such as topic/shed/lathe"),
    "room": _text("Booked room", 40, "Or a room of a rooms source: in use while it is booked"),
    "free": _text("Values: free", 200, f"Comma separated (empty: {FREE_VALUES})"),
    "busy": _text("Values: in use", 200, f"Comma separated (empty: {BUSY_VALUES})"),
    "out": _text("Values: out of order", 200, f"Comma separated (empty: {OUT_VALUES})"),
    "note": _text("Note when out of order", 60),
    "note_fact": _text("Note from a fact", 200, "A fact of the same source whose text is shown under the name"),
    "note_item": _text("Note from an item", 200),
}
ROWS_SCHEMA: dict[str, Any] = {
    "type": "array", "maxItems": MAX_MACHINES, "title": "Machines",
    "items": {"type": "object", "additionalProperties": False, "required": ["name", "source"],
              "properties": ROW_PROPERTIES},
}


class Row(NamedTuple):
    name: str
    source: str
    fact: str = ""
    item: str = ""
    room: str = ""
    free: str = ""
    busy: str = ""
    out: str = ""
    note: str = ""
    note_fact: str = ""
    note_item: str = ""


def rows(raw: Any, where: str = "machines") -> tuple[Row, ...]:
    """The machine rows, checked. ``ValueError`` with the row's path."""
    if raw is None or raw == "":
        return ()
    if not isinstance(raw, (list, tuple)) or len(raw) > MAX_MACHINES:
        raise ValueError(f"{where}: a list of at most {MAX_MACHINES} machines")
    out = []
    for n, r in enumerate(raw):
        at = f"{where}.{n}"
        if isinstance(r, Row):
            r = r._asdict()
        if not isinstance(r, Mapping):
            raise ValueError(f"{at}: a mapping with name and source")
        unknown = sorted(set(map(str, r)) - set(Row._fields))
        if unknown:
            raise ValueError(f"{at}: unknown option {', '.join(unknown)}")
        got = {}
        for key, value in r.items():
            limit = ROW_PROPERTIES[key]["maxLength"]
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError(f"{at}.{key}: text of at most {limit} characters (quote on, off, 0 and 1 in YAML)")
            got[key] = value.strip()
        if not got.get("name") or not got.get("source"):
            raise ValueError(f"{at}: name and source are needed")
        if sum(1 for k in ("fact", "item", "room") if got.get(k)) != 1:
            raise ValueError(f"{at}: exactly one of fact, item or room")
        out.append(Row(**got))
    return tuple(out)


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a spaceapi source")
    texts = {}
    for key, limit in (("title", 40), ("subtitle", 40), ("welcome", 90), ("calendar", 64), ("printer", 64)):
        v = g.get(key, "")
        if not isinstance(v, str) or len(v) > limit:
            raise ValueError(f"{where}.{key}: at most {limit} characters")
        texts[key] = " ".join(v.split())
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or ""
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    return {"source": src.strip(), "tz": tz, "hour_format": hf, "alerts": bool(g.get("alerts", True)),
            "machines": rows(g.get("machines"), f"{where}.machines"), **texts}


def text_boxes(o: Mapping[str, Any]) -> list[tuple[str, str, int, int, int, int, dict[str, Any]]]:
    """The text version: ``(source id or "" for a core widget, widget, x, y, w, h, options)``."""
    src, machines = o["source"], o.get("machines") or ()
    top = 8 if o.get("printer") else 12
    out = [(src, "state", 0, 0, 5 if machines else 12, 7, {})]
    if machines:
        out.append(("", "machines", 5, 0, 7, 7,
                    {"rows": [{k: v for k, v in r._asdict().items() if v} for r in machines]}))
    if o.get("calendar"):
        out.append((o["calendar"], "agenda", 0, 7, top, 5, {}))
    else:
        out.append((src, "events", 0, 7, top, 5, {}))
    if o.get("printer"):
        out.append((o["printer"], "job", 8, 7, 4, 5, {}))
    return out
