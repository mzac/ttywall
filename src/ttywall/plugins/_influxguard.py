"""Read-only check for InfluxDB queries (#319): the configuration writes them, ttywall still refuses anything that can
write or delete. InfluxQL and SQL: one statement starting with SELECT or SHOW and no writing keyword. Flux: only the
pure packages may be imported and ``to``/``wideTo``/``delete`` may not be named. The query is split into tokens first,
so words inside strings, comments and regular expressions do not count; anything the splitter cannot read is refused.
Where in doubt it refuses: quote a column that is named like a keyword (``"set"``)."""

from __future__ import annotations

import re

SQL_WRITES = frozenset({"into", "insert", "update", "delete", "drop", "create", "alter", "grant", "revoke", "copy",
                        "truncate", "kill", "set", "merge", "upsert"})
FLUX_WRITES = frozenset({"to", "wideTo", "delete"})
FLUX_IMPORTS = frozenset({"array", "date", "dict", "interpolate", "join", "math", "regexp", "strings", "timezone",
                          "types"})

_WORD = re.compile(r"[^\W\d]\w*")
_REGEX = re.compile(r"/(?:\\.|[^/\\\n])+/")
_PUNCT = ("=~", "!~", "|>", "=>")
# What a "/" means depends on what stands before it. A wrong guess could hide a writing word behind a quote, so
# anything that is not certainly a regular expression or certainly a division is refused.
_REGEX_AFTER = {"influxql": {"", "=~", "!~", "(", ",", "from", "select", "by"},
                "flux": {"", "=~", "!~", "(", ",", ":", "=", "=>", "[", "{", "+", "-", "*", "%", "<", ">",
                         "return", "and", "or", "not", "if", "then", "else", "exists"}}
_NEVER_BEFORE_SLASH = {"influxql": {"distinct", "into", "where", "and", "or"},
                       "flux": {"import", "package", "option", "builtin", "testcase", "with", "in", "empty",
                                "startswith"},
                       "sql": set()}
# letters directly after a digit: "5m" is one token, but "1dto" is read as "1d" and "to" by the database
_UNIT = r"(?:ns|us|\u00b5s|\u03bcs|ms|mo|s|m|h|d|w|y|u|\u00b5)"
_AFTER_DIGIT = {"influxql": re.compile(rf"{_UNIT}(?:\d+{_UNIT})*"),
                "flux": re.compile(rf"{_UNIT}(?:\d+{_UNIT})*|T\d+|Z"), "sql": re.compile(r"[eE]\d*")}


class Refused(ValueError):
    pass


def _maybe_regex(q: str, i: int) -> bool:
    """Would reading the "/" at ``i`` as the start of a regular expression change what is seen after it? At the top
    level of a Flux script it can be one (``import "math" /x/`` are two statements)."""
    end = q.find("/", i + 1)
    return end >= 0 and ('"' in q[i:end] or "\\" in q[i:end] or q[end + 1:end + 2] == "/")


def tokens(q: str, lang: str) -> list[tuple[str, str]]:
    """``(kind, text)`` with kind ``word``, ``string`` or ``punct``; comments and regular expressions are dropped."""
    out: list[tuple[str, str]] = []
    i, n = 0, len(q)
    line_comment = "//" if lang == "flux" else "--"
    quotes = '"' if lang == "flux" else "'\""
    prev = ""
    depth = 0  # open "(": inside them a new statement cannot begin
    while i < n:
        c = q[i]
        if c.isspace():
            i += 1
            continue
        if q.startswith(line_comment, i):
            end = q.find("\n", i)
            end = n if end < 0 else end
            if "\r" in q[i:end].rstrip("\r"):
                raise Refused("a line break inside a comment")
            i = end + 1
            continue
        if lang != "flux" and q.startswith("/*", i):
            end = q.find("*/", i + 2)
            if end < 0 or "/*" in q[i + 2:end]:
                raise Refused("unterminated or nested comment")
            i = end + 2
            continue
        if c in quotes:
            j = i + 1
            while j < n and q[j] != c:
                j += 2 if q[j] == "\\" and lang != "sql" else 1
            if j >= n:
                raise Refused("unterminated string")
            text = q[i + 1:j]
            if lang == "flux" and "${" in text:
                raise Refused("string interpolation is not allowed")
            out.append(("string", text))
            prev, i = "string", j + 1
            continue
        if c == "/" and lang != "sql":
            if prev in _REGEX_AFTER[lang]:
                m = _REGEX.match(q, i)
                if not m or "\\\\" in m.group():  # the databases disagree about where /\\\\/ ends
                    raise Refused("unreadable regular expression")
                prev, i = "regex", m.end()
                continue
            operand = prev in ("string", "word", "digit", ")", "]")
            if not operand or (lang == "flux" and depth <= 0 and _maybe_regex(q, i)):
                raise Refused("unclear if / divides or starts a regular expression, put the division in parentheses")
        if c == "`" or (lang == "sql" and c == "$"):
            raise Refused(f"{c} is not allowed")
        m = _WORD.match(q, i)
        if m:
            word = m.group()
            if lang == "sql" and q[m.end():m.end() + 1] in ("'", '"'):
                raise Refused("strings with a prefix (E'...') are not allowed")
            if i and q[i - 1].isdigit() and not _AFTER_DIGIT[lang].fullmatch(word):
                raise Refused("a word directly after a number")
            out.append(("word", word))
            key = word if lang == "flux" else word.lower()
            special = key in _REGEX_AFTER.get(lang, ()) or key in _NEVER_BEFORE_SLASH[lang]
            prev, i = key if special else "word", m.end()
            continue
        p = next((p for p in _PUNCT if q.startswith(p, i)), c)
        out.append(("punct", p))
        depth += (p == "(") - (p == ")")
        prev, i = "digit" if c.isdigit() else p, i + len(p)
    return out


def check(query: str, lang: str) -> None:
    """Raise :class:`Refused` unless ``query`` (``influxql``, ``sql`` or ``flux``) can only read."""
    toks = tokens(query, lang)
    if not toks:
        raise Refused("the query is empty")
    if lang == "flux":
        for k, (kind, text) in enumerate(toks):
            if kind != "word":
                continue
            if text in FLUX_WRITES:
                raise Refused(f"{text} writes or deletes")
            if text == "import":
                rest = toks[k + 1:k + 3]
                if rest and rest[0][0] == "word":   # import alias "path"
                    rest = rest[1:]
                if not rest or rest[0][0] != "string" or rest[0][1] not in FLUX_IMPORTS:
                    raise Refused(f"only these packages may be imported: {', '.join(sorted(FLUX_IMPORTS))}")
        return
    if toks[0][0] != "word" or toks[0][1].lower() not in ("select", "show"):
        raise Refused("only SELECT and SHOW statements are allowed")
    for k, (kind, text) in enumerate(toks):
        if kind == "punct" and text == ";" and any(t != ("punct", ";") for t in toks[k:]):
            raise Refused("only one statement is allowed")
        if kind == "word" and text.lower() in SQL_WRITES:
            raise Refused(f"{text.upper()} is not allowed")
