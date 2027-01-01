"""onthisday plugin: what happened on today's date, from Wikipedia through the Wikimedia "On this day" feed
(docs/plugins/onthisday.md).

Read-only, GET only, no key. ``https://<lang>.wikipedia.org/api/rest_v1/feed/onthisday/<type>/<MM>/<DD>``, and the
same feed on ``api.wikimedia.org`` when that path is gone. One request per type and day; the trimmed set is kept in
the plugin state. The text is untrusted: markup and unprintable characters are removed and the length is capped. No
pictures are fetched.
"""

from __future__ import annotations

import json
import re
import time
from datetime import date
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
from ttywall.plugins._common import PoliteError, PoliteFetch, sanitize
from ttywall.plugins._onthisday import OneWidget, TodayWidget, date_text, local_now

TYPES = ("selected", "events", "births", "deaths", "holidays")
KIND = {"selected": "event", "events": "event", "births": "birth", "deaths": "death", "holidays": "holiday"}
CREDIT, LICENCE = "Wikipedia contributors", "CC BY-SA 4.0"
STATE_LIMIT = 60_000

# the ``calm`` preset (English): entries that speak of war, violence, sexual violence, killing, disaster or death
CALM = re.compile(
    r"\b(?:wars?|warfare|battles?|kill(?:s|ed|ers?|ing|ings)?|dead(?:ly|lier|liest)?|deaths?|die[sd]?|dying|murder\w*|"
    r"massacr\w*|genocid\w*|holocaust|slaughter\w*|manslaughter|homicid\w*|femicides?|infanticides?|assassin\w*|"
    r"execut(?:e[ds]?|ing|ions?|ioners?)|lynch(?:es|ed|ing|ings| mobs?)|(?-i:lynch)|behead\w*|decapitat\w*|"
    r"guillotin\w*|hanged|hangings?|strangl\w*|suffocat\w*|garrot\w*|electrocut\w*|gassed|crucif\w*|bludgeon\w*|"
    r"stab(?:s|bed|bing|bings)?|slain|slay(?:s|ed|ing|ings|er|ers)?|poison(?:ed|ing|ings)?|"
    r"drown\w*|burn(?:ed|t) (?:alive|at the stake)|tortur\w*|pogrom\w*|atrocit\w*|ethnic cleansing|mass graves?|"
    r"firing squads?|martyred|fatal(?:ly|ity|ities)?|wound(?:s|ed|ing)?|injur(?:y|ies|ed|ing)|corpses?|"
    r"(?:gang[- ]?)?rap(?:e[sd]?|ing|ists?)|molest\w*|assault(?:s|ed|ing)?|incest\w*|pa?edophil\w*|"
    r"sex(?:ual(?:ly)?)?[- ](?:abus\w*|assault\w*|violen\w*|exploit\w*|slave\w*|offen[cds]\w*|crimes?|"
    r"traffick\w*|harass\w*|predators?|misconduct)|"
    r"child abuse|bomb(?:s|ed|ing|ings|er)?|attack(?:s|ed|ers?|ing)?|shoot(?:s|ers?|ing|ings)?|shot|"
    r"gun(?:ned|fire|fights?|shots?)|gunm[ae]n|"
    r"terror\w*|hijack\w*|hostages?|kidnap\w*|suicid\w*|invad\w*|invasions?|sieges?|besiege\w*|riots?|"
    r"rebel(?:s|lions?)?|revolt\w*|uprisings?|coups?|ambush\w*|air ?(?:raids?|strikes?)|"
    r"army|armies|troops|military|militants?|nazi\w*|crash(?:es|ed|ing)?|disasters?|accidents?|earthquakes?|tsunamis?|"
    r"hurricanes?|cyclones?|typhoons?|tornado(?:e?s)?|flood(?:s|ed|ing)?|famines?|epidemics?|pandemics?|fires?|"
    r"explo(?:de|des|ded|ding|sion|sions)|sank|sunk|sinks|sinking|collapse[sd]?|perish\w*|casualt\w*|victims?)\b",
    re.IGNORECASE)
WORDS_REVISION = 2       # part of the saved set's key: a set filtered by an older list is fetched again
FEW = 4                  # fewer than this left by the filter: the page says so (it shows one large and three beside it)
_TAG = re.compile(r"<[/!a-zA-Z][^<>]{0,200}>")
# "(pictured)", "(example pictured)": points at a picture of the feed, which is never shown
_PICTURED = re.compile(r"\s*\([^()]{0,60}\bpictured\b[^()]{0,60}\)", re.IGNORECASE)
# the space before a comma or full stop where the feed's text lost a part ("the choice of Ottawa , then"); a
# spaced ellipsis and words that begin with a full stop (".example") stay
_LOOSE = re.compile(r"(?<=[^\s.,]) +([,.])(?=$|[\s\"')\]\u2019\u201d])")


def clean(text: Any, limit: int) -> str:
    """One line of printable text without markup, at most ``limit`` characters: cut after a sentence when one ends
    in the second half, else at a word with an ellipsis."""
    if not isinstance(text, str):
        return ""
    s = _PICTURED.sub("", _TAG.sub("", text[:4000]))
    s = s.strip().replace(":\n", ": ").replace("\n", " · ")
    s = _LOOSE.sub(r"\1", " ".join(sanitize(s).split()))
    if len(s) <= limit:
        return s
    cut = s[:limit]
    stop = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if stop >= limit // 2:
        return cut[:stop + 1]
    cut = cut[:limit - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space >= limit // 2 else cut).rstrip(" ,;:·") + "…"


def _year(value: Any, latest: int) -> int | None:
    return value if type(value) is int and -10000 < value <= latest and value != 0 else None


def spread(rows: list, n: int) -> list:
    """``n`` rows evenly from the whole list (the feed runs newest first: the first ``n`` would all be recent)."""
    if len(rows) <= n:
        return rows
    return [rows[int((i + 0.5) * len(rows) / n)] for i in range(n)]


def entries_of(doc: Any, kind: str, *, latest: int, max_chars: int, exclude: Callable[[str], bool],
               dropped: set[str]) -> list[dict[str, Any]]:
    """The entries of one type of the feed's answer, filtered and cut; the text of each one the filter leaves out
    goes into ``dropped``. ``ValueError`` when it is not that answer."""
    rows = doc.get(kind) if isinstance(doc, Mapping) else None
    if not isinstance(rows, list):
        raise ValueError("Wikimedia: the answer has no list of entries")
    name = KIND[kind]
    out = []
    for row in rows[:2000]:
        if not isinstance(row, Mapping) or not isinstance(row.get("text"), str):
            continue
        year = None if name == "holiday" else _year(row.get("year"), latest)
        if name != "holiday" and year is None:
            continue
        full = " ".join(row["text"][:4000].split())
        text = clean(row["text"], max_chars)
        if not text:
            continue
        if exclude(full):
            dropped.add(text)
        else:
            out.append({"year": year, "kind": name, "text": text})
    return out


def english(language: str) -> bool:
    return language.split("-")[0] == "en"


def excluder(calm: bool, words: list[str]) -> Callable[[str], bool]:
    mine = [re.compile(rf"(?<!\w){re.escape(w)}(?!\w)", re.IGNORECASE) for w in (str(w).strip() for w in words) if w]
    return lambda text: bool(calm and CALM.search(text)) or any(r.search(text) for r in mine)


class OnThisDayPlugin(Plugin):
    api = 1
    name = "onthisday"
    title = "On this day"
    category = "time"
    summary = "What happened on today's date: events from Wikipedia."
    keywords = ("history", "anniversary", "wikipedia", "today", "calendar", "holidays", "born")
    page_scenes = ("onthisday",)
    default_interval = 60.0      # only the date is checked: the feed is asked once a day
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "language": {"type": "string", "pattern": "^[a-z]{2,3}(-[a-z]{2,8})?$", "default": "en",
                         "title": "Language",
                         "description": "Wikipedia language code. The feed exists for some only: en, de, fr, es, "
                                        "pt, ru, sv, ar, bs, it, tr, uk", "x-ttywall": {"order": 1}},
            "types": {"type": "array", "items": {"type": "string", "enum": list(TYPES)}, "uniqueItems": True, "minItems": 1,
                      "default": ["selected"], "title": "What to show",
                      "description": "selected (the editors' pick), events, births, deaths, holidays",
                      "x-ttywall": {"order": 2}},
            "calm": {"type": "boolean", "default": True, "title": "Calm",
                     "description": "Leaves out wars, violence, disasters and deaths by a list of words (not every "
                                    "case is caught). On unless you say no, when the language is English; other "
                                    "languages are not filtered: use Leave out", "x-ttywall": {"order": 3}},
            "exclude": {"type": "array", "items": {"type": "string", "minLength": 2, "maxLength": 40},
                        "maxItems": 50, "title": "Leave out",
                        "description": "Entries with one of these words or phrases are not shown",
                        "x-ttywall": {"order": 4}},
            "max_items": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8, "title": "Entries per type",
                          "description": "Picked evenly over the centuries", "x-ttywall": {"order": 5}},
            "max_chars": {"type": "integer", "minimum": 60, "maximum": 400, "default": 220,
                          "title": "Longest text", "description": "Characters per entry",
                          "x-ttywall": {"order": 6}},
            "rotate_seconds": {"type": "integer", "minimum": 10, "maximum": 3600, "default": 120,
                               "title": "Change every", "x-ttywall": {"order": 7, "unit": "seconds"}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "Whose midnight starts the new day. Empty: the server's",
                         "x-ttywall": {"order": 8}},
            "url": {"type": "string", "format": "uri", "title": "Service URL",
                    "description": "Only for a mirror or a test server: <url>/<type>/<MM>/<DD>",
                    "x-ttywall": {"order": 9, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._fetch_polite = PoliteFetch(per_hour=30)
        self._table: dict[str, Any] | None = None
        self._loaded = False
        self._published = False

    @classmethod
    def check_config(cls, opts: Mapping[str, Any]) -> Any:
        if str(opts.get("language") or "en").split("-")[0] == "zh":
            return ("language",), "the wall's fonts have no Chinese characters"
        if opts.get("calm") and not english(str(opts.get("language") or "en")):
            return ("calm",), "calm knows English words only: use exclude for other languages"
        return None

    @staticmethod
    def _options(ctx: Context) -> dict[str, Any]:
        c = ctx.config
        types = [t for t in TYPES if t in (c.get("types") or ["selected"])]
        language = str(c.get("language") or "en")
        calm = english(language) if c.get("calm") is None else bool(c["calm"])
        if calm:
            types = [t for t in types if t != "deaths"] or ["selected"]
        return {"language": language, "types": types, "calm": calm,
                "exclude": [str(w) for w in c.get("exclude") or []], "max_items": int(c.get("max_items") or 8),
                "max_chars": int(c.get("max_chars") or 220), "url": str(c.get("url") or "").rstrip("/")}

    async def _get(self, ctx: Context, o: Mapping[str, Any], kind: str, day: date) -> Any:
        lang, path = o["language"], f"{kind}/{day.month:02d}/{day.day:02d}"
        urls = [f"{o['url']}/{path}"] if o["url"] else [
            f"https://{lang}.wikipedia.org/api/rest_v1/feed/onthisday/{path}",
            f"https://api.wikimedia.org/feed/v1/wikipedia/{lang}/onthisday/{path}"]
        for n, url in enumerate(urls):
            try:
                body = await self._fetch_polite.get(ctx.http(), url, headers={"Accept": "application/json"},
                                                    what="Wikimedia")
            except PoliteError as e:
                if e.status in (404, 410) and n + 1 < len(urls):
                    continue
                if e.status == 404:
                    raise ValueError(f"Wikimedia has no 'on this day' feed for language {lang}") from None
                if e.status == 401:
                    raise AuthError("Wikimedia answered 401") from None
                raise
            try:
                return json.loads(body)
            except (ValueError, RecursionError):
                raise ValueError("Wikimedia: the answer is not JSON") from None

    async def _fetch(self, ctx: Context, o: Mapping[str, Any], day: date) -> dict[str, Any]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        skip = excluder(o["calm"], o["exclude"])
        dropped: set[str] = set()
        passed: dict[str, set[str]] = {}      # by kind, before the pick of ``max_items``
        for kind in o["types"]:
            doc = await self._get(ctx, o, kind, day)
            rows = entries_of(doc, kind, latest=day.year, max_chars=o["max_chars"], exclude=skip, dropped=dropped)
            passed.setdefault(KIND[kind], set()).update(e["text"] for e in rows)
            for e in spread(rows, o["max_items"]):
                if e["text"] not in seen:       # "selected" and "events" share entries
                    seen.add(e["text"])
                    out.append(e)
        out.sort(key=lambda e: (e["year"] is None, e["year"] or 0))
        while len(json.dumps(out)) > STATE_LIMIT:
            out = spread(out, len(out) * 3 // 4)
        # what turns on the page: events, else births and deaths, else holidays (as in render/onthisdaymodel.py)
        main = next((n for n in (len(passed.get("event", ())),
                                 len(passed.get("birth", ())) + len(passed.get("death", ())),
                                 len(passed.get("holiday", ()))) if n), 0)
        return {"day": day.isoformat(), "key": self._key(o), "entries": out, "fetched": int(self._now()),
                "few": bool(dropped) and main < FEW}

    @staticmethod
    def _key(o: Mapping[str, Any]) -> str:
        return json.dumps({**o, "words": WORDS_REVISION}, sort_keys=True)

    def _saved(self, ctx: Context, o: Mapping[str, Any]) -> dict[str, Any] | None:
        """The set of an earlier run, only when it was made with the same options."""
        t = ctx.load_state()
        ok = isinstance(t, dict) and t.get("key") == self._key(o) and isinstance(t.get("entries"), list) \
            and isinstance(t.get("day"), str) and isinstance(t.get("fetched"), int)
        return t if ok else None

    def _snapshot(self, ctx: Context, o: Mapping[str, Any], table: Mapping[str, Any]) -> Snapshot:
        words = ["calm"] if o["calm"] else []
        if o["exclude"]:
            words.append(f"{len(o['exclude'])} excluded word{'s' if len(o['exclude']) > 1 else ''}")
        return Snapshot(facts={
            "onthisday_date": table["day"], "tz": str(ctx.config.get("timezone") or ""), "language": o["language"],
            "entries": table["entries"], "count": len(table["entries"]), "filtered": ", ".join(words),
            "few": bool(table.get("few")),
            "fetched": table["fetched"], "rotate_seconds": int(ctx.config.get("rotate_seconds") or 120),
            "credit": CREDIT, "licence": LICENCE, "credit_required": True})

    def _today(self, ctx: Context) -> date:
        return local_now(str(ctx.config.get("timezone") or ""), self._now()).date()

    async def poll(self, ctx: Context) -> Snapshot:
        o = self._options(ctx)
        day = self._today(ctx)
        if not self._loaded:
            self._table, self._loaded = self._saved(ctx, o), True
        if self._table is None or self._table["day"] != day.isoformat():
            try:
                self._table = await self._fetch(ctx, o, day)
            except Exception:
                # after a restart the widgets still get the earlier day's set, which they show as old
                if self._table is not None and not self._published:
                    self._published = True
                    ctx.publish(self._snapshot(ctx, o, self._table))
                raise
            ctx.save_state(self._table)
        self._published = True
        return self._snapshot(ctx, o, self._table)

    async def test(self, ctx: Context) -> str:
        o = self._options(ctx)
        day = self._today(ctx)
        table = await self._fetch(ctx, o, day)
        return f"connected; {date_text(day)}: {len(table['entries'])} entries pass the filter"


OnThisDayPlugin.widgets = {"today": TodayWidget, "one": OneWidget}
