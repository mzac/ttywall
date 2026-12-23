"""ttywall's own table of well-known deep-sky objects (#797): the 110 Messier objects and a few NGC showpieces.

The entries are facts (positions, types, rounded magnitudes), typed in for this project and checked for gross errors;
no third-party catalogue file is bundled. J2000 coordinates to about an arc minute or so, which is plenty for altitude
curves. ``M 102`` is taken to be NGC 5866. Anything else goes into the source's ``targets`` as name, ra, dec.
"""
from __future__ import annotations

from typing import NamedTuple


class Target(NamedTuple):
    id: str
    name: str
    type: str                 # key of TYPES
    const: str
    ra: float                 # degrees, J2000
    dec: float
    mag: float


TYPES = {"gx": "galaxy", "gc": "globular cluster", "oc": "open cluster", "pn": "planetary nebula", "en": "nebula",
         "rn": "reflection nebula", "snr": "supernova remnant", "ds": "double star", "as": "asterism",
         "sc": "star cloud"}

# id | type | constellation | RA h m | Dec d m | magnitude | common name
_TABLE = """
M 1|snr|Tau|5 34.5|22 01|8.4|Crab Nebula
M 2|gc|Aqr|21 33.5|-0 49|6.5|
M 3|gc|CVn|13 42.2|28 23|6.2|
M 4|gc|Sco|16 23.6|-26 32|5.9|
M 5|gc|Ser|15 18.6|2 05|5.7|
M 6|oc|Sco|17 40.1|-32 13|4.2|Butterfly Cluster
M 7|oc|Sco|17 53.9|-34 49|3.3|Ptolemy Cluster
M 8|en|Sgr|18 03.8|-24 23|6.0|Lagoon Nebula
M 9|gc|Oph|17 19.2|-18 31|7.7|
M 10|gc|Oph|16 57.1|-4 06|6.6|
M 11|oc|Sct|18 51.1|-6 16|6.3|Wild Duck Cluster
M 12|gc|Oph|16 47.2|-1 57|6.7|
M 13|gc|Her|16 41.7|36 28|5.8|Hercules Cluster
M 14|gc|Oph|17 37.6|-3 15|7.6|
M 15|gc|Peg|21 30.0|12 10|6.2|
M 16|en|Ser|18 18.8|-13 47|6.0|Eagle Nebula
M 17|en|Sgr|18 20.8|-16 11|6.0|Omega Nebula
M 18|oc|Sgr|18 19.9|-17 08|7.5|
M 19|gc|Oph|17 02.6|-26 16|6.8|
M 20|en|Sgr|18 02.6|-23 02|6.3|Trifid Nebula
M 21|oc|Sgr|18 04.6|-22 30|6.5|
M 22|gc|Sgr|18 36.4|-23 54|5.1|
M 23|oc|Sgr|17 56.8|-19 01|6.9|
M 24|sc|Sgr|18 16.9|-18 29|4.6|Sagittarius Star Cloud
M 25|oc|Sgr|18 31.6|-19 15|4.6|
M 26|oc|Sct|18 45.2|-9 24|8.0|
M 27|pn|Vul|19 59.6|22 43|7.4|Dumbbell Nebula
M 28|gc|Sgr|18 24.5|-24 52|6.8|
M 29|oc|Cyg|20 23.9|38 32|7.1|
M 30|gc|Cap|21 40.4|-23 11|7.2|
M 31|gx|And|0 42.7|41 16|3.4|Andromeda Galaxy
M 32|gx|And|0 42.7|40 52|8.1|
M 33|gx|Tri|1 33.9|30 39|5.7|Triangulum Galaxy
M 34|oc|Per|2 42.0|42 47|5.5|
M 35|oc|Gem|6 08.9|24 20|5.3|
M 36|oc|Aur|5 36.1|34 08|6.3|
M 37|oc|Aur|5 52.4|32 33|6.2|
M 38|oc|Aur|5 28.7|35 50|7.4|
M 39|oc|Cyg|21 31.6|48 15|4.6|
M 40|ds|UMa|12 22.4|58 05|8.4|Winnecke 4
M 41|oc|CMa|6 46.0|-20 44|4.5|
M 42|en|Ori|5 35.3|-5 23|4.0|Orion Nebula
M 43|en|Ori|5 35.6|-5 16|9.0|
M 44|oc|Cnc|8 40.2|19 40|3.7|Beehive
M 45|oc|Tau|3 47.0|24 07|1.6|Pleiades
M 46|oc|Pup|7 41.8|-14 49|6.1|
M 47|oc|Pup|7 36.6|-14 30|4.4|
M 48|oc|Hya|8 13.8|-5 48|5.8|
M 49|gx|Vir|12 29.8|8 00|8.4|
M 50|oc|Mon|7 03.2|-8 20|5.9|
M 51|gx|CVn|13 29.9|47 12|8.4|Whirlpool Galaxy
M 52|oc|Cas|23 24.2|61 35|6.9|
M 53|gc|Com|13 12.9|18 10|7.6|
M 54|gc|Sgr|18 55.1|-30 29|7.6|
M 55|gc|Sgr|19 40.0|-30 58|6.3|
M 56|gc|Lyr|19 16.6|30 11|8.3|
M 57|pn|Lyr|18 53.6|33 02|8.8|Ring Nebula
M 58|gx|Vir|12 37.7|11 49|9.7|
M 59|gx|Vir|12 42.0|11 39|9.6|
M 60|gx|Vir|12 43.7|11 33|8.8|
M 61|gx|Vir|12 21.9|4 28|9.7|
M 62|gc|Oph|17 01.2|-30 07|6.5|
M 63|gx|CVn|13 15.8|42 02|8.6|Sunflower Galaxy
M 64|gx|Com|12 56.7|21 41|8.5|Black Eye Galaxy
M 65|gx|Leo|11 18.9|13 05|9.3|
M 66|gx|Leo|11 20.2|12 59|8.9|Leo Triplet
M 67|oc|Cnc|8 51.4|11 49|6.1|
M 68|gc|Hya|12 39.5|-26 45|7.8|
M 69|gc|Sgr|18 31.4|-32 21|7.6|
M 70|gc|Sgr|18 43.2|-32 18|7.9|
M 71|gc|Sge|19 53.8|18 47|8.2|
M 72|gc|Aqr|20 53.5|-12 32|9.3|
M 73|as|Aqr|20 58.9|-12 38|9.0|
M 74|gx|Psc|1 36.7|15 47|9.4|Phantom Galaxy
M 75|gc|Sgr|20 06.1|-21 55|8.5|
M 76|pn|Per|1 42.4|51 34|10.1|Little Dumbbell
M 77|gx|Cet|2 42.7|-0 01|8.9|
M 78|rn|Ori|5 46.7|0 03|8.3|
M 79|gc|Lep|5 24.5|-24 33|7.7|
M 80|gc|Sco|16 17.0|-22 59|7.3|
M 81|gx|UMa|9 55.6|69 04|6.9|Bode's Galaxy
M 82|gx|UMa|9 55.8|69 41|8.4|Cigar Galaxy
M 83|gx|Hya|13 37.0|-29 52|7.6|Southern Pinwheel
M 84|gx|Vir|12 25.1|12 53|9.1|
M 85|gx|Com|12 25.4|18 11|9.1|
M 86|gx|Vir|12 26.2|12 57|8.9|
M 87|gx|Vir|12 30.8|12 23|8.6|Virgo A
M 88|gx|Com|12 32.0|14 25|9.6|
M 89|gx|Vir|12 35.7|12 33|9.8|
M 90|gx|Vir|12 36.8|13 10|9.5|
M 91|gx|Com|12 35.4|14 30|10.2|
M 92|gc|Her|17 17.1|43 08|6.4|
M 93|oc|Pup|7 44.6|-23 52|6.0|
M 94|gx|CVn|12 50.9|41 07|8.2|
M 95|gx|Leo|10 44.0|11 42|9.7|
M 96|gx|Leo|10 46.8|11 49|9.2|
M 97|pn|UMa|11 14.8|55 01|9.9|Owl Nebula
M 98|gx|Com|12 13.8|14 54|10.1|
M 99|gx|Com|12 18.8|14 25|9.9|
M 100|gx|Com|12 22.9|15 49|9.3|
M 101|gx|UMa|14 03.2|54 21|7.9|Pinwheel Galaxy
M 102|gx|Dra|15 06.5|55 46|9.9|Spindle Galaxy
M 103|oc|Cas|1 33.2|60 42|7.4|
M 104|gx|Vir|12 40.0|-11 37|8.0|Sombrero Galaxy
M 105|gx|Leo|10 47.8|12 35|9.3|
M 106|gx|CVn|12 19.0|47 18|8.4|
M 107|gc|Oph|16 32.5|-13 03|7.9|
M 108|gx|UMa|11 11.5|55 40|10.0|
M 109|gx|UMa|11 57.6|53 23|9.8|
M 110|gx|And|0 40.4|41 41|8.5|
NGC 104|gc|Tuc|0 24.1|-72 05|4.1|47 Tucanae
NGC 253|gx|Scl|0 47.6|-25 17|7.1|Sculptor Galaxy
NGC 869|oc|Per|2 19.0|57 09|4.3|Double Cluster
NGC 891|gx|And|2 22.6|42 21|9.9|
NGC 2070|en|Dor|5 38.7|-69 06|7.3|Tarantula Nebula
NGC 2244|en|Mon|6 31.8|4 57|5.5|Rosette Nebula
NGC 2392|pn|Gem|7 29.2|20 55|9.1|
NGC 3372|en|Car|10 45.1|-59 52|3.0|Carina Nebula
NGC 4565|gx|Com|12 36.3|25 59|9.6|Needle Galaxy
NGC 4755|oc|Cru|12 53.6|-60 22|4.2|Jewel Box
NGC 5139|gc|Cen|13 26.8|-47 29|3.9|Omega Centauri
NGC 6543|pn|Dra|17 58.6|66 38|8.1|Cat's Eye Nebula
NGC 6960|snr|Cyg|20 45.7|30 43|7.0|Western Veil
NGC 6992|snr|Cyg|20 56.4|31 43|7.0|Eastern Veil
NGC 7000|en|Cyg|20 58.8|44 20|4.0|North America Nebula
NGC 7293|pn|Aqr|22 29.6|-20 50|7.6|Helix Nebula
NGC 7331|gx|Peg|22 37.1|34 25|9.5|
"""


def _degrees(text: str) -> float:
    d, m = text.split()
    v = abs(float(d)) + float(m) / 60
    return -v if d.startswith("-") else v


def _load() -> tuple[Target, ...]:
    out = []
    for line in _TABLE.strip().splitlines():
        ident, kind, const, ra, dec, mag, name = line.split("|")
        out.append(Target(ident, name, kind, const, _degrees(ra) * 15, _degrees(dec), float(mag)))
    return tuple(out)


CATALOGUE = _load()
_BY_ID = {t.id.replace(" ", "").upper(): t for t in CATALOGUE}
_ALIASES = {"NGC884": "NGC869", "NGC2237": "NGC2244"}


def find(ident: str) -> Target | None:
    """``M 42``, ``m42``, ``NGC 5139``; None for an object the table does not have."""
    key = "".join(ident.split()).upper()
    if key.startswith("MESSIER"):
        key = "M" + key[len("MESSIER"):]
    return _BY_ID.get(_ALIASES.get(key, key))
