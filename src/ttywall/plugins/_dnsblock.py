"""Parts shared by the DNS blocker plugins (``adguard``, ``pihole``): the facts they publish, the protection
problem logic and the widgets. Internal to the built-ins, like ``_common``.

Facts (all optional except the first four): ``kind`` (adguard | pihole), ``running`` (the resolver answers DNS),
``protection`` (blocking is on), ``queries``, ``blocked``, ``blocked_pct``, ``avg_ms``, ``clients``,
``gravity_domains``, ``gravity_age`` (seconds), ``version``, ``top_blocked``.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from ttywall.plugin_api import Canvas, Column, Item, Severity, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_age, fmt_num, notice)

SEV_CHOICES = ["ok", "info", "warn", "crit"]


def num(v: Any, default: float = 0.0) -> float:
    """A JSON number (or numeric text) as float; anything else is a malformed answer."""
    if v is None:
        return default
    if isinstance(v, bool):
        raise ValueError("number expected")
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ValueError("number expected") from None


class OffSince:
    """Since when protection has been off; kept with ``ctx.save_state`` so a restart of ttywall does not
    restart the "off for N minutes" clock (a damaged saved value is ignored)."""

    def __init__(self) -> None:
        self.at: float | None = None
        self._loaded = False

    def track(self, ctx: Any, now: float, protection: bool) -> float | None:
        if not self._loaded:
            self._loaded = True
            raw = ctx.load_state()
            at = raw.get("off_since") if isinstance(raw, dict) else None
            if isinstance(at, (int, float)) and not isinstance(at, bool) and 0 < at <= now:
                self.at = float(at)
        before = self.at
        if protection:
            self.at = None
        elif self.at is None:
            self.at = now
        if self.at != before:
            ctx.save_state({"off_since": self.at})
        return self.at


def protection_items(kind: str, now: float, running: bool, protection: bool, off_since: float | None,
                     crit_after: float, sev: Mapping[str, str], down_detail: str = "DNS is not running",
                     back_in: float | None = None) -> list[Item]:
    """The 'dns' and 'protection' items every blocker publishes (OK when fine, so the box shows them).
    ``back_in``: seconds until the blocker re-enables protection by itself (a timed pause), when it says so."""
    labels = {"kind": kind}
    items = [Item("dns", "DNS", Severity.OK if running else Severity.parse(sev["dns_down"]),
                  "running" if running else down_detail, labels=labels)]
    if protection:
        items.append(Item("protection", "blocking", Severity.OK, "on", labels=labels))
    else:
        long_off = off_since is not None and now - off_since > crit_after
        level = Severity.parse(sev["protection_long"] if long_off else sev["protection_off"])
        detail = "disabled" + (f" for {fmt_age(now - off_since)}" if off_since is not None else "")
        if back_in is not None and back_in > 0:
            detail += f", back on in {fmt_age(back_in)}"
        items.append(Item("protection", "blocking", level, detail, since=off_since, labels=labels))
    return items


def pct(blocked: float, queries: float) -> float:
    return round(100.0 * blocked / queries, 1) if queries > 0 else 0.0


def _state(view: SourceView) -> tuple[str, int]:
    f = view.facts
    st = view.status.state.value
    if st in ("failed", "auth_failed") or "running" not in f:
        return "DOWN", C_RED
    if not f.get("running"):
        return "DOWN", C_RED
    if st == "stale":
        return "STALE", C_YELLOW
    if not f.get("protection"):
        return "OFF", C_YELLOW
    return "UP", C_GREEN


class SummaryWidget:
    """KPI blocks: blocking state, queries, blocked share, plus what the blocker offers."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "running" not in f:
            notice(canvas, view, "no data")
            return
        word, fg = _state(view)
        on = bool(f.get("protection"))
        tiles = [Tile("blocking", "on" if on else "OFF", C_GREEN if on else C_YELLOW,
                      "dns " + ("running" if f.get("running") else "DOWN")),
                 Tile("queries", fmt_num(f.get("queries", 0)), C_WHITE, "answered"),
                 Tile("blocked", f"{f.get('blocked_pct', 0):g}%", C_WHITE, f"{fmt_num(f.get('blocked', 0))} queries")]
        if "avg_ms" in f:
            tiles.append(Tile("avg time", f"{f['avg_ms']:g} ms", C_WHITE, "processing"))
        if "clients" in f:
            tiles.append(Tile("clients", fmt_num(f["clients"]), C_WHITE, "active"))
        if "gravity_domains" in f:
            age = f.get("gravity_age")
            tiles.append(Tile("gravity", fmt_num(f["gravity_domains"]), C_WHITE,
                              f"updated {fmt_age(age)} ago" if age is not None else "domains"))
        if f.get("top_blocked"):
            tiles.append(Tile("top blocked", str(f["top_blocked"]), C_DIM, ""))
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", word, fg, f"data {fmt_age(view.age)} old" if view.age is not None else "")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


class RedundancyWidget:
    """Every DNS blocker instance in one table: state, blocking, queries, blocked %, kind.

    ``group = "dns"`` makes the layout pass the views of every source whose plugin offers a widget of the same
    group (``adguard`` and ``pihole`` mixed) to ``render_group``, so one box compares all configured resolvers
    (docs/plugins/adguard.md, "Redundancy"). Box option ``only_self: true`` shows this source alone."""

    group = "dns"
    COLUMNS = (Column("RESOLVER", 8, 9, max_width=24), Column("STATE", 5, 10), Column("BLOCK", 5, 8),
               Column("QUERIES", 7, 6, "r"), Column("BLOCKED", 7, 7, "r"), Column("KIND", 7, 2))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        if (options or {}).get("only_self"):
            self.group = None  # the layout then calls render() with this source alone

    @staticmethod
    def group_label(views: Sequence[SourceView]) -> tuple[str, int]:
        """Title-right text for the box: how many resolvers answer, red when none does."""
        n = len(views)
        up = sum(1 for v in views if _state(v)[0] in ("UP", "OFF"))
        return f"{up}/{n} up", C_GREEN if up == n else (C_RED if up == 0 else C_YELLOW)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        self.render_group([view], canvas, caps)

    def render_group(self, views: Sequence[SourceView], canvas: Canvas, caps: TermProfile) -> None:
        rows = []
        for v in sorted(views, key=lambda v: v.source_id):
            f = v.facts
            word, fg = _state(v)
            prot = Cell("-", C_GREY) if "protection" not in f or word == "DOWN" else (
                Cell("on", C_GREEN) if f["protection"] else Cell("OFF", C_YELLOW, True))
            old = C_GREY if word == "STALE" or word == "DOWN" else C_WHITE  # last known numbers are dimmed
            rows.append((Cell(v.source_id, C_WHITE), Cell(word, fg, True), prot,
                         Cell(fmt_num(f["queries"]) if "queries" in f else "-", old),
                         Cell(f"{f['blocked_pct']:g}%" if "blocked_pct" in f else "-", old),
                         Cell(str(f.get("kind", "")), C_GREY)))
        if not rows:
            canvas.text_ellipsis(0, 0, "no DNS blockers configured", canvas.w, C_GREY)
            return
        used = draw_table(canvas, self.COLUMNS, rows)
        n = len(rows)
        if n > 1 and canvas.h > used + 1:
            states = [_state(v)[0] for v in views]
            down = sum(1 for s in states if s == "DOWN")
            off = sum(1 for s in states if s == "OFF")
            blocking = sum(1 for v in views if _state(v)[0] != "DOWN" and v.facts.get("protection"))
            if down == n:
                text, fg = "ALL RESOLVERS DOWN", C_RED
            elif down or off:
                text = f"{blocking} of {n} blocking" + (f", {down} down" if down else "") + (
                    f", {off} not blocking" if off else "")
                fg = C_YELLOW
            else:
                text, fg = f"all {n} blocking", C_GREEN
            canvas.text_ellipsis(0, canvas.h - 1, text, canvas.w, fg, bold=fg != C_GREEN)


def widgets(extra: Mapping[str, Callable[..., Any]] | None = None) -> dict[str, Callable[..., Any]]:
    return {"summary": SummaryWidget, "redundancy": RedundancyWidget, "problems": ProblemsWidget, **(extra or {})}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
RedundancyWidget.size_hints = SizeHints((28, 3), (50, 5), (100, 10), "both")
