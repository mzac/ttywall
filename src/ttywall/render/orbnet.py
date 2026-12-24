"""The memory of the ``orb`` screensaver (#892), for its text version (``savers.Orb``).

The display client draws the pixel version and carries its own copy of this (it is one file with the standard library
only); here it is the same: a Hopfield associative memory with the projection rule, its units on a sphere, deciding
one at a time with a temperature.
"""

from __future__ import annotations

import math
import operator
import random

GOOD = 0.955  # overlap with the pattern asked for that counts as having it


def sphere(n: int) -> list:
    """``n`` points spread evenly over the unit sphere."""
    out = []
    for i in range(n):
        y = 1 - 2 * (i + 0.5) / n
        r = math.sqrt(1 - y * y)
        a = i * math.pi * (3 - math.sqrt(5))
        out.append((r * math.cos(a), y, r * math.sin(a)))
    return out


def design(rng: random.Random, pts: list) -> list:
    """One pattern: +1/-1 per unit, bands, a spiral, caps, lunes or an eye, about half of each."""

    def direction() -> list:
        while True:
            v = [rng.gauss(0, 1) for _ in range(3)]
            n = math.sqrt(sum(q * q for q in v))
            if n > 0.3:
                return [q / n for q in v]

    while True:
        a = direction()
        b = [a[1], -a[0], 0.0] if abs(a[2]) < 0.9 else [0.0, a[2], -a[1]]
        n = math.sqrt(sum(v * v for v in b))
        b = [v / n for v in b]
        c = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
        kind = rng.choice(("bands", "spiral", "caps", "lunes", "eye"))
        k, m, ph = rng.choice((2, 3, 4)), rng.choice((1, 2, 3)), rng.random() * 6.283
        caps = [(direction(), math.cos(rng.uniform(0.5, 0.85))) for _ in range(4)] if kind == "caps" else []
        pat = []
        for p in pts:
            u = sum(map(operator.mul, p, a))
            lat = math.asin(max(-1.0, min(1.0, u)))
            lon = math.atan2(sum(map(operator.mul, p, c)), sum(map(operator.mul, p, b)))
            if kind == "bands":
                v = math.sin((k + 0.5) * lat * 1.25 + ph)
            elif kind == "spiral":
                v = math.sin(k * 1.5 * lat + m * lon)
            elif kind == "lunes":
                v = math.sin((m + 1) * lon)
            elif kind == "eye":
                v = 1.0 if u > 0.72 or -0.25 < u < 0.2 else -1.0
            else:
                v = 1.0 if any(sum(map(operator.mul, p, q)) > lim for q, lim in caps) else -1.0
            pat.append(1 if v > 0 else -1)
        if abs(sum(pat)) < 0.36 * len(pat):
            return pat


def _invert(c: list) -> list | None:
    """The inverse of a small square matrix (Gauss-Jordan), None if it has none worth using."""
    n = len(c)
    a = [list(row) + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(c)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(a[r][i]))
        if abs(a[p][i]) < 0.05:
            return None
        a[i], a[p] = a[p], a[i]
        d = a[i][i]
        a[i] = [v / d for v in a[i]]
        for r in range(n):
            if r != i and a[r][i]:
                f = a[r][i]
                a[r] = [v - f * w for v, w in zip(a[r], a[i])]
    return [row[n:] for row in a]


class Memory:
    """``s`` is what the units hold now, ``m`` its overlap (-1..1) with each stored pattern."""

    def __init__(self, rng: random.Random, pts: list, stored: int) -> None:
        self.rng, self.pts, self.n = rng, pts, len(pts)
        self.pat: list = []
        for _ in range(stored):
            self.pat.append(self._new(None))
        self.s = list(self.pat[0])
        self.bind()

    def _new(self, slot: int | None) -> list:
        """A pattern unlike those it has, so that they can be told apart."""
        for _ in range(50):
            pat = design(self.rng, self.pts)
            if all(abs(sum(map(operator.mul, pat, q))) < 0.42 * self.n for k, q in enumerate(self.pat) if k != slot):
                break
        return pat

    def forget(self, slot: int) -> None:
        self.pat[slot] = self._new(slot)
        self.bind()

    def bind(self) -> None:
        n, p, mul = self.n, len(self.pat), operator.mul
        self.pu = list(zip(*self.pat))
        q = _invert([[sum(map(mul, a, b)) / n for b in self.pat] for a in self.pat])
        if q is None:  # patterns too alike (very few units): the plain Hebb rule
            q = [[1.0 if i == j else 0.0 for j in range(p)] for i in range(p)]
        self.q = q
        self.m = [sum(map(mul, pat, self.s)) / n for pat in self.pat]
        self.a = [sum(map(mul, row, self.m)) for row in q]

    def decide(self, i: int, temperature: float, cue: list, g: float) -> bool:
        """One unit decides again (Glauber dynamics). Its field: the stored patterns, weighted by how much of each
        the whole sphere holds (projection rule), plus the cue. True if it changed its mind."""
        x = -2.0 * (sum(map(operator.mul, self.pu[i], self.a)) + g * cue[i]) / temperature
        want = 1 if (x < -40 or (x < 40 and self.rng.random() < 1 / (1 + math.exp(x)))) else -1
        if want == self.s[i]:
            return False
        self.s[i] = want
        k = 2.0 * want / self.n
        for u, v in enumerate(self.pu[i]):
            self.m[u] += k * v
        self.a = [sum(map(operator.mul, row, self.m)) for row in self.q]
        return True

    def verdict(self, target: int) -> str:
        """What the measured overlaps say: "recalled", "wrong pattern", "inverted pattern" or "mixture"."""
        best = max(range(len(self.m)), key=lambda k: abs(self.m[k]))
        if self.m[target] >= GOOD:
            return "recalled"
        if self.m[best] >= GOOD:
            return "wrong pattern"
        if self.m[best] <= -GOOD:
            return "inverted pattern"
        return "mixture"
