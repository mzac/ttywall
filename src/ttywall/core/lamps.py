"""Indicator lamps of the studio clock (#164): a lamp reads one fact or one item of a source. Read-only; used by the
picture (``transport/viewers.py`` feeds the scene) and by the text version (``render/studiotext.py``)."""
from __future__ import annotations

from typing import Any

from ttywall.core.severity import Severity
from ttywall.core.state import SourceState, Store

_TRUE = {"true", "on", "yes", "open", "home", "1", "active", "locked"}
_FALSE = {"false", "off", "no", "closed", "not_home", "0", "inactive"}


def _norm(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v == int(v):
        v = int(v)
    return str(v).strip().lower()


def matches(value: Any, on: str) -> bool:
    """A fact matches ``on`` when the texts are equal (case ignored); ``on: true`` is also met by on/yes/open/home/1."""
    a, b = _norm(value), _norm(on)
    if a == b:
        return True
    return b == "true" and a in _TRUE or b == "false" and a in _FALSE


def lamp_state(store: Store, source: str, fact: str | None, item: str | None, on: str) -> bool | None:
    """True = lit, False = off, None = unknown (no such source, a stale or failed one, or no such fact/item)."""
    if source not in store.source_ids():
        return None
    view = store.view(source)
    if view.status.state is not SourceState.FRESH:
        return None
    if item is not None:
        it = view.item(item)
        if it is None:
            return False                     # an item that is not there is not a problem
        try:
            return it.severity >= Severity.parse(on)
        except ValueError:
            return None
    if fact not in view.facts:
        return None
    return matches(view.facts[fact], on)
