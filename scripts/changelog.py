#!/usr/bin/env python3
"""Changelog fragments: every pull request adds its own file in ``changelog.d/`` instead of editing CHANGELOG.md.

A fragment is ``changelog.d/<number>.<type>.md``: <number> is the issue the PR closes (or the PR number when there is
no issue), <type> one of the Keep a Changelog sections below. Several entries of one PR for the same section go in one
file, or in ``<number>.<type>.<n>.md``. The text is Markdown, one or more list items or plain sentences (a plain text
becomes one item).

    scripts/changelog.py check            names and contents valid (CI runs it)
    scripts/changelog.py preview          print the Unreleased section as it would be released
    scripts/changelog.py release X.Y.Z    write the fragments into CHANGELOG.md as ``## [X.Y.Z] - date`` and delete them

Entries still written directly under ``## [Unreleased]`` in CHANGELOG.md (the older way) are kept and merged in.
"""
from __future__ import annotations

import datetime
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "changelog.d"
CHANGELOG = ROOT / "CHANGELOG.md"
TYPES = ("added", "changed", "deprecated", "removed", "fixed", "security")   # Keep a Changelog order
NAME = re.compile(r"^(?P<num>[0-9]+)\.(?P<type>[a-z]+)(?:\.(?P<n>[0-9]+))?\.md$")
IGNORED = {"README.md", ".gitkeep"}


class FragmentError(ValueError):
    pass


def _items(text: str) -> list[str]:
    """A fragment's text as list items (``- ...`` with continuation lines indented by two spaces)."""
    text = text.strip("\n")
    if not text.strip():
        return []
    lines = text.splitlines()
    if not lines[0].lstrip().startswith(("- ", "* ")):
        return ["- " + lines[0].strip()] + ["  " + ln.strip() if ln.strip() else "" for ln in lines[1:]]
    out: list[str] = []
    for ln in lines:
        s = ln.rstrip()
        if s.startswith(("- ", "* ")):
            out.append("- " + s[2:].strip())
        elif out:
            out[-1] += "\n" + ("  " + s.strip() if s.strip() else "")
        else:
            raise FragmentError("text before the first list item")
    return out


def fragments(directory: Path = DIR) -> dict[str, list[tuple[int, str]]]:
    """``{type: [(number, item), ...]}`` from the fragment files, ordered by number. Raises FragmentError on a bad file."""
    found: dict[str, list[tuple[int, str]]] = {t: [] for t in TYPES}
    if not directory.is_dir():
        return found
    errors = []
    for p in sorted(directory.iterdir()):
        if p.name in IGNORED or p.is_dir():
            continue
        m = NAME.match(p.name)
        if not m or m["type"] not in TYPES:
            errors.append(f"{p.name}: name must be <number>.<type>.md with type one of {', '.join(TYPES)}")
            continue
        try:
            items = _items(p.read_text(encoding="utf-8"))
        except FragmentError as e:
            errors.append(f"{p.name}: {e}")
            continue
        if not items:
            errors.append(f"{p.name}: empty")
            continue
        found[m["type"]].extend((int(m["num"]), it) for it in items)
    if errors:
        raise FragmentError("\n".join(errors))
    for t in TYPES:
        found[t].sort(key=lambda x: x[0])
    return found


def _split(text: str) -> tuple[str, dict[str, list[str]], str]:
    """CHANGELOG.md as (head up to and including the Unreleased heading, its sections' raw item blocks, the rest)."""
    m = re.search(r"^## \[Unreleased\][^\n]*\n", text, re.M)
    if not m:
        raise SystemExit("CHANGELOG.md has no '## [Unreleased]' heading")
    head, body = text[:m.end()], text[m.end():]
    nxt = re.search(r"^## ", body, re.M)
    unreleased, rest = (body[:nxt.start()], body[nxt.start():]) if nxt else (body, "")
    sections: dict[str, list[str]] = {}
    current = None
    for ln in unreleased.splitlines():
        h = re.match(r"^### (\w+)", ln)
        if h:
            current = h.group(1).lower()
            sections.setdefault(current, [])
        elif current and ln.startswith(("- ", "* ")):
            sections[current].append("- " + ln[2:])
        elif current and sections[current] and (ln.startswith(" ") or not ln.strip()):
            if ln.strip():
                sections[current][-1] += "\n" + ln
    return head, sections, rest


def render(sections: dict[str, list[str]]) -> str:
    out = []
    for t in list(TYPES) + [s for s in sections if s not in TYPES]:
        if sections.get(t):
            out.append(f"### {t.capitalize()}\n" + "\n".join(sections[t]) + "\n")
    return "\n".join(out)


def merged(directory: Path = DIR, changelog: Path = CHANGELOG) -> tuple[str, dict[str, list[str]], str]:
    head, sections, rest = _split(changelog.read_text(encoding="utf-8"))
    for t, items in fragments(directory).items():
        if items:
            sections.setdefault(t, []).extend(it for _, it in items)
    return head, sections, rest


def release(version: str, directory: Path = DIR, changelog: Path = CHANGELOG, today: datetime.date | None = None) -> None:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit(f"version {version!r} is not X.Y.Z")
    head, sections, rest = merged(directory, changelog)
    if not any(sections.values()):
        raise SystemExit("nothing to release: no fragments and an empty Unreleased section")
    date = (today or datetime.date.today()).isoformat()
    changelog.write_text(f"{head}\n## [{version}] - {date}\n\n{render(sections)}\n{rest}", encoding="utf-8")
    for p in directory.iterdir():
        if NAME.match(p.name):
            p.unlink()


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("check", "preview", "release") or (argv[0] == "release") != (len(argv) == 2):
        print(__doc__.strip().split("\n\n")[-2], file=sys.stderr)
        return 2
    try:
        if argv[0] == "check":
            n = sum(len(v) for v in fragments().values())
            print(f"changelog.d: {n} entr{'y' if n == 1 else 'ies'} ok")
        elif argv[0] == "preview":
            print(render(merged()[1]), end="")
        else:
            release(argv[1])
            print(f"CHANGELOG.md: released {argv[1]}; fragments removed")
    except FragmentError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
