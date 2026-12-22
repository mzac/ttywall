"""The expression language of the core ``template`` widget (issue #200): text with ``{{ expression }}`` placeholders.

A small language, parsed by a hand-written parser and evaluated on the server; it never uses ``eval``, ``exec``,
Jinja or ``getattr``. An expression can only reach what the state store holds (facts, items, the problem list, a
source's status); it has no access to Python objects, to settings, to secrets or to the file system.

Expressions: numbers, strings (``'x'`` or ``"x"``), ``true``/``false``/``none``, ``+ - * / %``, comparisons, ``and``
``or`` ``not``, ``a if cond else b``, function calls (``round(x, 1)``, ``count(problems, sev='crit')``) and filters
(``x | round(1)`` is ``round(x, 1)``; a filter applies to the whole expression before it). References are dotted
paths: ``<source>.<fact>`` or ``<source>.<item key>.<field>`` (a name may contain ``-``: write spaces around a minus
sign, ``a - b``), ``<source>.status|age|worst|items|problems``, ``problems.count|crit|warn|unknown|acked``. Keys with
other characters: ``fact('src', 'key')`` and ``item('src', 'key', 'detail')``.

Blocks: ``{% if cond %}...{% elif cond %}...{% else %}...{% endif %}`` (same expressions, nesting up to 8 deep; a
tag alone on its line leaves no empty line). ``check`` reports unbalanced or misplaced blocks.

A value that is not there (a source, fact or item that does not exist, or no data yet) is *missing*: it shows as
``--`` and calculations with it stay missing (``default(x, 'n/a')``, ``missing(x)``). A value of a stale or failed
source is marked stale (shown dim). A mistake in a placeholder shows inline as ``[error: ...]``; the rest of the
text is unaffected.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable, Iterable, Mapping

from ttywall.config import ConfigError
from ttywall.core.severity import Severity

MAX_EXPR = 300       # characters of one placeholder
MAX_PLACEHOLDERS = 40
MAX_OUTPUT = 4000    # characters of the result
MAX_DEPTH = 24       # nesting of an expression
COLOURS = ("white", "grey", "dim", "green", "amber", "red", "cyan", "blue")


class TemplateError(Exception):
    """A mistake in one placeholder (shown inline, never raised out of ``render``)."""


class _Missing:
    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()


@dataclass(frozen=True)
class Seg:
    """A piece of the result: text, a colour name (None = the box's colour) and bold."""

    text: str
    colour: str | None = None
    bold: bool = False


@dataclass
class Rendered:
    segs: list[Seg] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)  # sources a reference reached

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.segs)


@dataclass(frozen=True)
class Styled:
    value: Any
    colour: str | None = None
    bold: bool = False


@dataclass(frozen=True)
class Row:
    """One entry of a collection (``problems``, ``<source>.items``) as ``count`` filters see it."""

    source: str
    key: str
    sev: str
    acked: bool


@dataclass(frozen=True)
class Coll:
    rows: tuple[Row, ...]


# ---- tokens and parser -----------------------------------------------------------------------------------------

_SEG = r"[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*"
_TOKEN = re.compile(
    r"\s*(?:(?P<num>\d+(?:\.\d+)?)|(?P<name>[A-Za-z_][A-Za-z0-9_]*(?:-[A-Za-z0-9_]+)*)"
    r"|(?P<str>'[^']*'|\"[^\"]*\")|(?P<op>==|!=|<=|>=|[-+*/%<>(),.|=]))")
_SEGMENT = re.compile(r"\s*(" + _SEG + ")")
_KEYWORDS = {"and", "or", "not", "if", "else", "true", "false", "none"}


@dataclass(frozen=True)
class Num:
    v: float | int


@dataclass(frozen=True)
class Str:
    v: str


@dataclass(frozen=True)
class Lit:
    v: Any


@dataclass(frozen=True)
class Ref:
    path: tuple[str, ...]


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple[Any, ...]
    kwargs: tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class Un:
    op: str
    a: Any


@dataclass(frozen=True)
class Bin:
    op: str
    a: Any
    b: Any


@dataclass(frozen=True)
class Cond:
    test: Any
    yes: Any
    no: Any


def _tokenize(src: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    while True:
        if not src[pos:].strip():
            return out
        # after a "." that follows a name, a path segment (may start with a digit) is read
        if out and out[-1] == ("op", ".") and len(out) >= 2 and out[-2][0] in ("name", "seg"):
            m = _SEGMENT.match(src, pos)
            if not m:
                raise TemplateError("a name is expected after '.'")
            out.append(("seg", m.group(1)))
            pos = m.end()
            continue
        m = _TOKEN.match(src, pos)
        if not m:
            raise TemplateError(f"unexpected character {src[pos:].lstrip()[:1]!r}")
        pos = m.end()
        kind = m.lastgroup or ""
        text = m.group(kind)
        if kind == "name" and text in _KEYWORDS:
            kind = "kw"
        out.append((kind, text))


class _Parser:
    def __init__(self, src: str) -> None:
        self.toks = _tokenize(src)
        self.i = 0
        self.depth = 0

    def peek(self, kind: str | None = None, text: str | None = None) -> bool:
        if self.i >= len(self.toks):
            return False
        k, t = self.toks[self.i]
        return (kind is None or k == kind) and (text is None or t == text)

    def take(self) -> tuple[str, str]:
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, text: str) -> None:
        if not self.peek(None, text) or self.toks[self.i][0] not in ("op", "kw"):
            got = self.toks[self.i][1] if self.i < len(self.toks) else "the end"
            raise TemplateError(f"expected {text!r}, found {got!r}")
        self.i += 1

    def parse(self) -> Any:
        if not self.toks:
            raise TemplateError("empty placeholder")
        node = self.pipe()
        if self.i < len(self.toks):
            raise TemplateError(f"unexpected {self.toks[self.i][1]!r}")
        return node

    def nest(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise TemplateError("expression nested too deeply")

    def pipe(self) -> Any:
        node = self.ternary()
        while self.peek("op", "|"):
            self.take()
            if not self.peek("name"):
                raise TemplateError("a filter name is expected after '|'")
            name = self.take()[1]
            args: tuple[Any, ...] = ()
            kwargs: tuple[tuple[str, Any], ...] = ()
            if self.peek("op", "("):
                args, kwargs = self.arguments()
            node = Call(name, (node,) + args, kwargs)
        return node

    def ternary(self) -> Any:
        node = self.or_()
        if self.peek("kw", "if"):
            self.take()
            test = self.or_()
            self.expect("else")
            self.nest()
            other = self.ternary()
            self.depth -= 1
            return Cond(test, node, other)
        return node

    def or_(self) -> Any:
        node = self.and_()
        while self.peek("kw", "or"):
            self.take()
            node = Bin("or", node, self.and_())
        return node

    def and_(self) -> Any:
        node = self.not_()
        while self.peek("kw", "and"):
            self.take()
            node = Bin("and", node, self.not_())
        return node

    def not_(self) -> Any:
        if self.peek("kw", "not"):
            self.take()
            self.nest()
            node = Un("not", self.not_())
            self.depth -= 1
            return node
        return self.cmp()

    def cmp(self) -> Any:
        node = self.add()
        if self.i < len(self.toks) and self.toks[self.i][0] == "op" and self.toks[self.i][1] in (
                "==", "!=", "<", "<=", ">", ">="):
            op = self.take()[1]
            node = Bin(op, node, self.add())
        return node

    def add(self) -> Any:
        node = self.mul()
        while self.peek("op", "+") or self.peek("op", "-"):
            node = Bin(self.take()[1], node, self.mul())
        return node

    def mul(self) -> Any:
        node = self.unary()
        while self.peek("op", "*") or self.peek("op", "/") or self.peek("op", "%"):
            node = Bin(self.take()[1], node, self.unary())
        return node

    def unary(self) -> Any:
        if self.peek("op", "-"):
            self.take()
            self.nest()
            node = Un("-", self.unary())
            self.depth -= 1
            return node
        return self.primary()

    def arguments(self) -> tuple[tuple[Any, ...], tuple[tuple[str, Any], ...]]:
        self.expect("(")
        args: list[Any] = []
        kwargs: list[tuple[str, Any]] = []
        while not self.peek("op", ")"):
            if self.peek("name") and self.i + 1 < len(self.toks) and self.toks[self.i + 1] == ("op", "="):
                name = self.take()[1]
                self.take()
                kwargs.append((name, self.ternary()))
            else:
                if kwargs:
                    raise TemplateError("a positional argument cannot follow a keyword argument")
                args.append(self.ternary())
            if self.peek("op", ","):
                self.take()
            elif not self.peek("op", ")"):
                raise TemplateError("expected ',' or ')'")
        self.take()
        if len(args) + len(kwargs) > 8:
            raise TemplateError("too many arguments")
        return tuple(args), tuple(kwargs)

    def primary(self) -> Any:
        if self.i >= len(self.toks):
            raise TemplateError("the expression ends too early")
        kind, text = self.toks[self.i]
        if kind == "num":
            self.take()
            return Num(float(text) if "." in text else int(text))
        if kind == "str":
            self.take()
            return Str(text[1:-1])
        if kind == "kw" and text in ("true", "false", "none"):
            self.take()
            return Lit({"true": True, "false": False, "none": None}[text])
        if kind == "op" and text == "(":
            self.take()
            self.nest()
            node = self.pipe()
            self.depth -= 1
            self.expect(")")
            return node
        if kind == "name":
            self.take()
            if self.peek("op", "("):
                args, kwargs = self.arguments()
                return Call(text, args, kwargs)
            path = [text]
            while self.peek("op", ".") and self.i + 1 < len(self.toks) and self.toks[self.i + 1][0] in ("seg", "name"):
                self.take()
                path.append(self.take()[1])
            return Ref(tuple(path))
        raise TemplateError(f"unexpected {text!r}")


@lru_cache(maxsize=512)
def parse_expression(src: str) -> Any:
    if len(src) > MAX_EXPR:
        raise TemplateError(f"placeholder longer than {MAX_EXPR} characters")
    return _Parser(src).parse()


# ---- the template text -----------------------------------------------------------------------------------------

MAX_BLOCK_DEPTH = 8  # nesting of {% if %} blocks
_TAG = re.compile(r"(if|elif|else|endif)\b(.*)", re.S)
_BLANK = " \t"


def split_template(text: str) -> list[tuple[bool, str]]:
    """``[(is_expression, text)]``: literal text and the source of each ``{{ ... }}`` (blocks are left out)."""
    return [(k == "expr", t) for k, t in _lex(text) if k in ("text", "expr")]


def _next(text: str, opener: str, closer: str, pos: int) -> tuple[int, int]:
    """``(start, end)`` of the next ``opener ... closer`` at or after ``pos`` (end just past the closer), or
    ``(-1, -1)``. With no closer after the first opener there is none after any later opener either."""
    a = text.find(opener, pos)
    if a < 0:
        return -1, -1
    b = text.find(closer, a + 2)
    return (a, b + 2) if b >= 0 else (-1, -1)


def _lex(text: str) -> list[tuple[str, str]]:
    """``[(kind, text)]`` with kind ``text``, ``expr`` (a ``{{ }}``) or ``tag`` (the inside of a ``{% %}``). A tag alone
    on its line takes the whole line (the line break too) with it, so blocks do not leave empty lines.

    A linear scan with ``str.find`` (a lazy ``\\{\\{(.*?)\\}\\}`` regex is quadratic on text with many openers and no
    closer, and template text comes from users): each opener pairs with the nearest closer after it, the earlier
    opener wins, and an opener with no closer after it is literal text."""
    spans: list[tuple[str, int, int, str]] = []  # (kind, start, end, inside) with start/end widened for a lone tag
    pos = 0
    n = len(text)
    ex = _next(text, "{{", "}}", 0)
    tg = _next(text, "{%", "%}", 0)
    while ex[0] >= 0 or tg[0] >= 0:
        if ex[0] >= 0 and (tg[0] < 0 or ex[0] <= tg[0]):
            a, b = ex
            spans.append(("expr", a, b, text[a + 2:b - 2].strip()))
        else:
            a, b = tg
            inside = text[a + 2:b - 2].strip()
            ls = a  # widen to a whole line when only blanks are around the tag on its line
            while ls > pos and text[ls - 1] in _BLANK:
                ls -= 1
            le = b
            while le < n and text[le] in _BLANK:
                le += 1
            if (ls == 0 or text[ls - 1] == "\n") and (le == n or text[le] == "\n"):
                a, b = ls, min(n, le + 1)
            spans.append(("tag", a, b, inside))
        pos = b
        if ex[0] >= 0 and ex[0] < pos:
            ex = _next(text, "{{", "}}", pos)
        if tg[0] >= 0 and tg[0] < pos:
            tg = _next(text, "{%", "%}", pos)
    out: list[tuple[str, str]] = []
    pos = 0
    for kind, a, b, inside in spans:
        if a > pos:
            out.append(("text", text[pos:a]))
        out.append((kind, inside))
        pos = b
    if pos < n:
        out.append(("text", text[pos:]))
    return out


@dataclass
class _If:
    branches: list[tuple[str | None, list[Any]]]  # (condition source or None for else, body)


def _tree(text: str) -> tuple[list[Any], list[str]]:
    """The template as a tree: nodes are ``("text", s)``, ``("expr", src)`` or an ``_If``. Also the block errors
    (unbalanced or misplaced ``{% %}``); the tree is best effort when there are some."""
    errs: list[str] = []
    root: list[Any] = []
    stack: list[_If] = []  # open blocks
    cur = root
    for kind, t in _lex(text):
        if kind != "tag":
            cur.append((kind, t))
            continue
        m = _TAG.fullmatch(t)
        if not m:
            errs.append(f"{{% {t[:40]} %}}: unknown block (use if, elif, else, endif)")
            continue
        word, rest = m.group(1), m.group(2).strip()
        if word in ("if", "elif"):
            if not rest:
                errs.append(f"{{% {word} %}} needs a condition")
        elif rest:
            errs.append(f"{{% {word} %}} takes no condition")
        if word == "if":
            if len(stack) >= MAX_BLOCK_DEPTH:
                errs.append(f"{{% if %}} blocks nested deeper than {MAX_BLOCK_DEPTH}")
                continue
            node = _If([(rest, [])])
            cur.append(node)
            stack.append(node)
            cur = node.branches[0][1]
            continue
        if not stack:
            errs.append(f"{{% {word} %}} without a {{% if %}}")
            continue
        node = stack[-1]
        if word in ("elif", "else"):
            if node.branches[-1][0] is None:
                errs.append(f"{{% {word} %}} after {{% else %}}")
            body: list[Any] = []
            node.branches.append((rest if word == "elif" else None, body))
            cur = body
        else:  # endif
            stack.pop()
            cur = stack[-1].branches[-1][1] if stack else root
    if stack:
        errs.append(f"{{% if %}} without {{% endif %}} ({len(stack)} open)")
    return root, errs[:10]


def _exprs(nodes: list[Any]) -> Iterable[tuple[str, str]]:
    """``(label, source)`` of every expression in the tree, conditions included."""
    for n in nodes:
        if isinstance(n, _If):
            for i, (cond, body) in enumerate(n.branches):
                if cond:
                    yield ("elif" if i else "if", cond)
                yield from _exprs(body)
        elif n[0] == "expr":
            yield ("expr", n[1])


def _walk(node: Any) -> Iterable[Any]:
    yield node
    if isinstance(node, Call):
        for a in node.args:
            yield from _walk(a)
        for _, a in node.kwargs:
            yield from _walk(a)
    elif isinstance(node, Un):
        yield from _walk(node.a)
    elif isinstance(node, Bin):
        yield from _walk(node.a)
        yield from _walk(node.b)
    elif isinstance(node, Cond):
        for n in (node.test, node.yes, node.no):
            yield from _walk(n)


def check(text: str) -> list[str]:
    """The syntax errors of a template (``[]`` when every placeholder and block parses), for a save-time or preview
    check."""
    errs: list[str] = []
    tree, block_errs = _tree(text)
    parts = list(_exprs(tree))
    if len(parts) > MAX_PLACEHOLDERS:
        errs.append(f"more than {MAX_PLACEHOLDERS} placeholders")
    if text.count("{{") != text.count("}}"):
        errs.append("a '{{' has no matching '}}'")
    if text.count("{%") != text.count("%}"):
        errs.append("a '{%' has no matching '%}'")
    errs.extend(block_errs)
    for label, src in parts[:MAX_PLACEHOLDERS]:
        try:
            parse_expression(src)
        except TemplateError as e:
            errs.append(f"{{% {label} {src[:40]} %}}: {e}" if label != "expr" else f"{{{{ {src[:40]} }}}}: {e}")
    return errs


def referenced_sources(text: str) -> set[str]:
    """Names a template reads as sources (first part of a path, or the first argument of ``fact``/``item``); not
    checked against the configured sources (the caller does)."""
    out: set[str] = set()
    for _, src in list(_exprs(_tree(text)[0]))[:MAX_PLACEHOLDERS * 2]:
        try:
            tree = parse_expression(src)
        except TemplateError:
            continue
        for n in _walk(tree):
            if isinstance(n, Ref) and n.path[0] != "problems":
                out.add(n.path[0])
            elif isinstance(n, Call) and n.name in ("fact", "item") and n.args and isinstance(n.args[0], Str):
                out.add(n.args[0].v)
    return out


def _rename_in(src: str, old: str, new: str) -> str:
    """One expression with the source ``old`` renamed: path heads, ``fact``/``item`` first arguments and ``source=``."""
    toks: list[tuple[str, str, int, int]] = []  # (kind, text, start, end)
    pos = 0
    while src[pos:].strip():
        seg = len(toks) >= 2 and toks[-1][:2] == ("op", ".") and toks[-2][0] in ("name", "seg")
        m = (_SEGMENT if seg else _TOKEN).match(src, pos)
        if not m:
            return src  # not an expression (it shows as an error anyway): left alone
        kind = "seg" if seg else m.lastgroup or ""
        g = 1 if seg else kind
        toks.append((kind, m.group(g), m.start(g), m.end(g)))
        pos = m.end()
    edits: list[tuple[int, int, str]] = []
    for i, (kind, text, a, b) in enumerate(toks):
        prev = toks[i - 1][1] if i else ""
        before = toks[i - 2][1] if i > 1 else ""
        nxt = toks[i + 1][1] if i + 1 < len(toks) else ""
        if kind == "name" and text == old and prev != "|" and nxt not in ("(", "="):
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:-[A-Za-z0-9_]+)*", new) or new in _KEYWORDS | {"problems"}:
                raise ConfigError(f"a template box writes {old!r} as a path, which {new!r} cannot be written as: "
                                  "pick a name that starts with a letter")
            edits.append((a, b, new))
        elif kind == "str" and text[1:-1] == old and ((prev == "(" and before in ("fact", "item"))
                                                      or (prev == "=" and before == "source")):
            edits.append((a, b, text[0] + new + text[0]))
    for a, b, text in reversed(edits):
        src = src[:a] + text + src[b:]
    return src


def rename_source(text: str, old: str, new: str) -> str:
    """The template with every reference to source ``old`` pointing at ``new`` (literal text is not touched)."""
    out: list[str] = []
    pos = 0
    while True:
        spans = [s for s in (_next(text, "{{", "}}", pos), _next(text, "{%", "%}", pos)) if s[0] >= 0]
        if not spans:
            return "".join(out) + text[pos:]
        a, b = min(spans)
        inner = text[a + 2:b - 2]
        tag = re.match(r"\s*(?:if|elif|else|endif)\b", inner) if text[a + 1] == "%" else None
        head = tag.group(0) if tag else ""
        out.append(text[pos:a + 2] + head + _rename_in(inner[len(head):], old, new) + text[b - 2:b])
        pos = b


# ---- values ----------------------------------------------------------------------------------------------------

_NUM = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


def _plain(v: Any) -> Any:
    return v.value if isinstance(v, Styled) else v


def _num(v: Any, what: str = "a number") -> float | int:
    v = _plain(v)
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            raise TemplateError("the value is not a finite number")
        return v
    if isinstance(v, str) and _NUM.fullmatch(v.strip()):
        f = float(v.strip().replace(",", "."))
        return int(f) if f.is_integer() and "." not in v and "," not in v else f
    raise TemplateError(f"{what} is expected, found {_kind(v)}")


def _kind(v: Any) -> str:
    if v is None:
        return "none"
    if isinstance(v, str):
        return "text"
    if isinstance(v, Coll):
        return "a list"
    return type(v).__name__


def fmt(v: Any) -> str:
    """How a value shows in the text."""
    v = _plain(v)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            return "--"
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return f"{v:.2f}".rstrip("0").rstrip(".")
    if isinstance(v, Coll):
        return str(len(v.rows))
    return str(v)


def _fixed(v: Any, digits: Any = 1) -> str:
    n = _num(v)
    d = int(_num(digits))
    if not 0 <= d <= 6:
        raise TemplateError("digits: 0 to 6")
    return f"{n:.{d}f}"


def _duration(v: Any) -> str:
    s = int(abs(_num(v)))
    sign = "-" if _num(v) < 0 else ""
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m, sec = divmod(rem, 60)
    if d:
        out = f"{d}d {h}h"
    elif h:
        out = f"{h}h {m:02d}m"
    elif m:
        out = f"{m}m {sec:02d}s"
    else:
        out = f"{sec}s"
    return sign + out


def _bytes(v: Any, digits: Any = 1) -> str:
    n = float(_num(v))
    d = int(_num(digits))
    if not 0 <= d <= 3:
        raise TemplateError("digits: 0 to 3")
    sign, n = ("-" if n < 0 else ""), abs(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if n < 1024 or unit == "PiB":
            return sign + (f"{int(n)} B" if unit == "B" else f"{n:.{d}f} {unit}")
        n /= 1024
    return ""  # unreachable


def _round(v: Any, digits: Any = 0) -> Any:
    d = int(_num(digits))
    if not 0 <= d <= 6:
        raise TemplateError("digits: 0 to 6")
    n = _num(v)
    r = round(float(n), d)
    return int(r) if d == 0 else r


def _text_fn(fn: Callable[[str], str]) -> Callable[..., Any]:
    return lambda v: fn(fmt(v))


def _minmax(fn: Callable[..., Any]) -> Callable[..., Any]:
    def run(*a: Any) -> Any:
        if not a:
            raise TemplateError("at least one value is expected")
        return fn(_num(x) for x in a)
    return run


def _len(v: Any) -> int:
    v = _plain(v)
    return len(v.rows) if isinstance(v, Coll) else len(fmt(v))


def _count(coll: Any, sev: Any = None, source: Any = None, acked: Any = None) -> int:
    coll = _plain(coll)
    if not isinstance(coll, Coll):
        raise TemplateError("count: the first argument must be problems or <source>.items")
    rows = coll.rows
    if sev is not None:
        want = {x.strip().lower() for x in str(_plain(sev)).split(",")}
        bad = want - {s.label for s in Severity}
        if bad:
            raise TemplateError(f"count: unknown severity {sorted(bad)[0]!r} (ok, info, warn, unknown, crit)")
        rows = tuple(r for r in rows if r.sev in want)
    if source is not None:
        rows = tuple(r for r in rows if r.source == str(_plain(source)))
    if acked is not None:
        rows = tuple(r for r in rows if r.acked == bool(_plain(acked)))
    return len(rows)


def _worst(coll: Any) -> str:
    coll = _plain(coll)
    if not isinstance(coll, Coll):
        raise TemplateError("worst: a list is expected (problems or <source>.items)")
    return max((Severity.parse(r.sev) for r in coll.rows), default=Severity.OK).label


def _colour(v: Any, name: Any = "white") -> Styled:
    c = str(_plain(name)).lower()
    if c not in COLOURS:
        raise TemplateError(f"colour: one of {', '.join(COLOURS)}")
    return Styled(_plain(v), c, v.bold if isinstance(v, Styled) else False)


def _bold(v: Any) -> Styled:
    return Styled(_plain(v), v.colour if isinstance(v, Styled) else None, True)


def _default(v: Any, d: Any = "") -> Any:
    return d if _plain(v) is MISSING or _plain(v) is None else v


# name -> (callable, takes_context, lenient about missing arguments)
_FUNCS: dict[str, tuple[Callable[..., Any], bool, bool]] = {
    "round": (_round, False, False), "num": (_fixed, False, False),
    "int": (lambda v: int(_num(v)), False, False), "abs": (lambda v: abs(_num(v)), False, False),
    "min": (_minmax(min), False, False), "max": (_minmax(max), False, False),
    "upper": (_text_fn(str.upper), False, False), "lower": (_text_fn(str.lower), False, False),
    "title": (_text_fn(str.title), False, False), "trim": (_text_fn(str.strip), False, False),
    "str": (fmt, False, False), "len": (_len, False, False),
    "duration": (_duration, False, False), "bytes": (_bytes, False, False),
    "pct": (lambda v, d=0: _fixed(v, d) + "%", False, False),
    "default": (_default, False, True), "missing": (lambda v: _plain(v) is MISSING, False, True),
    "count": (_count, False, False), "worst": (_worst, False, False),
    "colour": (_colour, False, True), "color": (_colour, False, True), "bold": (_bold, False, True),
    "fact": (None, True, False), "item": (None, True, False),  # type: ignore[dict-item]
}
FUNCTIONS = tuple(sorted(_FUNCS))
_ITEM_FIELDS = ("value", "severity", "title", "detail", "key", "since")


# ---- evaluation ------------------------------------------------------------------------------------------------


class _Eval:
    def __init__(self, store: Any, now: float) -> None:
        self.store = store
        self.now = now
        self.stale = False
        self.sources: set[str] = set()

    # -- lookups, all read-only on the store
    def _source(self, sid: str) -> Any:
        if sid not in self.store.source_ids():
            return None
        self.sources.add(sid)
        view = self.store.view(sid)
        if getattr(view.status.state, "value", "fresh") != "fresh":
            self.stale = True
        return view

    @staticmethod
    def _scalar(v: Any) -> Any:
        if v is None or isinstance(v, (bool, int, float, str)):
            return v
        raise TemplateError("the value is a list or a table, not a single value")

    def _problem_rows(self) -> Coll:
        return Coll(tuple(Row(p.source_id, p.item_key, p.severity.label, p.acked) for p in self.store.problems()))

    def _items(self, view: Any, only_problems: bool = False) -> Coll:
        acked = {(p.source_id, p.item_key) for p in self.store.problems() if p.acked}
        items = view.problems if only_problems else view.items
        return Coll(tuple(Row(view.source_id, i.key, i.severity.label, (view.source_id, i.key) in acked)
                          for i in items))

    def _item_field(self, it: Any, name: str) -> Any:
        if name == "severity":
            return it.severity.label
        if name == "title":
            return it.title
        if name == "detail":
            return it.detail
        if name == "key":
            return it.key
        if name == "since":
            return it.since if it.since is not None else MISSING
        if name == "value":
            m = _NUM.search(it.detail or "")
            if m:
                return _num(m.group(0))
            lv = it.labels.get("value", "")
            return _num(lv) if _NUM.fullmatch(str(lv).strip()) else (lv or it.detail or MISSING)
        if name in it.labels:
            return it.labels[name]
        return MISSING

    def _from_source(self, view: Any, rest: tuple[str, ...]) -> Any:
        if not rest:
            return view.status.state.value
        for sep in (".", "/"):  # facts first: an exact key
            k = sep.join(rest)
            if k in view.facts:
                return self._scalar(view.facts[k])
        if len(rest) == 1:
            n = rest[0]
            if n == "status":
                return view.status.state.value
            if n == "age":
                return MISSING if view.age is None else view.age
            if n == "worst":
                return view.worst.label
            if n == "items":
                return self._items(view)
            if n == "problems":
                return self._items(view, True)
        for i in range(len(rest), 0, -1):  # an item key, then a field of it
            tail = rest[i:]
            for sep in (".", "/"):
                it = view.item(sep.join(rest[:i]))
                if it is None:
                    continue
                if not tail:
                    return self._item_field(it, "value")
                if len(tail) == 1:
                    return self._item_field(it, tail[0])
                if tail[0] == "labels" and len(tail) == 2:
                    return it.labels.get(tail[1], MISSING)
        return MISSING

    def lookup(self, path: tuple[str, ...]) -> Any:
        head, rest = path[0], path[1:]
        if head == "problems":
            coll = self._problem_rows()
            if not rest:
                return coll
            n = rest[0]
            if len(rest) == 1 and n in ("count", "total"):
                return len(coll.rows)
            if len(rest) == 1 and n in ("crit", "warn", "unknown"):
                return _count(coll, sev=n)
            if len(rest) == 1 and n == "acked":
                return _count(coll, acked=True)
            raise TemplateError(f"problems.{n}: use count, crit, warn, unknown or acked")
        view = self._source(head)
        if view is None:
            raise TemplateError(f"{head!r} is not a source (and not 'problems')")
        return self._from_source(view, rest)

    # -- evaluation
    def run(self, node: Any) -> Any:
        if isinstance(node, Num):
            return node.v
        if isinstance(node, Str):
            return node.v
        if isinstance(node, Lit):
            return node.v
        if isinstance(node, Ref):
            return self.lookup(node.path)
        if isinstance(node, Cond):
            return self.run(node.yes) if self.truth(self.run(node.test)) else self.run(node.no)
        if isinstance(node, Un):
            v = self.run(node.a)
            if node.op == "not":
                return not self.truth(v)
            return MISSING if _plain(v) is MISSING else -_num(v)
        if isinstance(node, Bin):
            return self.binary(node)
        if isinstance(node, Call):
            return self.call(node)
        raise TemplateError("unsupported expression")  # pragma: no cover

    @staticmethod
    def truth(v: Any) -> bool:
        v = _plain(v)
        if isinstance(v, Coll):
            return bool(v.rows)
        return bool(v)

    def binary(self, node: Bin) -> Any:
        op = node.op
        if op in ("and", "or"):
            a = self.run(node.a)
            if op == "and":
                return self.run(node.b) if self.truth(a) else a
            return a if self.truth(a) else self.run(node.b)
        a, b = _plain(self.run(node.a)), _plain(self.run(node.b))
        if a is MISSING or b is MISSING:
            return MISSING
        if op in ("==", "!="):
            eq = self._equal(a, b)
            return eq if op == "==" else not eq
        if op in ("<", "<=", ">", ">="):
            if isinstance(a, str) and isinstance(b, str) and not (_NUM.fullmatch(a.strip()) and _NUM.fullmatch(b.strip())):
                x, y = a, b
            else:
                x, y = _num(a), _num(b)
            return {"<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y}[op]  # type: ignore[operator]
        if op == "+" and any(isinstance(v, str) and not _NUM.fullmatch(v.strip()) for v in (a, b)):
            return fmt(a) + fmt(b)
        x, y = _num(a), _num(b)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if y == 0:
            raise TemplateError("division by zero")
        return x / y if op == "/" else x % y

    @staticmethod
    def _equal(a: Any, b: Any) -> bool:
        try:
            if not (isinstance(a, str) and isinstance(b, str)):
                return _num(a) == _num(b)
        except TemplateError:
            pass
        return fmt(a) == fmt(b)

    def call(self, node: Call) -> Any:
        spec = _FUNCS.get(node.name)
        if spec is None:
            raise TemplateError(f"unknown function {node.name!r}")
        fn, ctx, lenient = spec
        args = [self.run(a) for a in node.args]
        kwargs = {k: self.run(v) for k, v in node.kwargs}
        if ctx:
            return self.fact_or_item(node.name, args, kwargs)
        if not lenient and any(_plain(v) is MISSING for v in (*args, *kwargs.values())):
            return MISSING
        try:
            return fn(*args, **kwargs)
        except TypeError:
            raise TemplateError(f"{node.name}: wrong arguments") from None

    def fact_or_item(self, name: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
        if kwargs or len(args) < 2 or len(args) > (2 if name == "fact" else 3):
            raise TemplateError(f"{name}('source', 'key'" + (", 'field')" if name == "item" else ")"))
        sid, key = (str(_plain(a)) for a in args[:2])
        view = self._source(sid)
        if view is None:
            raise TemplateError(f"{sid!r} is not a source")
        if name == "fact":
            return self._scalar(view.facts[key]) if key in view.facts else MISSING
        it = view.item(key)
        if it is None:
            return MISSING
        field_name = str(_plain(args[2])) if len(args) > 2 else "value"
        return self._item_field(it, field_name)


class _Budget:
    def __init__(self) -> None:
        self.n_expr = 0
        self.total = 0
        self.stop = False


def render(text: str, store: Any, now: float = 0.0) -> Rendered:
    """Fill the placeholders of ``text`` from ``store``. Never raises: a mistake becomes an ``[error: ...]`` piece
    (red) and a missing value ``--`` (amber, bold); a value of a stale or failed source is dim. ``{% if %}`` blocks
    show the first branch whose condition is true (a condition with a mistake counts as false and is reported)."""
    out = Rendered()
    tree, block_errs = _tree(text)
    if block_errs:  # unbalanced blocks: show the mistake and keep the best-effort text
        out.errors.extend(block_errs)
    _render_nodes(tree, store, now, out, _Budget())
    return out


def _render_nodes(nodes: list[Any], store: Any, now: float, out: Rendered, bud: _Budget) -> None:
    for node in nodes:
        if bud.stop:
            return
        if isinstance(node, _If):
            for cond, body in node.branches:
                if cond is None:
                    chosen = True
                else:
                    chosen = _condition(cond, store, now, out, bud)
                if chosen:
                    _render_nodes(body, store, now, out, bud)
                    break
            continue
        kind, piece = node
        if kind == "text":
            out.segs.append(Seg(piece))
            bud.total += len(piece)
            continue
        bud.n_expr += 1
        if bud.n_expr > MAX_PLACEHOLDERS:
            if bud.n_expr == MAX_PLACEHOLDERS + 1:
                out.errors.append(f"more than {MAX_PLACEHOLDERS} placeholders")
                out.segs.append(Seg("[error: too many placeholders]", "red"))
            continue
        ev = _Eval(store, now)
        label = f"{{{{ {piece[:40]} }}}}"
        try:
            val = ev.run(parse_expression(piece))
            plain = _plain(val)
            if plain is MISSING:
                seg = Seg("--", "amber", True)
            else:
                st = val if isinstance(val, Styled) else None
                seg = Seg(fmt(val)[:MAX_OUTPUT], (st.colour if st else None) or ("dim" if ev.stale else None),
                          bool(st and st.bold))
        except TemplateError as e:
            out.errors.append(f"{label}: {e}")
            seg = Seg(f"[error: {str(e)[:60]}]", "red")
        except (ArithmeticError, ValueError):  # a number too large for a float or for text (values come from sources)
            out.errors.append(f"{label}: number out of range")
            seg = Seg("[error: number out of range]", "red")
        except RecursionError:  # pragma: no cover - the parser limits the depth
            out.errors.append(f"{label}: too complex")
            seg = Seg("[error: too complex]", "red")
        out.sources |= ev.sources
        out.segs.append(seg)
        bud.total += len(seg.text)
        if bud.total > MAX_OUTPUT:
            out.errors.append(f"the result is longer than {MAX_OUTPUT} characters and was cut")
            bud.stop = True
            return


def _condition(src: str, store: Any, now: float, out: Rendered, bud: _Budget) -> bool:
    """Evaluate the condition of an ``if``/``elif``; a mistake is reported and counts as false (a missing value too)."""
    bud.n_expr += 1
    if bud.n_expr > MAX_PLACEHOLDERS:
        if bud.n_expr == MAX_PLACEHOLDERS + 1:
            out.errors.append(f"more than {MAX_PLACEHOLDERS} placeholders")
        return False
    ev = _Eval(store, now)
    try:
        val = ev.run(parse_expression(src))
        res = _Eval.truth(val)
    except TemplateError as e:
        out.errors.append(f"{{% if {src[:40]} %}}: {e}")
        res = False
    except (ArithmeticError, ValueError):
        out.errors.append(f"{{% if {src[:40]} %}}: number out of range")
        res = False
    except RecursionError:  # pragma: no cover
        out.errors.append(f"{{% if {src[:40]} %}}: too complex")
        res = False
    out.sources |= ev.sources
    return res
