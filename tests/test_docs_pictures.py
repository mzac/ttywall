"""Pictures of the README, the gallery and the docs pages (#831): small files, each one used, every relative link
there, and no graphics page without a gallery entry."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from ttywall.core.pagescenes import SCENE_INFO
from ttywall.plugins.base import PluginRegistry

ROOT = Path(__file__).resolve().parents[1]
IMAGES = ROOT / "docs" / "images"
PICTURES = {".png", ".jpg", ".webp", ".svg", ".gif"}
MAX_BYTES = 400_000      # per picture; the camera photos in docs/images/src are sources, not shown
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md")),
         ROOT / "docs" / "design" / "style-guide.md", *sorted((ROOT / "docs" / "plugins").glob("*.md")),
         ROOT / "deploy" / "homeassistant" / "README.md", *sorted((ROOT / "deploy" / "homeassistant" / "ttywall").glob("*.md"))]
LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)|<(?:a|img)\b[^>]*?\b(?:href|src)=\"([^\"]+)\"")


def links(page: Path) -> list[str]:
    text = re.sub(r"^```.*?^```|`[^`\n]*`", "", page.read_text(encoding="utf-8"), flags=re.S | re.M)
    return [a or b for a, b in LINK.findall(text)]


def targets(page: Path) -> set[Path]:
    out = set()
    for link in links(page):
        path = link.split("#")[0]
        if path and not re.match(r"[a-z]+:", path):
            out.add((page.parent / path).resolve())
    return out


def pictures() -> list[Path]:
    return sorted(p for p in IMAGES.iterdir() if p.suffix in PICTURES)


def test_relative_links_exist():
    missing = [f"{p.relative_to(ROOT)}: {t}" for p in PAGES for t in targets(p) if not t.exists()]
    assert not missing


def test_pictures_are_small_and_used():
    used = set().union(*(targets(p) for p in PAGES))
    assert not [p.name for p in pictures() if p.stat().st_size > MAX_BYTES]
    assert not [p.name for p in pictures() if p.resolve() not in used
                and p.name != "logo.svg"]


def test_readme_shows_every_graphics_page_and_links_the_gallery():
    run = subprocess.run([sys.executable, str(ROOT / "scripts" / "readme-pages.py")], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    readme = targets(ROOT / "README.md")
    missing = [s for s in SCENE_INFO if ROOT / "src" / "ttywall" / "web" / "static" / f"preview-{s}.webp" not in readme]
    assert not missing
    assert ROOT / "docs" / "gallery.md" in readme


def test_every_graphics_page_is_in_the_gallery_and_on_its_docs_pages():
    gallery = targets(ROOT / "docs" / "gallery.md")
    static = ROOT / "src" / "ttywall" / "web" / "static"
    full = {s: IMAGES / f"{'studio-clock' if s == 'clock' else s}.webp" for s in SCENE_INFO}
    for scene, path in full.items():
        assert static / f"preview-{scene}.webp" in gallery and path in gallery, scene
    reg = PluginRegistry()
    reg.load_builtins()
    for name in reg.names():
        scenes = reg.get(name).page_scenes
        if scenes:
            assert targets(ROOT / "docs" / "plugins" / f"{name}.md") & {full[s] for s in scenes}, name
