#!/usr/bin/env python3
"""Write docs/api.md from the route table (``ttywall.web.openapi``). ``--check`` exits 1 when the file is stale."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from ttywall.web.openapi import offline_spec, render_markdown  # noqa: E402

text = render_markdown(offline_spec())
target = ROOT / "docs" / "api.md"
if "--check" in sys.argv:
    sys.exit(0 if target.exists() and target.read_text() == text else 1)
target.write_text(text)
