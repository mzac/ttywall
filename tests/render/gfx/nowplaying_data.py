"""Synthetic now playing data (invented songs and artists) for the page, its pictures and its tests."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.state import SourceState, SourceStatus, SourceView

NOW = datetime(2026, 12, 22, 14, 27, tzinfo=timezone.utc).timestamp()
TITLE, ARTIST = "Paper Lanterns Over the Harbour", "The Quiet Ferries"
QUEUE = (("Salt Road", "Ines Marrow", 221), ("Half a Sky", "Tin Orchard", 312),
         ("Cartographer's Waltz", "Odd Bellamy Trio", 363))
PLAYED = (("Glasshouse Weather", "Mara Oyelund", 236), ("Nine Small Hours", "Tin Orchard", 280),
          ("Kettle Blues", "Odd Bellamy Trio", 248), ("Sundial", "Ines Marrow", 272), None,
          ("The Long Way to Ferrow", "The Quiet Ferries", 301), ("Tin Roof", "Mara Oyelund", 203),
          ("Little Engines", "Odd Bellamy Trio", 334), ("Marrow Street", "Ines Marrow", 258),
          ("Evening Post", "Tin Orchard", 229), ("Harbour Lights Again", "The Quiet Ferries", 287),
          ("Blue Kettle", "Mara Oyelund", 262))
PAUSE = 370


def facts(state: str = "playing", title: str = TITLE, artist: str = ARTIST, mode: str = "mpd", **over) -> dict:
    start = NOW - 134
    spans, history, t = [], [], start
    for item in PLAYED:
        if item is None:
            spans.append({"a": t - PAUSE, "b": t, "artist": "", "title": "", "paused": True})
            t -= PAUSE
            continue
        spans.append({"a": t - item[2], "b": t, "artist": item[1], "title": item[0], "paused": False})
        t -= item[2]
        history.append({"title": item[0], "artist": item[1], "at": int(t)})
    spans.reverse()
    on = state in ("playing", "paused")
    if on:
        spans.append({"a": start, "b": None if state == "playing" else NOW, "artist": artist, "title": title,
                      "paused": False})
    out = {"mode": mode, "player": "mpd" if mode == "mpd" else "Café speaker", "state": state,
           "title": title if on else "", "artist": artist if on else "", "album": "Low Tide Radio" if on else "",
           "year": "2019" if on else "", "duration": 246 if on else None,
           "started": int(start) if state == "playing" else None, "position": 134 if state == "paused" else None,
           "queue": [{"title": a, "artist": b, "length": n} for a, b, n in QUEUE] if on and mode == "mpd" else [],
           "history": history[:10], "spans": spans, "idle_text": ""}
    out.update(over)
    return out


def view(source_state: SourceState = SourceState.FRESH, data: dict | None = None, **kw) -> SourceView:
    data = facts(**kw) if data is None else data
    return SourceView("nowplaying", (), data, SourceStatus(state=source_state, last_ok=NOW - 3), NOW, "UTC")
