"""Every page of the navigation has a help entry; its text is short and the links are relative."""

from pathlib import Path

from ttywall.web.help import DOCS, PAGE_HELP, help_for
from ttywall.web.pages import NAV


def test_every_nav_page_has_help():
    for href, label, _lvl in NAV:
        assert help_for(label.lower()) is not None, label


def test_help_entries_are_short_and_relative():
    for page, h in PAGE_HELP.items():
        assert len(h["about"]) < 200 and 1 <= len(h["steps"]) <= 4, page
        for _label, href in h["links"]:
            assert "://" not in href and not href.startswith("/"), (page, href)
        assert (Path(__file__).parents[2] / "docs" / h["doc"]).is_file(), (page, h["doc"])
        assert help_for(page)["doc_url"] == DOCS + h["doc"]


def test_links_follow_the_users_navigation():
    viewer = {"./", "problems", "messages", "timers"}
    assert help_for("status", viewer)["links"] == [("Problems", "problems")]
    assert ("Sources", "sources") in help_for("status")["links"]
