"""The runtime half of a rename (issue #230, ``settings/rename.py`` is the configuration half): what the running server
keeps under the old name moves to the new one. The server calls it when it applies a configuration, under the same lock
and just before (``app.reapply``), with the renames since the configuration it runs on: applying first would drop the
old source's acks and history, and moving outside the lock could meet an apply that is still under way."""

from __future__ import annotations

from typing import Any, Iterable


def move_runtime(kind: str, old: str, new: str, *, store: Any, webhooks: Any = None) -> None:
    """``kind``: ``plugins``, ``dashboards``, ``themes``, ``schedules`` or ``pages`` (as a
    screensaver, #905); other kinds have no runtime state."""
    if kind == "plugins":
        from ttywall.core import boards, timers

        store.rename_source(old, new)
        timers.engine().rename_source(old, new)
        boards.engine().rename_source(old, new)
    elif kind == "dashboards":
        store.rename_display_value("dashboard", old, new)
        store.messages.retarget(f"dashboard:{old}", f"dashboard:{new}")
        if webhooks is not None:
            webhooks.rename_dashboard(old, new)
    elif kind == "themes":
        store.rename_display_value("theme", old, new)
    elif kind == "schedules":
        store.rename_schedule(old, new)
    elif kind == "pages":
        store.rename_saver_page(old, new)


def move_renamed(renames: Iterable[tuple[str, str, str]], *, store: Any, webhooks: Any = None) -> None:
    """``renames``: ``SettingsStore.renames_since`` (a revert's renames are in it too)."""
    for kind, old, new in renames:
        move_runtime(kind, old, new, store=store, webhooks=webhooks)
