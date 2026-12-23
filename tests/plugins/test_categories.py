"""The groups of "Add a source" (#795): every built-in source type has one, none but "Built in" grows too long."""

from __future__ import annotations

from collections import Counter

from ttywall.plugin_api import CATEGORIES
from ttywall.plugins.base import BUILTIN_PLUGINS, CATEGORY_HEADINGS, load_registry

OLD_KEYS = ("monitoring", "network", "dns", "containers", "servers", "home", "ticketing", "media", "cloud",
            "generic", "builtin")  # plugin API 1.5: external plugins use them


def test_headings_cover_every_category_once_in_menu_order():
    assert [k for keys in CATEGORY_HEADINGS.values() for k in keys] == list(CATEGORIES)
    assert set(OLD_KEYS) <= set(CATEGORIES)


def test_every_builtin_has_a_group_and_no_group_is_too_long():
    reg = load_registry()
    cats = {n: reg.get(n).category for n in BUILTIN_PLUGINS}  # raises when a built-in does not load
    assert not {n: c for n, c in cats.items() if c not in CATEGORIES}
    counts = Counter(cats.values())
    assert not {k: n for k, n in counts.items() if k != "builtin" and n > 14}
    assert not set(CATEGORIES) - set(counts), "a group without a built-in"
