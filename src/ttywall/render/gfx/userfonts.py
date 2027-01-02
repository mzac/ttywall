"""Font files of the user (#984): TTF, OTF or TTC files in ``<data dir>/fonts``, for the letters the bundled DejaVu
fonts lack (Chinese, Japanese, Korean). Only the word wall page draws with them.

The folders are fixed at start (``configure``); only the names found in them are read, never a path from a setting or a
request. A file is first opened in a short-lived child process, so that a broken or hostile file that crashes, hangs or
eats memory in FreeType does not take the server with it. FreeType maps a font file, and a mapped file that is cut short
(a copy over the old file) kills the process: so the server draws from a copy of its own. ``refresh`` never blocks: a changed folder is read in a thread
of its own. Pillow is imported only where a file is opened."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger(__name__)

SUFFIXES = (".ttf", ".otf", ".ttc")
MAX_FILES = 4
MAX_BYTES = 64 * 1024 * 1024
PROBE_TIMEOUT = 15.0
CHECK_EVERY = 2.0           # seconds between two looks at the folders
# scripts that need shaping (Indic, Thai, Lao, Tibetan, Myanmar, Khmer, Mongolian): a font alone would draw them wrong
SHAPED = ((0x0900, 0x109F), (0x1780, 0x18AF), (0xA8E0, 0xA8FF), (0xA9E0, 0xAA7F), (0x11000, 0x11FFF))

_PROBE = """
import sys
try:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
except Exception:
    pass
from PIL import ImageFont
try:
    font = ImageFont.truetype(sys.argv[1], 64)
    for s in ("Ag", "\\u3042\\u6f22\\ud55c\\u4e2d\\uff21", "\\uffff"):
        font.getmask(s), font.getbbox(s), font.getlength(s)
except Exception as e:
    print(f"{type(e).__name__}: {e}"[:200])
    sys.exit(3)
"""


class FontFile:
    """A font in use: an open copy without a name on disk, which goes when nobody draws with it any more."""

    def __init__(self, source: str, copy: Any) -> None:
        self.name = Path(source).name
        self.bold = "bold" in self.name.lower()
        self._copy = copy
        self.path = f"/proc/self/fd/{copy.fileno()}"


@dataclass(frozen=True)
class Loaded:
    generation: int = 0                                 # changes with the fonts: pictures are drawn again
    files: tuple[FontFile, ...] = ()                    # the fonts in use, by name
    problems: tuple[tuple[str, str], ...] = ()          # (file name, why it is not used)


_lock = threading.Lock()
_dirs: tuple[Path, ...] = ()
_work: Path | None = None
_state = Loaded()
_signature: tuple = ()
_checked = 0.0
_thread: threading.Thread | None = None


def configure(dirs: Iterable[str | Path], work: str | Path | None = None) -> None:
    """The folders to look in (the server's start; ``()``: none) and the folder for the copies (None: the system's
    temporary folder). Reading starts in the background."""
    global _dirs, _work, _signature, _state, _checked
    with _lock:
        _dirs = tuple(Path(d) for d in dirs)
        _work = Path(work) if work else None
        _signature, _checked = (), 0.0
        _state = Loaded(_state.generation + 1)
    refresh()


def _scan() -> tuple[tuple[str, int, int], ...]:
    """``(path, size, mtime_ns)`` of the font files, by file name. A link that leads out of its folder is left out."""
    found: list[tuple[str, int, int]] = []
    for folder in _dirs:
        try:
            root = folder.resolve()
            for p in folder.iterdir():
                if p.suffix.lower() in SUFFIXES and p.is_file() and p.resolve().is_relative_to(root):
                    st = p.stat()
                    found.append((str(p), st.st_size, st.st_mtime_ns))
        except OSError:
            continue
    return tuple(sorted(found, key=lambda f: (Path(f[0]).name.lower(), f[0])))


def _copy(path: str) -> FontFile:
    if _work is not None:
        _work.mkdir(parents=True, exist_ok=True)
    out = tempfile.TemporaryFile(dir=_work)
    try:
        with open(path, "rb") as src:
            shutil.copyfileobj(src, out, 1 << 20)
        out.flush()
        if os.fstat(out.fileno()).st_size > MAX_BYTES:
            raise OSError(0, "it grew while it was read")
    except BaseException:
        out.close()
        raise
    return FontFile(path, out)


def probe(font: FontFile) -> str:
    """Why ``font`` cannot be used, or ``""``. Runs FreeType on it in a child process."""
    fd = font._copy.fileno()
    try:
        done = subprocess.run([sys.executable, "-I", "-c", _PROBE, font.path], capture_output=True, text=True,
                              errors="replace", timeout=PROBE_TIMEOUT, stdin=subprocess.DEVNULL, env={},
                              pass_fds=(fd,))
    except subprocess.TimeoutExpired:
        return f"opening it took more than {PROBE_TIMEOUT:g} s"
    except OSError as e:
        return f"cannot check it: {e.strerror}"
    if done.returncode == 0:
        return ""
    said = done.stdout.strip() if done.returncode == 3 else f"opening it failed (exit {done.returncode})"
    return "".join(ch for ch in said if ch.isprintable()) or "not a usable font"


def _load(signature: tuple) -> None:
    global _state
    files: list[FontFile] = []
    problems: list[tuple[str, str]] = []
    for path, size, _mtime in signature:
        name = Path(path).name
        font = None
        if size > MAX_BYTES:
            why = f"larger than {MAX_BYTES // (1024 * 1024)} MiB"
        elif len(files) >= MAX_FILES:
            why = f"only {MAX_FILES} font files are used"
        else:
            try:
                font = _copy(path)
                why = probe(font)
            except OSError as e:
                why = f"cannot read or copy it: {e.strerror}"
        if why or font is None:
            problems.append((name, why))
            log.warning("font file %s is not used: %s", name, why)
        else:
            files.append(font)
    with _lock:
        if signature != _signature:             # the folder changed while it was read: the next reading counts
            return
        _state = Loaded(_state.generation + 1, tuple(files), tuple(problems))
        _has.cache_clear()
        _face.cache_clear()
    if files:
        log.info("font files for the word wall: %s", ", ".join(f.name for f in files))


def refresh(*, wait: bool = False) -> Loaded:
    """What is loaded. Looks at the folders at most every ``CHECK_EVERY`` seconds; a change is read in a thread, and
    until then no user font is used (a file that is being replaced is not drawn from). ``wait`` (blocking, never on
    the event loop): look now and return when the reading is done."""
    global _signature, _state, _checked, _thread
    with _lock:
        now = time.monotonic()
        if wait or now - _checked >= CHECK_EVERY:
            _checked = now
            sig = _scan()
            if sig != _signature:
                _signature = sig
                _state = Loaded(_state.generation + 1)
                _has.cache_clear()
                _face.cache_clear()
                _thread = threading.Thread(target=_load, args=(sig,), name="userfonts", daemon=True)
                _thread.start()
        thread = _thread
    if wait and thread is not None:
        thread.join()
    return _state


@lru_cache(maxsize=48)
def _face(font: FontFile, px: int) -> Any:
    from PIL import ImageFont

    return ImageFont.truetype(font.path, px)  # by path: FreeType maps the copy, it is not read into memory per size


def face(font: FontFile, px: int) -> Any:
    return _face(font, px)


def _ink(font: Any, s: str) -> tuple:
    mask = font.getmask(s)
    return mask.size, bytes(mask)


@lru_cache(maxsize=8192)
def _has(ch: str, files: tuple[FontFile, ...]) -> tuple[FontFile, ...]:
    out = []
    for file in files:
        try:
            font = _face(file, 32)
            if _ink(font, ch) != _ink(font, "\uffff"):
                out.append(file)
        except Exception:   # noqa: BLE001 a font that fails on a letter does not have it
            continue
    return tuple(out)


def font_for(ch: str, bold: bool = False) -> FontFile | None:
    """The user's font file with a glyph for ``ch``, or None. A file with ``bold`` in its name is taken first for bold
    text and last for the rest; else the first by name."""
    if any(a <= ord(ch) <= b for a, b in SHAPED):
        return None
    with_it = _has(ch, _state.files)
    if not with_it:
        return None
    return min(with_it, key=lambda f: f.bold != bold)
