"""The word wall's Test and the picture page (#984): the words the page cannot draw and the user's font files."""
from __future__ import annotations

from pathlib import Path


def picture_page(words: list[str]) -> str:
    """What the Test says about the picture page: the words it cannot draw and the user's font files (#984). Blocking
    (reads the fonts)."""
    from ttywall.render import gfx

    if not gfx.available():
        return ""
    from ttywall.render.gfx import userfonts
    from ttywall.render.gfx.wordwall import shows

    fonts = userfonts.refresh(wait=True)
    bad = sum(1 for w in words if not shows(w))
    said = f"; {bad} of the words show in their reading on the picture page" if bad else ""
    if fonts.files:
        said += "; your font files in use: " + ", ".join(Path(f).name for f in fonts.files)
    elif bad and not fonts.problems:
        said += " (a font file in the fonts folder of the data directory may help, see the word wall docs)"
    for name, why in fonts.problems:
        said += f"; font file {name} is not used: {why}"
    return said
