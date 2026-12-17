"""Synthetic pictures for the camera tests: generated in code (gradients, a test card), never a real snapshot."""
from __future__ import annotations

import io
import random

from PIL import Image, ImageDraw


def gradient(w: int, h: int, seed: int = 0) -> Image.Image:
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = ((x * 255 // max(1, w - 1) + seed) % 256, (y * 255 // max(1, h - 1)) % 256, (x + y + seed * 3) % 256)
    return img


def card(w: int, h: int, label: str = "A") -> Image.Image:
    img = Image.new("RGB", (w, h), (30, 30, 60))
    d = ImageDraw.Draw(img)
    bars = [(255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0), (255, 0, 255), (255, 0, 0), (0, 0, 255)]
    for i, c in enumerate(bars):
        d.rectangle([i * w // 7, 0, (i + 1) * w // 7 - 1, h // 2], fill=c)
    d.text((4, h // 2 + 4), label, fill=(255, 255, 255))
    return img


def noisy(img: Image.Image, sigma: float = 3.0, seed: int = 1) -> Image.Image:
    rng = random.Random(seed)
    data = bytearray(img.tobytes())
    for i in range(len(data)):
        data[i] = max(0, min(255, data[i] + int(rng.gauss(0, sigma))))
    return Image.frombytes("RGB", img.size, bytes(data))


def jpeg(img: Image.Image, quality: int = 85) -> bytes:
    b = io.BytesIO()
    img.save(b, "JPEG", quality=quality)
    return b.getvalue()


def png(img: Image.Image) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def ppm(img: Image.Image) -> bytes:
    return b"P6\n%d %d\n255\n" % img.size + img.convert("RGB").tobytes()


class FakeHub:
    """A stand-in for the camera hub: records what was asked for, hands out ``CameraState`` objects."""

    def __init__(self):
        from ttywall.core.cameras import CameraState

        self._state = CameraState
        self.wanted: list[tuple[str, str, float]] = []
        self.states: dict = {}

    def want(self, s, c, interval):
        self.wanted.append((s, c, interval))
        return self.states.setdefault((s, c), self._state())

    def peek(self, s, c):
        return self.states.get((s, c))
