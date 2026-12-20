#!/usr/bin/env python3
"""Write (or with --check, verify) docs/snapshot.schema.json from the Snapshot/Item dataclasses."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ttywall.plugins._snapshot import snapshot_schema  # noqa: E402

TARGET = ROOT / "docs" / "snapshot.schema.json"


def render() -> str:
    return json.dumps(snapshot_schema(), indent=2) + "\n"


if __name__ == "__main__":
    if "--check" in sys.argv:
        ok = TARGET.exists() and TARGET.read_text() == render()
        print("docs/snapshot.schema.json is current" if ok else "docs/snapshot.schema.json is out of date: run scripts/snapshot-schema.py")
        sys.exit(0 if ok else 1)
    TARGET.write_text(render())
    print(f"wrote {TARGET.relative_to(ROOT)}")
