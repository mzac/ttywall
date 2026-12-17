"""The public plugin contract (plugin API version 1).

Everything a plugin may import comes from this module; anything else in the
``ttywall`` package is internal and may change without notice. The contract is
pinned by ``tests/plugin_api/``: a change to a name or signature here needs a
bump of ``API_VERSION`` (minor: additions only; major: anything else).

A plugin states the major version it was written for (``api = 1``); the
runtime refuses a different major with a message and keeps running.
"""

from __future__ import annotations

from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, SourceView
from ttywall.plugins.base import API_VERSION, AuthError, Context, Plugin, SizeHints
from ttywall.render.cells import Canvas
from ttywall.render.term import TermProfile
from ttywall.render.widgets import Column

__all__ = [
    "API_VERSION",
    "AuthError",
    "Canvas",
    "Column",
    "Context",
    "Item",
    "Plugin",
    "Severity",
    "SizeHints",
    "Snapshot",
    "SourceView",
    "TermProfile",
]
