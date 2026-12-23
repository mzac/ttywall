"""The shared ticketing base (issue #94): severity, acked_when, privacy modes, queue lines, and the contract every
ticketing adapter keeps (category, write-only secrets, a `queues` option, the common severity names)."""

from __future__ import annotations

import pytest

import ttywall.plugins._tickets as T
from ttywall.plugin_api import Severity
from ttywall.plugins.github import GitHubPlugin
from ttywall.plugins.gitlab import GitLabPlugin
from ttywall.plugins.gitea import GiteaPlugin
from ttywall.plugins.jira import JiraPlugin
from ttywall.plugins.pagerduty import PagerDutyPlugin

NOW = 1_800_000_000.0


def ticket(**kw) -> T.Ticket:
    return T.Ticket(**{"id": "OPS-1", "priority": "p3", "opened": NOW - 600, "title": "Core switch down",
                       "assignee": "dev-one", **kw})


def build(t: T.Ticket, o: T.Options | None = None, q: T.Queue | None = None, total: int | None = None):
    q = q or T.Queue("ops", "x")
    res = T.QueueResult(q, [t], total if total is not None else 1)
    return T.queue_result(res, NOW, o or T.Options(), set())


@pytest.mark.parametrize("pri,expect", [("p1", Severity.CRIT), ("p2", Severity.WARN), ("p3", Severity.INFO),
                                        ("p5", Severity.INFO), ("", Severity.INFO)])
def test_priority_severity(pri, expect):
    assert T.ticket_severity(ticket(priority=pri), NOW, T.Options()) == expect


def test_severity_override_and_sla_and_unassigned_long():
    o = T.Options(severity={**T.SEVERITY_DEFAULTS, "p2": "info"}, unassigned_after=300)
    assert T.ticket_severity(ticket(priority="p2", assigned=True), NOW, o) == Severity.INFO
    assert T.ticket_severity(ticket(priority="p3"), NOW, o) == Severity.WARN  # unassigned for 600 s > 300 s
    assert T.ticket_severity(ticket(priority="p3", assigned=True, sla="breached"), NOW, o) == Severity.CRIT
    assert T.ticket_severity(ticket(priority="p3", assigned=True, sla="risk"), NOW, o) == Severity.WARN


def test_acked_when():
    items, _ = build(ticket(priority="p1", assigned=True))
    assert items[0].upstream_ack is True
    items, _ = build(ticket(priority="p1", assigned=True), T.Options(acked_when="never"))
    assert items[0].upstream_ack is False
    items, _ = build(ticket(priority="p1"))
    assert items[0].upstream_ack is False
    items, _ = build(ticket(priority="p1", assigned=True, sla="breached"))  # a breached SLA always flashes
    assert items[0].upstream_ack is False


def test_privacy_modes():
    items, _ = build(ticket())
    assert items[0].title == "OPS-1" and "title" not in items[0].labels and "assignee" not in items[0].labels
    items, _ = build(ticket(), T.Options(show="titles", show_assignee=True))
    assert items[0].title == "OPS-1 Core switch down" and items[0].labels["assignee"] == "dev-one"
    items, facts = build(ticket(), T.Options(show="counts"))
    assert [i.key for i in items] == ["queue/ops"] and facts["ops_open"] == 1
    # a queue may be stricter than the instance, never looser
    assert T.effective_show(T.Queue("a", "x", show="titles"), T.Options(show="ids")) == "ids"
    assert T.effective_show(T.Queue("a", "x", show="counts"), T.Options(show="titles")) == "counts"
    items, _ = build(ticket(), T.Options(show="titles"), T.Queue("ops", "x", show="ids"))
    assert "title" not in items[0].labels


def test_title_is_cleaned_and_cut():
    items, _ = build(ticket(title="a\x1b[31m\nb" + "x" * 200), T.Options(show="titles"))
    assert "\x1b" not in items[0].title and "\n" not in items[0].title
    assert len(items[0].labels["title"]) <= T.TITLE_MAX


def test_queue_backlog_thresholds_and_more_fact():
    q = T.Queue("ops", "x", warn=3, crit=10)
    assert build(ticket(), q=q, total=2)[0][-1].severity == Severity.OK
    assert build(ticket(), q=q, total=3)[0][-1].severity == Severity.WARN
    assert build(ticket(), q=q, total=10)[0][-1].severity == Severity.CRIT
    _, facts = build(ticket(), q=q, total=5)
    assert facts["ops_more"] == 4 and facts["ops_truncated"] == 1


def test_queue_lines():
    q = T.parse_queues(['a | title="Two words" max=5 warn=1 crit=2 oldest=2d | project = X | Y'])[0]
    assert (q.title, q.max, q.warn, q.crit, q.oldest, q.query) == ("Two words", 5, 1, 2, 172800, "project = X | Y")
    for bad in (["a | |"], ["A | | q"], ["a | | q", "a | | q"], ["a | max=0 | q"], ["a | max=500 | q"],
                ["a | oldest=soon | q"], ["a | bogus=1 | q"]):
        with pytest.raises(ValueError):
            T.parse_queues(bad)
    with pytest.raises(ValueError):
        T.parse_queues([f"q{i} | | x" for i in range(T.MAX_QUEUES + 1)])


@pytest.mark.parametrize("line", ["Secret-Name | | project = HUSH", "a | bogus=1 | project = HUSH",
                                  "a | max=0 | project = HUSH", "a | oldest=soon | project = HUSH", "HUSH only"])
def test_queue_line_errors_name_the_line_never_the_query(line):
    with pytest.raises(ValueError) as e:
        T.parse_queues(["ok | | fine", line])
    assert "line 2" in str(e.value) and "HUSH" not in str(e.value)


def test_priority_map():
    m = T.parse_priority_map(["Urgent = p1"], {"high": "p2"})
    assert T.priority_of(["urgent", "high"], m) == "p1" and T.priority_of(["x"], m) == ""
    with pytest.raises(ValueError):
        T.parse_priority_map(["nonsense"], {})


@pytest.mark.parametrize("cls", [GitHubPlugin, GitLabPlugin, GiteaPlugin, JiraPlugin, PagerDutyPlugin])
def test_adapter_contract(cls):
    assert cls.category in ("ticketing", "code") and cls.secrets
    props = cls.config_schema["properties"]
    assert "queues" in props or cls is PagerDutyPlugin
    if "show" in props:
        assert set(props["show"]["enum"]) == set(T.SHOW_MODES) and props["show"]["default"] == "ids"
    if "show_assignee" in props:
        assert props["show_assignee"].get("default") is False
