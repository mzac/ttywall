"""Inbound webhooks (#151, docs/webhooks.md): a secret URL per hook, rules on the JSON body, actions through the
controller.

Three parts, none of which runs code from the sender or from the settings:

* the **condition language** (``parse_condition``): ``path op value`` where the path walks the JSON body
  (``alarm.triggers[*].key``), the operators are ``==  !=  in  not in  exists  not exists  <  <=  >  >=`` and the value
  is a JSON literal. A ``[*]`` in the path makes it match when ANY element matches (``!=`` and ``not in`` are the exact
  negations). No ``eval``, no functions, no regular expressions: a hostile body cannot make a condition expensive
  beyond the walk of the (64 KiB) body;
* the **document** of a hook (``parse_hook``), the shape of ``webhooks:`` in the bootstrap file;
* the **hub** (``WebhookHub``): authentication (secret hash, optional signature, IP allow-list), rate limits, the
  rules, the actions, the ``for:`` revert and the metadata of the last deliveries. The body text is never stored,
  logged or echoed; text from it reaches a display only through ``{path}`` placeholders of a message, one scalar,
  printable characters only, at most 80 characters.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

log = logging.getLogger(__name__)

MAX_BODY = 64 * 1024
MAX_COND = 300
MAX_DEPTH = 12
MAX_LIST = 50
MAX_FIELD = 80
KEEP_DELIVERIES = 20
DEFAULT_RATE = 30  # deliveries per minute and hook
IP_RATE = 120  # requests per minute from one address (any outcome)
IP_FAIL_RATE = 10  # refused requests per minute from one address
WINDOW = 60.0
SECRET_BYTES = 24  # 192 bits, URL-safe text of 32 characters
SIGNATURE_HEADER = "X-Ttywall-Signature"
SECRET_NAME = "signing_secret"  # the stored secret of a hook that checks signatures (settings store, kind 'webhooks')
HOOK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
ACTIONS = ("page", "dashboard", "screen", "identify", "camera", "message", "problem", "clear", "counter")
SOURCE_ID = "webhooks"  # the built-in source that holds the problems rules raise (#525)
PROBLEM_TTL = 86400.0  # a problem without `for:` ends by itself after a day when no resolved delivery clears it
MAX_KEYS = 200  # keyed messages and problems kept per hub
REVERTS = ("page", "dashboard", "screen")  # what `for:` puts back
SEVERITIES = ("info", "warn", "crit")


class WebhookError(ValueError):
    """A hook document or condition is wrong (the text says where)."""


# ---- the path and condition language ---------------------------------------------------------------------------------

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_OP = re.compile(r"(==|!=|>=|<=|>|<|(?:not\s+in|not\s+exists|in|exists)(?![A-Za-z0-9_]))\s*(.*)$", re.S)
_STAR = object()


def parse_path(text: str) -> tuple[Any, ...]:
    """``a.b[0].c[*]["odd key"]`` -> ``("a", "b", 0, "c", _STAR, "odd key")``. Raises ``WebhookError``."""
    s = text.strip()
    segs: list[Any] = []
    i = 0
    first = True
    while i < len(s):
        if s[i] == "[":
            j = s.find("]", i)
            if j < 0:
                raise WebhookError(f"missing ']' in the path {text!r}")
            inner = s[i + 1:j].strip()
            if inner == "*":
                segs.append(_STAR)
            elif re.fullmatch(r"\d{1,6}", inner):
                segs.append(int(inner))
            elif inner.startswith('"'):
                end = _json_string_end(s, i + 1)
                try:
                    segs.append(json.loads(s[i + 1:end]))
                except ValueError:
                    raise WebhookError(f"bad quoted key in the path {text!r}") from None
                if s[end:end + 1] != "]":
                    raise WebhookError(f"missing ']' in the path {text!r}")
                j = end
            else:
                raise WebhookError(f"[...] holds *, a number or a quoted key in the path {text!r}")
            i = j + 1
        else:
            if not first:
                if s[i] != ".":
                    raise WebhookError(f"unexpected {s[i]!r} in the path {text!r}")
                i += 1
            m = _NAME.match(s, i)
            if not m:
                raise WebhookError(f"a name is letters, digits, '_' and '-' in the path {text!r}")
            segs.append(m.group(0))
            i = m.end()
        first = False
    if not segs:
        raise WebhookError("empty path")
    if len(segs) > MAX_DEPTH:
        raise WebhookError(f"the path is longer than {MAX_DEPTH} steps")
    return tuple(segs)


def _json_string_end(s: str, start: int) -> int:
    """Index just after the closing quote of the JSON string that starts at ``s[start]``."""
    i = start + 1
    while i < len(s):
        if s[i] == "\\":
            i += 2
            continue
        if s[i] == '"':
            return i + 1
        i += 1
    raise WebhookError("unterminated quoted key")


def resolve(body: Any, segs: tuple[Any, ...]) -> list[Any]:
    """Every value the path reaches (several with ``[*]``; none when it is not there; JSON ``null`` counts as a value)."""
    cur = [body]
    for seg in segs:
        nxt: list[Any] = []
        for v in cur:
            if seg is _STAR:
                if isinstance(v, list):
                    nxt.extend(v[:1000])
            elif isinstance(seg, int):
                if isinstance(v, list) and seg < len(v):
                    nxt.append(v[seg])
            elif isinstance(v, dict) and seg in v:
                nxt.append(v[seg])
        cur = nxt
        if not cur:
            return []
    return cur


def _eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b and not isinstance(a, (dict, list))


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _scalar(v: Any) -> bool:
    return v is None or isinstance(v, (bool, int, float, str))


@dataclass(frozen=True)
class Condition:
    text: str
    path: tuple[Any, ...]
    op: str
    value: Any = None

    def test(self, body: Any) -> bool:
        vals = resolve(body, self.path)
        op = self.op
        if op == "exists":
            return bool(vals)
        if op == "not exists":
            return not vals
        if op in ("==", "!="):
            hit = any(_eq(v, self.value) for v in vals)
            return hit if op == "==" else not hit
        if op in ("in", "not in"):
            hit = any(_eq(v, w) for v in vals for w in self.value)
            return hit if op == "in" else not hit
        for v in vals:  # ordering: numbers only; any element that satisfies it
            if _num(v) and ((op == "<" and v < self.value) or (op == "<=" and v <= self.value)
                            or (op == ">" and v > self.value) or (op == ">=" and v >= self.value)):
                return True
        return False


def parse_condition(text: Any) -> Condition:
    """``alarm.triggers[*].key == "person"``; raises ``WebhookError`` saying what is wrong."""
    if not isinstance(text, str) or not text.strip():
        raise WebhookError("a condition is a text such as status == \"firing\"")
    if len(text) > MAX_COND:
        raise WebhookError(f"a condition is at most {MAX_COND} characters")
    s = text.strip()
    # the path ends where an operator starts: scan it with the path grammar, then read the operator
    i = 0
    depth = 0
    while i < len(s):
        c = s[i]
        if c == "[":
            depth += 1
            if s[i + 1:i + 2].lstrip() == '"':
                i = _json_string_end(s, s.index('"', i))
                continue
        elif c == "]":
            depth -= 1
        elif depth == 0 and (c.isspace() or c in "=!<>"):
            break  # `status=="firing"` needs no spaces around a symbol operator
        i += 1
    path = parse_path(s[:i])
    m = _OP.match(s[i:].strip())
    if not m:
        raise WebhookError(f"{text!r}: after the path comes ==, !=, in, not in, exists, not exists, <, <=, > or >=")
    op = re.sub(r"\s+", " ", m.group(1))
    rest = m.group(2).strip()
    value: Any = None
    if op in ("exists", "not exists"):
        if rest:
            raise WebhookError(f"{text!r}: nothing follows {op}")
    else:
        if not rest:
            raise WebhookError(f"{text!r}: a value is missing after {op}")
        try:
            value = json.loads(rest)
        except ValueError:
            raise WebhookError(f"{text!r}: the value must be JSON (strings in double quotes, true, false, null, numbers, "
                               f"[lists])") from None
        if op in ("in", "not in"):
            if not isinstance(value, list) or len(value) > MAX_LIST or not all(_scalar(v) for v in value):
                raise WebhookError(f"{text!r}: {op} takes a list of up to {MAX_LIST} strings, numbers, true, false or null")
        elif op in ("<", "<=", ">", ">="):
            if not _num(value):
                raise WebhookError(f"{text!r}: {op} compares with a number")
        elif not _scalar(value):
            raise WebhookError(f"{text!r}: {op} compares with a string, number, true, false or null")
        if isinstance(value, str) and len(value) > 200:
            raise WebhookError(f"{text!r}: the value is longer than 200 characters")
    return Condition(s, path, op, value)


_PLACEHOLDER = re.compile(r"\{([^{}]{1,80})\}")


def field_text(value: Any) -> str:
    """A scalar of the body as text for a display: printable characters only, at most ``MAX_FIELD``."""
    if isinstance(value, bool):
        s = "true" if value else "false"
    elif isinstance(value, (int, float, str)):
        s = str(value)
    else:
        s = ""
    return "".join(c if c.isprintable() else " " for c in s).strip()[:MAX_FIELD]


def fill(template: str, body: Any) -> str:
    """``"Person at {alarm.name}"``: each ``{path}`` becomes the first value of the path (``?`` when there is none)."""
    def one(m: re.Match[str]) -> str:
        try:
            vals = resolve(body, parse_path(m.group(1)))
        except WebhookError:
            return m.group(0)
        return (field_text(vals[0]) if vals else "") or "?"

    return _PLACEHOLDER.sub(one, template)


# ---- the document ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    name: str
    when: tuple[Condition, ...]
    do: Mapping[str, Any]
    displays: tuple[str, ...] = ()  # empty = every display
    cooldown: float = 0.0
    hold: float = 0.0  # `for:` seconds (0 = no revert)

    def matches(self, body: Any) -> bool:
        return all(c.test(body) for c in self.when)


@dataclass(frozen=True)
class Webhook:
    id: str
    title: str = ""
    enabled: bool = True
    secret_sha256: str = ""
    allow_ips: tuple[str, ...] = ()
    rate: int = DEFAULT_RATE
    rules: tuple[Rule, ...] = ()
    preset: str = ""

    def ip_allowed(self, ip: str) -> bool:
        if not self.allow_ips:
            return True
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(a in ipaddress.ip_network(n, strict=False) for n in self.allow_ips)


def secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def new_secret() -> str:
    import secrets

    return secrets.token_urlsafe(SECRET_BYTES)


def parse_rule(where: str, doc: Mapping[str, Any], parse_duration: Callable[[Any], float]) -> Rule:
    when = doc.get("when")
    conds = [when] if isinstance(when, str) else list(when or ())
    if not conds:
        raise WebhookError(f"{where}.when: at least one condition")
    try:
        parsed = tuple(parse_condition(c) for c in conds)
    except WebhookError as e:
        raise WebhookError(f"{where}.when: {e}") from None
    do = dict(doc.get("do") or {})
    bad = set(do) - set(ACTIONS)
    if bad or not do:
        raise WebhookError(f"{where}.do: one or more of {', '.join(ACTIONS)}" + (f" (not {', '.join(sorted(bad))})" if bad else ""))
    if "screen" in do:
        v = do["screen"]
        do["screen"] = v if isinstance(v, bool) else v == "on" if v in ("on", "off") else None
        if do["screen"] is None:
            raise WebhookError(f"{where}.do.screen: on or off")
    if "message" in do:
        m = do["message"]
        if isinstance(m, str):
            m = {"text": m}
        if not isinstance(m, Mapping) or not isinstance(m.get("text"), str) or not m["text"].strip():
            raise WebhookError(f"{where}.do.message: a text, or {{text, title, severity}}")
        if m.get("severity", "info") not in SEVERITIES:
            raise WebhookError(f"{where}.do.message.severity: one of {', '.join(SEVERITIES)}")
        do["message"] = dict(m)
    if "message" in do and do["message"].get("key") is not None:
        k = do["message"]["key"]
        if not (isinstance(k, str) and k.strip()):
            raise WebhookError(f"{where}.do.message.key: a text such as {{alerts[0].labels.alertname}}")
    if "problem" in do:
        pr = do["problem"]
        if isinstance(pr, str):
            pr = {"title": pr}
        if not isinstance(pr, Mapping) or not isinstance(pr.get("title"), str) or not pr["title"].strip():
            raise WebhookError(f"{where}.do.problem: a title, or {{title, key, severity, detail}}")
        if pr.get("severity", "warn") not in SEVERITIES:
            raise WebhookError(f"{where}.do.problem.severity: one of {', '.join(SEVERITIES)}")
        for k in ("key", "detail"):
            if pr.get(k) is not None and not isinstance(pr[k], str):
                raise WebhookError(f"{where}.do.problem.{k}: text")
        do["problem"] = dict(pr)
    if "clear" in do:
        cl = do["clear"]
        cl = [cl] if isinstance(cl, str) else list(cl) if isinstance(cl, (list, tuple)) else None
        if not cl or len(cl) > 10 or not all(isinstance(k, str) and k.strip() for k in cl):
            raise WebhookError(f"{where}.do.clear: the key (a text, {{path}} placeholders allowed) of the message or "
                               f"problem to end, or a list of up to 10")
        do["clear"] = cl
    if "counter" in do:
        co = do["counter"]
        if not (isinstance(co, Mapping) and set(co) <= {"board", "action", "number"}
                and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_-]{1,40}", str(co.get("board", "")))
                and co.get("action", "call") in ("order", "call", "collect")
                and (co.get("number") is None or (isinstance(co["number"], (str, int)) and str(co["number"]).strip()))):
            raise WebhookError(f"{where}.do.counter: {{board: source/board, action: order, call or collect, number: a "
                               f"number or {{path}}}}")
        do["counter"] = dict(co)
    if "camera" in do and not (isinstance(do["camera"], str) and do["camera"].strip()):
        raise WebhookError(f"{where}.do.camera: the name of a camera")
    for k in ("page", "dashboard"):
        if k in do and not (isinstance(do[k], str) and do[k].strip()):
            raise WebhookError(f"{where}.do.{k}: a name")
    disp = doc.get("displays", "all")
    displays = () if disp in ("all", None) else tuple([disp] if isinstance(disp, str) else disp)
    try:
        cooldown = parse_duration(doc.get("cooldown", 0))
        hold = parse_duration(doc.get("for", 0))
    except Exception as e:  # noqa: BLE001 - ConfigError from parse_duration
        raise WebhookError(f"{where}: {e}") from None
    return Rule(name=str(doc.get("name") or "")[:80], when=parsed, do=do, displays=displays, cooldown=cooldown, hold=hold)


def parse_hook(hid: str, doc: Mapping[str, Any], parse_duration: Callable[[Any], float]) -> Webhook:
    ips = tuple(str(n) for n in doc.get("allow_ips") or ())
    for n in ips:
        try:
            ipaddress.ip_network(n, strict=False)
        except ValueError:
            raise WebhookError(f"webhooks.{hid}.allow_ips: {n!r} is not an address or network such as 192.0.2.0/24") from None
    rules = tuple(parse_rule(f"webhooks.{hid}.rules[{i}]", r, parse_duration) for i, r in enumerate(doc.get("rules") or ()))
    sha = str(doc.get("secret_sha256") or "").lower()
    return Webhook(id=hid, title=str(doc.get("title") or ""), enabled=bool(doc.get("enabled", True)), secret_sha256=sha,
                   allow_ips=ips, rate=int(doc.get("rate", DEFAULT_RATE)), rules=rules, preset=str(doc.get("preset") or ""))


# ---- the hub ---------------------------------------------------------------------------------------------------------


class Refused(Exception):
    """A delivery that is not accepted (status, code and message are safe to send back)."""

    def __init__(self, status: int, code: str, message: str, result: str, hook: str = "-", retry: int | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.result, self.hook, self.retry = status, code, message, result, hook, retry


class _Window:
    """At most ``limit`` events in a sliding ``WINDOW`` seconds."""

    def __init__(self) -> None:
        self.t: deque[float] = deque()

    def hit(self, now: float, limit: int) -> bool:
        while self.t and now - self.t[0] > WINDOW:
            self.t.popleft()
        if len(self.t) >= limit:
            return False
        self.t.append(now)
        return True

    def count(self, now: float) -> int:
        while self.t and now - self.t[0] > WINDOW:
            self.t.popleft()
        return len(self.t)

    def retry_after(self, now: float) -> int:
        return max(1, int(WINDOW - (now - self.t[0])) + 1) if self.t else 1


@dataclass
class _Pending:
    due: float
    prev: Any
    stamp: float
    by: str
    hook: str


@dataclass
class Delivery:
    at: float
    ip: str
    result: str
    rules: list[str] = field(default_factory=list)
    actions: int = 0

    def public(self) -> dict[str, Any]:
        return {"at": self.at, "ip": self.ip, "result": self.result, "rules": self.rules, "actions": self.actions}


class WebhookHub:
    """Everything between the HTTP handler and the controller. ``config`` is a callable returning the current ``Config``;
    ``signing_secret(hook_id)`` returns the stored signing secret or None; ``audit(actor, action, target, ip)`` writes the
    audit row. ``clock`` is the store's clock (tests move it)."""

    def __init__(self, store: Any, controller: Any, config: Callable[[], Any], *,
                 signing_secret: Callable[[str], str | None] = lambda _h: None,
                 audit: Callable[[str, str, str, str | None], None] | None = None,
                 metrics: Any = None, clock: Callable[[], float] | None = None) -> None:
        self.store, self.controller, self.config = store, controller, config
        self.signing_secret, self.audit = signing_secret, audit
        self.clock = clock or getattr(store, "clock", time.time)
        self._counter = (metrics.counter("ttywall_webhook_deliveries_total", "Inbound webhook deliveries by result",
                                         ("hook", "result")) if metrics is not None else None)
        self._ip: dict[str, _Window] = {}
        self._ip_fail: dict[str, _Window] = {}
        self._hook: dict[str, _Window] = {}
        self._last_fire: dict[tuple[str, int], float] = {}
        self._pending: dict[tuple[str, str], _Pending] = {}
        self.deliveries: dict[str, deque[Delivery]] = {}
        # keyed messages and problems (#525): "hook:key" -> {"messages": [ids], "problem": {...}}; ended by `clear` or the ttl
        self._keys: dict[str, dict[str, Any]] = {}
        self.restore()

    # -- surviving a restart (#525) --------------------------------------------------------------------

    def _persist(self) -> None:
        save = getattr(self.store, "save_webhooks", None)
        if save is None:
            return
        try:
            save({"pending": [{"d": d, "prop": pr, "due": p.due, "prev": p.prev, "stamp": p.stamp, "by": p.by, "hook": p.hook}
                              for (d, pr), p in self._pending.items()],
                  "keys": self._keys})
        except Exception:  # noqa: BLE001 - a save failure never loses the delivery
            log.warning("webhooks: cannot save the state")

    def restore(self) -> None:
        """Load the pending ``for:`` returns, keyed messages and problems from the runtime state. A return that fell
        due while ttywall was down happens at once (``_still_ours`` still guards it with the saved provenance)."""
        doc = getattr(self.store, "webhook_state", None)
        if not isinstance(doc, dict):
            return
        for e in doc.get("pending") or ():
            try:
                self._pending[(str(e["d"]), str(e["prop"]))] = _Pending(float(e["due"]), e.get("prev"), float(e["stamp"]),
                                                                       str(e["by"])[:80], str(e["hook"]))
            except (KeyError, TypeError, ValueError):
                continue
        keys = doc.get("keys")
        now = self.clock()
        if isinstance(keys, dict):
            for k, v in list(keys.items())[:MAX_KEYS]:
                if not isinstance(v, dict):
                    continue
                pr = v.get("problem")
                try:
                    if isinstance(pr, dict) and float(pr.get("until", 0) or 0) <= now:
                        v = {kk: vv for kk, vv in v.items() if kk != "problem"}
                except (TypeError, ValueError):
                    v = {kk: vv for kk, vv in v.items() if kk != "problem"}
                live = getattr(getattr(self.store, "messages", None), "_items", {})
                v = {kk: vv for kk, vv in v.items() if kk != "messages"}
                mids = [str(m) for m in (keys[k].get("messages") or ()) if isinstance(keys[k].get("messages"), list)
                        and str(m) in live]
                if mids:
                    v["messages"] = mids
                if v:
                    self._keys[str(k)] = v
        if self._keys:
            self._publish_problems()
        for p in self._pending.values():
            self._schedule(max(0.0, p.due - now))

    def rename_dashboard(self, old: str, new: str) -> None:
        """A pending ``for:`` return to a renamed dashboard (#230)."""
        for (_d, prop), p in self._pending.items():
            if prop == "dashboard" and p.prev == old:
                p.prev = new
        self._persist()

    def _schedule(self, delay: float) -> None:
        try:
            asyncio.get_running_loop().call_later(delay + 0.05, self.tick)
        except RuntimeError:
            pass  # no loop (tests): tick() is called by hand

    def _source_taken(self) -> bool:
        """A configured source with the id ``webhooks`` owns that id: the hub then raises no problems there."""
        try:
            return any(getattr(p, "id", None) == SOURCE_ID for p in (getattr(self.config(), "plugins", None) or ()))
        except Exception:  # noqa: BLE001
            return False

    def _publish_problems(self) -> None:
        """Make the source ``webhooks`` hold exactly the live problems of the keys."""
        if self._source_taken():
            return
        from ttywall.core.severity import Severity
        from ttywall.core.state import Item, Snapshot

        sev = {"info": Severity.INFO, "warn": Severity.WARN, "crit": Severity.CRIT}
        items = []
        for k, v in sorted(self._keys.items()):
            pr = v.get("problem")
            if isinstance(pr, dict):
                items.append(Item(key=k, title=str(pr.get("title", ""))[:MAX_FIELD * 2], severity=sev.get(pr.get("severity"), Severity.WARN),
                                  detail=str(pr.get("detail") or "")[:200], since=pr.get("since"), labels={"hook": k.split(":", 1)[0]}))
        try:
            self.store.register_source(SOURCE_ID, 10.0**9)
            self.store.publish(SOURCE_ID, Snapshot(items=tuple(items)))
        except Exception:  # noqa: BLE001
            log.exception("webhooks: cannot publish the problems")

    def _end_key(self, k: str) -> bool:
        v = self._keys.pop(k, None)
        if not v:
            return False
        self._delete_messages(v.get("messages") or ())
        return True

    def _delete_messages(self, mids: Any) -> None:
        for mid in mids:
            try:
                self.controller.delete_message(mid, by="webhook", audit=False)
            except Exception:  # noqa: BLE001 - it may have ended by itself
                log.warning("webhooks: cannot delete a message")

    # -- the public entry (secret URL) ----------------------------------------------------------------

    def receive(self, hook_id: str, secret: str, raw: bytes, *, ip: str, signature: str | None = None) -> dict[str, Any]:
        """One delivery from the network. Raises ``Refused``; returns ``{"ok": True, "matched": n}``."""
        now = self.clock()
        try:
            return self._receive(hook_id, secret, raw, ip, signature, now)
        except Refused as r:
            self._count(r.hook, r.result)
            raise

    def _receive(self, hook_id: str, secret: str, raw: bytes, ip: str, signature: str | None, now: float) -> dict[str, Any]:
        self._gc(now)
        win = self._ip.setdefault(ip, _Window())
        fw = self._ip_fail.get(ip)
        if (fw is not None and fw.count(now) >= IP_FAIL_RATE) or not win.hit(now, IP_RATE):
            raise Refused(429, "rate_limited", "too many requests from this address", "rate_limited",
                          retry=win.retry_after(now))
        hook = self.config().webhooks.get(hook_id)
        stored = hook.secret_sha256 if hook is not None else "0" * 64
        ok = hmac.compare_digest(secret_hash(secret).encode(), stored.encode())
        if hook is None or not ok or not hook.enabled or not hook.secret_sha256:
            self._ip_fail.setdefault(ip, _Window()).hit(now, 10**9)
            raise Refused(404, "not_found", "no such webhook", "bad_secret")
        if not hook.ip_allowed(ip):
            self._ip_fail.setdefault(ip, _Window()).hit(now, 10**9)
            raise Refused(403, "forbidden", "this address may not call the webhook", "forbidden_ip", hook.id)
        if len(raw) > MAX_BODY:
            raise Refused(413, "too_large", f"the body is over {MAX_BODY // 1024} KiB", "too_large", hook.id)
        key = self.signing_secret(hook.id)
        if key:
            want = "sha256=" + hmac.new(key.encode(), raw, hashlib.sha256).hexdigest()
            got = (signature or "").strip().lower()
            if not got.startswith("sha256="):
                got = "sha256=" + got
            if not signature or not hmac.compare_digest(got.encode(), want.encode()):
                self._ip_fail.setdefault(ip, _Window()).hit(now, 10**9)
                raise Refused(401, "bad_signature", f"missing or wrong {SIGNATURE_HEADER}", "bad_signature", hook.id)
        hw = self._hook.setdefault(hook.id, _Window())
        if not hw.hit(now, max(1, hook.rate)):
            raise Refused(429, "rate_limited", "this webhook is called too often", "rate_limited", hook.id,
                          retry=hw.retry_after(now))
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise Refused(400, "bad_json", "the body is not valid JSON", "bad_body", hook.id) from None
        if not isinstance(body, dict):
            raise Refused(400, "bad_json", "the body must be a JSON object", "bad_body", hook.id)
        out = self.process(hook, body, ip=ip, run=True)
        self._count(hook.id, "ok" if out["matched"] else "no_match")
        return {"ok": True, "matched": len(out["matched"])}

    def _count(self, hook: str, result: str) -> None:
        if self._counter is not None:
            self._counter.inc(hook=hook, result=result)

    def _gc(self, now: float) -> None:
        if len(self._ip) > 2000:
            for d in (self._ip, self._ip_fail):
                for k in [k for k, w in d.items() if not w.t or now - w.t[-1] > WINDOW]:
                    del d[k]

    # -- rules and actions (also used by the "Test" button: ``run=False`` evaluates only) ---------------

    def process(self, hook: Webhook, body: Any, *, ip: str = "-", run: bool = True) -> dict[str, Any]:
        """Evaluate every rule. Returns ``{"matched": [{"rule", "name", "actions": [...], "cooldown": bool}]}``."""
        now = self.clock()
        by = f"webhook {hook.id}"[:80]
        matched: list[dict[str, Any]] = []
        for i, rule in enumerate(hook.rules):
            if not rule.matches(body):
                continue
            label = rule.name or f"rule {i + 1}"
            ent: dict[str, Any] = {"rule": i + 1, "name": label, "actions": [], "cooldown": False}
            last = self._last_fire.get((hook.id, i))
            if run and rule.cooldown and last is not None and now - last < rule.cooldown:
                ent["cooldown"] = True
            elif run:
                self._last_fire[(hook.id, i)] = now
                ent["actions"] = self._act(hook, rule, body, by, now)
                if self.audit is not None:
                    try:
                        self.audit(by, "webhook_fire", f"{label} -> {len(ent['actions'])} action(s)", ip)
                    except Exception:  # noqa: BLE001 - an audit failure never loses the delivery
                        log.warning("webhook %s: audit failed", hook.id)
            else:
                ent["actions"] = [f"would {k}" for k in rule.do]
            matched.append(ent)
        if run:
            d = Delivery(self.clock(), ip, ("ok" if any(not m["cooldown"] for m in matched) else "cooldown") if matched else "no_match",
                         [m["name"] for m in matched], sum(len(m["actions"]) for m in matched))
            self.deliveries.setdefault(hook.id, deque(maxlen=KEEP_DELIVERIES)).append(d)
        return {"matched": matched}

    def recent(self, hook_id: str) -> list[dict[str, Any]]:
        return [d.public() for d in reversed(self.deliveries.get(hook_id, ()))]

    def forget(self, hook_id: str) -> None:
        self.deliveries.pop(hook_id, None)
        self._hook.pop(hook_id, None)
        for k in [k for k in self._last_fire if k[0] == hook_id]:
            del self._last_fire[k]
        for k in [k for k, p in self._pending.items() if p.hook == hook_id]:
            del self._pending[k]
        for k in [k for k in self._keys if k.startswith(hook_id + ":")]:
            self._end_key(k)
        self._publish_problems()
        self._persist()

    def _targets(self, rule: Rule, cfg: Any) -> tuple[list[str], list[str]]:
        known = list(cfg.displays)
        if not rule.displays:
            return known, []
        return [d for d in rule.displays if d in cfg.displays], [d for d in rule.displays if d not in cfg.displays]

    def _act(self, hook: Webhook, rule: Rule, body: Any, by: str, now: float) -> list[str]:
        from ttywall.core.camctl import CameraRefused
        from ttywall.core.messages import MessageRefused

        cfg, c, do = self.config(), self.controller, rule.do
        targets, unknown = self._targets(rule, cfg)
        notes = [f"unknown display {d}" for d in unknown]
        for tmpl in do.get("clear", ()):
            k = f"{hook.id}:{fill(tmpl, body)}"[:120]
            notes.append(f"cleared {k.split(':', 1)[1]}" if self._end_key(k) else f"nothing to clear for {k.split(':', 1)[1]}")
        if "clear" in do:
            self._publish_problems()
            self._persist()
        for d in targets:
            try:
                if "dashboard" in do:
                    if do["dashboard"] not in cfg.dashboards:
                        notes.append(f"unknown dashboard {do['dashboard']}")
                    else:
                        prev = self._capture(d, "dashboard")
                        c.set_dashboard(d, do["dashboard"], by=by)
                        self._arm(d, "dashboard", prev, rule, by, hook.id, now)
                        notes.append(f"dashboard {do['dashboard']} on {d}")
                if "page" in do:
                    if do["page"] not in cfg.pages:
                        notes.append(f"unknown page {do['page']}")
                    else:
                        prev = self._capture(d, "page")
                        c.set_page(d, do["page"], by=by)
                        self._arm(d, "page", prev, rule, by, hook.id, now)
                        notes.append(f"page {do['page']} on {d}")
                if "screen" in do:
                    prev = self._capture(d, "screen")
                    c.set_screen(d, bool(do["screen"]), by=by)
                    self._arm(d, "screen", prev, rule, by, hook.id, now)
                    notes.append(f"screen {'on' if do['screen'] else 'off'} on {d}")
                if do.get("identify"):
                    c.identify(d)
                    notes.append(f"identify {d}")
                if "camera" in do:
                    try:
                        c.set_camera(d, do["camera"], rule.hold or None, by=by)
                        notes.append(f"camera {do['camera']} on {d}")
                    except CameraRefused as e:
                        notes.append(f"camera refused on {d}: {e.code}")
            except Exception:  # noqa: BLE001 - one display never stops the others
                log.exception("webhook %s: cannot command %s", hook.id, d)
                notes.append(f"error on {d}")
        if "message" in do:
            m = do["message"]
            fields: dict[str, Any] = {"severity": m.get("severity", "info")}
            if m.get("title"):
                fields["title"] = fill(str(m["title"]), body)
            if rule.hold:
                fields["ttl"] = rule.hold
            if m.get("flash") is not None:
                fields["flash"] = bool(m["flash"])
            text = fill(m["text"], body)
            mkey = f"{hook.id}:{fill(m['key'], body)}"[:120] if m.get("key") else None
            if mkey is not None and mkey in self._keys and self._keys[mkey].get("messages"):
                self._end_key_message(mkey)  # a repeated firing replaces its message
            for target in ([None] if not rule.displays else targets):
                try:
                    posted = c.post_message(text, by=by, origin="webhook", config=cfg, audit=False,
                                            target="all" if target is None else f"display:{target}", **fields)
                    notes.append("message" + ("" if target is None else f" for {target}"))
                    if mkey is not None and (mkey in self._keys or len(self._keys) < MAX_KEYS):
                        self._keys.setdefault(mkey, {}).setdefault("messages", []).append(posted.id)
                except MessageRefused as e:
                    notes.append(f"message refused: {e.code}")
        if "problem" in do:
            notes.append(self._raise_problem(hook, rule, body, now))
        if "counter" in do:
            notes.append(self._order_counter(do["counter"], body, by))
        if "message" in do or "problem" in do:
            self._persist()
        return notes

    def _order_counter(self, spec: Mapping[str, Any], body: Any, by: str) -> str:
        """An order counter (#818), once per delivery (displays play no part). Only digits get through: the engine
        refuses anything else, and a ``{path}`` that is not in the body is ``?``."""
        from ttywall.core.boards import BoardError

        number = spec.get("number")
        value = None if number is None else fill(str(number), body)
        try:
            out = self.controller.board_command(spec["board"], spec.get("action", "call"), None, value, by=by,
                                                origin="webhook", audit=False)
        except BoardError as e:
            return f"counter refused: {e.code}"
        return f"counter {out['action']} {out.get('value') or '(nothing to do)'}"

    def _end_key_message(self, k: str) -> None:
        v = self._keys.get(k, {})
        self._delete_messages(v.pop("messages", None) or ())
        if not v:
            self._keys.pop(k, None)

    def _raise_problem(self, hook: Webhook, rule: Rule, body: Any, now: float) -> str:
        pr = rule.do["problem"]
        if self._source_taken():
            return f"problem refused: a configured source is named {SOURCE_ID}"
        title = fill(pr["title"], body)
        key = f"{hook.id}:{fill(pr['key'], body) if pr.get('key') else (rule.name or title)}"[:120]
        if key not in self._keys and len(self._keys) >= MAX_KEYS:
            return "problem refused: too many"
        cur = self._keys.get(key, {}).get("problem") or {}
        self._keys.setdefault(key, {})["problem"] = {
            "title": title, "severity": pr.get("severity", "warn"), "detail": fill(pr.get("detail") or "", body),
            "until": now + (rule.hold or PROBLEM_TTL), "since": cur.get("since") or now}
        self._publish_problems()
        self._schedule(rule.hold or PROBLEM_TTL)
        return f"problem {title}"

    # -- `for:` --------------------------------------------------------------------------------------

    def _current(self, d: str, prop: str) -> Any:
        st = self.store.display_state(d)
        if prop == "screen":
            return bool(st.get("screen", True))
        if prop == "page":
            return st.get("page") or getattr(self.controller.viewers, "current_page", lambda _d: None)(d)
        return st.get(prop)

    def _still_ours(self, d: str, prop: str, p: _Pending) -> bool:
        prov = self.store.display_prov(d).get(prop)
        return bool(prov) and prov.get("by") == p.by and float(prov.get("at", -1)) == p.stamp

    def _capture(self, d: str, prop: str) -> Any:
        """What to put back: the value before this hook's first command (a repeated trigger keeps it)."""
        p = self._pending.get((d, prop))
        if p is not None and self._still_ours(d, prop, p):
            return p.prev
        return self._current(d, prop)

    def _arm(self, d: str, prop: str, prev: Any, rule: Rule, by: str, hook: str, now: float) -> None:
        if not rule.hold or prop not in REVERTS:
            self._pending.pop((d, prop), None)
            return
        stamp = float(self.store.display_prov(d).get(prop, {}).get("at", now))
        self._pending[(d, prop)] = _Pending(now + rule.hold, prev, stamp, by, hook)
        self._schedule(rule.hold)

    def tick(self, now: float | None = None) -> list[str]:
        """Put back what ``for:`` has run out for, unless another command came after the hook's. Returns what it did."""
        now = self.clock() if now is None else now
        done: list[str] = []
        ended = [k for k, v in self._keys.items() if isinstance(v.get("problem"), dict) and float(v["problem"].get("until", 0)) <= now]
        for k in ended:
            v = self._keys[k]
            v.pop("problem", None)
            if not v:
                del self._keys[k]
        if ended:
            self._publish_problems()
        due = [k for k, p in self._pending.items() if p.due <= now]
        board = getattr(self.store, "messages", None)
        if board is not None:
            board.prune()
        msgs = getattr(board, "_items", None)
        if msgs is not None:  # a message that ran out by itself leaves no key behind
            for k, v in list(self._keys.items()):
                if v.get("messages") and not any(m in msgs for m in v["messages"]):
                    v.pop("messages")
                    if not v:
                        del self._keys[k]
                        ended.append(k)
        for key in due:
            p = self._pending.pop(key)
            d, prop = key
            if not self._still_ours(d, prop, p):
                continue  # the latest command wins
            by = f"{p.by} ended"
            c = self.controller
            try:
                if prop == "page":
                    if p.prev is None:
                        continue
                    c.set_page(d, p.prev, by=by)
                elif prop == "dashboard":
                    c.set_dashboard(d, p.prev, by=by)
                elif prop == "screen":
                    c.set_screen(d, bool(p.prev), by=by)
                done.append(f"{d}.{prop}")
            except Exception:  # noqa: BLE001
                log.exception("webhook %s: cannot put %s of %s back", p.hook, prop, d)
        if ended or due:
            self._persist()
        return done

    def pending(self) -> list[dict[str, Any]]:
        return [{"display": d, "property": p_, "hook": v.hook, "due": v.due} for (d, p_), v in sorted(self._pending.items())]


# ---- presets (rule skeletons; every path and value here is synthetic) ------------------------------------------------

PRESETS: dict[str, dict[str, Any]] = {
    "alertmanager": {
        "title": "Prometheus Alertmanager",
        "help": "Alertmanager's webhook_configs body (version 4): status, alerts[].labels.alertname. Add the URL as a "
                "webhook receiver with send_resolved: true.",
        "rules": [{"name": "alert firing", "when": ['status == "firing"', 'alerts[*].labels.severity in ["critical", "page"]'],
                   "do": {"message": {"text": "{alerts[0].labels.alertname}: {alerts[0].annotations.summary}", "severity": "crit",
                                      "key": "{alerts[0].labels.alertname}"}},
                   "for": "1h"},
                  {"name": "warning firing", "when": ['status == "firing"', 'alerts[*].labels.severity == "warning"'],
                   "do": {"message": {"text": "{alerts[0].labels.alertname}", "severity": "warn",
                                      "key": "{alerts[0].labels.alertname}"}}, "for": "1h"},
                  {"name": "alert resolved", "when": ['status == "resolved"'], "do": {"clear": "{alerts[0].labels.alertname}"}}],
        "sample": {"version": "4", "status": "firing", "receiver": "ttywall",
                   "alerts": [{"status": "firing", "labels": {"alertname": "NodeDown", "severity": "critical", "instance": "node1"},
                               "annotations": {"summary": "node1 is down"}}]},
    },
    "uptime-kuma": {
        "title": "Uptime Kuma",
        "help": "Uptime Kuma's Webhook notification (Content type: application/json): heartbeat.status is 0 for down and "
                "1 for up.",
        "rules": [{"name": "monitor down", "when": ["heartbeat.status == 0"],
                   "do": {"message": {"text": "{monitor.name} is down", "severity": "crit", "key": "{monitor.name}"}}, "for": "1h"},
                  {"name": "monitor up", "when": ["heartbeat.status == 1"], "do": {"clear": "{monitor.name}"}}],
        "sample": {"msg": "[Example] [Down] connection refused", "monitor": {"name": "Example", "url": "https://example.com"},
                   "heartbeat": {"status": 0, "msg": "connection refused", "time": "2026-01-01 12:00:00"}},
    },
    "librenms": {
        "title": "LibreNMS alert transport",
        "help": "LibreNMS > Alert Transports > API (POST, body as JSON, see docs/webhooks.md). state is 1 for an alert, "
                "3/4 for worse/better, 0 for a recovery, 2 for acknowledged; severity is the rule's (critical, warning). "
                "The key is the host and the rule, the same for the alert and its recovery.",
        "rules": [{"name": "critical alert", "when": ["state in [1, 3, 4]", 'severity == "critical"'],
                   "do": {"message": {"text": "{hostname}: {name}", "severity": "crit", "key": "{hostname}:{rule_id}"}},
                   "for": "1h"},
                  {"name": "warning alert", "when": ["state in [1, 3, 4]", 'severity != "critical"'],
                   "do": {"message": {"text": "{hostname}: {name}", "severity": "warn", "key": "{hostname}:{rule_id}"}},
                   "for": "1h"},
                  {"name": "alert recovered", "when": ["state == 0"], "do": {"clear": "{hostname}:{rule_id}"}}],
        "sample": {"state": 1, "severity": "critical", "hostname": "node1.example.net", "name": "Device down",
                   "title": "Device node1.example.net down", "rule_id": "7", "timestamp": "2026-01-01 12:00:00"},
    },
    "grafana": {
        "title": "Grafana alerting",
        "help": "Grafana's webhook contact point (the Alertmanager-shaped body): status and alerts[].labels.alertname.",
        "rules": [{"name": "alert firing", "when": ['status == "firing"'],
                   "do": {"message": {"text": "{alerts[0].labels.alertname}", "severity": "warn",
                                      "key": "{alerts[0].labels.alertname}"}}, "for": "1h"},
                  {"name": "alert resolved", "when": ['status == "resolved"'], "do": {"clear": "{alerts[0].labels.alertname}"}}],
        "sample": {"status": "firing", "title": "[FIRING:1] HighLoad", "alerts": [{"status": "firing", "labels": {"alertname": "HighLoad"}}]},
    },
    "protect": {
        "title": "UniFi Protect Alarm Manager",
        "help": "Alarm Manager > Webhook (POST, custom URL): the body names the alarm and its triggers. Put the camera "
                "device ids you want in the list and the page that shows that camera in do.page.",
        "rules": [{"name": "person at the front door", "when": ['alarm.triggers[*].key == "person"',
                                                               'alarm.triggers[*].device in ["AABBCCDDEEFF"]'],
                   "do": {"page": "front-door"}, "for": "3m", "cooldown": "20s"}],
        "sample": {"alarm": {"name": "Front door person", "sources": [{"device": "AABBCCDDEEFF", "type": "include"}],
                             "triggers": [{"key": "person", "device": "AABBCCDDEEFF", "eventId": "0123456789abcdef"}]},
                   "timestamp": 1767268800000},
    },
    "frigate": {
        "title": "Frigate",
        "help": "Frigate's notification or MQTT-to-webhook bridge event body: type and after.label / after.camera.",
        "rules": [{"name": "person on a camera", "when": ['type == "new"', 'after.label == "person"', 'after.camera in ["front"]'],
                   "do": {"page": "front-door"}, "for": "3m", "cooldown": "20s"}],
        "sample": {"type": "new", "before": {}, "after": {"label": "person", "camera": "front", "score": 0.9}},
    },
}
