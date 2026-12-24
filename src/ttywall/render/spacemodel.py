"""What the picture of the ``hazards.space`` box shows (#898), read from the items and facts of a ``hazards`` source
(``render/gfx/spacebox.py`` draws it). Hashable, so the picture is drawn again only when something on it changes. A
source that is not fresh gives only the reason: old levels are never shown as ones in force. Pure: no Pillow, no
I/O."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ttywall.plugins._common import fmt_age
from ttywall.render.hfpropmodel import num, text

LETTERS = ("G", "R", "S")
# the start of a SWPC alert line -> the word shown in its place
TAGS = (("EXTENDED WARNING", "Extended"), ("CONTINUED ALERT", "Continued"), ("ALERT", "Alert"),
        ("WARNING", "Warning"), ("WATCH", "Watch"), ("SUMMARY", "Summary"))
SHORTER = (("Geomagnetic K-index of ", "K-index "), ("Geomagnetic Storm Category ", "Storm "),
           ("Geomagnetic Sudden Impulse", "Sudden impulse"), (" Integral Flux exceeded ", " flux over "),
           (" Predicted", " predicted"), (" exceeded ", " over "))


@dataclass(frozen=True)
class Scale:
    letter: str
    level: int | None = None        # None: not in the answer
    text: str = ""                  # NOAA's word ("minor"), "none" at level 0
    severity: str = "ok"


@dataclass(frozen=True)
class Alert:
    age: str
    tag: str                        # "Watch", "" when the title has no such start
    text: str
    severity: str = "ok"


@dataclass(frozen=True)
class Model:
    reason: str = ""                # "" = current data; else why nothing can be said
    kp: float | None = None
    kp_level: str = "ok"
    kp_note: str = ""               # why there is no Kp value
    scales: tuple[Scale, ...] = ()
    alerts: tuple[Alert, ...] = ()
    more: int = 0                   # alerts of the period that the source did not keep
    alerts_note: str = ""           # said where the list would be when it is empty


def shorten(title: str) -> tuple[str, str]:
    """``"WATCH: Geomagnetic Storm Category G1 Predicted"`` -> ``("Watch", "Storm G1 predicted")``."""
    title = text(title, 80)
    tag = ""
    for start, word in TAGS:
        if title.upper().startswith(start):
            tag, title = word, title[len(start):].lstrip(" :-")
            break
    for long, short in SHORTER:
        title = title.replace(long, short)
    return tag, title


def _reason(view: Any) -> str:
    state = view.status.state.value
    if state == "fresh" and view.status.last_ok is not None:
        return ""
    if view.status.last_ok is None and state in ("fresh", "stale"):
        return "waiting for data"
    return {"auth_failed": "the feeds refused the request", "failed": "the feeds cannot be read"}.get(
        state, "the data is stale")


def model(view: Any, now: float) -> Model | None:
    """None: the source has no space weather (the text version says so)."""
    by = {i.key: i for i in view.items}
    if not any(k in by for k in ("space/kp", *(f"space/{x}" for x in LETTERS))):
        return None
    reason = _reason(view)
    if reason:
        return Model(reason=reason)
    item = by.get("space/kp")
    kp = None
    if item is not None:
        try:
            kp = num(float(item.labels.get("kp") or ""), 0, 9)
        except ValueError:
            pass
    scales = []
    for letter in LETTERS:
        it = by.get(f"space/{letter}")
        if it is None:
            scales.append(Scale(letter))
            continue
        level = it.labels.get("level", "")
        n = int(level) if level in ("0", "1", "2", "3", "4", "5") else None
        word = "" if n is None else "none" if n == 0 else text(it.labels.get("text"), 20)
        scales.append(Scale(letter, n, word, it.severity.label))
    found = sorted((i for i in view.items if i.labels.get("kind") == "alert"), key=lambda i: -int(i.labels["at"]))
    alerts = tuple(Alert(fmt_age(now - int(i.labels["at"])), *shorten(i.title), i.severity.label) for i in found)
    total = num(view.facts.get("alerts"), 0)
    note = ""
    if not alerts:
        note = ("SWPC alerts could not be read" if "alerts/error" in by
                else "no recent SWPC alerts" if total is not None else "SWPC alerts are not shown")
    return Model(
        kp=kp, kp_level=item.severity.label if item is not None and kp is not None else "ok",
        kp_note="" if kp is not None else "could not be read" if "kp/error" in by else "no value",
        scales=tuple(scales), alerts=alerts, more=max(0, int(total or 0) - len(alerts)) if alerts else 0,
        alerts_note=note)
