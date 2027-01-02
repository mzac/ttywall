"""The news page (#903) in the viewer registry: the scene, the keyboard (Up/Down, Enter, Esc), the options and the
text version. Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.conftest import FakeClock  # noqa: E402
from tests.render.gfx import news_data as D  # noqa: E402
from tests.transport.test_camera_pages import CamRig  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core import keyboard as K  # noqa: E402
from ttywall.core.pagescenes import sources_of, text_boxes  # noqa: E402
from ttywall.core.state import Snapshot  # noqa: E402
from ttywall.plugins.rss import RssPlugin  # noqa: E402
from ttywall.render.gfx.news import NewsScene  # noqa: E402

PAGE = {"scene": "news", "source": "feeds"}


def cfg(g=None, keyboard="navigate"):
    return build_config({
        "general": {"timezone": "UTC"},
        "plugins": [{"id": "feeds", "type": "rss"}],
        "pages": {"text": {"boxes": []}, "news": {"boxes": [], "graphics": {**PAGE, **(g or {})}}},
        "displays": {"d1": {"pages": ["text", "news"], "mode": "graphics", "keyboard": {"mode": keyboard}}},
    })


def rig(clock, **kw):
    r = CamRig(clock, cfg(**kw))
    r.store.register_source("feeds", 1200.0, RssPlugin.widgets)
    r.store.publish("feeds", Snapshot(facts=D.view().facts))
    r.v.caps = ("keys",)
    r.reg.add(r.v)
    r.go("news")
    return r


def press(r, *names):
    for name in names:
        r.reg.keyboard.on_key(r.v, name)
        r.clock.advance(0.1)
    r.reg.render_pass()


def shown(r):
    sc = r.pumps[-1].scene
    sc._model_key = None
    m = sc.model(sc._view, D.NOW)
    return m[2], m[3], m[4]                  # story index, opened, bar step


def test_the_page_and_its_keys():
    clock = FakeClock(D.NOW)
    r = rig(clock, g={"turn": 30})
    sc = r.pumps[-1].scene
    assert isinstance(sc, NewsScene) and sc.turn == 30
    assert set(K.NEWS_KEYS) <= r.v.keys.sent
    first = shown(r)
    assert first[1] is False and first[2] is not None          # it changes by itself, the bar runs
    press(r, "down")
    i = (first[0] + 1) % len(D.STORIES)
    assert shown(r) == (i, False, None)                        # picked: no bar
    press(r, "enter")
    assert shown(r) == (i, True, None)
    press(r, "up")
    assert shown(r) == (i - 1, True, None)                     # other stories while open
    press(r, "esc")
    assert shown(r) == (i - 1, False, None)
    press(r, "esc")
    assert shown(r)[2] is not None
    press(r, "right")
    assert r.v.page == "text"                                  # left and right still change the page


def test_the_picked_story_is_forgotten_after_the_idle_time():
    clock = FakeClock(D.NOW)
    r = rig(clock)
    press(r, "enter")
    assert shown(r)[1] is True
    clock.advance(r.v.keys.cfg.idle + 1)
    r.reg.render_pass()
    assert shown(r)[1] is False


def test_footer_and_help():
    clock = FakeClock(D.NOW)
    r = rig(clock)
    press(r, "down")
    assert [h[0] for h in r.reg.keyboard.footer(r.v, clock(), graphics=True)[0]][:2] == ["Up Down", "Enter"]
    press(r, "?")
    assert ("News", "") in r.reg.keyboard.gfx_help(r.v)


@pytest.mark.parametrize("bad,word", [({"source": ""}, "source"), ({"title": "x" * 41}, "title"), ({"turn": 2}, "turn")])
def test_bad_options_are_refused(bad, word):
    with pytest.raises(ConfigError, match=word):
        cfg(bad)


def test_the_text_version():
    assert [b["widget"] for b in text_boxes(PAGE)] == ["feeds.feature", "feeds.headlines"]
    assert sources_of(PAGE) == {"feeds"}


def test_only_the_bar_is_drawn_again_while_a_story_leads():
    sc = NewsScene(1920, 1080, source="feeds")
    sc.set_data(D.view())
    t = D.NOW - D.NOW % 20 + 2
    sc.render(t)
    before = dict(sc.drawn)
    sc.render(t + 5)
    assert {k for k, v in sc.drawn.items() if v != before.get(k)} == {"bar"}
