"""RSS/Atom reading shared by ``statuspage`` and ``rss``: a parser that refuses every DOCTYPE and entity declaration,
element text without mark-up and feed times. Pure functions of the bytes of a document."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any
from xml.parsers import expat

from ttywall.plugins._common import parse_iso

_TAG = re.compile(r"<[^<>]*>")       # no "<" inside: linear on a huge "<<<<"
_GAP = re.compile(r"\x00+([,.;:!?)]?)")      # where tags were; "<b>word</b>, next" gets no space before the comma
_COMMENT = re.compile(r"<!--.*?(?:-->|$)", re.S)
_HIDDEN = re.compile(r"<(script|style)\b[^>]*>.*?(</\1\s*>|$)", re.I | re.S)
MAX_TEXT_IN = 20_000        # characters of one element that are cleaned


class NoDTD(ValueError):
    pass


def xml_tree(raw: bytes, what: str = "the feed") -> ET.Element:
    """Parse with expat directly so that any DOCTYPE, entity or notation declaration stops the parse whatever the
    document's encoding (a byte search for ``<!DOCTYPE`` misses UTF-16); only the five predefined entities remain."""
    def refuse(*_a: Any) -> None:
        raise NoDTD(f"{what} carries a DOCTYPE or entity declaration; refused")

    tb = ET.TreeBuilder()
    p = expat.ParserCreate(namespace_separator="}")
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    p.StartDoctypeDeclHandler = refuse
    p.EntityDeclHandler = refuse
    p.UnparsedEntityDeclHandler = refuse
    p.NotationDeclHandler = refuse
    p.ExternalEntityRefHandler = refuse
    p.StartElementHandler = lambda tag, attrs: tb.start(tag, attrs)
    p.EndElementHandler = lambda tag: tb.end(tag)
    p.CharacterDataHandler = tb.data
    p.Parse(raw, True)
    return tb.close()


def local(tag: str) -> str:
    return tag.rpartition("}")[2].lower()


def plain(text: str) -> str:
    """One line of text from a string that may hold HTML: no mark-up, no scripts, entities resolved, single spaces,
    printable characters only."""
    if len(text) > MAX_TEXT_IN:
        text = text[:MAX_TEXT_IN]
        if text.rfind("<") > text.rfind(">"):       # cut inside a tag, such as a picture written into its src
            text = text[:text.rfind("<")]
    text = _HIDDEN.sub(" ", _COMMENT.sub(" ", text))
    text = _GAP.sub(lambda m: m[1] or " ", _TAG.sub("\x00", text))
    text = " ".join(html.unescape(text).split())
    return "".join(ch for ch in text if ch.isprintable())


def text_of(el: ET.Element | None) -> str:
    return "" if el is None else plain("".join(el.itertext()))


def stamp(text: str) -> float | None:
    """A feed time (ISO 8601 or RFC 822) as epoch seconds."""
    if not text:
        return None
    dt = parse_iso(text) if text[:1].isdigit() else None
    if dt is None:
        try:
            dt = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None
