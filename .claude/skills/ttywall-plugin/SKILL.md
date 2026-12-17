---
name: ttywall-plugin
description: Write or change a ttywall source plugin (a new status source such as an API or service, with options, widgets, fake-server tests and a docs page). Use when asked to add, port or fix a ttywall plugin.
---

# ttywall plugin

A thin wrapper. No rule lives only here: the rules are in `AGENTS.md`, the contract in `docs/plugins.md`.

1. Read `AGENTS.md` (public-repo rules, plugin rules, "Done means") and `docs/plugins.md`.
2. Copy `examples/plugin-template/`, rename the class and `name`, change the options, `poll` (or `run` for a stream)
   and the widget. Import only from `ttywall.plugin_api`; network only through `ctx.http()`; read only; secrets
   only through `ctx.secret()`.
3. Write the fake server and the tests (healthy, each problem appears and clears, wrong credentials, unreachable,
   malformed answer, read-only, secret leak, golden frames). Synthetic data only (`example.com`, `node1`,
   `192.0.2.0/24`).
4. Write `docs/plugins/<name>.md` and fill its options table with `scripts/plugin-check --write-docs`.
5. Register the plugin (built-in table in `src/ttywall/plugins/base.py` plus `[project.entry-points]`, or a package
   with the `ttywall.plugins` entry point).
6. Run `scripts/plugin-check <name>` and `.venv/bin/python -m pytest -q`. Report any FAIL; items marked REVIEW need a
   person.

Do not change `ttywall.plugin_api`, the wire protocol or the database schema while doing this. If the contract
is missing something, say so (see "Known gaps" in `docs/plugins.md`) instead of reaching into internal modules.
