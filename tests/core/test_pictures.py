"""Uploaded still pictures (#283, core/pictures.py): only the pixels are kept, names are names, the backup holds them,
and the camera hub and scene treat them as a camera that is never stale."""
from __future__ import annotations

import asyncio
import io

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from ttywall.core import pictures as P
from ttywall.core.cameras import CameraHub
from ttywall.render.gfx import camview
from ttywall.settings import backup
from ttywall.settings.db import Database


def picture(fmt="PNG", size=(64, 36), colour=(200, 30, 30), **kw) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, fmt, **kw)
    return out.getvalue()


def test_metadata_and_appended_bytes_are_dropped():
    exif = Image.Exif()
    exif[0x010F] = "SECRET-MAKER"
    exif[0x0112] = 6                                    # turned a quarter: applied, then gone
    jpeg = picture("JPEG", (40, 20), exif=exif.tobytes(), comment=b"SECRET-COMMENT") + b"SECRET-TRAILER"
    info = PngInfo()
    info.add_text("Author", "SECRET-AUTHOR")
    png = picture("PNG", pnginfo=info, icc_profile=b"SECRET-ICC" * 20)
    for data, size in ((jpeg, (20, 40)), (png, (64, 36))):
        out, w, h = P.process(data)
        assert (w, h) == size
        assert b"SECRET" not in out
        img = Image.open(io.BytesIO(out))
        assert not dict(img.getexif()) and "icc_profile" not in img.info and "Author" not in img.info


def test_size_and_type_limits(monkeypatch):
    for data in (b"not a picture", picture("GIF"), picture("BMP"), picture()[:40]):
        with pytest.raises(P.PictureError) as e:
            P.process(data)
        assert e.value.code == "not_a_picture"
    with pytest.raises(P.PictureError, match="8 MiB"):
        P.process(b"\xff" * (P.MAX_UPLOAD + 1))
    monkeypatch.setattr(P, "MAX_PIXELS", 1000)
    with pytest.raises(P.PictureError, match="megapixels"):
        P.process(picture())


def test_large_pictures_are_shrunk_and_transparency_is_black():
    _, w, h = P.process(picture(size=(4000, 3000)))
    assert (w, h) == (1440, 1080)
    buf = io.BytesIO()
    Image.new("RGBA", (8, 8), (255, 0, 0, 0)).save(buf, "PNG")
    assert Image.open(io.BytesIO(P.process(buf.getvalue())[0])).getpixel((1, 1)) == (0, 0, 0)


@pytest.mark.parametrize("name", ["", " x", "x ", "../etc", "a/b", "a\\b", ".hidden", "x" * 41, "a\nb", 3, None])
def test_names_are_never_paths(name):
    with pytest.raises(P.PictureError):
        P.check_name(name)


def test_store_replaces_limits_and_is_in_the_backup(tmp_path, monkeypatch):
    db = Database(tmp_path / "ttywall.db")
    s = P.PictureStore(db)
    assert s.put("Floor plan", P.process(picture())) is False
    assert s.put("Floor plan", P.process(picture(size=(32, 32)))) is True
    assert [(p.name, p.width) for p in s.list()] == [("Floor plan", 32)]
    monkeypatch.setattr(P, "MAX_PICTURES", 1)
    with pytest.raises(P.PictureError, match="at most 1"):
        s.put("Other", P.process(picture()))
    made = backup.create_backup(backup.from_db(db), tmp_path)
    ins = backup.inspect(made.read_bytes())
    target = tmp_path / "restored"
    target.mkdir()
    backup.stage_restore(target, ins)
    backup.apply_staged(target)
    db2 = Database(target / "ttywall.db")
    assert P.PictureStore(db2).data("Floor plan") == s.data("Floor plan")
    assert s.delete("Floor plan") and not s.delete("Floor plan") and s.list() == []
    db.close()
    db2.close()


async def test_hub_shows_a_picture_that_never_goes_stale_and_forgets_it():
    db = Database(":memory:")
    s = P.PictureStore(db)
    s.put("Plan", P.process(picture()))
    hub = CameraHub(P.provider(s, lambda sid: None), max_streams=1)
    try:
        hub.want("cams", "Gate", 5.0)                    # the one stream slot is taken: a picture needs none
        st = hub.want(P.PICTURE_SOURCE, "Plan", 5.0)
        for _ in range(200):
            if st.frame is not None:
                break
            await asyncio.sleep(0.01)
        assert st.frame is not None and st.frame.still and st.frame.size == (64, 36)
        later = st.frame.t + 86400
        key = camview.tile_key(st, "Plan", 320, 200, now=later)
        assert key == camview.tile_key(st, "Plan", 320, 200, now=later + 100) and key[2] is False
        s.put("Plan", P.process(picture(size=(32, 16))))
        hub.forget(P.PICTURE_SOURCE, "Plan")
        st2 = hub.want(P.PICTURE_SOURCE, "Plan", 5.0)
        for _ in range(200):
            if st2.frame is not None:
                break
            await asyncio.sleep(0.01)
        assert st2.frame.size == (32, 16)
        gone = hub.want(P.PICTURE_SOURCE, "Nothing", 5.0)
        for _ in range(200):
            if gone.error:
                break
            await asyncio.sleep(0.01)
        assert gone.error == "no such picture"
    finally:
        await hub.close()
        db.close()


def test_a_16_bit_grey_picture_keeps_its_tones():
    buf = io.BytesIO()
    Image.new("I;16", (8, 8), 30000).save(buf, "PNG")
    assert Image.open(io.BytesIO(P.process(buf.getvalue())[0])).getpixel((1, 1)) == (117, 117, 117)


def test_the_list_does_not_walk_the_pictures():
    """Columns behind a blob cost a walk over all its pages: the blob is the last column."""
    db = Database(":memory:")
    assert [r["name"] for r in db.query("PRAGMA table_info(pictures)")][-1] == "data"
    db.close()
