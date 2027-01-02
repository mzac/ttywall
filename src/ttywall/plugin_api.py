"""The public plugin contract (plugin API version 1).

Everything a plugin may import comes from this module; anything else in the
``ttywall`` package is internal and may change without notice. The contract is
pinned by ``tests/plugin_api/`` (1.1 added ``big_number``, ``big_size``, ``fit_scale``; 1.2 their ``style``; 1.3 ``PixelCanvas``; 1.5 ``CATEGORIES`` and ``Plugin.category/summary/keywords``; 1.6 ``Plugin.requires``; 1.7 ``Context.load_state/save_state``; 1.8 ``GraphWidget``, ``Series``, ``Snapshot.series``, ``SourceView.series``, ``PixelEnv.colours/role``; 1.9 ``Plugin.requires_when``; 1.10 ``Context.fact``; 1.11 ``Plugin.check_config(options, *, interval)``; 1.12 ``PixelBox.pixel_motion``; 1.13 ``Context.source_state``, ``SourceHealth``; 1.14 more ``CATEGORIES`` keys and new labels; 1.15 ``Plugin.page_scenes``; 1.16 ``Screensaver``, ``SaverContext``; 1.17 ``Screensaver.options_schema``, ``SaverContext.options``; 1.18 ``Photo``, ``Plugin.photos/picture``; 1.19 the facts ``credit``, ``licence``, ``credit_required`` and the widget attribute ``shows_credit``; 1.20 ``PixelEnv.photos/fmt``): a change to a name or signature here needs a
bump of ``API_VERSION`` (minor: additions only; major: anything else).

A plugin states the major version it was written for (``api = 1``); the
runtime refuses a different major with a message and keeps running.
"""

from __future__ import annotations

from ttywall.core.severity import Severity
from ttywall.core.state import Item, Series, Snapshot, SourceView
from ttywall.plugins.base import API_VERSION, CATEGORIES, AuthError, Context, Photo, PixelBox, PixelEnv, Plugin, SizeHints, SourceHealth
from ttywall.render.bignum import big_number, big_size, fit_scale
from ttywall.render.cells import Canvas
from ttywall.render.extsaver import SaverContext, Screensaver
from ttywall.render.graphwidget import GraphWidget
from ttywall.render.raster import PixelCanvas
from ttywall.render.term import TermProfile
from ttywall.render.widgets import Column

__all__ = [
    "API_VERSION",
    "AuthError",
    "CATEGORIES",
    "Canvas",
    "Column",
    "Context",
    "GraphWidget",
    "Item",
    "Photo",
    "PixelBox",
    "PixelCanvas",
    "PixelEnv",
    "Plugin",
    "SaverContext",
    "Screensaver",
    "Series",
    "Severity",
    "SizeHints",
    "SourceHealth",
    "Snapshot",
    "SourceView",
    "TermProfile",
    "big_number",
    "big_size",
    "fit_scale",
]
