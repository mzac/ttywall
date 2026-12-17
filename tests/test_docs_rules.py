"""AGENTS.md and CLAUDE.md both carry the full public-repo rule set (owner decision): the blocks must be identical."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEADING = "## Public-repo rules (hard constraints)"


def rules_block(name: str) -> str:
    text = (ROOT / name).read_text(encoding="utf-8")
    m = re.search(re.escape(HEADING) + r"\n.*?(?=\n## |\Z)", text, re.S)
    assert m, f"{name} has no '{HEADING}' block"
    return m.group(0).rstrip()


def test_rule_blocks_are_identical():
    a, c = rules_block("AGENTS.md"), rules_block("CLAUDE.md")
    assert a == c, "the 'Public-repo rules' blocks of AGENTS.md and CLAUDE.md differ: change both"


def test_rule_block_is_not_empty_and_keeps_the_key_rules():
    block = rules_block("AGENTS.md")
    for needle in ("Appendix A", "example.com", "read-only", "ctx.secret()", "noreply.github.com"):
        assert needle in block
