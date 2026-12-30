"""A fake source with photos (plugin API 1.18): generated pictures with a number in them, never a real photo."""
from __future__ import annotations

import io
from types import SimpleNamespace

from PIL import Image, ImageDraw

from ttywall.plugins.base import Photo, Plugin


def picture(n: int = 0, size: tuple[int, int] = (640, 480), fmt: str = "JPEG", **save) -> bytes:
    img = Image.new("RGB", size, (40 + 37 * n % 200, 90, 200 - 23 * n % 180))
    ImageDraw.Draw(img).text((size[0] // 2, size[1] // 2), str(n), fill=(255, 255, 255))
    out = io.BytesIO()
    img.save(out, fmt, **save)
    return out.getvalue()


def photo(n: int, **kw) -> Photo:
    kw.setdefault("taken", 1_700_000_000.0 + n * 86400)
    return Photo(f"id-{n:04d}-7f3a", **kw)


class FakePhotos(Plugin):
    api = 1
    name = "fakephotos"
    page_scenes = ("photos",)

    def __init__(self, numbers=range(5)) -> None:
        self.listing: list[Photo] | None = [photo(n) for n in numbers]
        self.data: dict[str, bytes] = {}
        self.broken: dict[str, BaseException] = {}
        self.fetched: list[str] = []

    def photos(self, ctx):
        return self.listing

    async def picture(self, ctx, photo_id):
        self.fetched.append(photo_id)
        if photo_id in self.broken:
            raise self.broken[photo_id]
        return self.data.get(photo_id) or picture(int(photo_id.split("-")[1]))


def source(plugin: Plugin, token: object = "cfg") -> SimpleNamespace:
    return SimpleNamespace(plugin=plugin, ctx=SimpleNamespace(source_id="album1"), token=token)
