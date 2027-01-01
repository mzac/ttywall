"""The ``museum`` source's providers (#816; docs/plugins/museum.md): The Met and the Cleveland Museum of Art, their
answers turned into ``Work`` records, the filters, and the ``label`` and ``work`` widgets.

A work is accepted only when the museum itself marks it: The Met ``isPublicDomain`` true, Cleveland
``share_license_status`` ``CC0``. Anything else, a missing mark included, is dropped before its picture address is kept.
A picture address must be on the museum's own picture host. All text from a museum is untrusted: tags stripped,
control characters removed, length limited."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlencode, urlsplit

from ttywall.core.messages import clean
from ttywall.core.state import SourceState
from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
from ttywall.plugins._camera import CameraWidget
from ttywall.plugins._common import C_DIM, C_GREY, C_WHITE, C_YELLOW, notice

MET_API = "https://collectionapi.metmuseum.org"
CLEVELAND_API = "https://openaccess-api.clevelandart.org"
PROVIDERS = ("cleveland", "met")
TYPES = ("paintings", "prints", "drawings", "textiles", "any")
ORIENTATIONS = ("any", "landscape", "portrait")
MUSEUMS = {"met": "The Metropolitan Museum of Art", "cleveland": "The Cleveland Museum of Art"}
IMAGE_HOSTS = {"met": ("images.metmuseum.org", "images2.metmuseum.org"),
               "cleveland": ("openaccess-cdn.clevelandart.org",)}
LIST_SIZE = 500                       # works asked for once a day
MET_DEPARTMENTS = {name.lower(): n for n, name in (
    (1, "American Decorative Arts"), (3, "Ancient West Asian Art"), (4, "Arms and Armor"),
    (5, "Arts of Africa, Oceania, and the Americas"), (6, "Asian Art"), (7, "The Cloisters"), (8, "The Costume Institute"),
    (9, "Drawings and Prints"), (10, "Egyptian Art"), (11, "European Paintings"),
    (12, "European Sculpture and Decorative Arts"), (13, "Greek and Roman Art"), (14, "Islamic Art"),
    (15, "The Robert Lehman Collection"), (16, "The Libraries"), (17, "Medieval Art"), (18, "Musical Instruments"),
    (19, "Photographs"), (21, "Modern Art"))}
_MET_MEDIUM = {"paintings": "Paintings", "prints": "Prints", "drawings": "Drawings", "textiles": "Textiles"}
_CLEVELAND_TYPE = {"paintings": "Painting", "prints": "Print", "drawings": "Drawing", "textiles": "Textile"}
_CLEVELAND_FIELDS = ("id,title,creators,creation_date,technique,department,type,culture,share_license_status,images,"
                     "description")

# The ``family`` preset: plain words, matched whole. EXPLICIT is looked for in every text of a work, SUBJECTS only in
# its title and subject tags (a description says "after his death" of many a landscape). A word list cannot see the
# picture: it lowers the chance, it does not promise.
FAMILY_EXPLICIT = ("nude", "nudes", "nudity", "naked", "erotic", "erotica", "shunga")
FAMILY_SUBJECTS = ("bather", "bathers", "bathing", "odalisque", "bacchanal", "bacchanalia", "venus", "leda", "danae",
                   "danaë", "susanna", "lucretia", "rape", "abduction", "brothel", "crucifixion", "crucified",
                   "martyrdom", "martyr", "beheading", "beheaded", "decapitation", "severed", "execution", "massacre",
                   "slaughter", "murder", "suicide", "death", "dead", "dying", "corpse", "skull", "skeleton", "torture",
                   "flagellation", "violence", "battle")
FAMILY_DEPARTMENTS = ("arms and armor",)


@dataclass(frozen=True)
class Work:
    id: str
    title: str
    artist: str
    date: str
    medium: str
    image: str                         # picture address; never published
    size: tuple[float, float] | None   # width, height (any unit), when the museum says
    title_text: str                    # title and subject tags, for the filters
    all_text: str                      # every text of the work, for the filters


def text(value: Any, limit: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    return clean(html.unescape(re.sub(r"<[^>]{0,200}>", "", value[:4000])), limit)


def image_ok(url: Any, provider: str, mirror: str = "") -> str:
    """``url`` when it is on the museum's picture host (or the mirror's, for tests), else ``""``."""
    if not isinstance(url, str) or len(url) > 1000:
        return ""
    try:
        u = urlsplit(url)
    except ValueError:                                  # one broken address must not cost the whole list
        return ""
    if u.username or u.password:
        return ""
    if mirror:
        m = urlsplit(mirror)
        return url if (u.scheme, u.netloc) == (m.scheme, m.netloc) else ""
    return url if u.scheme == "https" and u.netloc.lower() in IMAGE_HOSTS[provider] else ""


def _number(value: Any) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if 0 < n < 1e7 else 0.0


# ---- The Met ------------------------------------------------------------------------------------------------------


def met_search(base: str, o: Mapping[str, Any], offset: int) -> str:
    q: dict[str, Any] = {"q": o.get("keyword") or "*", "hasImages": "true", "isPublicDomain": "true"}
    department = str(o.get("department") or "").strip().lower()
    if department:
        q["departmentId"] = MET_DEPARTMENTS[department]
    if o.get("kind", "paintings") in _MET_MEDIUM:
        q["medium"] = _MET_MEDIUM[o.get("kind", "paintings")]
    if o.get("from_year") is not None or o.get("to_year") is not None:       # the API wants both
        q["dateBegin"] = int(o.get("from_year") if o.get("from_year") is not None else -10000)
        q["dateEnd"] = int(o.get("to_year") if o.get("to_year") is not None else 2100)
    q.update(offset=offset, limit=LIST_SIZE)
    return f"{base}/public/collection/v1.1/search?{urlencode(q)}"


def met_ids(doc: Any) -> tuple[list[str], int]:
    """``(ids, total)`` of a search answer."""
    if not isinstance(doc, Mapping) or not isinstance(doc.get("total"), int):
        raise ValueError("The Met: the search answer is not as expected")
    ids = doc.get("objectIDs") or []
    if not isinstance(ids, list):
        raise ValueError("The Met: the search answer is not as expected")
    return [str(i) for i in ids[:LIST_SIZE] if type(i) is int and 0 < i < 10**9], doc["total"]


def met_work(doc: Any, mirror: str = "") -> Work | None:
    """The object record as a ``Work``; None unless it is marked public domain and has a picture."""
    if not isinstance(doc, Mapping) or doc.get("isPublicDomain") is not True or type(doc.get("objectID")) is not int:
        return None
    image = image_ok(doc.get("primaryImageSmall"), "met", mirror)
    if not image:
        return None
    title = text(doc.get("title"), 160) or "Untitled"
    name = text(doc.get("artistDisplayName"), 100)
    artist = " ".join(filter(None, (text(doc.get("artistPrefix"), 40), name))) if name else \
        text(doc.get("culture"), 100) or "Unknown artist"
    tags = doc.get("tags") if isinstance(doc.get("tags"), list) else []
    subjects = " ".join([title, *(text(t.get("term"), 60) for t in tags[:40] if isinstance(t, Mapping))])
    size = None
    for m in doc.get("measurements") if isinstance(doc.get("measurements"), list) else []:
        values = m.get("elementMeasurements") if isinstance(m, Mapping) else None
        if isinstance(values, Mapping) and m.get("elementName") in ("Overall", "Image", "Sheet"):
            w, h = _number(values.get("Width")), _number(values.get("Height"))
            if w and h:
                size = (w, h)
                break
    medium = text(doc.get("medium"), 100)
    more = (text(doc.get(k), 200) for k in ("department", "culture", "objectName", "classification"))
    return Work(str(doc["objectID"]), title, artist, text(doc.get("objectDate"), 80), medium, image, size,
                subjects, " ".join([subjects, artist, medium, *more]))


# ---- Cleveland ----------------------------------------------------------------------------------------------------


def cleveland_list(base: str, o: Mapping[str, Any], skip: int) -> str:
    q: dict[str, Any] = {"cc0": 1, "has_image": 1}
    if o.get("kind", "paintings") in _CLEVELAND_TYPE:
        q["type"] = _CLEVELAND_TYPE[o.get("kind", "paintings")]
    if o.get("department"):
        q["department"] = str(o["department"]).strip()
    if o.get("keyword"):
        q["q"] = o["keyword"]
    if o.get("from_year") is not None:
        q["created_after"] = int(o["from_year"])
    if o.get("to_year") is not None:
        q["created_before"] = int(o["to_year"])
    q.update(limit=LIST_SIZE, skip=skip, fields=_CLEVELAND_FIELDS)
    return f"{base}/api/artworks/?{urlencode(q)}"


def cleveland_works(doc: Any, mirror: str = "") -> tuple[list[Work], int]:
    """``(works, total)``: only rows marked ``CC0`` that have a web-size picture."""
    info = doc.get("info") if isinstance(doc, Mapping) else None
    if not isinstance(info, Mapping) or not isinstance(info.get("total"), int) or not isinstance(doc.get("data"), list):
        raise ValueError("Cleveland: the answer is not as expected")
    out = []
    for row in doc["data"][:LIST_SIZE]:
        if not isinstance(row, Mapping) or row.get("share_license_status") != "CC0" or type(row.get("id")) is not int:
            continue
        images = row.get("images")
        web = images.get("web") if isinstance(images, Mapping) else None
        image = image_ok(web.get("url"), "cleveland", mirror) if isinstance(web, Mapping) else ""
        if not image:
            continue
        title = text(row.get("title"), 160) or "Untitled"
        artist = ""
        creators = row.get("creators")
        if isinstance(creators, list) and creators and isinstance(creators[0], Mapping):
            c = creators[0]
            name = text(c.get("name"), 100) or text(c.get("description"), 160).split(" (")[0]
            if name:
                artist = " ".join(filter(None, (text(c.get("qualifier"), 40), name)))
        culture = row.get("culture")
        culture = text(culture[0], 100) if isinstance(culture, list) and culture else text(culture, 100)
        w, h = _number(web.get("width")), _number(web.get("height"))
        medium = text(row.get("technique"), 100)
        more = (text(row.get("department"), 100), culture, text(row.get("type"), 60), text(row.get("description"), 2000))
        out.append(Work(str(row["id"]), title, artist or culture or "Unknown artist",
                        text(row.get("creation_date"), 80), medium, image, (w, h) if w and h else None, title,
                        " ".join([title, artist, medium, *more])))
    return out, info["total"]


# ---- filters ------------------------------------------------------------------------------------------------------


def _words(words: Any) -> "re.Pattern[str] | None":
    found = [re.escape(w.strip()) for w in words if isinstance(w, str) and w.strip()]
    return re.compile(r"(?<!\w)(?:" + "|".join(found) + r")(?!\w)", re.I) if found else None


_EXPLICIT, _SUBJECTS, _DEPARTMENTS = _words(FAMILY_EXPLICIT), _words(FAMILY_SUBJECTS), _words(FAMILY_DEPARTMENTS)


def allowed(work: Work, o: Mapping[str, Any]) -> bool:
    """The ``family`` preset (on by default), the user's ``exclude`` words and the ``orientation``."""
    if o.get("family", True) and (_EXPLICIT.search(work.all_text) or _SUBJECTS.search(work.title_text)  # type: ignore[union-attr]
                                  or _DEPARTMENTS.search(work.all_text)):  # type: ignore[union-attr]
        return False
    mine = _words(o.get("exclude") or ())
    if mine is not None and mine.search(work.all_text):
        return False
    orientation = o.get("orientation") or "any"
    if orientation != "any":
        if work.size is None:
            return False
        w, h = work.size
        return w > h if orientation == "landscape" else h > w
    return True


# ---- widgets ------------------------------------------------------------------------------------------------------


class LabelWidget:
    """``<source>.label``: title, artist, date, medium and museum of the work that is up: the text version of the
    museum page, as text cannot show the picture."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (60, 8))
    shows_credit = True

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        title = str(f.get("title") or "")
        if not title:
            notice(canvas, view, "no work yet")
            return
        when = ", ".join(str(f[k]) for k in ("date", "medium") if f.get(k))
        lines = [(title, C_WHITE, True), (str(f.get("artist") or ""), C_WHITE, False), (when, C_GREY, False),
                 (str(f.get("museum") or ""), C_DIM, False)]
        if view.status.state is not SourceState.FRESH:
            lines.append(("not updated: the museum cannot be read", C_YELLOW, False))
        lines = [row for row in lines if row[0]]
        top = max(0, (canvas.h - len(lines)) // 2)
        for y, (line, colour, bold) in enumerate(lines[:max(0, canvas.h)]):
            canvas.text_ellipsis(0, top + y, line, canvas.w, colour, bold=bold)


class WorkWidget(CameraWidget):
    """``<source>.work``: the work as a box of a page (a pixel box, as a camera box); two lines of text on text
    displays."""

    pixel_noise = False
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "fit": {"enum": ["fit", "fill"], "default": "fit", "title": "Fit",
                "description": "fit = the whole work on black bars, fill = crop to the box"},
        "caption": {"type": "boolean", "default": True, "title": "Title and artist on the picture"}}}
    size_hints = SizeHints((24, 6), (60, 20))

    def __init__(self, options: Any = None) -> None:
        super().__init__({**(options or {}), "camera": "work", "interval": 60})

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        lines = [str(f.get("title") or "no work yet"), str(f.get("artist") or "")]
        lines = [x for x in lines if x]
        top = max(0, (canvas.h - len(lines)) // 2)
        for i, line in enumerate(lines[:max(0, canvas.h)]):
            canvas.text_ellipsis(max(0, (canvas.w - len(line)) // 2), top + i, line, canvas.w,
                                 C_WHITE if i == 0 else C_GREY)
