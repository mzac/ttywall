#!/usr/bin/env python3
"""Scan tracked text files for addresses and domains that are not reserved for documentation.

Public-repo rule (CLAUDE.md): only 192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24, private/loopback/link-local
ranges, 2001:db8::/32 and example.com/.net/.org (+ .test/.invalid/.example/.local/.lan/.internal) may appear.
Exit 1 and a list when something else is found. `scan(text)` and `scan_file` are used by tests and by the fixture
scrubber (scripts/scrub-fixture.py), which fails closed on the same patterns.
"""
from __future__ import annotations

import io
import ipaddress
import re
import subprocess
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")
IPV6 = re.compile(r"(?<![\w:.])[0-9a-fA-F:]{3,39}(?![\w:.])")
DOMAIN = re.compile(r"(?<![\w@.-])((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+([a-z]{2,24}))(?![\w-])", re.I)

# Documentation ranges, private ranges (RFC 1918, CGNAT used by tailnets, loopback, link-local, unspecified, multicast).
V4_OK = [ipaddress.ip_network(n) for n in (
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "127.0.0.0/8", "169.254.0.0/16", "0.0.0.0/8", "100.64.0.0/10", "224.0.0.0/4", "255.255.255.255/32")]
V6_OK = [ipaddress.ip_network(n) for n in ("2001:db8::/32", "fe80::/10", "fc00::/7", "::/128", "::1/128", "ff00::/8")]

# Domains: reserved names and the project's own / well-known public software hosts that docs must name.
DOMAIN_OK_SUFFIX = (
    "example.com", "hamqsl.com", "pskreporter.info", "retrieve.pskreporter.info", "wspr.live", "db1.wspr.live", "wsprnet.org", "example.net", "example.org", "example", "test", "invalid", "local", "lan", "internal",
    "localhost", "home.arpa", "github.com", "githubusercontent.com", "ghcr.io", "github.io", "githubassets.com",
    "python.org", "pypi.org", "pythonhosted.org", "docker.com", "kubernetes.io", "helm.sh", "home-assistant.io",
    "mozilla.org", "w3.org", "jsonfeed.org", "search.yahoo.com", "ietf.org", "rfc-editor.org", "wikipedia.org", "creativecommons.org", "mit-license.org",
    "npmjs.com", "playwright.dev", "sqlite.org", "mosquitto.org", "eclipse.org", "openstreetmap.org", "unsplash.com",
    "pixabay.com", "pexels.com", "wikimedia.org", "mediawiki.org", "gnu.org", "apache.org", "opensource.org", "shields.io",
    "tailscale.com", "talos.dev", "cert-manager.io", "icinga.com", "librenms.org", "ui.com", "ubnt.com", "ntp.org", "pool.ntp.org",
    "debian.org", "ubuntu.com", "alpinelinux.org", "kernel.org", "freedesktop.org", "systemd.io", "openssl.org",
    "cloudflare.com", "amazonaws.com", "letsencrypt.org", "traefik.io", "nginx.org", "caddyserver.com", "anthropic.com", "claude.com",
    "claude.ai", "dejavu-fonts.org", "gitlab.com", "checkmk.com", "readthedocs.io", "stackoverflow.com", "mqtt.org", "json.org", "modelcontextprotocol.io",
    "yaml.org", "pydantic.dev", "aiohttp.org", "palletsprojects.com", "jinja.palletsprojects.com", "diun.net",
    "grafana.com", "prometheus.io", "docs.docker.com", "ghcr.io", "quay.io", "gcr.io", "k8s.io", "x-k8s.io",
    "cncf.io", "jsdelivr.net", "xkcd.com", "proxmox.com", "truenas.com", "synology.com", "fedoraproject.org",
    "gpsd.gitlab.io", "redhat.com", "microsoft.com", "google.com", "apple.com", "amazon.com", "mozilla.com", "slack.com", "discord.com",
    "docker.io", "sigstore.dev", "healthchecks.io", "status.io", "coreos.com", "openstreetmap.fr", "victoriametrics.com", "longhorn.io",
    "cnpg.io", "argoproj.io", "example.edu", "example.xyz", "tailnet-synthetic.ts.net", "a.b.ts.net",
    "json-schema.org", "iana.org", "crazymax.dev", "naturalearthdata.com", "ourairports.com", "naciscdn.org",
    "llmstxt.org", "codeberg.org", "overpass-api.de", "kumi.systems", "private.coffee", "mictronics.de",
    # Public services that source plugins read (their docs pages name them); a tenant domain only as "example.".
    "cisa.gov", "nvd.nist.gov", "adsb.fi", "adsb.lol", "hexdb.io", "opendatacommons.org", "ripe.net", "usgs.gov", "noaa.gov", "gdacs.org", "commission.europa.eu", "weather.gov", "weather.gc.ca", "tides.gc.ca", "api-iwls.dfo-mpo.gc.ca", "meteoalarm.org", "open-meteo.com", "weatherflow.com", "7timer.info", "tempestwx.com", "pagerduty.com",
    "eia.gov", "carbonintensity.org.uk", "donnees.hydroquebec.com",  # gridmix
    "thespacedevs.com",  # launches
    "raspberryshake.org",  # seismo: the maker of the device
    "spaceapi.io",  # spaceapi: the schema's documentation
    "digitraffic.fi", "barentswatch.no", "aiscatcher.org", "aishub.net", "aisstream.io", "kystverket.no", "norge.no",  # ais
    "environment.data.gov.uk", "pegelonline.wsv.de", "eccc-msc.github.io",  # rivers
    "nationalarchives.gov.uk", "govdata.de",  # rivers: the licences
    "gbfs.org", "creativecommons.org", "opendatacommons.org",  # bikeshare: the specification and licences
    "praytimes.org", "aladhan.com", "data.gov.sg",  # prayer: the published conventions and timetable
    "gatech.edu", "celestrak.org", "space-track.org",
    "usno.navy.mil",  # the reference almanac of tests/core/test_astro.py
    "ssd.jpl.nasa.gov",  # planet elements and reference positions of core/skycalc.py and its test
    "epic.gsfc.nasa.gov",  # picture
    "metmuseum.org", "clevelandart.org",  # museum
    "tatoeba.org",  # wordwall: where a user can get example sentences
    "fleetdm.com",
    "atlassian.com", "dev.azure.com", "example.atlassian.net", "example.zendesk.com", "example.freshservice.com", "example.freshdesk.com",
    "ample.com",  # tests/plugins/test_dns.py: the fragment of a name cut in two
    # Public references cited by the research in docs/design/weather-graphics.md (standards bodies, met services,
    # manufacturers' manuals, papers).
    "wmo.int", "ecmwf.int", "metoffice.gov.uk", "aviationweather.gov", "faa.gov", "cdc.gov", "bts.gov", "mt.gov",
    "gov.bc.ca", "who.int", "icnirp.org", "ametsoc.org", "ucar.edu", "wisc.edu", "uky.edu", "utah.edu", "montana.edu",
    "ubc.ca", "springer.com", "grdc.com.au", "cpa.uk.net", "vaisala.com", "campbellsci.com", "davisinstruments.com",
    "raymarine.com", "garmin.com", "earthnetworks.com", "xweather.com", "esri.com", "cumuluswiki.org",
    "pilotinstitute.com", "weatherandclimate.com", "barani.squarespace.com", "ifactoryapp.com", "manualmachine.com",
    "manualsdir.com", "manula.com",
)
# File-name-like tails that look like domains (module.attr, file.ext, ...).
NOT_TLD = {
    "py", "md", "json", "yml", "yaml", "txt", "toml", "html", "js", "css", "sh", "png", "jpg", "jpeg", "svg", "gif",
    "db", "cfg", "ini", "conf", "lock", "in", "j2", "tpl", "csv", "log", "pem", "key", "crt", "zip", "gz", "tar",
    "pyc", "so", "whl", "bin", "out", "rs", "go", "ts", "tsx", "jsx", "c", "h", "cpp", "pdf", "xml", "env", "mjs",
    "woff", "woff2", "ttf", "psf", "gz", "bz2", "xz", "sql", "tmpl", "sample", "example", "ex", "keep", "map",
    "service", "timer", "socket", "target", "mount", "rules", "yamllint", "local", "pub", "typed", "orig", "bak",
    "tmp", "swp", "age", "raw", "rgb", "webp", "ico", "icns", "ppm", "pgm", "pbm", "dat", "idx", "pack", "id",
}
# Real TLDs that mean "this is a host name" when the text ends in them.
TLDS = {
    "com", "net", "org", "io", "dev", "co", "uk", "nl", "fr", "eu", "biz", "xyz",
    "cloud", "ai", "tv", "cc", "se", "fi", "dk", "pl", "cz", "au", "nz", "jp", "cn",
    "ru", "br", "site", "online", "tech", "pro", "mil", "gov", "edu", "int", "mobi",
    "de", "ca", "ch", "us", "be", "ie", "es", "me", "it", "systems", "coffee",
}

SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".ttf", ".psf", ".gz", ".zip", ".db",
               ".webp", ".pyc", ".lock", ".svg", ".gpg", ".bin"}
SKIP_PATHS = ("CHANGELOG.md", "uv.lock", "package-lock.json", "src/ttywall/web/static/vendor/",
              "src/ttywall/render/gfx/data/", "scripts/scan-addresses.py", "tests/test_docs_checks.py")


def _ok_v4(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return True  # not an address (version number like 1.2.3.400): not our business
    return any(ip in net for net in V4_OK)


def _ok_v6(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return True
    return any(ip in net for net in V6_OK)


def _ok_domain(name: str, tld: str) -> bool:
    low = name.lower()
    if tld.lower() not in TLDS:
        return True
    return any(low == s or low.endswith("." + s) for s in DOMAIN_OK_SUFFIX)


def scan(text: str) -> list[tuple[int, str, str]]:
    """Return (line, kind, match) for each address or domain outside the allow-list."""
    out: list[tuple[int, str, str]] = []
    for n, line in enumerate(text.splitlines(), 1):
        for m in IPV4.finditer(line):
            if not _ok_v4(m.group(0)):
                out.append((n, "ipv4", m.group(0)))
        for m in IPV6.finditer(line):
            s = m.group(0)
            if ("::" in s or s.count(":") == 7) and not _ok_v6(s):
                out.append((n, "ipv6", s))
        for m in DOMAIN.finditer(line):
            if not _ok_domain(m.group(1), m.group(2)):
                out.append((n, "domain", m.group(1)))
    return out


def tracked_files() -> list[Path]:
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout.split(b"\0")
    files = []
    for raw in names:
        if not raw:
            continue
        rel = raw.decode()
        if Path(rel).suffix.lower() in SKIP_SUFFIX or rel.startswith(SKIP_PATHS) or rel in SKIP_PATHS:
            continue
        p = ROOT / rel
        if p.is_file():
            files.append(p)
    return files


def _py_strings(text: str) -> str:
    """Only the string literals and comments of Python source, line numbers kept (attribute access is not a host)."""
    lines = [""] * (text.count("\n") + 2)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in (tokenize.STRING, tokenize.COMMENT) or tok.type == getattr(tokenize, "FSTRING_MIDDLE", -1):
                for i, part in enumerate(tok.string.split("\n")):
                    lines[tok.start[0] - 1 + i] += " " + part
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return text
    return "\n".join(lines)


def scan_file(path: Path) -> list[tuple[int, str, str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return []
    if path.suffix == ".py" or text.startswith("#!/usr/bin/env python"):
        text = _py_strings(text)
    elif path.suffix == ".html":
        text = re.sub(r"\{[{%].*?[}%]\}", " ", text)  # Jinja expressions are code, not host names
    text = re.sub(r"%[0-9A-Fa-f]{2}", " ", text)  # URL escapes
    return scan(text)


def main(argv: list[str]) -> int:
    paths = [Path(a) for a in argv] or tracked_files()
    bad = 0
    for p in paths:
        for n, kind, match in scan_file(p):
            rel = p.relative_to(ROOT) if p.is_absolute() and ROOT in p.parents else p
            print(f"{rel}:{n}: {kind} {match}")
            bad += 1
    if bad:
        print(f"{bad} address(es)/domain(s) outside the documentation allow-list", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
