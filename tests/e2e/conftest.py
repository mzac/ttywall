"""With ``TTYWALL_E2E_REQUIRE=1`` (set by the CI job "Browser tests") a missing Chromium or Playwright fails the run
instead of skipping every browser test silently, and so does any skipped browser test."""

import os

import pytest

CHROMIUM = "/usr/bin/chromium"


def _required() -> bool:
    return os.environ.get("TTYWALL_E2E_REQUIRE", "") not in ("", "0")


def pytest_sessionstart(session):
    if not _required():
        return
    if not os.path.exists(CHROMIUM):
        raise pytest.UsageError(f"TTYWALL_E2E_REQUIRE is set but {CHROMIUM} is missing")
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError as e:
        raise pytest.UsageError(f"TTYWALL_E2E_REQUIRE is set but Playwright is missing: {e}") from e


def pytest_sessionfinish(session, exitstatus):
    if not _required() or exitstatus != 0:
        return
    rep = session.config.pluginmanager.get_plugin("terminalreporter")
    skipped = len(rep.stats.get("skipped", [])) if rep else 0
    if skipped:
        session.exitstatus = 1
        if rep:
            rep.write_line(f"TTYWALL_E2E_REQUIRE: {skipped} browser test(s) skipped", red=True)
