"""YAML loading for configuration files: ``yaml.safe_load`` with one difference. YAML 1.1 reads an unquoted ``on`` / ``off`` /
``yes`` / ``no`` as a boolean, and so as a *key* too: ``{label: LOCK, on: locked}`` would have the key ``True``. Here a mapping
key that is one of those words stays the word. Values are unchanged (an unquoted ``off`` value is still false; the options that
accept the word say so)."""
from __future__ import annotations

from typing import Any

import yaml


class _Loader(yaml.SafeLoader):
    pass


def _mapping(loader: _Loader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    pairs = []
    for k, v in node.value:
        if isinstance(k, yaml.ScalarNode) and k.tag == "tag:yaml.org,2002:bool":
            k = yaml.ScalarNode("tag:yaml.org,2002:str", k.value, k.start_mark, k.end_mark, k.style)
        pairs.append((k, v))
    node.value = pairs
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_Loader.add_constructor("tag:yaml.org,2002:map", _mapping)


def load(text: Any) -> Any:
    return yaml.load(text, Loader=_Loader)   # noqa: S506 - a SafeLoader subclass
