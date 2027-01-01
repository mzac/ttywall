#!/usr/bin/env python3
"""The pictures of the graphics pages in README.md, made from docs/gallery.md (the one place to edit).

    scripts/readme-pages.py            check that the README is up to date (exit 1 when it is not)
    scripts/readme-pages.py --write    write the part between the BEGIN and END marks

Every cell of the gallery groups before "Boxes on a text page" whose picture is a graphics render (.webp) is taken,
with the gallery's own thumbnail, caption and links."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BEGIN, END = "<!-- BEGIN GENERATED:pages (scripts/readme-pages.py --write) -->", "<!-- END GENERATED:pages -->"
COLUMNS = 4
#: Collages of several pictures: too tall or too wide for the grid, the gallery has them.
COLLAGES = ("screensavers-pixels.webp", "screensavers-pixels-2.webp", "games.webp")
CELL = re.compile(r'<td[^>]*><a href="(?P<full>[^"]+)"><img src="(?P<thumb>[^"]+)"[^>]*? alt="(?P<alt>[^"]*)"></a>'
                  r'<br><sub><a href="(?P<doc>[^"]+)">(?P<name>.*?)</a></sub></td>')


def here(link: str) -> str:
    """A link of docs/gallery.md as seen from the README."""
    return link[3:] if link.startswith("../") else link if re.match(r"[a-z]+:", link) else f"docs/{link}"


def groups(gallery: str) -> list[tuple[str, list[dict[str, str]]]]:
    out = []
    for part in re.split(r"^## ", gallery, flags=re.M)[1:]:
        name = part.split("\n", 1)[0].strip()
        if name == "Boxes on a text page":
            break
        cells = [m.groupdict() for m in CELL.finditer(part) if m["full"].endswith(".webp")
                 and m["full"].rsplit("/", 1)[-1] not in COLLAGES]
        if cells:
            out.append((name, cells))
    return out


def block(gallery: str) -> str:
    lines = [BEGIN]
    for name, cells in groups(gallery):
        lines += ["", f"**{name}**", "", "<table>"]
        for i in range(0, len(cells), COLUMNS):
            lines.append("<tr>")
            lines += [f'<td align="center" valign="top"><a href="{here(c["full"])}"><img src="{here(c["thumb"])}" '
                      f'width="200" alt="{c["alt"]}"></a><br><sub><a href="{here(c["doc"])}">{c["name"]}</a></sub></td>'
                      for c in cells[i:i + COLUMNS]]
            lines.append("</tr>")
        lines.append("</table>")
    return "\n".join([*lines, "", END])


def updated(readme: str, gallery: str) -> str:
    head, rest = readme.split(BEGIN, 1)
    return head + block(gallery) + rest.split(END, 1)[1]


def main() -> int:
    path = ROOT / "README.md"
    old = path.read_text(encoding="utf-8")
    new = updated(old, (ROOT / "docs" / "gallery.md").read_text(encoding="utf-8"))
    if "--write" in sys.argv[1:]:
        path.write_text(new, encoding="utf-8")
    elif new != old:
        print("README.md: the pages are not up to date, run scripts/readme-pages.py --write", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
