"""An invented Greek list for the word wall page (#828), built with the plugin's own snapshot so the facts are what a
display gets. 9 November 2026, a Monday, with six cards that were new the day before."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core import boards as B
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.wordwall import WordWallPlugin, board_def
from ttywall.render import gfx

NOW = datetime(2026, 11, 9, 9, 12, tzinfo=timezone.utc).timestamp()
TITLE = "Word wall"
NOTE = "noun, feminine"
ROWS = [
    ["ψωμί", "psomí", "bread", "Το ψωμί είναι ακόμα ζεστό.", "The bread is still warm.", "noun, neuter"],
    ["νερό", "neró", "water", "Θέλω ένα ποτήρι νερό.", "I would like a glass of water.", "noun, neuter"],
    ["ήλιος", "ílios", "sun", "Ο ήλιος βγήκε πάλι.", "The sun is out again.", "noun, masculine"],
    ["βιβλίο", "vivlío", "book", "Το βιβλίο είναι στο τραπέζι.", "The book is on the table.", "noun, neuter"],
    ["δρόμος", "drómos", "road", "Ο δρόμος είναι στενός.", "The road is narrow.", "noun, masculine"],
    ["σπίτι", "spíti", "house", "Το σπίτι έχει μπλε πόρτα.", "The house has a blue door.", "noun, neuter"],
    ["θάλασσα", "thálassa /ˈθalasa/", "sea", "Η θάλασσα είναι ήρεμη σήμερα.", "The sea is calm today.", NOTE],
    ["βουνό", "vounó", "mountain", "Το βουνό έχει χιόνι.", "There is snow on the mountain.", "noun, neuter"],
    ["δέντρο", "déntro", "tree", "Το δέντρο είναι ψηλό.", "The tree is tall.", "noun, neuter"],
    ["πόρτα", "pórta", "door", "Κλείσε την πόρτα.", "Close the door.", NOTE],
    ["φεγγάρι", "fengári", "moon", "Το φεγγάρι είναι γεμάτο.", "The moon is full.", "noun, neuter"],
    ["καρέκλα", "karékla", "chair", "Η καρέκλα είναι καινούργια.", "The chair is new.", NOTE],
]
CONFIG = {"language": "Greek", "new_per_day": 6, "change_seconds": 300, "timezone": "UTC"}


def view(now: float = NOW, *, rows: list | None = None, config: dict | None = None, card: str = "θάλασσα",
         state: SourceState = SourceState.FRESH) -> SourceView:
    """The source's view: the list, one day before ``now`` already shown, and ``card`` on (when it is in today's
    turn)."""
    cfg = {**CONFIG, **(config or {})}
    eng = B.BoardEngine(lambda: now)
    d = board_def("words", "UTC")
    eng.configure("words", [d])
    rows = ROWS if rows is None else rows
    if rows:
        eng.command("words/words", "set", "cards", rows, by="test", origin="test")
    plugin = WordWallPlugin()
    plugin.snapshot(eng, d, cfg, now - 86400)
    change = cfg["change_seconds"]
    start = now - now % 86400
    slot = int((now % 86400) // change)
    at = now
    for k in range(40):                    # the slot nearest to ``now`` that shows ``card``
        t = start + (slot + k) * change + now % change
        snap = plugin.snapshot(eng, d, cfg, t)
        if not snap.facts["card"] or snap.facts["card"]["word"] == card:
            at = t
            break
    snap = plugin.snapshot(eng, d, cfg, at)
    facts = dict(snap.facts)
    if facts.get("card"):                   # the picture's clock is ``now``
        facts.update(since=facts["since"] - (at - now), until=facts["until"] - (at - now))
    return SourceView("words", (), facts, SourceStatus(state=state, last_ok=now - 1), now)


LONG = [["Donaudampfschifffahrtsgesellschaft", "DOH-now-dampf-shif-farts-ge-zell-shaft",
         "a company that runs steam boats on a long river, and a favourite example of how words can be joined",
         "Mein Großvater arbeitete viele Jahre bei der Donaudampfschifffahrtsgesellschaft und erzählte davon.",
         "My grandfather worked for the Danube steam boat company for many years and liked to tell about it.",
         "noun, feminine"]]
PHRASE = [["Χαίρω πολύ που σας γνωρίζω, καλή σας ημέρα", "chéro polí", "pleased to meet you", "", "", "phrase"]]
CJK = [["海", "umi", "sea", "海は静かです。", "The sea is calm.", "noun"]]


def case(name: str):
    """(view, now, alert counts) of one picture."""
    now, alert, kw = NOW, (0, 0, False), {}
    if name == "long":
        kw = {"rows": LONG, "card": LONG[0][0]}
    elif name == "phrase":
        kw = {"rows": PHRASE + ROWS, "card": PHRASE[0][0], "config": {"order": "sequence"}}
    elif name == "cjk":
        kw = {"rows": CJK, "card": "海"}
    elif name == "guess":
        kw = {"config": {"meaning_after": 3600}}
    elif name == "sequence":
        kw = {"config": {"order": "sequence", "credit": "Sentences: Tatoeba, CC BY 2.0 FR"}}
    elif name == "bare":
        kw = {"rows": [["ακρογιαλιά", "", "shore"]], "card": "ακρογιαλιά"}
    elif name == "stale":
        kw = {"state": SourceState.STALE}
    elif name == "empty":
        kw = {"rows": []}
    elif name == "crit":
        alert = (1, 0, False)
    return view(now, **kw), now, alert


def picture(name: str = "", w: int = 1920, h: int = 1080):
    v, now, alert = case(name)
    sc = gfx.make_scene("wordwall", w, h, fmt="xrgb8888", source="words", title=TITLE, tz="UTC")
    sc.set_alert(*alert)
    sc.set_data(v)
    return sc.render(now)
