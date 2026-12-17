"""Controller: the single command surface used by MQTT (and later the web page).

All methods are synchronous and non-blocking (they may schedule work).
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ttywall.core.state import Store


@runtime_checkable
class Controller(Protocol):
    def set_screen(self, display: str, on: bool) -> None: ...
    def set_page(self, display: str, page: str) -> None: ...
    def next_page(self, display: str) -> None: ...
    def rotate(self, display: str, on: bool) -> None: ...
    def identify(self, display: str) -> None: ...
    def ack(self, key: str) -> bool: ...
    def ack_all(self) -> None: ...
    def mute(self, minutes: float) -> None: ...
    def unmute(self) -> None: ...
    def set_flashing(self, on: bool) -> None: ...


@runtime_checkable
class ViewerControl(Protocol):
    """What the Controller needs from transport/viewers.ViewerRegistry.

    Every method is a no-op returning False when the display has no live
    session; otherwise it applies the change and returns True.
    """

    def command_screen(self, display: str, on: bool) -> bool: ...  # sends C {"screen": ...}
    def command_page(self, display: str, page: str) -> bool: ...
    def command_next_page(self, display: str) -> bool: ...
    def command_rotate(self, display: str, on: bool) -> bool: ...
    def command_identify(self, display: str) -> bool: ...  # full-screen id for 5 s


class StoreController:
    """Concrete Controller over a Store and (optionally) a ViewerRegistry.

    Desired per-display state (page, screen) is written to the Store so it
    survives restarts and is re-applied when a viewer attaches; ``viewers`` may
    be None (or a stub) in tests.
    """

    def __init__(self, store: Store, viewers: ViewerControl | None = None) -> None:
        self.store = store
        self.viewers = viewers

    def set_screen(self, display: str, on: bool) -> None:
        self.store.set_display_state(display, screen=on)
        if self.viewers:
            self.viewers.command_screen(display, on)

    def set_page(self, display: str, page: str) -> None:
        self.store.set_display_state(display, page=page)
        if self.viewers:
            self.viewers.command_page(display, page)

    def next_page(self, display: str) -> None:
        if self.viewers:
            self.viewers.command_next_page(display)

    def rotate(self, display: str, on: bool) -> None:
        if self.viewers:
            self.viewers.command_rotate(display, on)

    def identify(self, display: str) -> None:
        if self.viewers:
            self.viewers.command_identify(display)

    def ack(self, key: str) -> bool:
        return self.store.ack(key)

    def ack_all(self) -> None:
        self.store.ack_all()

    def mute(self, minutes: float) -> None:
        self.store.mute(minutes)

    def unmute(self) -> None:
        self.store.unmute()

    def set_flashing(self, on: bool) -> None:
        self.store.set_flashing_enabled(on)
