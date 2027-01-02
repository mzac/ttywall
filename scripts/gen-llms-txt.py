#!/usr/bin/env python3
"""Write llms.txt (llmstxt.org format) at the repository root from the documentation tree.

Titles and one-line descriptions come from each file's first heading and first paragraph, so the index cannot drift
from the docs. `--check` exits 1 when the file is stale (tests/test_docs_checks.py and CI run it).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://github.com/mzac/ttywall/blob/main/"
SUMMARY = (
    "ttywall shows the state of your servers, network and home on a wall display (a Linux console, no desktop). "
    "One server process collects from read-only source plugins and renders text pages; displays only write bytes "
    "to their tty. Runs as a Docker container, on Kubernetes or as a Home Assistant app."
)
SECTIONS = [
    ("Start here", ["README.md", "AGENTS.md", "docs/plugins.md", "CONTRIBUTING.md"]),
    ("Guides", ["docs/docker.md", "docs/kubernetes.md", "docs/home-assistant.md", "docs/display-device.md",
                "docs/security.md", "docs/examples.md", "docs/laboratory.md", "docs/graph.md", "docs/messages.md", "docs/ai-agents.md", "docs/mcp.md"]),
    ("Reference", ["docs/api.md", "docs/wire.md", "docs/INTERFACES.md", "docs/architecture.md"]),
]
# Where the first paragraph is not a description, the line is written here (checked: the file must exist).
OVERRIDE = {
    "README.md": "What ttywall is, install (Docker Compose, Kubernetes, Home Assistant), display devices, sources.",
    "CONTRIBUTING.md": "How to contribute: workflow, public-repo rules, tests, changelog fragments.",
    "docs/docker.md": "Run ttywall with Docker Compose: ports, volume, secret key, upgrades.",
    "docs/home-assistant.md": "Run ttywall as a Home Assistant app: ingress, Supervisor MQTT, options.",
    "docs/plugins.md": "How to write a source plugin: the plugin API, config schema, widgets, tests, checklist.",
}


def describe(path: Path) -> tuple[str, str]:
    title, desc, para = path.stem, "", []
    in_code = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = re.match(r"#\s+(.*)", line)
        if m and title == path.stem:
            title = re.sub(r"[`*]", "", m.group(1)).strip()
            continue
        if title != path.stem or path.name == "README.md":
            starts_block = line.startswith(("#", "<", "|", "!", "[!", "-", ">"))
            # A paragraph starts with text; once started, a line beginning with a link continues it.
            if line.strip() and not starts_block and (para or not line.startswith("[")):
                para.append(line.strip())
            elif para:
                break
        if para and not line.strip():
            break
    desc = " ".join(para)
    desc = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", desc)
    desc = re.sub(r"[`*]", "", desc)
    m = re.match(r"(.+?[.!?])(\s|$)", desc)
    desc = m.group(1) if m else desc
    if len(desc) > 200:
        desc = desc[:200].rsplit(" ", 1)[0].rstrip(",;:( ") + " ..."
    if path.name == "README.md":
        title = "ttywall"
    return title, desc


def entry(rel: str) -> str:
    title, desc = describe(ROOT / rel)
    desc = OVERRIDE.get(rel, desc)
    return f"- [{title}]({BASE}{rel})" + (f": {desc}" if desc else "")


def build() -> str:
    out = ["# ttywall", "", f"> {SUMMARY}", ""]
    for name, files in SECTIONS:
        out += [f"## {name}", ""] + [entry(f) for f in files if (ROOT / f).is_file()] + [""]
    plugins = sorted((ROOT / "docs" / "plugins").glob("*.md"))
    out += ["## Source plugins", "",
            f"- [Plugin template]({BASE.replace('/blob/', '/tree/')}examples/plugin-template): a working plugin with "
            "fake server, fixtures, golden frames and tests to copy."] + [entry(f"docs/plugins/{p.name}") for p in plugins] + [""]
    return "\n".join(out)


def main(argv: list[str]) -> int:
    text = build()
    target = ROOT / "llms.txt"
    if "--check" in argv:
        return 0 if target.exists() and target.read_text(encoding="utf-8") == text else 1
    target.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
