"""The network and the teacher of the ``scribe`` screensaver (#889), for its text version (``savers.Scribe``).

The display client draws the pixel version and carries its own copy of this (it is one file with the standard library
only); here it is the same: a few hundred numbers, trained by plain backpropagation one sample at a time.
"""

from __future__ import annotations

import math
import operator
import random

N = 96                  # samples of a character the pupil is shown
WAVES = 12      # sin and cos of 1..12 half turns along the writing: the input of the network
HIDDEN = 28
NIB = 0.698     # the angle of the broad nib (radians): strokes across it are thick, along it thin


def features(t: float) -> list:
    out = []
    for k in range(1, WAVES + 1):
        a = math.pi * k * t
        out += (math.sin(a), math.cos(a))
    out.append(1.0)
    return out


class Net:
    """A shared hidden layer (what a stroke can be) and one small output layer per character (how it is made of
    that). Both are trained by backpropagation, the shared one more slowly because every character depends on it."""

    def __init__(self, rng: random.Random) -> None:
        g = rng.gauss
        self.w1 = [[g(0, 1.1 / math.sqrt(1 + k // 2)) for k in range(2 * WAVES)] + [g(0, 0.5)]
                   for _ in range(HIDDEN)]

    @staticmethod
    def head(rng: random.Random) -> list:
        """A new output layer: everything in the middle, the pen half down."""
        return [[rng.gauss(0, 0.03) for _ in range(HIDDEN)] + [b] for b in (0.0, 0.0, 0.3)]

    def hidden(self, feat: list) -> list:
        tanh = math.tanh
        h = [tanh(sum(map(operator.mul, w, feat))) for w in self.w1]
        h.append(1.0)
        return h

    def out(self, feat: list, head: list) -> tuple:
        h, mul = self.hidden(feat), operator.mul
        return sum(map(mul, head[0], h)), sum(map(mul, head[1], h)), sum(map(mul, head[2], h))

    def learn(self, feat: list, head: list, want: tuple, rate: float, deep: float) -> float:
        """One step on one sample; ``head`` is corrected in place. Returns how far off the pen was (squared)."""
        mul = operator.mul
        h = self.hidden(feat)
        a, b, c = head
        d0 = sum(map(mul, a, h)) - want[0]
        d1 = sum(map(mul, b, h)) - want[1]
        d2 = sum(map(mul, c, h)) - want[2]
        err = d0 * d0 + d1 * d1 + d2 * d2
        if deep:
            k = deep if err < 0.25 else deep * 0.5 / math.sqrt(err)     # a wild sample does not throw the layer over
            for w, hj, aj, bj, cj in zip(self.w1, h, a, b, c):
                s = k * (1.0 - hj * hj) * (d0 * aj + d1 * bj + d2 * cj)
                if s > 1e-6 or s < -1e-6:
                    w[:] = [wi - s * xi for wi, xi in zip(w, feat)]
        k = rate / sum(map(mul, h, h))      # the step is measured against how much the layer says here
        for i, d in enumerate((d0, d1, d2)):
            s = k * d
            head[i] = [w - s * hj for w, hj in zip(head[i], h)]
        return d0 * d0 + d1 * d1


def _curve(pts: list) -> list:
    for _ in range(3):
        out = [pts[0]]
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            out += [(0.75 * ax + 0.25 * bx, 0.75 * ay + 0.25 * by), (0.25 * ax + 0.75 * bx, 0.25 * ay + 0.75 * by)]
        pts = out + [pts[-1]]
    return pts


def _strokes(rng: random.Random) -> list:
    """Two or three strokes on a loose 3 x 3 grid: a long one, a shorter one, sometimes a tick."""
    r = rng.random
    grid = [(-0.8 + 0.8 * i + (r() - 0.5) * 0.3, -0.82 + 0.82 * j + (r() - 0.5) * 0.3)
            for j in range(3) for i in range(3)]

    def walk(n: int, start: int, used: list) -> list:
        at, out = start, [start]
        while len(out) < n:
            choice = [k for k in range(9) if k not in out and k not in used[-1:]
                      and abs(k % 3 - at % 3) + abs(k // 3 - at // 3) <= 3]
            far = [k for k in choice if abs(k % 3 - at % 3) + abs(k // 3 - at // 3) >= 2]
            at = rng.choice(far if far and r() < 0.6 else choice)
            out.append(at)
        return out
    first = walk(rng.choice((3, 4, 4, 5)), rng.choice((0, 1, 2, 3, 6)), [])
    left = [k for k in range(9) if k not in first] or list(range(9))
    second = walk(rng.choice((2, 3, 3)), rng.choice(left), first)
    out = [[grid[k] for k in first], [grid[k] for k in second]]
    if r() < 0.45:      # a tick: a short stroke beside what is there
        x, y = grid[rng.choice([k for k in range(9) if k not in second[-1:]])]
        a = r() * 6.2832
        dx, dy = 0.13 * math.cos(a), 0.13 * math.sin(a)
        out.append([(x + dx, y + dy), (x - dx, y - dy)])
    bent = []
    for pts in out:
        if len(pts) == 2:       # two points: an arc, not a ruler line
            (ax, ay), (bx, by) = pts
            k = (r() - 0.5) * 0.7
            pts = [pts[0], ((ax + bx) / 2 - (by - ay) * k, (ay + by) / 2 + (bx - ax) * k), pts[1]]
        bent.append(_curve(pts))
    return bent


def glyph(rng: random.Random) -> list:
    """A new character: 96 samples (x, y, pressure) of -1..1, evenly along the writing; negative pressure is a
    lifted pen."""
    parts: list = []      # (points, inked)
    prev = None
    for pts in _strokes(rng):
        if prev is not None:
            (ax, ay), (bx, by) = prev, pts[0]
            parts.append(([(ax + (bx - ax) * i / 6, ay + (by - ay) * i / 6) for i in range(7)], False))
        parts.append((pts, True))
        prev = pts[-1]
    lens = [sum(math.hypot(bx - ax, by - ay) for (ax, ay), (bx, by) in zip(p, p[1:])) for p, _ in parts]
    weight = [n if ink else max(0.25, n * 0.45) for n, (_, ink) in zip(lens, parts)]
    total = sum(weight)
    out = []
    for i in range(N):
        at = (i + 0.5) / N * total
        for (pts, ink), n, wt in zip(parts, lens, weight):
            if at <= wt:
                break
            at -= wt
        s = min(1.0, at / wt)
        d = s * n
        x, y = pts[-1]
        ang = 0.0
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            seg = math.hypot(bx - ax, by - ay)
            if d <= seg and seg > 0:
                x, y = ax + (bx - ax) * d / seg, ay + (by - ay) * d / seg
                ang = math.atan2(by - ay, bx - ax)
                break
            d -= seg
        if ink:
            taper = max(0.0, min(1.0, s / 0.1, (1 - s) / 0.1)) ** 0.6
            p = max(0.2, taper) * (0.38 + 0.62 * abs(math.sin(ang - NIB)))
        else:
            p = -0.18
        out.append((x, y, p))
    # every character fills its square, whatever the grid gave
    xs, ys = [q[0] for q in out if q[2] > 0], [q[1] for q in out if q[2] > 0]
    mx, my = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    k = 0.9 / max(0.3, (max(xs) - min(xs)) / 2, (max(ys) - min(ys)) / 2)
    ps = [q[2] for q in out]
    last = N - 1
    return [((x - mx) * k, (y - my) * k, (ps[max(0, i - 1)] + 2 * ps[i] + ps[min(last, i + 1)]) / 4)
            for i, (x, y, _) in enumerate(out)]      # the pressure follows the hand, it does not jump
