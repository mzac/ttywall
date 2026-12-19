"""changelog.d fragments (scripts/changelog.py): the repository's own fragments are valid, and release merges them."""
import datetime
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("changelog_script", ROOT / "scripts" / "changelog.py")
cl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cl)

LOG = """# Changelog

intro

## [Unreleased]

### Fixed
- an older entry written directly
  with a second line

## [1.0.0] - 2026-12-18

### Added
- first
"""


def test_the_repositorys_fragments_are_valid():
    cl.fragments()          # raises FragmentError on a bad name or an empty file


def test_release_merges_fragments_and_direct_entries_in_section_order(tmp_path):
    d = tmp_path / "changelog.d"
    d.mkdir()
    (d / "README.md").write_text("ignored")
    (d / "171.added.md").write_text("- map build resumes\n  after a restart\n")
    (d / "82.added.md").write_text("Integrity check at start.\n")
    (d / "167.fixed.md").write_text("- camera named none\n")
    (d / "167.fixed.2.md").write_text("- * star item\n".replace("- * ", "* "))
    log = tmp_path / "CHANGELOG.md"
    log.write_text(LOG)
    cl.release("1.1.0", d, log, today=datetime.date(2027, 1, 2))
    text = log.read_text()
    assert text.index("## [Unreleased]") < text.index("## [1.1.0] - 2027-01-02") < text.index("## [1.0.0]")
    new = text.split("## [1.1.0] - 2027-01-02")[1].split("## [1.0.0]")[0]
    assert new.index("### Added") < new.index("### Fixed")
    assert new.index("Integrity check") < new.index("map build resumes")          # ordered by number
    assert "- map build resumes\n  after a restart" in new
    assert "- an older entry written directly\n  with a second line" in new
    assert "- star item" in new and "- camera named none" in new
    unreleased = text.split("## [Unreleased]")[1].split("## [1.1.0]")[0]
    assert unreleased.strip() == ""
    assert sorted(p.name for p in d.iterdir()) == ["README.md"]


@pytest.mark.parametrize("name,body", [("abc.added.md", "- x"), ("12.new.md", "- x"), ("12.added.md", "  \n"),
                                       ("12.added.txt", "- x")])
def test_bad_fragments_are_refused(tmp_path, name, body):
    (tmp_path / name).write_text(body)
    with pytest.raises(cl.FragmentError):
        cl.fragments(tmp_path)


def test_release_refuses_a_bad_version_or_nothing_to_release(tmp_path):
    log = tmp_path / "CHANGELOG.md"
    log.write_text(LOG.replace("### Fixed\n- an older entry written directly\n  with a second line\n", ""))
    d = tmp_path / "changelog.d"
    d.mkdir()
    with pytest.raises(SystemExit):
        cl.release("v1.1", d, log)
    with pytest.raises(SystemExit):
        cl.release("1.1.0", d, log)
