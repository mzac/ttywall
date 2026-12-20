"""The core ``qr`` widget (issue #132): a QR code for a Wi-Fi network, a link, a text or a contact card.

Options (``OPTIONS_SCHEMA``): ``type`` (``wifi`` | ``url`` | ``text`` | ``vcard``, default ``wifi``); wifi: ``ssid``,
``security`` (``WPA`` | ``WEP`` | ``nopass``), ``hidden`` and the password; url: ``url``; text: ``text``; vcard:
``name``, ``phone``, ``email``, ``org``; for all: ``ecc`` (``L`` | ``M`` | ``Q`` | ``H``, default ``M``), ``caption``
(a line under the code; Wi-Fi shows the SSID by default, a link its address), and ``invert`` (light modules on a dark
square instead of dark on light).

On a graphics display whose client shows pixel boxes the code is a pixel box (#367, ``QrPixels``,
``render/gfx/qrpic.py``): whole-pixel modules as large as the box allows, so codes too big for text cells fit;
``pixels: off`` keeps the text. Text displays, the mirror and ``/view`` always draw cells.

``scale`` (1-8 or ``auto``, default 1) draws every module as a square of that many modules a side; a scale that does
not fit falls back to a smaller one. Codes go up to version 40 (2953 bytes at level L; the box must be large enough).

The Wi-Fi password is never an option value. In the web interface it is written to the settings store (``password_secret``
names it; encrypted, write-only, see ``web/api_layout.py``). ``password_file`` (a file, e.g. a mounted secret) or ``password_env``
(an environment variable) name where it is read, at draw time, with ``ttywall.config.get_secret``. Like every
``_file``/``_env`` reference these are set in the bootstrap file: the web interface and imports keep stored ones but
cannot add or change one (``web/api_write.py``, ``web/api_layout.py``). The password reaches only the code; the
caption never shows it.

Drawing: two modules per cell row with a half block (``▀``, background = the lower module) on profiles that have it;
otherwise each module is two cells wide and one row high (a full block, both colours the same), so modules stay
square. Light is grey and dark is black (colours 7 and 0: they work as background on every console). The quiet zone is
4 modules, 2 when the box is too small; when even that does not fit a notice says how large the box must be.
"""

from __future__ import annotations

from contextvars import ContextVar
import logging
from typing import Any, Callable, Collection, Mapping

from ttywall.config import ConfigError, get_secret
from ttywall.render import qrencode as Q
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, sanitize

log = logging.getLogger(__name__)

SECRET_NAME_RE = r"^qr_[a-z0-9]{4,20}$"
TYPES = ("wifi", "url", "text", "vcard")
MAX_TEXT = 1000
_STR = {"type": "string", "maxLength": MAX_TEXT}
OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "type": {"enum": list(TYPES)},
        "ssid": {"type": "string", "maxLength": 32},
        "security": {"enum": ["WPA", "WEP", "nopass"]},
        "hidden": {"type": "boolean"},
        "password_file": {"type": "string", "maxLength": 300},
        "password_env": {"type": "string", "maxLength": 100},
        "password_secret": {"type": "string", "pattern": SECRET_NAME_RE, "maxLength": 24},
        "url": _STR,
        "text": _STR,
        "name": {"type": "string", "maxLength": 100},
        "phone": {"type": "string", "maxLength": 50},
        "email": {"type": "string", "maxLength": 100},
        "org": {"type": "string", "maxLength": 100},
        "ecc": {"enum": list(Q.ECLS)},
        "caption": {"type": "string", "maxLength": 200},
        "invert": {"type": "boolean"},
        "scale": {"enum": ["auto", 1, 2, 3, 4, 5, 6, 7, 8]},
        "pixels": {"enum": ["auto", "off", False]},
    },
}
REF_OPTIONS = ("password_file", "password_env")
MAX_SCALE = 8
LIGHT, DARK = W.C_GREY, W.C_BLACK


class QrNotice(Exception):
    """What the box shows instead of a code (never carries a secret)."""


def _wifi_escape(s: str) -> str:
    return "".join("\\" + c if c in '\\;,:"' else c for c in s)


def _vcard_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def _clean(v: Any) -> str:
    return v if isinstance(v, str) else ""


_lookup: Callable[[str], str | None] | None = None


def set_secret_lookup(fn: Callable[[str], str | None] | None) -> None:
    """The server installs how a stored ``password_secret`` is read (``Settings.page_secret``)."""
    global _lookup
    _lookup = fn


_preview_pending: ContextVar[Mapping[str, str] | None] = ContextVar("qr_preview_pending", default=None)


def preview_pending(values: Mapping[str, str] | None):
    """Passwords typed for a page not saved yet, for the duration of one editor preview render (a context variable:
    the value is only ever drawn into the code). Returns the token for ``reset_preview_pending``."""
    return _preview_pending.set(values or None)


def reset_preview_pending(token) -> None:
    _preview_pending.reset(token)


def password_of(options: Mapping[str, Any]) -> str | None:
    """The Wi-Fi password: the write-only one stored in the settings (``password_secret``), else from
    ``password_file`` / ``password_env``; None when none is set."""
    name = _clean(options.get("password_secret"))
    if name:
        pend = _preview_pending.get()
        if pend and pend.get(name):
            return pend[name]
        try:
            pw = _lookup(name) if _lookup else None
        except Exception:  # an undecryptable value (master key changed): never with the value or the name
            raise QrNotice("qr: password needs to be entered again") from None
        if pw:
            return pw
    try:
        return get_secret(options, "password")
    except ConfigError:
        raise QrNotice("qr: password not readable") from None


def payload(options: Mapping[str, Any]) -> tuple[str, str, str | None]:
    """``(text of the code, default caption, password)``. The password is returned only for the caller to keep out
    of the caption."""
    kind = _clean(options.get("type")) or "wifi"
    if kind == "wifi":
        ssid = _clean(options.get("ssid"))
        if not ssid:
            raise QrNotice("qr: set ssid")
        sec = _clean(options.get("security")) or "WPA"
        pw = password_of(options)
        if sec != "nopass" and not pw:
            raise QrNotice("qr: set the password")
        s = f"WIFI:T:{sec};S:{_wifi_escape(ssid)};"
        if sec != "nopass":
            s += f"P:{_wifi_escape(pw or '')};"
        if options.get("hidden"):
            s += "H:true;"
        return s + ";", ssid, pw if sec != "nopass" else None
    if kind == "url":
        url = _clean(options.get("url")).strip()
        if not url:
            raise QrNotice("qr: set url")
        return url, url, None
    if kind == "text":
        text = _clean(options.get("text"))
        if not text.strip():
            raise QrNotice("qr: set text")
        return text, "", None
    name, phone = _clean(options.get("name")), _clean(options.get("phone"))
    email, org = _clean(options.get("email")), _clean(options.get("org"))
    if not (name or phone or email):
        raise QrNotice("qr: set name, phone or email")
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"FN:{_vcard_escape(name)}", f"N:{_vcard_escape(name)};;;;"]
    if org:
        lines.append(f"ORG:{_vcard_escape(org)}")
    if phone:
        lines.append(f"TEL:{_vcard_escape(phone)}")
    if email:
        lines.append(f"EMAIL:{_vcard_escape(email)}")
    lines.append("END:VCARD")
    return "\n".join(lines), name, None


def build(options: Mapping[str, Any]) -> tuple[Q.QrCode, str]:
    """The code and the caption to show. Raises :class:`QrNotice`."""
    text, default_caption, pw = payload(options)
    try:
        code = Q.encode(text, _clean(options.get("ecc")) or "M")
    except Q.QrError as e:
        raise QrNotice(f"qr: {e}"[:80]) from None
    caption = _clean(options.get("caption")) or default_caption
    if pw and pw in caption:
        caption = _clean(options.get("ssid"))  # never let a caption carry the password
    return code, sanitize(caption).strip()


def cells_needed(size: int, quiet: int, half: bool) -> tuple[int, int]:
    n = size + 2 * quiet
    return (n, (n + 1) // 2) if half else (2 * n, n)


def _scale_of(options: Mapping[str, Any]) -> int | None:
    """The module size in modules of the plain code: 1..MAX_SCALE, or None for ``auto`` (the largest that fits)."""
    v = options.get("scale")
    if v in (None, "", 1, "1"):
        return 1
    if v == "auto":
        return None
    try:
        return max(1, min(MAX_SCALE, int(v)))
    except (TypeError, ValueError):
        return 1


def _fit(code: Q.QrCode, caption: str, w: int, h: int, half: bool, want: int | None) -> tuple[int, int, int, int, int] | None:
    """``(scale, quiet zone, cells wide, cells high, caption rows)`` of the biggest layout that fits, or None."""
    scales = [want] if want else list(range(MAX_SCALE, 0, -1))
    for sc in scales:
        for quiet in (4, 2):
            cw, ch = cells_needed(code.size * sc, quiet * sc, half)
            if cw <= w and ch + (1 if caption else 0) <= h:
                return sc, quiet, cw, ch, 1 if caption else 0
            if cw <= w and ch <= h:  # no room for the caption: the code wins
                return sc, quiet, cw, ch, 0
    return None


def draw_qr(canvas: Canvas, options: Mapping[str, Any]) -> None:
    """Draw the code (and caption) centred in ``canvas``, the inside of the box. ``scale`` (1..8 or ``auto``) draws
    every module as a square of that many modules a side; a scale that does not fit falls back to smaller ones."""
    w, h = canvas.w, canvas.h
    if w <= 0 or h <= 0:
        return
    try:
        code, caption = build(options)
    except QrNotice as e:
        canvas.text_ellipsis(0, 0, str(e), w, W.C_AMBER)
        return
    half = bool(canvas.glyphs.half_blocks)
    want = _scale_of(options)
    fit = _fit(code, caption, w, h, half, want)
    if fit is None and want:  # a fixed scale that does not fit: the biggest one that does
        fit = _fit(code, caption, w, h, half, None)
    if fit is None:
        cw, ch = cells_needed(code.size, 2, half)
        canvas.text_ellipsis(0, 0, f"qr: needs {cw}x{ch}", w, W.C_AMBER)
        return
    sc, quiet, cw, ch, cap_rows = fit
    light, dark = (DARK, LIGHT) if options.get("invert") else (LIGHT, DARK)
    n = (code.size + 2 * quiet) * sc
    q = quiet * sc
    x0, y0 = (w - cw) // 2, max(0, (h - ch - cap_rows) // 2)

    def colour(mx: int, my: int) -> int:
        x, y = (mx - q) // sc, (my - q) // sc
        on = mx >= q and my >= q and 0 <= x < code.size and 0 <= y < code.size and code.modules[y][x]
        return dark if on else light

    full = canvas.glyphs.shades[-1] if canvas.glyphs.shades else "#"
    if half:
        for cy in range((n + 1) // 2):
            for mx in range(n):
                top = colour(mx, 2 * cy)
                bot = colour(mx, 2 * cy + 1) if 2 * cy + 1 < n else light
                if top == bot:
                    canvas.put(x0 + mx, y0 + cy, " ", top, bot)
                else:
                    canvas.put(x0 + mx, y0 + cy, "▀", top, bot)
    else:
        for my in range(n):
            for mx in range(n):
                c = colour(mx, my)
                canvas.put(x0 + 2 * mx, y0 + my, full, c, c)
                canvas.put(x0 + 2 * mx + 1, y0 + my, full, c, c)
    if cap_rows:
        cap = caption[:w]
        canvas.text_ellipsis(max(0, (w - len(cap)) // 2), y0 + ch, cap, w, W.C_GREY)


def pixels_wanted(options: Mapping[str, Any]) -> bool:
    v = options.get("pixels", "auto")
    return v is not False and v != "off"


class QrPixels:
    """The ``qr`` box as a ``PixelBox`` (#367). ``pixel_state`` builds the code (None = draw text: a notice, e.g. no
    password yet); the token is a digest of the modules, so neither the payload nor a password sits in it."""

    def __init__(self, options: Mapping[str, Any]) -> None:
        self.options = options
        self.modules: tuple[tuple[bool, ...], ...] = ()
        self.caption = ""

    def pixel_state(self, view: Any, env: Any, now: float) -> Any:
        import hashlib

        try:
            code, caption = build(self.options)
        except QrNotice:
            return None
        self.modules, self.caption = code.modules, caption
        bits = "".join("1" if m else "0" for row in code.modules for m in row).encode()
        return ("qr", hashlib.sha256(bits).hexdigest(), caption, bool(self.options.get("invert")))

    def render_pixels(self, view: Any, env: Any, w: int, h: int, now: float) -> Any:
        from ttywall.render.gfx import qrpic

        return qrpic.draw(w, h, self.modules, self.caption, bool(self.options.get("invert")))


def reference_options(options: Mapping[str, Any]) -> dict[str, Any]:
    return {k: options[k] for k in REF_OPTIONS if k in options}


def _qr_options(pages: Mapping[str, Any] | None):
    for page in (pages or {}).values():
        for box in (page.get("boxes") or []) if isinstance(page, Mapping) else []:
            if isinstance(box, Mapping) and box.get("widget") == "qr" and isinstance(box.get("options"), Mapping):
                yield box
    return


def web_ref_errors(pages: Mapping[str, Any], known_pages: Mapping[str, Any] | None = None,
                   owned: Callable[[str], Collection[str]] | None = None) -> list[str]:
    """Messages for references that a web write (or a preview, which reads the file too) adds. A
    ``password_file``/``password_env`` may only be repeated when a stored or file-declared page (``known_pages``)
    already has it: without this an administrator could make a page read any file of the server onto a screen.
    A ``password_secret`` must be one stored for this very page (``owned(page)`` = its names), so a page cannot show
    another page's password."""
    allowed = {(k, v) for b in _qr_options(known_pages) for k, v in reference_options(b["options"]).items()}
    bad: list[str] = []
    for pname, page in pages.items():
        if not isinstance(page, Mapping):
            continue
        for i, box in enumerate(page.get("boxes") or [], 1):
            if isinstance(box, Mapping) and box.get("widget") == "qr" and isinstance(box.get("options"), Mapping):
                for k, v in reference_options(box["options"]).items():
                    if (k, v) not in allowed:
                        bad.append(f"page {pname!r}, box {i} (qr): {k} is set in the configuration file, not here")
                name = box["options"].get("password_secret")
                if name is not None and (owned is None or name not in owned(pname)):
                    bad.append(f"page {pname!r}, box {i} (qr): no stored password under that name: enter the password again")
    return bad
