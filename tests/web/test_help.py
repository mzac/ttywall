"""Every page of the navigation has a help entry; its text is short and the links are relative."""

from ttywall.web.help import PAGE_HELP, help_for
from ttywall.web.pages import NAV


def test_every_nav_page_has_help():
    for href, label, _lvl in NAV:
        assert help_for(label.lower()) is not None, label


def test_help_entries_are_short_and_relative():
    for page, h in PAGE_HELP.items():
        assert len(h["about"]) < 200 and 1 <= len(h["steps"]) <= 4, page
        for _label, href in h["links"]:
            assert "://" not in href and not href.startswith("/"), (page, href)
        assert h["doc_url"].startswith("https://") if "doc_url" in h else True
