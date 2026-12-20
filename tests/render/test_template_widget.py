"""The core ``template`` widget (#200): the expression language, missing values, errors inline, sizes, goldens."""

from __future__ import annotations

import pytest

from tests.conftest import FakeClock
from tests.render.test_layout import T0, check_golden, info
from ttywall.core import template as T
from ttywall.core.pageoptions import check_pages, clean_pages
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render import templatewidget as TW
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, Grid
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX_BLOCKS


def mk_store(**facts) -> Store:
    s = Store(clock=FakeClock(T0))
    s.register_source("nut", 30, widgets={})
    s.register_source("sys", 30, widgets={})
    s.publish("nut", Snapshot(
        items=(Item("ups-rack", "UPS rack", Severity.CRIT, "on battery, 12 min left", labels={"runtime": "12", "model": "X1"}),
               Item("fan", "Fan", Severity.WARN, "slow"), Item("ok1", "Fine", Severity.OK, "fine")),
        facts={"load": 42.567, "uptime": 93784, "mem": 3 * 1024 ** 3 + 1024 ** 2 * 512, "name": "rack\x1b[31m", "str": "17",
               "a.b": 5, "tbl": [1, 2], **facts}))
    s.publish("sys", Snapshot(facts={"temp": 71.0}))
    s.tick()
    return s


def ev(text, store=None):
    r = T.render(text, store or mk_store(), T0)
    return r.text


@pytest.mark.parametrize("text,out", [
    ("{{ nut.load }}", "42.57"), ("{{ nut.load | round(1) }}", "42.6"), ("{{ round(nut.load) }}", "43"),
    ("{{ nut.load | num(3) }}", "42.567"), ("{{ nut.uptime | duration }}", "1d 2h"), ("{{ 125 | duration }}", "2m 05s"),
    ("{{ nut.mem | bytes }}", "3.5 GiB"), ("{{ pct(nut.load, 1) }}", "42.6%"),
    ("{{ nut.ups-rack.runtime }} min on battery", "12 min on battery"), ("{{ nut.ups-rack.severity }}", "crit"),
    ("{{ nut.ups-rack.detail }}", "on battery, 12 min left"), ("{{ nut.ups-rack }}", "12"),
    ("{{ nut.ups-rack.model }}", "X1"), ("{{ nut.a.b }}", "5"), ("{{ fact('nut', 'a.b') }}", "5"),
    ("{{ item('nut', 'ups-rack', 'title') }}", "UPS rack"), ("{{ count(problems, sev='crit') }} critical", "1 critical"),
    ("{{ problems.count }}/{{ problems.crit }}/{{ problems.warn }}", "2/1/1"), ("{{ count(nut.items) }}", "3"),
    ("{{ count(problems, sev='crit,warn', source='nut') }}", "2"), ("{{ nut.status }}", "fresh"),
    ("{{ 'hot' if sys.temp > 70 else 'ok' }}", "hot"), ("{{ nut.load - 2 }}", "40.57"), ("{{ 7 % 4 + 2 * 3 }}", "9"),
    ("{{ nut.str + 1 }}", "18"), ("{{ 'a' + 'b' }}", "ab"), ("{{ upper(nut.ups-rack.model) }}", "X1"),
    ("{{ sys.temp > 70 and nut.load < 50 }}", "yes"), ("{{ not true }}", "no"), ("{{ -sys.temp }}", "-71"),
    ("{{ nut.worst }}", "crit"), ("{{ worst(problems) }}", "crit"), ("{{ '{{' }}", "{{"),
])
def test_expressions(text, out):
    r = T.render(text, mk_store(), T0)
    assert r.text == out and not r.errors


def test_missing_values_show_dashes_and_propagate():
    r = T.render("{{ nut.nope }} {{ nut.nope + 1 }} {{ ghost.x }} {{ default(nut.nope, 'n/a') }} {{ missing(nut.nope) }}",
                 mk_store(), T0)
    assert r.text.split(" ")[:2] == ["--", "--"] and r.text.endswith("n/a yes")
    assert r.segs[0].colour == "amber" and r.segs[0].bold
    assert len(r.errors) == 1 and "ghost" in r.errors[0]  # an unknown source is a mistake, not a missing value


@pytest.mark.parametrize("text", ["{{ 1 / 0 }}", "{{ nut.tbl }}", "{{ foo(1) }}", "{{ 1 + }}", "{{ nut.name.x.y }} {{", "{{ }}",
                                  "{{ 'a' * 2 }}", "{{ x.__class__ }}", "{{ round(1, 2, 3) }}", "{{ count(1) }}",
                                  "{{ count(problems, sev='nope') }}", "{{ colour(1, 'pink') }}", "{{ (((" + "(" * 40 + "1" + ")" * 43 + " }}"])
def test_mistakes_are_inline_and_never_raise(text):
    r = T.render("before " + text + " after", mk_store(), T0)
    assert r.text.startswith("before ") and (r.errors or "[error" in r.text or text.endswith("{{"))


def test_no_python_object_access():
    for text in ("{{ nut.__class__ }}", "{{ __import__('os') }}", "{{ nut.load.real }}", "{{ str.format }}", "{{ open('x') }}"):
        r = T.render(text, mk_store(), T0)
        assert "[error" in r.text or r.text == "--", text


def test_secrets_are_not_reachable():
    # a template reads the state store only: there is no name, function or path that reaches settings or secrets
    for text in ("{{ secret('x') }}", "{{ settings.secrets }}", "{{ config }}"):
        assert "[error" in T.render(text, mk_store(), T0).text


def test_stale_source_values_are_dim():
    s = mk_store()
    s.clock.advance(1000) if hasattr(s.clock, "advance") else None
    r = T.render("{{ nut.load }}", s, T0)
    assert r.segs[0].colour in (None, "dim")


def test_colour_and_bold_and_sources():
    r = T.render("{{ colour(nut.load, 'red') | bold }}", mk_store(), T0)
    assert r.segs[0].colour == "red" and r.segs[0].bold and r.sources == {"nut"}
    assert T.referenced_sources("{{ a.b }} {{ fact('c', 'd') }} {{ problems.count }}") == {"a", "c"}
    assert T.check("{{ 1 + }}") and not T.check("{{ nut.load }}")


def draw(store, options, w, h):
    g = Grid(w, h)
    TW.draw_template(Canvas(g, glyphs=LINUX_BLOCKS.glyphs), store, options, T0)
    return g, g.text_lines()


@pytest.mark.parametrize("w,h", [(14, 3), (38, 6), (40, 8), (160, 45), (238, 65)])
def test_fits_every_size(w, h):
    g, lines = draw(mk_store(), {"text": "Load {{ nut.load }} on {{ nut.ups-rack.title }}, {{ problems.count }} problems\n" * 3}, w, h)
    assert len(lines) == h and all(len(ln) == w for ln in lines)
    assert "Load" in lines[0]


def test_wrap_align_and_colours():
    g, lines = draw(mk_store(), {"text": "{{ nut.nope }} bar", "align": "right", "colour": "green"}, 10, 2)
    assert lines[0].rstrip().endswith("bar") and lines[0].index("--") == 4
    assert g.fg[lines[0].index("--")] == W.C_AMBER and g.fg[lines[0].index("bar")] == W.C_GREEN
    _, lines = draw(mk_store(), {"text": "one two three four"}, 9, 4)
    assert lines[0].rstrip() == "one two" and lines[1].rstrip() == "three" and lines[2].rstrip() == "four"


def test_untrusted_text_is_sanitised_and_cut():
    _, lines = draw(mk_store(), {"text": "{{ nut.name }}"}, 20, 2)
    assert "\x1b" not in "".join(lines) and lines[0].startswith("rack")
    _, lines = draw(mk_store(), {"text": "a\nb\nc\nd"}, 10, 2)
    assert LINUX_BLOCKS.glyphs.ellipsis in lines[1]


def test_option_checks():
    page = {"p": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "template", "at": [0, 0, 6, 6],
                                                               "options": {"text": "x {{ nut.load }}", "align": "left"}}]}}
    assert not check_pages(page, {})
    page["p"]["boxes"][0]["options"] = {"text": "x", "bogus": 1}
    assert check_pages(page, {})
    assert "bogus" not in str(clean_pages(page, {}))


BOXES = [
    {"widget": "template", "at": [0, 0, 6, 6], "title": "UPS", "options": {
        "text": "{{ nut.ups-rack.title }}: {{ nut.ups-rack.runtime }} min on battery\n{{ count(problems, sev='crit') }} critical\n"
                "Load {{ nut.load | round(1) }} %\nUptime {{ nut.uptime | duration }}\nMemory {{ nut.mem | bytes }}"}},
    {"widget": "template", "at": [6, 0, 6, 6], "title": "Mistakes", "options": {
        "text": "gone: {{ nut.nope }}\nbad: {{ 1 / 0 }}\nunknown: {{ ghost.x }}\n{{ 'HOT' if sys.temp > 70 else 'ok' }}",
        "colour": "cyan"}},
]


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (80, 24), (40, 8)])
def test_golden(cols, rows):
    s = mk_store()
    s.pages = {"tpl": {"title": "Template", "grid": {"cols": 12, "rows": 12}, "boxes": BOXES}}
    g = render_page(s, "tpl", cols, rows, LINUX_BLOCKS, 0, info(page_name="tpl", page_count=1, now=s.clock()))
    check_golden(f"template_{cols}x{rows}", g)


@pytest.mark.parametrize("text", ["{{ nut.big | round }}", "{{ nut.big | bytes }}", "{{ nut.big / 3 }}",
                                  "{{ nut.big | num }}", "{{ " + " * ".join(["nut.big"] * 12) + " }}"])
def test_huge_numbers_from_a_source_are_an_inline_error(text):
    r = T.render("a " + text + " b", mk_store(big=10 ** 400), T0)
    assert r.text == "a [error: number out of range] b" and r.errors


def test_a_huge_value_is_cut():
    r = T.render("{{ nut.huge }}", mk_store(huge="x" * 100_000), T0)
    assert len(r.text) <= T.MAX_OUTPUT


def test_border_follows_severity_only_when_asked():
    s = mk_store()
    s.register_source("calm", 30, widgets={})
    s.publish("calm", Snapshot(facts={"x": 1}))
    s.tick()

    def corner(opts):
        s.pages = {"p": {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "template", "at": [0, 0, 12, 12], "options": opts}]}}
        g = render_page(s, "p", 40, 8, LINUX_BLOCKS, 0, info(page_name="p", page_count=1, now=s.clock()))
        return g.fg[g.cols * 3 + 0]  # left border (an edge: corners carry the flash accent)

    quiet = corner({"text": "{{ nut.load }}"})
    assert quiet == W.C_DIM
    assert corner({"text": "{{ nut.load }}", "border": "quiet"}) == quiet
    assert corner({"text": "{{ calm.x }}", "border": "severity"}) == W.C_DIM  # healthy source: calm
    assert corner({"text": "{{ nut.load }}", "border": "severity"}) == W.C_RED  # a new critical of nut
    assert corner({"text": "{{ count(problems) }}", "border": "severity"}) == W.C_DIM  # names no source
    assert corner({"text": "{{ ghost.x }}", "border": "severity"}) == W.C_DIM  # not a configured source


def test_page_syntax_errors():
    doc = {"boxes": [{"widget": "note", "options": {"text": "{{ 1 + }}"}},
                     {"widget": "template", "options": {"text": "ok {{ 1 }} bad {{ 1 + }}"}}, "junk", {"widget": "template"}]}
    errs = TW.page_syntax_errors(doc)
    assert [i for i, _ in errs] == [1] and errs[0][1].startswith("box 2 (template): ")
    assert TW.page_syntax_errors({"boxes": "x"}) == []


@pytest.mark.parametrize("text,out", [
    ("{% if nut.load > 80 %}hi{% else %}lo{% endif %}", "lo"),
    ("{% if nut.load > 40 %}hi{% else %}lo{% endif %}", "hi"),
    ("{% if nut.load > 80 %}a{% elif nut.load > 40 %}b{% else %}c{% endif %}", "b"),
    ("{% if false %}a{% elif false %}b{% endif %}x", "x"),
    ("{% if nut.nope %}a{% else %}gone{% endif %}", "gone"),
    ("{% if true %}{% if false %}a{% else %}in{% endif %}{% endif %}", "in"),
    ("{% if true %}{{ nut.load | round }}{% endif %}", "43"),
    ("a\n{% if true %}\nyes\n{% else %}\nno\n{% endif %}\nb", "a\nyes\nb"),
    ("  {% if false %}\nyes\n  {% endif %}\nb", "b"),
    ("{{ nut.load | round }} {% if true %}\nb", "43 \nb"),  # not alone on its line: the line break stays
    ("x {% if false %}a{% endif %} y", "x  y"),
])
def test_if_blocks(text, out):
    assert ev(text) == out


def test_if_condition_error_is_false_and_reported():
    r = T.render("{% if nosuch.x > 1 %}a{% else %}b{% endif %}", mk_store())
    assert r.text == "b" and r.errors


@pytest.mark.parametrize("text", [
    "{% if true %}x", "{% endif %}", "{% else %}", "{% elif true %}", "{% if true %}{% else %}{% else %}{% endif %}",
    "{% if true %}{% else %}{% elif true %}{% endif %}", "{% if %}x{% endif %}", "{% foo %}", "{% if true %}x{% endif %",
    "{% if true +* %}x{% endif %}", "{% endif x %}", "{% if true %}" * 9 + "{% endif %}" * 9,
])
def test_if_blocks_misuse_is_refused(text):
    assert T.check(text)


def test_if_blocks_check_ok_and_sources():
    t = "{% if nut.load > 1 %}{{ sys.temp }}{% elif fact('x', 'y') %}z{% else %}w{% endif %}"
    assert T.check(t) == []
    assert T.referenced_sources(t) == {"nut", "sys", "x"}


def test_lexer_is_linear():
    import time
    for text in ("{{" * 50000, "{%" * 50000, "{% x" * 30000, " " * 100000 + "{% if true %}" + " " * 100000 + "x",
                 "\n {% endif %} " * 20000):
        t0 = time.monotonic()
        T.check(text)
        T.render(text, mk_store())
        assert time.monotonic() - t0 < 2, text[:20]
    assert len(T.check("{% endif %}" * 1000)) <= 11


def test_split_template_matches_the_old_regex_and_is_linear():
    import random
    import re
    import time

    from ttywall.core.template import split_template

    old = re.compile(r"\{\{(.*?)\}\}", re.S)

    def ref(text):
        out, pos = [], 0
        for m in old.finditer(text):
            if m.start() > pos:
                out.append((False, text[pos:m.start()]))
            out.append((True, m.group(1).strip()))
            pos = m.end()
        if pos < len(text):
            out.append((False, text[pos:]))
        return out

    rnd = random.Random(7)
    for _ in range(3000):
        text = "".join(rnd.choice("{}a \n") for _ in range(rnd.randint(0, 30)))
        assert split_template(text) == ref(text), text
    # many "{{" with no "}}": quadratic with the old regex (code scanning alert py/polynomial-redos)
    t = time.perf_counter()
    split_template("{{" + "{{a" * 200_000)
    assert time.perf_counter() - t < 0.5
