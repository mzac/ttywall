"""updates plugin: what has a newer version (docs/plugins/updates.md).

Read-only: ``GET <wud url>/api/containers`` of What's Up Docker, and ``GET /repos/<owner>/<repo>/releases/latest`` of
the GitHub API (with ETag, token optional), ``GET /api/v4/projects/<id>/releases/permalink/latest`` (and the release it redirects to) of GitLab.
Backend ``diun`` only listens: it subscribes (``_mqtt.Subscriber``, which cannot publish) to Diun's MQTT notifier topic and keeps
the pending list in the plugin state. It never pulls, updates or changes anything.
"""

from __future__ import annotations

import base64
import json
import re
import secrets as _secrets
import ssl
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import quote, urljoin, urlsplit

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._mqtt import MqttAuthError, Subscriber, topic_matches, valid_filter
from ttywall.plugins._common import C_GREY, C_WHITE, SEV_FG, Cell, ProblemsWidget, draw_table, notice, parse_iso, read_capped

SEVERITY_DEFAULTS = {"update": "info", "stale": "warn", "security": "warn"}
SEVERITY_TITLES = {"update": "Update available", "stale": "Update older than warn_days or a major version",
                   "security": "Release notes mention a security fix (GitHub, GitLab)"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
BACKENDS = ("wud", "github", "gitlab", "diun")
DIUN_TOPIC = "docker/diun"     # the topic in Diun's own MQTT example (Diun has no default)
DIUN_MAX_PENDING = 200          # entries kept; the oldest go first
DIUN_STATE_BYTES = 60 * 1024    # under the 64 KiB a saved state may have (a larger one is not saved at all)
DIUN_MAX_PAYLOAD = 64 * 1024
DIUN_PUBLISH_EVERY = 1.0
STATE_VERSION = 1
MAX_BODY = 8 * 1024 * 1024
MAX_ROWS = 500
MAX_REPOS = 30
GITLAB_DEFAULT = "https://gitlab.com"
SECURITY_RE = re.compile(r"\b(CVE-\d{4}-\d{3,}|security (fix|update|release|advisory)|vulnerabilit)", re.I)
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9._-]{1,100}$")
PROJECT_RE = re.compile(r"^(\d{1,12}|[A-Za-z0-9][A-Za-z0-9._-]{0,99}(/[A-Za-z0-9._-]{1,100}){1,19})$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~-]{0,63}$")
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"


def parse_repo(text: str) -> tuple[str, str | None]:
    """``owner/repo`` or ``owner/repo:current-version`` -> (repo, current or None)."""
    repo, _, cur = str(text).strip().partition(":")
    repo, cur = repo.strip(), cur.strip()
    if not REPO_RE.match(repo) or (cur and not VERSION_RE.match(cur)):
        raise ValueError(f"bad entry {text!r}: expected 'owner/repo' or 'owner/repo:1.2.3'")
    return repo, cur or None


def parse_project(text: str) -> tuple[str, str | None]:
    """GitLab ``group/project``, ``group/sub/project`` or a numeric id, optionally ``:current-version``."""
    proj, _, cur = str(text).strip().partition(":")
    proj, cur = proj.strip(), cur.strip()
    if not PROJECT_RE.match(proj) or ".." in proj.split("/") or (cur and not VERSION_RE.match(cur)):
        raise ValueError(f"bad entry {text!r}: expected 'group/project', 'group/project:1.2.3' or a project id")
    return proj, cur or None


def _nums(v: str) -> tuple[int, ...] | None:
    m = re.match(r"^[vV]?(\d+(?:\.\d+)*)", v.strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def is_newer(latest: str, current: str) -> bool:
    """Whether ``latest`` is a newer version than ``current`` (dotted numbers; otherwise: just different)."""
    a, b = _nums(latest), _nums(current)
    if a is not None and b is not None:
        n = max(len(a), len(b))  # 1.2 == 1.2.0
        return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))
    return latest.strip().lstrip("vV") != current.strip().lstrip("vV")


def is_major(latest: str, current: str) -> bool:
    a, b = _nums(latest), _nums(current)
    return bool(a and b and a[0] > b[0])


def _clip(v: Any, n: int = 40) -> str:
    return str(v if v is not None else "").replace("\n", " ")[:n]


def _clean(v: Any, n: int) -> str:
    """Untrusted text from a notification: printable characters only."""
    return "".join(ch for ch in str(v if v is not None else "") if ch.isprintable())[:n]


def split_image(image: str) -> tuple[str, str]:
    """``docker.io/library/nginx:1.27@sha256:..`` -> (``nginx``-style repository without the registry's default
    prefixes, tag); no tag means ``latest``."""
    ref = image.split("@", 1)[0]
    head, _, last = ref.rpartition("/")
    repo, sep, tag = last.partition(":")
    repo = f"{head}/{repo}" if head else repo
    for pre in ("docker.io/library/", "docker.io/", "index.docker.io/library/", "index.docker.io/"):
        if repo.startswith(pre):
            repo = repo[len(pre):]
            break
    return repo, (tag if sep and tag else "latest")


def parse_diun(payload: bytes, now: float) -> dict[str, Any] | None:
    """One Diun notification (the MQTT notifier's JSON: ``status`` new|update|unchanged, ``image``, ``digest``,
    ``hostname``, ``platform``, ``created``) -> a plain dict, or None when it is not one (other topics under the
    filter, malformed, no image)."""
    if not payload or len(payload) > DIUN_MAX_PAYLOAD:
        return None
    try:
        doc = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("image"), str) or not doc["image"].strip():
        return None
    repo, tag = split_image(_clean(doc["image"].strip(), 300))
    if not repo:
        return None
    status = _clean(doc.get("status"), 20).lower() or "update"
    host = _clean(doc.get("hostname"), 60)
    digest = _clean(doc.get("digest"), 100)
    return {"status": status, "host": host, "repo": repo[:120], "tag": tag[:60], "platform": _clean(doc.get("platform"), 30),
            "digest": digest, "created": _clean(doc.get("created"), 40), "seen": now}


class DiunPending:
    """The images Diun reported and that nothing has cleared: ``new`` (a tag we had not seen: one pending entry per
    repository, a newer tag replaces the older one) and ``update`` (the digest of a watched tag changed: one per
    tag). ``unchanged`` clears; so does age (``max_age`` seconds, 0 = never)."""

    def __init__(self, entries: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self.entries: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        for k, e in (entries or {}).items():
            if isinstance(e, Mapping) and isinstance(e.get("repo"), str):
                self.entries[str(k)] = {"status": "update", "host": "", "tag": "latest", "platform": "", "digest": "",
                                        "created": "", "seen": 0.0, **{a: b for a, b in e.items() if a != "seen" or isinstance(b, (int, float))}}

    @staticmethod
    def _keys(n: Mapping[str, Any]) -> tuple[str, str]:
        base = f"{n['host']}/{n['repo']}" + (f"@{n['platform']}" if n["platform"] else "")
        return f"{base}:{n['tag']}", base          # (per tag, per repository)

    def add(self, n: Mapping[str, Any]) -> bool:
        """Apply one parsed notification; True when the list changed."""
        tagkey, repokey = self._keys(n)
        if n["status"] in ("unchange", "unchanged"):     # Diun's status is "unchange" (watch.notifyOn)
            gone = [k for k in (tagkey, repokey) if k in self.entries and (k == tagkey or self.entries[k]["tag"] == n["tag"])]
            for k in gone:
                del self.entries[k]
            return bool(gone)
        if n["status"] not in ("new", "update"):
            return False
        key = repokey if n["status"] == "new" else tagkey
        old = self.entries.get(key)
        entry = {k: n[k] for k in ("status", "host", "repo", "tag", "platform", "digest", "created", "seen")}
        if old and old["digest"] == entry["digest"] and old["tag"] == entry["tag"] and old["status"] == entry["status"]:
            return False                              # the same news again: keep when it was first seen
        self.entries.pop(key, None)
        self.entries[key] = entry
        while len(self.entries) > DIUN_MAX_PENDING:
            self.entries.popitem(last=False)
        return True

    def expire(self, now: float, max_age: float) -> bool:
        if max_age <= 0:
            return False
        old = [k for k, e in self.entries.items() if now - float(e.get("seen") or 0) > max_age]
        for k in old:
            del self.entries[k]
        return bool(old)

    def dump(self) -> dict[str, Any]:
        """The saved state; the oldest entries are dropped (from the list too) until it fits ``DIUN_STATE_BYTES``."""
        while True:
            doc = {"v": STATE_VERSION, "pending": dict(self.entries)}
            size = len(json.dumps(doc, sort_keys=True))     # measured as the store measures it
            if size <= DIUN_STATE_BYTES or not self.entries:
                return doc
            for _ in range(max(1, len(self.entries) * (size - DIUN_STATE_BYTES) // size + 1)):
                if self.entries:
                    self.entries.popitem(last=False)

    @classmethod
    def load(cls, data: Any) -> "DiunPending":
        if isinstance(data, Mapping) and data.get("v") == STATE_VERSION and isinstance(data.get("pending"), Mapping):
            return cls(data["pending"])
        return cls()


class UpdatesPlugin(Plugin):
    api = 1
    name = "updates"
    title = "Updates"
    category = "security"
    summary = "Containers and projects with a newer version (What's Up Docker, Diun, GitHub, GitLab releases)."
    keywords = ("update", "upgrade", "docker", "container", "image", "wud", "release", "github", "gitlab", "version", "diun")
    default_interval = 3600.0
    inherits_server_mqtt = True      # backend diun without a host: the broker ttywall itself uses
    secrets = {"password": "Password for What's Up Docker basic auth, or of the MQTT user (backend diun; optional)",
               "token": "GitHub or GitLab token (optional: raises the rate limit; GitHub needs no scope for public "
                        "repositories, GitLab needs read_api for private projects)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "backend": {"enum": list(BACKENDS), "default": "wud", "title": "Backend",
                        "description": "wud: What's Up Docker (needs the URL). github: releases of the repositories listed. gitlab: releases of the projects listed. diun: images Diun reported over MQTT (read only: ttywall listens, never publishes)",
                        "x-ttywall": {"order": 1}},
            "url": {"type": "string", "format": "uri", "title": "What's Up Docker URL",
                    "description": "Backend wud: e.g. http://wud.example.net:3000",
                    "x-ttywall": {"order": 2}},
            "username": {"type": "string", "maxLength": 100, "title": "Username",
                         "description": "Backend wud: only when its basic auth is on. Backend diun: only when the broker needs a login to read (the password is a secret)",
                         "x-ttywall": {"order": 3, "advanced": True}},
            "repositories": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_REPOS, "title": "Repositories",
                             "description": "Backend github, one per line: 'owner/repo:1.2.3' (your running version) "
                                            "or 'owner/repo' (shows the latest release only)",
                             "x-ttywall": {"order": 4}},
            "projects": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_REPOS, "title": "GitLab projects",
                         "description": "Backend gitlab, one per line: 'group/project:1.2.3' (your running version), "
                                        "'group/project' or a numeric project id (shows the latest release only)",
                         "x-ttywall": {"order": 5}},
            "gitlab_url": {"type": "string", "format": "uri", "default": GITLAB_DEFAULT, "title": "GitLab URL",
                           "description": "Backend gitlab: change it for a self-hosted GitLab",
                           "x-ttywall": {"order": 6, "advanced": True}},
            "warn_days": {"type": "integer", "minimum": 0, "maximum": 3650, "default": 30, "title": "Warn after",
                          "description": "An update published longer ago than this is a warning; 0 never",
                          "x-ttywall": {"order": 7, "unit": "days"}},
            "warn_major": {"type": "boolean", "default": False, "title": "Warn on a major version",
                           "description": "A new major version is a warning at once",
                           "x-ttywall": {"order": 8}},
            "api_url": {"type": "string", "format": "uri", "default": "https://api.github.com", "title": "GitHub API URL",
                        "description": "Change it only for GitHub Enterprise or a test server",
                        "x-ttywall": {"order": 9, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": SEVERITY_TITLES[k]}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 10, "advanced": True}},
            "topic": {"type": "string", "maxLength": 200, "default": DIUN_TOPIC, "title": "Diun topic",
                      "description": "Backend diun: the topic (or a filter with + and #) of Diun's MQTT notifier, its notif.mqtt.topic",
                      "x-ttywall": {"order": 11}},
            "host": {"type": "string", "maxLength": 253, "title": "Broker",
                     "description": "Backend diun: host name of the MQTT broker, e.g. mqtt.example.net. Empty: the broker ttywall uses "
                                    "(Settings > MQTT), with its port, TLS and login",
                     "x-ttywall": {"order": 12}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "title": "Port",
                     "description": "Backend diun: default 1883, or 8883 with TLS", "x-ttywall": {"order": 13, "advanced": True}},
            "tls": {"type": "boolean", "title": "TLS", "description": "Backend diun: connect with TLS (the common options ca_file and verify apply)",
                    "x-ttywall": {"order": 14, "advanced": True}},
            "max_age_days": {"type": "integer", "minimum": 0, "maximum": 3650, "default": 90, "title": "Forget after",
                             "description": "Backend diun: a pending image is dropped this long after Diun reported it when nothing "
                                            "cleared it earlier (Diun only reports, it never says an image was updated); 0 keeps it",
                             "x-ttywall": {"order": 15, "unit": "days"}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._etags: dict[str, tuple[str, Any]] = {}  # url -> (etag, parsed body)
        # GitLab: permalink url -> (release url it led to, etag, raw body); one entry per project, so a new release
        # replaces the old one instead of piling up
        self._gl_etags: dict[str, tuple[str, str, bytes]] = {}

    @staticmethod
    def inherits_server_mqtt_when(raw: Mapping[str, Any]) -> bool:
        return str(raw.get("backend") or "wud") == "diun"

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        backend = str(options.get("backend") or "wud")
        if backend == "diun":
            return None if valid_filter(str(options.get("topic") or DIUN_TOPIC)) else (["topic"], "bad-topic")
        if backend == "wud":
            if not str(options.get("url") or "").strip():
                return ["url"], "backend wud needs the What's Up Docker URL"
            return None
        field, parse = ("repositories", parse_repo) if backend == "github" else ("projects", parse_project)
        entries = options.get(field) or []
        if not entries:
            return [field], f"backend {backend} needs at least one entry in {field}"
        for n, e in enumerate(entries):
            try:
                parse(e)
            except ValueError:
                return [field, n], "bad-entry"
        return None

    # ---- backends ----------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, url: str, headers: dict[str, str]) -> bytes:
        async with ctx.http().get(url, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"the server rejected the credentials (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"answered HTTP {r.status}")
            return await read_capped(r, MAX_BODY, "the answer")

    async def _wud(self, ctx: Context) -> tuple[list[dict[str, Any]], int]:
        """-> (updates found as plain dicts, containers checked)."""
        base = str(ctx.config.get("url") or "").rstrip("/")
        if not base:
            raise ValueError("backend wud needs the What's Up Docker URL")
        user = str(ctx.config.get("username") or "")
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if user:
            pw = ctx.secret("password", required=True) or ""
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        raw = await self._get(ctx, f"{base}/api/containers", headers)
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("unexpected answer from What's Up Docker (not JSON)") from None
        if isinstance(body, dict) and isinstance(body.get("data"), list):
            body = body["data"]
        if not isinstance(body, list) or not all(isinstance(c, dict) for c in body):
            raise ValueError("unexpected answer from What's Up Docker")
        out: list[dict[str, Any]] = []
        for c in body:
            if c.get("updateAvailable") is not True:
                continue
            kind = c.get("updateKind") if isinstance(c.get("updateKind"), dict) else {}
            res = c.get("result") if isinstance(c.get("result"), dict) else {}
            img = c.get("image") if isinstance(c.get("image"), dict) else {}
            tag = img.get("tag") if isinstance(img.get("tag"), dict) else {}
            name = _clip(c.get("displayName") or c.get("name") or img.get("name") or "?", 60)
            cur = _clip(kind.get("localValue") or tag.get("value"), 40)
            new = _clip(kind.get("remoteValue") or res.get("tag"), 40)
            out.append({"key": f"wud/{_clip(c.get('id') or c.get('name') or name, 80)}", "name": name, "current": cur,
                        "latest": new, "published": res.get("created") if isinstance(res.get("created"), str) else "",
                        "major": str(kind.get("semverDiff") or "") == "major", "security": False})
        return out, len(body)

    async def _github(self, ctx: Context) -> tuple[list[dict[str, Any]], int]:
        entries = [parse_repo(e) for e in ctx.config.get("repositories") or []]
        if not entries:
            raise ValueError("backend github needs at least one repository")
        base = str(ctx.config.get("api_url") or "https://api.github.com").rstrip("/")
        token = ctx.secret("token") or ""
        out: list[dict[str, Any]] = []
        errors: list[Exception] = []
        for repo, current in entries:
            url = f"{base}/repos/{repo}/releases/latest"
            headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            hit = self._etags.get(url)
            if hit:
                headers["If-None-Match"] = hit[0]
            try:
                async with ctx.http().get(url, headers=headers) as r:
                    if r.status == 304 and hit:
                        rel = hit[1]
                    elif r.status == 404:
                        out.append({"key": f"github/{repo}", "name": repo, "current": current or "", "latest": "",
                                    "error": "no release found"})
                        continue
                    elif r.status == 401:
                        raise AuthError("GitHub rejected the token (HTTP 401)")
                    elif r.status in (403, 429):
                        raise ConnectionError(f"GitHub rate limit reached (HTTP {r.status}); set a token")
                    elif r.status != 200:
                        raise ConnectionError(f"GitHub answered HTTP {r.status}")
                    else:
                        raw = await read_capped(r, MAX_BODY, "the GitHub answer")
                        rel = json.loads(raw)
                        if not isinstance(rel, dict) or not isinstance(rel.get("tag_name"), str):
                            raise ValueError("unexpected answer from GitHub")
                        # keep only what is used: release notes can be large
                        rel = {"tag_name": rel["tag_name"], "published_at": rel.get("published_at"),
                               "body": rel["body"][:20000] if isinstance(rel.get("body"), str) else ""}
                        etag = r.headers.get("ETag")
                        if etag:
                            self._etags[url] = (etag, rel)
            except AuthError:
                raise
            except Exception as e:
                errors.append(e)
                out.append({"key": f"github/{repo}", "name": repo, "current": current or "", "latest": "",
                            "error": "could not be fetched"})
                continue
            latest = _clip(rel["tag_name"])
            pub = rel.get("published_at") if isinstance(rel.get("published_at"), str) else ""
            body = rel.get("body") if isinstance(rel.get("body"), str) else ""
            row = {"key": f"github/{repo}", "name": repo, "current": current or "", "latest": latest,
                   "published": pub, "major": bool(current) and is_major(latest, current),
                   "security": bool(SECURITY_RE.search(body[:20000])), "known": bool(current)}
            row["update"] = bool(current) and is_newer(latest, current)
            out.append(row)
        if errors and len(errors) == len(entries):
            raise errors[0]
        return out, len(entries)

    async def _gitlab_get(self, ctx: Context, url: str, headers: dict[str, str]) -> tuple[int, bytes]:
        """GET following at most a few redirects, and only to the same scheme, host and port: ``permalink/latest``
        answers 302 to ``/releases/<tag>``, and the ``PRIVATE-TOKEN`` header must never travel to another host."""
        origin = urlsplit(url)[:2]
        start = url
        cached = self._gl_etags.get(start)
        for _ in range(4):
            hit = cached if cached and cached[0] == url else None
            sent = {**headers, "If-None-Match": hit[1]} if hit else headers
            async with ctx.http().get(url, headers=sent, allow_redirects=False) as r:
                if r.status == 304 and hit:  # unchanged: the cached body, no transfer
                    return 200, hit[2]
                if r.status in (301, 302, 303, 307, 308):
                    nxt = urljoin(url, r.headers.get("Location") or "")
                    if urlsplit(nxt)[:2] != origin:
                        raise ConnectionError("GitLab redirected to another host (not followed)")
                    url = nxt
                    continue
                if r.status != 200:
                    return r.status, b""
                raw = await read_capped(r, MAX_BODY, "the GitLab answer")
                etag = r.headers.get("ETag")
                if etag:
                    self._gl_etags[start] = (url, etag, raw)
                else:
                    self._gl_etags.pop(start, None)
                return 200, raw
        raise ConnectionError("GitLab redirected too often")

    async def _gitlab(self, ctx: Context) -> tuple[list[dict[str, Any]], int]:
        entries = [parse_project(e) for e in ctx.config.get("projects") or []]
        if not entries:
            raise ValueError("backend gitlab needs at least one project")
        base = str(ctx.config.get("gitlab_url") or GITLAB_DEFAULT).rstrip("/")
        token = ctx.secret("token") or ""
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if token:
            headers["PRIVATE-TOKEN"] = token
        out: list[dict[str, Any]] = []
        errors: list[Exception] = []
        for proj, current in entries:
            key = f"gitlab/{proj}"
            url = f"{base}/api/v4/projects/{quote(proj, safe='')}/releases/permalink/latest"
            try:
                status, raw = await self._gitlab_get(ctx, url, headers)
                if status == 404:
                    # GitLab also answers 404 for a private project without a token that may read it
                    out.append({"key": key, "name": proj, "current": current or "", "latest": "",
                                "error": "no release found (or no access)"})
                    continue
                if status in (401, 403):
                    raise AuthError(f"GitLab rejected the token (HTTP {status})")
                if status == 429:
                    raise ConnectionError("GitLab rate limit reached (HTTP 429); set a token")
                if status != 200:
                    raise ConnectionError(f"GitLab answered HTTP {status}")
                rel = json.loads(raw)
                if not isinstance(rel, dict) or not isinstance(rel.get("tag_name"), str):
                    raise ValueError("unexpected answer from GitLab")
            except AuthError:
                raise
            except Exception as e:
                errors.append(e)
                out.append({"key": key, "name": proj, "current": current or "", "latest": "", "error": "could not be fetched"})
                continue
            latest = _clip(rel["tag_name"])
            pub = rel.get("released_at") or rel.get("created_at")
            body = rel.get("description") if isinstance(rel.get("description"), str) else ""
            out.append({"key": key, "name": proj, "current": current or "", "latest": latest,
                        "published": pub if isinstance(pub, str) else "", "major": bool(current) and is_major(latest, current),
                        "security": bool(SECURITY_RE.search(body[:20000])), "known": bool(current),
                        "update": bool(current) and is_newer(latest, current)})
        if errors and len(errors) == len(entries):
            raise errors[0]
        return out, len(entries)

    # ---- diun (MQTT, listen only) ------------------------------------------------------------------------------

    def _sub(self, ctx: Context) -> Subscriber:
        host = str(ctx.config.get("host") or "")
        if not host:
            raise ValueError("no broker: set a host here or configure MQTT in the settings")
        tls = bool(ctx.config.get("tls"))
        port = int(ctx.config.get("port") or (8883 if tls else 1883))
        sslctx = None
        if tls:
            sslctx = ssl.create_default_context(cafile=ctx.config.get("ca_file") or None)
            if ctx.config.get("verify") is False:
                sslctx.check_hostname = False
                sslctx.verify_mode = ssl.CERT_NONE
        user = ctx.value("username") or None
        pw = (ctx.secret("password") or None) if user else None
        return Subscriber(host, port, client_id=f"ttywall-src-{_secrets.token_hex(4)}", username=user, password=pw, tls=sslctx,
                          timeout=float(ctx.config.get("timeout") or 10), qos=1)

    async def _open(self, ctx: Context, flt: str) -> Subscriber:
        sub = self._sub(ctx)
        try:
            await sub.connect()
            if await sub.subscribe([flt]):
                raise ConnectionError("the broker refused the subscription (check its access rules)")
        except MqttAuthError as e:
            await sub.close()
            raise AuthError(str(e)) from None
        except BaseException:
            await sub.close()
            raise
        return sub

    def _diun_snapshot(self, pending: DiunPending, now: float, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        warn_days = int(ctx.config.get("warn_days") if ctx.config.get("warn_days") is not None else 30)
        items: list[Item] = []
        oldest = 0
        for key, e in list(pending.entries.items())[-MAX_ROWS:]:
            days = max(0, int((now - float(e["seen"])) // 86400)) if e["seen"] else None
            if days is not None:
                oldest = max(oldest, days)
            latest = e["tag"] + (f"@{e['digest'].split(':')[-1][:8]}" if e["status"] == "update" and e["digest"] else "")
            name = e["repo"] + (f" ({e['host']})" if e["host"] else "")
            severity, why = Severity.parse(sev["update"]), []
            if warn_days and days is not None and days >= warn_days:
                severity, why = max(severity, Severity.parse(sev["stale"])), [f"reported {days} days ago"]
            detail = ("new tag " if e["status"] == "new" else "new image for ") + e["tag"] + "".join(f"; {w}" for w in why)
            items.append(Item(f"diun/{key}", name, severity, detail,
                              labels={"kind": "update", "name": name, "current": "", "latest": latest, "update": "1",
                                      "age": "" if days is None else str(days)}))
        return Snapshot(items=tuple(items), facts={"updates": len(items), "checked": len(items), "oldest_days": oldest})

    async def _run_diun(self, ctx: Context) -> None:
        flt = str(ctx.config.get("topic") or DIUN_TOPIC)
        if not valid_filter(flt):
            raise ValueError("option topic is not a valid MQTT topic filter")
        max_age = float(ctx.config.get("max_age_days") if ctx.config.get("max_age_days") is not None else 90) * 86400
        pending = DiunPending.load(ctx.load_state())
        pending.expire(self._now(), max_age)
        ctx.publish(self._diun_snapshot(pending, self._now(), ctx))    # what was pending before a restart, at once
        sub = await self._open(ctx, flt)
        tick = max(1.0, min(ctx.interval / 2, 60.0))
        try:
            last, dirty, saved = time.monotonic(), False, False
            while True:
                msg = await sub.next(DIUN_PUBLISH_EVERY if dirty else tick)
                if msg is not None and topic_matches(flt, msg[0]):
                    n = parse_diun(msg[1], self._now())
                    if n is not None and pending.add(n):
                        dirty = saved = True
                now = time.monotonic()
                if now - last >= (DIUN_PUBLISH_EVERY if dirty else tick):
                    if pending.expire(self._now(), max_age):
                        dirty = saved = True
                    if saved:
                        ctx.save_state(pending.dump())
                        saved = False
                    ctx.publish(self._diun_snapshot(pending, self._now(), ctx))
                    last, dirty = now, False
        finally:
            await sub.close()

    async def run(self, ctx: Context) -> None:
        if str(ctx.config.get("backend") or "wud") == "diun":
            await self._run_diun(ctx)
        else:
            await super().run(ctx)

    # ---- poll --------------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        backend = str(ctx.config.get("backend") or "wud")
        if backend not in BACKENDS:
            raise ValueError(f"unknown backend {backend!r}")
        if backend == "diun":
            raise NotImplementedError("backend diun listens (run), it is not polled")
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        warn_days = int(ctx.config.get("warn_days") if ctx.config.get("warn_days") is not None else 30)
        warn_major = bool(ctx.config.get("warn_major"))
        rows, checked = await {"wud": self._wud, "github": self._github, "gitlab": self._gitlab}[backend](ctx)
        now = self._now()
        items: list[Item] = []
        oldest = 0
        for r in rows[:MAX_ROWS]:
            labels = {"kind": "update", "name": r["name"], "current": r["current"], "latest": r["latest"],
                      "update": "0", "age": ""}
            if r.get("error"):
                items.append(Item(r["key"], r["name"], Severity.UNKNOWN, r["error"], labels=labels))
                continue
            if backend != "wud" and not r["update"]:
                detail = "up to date" if r.get("known") else f"latest release {r['latest']}"
                items.append(Item(r["key"], r["name"], Severity.OK, detail, labels=labels))
                continue
            pub = parse_iso(r.get("published"))
            days = max(0, int((now - pub.astimezone(timezone.utc).timestamp()) // 86400)) if pub else None
            labels.update(update="1", age="" if days is None else str(days))
            if days is not None:
                oldest = max(oldest, days)
            severity, why = Severity.parse(sev["update"]), []
            if r.get("security"):
                severity, why = max(severity, Severity.parse(sev["security"])), why + ["security fix mentioned"]
            if warn_major and r.get("major"):
                severity, why = max(severity, Severity.parse(sev["stale"])), why + ["new major version"]
            if warn_days and days is not None and days >= warn_days:
                severity, why = max(severity, Severity.parse(sev["stale"])), why + [f"published {days} days ago"]
            detail = f"{r['current'] or '?'} -> {r['latest'] or '?'}" + "".join(f"; {w}" for w in why)
            items.append(Item(r["key"], r["name"], severity, detail, labels=labels))
        n = sum(1 for i in items if i.labels.get("update") == "1")
        return Snapshot(items=tuple(items), facts={"updates": n, "checked": checked, "oldest_days": oldest})

    async def test(self, ctx: Context) -> str:
        if str(ctx.config.get("backend") or "wud") == "diun":
            flt = str(ctx.config.get("topic") or DIUN_TOPIC)
            if not valid_filter(flt):
                raise ValueError("option topic is not a valid MQTT topic filter")
            sub = await self._open(ctx, flt)
            await sub.close()
            n = len(DiunPending.load(ctx.load_state()).entries)
            return f"connected to {sub.host}:{sub.port}, subscribed to {flt}; {n} pending update{'' if n == 1 else 's'} remembered"
        snap = await self.poll(ctx)
        return f"connected; {snap.facts['checked']} checked, {snap.facts['updates']} with an update"


# ---- widgets ---------------------------------------------------------------------------------------------------

COLUMNS = (
    Column("NAME", 6, 9),
    Column("CURRENT", 6, 5),
    Column("LATEST", 6, 6),
    Column("AGE", 3, 8, "r"),
)


class ListWidget:
    """Updates available: name, current -> latest, age of the new version; then GitHub repositories listed without
    a version (latest release only) and rows that could not be fetched. Options: ``max`` (rows)."""

    size_hints = SizeHints((32, 5), (60, 12), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.items:
            notice(canvas, view, "everything is up to date" if "checked" in view.facts else "no data")
            return
        ups = [i for i in view.items if i.labels.get("update") == "1"]
        # GitHub entries without a running version (latest release only) and rows that could not be fetched
        extra = [i for i in view.items if i.labels.get("update") != "1"
                 and (i.severity is Severity.UNKNOWN or (not i.labels.get("current") and i.labels.get("latest")))]
        if not ups and not extra:
            notice(canvas, view, "everything is up to date")
            return

        def age(i: Item) -> int:
            a = i.labels.get("age")
            return int(a) if a and a.isdigit() else -1

        rows = []
        for it in sorted(ups, key=lambda i: (-int(i.severity), -age(i), i.title)):
            fg = SEV_FG.get(it.severity, C_GREY)
            a = age(it)
            rows.append((Cell(it.title, fg, it.severity >= Severity.WARN), Cell(it.labels.get("current") or "-", C_GREY),
                         Cell(it.labels.get("latest") or "-", C_WHITE),
                         Cell("-" if a < 0 else "today" if a == 0 else f"{a}d" if a < 1000 else f"{a // 365}y", C_GREY)))
        for it in sorted(extra, key=lambda i: (i.severity is not Severity.UNKNOWN, i.title)):
            unknown = it.severity is Severity.UNKNOWN
            rows.append((Cell(it.title, C_GREY), Cell(it.labels.get("current") or "-", C_GREY),
                         Cell(_clip(it.detail, 40) if unknown else it.labels.get("latest") or "-", C_GREY), Cell("", C_GREY)))
        draw_table(canvas, COLUMNS, rows[: self.max] if self.max else rows)


UpdatesPlugin.widgets = {"list": ListWidget, "problems": ProblemsWidget}
