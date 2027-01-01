"""Short help for each page of the web interface (the '?' panel in the header).

Text is kept short on purpose: what the page is for, the common steps, related pages and the long docs page.
Links to pages are relative (they work behind Home Assistant ingress); docs links point at the repository's docs.
"""

from __future__ import annotations

from typing import Any

DOCS = "https://github.com/mzac/ttywall/blob/main/docs/"

PAGE_HELP: dict[str, dict[str, Any]] = {
    "overview": {
        "about": "The overview: how many problems there are, which sources are healthy, which displays are connected and whether MQTT is.",
        "steps": ["Open Problems to acknowledge or mute what is flashing.", "A source that is stale or failed shows as unknown.",
                  "Open on a display row shows what that display shows now.",
                  "Add a source, make a page and pair a display to get started."],
        "links": [("Sources", "sources"), ("Displays", "displays"), ("Problems", "problems")], "doc": "architecture.md"},
    "problems": {
        "about": "Everything that needs attention now: warn and critical items and sources that stopped answering.",
        "steps": ["Acknowledge a problem to stop it flashing; it ends when it resolves or gets worse.",
                  "Mute all flashing for a set number of minutes.", "Acknowledge all clears the flashing of every open problem."],
        "links": [("Alerts", "alerts"), ("Sources", "sources")], "doc": "architecture.md"},
    "messages": {
        "about": "Short notes shown as a banner on displays, for one display, one dashboard or all.",
        "steps": ["Type the text, pick the severity and how long it stays.", "Choose where it goes: all, a display or a dashboard.",
                  "Clear a message when it is no longer needed."],
        "links": [("Displays", "displays")], "doc": "messages.md"},
    "sources": {
        "about": "Where the data comes from: one entry per monitored system. ttywall only reads from them.",
        "steps": ["Add a source, pick its type and fill in the form (hover the info icons).",
                  "Secrets are write-only: leave a stored secret empty to keep it.", "Use Test to check the settings before saving."],
        "links": [("Overview", "./"), ("Settings", "settings")], "doc": "plugins.md"},
    "syslog": {
        "about": "The log lines one syslog source holds in memory, already redacted. Nothing is stored.",
        "steps": ["Senders answers whether a device is sending at all.", "Test a regular expression before putting it into a filter or rule."],
        "links": [("Sources", "sources")], "doc": "plugins/syslog.md"},
    "displays": {
        "about": "The screens that show ttywall, and what each one shows: pages, dashboard, theme, font and schedules.",
        "steps": ["Pair a new display with the code shown on its console (Add display).", "Pick pages or a dashboard for a display.",
                  "Control changes a display now (screen, page, theme, camera); Settings is what it does by default.",
                  "Walls and schedules are in the side menu; pages and dashboards are made under Pages."],
        "links": [("Pages", "pages"), ("Schedules", "schedules"), ("Messages", "messages")], "doc": "display-device.md"},
    "pages": {
        "about": "What the displays can show: pages, dashboards (pages in rotation) and themes.",
        "steps": ["New page offers every kind of page and the templates; the page editor arranges boxes on it.",
                  "Put pages in a dashboard to rotate through them.", "Pick the page or dashboard of a display under Displays."],
        "links": [("Displays", "displays"), ("Themes", "themes"), ("Sources", "sources")], "doc": "examples.md"},
    "walls": {
        "about": "One page across several displays, for example a 2x2 of screens. Off unless you add a wall.",
        "steps": ["Add a wall, choose the rows and columns and a display for each place.", "Use Preview to see the whole wall and where each display's part lies.",
                  "Use the commands on a wall to switch it on or off, change its page or identify every member."],
        "links": [("Displays", "displays")], "doc": "video-wall.md"},
    "themes": {
        "about": "Colours for the displays: built-in looks and your own palettes.",
        "steps": ["Pick a look and check the preview.", "Copy a theme to make your own.", "Assign a theme to a display or a dashboard."],
        "links": [("Pages", "pages"), ("Displays", "displays")], "doc": "architecture.md"},
    "boards": {
        "about": "Values somebody in the room sets: a score, a number, a short text, a list.",
        "steps": ["Add a board and its fields.", "Change the values here, on the display's keyboard or from Home Assistant; Undo takes the last change back.",
                  "Put a fields or list box on a page to see it on a display."],
        "links": [("Pages", "pages"), ("Displays", "displays")], "doc": "plugins/board.md"},
    "timers": {
        "about": "Countdowns, timers and stopwatches that can be shown on a page.",
        "steps": ["Start a quick timer, or add a countdown, timer or stopwatch under its heading in the menu.",
                  "Start, pause or reset it under Running now, or with a key on the display.",
                  "Put a timer box on a page to see it on a display."],
        "links": [("Displays", "displays")], "doc": "plugins/timer.md"},
    "webhooks": {
        "about": "Addresses other systems can call to send ttywall an event or a message.",
        "steps": ["Add a webhook, starting from a preset.", "Copy its URL: it is shown only when made or when its secret is renewed.",
                  "Use Test to try a call; it needs the app's own port, not Home Assistant ingress."],
        "links": [("Messages", "messages"), ("Sources", "sources")], "doc": "webhooks.md"},
    "schedules": {
        "about": "Times when a display changes: sleep, wake, a page or a dashboard.",
        "steps": ["Add a schedule with its days and times.", "Per display: what is set now, by whom, and today's start and end times.",
                  "A schedule acts only at its start and end; a later command wins in between."],
        "links": [("Displays", "displays")], "doc": "architecture.md"},
    "alerts": {
        "about": "How problems are judged and shown: flashing, acknowledging, muting and your own rules.",
        "steps": ["Use the tabs: flashing, ack and mute, overrides, rules.", "Rules can ignore, cap, raise or rename an item.",
                  "One Save button stores all tabs."],
        "links": [("Problems", "problems"), ("Sources", "sources")], "doc": "architecture.md"},
    "incidents": {
        "about": "When each source had a problem, and how much of the time it was up. Up to 31 days are kept.",
        "steps": ["Pick the time span or one source and press Show.", "The bar and the list show acknowledged problems too."],
        "links": [("Problems", "problems")], "doc": "architecture.md"},
    "settings": {
        "about": "How this server is set up, in groups: server, access, integrations, data and about.",
        "steps": ["Change a setting and save: each section has its own Save.", "Export or import the configuration as YAML (a dry run shows the changes).",
                  "Make a backup before big changes."],
        "links": [("History", "history"), ("About", "about")], "doc": "docker.md"},
    "history": {
        "about": "Every settings change, with who made it and when. A change can be reverted.",
        "steps": ["Each row shows what changed and who changed it.", "Restore puts the earlier value back."],
        "links": [("Settings", "settings")], "doc": "architecture.md"},
    "about": {
        "about": "Version, platform, the data directory, the server log (secrets removed) and the plugins.",
        "steps": ["The certificate and pin of the displays are under Settings, Display connection.", "Check the log for source errors."],
        "links": [("Overview", "./")], "doc": "security.md"},
    "documentation": {
        "about": "The documentation that comes with this server: guides and one page per source plugin.",
        "steps": ["Search for a word, or pick a document from the lists.", "All documents, at the top of one, leads back here."],
        "links": [("Overview", "./")], "doc": "architecture.md"},
    "password": {
        "about": "Change the password of your own local account.",
        "steps": ["Enter the current password and the new one twice (at least 10 characters).",
                  "Your other sessions are signed out."],
        "links": [("Overview", "./")], "doc": "security.md"},
    "view": {
        "about": "A read-only copy of what a display, a dashboard or a page shows.",
        "steps": ["Change the text size to fit the window.", "A display's view follows the display live."],
        "links": [("Overview", "./")], "doc": "display-device.md"},
}


def help_for(page: str, allowed: set[str] | None = None) -> dict[str, Any] | None:
    """The help entry of a page; `allowed` (the hrefs of the user's navigation) drops links the user may not open."""
    h = PAGE_HELP.get(page)
    if h is None:
        return None
    links = [(label, href) for label, href in h["links"] if allowed is None or href in allowed]
    return {**h, "links": links, "doc_url": DOCS + h["doc"], "doc_slug": h["doc"][:-3]}
