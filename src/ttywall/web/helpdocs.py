"""The bundled documentation inside the app (``/help``): ``docs/*.md`` and ``docs/plugins/*.md`` as safe HTML, with search.

No markdown library and no raw HTML: every character of the source is escaped, only the constructs below become tags
(headings, paragraphs, lists, fenced and inline code, tables, bold, italics, links). Links to other bundled pages stay
inside ``help?doc=``, ``http(s)`` links open in a new tab, every other target (``javascript:``, ``data:``) is dropped.
Images are shown as their alt text. Nothing is fetched from the network.
"""

from __future__ import annotations

import functools
import html
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

SKIP_DIRS = {"design", "images"}


def _is_marker(line: str) -> bool:
    """A one-line marker of a generated part (``<!-- BEGIN GENERATED:options -->``): not shown. Not a filter: every
    other line is escaped, so a comment this misses is shown as text, never passed through."""
    t = line.strip()
    return t.startswith("<!--") and t.endswith("-->")


def docs_dir() -> Path | None:
    """``$TTYWALL_DOCS_DIR``, else ``docs/`` of the source tree, else ``/app/docs`` (the image)."""
    cands = []
    if os.environ.get("TTYWALL_DOCS_DIR"):
        cands.append(Path(os.environ["TTYWALL_DOCS_DIR"]))
    cands += [Path(__file__).resolve().parents[3] / "docs", Path("/app/docs")]
    for c in cands:
        if (c / "plugins.md").is_file():
            return c
    return None


@dataclass
class Doc:
    slug: str  # "plugins/camera"
    title: str
    text: str
    sections: list[tuple[str, str, str]] = field(default_factory=list)  # (anchor, heading, body text)


def _plain(h: str) -> str:
    """A heading without its markup; underscores inside a name (``http_snapshot``) stay."""
    return re.sub(r"[`*]|(?<!\w)_+|_+(?!\w)", "", h)


def _anchor(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", h.lower()).strip("-")


def _title(text: str, slug: str) -> str:
    m = re.search(r"^#\s+(.+)$", text, re.M)
    return _plain(m.group(1)).strip() if m else slug


def _sections(text: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, list[str]]] = [("", "", [])]
    fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        m = None if fence else re.match(r"#{1,4}\s+(.+?)\s*#*$", line)
        if not fence and _is_marker(line):
            continue
        if m:
            h = _plain(m.group(1))
            out.append((_anchor(h), h, []))
        else:
            out[-1][2].append(line)
    return [(a, h, "\n".join(b)) for a, h, b in out]


def load_docs(root: Path | None = None) -> dict[str, Doc]:
    root = root or docs_dir()
    docs: dict[str, Doc] = {}
    if root is None:
        return docs
    for p in sorted(root.rglob("*.md")):
        rel = p.relative_to(root)
        if rel.parts[0] in SKIP_DIRS or len(rel.parts) > 2:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        slug = rel.with_suffix("").as_posix()
        docs[slug] = Doc(slug, _title(text, slug), text, _sections(text))
    return docs


@functools.lru_cache(maxsize=1)
def cached_docs() -> dict[str, Doc]:
    """The documents, read once per process (they are bundled with the version that runs)."""
    return load_docs()


_INLINE = re.compile(r"(`[^`]+`)|!?\[([^\]]*)\]\(([^)\s]*)(?:\s+\"[^\"]*\")?\)|\*\*([^*]+)\*\*|(?<![\w*])\*([^*\s][^*]*)\*(?![\w*])")


def _href(target: str, slug: str) -> tuple[str, bool] | None:
    """(href, external) for a link target, None for one that must not become a link."""
    t = target.strip()
    if re.match(r"https?://", t, re.I):
        return html.escape(t, quote=True), True
    if t.startswith("#"):
        return "#" + quote(t[1:], safe="-_"), False
    if re.match(r"^[a-z][a-z0-9+.-]*:", t, re.I) or t.startswith("//"):
        return None
    path, _, frag = t.partition("#")
    if not path.endswith(".md"):
        return None
    base = Path(slug).parent
    parts: list[str] = []
    for seg in (base / path).as_posix().split("/"):
        if seg == "..":
            if parts:
                parts.pop()
        elif seg not in ("", "."):
            parts.append(seg)
    target_slug = "/".join(parts)[:-3]
    return "help?doc=" + quote(target_slug, safe="/") + ("#" + quote(frag, safe="-_") if frag else ""), False


def inline(s: str, slug: str = "") -> str:
    out, pos = [], 0
    for m in _INLINE.finditer(s):
        out.append(html.escape(s[pos:m.start()]))
        pos = m.end()
        if m.group(1):
            out.append("<code>" + html.escape(m.group(1)[1:-1]) + "</code>")
        elif m.group(4) is not None:
            out.append("<strong>" + html.escape(m.group(4)) + "</strong>")
        elif m.group(5) is not None:
            out.append("<em>" + html.escape(m.group(5)) + "</em>")
        elif m.group(0).startswith("!"):
            out.append(html.escape(m.group(2)))
        else:
            label = html.escape(m.group(2))
            h = _href(m.group(3), slug)
            if h is None:
                out.append(label)
            elif h[1]:
                out.append(f'<a href="{h[0]}" target="_blank" rel="noopener noreferrer">{label}</a>')
            else:
                out.append(f'<a href="{h[0]}">{label}</a>')
    out.append(html.escape(s[pos:]))
    return "".join(out)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def render_markdown(text: str, slug: str = "") -> str:
    lines = text.splitlines()
    out: list[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if line.lstrip().startswith("```"):
            i += 1
            code = []
            while i < n and not lines[i].lstrip().startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            out.append("<pre><code>" + html.escape("\n".join(code)) + "</code></pre>")
        elif not line.strip() or _is_marker(line):
            i += 1
        elif (m := re.match(r"(#{1,6})\s+(.+?)\s*#*$", line)):
            lvl = min(len(m.group(1)) + 1, 6)  # the page title is the h1 of the template
            plain = _plain(m.group(2))
            out.append(f'<h{lvl} id="{_anchor(plain)}">{inline(m.group(2), slug)}</h{lvl}>')
            i += 1
        elif line.lstrip().startswith("|") and i + 1 < n and re.match(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", lines[i + 1]):
            head = _cells(line)
            i += 2
            rows = []
            while i < n and lines[i].lstrip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            t = "<div class=\"doc-table\"><table><thead><tr>" + "".join(f"<th>{inline(c, slug)}</th>" for c in head) + "</tr></thead><tbody>"
            for r in rows:
                t += "<tr>" + "".join(f"<td>{inline(c, slug)}</td>" for c in r) + "</tr>"
            out.append(t + "</tbody></table></div>")
        elif re.match(r"^\s*([-*]|\d+\.)\s+", line):
            ordered = bool(re.match(r"^\s*\d+\.", line))
            items: list[str] = []
            while i < n and lines[i].strip():
                m = re.match(r"^\s*(?:[-*]|\d+\.)\s+(.*)$", lines[i])
                if m:
                    items.append(m.group(1))
                elif lines[i].startswith((" ", "\t")) and items:
                    items[-1] += " " + lines[i].strip()
                else:
                    break
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{inline(x, slug)}</li>" for x in items) + f"</{tag}>")
        elif line.startswith(">"):
            q = []
            while i < n and lines[i].startswith(">"):
                q.append(lines[i].lstrip("> "))
                i += 1
            out.append("<blockquote><p>" + inline(" ".join(q), slug) + "</p></blockquote>")
        else:
            para = []
            while i < n and lines[i].strip() and not lines[i].lstrip().startswith(("```", "#", "|", ">")) \
                    and not re.match(r"^\s*([-*]|\d+\.)\s+", lines[i]) and not _is_marker(lines[i]):
                para.append(lines[i].strip())
                i += 1
            if not para:  # a stray line that matched none of the starts above
                para.append(lines[i].strip())
                i += 1
            out.append("<p>" + inline(" ".join(para), slug) + "</p>")
    return "\n".join(out)


def search(docs: dict[str, Doc], query: str, limit: int = 30) -> list[dict]:
    """Sections that contain every word of the query (case-insensitive), best first: heading and title hits count more."""
    words = [w for w in re.split(r"\s+", query.lower().strip()) if w]
    if not words:
        return []
    hits = []
    for d in docs.values():
        for anchor, heading, body in d.sections:
            hay = (heading + "\n" + body).lower()
            if not all(w in hay or w in d.slug.lower() or w in d.title.lower() for w in words):
                continue
            score = sum(hay.count(w) for w in words) + 8 * sum(w in heading.lower() for w in words) \
                + 4 * sum(w in d.title.lower() or w in d.slug.lower() for w in words)
            first = min((hay.find(w) for w in words if w in hay), default=-1)
            snippet = ""
            if first >= 0:
                src = (heading + "\n" + body) if first < len(heading) else body
                at = first if first < len(heading) else first - len(heading) - 1
                at = max(at, 0)
                start = max(0, at - 60)
                if start:  # begin at a word, not in the middle of one
                    sp = src.find(" ", start, at)
                    start = sp + 1 if sp >= 0 else start
                snippet = re.sub(r"\s+", " ", re.sub(r"[`*|#]+|-{3,}", " ", src[start:at + 140])).strip()
                snippet = ("... " if start else "") + snippet + (" ..." if at + 140 < len(src) else "")
            hits.append({"slug": d.slug, "doc": d.title, "anchor": anchor, "heading": heading or d.title,
                         "snippet": snippet, "score": score})
    hits.sort(key=lambda h: -h["score"])
    return hits[:limit]
