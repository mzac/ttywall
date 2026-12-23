"""Uploaded still pictures usable as camera entries (docs/plugins/camera.md "Uploaded pictures", #283):
``ttywall.picture/<name>`` on a camera page.

An upload is decoded and written again with Pillow, so only the pixels are kept: no EXIF, no GPS position, no colour
profile, no text chunk, and nothing that was appended to the file. The result lives in the settings database (table
``pictures``), so a backup holds it; a YAML export does not. A picture has a name, never a path."""
from __future__ import annotations

import asyncio
import io
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

PICTURE_SOURCE = "ttywall.picture"   # no plugin id can hold a "." (config.py), so no source can shadow it
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ._-]{0,38}[A-Za-z0-9._-])?")
MAX_UPLOAD = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_SIDE = (1920, 1080)
MAX_PICTURES = 20
PNG_LIMIT = 2 * 1024 * 1024          # a larger PNG is stored as JPEG (20 pictures stay small in the database)
FORMATS = ("JPEG", "PNG")


class PictureError(ValueError):
    """An upload or a name that is refused; ``code`` is the API error code."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def check_name(name: Any) -> str:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise PictureError("invalid_name", "name: 1 to 40 letters, digits, spaces, '.', '_' or '-', starting with a "
                                           "letter or a digit and not ending in a space")
    return name


def process(data: bytes) -> tuple[bytes, int, int]:
    """``(stored bytes, width, height)`` of an uploaded JPEG or PNG: turned as its EXIF says, transparency on black,
    at most ``MAX_SIDE``, written again with no metadata. Raises ``PictureError``."""
    from PIL import Image, ImageOps

    if len(data) > MAX_UPLOAD:
        raise PictureError("too_large", "the picture is larger than 8 MiB", 413)
    try:
        img = Image.open(io.BytesIO(data), formats=FORMATS)
        fmt = img.format
        if img.size[0] * img.size[1] > MAX_PIXELS:
            raise PictureError("too_large", "the picture has more than 40 megapixels", 413)
        img = ImageOps.exif_transpose(img)
        if img.mode.startswith("I"):          # 16-bit grey: Pillow's own conversion clips it to white
            img = img.convert("I").point(lambda v: v * (1 / 256)).convert("L")
        if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
            img = img.convert("RGBA")
            flat = Image.new("RGB", img.size, (0, 0, 0))
            flat.paste(img, (0, 0), img)
            img = flat
        else:
            img = img.convert("RGB")
        img.thumbnail(MAX_SIDE, Image.Resampling.LANCZOS)
        clean = Image.new("RGB", img.size)
        clean.paste(img)                      # a new image: nothing of the file's ``info`` comes with it
        out = io.BytesIO()
        if fmt == "PNG":
            clean.save(out, "PNG", optimize=True)
        if fmt != "PNG" or out.tell() > PNG_LIMIT:
            out = io.BytesIO()
            clean.save(out, "JPEG", quality=92)
    except PictureError:
        raise
    except Exception:  # noqa: BLE001 Pillow raises many things; none of their messages are worth showing
        raise PictureError("not_a_picture", "not a JPEG or PNG picture") from None
    return out.getvalue(), clean.size[0], clean.size[1]


@dataclass(frozen=True)
class Picture:
    name: str
    width: int
    height: int
    nbytes: int
    updated: float


class PictureStore:
    """The ``pictures`` table of the settings database."""

    def __init__(self, db: Any, clock: Callable[[], float] = time.time) -> None:
        self.db, self.clock = db, clock

    def list(self) -> list[Picture]:
        rows = self.db.query("SELECT name, width, height, length(data) AS n, updated FROM pictures ORDER BY lower(name), name")
        return [Picture(r["name"], r["width"], r["height"], r["n"], r["updated"]) for r in rows]

    def data(self, name: str) -> bytes | None:
        row = self.db.one("SELECT data FROM pictures WHERE name = ?", (name,))
        return bytes(row["data"]) if row else None

    def put(self, name: str, processed: tuple[bytes, int, int]) -> bool:
        """Store (or replace) a ``process`` result under ``name``; True when it replaced one."""
        check_name(name)
        data, w, h = processed
        with self.db.transaction():
            old = self.db.one("SELECT 1 FROM pictures WHERE name = ?", (name,)) is not None
            if not old and self.db.one("SELECT count(*) AS n FROM pictures")["n"] >= MAX_PICTURES:
                raise PictureError("too_many", f"at most {MAX_PICTURES} pictures: delete one first", 409)
            self.db.execute("INSERT OR REPLACE INTO pictures (name, data, width, height, updated) VALUES (?,?,?,?,?)",
                            (name, data, w, h, self.clock()))
        return old

    def delete(self, name: str) -> bool:
        return self.db.execute("DELETE FROM pictures WHERE name = ?", (name,)).rowcount > 0


class _Frames:
    """The plugin side of the pictures for the camera hub: one picture, then nothing until the hub lets go."""

    def __init__(self, pictures: PictureStore) -> None:
        self.pictures = pictures

    async def frames(self, ctx: Any, camera: str, *, interval: float):
        data = self.pictures.data(camera)
        if data is None:
            raise ValueError("no such picture")
        yield data
        await asyncio.Event().wait()       # an upload or delete calls CameraHub.forget, which starts again


def provider(pictures: PictureStore | None, sources: Callable[[str], Any]) -> Callable[[str], Any]:
    """The hub's provider: the pictures for ``PICTURE_SOURCE``, ``sources`` (the scheduler) for everything else."""
    from ttywall.core.scheduler import FrameSource

    mine = FrameSource(_Frames(pictures), None, lambda: []) if pictures is not None else None  # type: ignore[arg-type]

    def get(sid: str) -> Any:
        return mine if sid == PICTURE_SOURCE else sources(sid)

    return get
