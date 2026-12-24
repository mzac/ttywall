"""Synthetic space weather for the ``hazards.space`` picture (#898): a minor storm, a minor radio blackout, alerts."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.state import Item, Severity, SourceState, SourceStatus, SourceView

NOW = datetime(2026, 3, 14, 21, 30, tzinfo=timezone.utc).timestamp()
ALERTS = (
    (12, "WARNING: Geomagnetic K-index of 6 expected"),
    (55, "ALERT: Geomagnetic K-index of 5"),
    (130, "SUMMARY: X-ray Event exceeded M5"),
    (190, "EXTENDED WARNING: Geomagnetic K-index of 4 expected"),
    (260, "ALERT: Type II Radio Emission"),
    (340, "CONTINUED ALERT: Electron 2MeV Integral Flux exceeded 1,000pfu"),
    (420, "WATCH: Geomagnetic Storm Category G2 Predicted"),
    (600, "ALERT: Geomagnetic Sudden Impulse"),
)
WORDS = ("none", "minor", "moderate", "strong", "severe", "extreme")


def items(kp: float | None = 5.33, g: int | None = 1, r: int | None = 1, s: int | None = 0, alerts: int = len(ALERTS),
          severity: dict[str, Severity] | None = None) -> list[Item]:
    sev = severity or {}
    out = []
    if kp is not None:
        out.append(Item("space/kp", "Kp index", sev.get("kp", Severity.OK), f"Kp {kp:.1f}",
                        labels={"kind": "kp", "kp": f"{kp:.2f}"}))
    for letter, level in (("G", g), ("R", r), ("S", s)):
        if level is not None:
            out.append(Item(f"space/{letter}", letter, sev.get(letter, Severity.OK), "",
                            labels={"kind": "scale", "scale": letter, "level": str(level), "text": WORDS[level]}))
    for i, (minutes, title) in enumerate(ALERTS[:alerts]):
        out.append(Item(f"alert/{i}", title, sev.get("alert", Severity.OK), "",
                        labels={"kind": "alert", "at": str(int(NOW - minutes * 60))}))
    return out


def view(state: SourceState = SourceState.FRESH, facts: dict | None = None, extra: list[Item] | None = None,
         now: float = NOW, **kw) -> SourceView:
    found = items(**kw) + (extra or [])
    if facts is None:
        facts = {"alerts": sum(1 for i in found if i.labels.get("kind") == "alert")}
    return SourceView("hazards", tuple(found), facts, SourceStatus(state=state, last_ok=NOW - 60), now)
