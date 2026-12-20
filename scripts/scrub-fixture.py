#!/usr/bin/env python3
"""Scrub a recorded API answer into a synthetic fixture. Fails closed.

    scripts/scrub-fixture.py recorded.json > tests/plugins/fixtures/name.json
    scripts/scrub-fixture.py --check tests/plugins/fixtures/*.json     # CI: nothing unscrubbed is left
    scripts/scrub-fixture.py recorded.txt > tests/plugins/fixtures/name.txt   # non-JSON: XML, HTML, logs, line protocols

A file whose name does not end in .json (or that is not valid JSON) is handled as text, line by line, with the same
patterns; `key: value` / `key=value` / `key="value"` pairs with a secret-looking key are refused too. Binary files
(not UTF-8) are refused.

Known patterns are replaced with stable synthetic values (the same input gives the same output within one run):
IPv4 -> 192.0.2.x / 198.51.100.x, IPv6 -> 2001:db8::x, host names -> hostN.example.net, e-mail addresses ->
userN@example.com, MAC addresses -> 02:00:00:00:00:xx. Anything that still looks like a secret or an unreserved
address afterwards (JWTs, `Bearer`/`token`/`password` values, long random strings, keys) makes the script exit 1 and
print nothing to stdout: it never lets an unknown pattern through. Review the output by hand as well.
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location("scan_addresses", Path(__file__).with_name("scan-addresses.py"))
scan_addresses = importlib.util.module_from_spec(_spec)
sys.modules["scan_addresses"] = scan_addresses
_spec.loader.exec_module(scan_addresses)

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
MAC = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
# Things that must never survive: reported, never guessed at.
SECRETISH = [
    ("jwt", re.compile(r"eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer/basic", re.compile(r"\b(?:Bearer|Basic)\s+[\w+/=.-]{8,}")),
    ("long random string", re.compile(r"(?<![\w/+=-])(?=[A-Za-z0-9+/_=-]*\d)(?=[A-Za-z0-9+/_=-]*[A-Za-z])[A-Za-z0-9+/_=-]{32,}(?![\w/+=-])")),
    ("long hex", re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])")),
    ("github/slack/aws token", re.compile(r"\b(?:gh[pousr]_\w{20,}|xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16})\b")),
]
SECRET_KEYS = re.compile(r"(?i)(pass(word)?|secret|token|api[_-]?key|authorization|cookie|credential|psk|private)")
SAFE_VALUES = {"", "***", "redacted", "REDACTED", "changeme", "secret", "example", "token", "never-kept"}


class Unscrubbed(Exception):
    pass


class Scrubber:
    def __init__(self) -> None:
        self.maps: dict[str, dict[str, str]] = {"v4": {}, "v6": {}, "host": {}, "mail": {}, "mac": {}}

    def _pick(self, kind: str, key: str, make) -> str:
        m = self.maps[kind]
        if key not in m:
            m[key] = make(len(m) + 1)
        return m[key]

    def _v4(self, m: re.Match) -> str:
        text = m.group(0)
        if scan_addresses._ok_v4(text):
            return text
        return self._pick("v4", text, lambda n: f"192.0.2.{n}" if n < 255 else f"198.51.100.{n - 254}")

    def _v6(self, m: re.Match) -> str:
        text = m.group(0)
        if scan_addresses._ok_v6(text):
            return text
        return self._pick("v6", text, lambda n: f"2001:db8::{n:x}")

    def _host(self, m: re.Match) -> str:
        name = m.group(1)
        if scan_addresses._ok_domain(name, m.group(2)):
            return name
        return self._pick("host", name.lower(), lambda n: f"host{n}.example.net")

    def string(self, s: str) -> str:
        s = EMAIL.sub(lambda m: self._pick("mail", m.group(0).lower(), lambda n: f"user{n}@example.com"), s)
        s = MAC.sub(lambda m: self._pick("mac", m.group(0).lower(), lambda n: f"02:00:00:00:{n >> 8:02x}:{n & 255:02x}"), s)
        s = scan_addresses.IPV4.sub(self._v4, s)
        s = scan_addresses.IPV6.sub(self._v6, s)
        return scan_addresses.DOMAIN.sub(self._host, s)

    def value(self, v, key: str = ""):
        if isinstance(v, dict):
            return {self.string(k): self.value(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x, key) for x in v]
        if isinstance(v, str):
            if SECRET_KEYS.search(key) and v not in SAFE_VALUES:
                raise Unscrubbed(f"value of secret-looking key {key!r} (drop or replace it by hand)")
            return self.string(v)
        return v


def problems(data) -> list[str]:
    """What is still wrong in already scrubbed data (also the CI check on committed fixtures).

    Each finding names the kind and where it is (a JSON path), never the value: the value may be a secret.
    """
    found: list[str] = []

    def walk(v, key: str = "", where: str = "$"):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(k, "", f"{where} (key)")
                walk(x, str(k), f"{where}.{k}")
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, key, f"{where}[{i}]")
        elif isinstance(v, str):
            kinds = [kind for kind, rx in SECRETISH if rx.search(v)]
            kinds += [kind for _n, kind, _m in scan_addresses.scan(v)]
            kinds += ["email" for m in EMAIL.finditer(v)
                      if not m.group(0).lower().endswith(("@example.com", "@example.net", "@example.org"))]
            if SECRET_KEYS.search(key) and v not in SAFE_VALUES and len(v) > 3:
                kinds.append("value of a secret-looking key")
            found.extend(f"{kind} at {where}" for kind in kinds)

    walk(data)
    return found


TEXT_PAIR = re.compile(r"""(?i)["']?([\w.-]*(?:pass(?:word)?|secret|token|api[_-]?key|authorization|cookie|credential|psk|private)[\w.-]*)["']?\s*[:=]\s*["']?([^\s"',;<>&]+)""")
XML_PAIR = re.compile(r"""(?i)<([\w.-]*(?:pass(?:word)?|secret|token|api[_-]?key|credential|psk|private)[\w.-]*)[^>]*>([^<]+)<""")


def text_problems(text: str) -> list[str]:
    """Like problems() for a non-JSON recording; findings name the line, never the value."""
    found: list[str] = []
    for n, line in enumerate(text.splitlines(), 1):
        kinds = [kind for kind, rx in SECRETISH if rx.search(line)]
        kinds += [kind for _n, kind, _m in scan_addresses.scan(line)]
        kinds += ["email" for m in EMAIL.finditer(line)
                  if not m.group(0).lower().endswith(("@example.com", "@example.net", "@example.org"))]
        for rx in (TEXT_PAIR, XML_PAIR):
            for m in rx.finditer(line):
                if m.group(2) not in SAFE_VALUES and len(m.group(2)) > 3:
                    kinds.append("value of a secret-looking key")
        found.extend(f"{kind} at line {n}" for kind in dict.fromkeys(kinds))
    return found


def scrub_text(text: str) -> str:
    sc = Scrubber()
    out = "\n".join(sc.string(line) for line in text.split("\n"))
    left = text_problems(out)
    if left:
        raise Unscrubbed("; ".join(sorted(set(left))[:10]))
    return out


def _load_any(path: str):
    """('json', data) or ('text', str); raises OSError/ValueError (also for binary) so callers fail closed."""
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8")
    if path.endswith(".json"):
        return "json", json.loads(text)
    try:
        return "json", json.loads(text)
    except ValueError:
        return "text", text


def scrub(data):
    result = Scrubber().value(data)
    left = problems(result)
    if left:
        raise Unscrubbed("; ".join(sorted(set(left))[:10]))
    return result


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--check":
        bad = 0
        for name in argv[1:]:
            try:
                kind, data = _load_any(name)
                left = problems(data) if kind == "json" else text_problems(data)
            except (OSError, ValueError) as e:
                left = [f"unreadable: {e}"]  # fail closed
            for item in sorted(set(left)):
                print(f"{name}: {item}")
                bad += 1
        return 1 if bad else 0
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        kind, data = _load_any(argv[0])
        out = scrub(data) if kind == "json" else scrub_text(data)
    except (Unscrubbed, ValueError, OSError) as e:
        print(f"scrub-fixture: refused: {e}", file=sys.stderr)
        return 1
    if kind == "json":
        json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
        print()
    else:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
