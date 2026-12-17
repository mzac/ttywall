"""One set of layout cases for both implementations of the push rules: core/pagelayout.py (the server) and
web/static/pagelayout.js (the live view of the page editor). The expected answers come from the Python code
(``UPDATE_GOLDEN=1`` rewrites the file); the JS side is checked with node when it is installed."""

import json
import os
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from ttywall.core import pagelayout as PL

ROOT = Path(__file__).resolve().parents[2]
FILE = ROOT / "tests" / "fixtures" / "pagelayout_vectors.json"


def random_layout(rng, gc, gr):
    """Non-overlapping boxes: cut random rectangles out of free space."""
    at, mins = [], []
    for _ in range(rng.randint(1, 9)):
        w, h = rng.randint(1, max(1, gc // 2)), rng.randint(1, max(1, gr // 2))
        for _try in range(30):
            a = [rng.randint(0, gc - w), rng.randint(0, gr - h), w, h]
            if not any(PL._overlap(a, b) for b in at):
                at.append(a)
                mins.append([rng.randint(1, min(2, w)), rng.randint(1, min(2, h))])
                break
    return at, mins


def make_vectors():
    rng = random.Random(15)
    out = []
    grids = [(12, 12), (12, 12), (24, 24), (8, 6)]
    # tiled pages (3x3, 2x2 and bands), where only trades and steals can work
    tiled = [([[c * 4, r * 4, 4, 4] for r in range(3) for c in range(3)], 12, 12), ([[0, 0, 6, 6], [6, 0, 6, 6], [0, 6, 12, 6]], 12, 12)]
    for n in range(500):
        if n % 5 == 0:
            at, gc, gr = tiled[(n // 5) % 2]
            mins = [[2, 2]] * len(at)
        else:
            gc, gr = grids[n % 4]
            at, mins = random_layout(rng, gc, gr)
        i = rng.randrange(len(at))
        cur = at[i]
        edge = rng.choice(["", "", "e", "w", "s", "n", "se", "nw", "ne", "sw"])
        a = list(cur)
        dx, dy = rng.randint(-4, 4), rng.randint(-4, 4)
        if not edge:
            a[0] += dx
            a[1] += dy
        else:
            if "e" in edge:
                a[2] += dx
            if "w" in edge:
                a[0] += dx
                a[2] -= dx
            if "s" in edge:
                a[3] += dy
            if "n" in edge:
                a[1] += dy
                a[3] -= dy
        case = {"at": at, "mins": mins, "i": i, "a": a, "gc": gc, "gr": gr, "edge": edge,
                "direction": rng.choice(["auto"] * 6 + ["down", "right", "left", "up"]), "gravity": rng.random() < 0.6,
                "shrinkOk": rng.random() < 0.1}
        case["want"] = PL.solve(at, mins, i, a, gc, gr, edge=edge, direction=case["direction"], gravity=case["gravity"],
                                shrink_ok=case["shrinkOk"])
        out.append(case)
    return out


def test_vectors_python():
    if os.environ.get("UPDATE_GOLDEN"):
        FILE.write_text(json.dumps(make_vectors(), separators=(",", ":")) + "\n")
    cases = json.loads(FILE.read_text())
    assert len(cases) >= 500 and sum(c["want"] is not None for c in cases) > 100 and sum(c["want"] is None for c in cases) > 50
    for c in cases:
        got = PL.solve(c["at"], c["mins"], c["i"], c["a"], c["gc"], c["gr"], edge=c["edge"], direction=c["direction"],
                       gravity=c["gravity"], shrink_ok=c["shrinkOk"])
        assert got == c["want"], c
        if got is not None:  # whatever is answered is a legal page
            assert not any(PL._overlap(got[p], got[q]) for p in range(len(got)) for q in range(p))
            assert all(b[0] >= 0 and b[1] >= 0 and b[0] + b[2] <= c["gc"] and b[1] + b[3] <= c["gr"] for b in got)


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_vectors_javascript():
    js = ("const L=require(process.argv[1]);const cases=JSON.parse(require('fs').readFileSync(process.argv[2],'utf8'));"
          "let bad=0;cases.forEach((c,n)=>{const g=L.solve(c.at,c.mins,c.i,c.a,c.gc,c.gr,{edge:c.edge,direction:c.direction,"
          "gravity:c.gravity,shrinkOk:c.shrinkOk});if(JSON.stringify(g)!==JSON.stringify(c.want)){bad++;"
          "if(bad<4)console.log('case',n,JSON.stringify(c),'got',JSON.stringify(g));}});console.log('mismatches',bad);process.exit(bad?1:0)")
    r = subprocess.run(["node", "-e", js, str(ROOT / "src/ttywall/web/static/pagelayout.js"), str(FILE)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
