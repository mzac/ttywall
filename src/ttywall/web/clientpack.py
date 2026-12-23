"""The display client and its installer, as this server serves them (``/client/*``, 4.1).

``build_installer`` turns ``client/install/install.sh.in`` into ONE POSIX sh file with the client, the unit
and the small configuration snippets embedded. ``scripts/build-installer.py`` calls the same function for the
release asset, so the served file and the asset are byte-identical (one checksum covers both).

The server never patches the script (its URL is passed as a flag), and never writes anything: it only reads
the files of ``client/``.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

from ttywall import __version__

EMBED = re.compile(r"^@@FILE (?P<name>[A-Za-z0-9_./-]+)@@$", re.M)
MARKER = "TTYWALL_PAYLOAD_END"


class ClientFilesMissing(Exception):
    pass


def client_dir() -> Path:
    """``$TTYWALL_CLIENT_DIR``, else ``client/`` of the source tree, else ``/app/client`` (the image)."""
    env = os.environ.get("TTYWALL_CLIENT_DIR")
    cands = [Path(env)] if env else []
    cands += [Path(__file__).resolve().parents[3] / "client", Path("/app/client")]
    for c in cands:
        if (c / "ttywall-tty").is_file() and (c / "install" / "install.sh.in").is_file():
            return c
    raise ClientFilesMissing("the display client files (client/) are not installed with this server")


def build_id(root: Path, version: str = __version__) -> str:
    """``<version>+<first 12 hex of the client file's sha256>``: names one exact client (#154)."""
    return f"{version}+{hashlib.sha256((root / 'ttywall-tty').read_bytes()).hexdigest()[:12]}"


def build_installer(root: Path, version: str = __version__) -> bytes:
    template = (root / "install" / "install.sh.in").read_text(encoding="utf-8")

    def embed(m: re.Match[str]) -> str:
        name = m.group("name")
        path = (root / name).resolve()
        if root.resolve() not in path.parents:
            raise ValueError(f"embedded file {name!r} is outside the client directory")
        body = path.read_text(encoding="utf-8")
        if re.search(rf"^{MARKER}$", body, re.M):
            raise ValueError(f"{name} contains the heredoc delimiter {MARKER}")
        return body.rstrip("\n")

    out = EMBED.sub(embed, template).replace("@@VERSION@@", version).replace("@@BUILD@@", build_id(root, version))
    if "@@" in out:
        left = re.search(r"@@[A-Za-z]+[^@\n]*@@", out)
        if left:
            raise ValueError(f"unresolved placeholder {left.group(0)!r}")
    return out.encode("utf-8")


class ClientPack:
    """The three served files, rebuilt when a source file changes (development) and otherwise cached."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root
        self._cache: tuple[tuple, dict[str, bytes]] | None = None

    def _stamp(self, root: Path) -> tuple:
        files = [p for p in sorted(root.rglob("*")) if p.is_file() and "__pycache__" not in p.parts]
        return tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)

    def files(self) -> dict[str, bytes]:
        root = self._root or client_dir()
        stamp = self._stamp(root)
        if self._cache is None or self._cache[0] != stamp:
            installer = build_installer(root)
            tty = (root / "ttywall-tty").read_bytes()
            sums = (f"{hashlib.sha256(installer).hexdigest()}  ttywall-client-install.sh\n"
                    f"{hashlib.sha256(tty).hexdigest()}  ttywall-tty\n").encode()
            self._cache = (stamp, {"install.sh": installer, "ttywall-tty": tty, "SHA256SUMS": sums})
        return self._cache[1]

    def info(self) -> dict[str, str]:
        """What this server serves: version, sha256 of ``ttywall-tty`` and the build id (compared with a display's hello)."""
        f = self.files()
        sha = hashlib.sha256(f["ttywall-tty"]).hexdigest()
        m = re.search(rb'^VERSION = "([0-9.]+)"$', f["ttywall-tty"], re.M)
        return {"version": __version__, "sha256": sha, "build": f"{__version__}+{sha[:12]}",
                "client_version": m.group(1).decode() if m else __version__}

    def installer_sha256(self) -> str:
        return hashlib.sha256(self.files()["install.sh"]).hexdigest()


_default: ClientPack | None = None


def default_pack() -> ClientPack:
    """The one pack of this process (the web context, MQTT and the metrics share its cache)."""
    global _default
    if _default is None:
        _default = ClientPack()
    return _default


def server_info() -> dict[str, str] | None:
    """``ClientPack.info()`` of the default pack; None when this server has no client files."""
    try:
        return default_pack().info()
    except (ClientFilesMissing, OSError):
        return None


def saver_pictures_digest(themes: "Any", client: Path | None = None) -> str:
    """What the preview pictures of the pixel savers (``web/static/savers``) were drawn from: the saver code of the
    display client and the palettes of the built-in themes. A test compares it with the one next to the pictures."""
    text = ((client or client_dir()) / "ttywall-tty").read_text(encoding="utf-8")
    code = text.split("# ---------------------------------------------------------------- screensavers drawn here", 1)[1]
    code = code.split("# ---------------------------------------------------------------- the client\n", 1)[0]
    colours = repr([(t.id, [t.palette[i] for i in t.remap()[:16]]) for t in themes.BUILTIN.values() if themes.for_saver(t) is t])
    return hashlib.sha256((code + colours).encode()).hexdigest()
