#!/usr/bin/env python3
"""Fail if a dependency named in pyproject.toml is missing from requirements.lock, or a lock entry has no hash."""
import re
import sys
import tomllib
from pathlib import Path

root = Path(__file__).resolve().parent.parent


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


deps = tomllib.loads((root / "pyproject.toml").read_text())["project"]["dependencies"]
want = {norm(re.split(r"[<>=!~ ;\[]", d, maxsplit=1)[0]) for d in deps}
text = (root / "requirements.lock").read_text()
entries = re.findall(r"^([A-Za-z0-9_.-]+)==\S+ \\\n((?:\s+--hash=\S+(?: \\)?\n)+)", text, flags=re.M)
have = {norm(n) for n, _ in entries}
total = len(re.findall(r"^[A-Za-z0-9_.-]+==", text, flags=re.M))
bad = []
if want - have:
    bad.append("not in requirements.lock: " + ", ".join(sorted(want - have)))
if total != len(entries):
    bad.append("a lock entry has no --hash")
if bad:
    print("\n".join(bad), file=sys.stderr)
    sys.exit(1)
print(f"requirements.lock: {len(entries)} pinned and hashed, all {len(want)} direct dependencies covered")
