"""The message banner inside the pictures of the radar and camera scenes (#130): it changes the picture, flashes in two
phases, goes away again, and does not break the steady radar's cache."""
from __future__ import annotations

from PIL import ImageChops

from ttywall.render.gfx.cameras import CameraScene
from ttywall.render.gfx.radar import RadarScene

BANNER = ("warn", "Maintenance", "Change window 22:00 to 23:00", False, 0, "ab12")
FLASH = ("crit", "", "Alarm", True, 2, "cd34")


def differs(a, b) -> bool:
    return ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox() is not None


def test_radar_banner_draws_and_clears():
    sc = RadarScene(1280, 720, sweep=False, fmt=None)
    t = 1_800_000_000.0
    plain = sc.render(t).copy()
    sc.set_banner(BANNER)
    shown = sc.render(t).copy()
    assert differs(plain, shown)
    box = ImageChops.difference(plain.convert("RGB"), shown.convert("RGB")).getbbox()
    assert box[1] < 80                                   # across the top
    sc.set_banner(())
    assert not differs(plain, sc.render(t))


def test_radar_flashing_banner_alternates():
    sc = RadarScene(1280, 720, sweep=False, fmt=None)
    sc.set_banner(FLASH)
    t = 1_800_000_000.0
    assert differs(sc.render(t).copy(), sc.render(t + 1).copy())
    assert not differs(sc.render(t).copy(), sc.render(t + 2).copy())
    sc.set_banner(("crit", "", "Alarm", False, 0, "cd34"))
    assert not differs(sc.render(t).copy(), sc.render(t + 1).copy())


def test_camera_banner_draws_flashes_and_clears():
    sc = CameraScene(640, 400, cameras=[("c", "a", "Gate")])
    t = 1_800_000_000.0
    plain = sc.render(t).copy()
    sc.set_banner(BANNER)
    assert differs(plain, sc.render(t).copy())
    sc.set_banner(FLASH)
    assert differs(sc.render(t).copy(), sc.render(t + 1).copy())
    sc.set_banner(())
    assert not differs(plain, sc.render(t))


def test_picture_line_cuts_the_text_and_keeps_the_count():
    from ttywall.render.messages import picture_line

    b = ("warn", "Maintenance", "Change window 22:00 to 23:00: the network may drop for a minute", False, 3, "x")
    assert picture_line(b, lambda s: True) == "Maintenance  Change window 22:00 to 23:00: the network may drop for a minute   +3 more"
    got = picture_line(b, lambda s: len(s) <= 40)
    assert len(got) <= 40 and got.endswith("\u2026   +3 more") and got.startswith("Maintenance  Change")
    assert picture_line(("info", "", "short", False, 0, "y"), lambda s: len(s) <= 3) == "sh\u2026"
