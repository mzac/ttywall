"""Write-only values typed for a page that is not saved yet (#415): the Wi-Fi password of a ``qr`` box in the page
editor before the page's first save.

Memory only, never persisted, never returned, tied to the editor's session (or token) and to the page id, expiring.
The first save of the page moves the value into the settings store under that page (encrypted); a value never saved
is dropped when it expires or when the editor deletes it."""

from __future__ import annotations

import time
from collections.abc import Callable

from aiohttp import web

TTL = 3600.0  # seconds a pending value is kept
MAX_PER_OWNER = 20


class PendingSecrets:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._items: dict[tuple[str, str, str], tuple[str, float]] = {}  # (owner, page, name) -> (value, expires)

    def _sweep(self) -> None:
        now = self._clock()
        for k in [k for k, (_, exp) in self._items.items() if exp <= now]:
            del self._items[k]

    def put(self, owner: str, page: str, name: str, value: str) -> bool:
        self._sweep()
        key = (owner, page, name)
        if key not in self._items and sum(1 for k in self._items if k[0] == owner) >= MAX_PER_OWNER:
            return False
        self._items[key] = (value, self._clock() + TTL)
        return True

    def names(self, owner: str, page: str) -> list[str]:
        self._sweep()
        return [k[2] for k in self._items if k[0] == owner and k[1] == page]

    def drop(self, owner: str, page: str, name: str) -> bool:
        return self._items.pop((owner, page, name), None) is not None

    def drop_owner(self, owner: str) -> None:
        """Forget every value of ``owner`` (its session signed out)."""
        for k in [k for k in self._items if k[0] == owner]:
            del self._items[k]

    def take(self, owner: str, page: str, names: set[str]) -> dict[str, str]:
        """Remove and return the values of ``page`` named in ``names``; the owner's other values of the page are dropped."""
        self._sweep()
        got = {}
        for k in [k for k in self._items if k[0] == owner and k[1] == page]:
            v, _ = self._items.pop(k)
            if k[2] in names:
                got[k[2]] = v
        return got


PENDING = web.AppKey("pending_secrets", PendingSecrets)
