"""The runtime half of a rename (issue #230, ``settings/rename.py`` is the configuration half): what the running server
keeps under the old name moves to the new one. Call it right after the settings change, before the configuration is
applied (applying it first would drop the old source's acks and history)."""

from __future__ import annotations

from typing import Any


def move_runtime(kind: str, old: str, new: str, *, store: Any, webhooks: Any = None) -> None:
    """``kind``: ``plugins``, ``dashboards``, ``themes`` or ``schedules``; other kinds have no runtime state."""
    if kind == "plugins":
        from ttywall.core import timers

        store.rename_source(old, new)
        timers.engine().rename_source(old, new)
    elif kind == "dashboards":
        store.rename_display_value("dashboard", old, new)
        store.messages.retarget(f"dashboard:{old}", f"dashboard:{new}")
        if webhooks is not None:
            webhooks.rename_dashboard(old, new)
    elif kind == "themes":
        store.rename_display_value("theme", old, new)
    elif kind == "schedules":
        store.rename_schedule(old, new)
