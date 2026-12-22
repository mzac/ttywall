"""Shared by the sources that publish time series from a query (``promql`` range queries, ``influxdb``; #319):
the ``name | options | query`` lines, and what one series becomes (a ``Series``, a fact, an item)."""

from __future__ import annotations

import re
from statistics import median
from typing import Any, Iterable

from ttywall.plugin_api import Item, Series, Severity
from ttywall.plugins._common import fmt_num, parse_options, threshold_severity

SERIES_NAME_RE = r"^[a-z][a-z0-9_]{0,39}(\.[a-z0-9_]{1,30})?$"
LINE_PATTERN = r"^\s*[a-z][a-z0-9_]{0,39}(\.[a-z0-9_]{1,30})?\s*\|[^|]*\|\s*\S"
MAX_GRAPHS = 16
MAX_POINTS = 2000       # the store keeps this many points of one series
RESERVED = ("queries", "queries_failed")
OPTIONS: dict[str, Any] = {"title": str, "unit": str, "scale": float, "warn": float, "crit": float,
                           "dir": ("above", "below"), "empty": ("ok", "info", "warn", "crit")}


def parse_graphs(lines: Any) -> list[dict[str, Any]]:
    """``name | key=value ... | query`` per line (the query is the rest of the line, so it may contain ``|``)."""
    out: list[dict[str, Any]] = []
    for n, line in enumerate(lines or [], 1):
        where = f"graphs line {n}"
        parts = str(line).split("|", 2)
        if len(parts) != 3 or not parts[2].strip():
            raise ValueError(f"{where}: expected 'name | options | query'")
        name = parts[0].strip()
        if not re.match(SERIES_NAME_RE, name):
            raise ValueError(f"{where}: the name must be lowercase letters, digits and _ (one dot allowed, e.g. wan.rx)")
        if name in RESERVED or any(g["name"] == name for g in out):
            raise ValueError(f"{where}: the name {name!r} is reserved or used twice")
        o = parse_options(parts[1], OPTIONS, where)
        out.append({"name": name, "query": parts[2].strip(), "title": o.get("title"), "unit": o.get("unit", ""),
                    "scale": o.get("scale", 1.0), "warn": o.get("warn"), "crit": o.get("crit"),
                    "direction": o.get("dir", "above"), "on_empty": o.get("empty", "ok")})
    if len(out) > MAX_GRAPHS:
        raise ValueError(f"graphs: at most {MAX_GRAPHS} lines")
    return out


def fmt_value(v: float, unit: str) -> str:
    """``fmt_num`` with a k/M/G/T prefix from 10000 on (a link rate reads "70 Mbit/s", not "7e+07 bit/s")."""
    for factor, prefix in ((1e12, "T"), (1e9, "G"), (1e6, "M"), (1e3, "k")):
        if abs(v) >= max(factor, 1e4):
            return f"{fmt_num(v / factor)} {prefix}{unit}".rstrip()
    return fmt_num(v, unit)


def outdated(points: tuple[tuple[float, float], ...], now: float) -> bool:
    """Did the series stop? Its newest point is older than three times its usual spacing (and than 15 minutes). One
    point alone has no spacing and counts as current."""
    if len(points) < 2:
        return False
    gap = median(b[0] - a[0] for a, b in zip(points, points[1:]))
    return now - points[-1][0] > max(900.0, 3 * gap)


def error_item(g: dict[str, Any], why: str) -> Item:
    return Item(f"g/{g['name']}/error", g.get("title") or g["name"], Severity.UNKNOWN, why,
                labels={"kind": "query", "query": g["name"], "error": "1"})


def emit(g: dict[str, Any], points: Iterable[tuple[float, float]], items: list[Item], facts: dict[str, Any],
         series: list[Series], *, always_item: bool, now: float) -> None:
    """Add the series of one line: the ``Series``, its newest value as the fact ``<name>``, and an item when the line
    has thresholds (or ``always_item``). No points, or none lately (:func:`outdated`): there is no current value and
    ``empty`` decides the severity."""
    scale = float(g["scale"])
    s = Series(g["name"], g["unit"], tuple((t, v * scale) for t, v in points))
    want = always_item or g["warn"] is not None or g["crit"] is not None
    title = g.get("title") or g["name"]
    if s.points:
        series.append(s)
    if not s.points or outdated(s.points, now):
        sev = Severity.parse(g["on_empty"])
        if want or sev > Severity.OK:
            items.append(Item(f"g/{g['name']}", title, sev, "no recent data" if s.points else "no data",
                              labels={"kind": "query", "query": g["name"], "empty": "1"}))
        return
    v = s.points[-1][1]
    facts[g["name"]] = v
    if not want:
        return
    labels = {"kind": "metric", "query": g["name"], "row": title, "unit": g["unit"], "value": repr(v),
              "dir": g["direction"]}
    for k in ("warn", "crit"):
        if g[k] is not None:
            labels[k] = repr(float(g[k]))
    items.append(Item(f"g/{g['name']}", title, threshold_severity(v, g["warn"], g["crit"], g["direction"]),
                      fmt_value(v, g["unit"]), labels=labels))
