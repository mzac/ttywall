"""Small shared data types between transport/viewers and render/layout."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HeaderInfo:
    """Per-viewer facts for the header and footer rows."""

    display_id: str
    page_name: str
    page_index: int  # 0-based position in the display's page list
    page_count: int
    now: float  # epoch seconds (the viewer registry's clock)
    timezone: str = "UTC"  # IANA name, for the clock in the header
    time_format: str = "24h"  # general.time_format: the header clock and the footer's times, 24h | 12h
    header_clock: str = "center"  # general.header_clock: where the header clock sits, left | center | right | off (17.7)
    header_date: bool = True  # date before the time
    header_seconds: bool = True
    header_spinner: bool = False  # activity spinner after the clock
    connected_since: float | None = None  # epoch; None if unknown
    screen_on: bool = True
    rotating: bool = False
    identify: bool = False  # draw the display id full-screen instead of the page
    no_flash: bool = False  # this display never flashes (per display override, 17.6)
    screen_signal: str = "border"  # whole-screen signal of a flashing crit: border | header | none
    # keyboard layer (17.8): filled for a display whose keyboard is in use; all empty otherwise
    hints: tuple = ()  # ((key text, label, rank), ...) in display order; a higher rank is dropped first
    message: str = ""  # the answer to an action; replaces the hints for a few seconds
    camera_tiles: bool = False  # web preview of a camera page: labelled placeholder tiles in the scene's layout, never a picture
    thumbnails: bool = False  # a camera page with thumbnail: true drawn for a display (never for the web, #283)
    hold: str = ""  # "HOLD 4:12" or "PAUSED": rotation is held by the keyboard
    # message board (#130): the banner this display shows now, ``core.messages.banner_for``: (severity, title, text,
    # flash, more, id) or () when there is none. The viewer registry fills it; previews and the mirror leave it empty.
    banner: tuple = ()
    messages: tuple = ()  # every active message for this display (``core.messages.Message``), newest first: the ``messages`` widget
    kpi: tuple = ()  # the dashboard's KPI strip (#11): value specs (render/kpistrip.py); empty = no strip
    game: object = None  # a game page (#604): the ``core.games`` frame to draw (None: the keyboard is off or the screen too small)
