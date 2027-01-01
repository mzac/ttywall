"""Synthetic data for the "Birds heard today" page (#819): an invented day in an invented garden, made by the plugin's
own bookkeeping from invented detections, as a ``SourceView``."""
from __future__ import annotations

import math
import random
from datetime import datetime, timezone
from functools import lru_cache

from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.birds import BirdsPlugin, Book

NOW = datetime(2027, 5, 15, 14, 27, tzinfo=timezone.utc).timestamp()
MIDNIGHT = datetime(2027, 5, 15, tzinfo=timezone.utc).timestamp()
RISE = 5 + 8 / 60
SUN = {"dawn": int(MIDNIGHT + 4.47 * 3600), "rise": int(MIDNIGHT + RISE * 3600),
       "set": int(MIDNIGHT + (20 + 52 / 60) * 3600), "dusk": int(MIDNIGHT + 21.53 * 3600)}
# name, scientific name, dawn peak (h from sunrise), dawn height, width, daytime level, evening height
SPECIES = (
    ("Blackbird", "Turdus merula", -0.55, 9.0, 0.55, 0.5, 5.0),
    ("Robin", "Erithacus rubecula", -0.75, 7.0, 0.50, 0.4, 4.0),
    ("Song Thrush", "Turdus philomelos", -0.35, 5.5, 0.45, 0.15, 3.0),
    ("Wren", "Troglodytes troglodytes", 0.05, 5.0, 0.60, 0.5, 1.0),
    ("Great Tit", "Parus major", 0.35, 4.5, 0.70, 0.7, 0.6),
    ("Chaffinch", "Fringilla coelebs", 0.55, 3.6, 0.75, 0.6, 0.4),
    ("Blue Tit", "Cyanistes caeruleus", 0.50, 3.0, 0.80, 0.5, 0.3),
    ("House Sparrow", "Passer domesticus", 1.60, 2.0, 1.40, 1.1, 0.3),
    ("Blackcap", "Sylvia atricapilla", 0.20, 2.2, 0.80, 0.35, 0.5),
    ("Wood Pigeon", "Columba palumbus", 0.90, 1.2, 1.00, 0.35, 0.4),
    ("Chiffchaff", "Phylloscopus collybita", 0.40, 0.9, 0.90, 0.25, 0.2),
    ("Goldfinch", "Carduelis carduelis", 1.20, 0.6, 1.00, 0.15, 0.1),
    ("Eurasian Collared-Dove", "Streptopelia decaocto", 1.50, 0.4, 1.00, 0.10, 0.1),
)


def _poisson(rnd: random.Random, lam: float) -> int:
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p <= limit:
            return k
        k += 1


def _detections(seed: int, day: float, until: float):
    rnd = random.Random(seed)
    for name, sci, peak, height, width, level, evening in SPECIES:
        for i in range(int((until - 3) * 6)):
            h = 3 + (i + 0.5) / 6
            lam = height * math.exp(-((h - RISE - peak) / width) ** 2) + evening * math.exp(-((h - 20.4) / 0.6) ** 2) \
                + (1.7 * level * (0.6 + 0.4 * math.cos((h - 13) / 8 * math.pi) ** 2) if 4.5 < h < 21.5 else 0)
            for k in range(_poisson(rnd, lam)):
                at = int(day + (3 + i / 6) * 3600 + rnd.randrange(600))
                yield {"name": name, "sci": sci, "conf": 70 + rnd.randrange(29), "at": at, "id": f"{seed}-{i}-{k}-{sci}"}


@lru_cache(maxsize=8)
def _book(until: float, new: bool) -> str:
    import json

    book = Book()
    now = MIDNIGHT + until * 3600
    for d in sorted(_detections(5, MIDNIGHT - 86400, 22), key=lambda d: d["at"]):
        book.add(d, d["at"], "UTC")
    for d in sorted(_detections(11, MIDNIGHT, until), key=lambda d: d["at"]):
        book.add(d, d["at"], "UTC")
    if new:
        for i, at in enumerate((13.03, 13.4, 13.9)):
            book.add({"name": "Common Swift", "sci": "Apus apus", "conf": 88, "at": int(MIDNIGHT + at * 3600),
                      "id": f"swift-{i}"}, now, "UTC")
    book.since = "2025-11-03"
    for i in range(41 - len(book.year)):
        book.year[f"x{i}"] = [f"Example species {i}", "03-02"]
    book.prev = {f"p{i}": "04-01" for i in range(37)}
    book.prev["apus apus"] = "05-09"
    return json.dumps(book.data())


class _Ctx:
    def __init__(self, config: dict) -> None:
        self.config = config

    def secret(self, name: str) -> None:
        return None


def view(now: float = NOW, *, state: SourceState = SourceState.FRESH, hour_format: str = "24h", new: bool = True,
         sun: bool = True, until: float | None = None, empty: bool = False) -> SourceView:
    import json

    until = (now - MIDNIGHT) / 3600 if until is None else until
    plugin = BirdsPlugin(now=lambda: now)
    book = Book(json.loads(_book(round(until, 2), new and until > 14)))
    if empty:
        book.today = {}
    plugin._book = book
    facts = dict(plugin.snapshot(_Ctx({"timezone": "UTC", "hour_format": hour_format})).facts)
    facts["sun"] = SUN if sun else None
    return SourceView("birds", (), facts, SourceStatus(state=state, last_ok=now - 30), now)
