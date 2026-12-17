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
    connected_since: float | None = None  # epoch; None if unknown
    screen_on: bool = True
    rotating: bool = False
    identify: bool = False  # draw the display id full-screen instead of the page
    no_flash: bool = False  # this display never flashes (per display override, 17.6)
    screen_signal: str = "border"  # whole-screen signal of a flashing crit: border | header | none
