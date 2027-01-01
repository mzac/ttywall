# AGENTS.md

Instructions for AI coding agents (and people) working in this repository. Tool-neutral. `CLAUDE.md` carries the
same rule set plus what is specific to Claude Code; the "Public-repo rules" block below is identical in both
files and `tests/test_docs_rules.py` fails when they differ. Change one, change the other.

ttywall is a Python 3.13+ asyncio text-mode status wall for a home lab: one server process collects from sources
(plugins), renders full-screen text dashboards and sends them to display devices. The design is
`docs/architecture.md` (read section 0 first; decisions marked "O" are the owner's and are not reopened).

Asked to design or fill **pages and dashboards** for someone's wall (not to change the code)? Follow
`docs/ai-agents.md`: read with a `read` token (`/api/v1/widgets`, `/api/v1/state`, `/api/v1/view`), write one YAML
document with new `pages:`/`dashboards:`, and let the person apply it through the import dry run.

## Set up, build, test

```
python3 -m venv .venv && .venv/bin/pip install -e . pytest pytest-asyncio
.venv/bin/python -m pytest -q                       # the whole suite; must pass before you finish
.venv/bin/python -m pytest -q tests/plugins         # one area
scripts/plugin-check <name>                          # the plugin checklist (below)
```

Temporary files, keys and logs go under `.dev/` (git-ignored), never `/tmp`. Golden frames live in
`tests/golden/` and `tests/plugins/golden/`; regenerate with `UPDATE_GOLDEN=1` only after reviewing the diff.

## Repository map

| Path | What |
|---|---|
| `src/ttywall/plugin_api.py` | The public plugin contract (the only module a plugin imports) |
| `src/ttywall/plugins/` | Built-in source plugins (the list is the index in `docs/plugins.md`, generated from the registry), `base.py` (Plugin, Context, registry) |
| `src/ttywall/core/` | State store, problem model, scheduler, HTTP sessions for plugins |
| `src/ttywall/render/` | Cell grid, differ, layout, widgets helpers (internal) |
| `src/ttywall/settings/` | Settings store (SQLite), secrets, `ttywall config` CLI |
| `src/ttywall/transport/`, `control/`, `web/` | Display protocol, MQTT/metrics/HTTP, web interface |
| `docs/architecture.md` | The design; `docs/INTERFACES.md` the code as built; `docs/wire.md` the display protocol |
| `docs/plugins.md`, `docs/plugins/<name>.md` | Plugin author guide; one page per plugin |
| `examples/plugin-template/` | A complete small plugin with fake server and tests: copy it |
| `tests/plugins/` | Plugin tests, fake servers (`fakes/`), synthetic fixtures, golden frames, `harness.py` |

## Public-repo rules (hard constraints)

- `ARCHITECTURE.private.md` contains **Appendix A, which is PRIVATE** (the owner's real network). Never commit
  it (it is in `.gitignore`; keep it there), and never copy anything from Appendix A into code, docs, tests, fixtures, commit
  messages or issues. `docs/architecture.md` is the public design: it names the private tool only as
  "a private tool" and carries no owner questions.
- No real domains, hostnames, IPs, tailnet names, SSIDs or screenshots. Use `example.com`, `*.example.net`,
  `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`, `node1`, `ups-rack`.
- Git author/committer email must be `10270879+mzac@users.noreply.github.com` (set `git config user.email`
  before the first commit; check `git log --format=%ae` before pushing).
- The owner's private tool is not a code or design source: do not read, copy or paraphrase it.
- Every source plugin is **read-only** towards its source. The only writes: MQTT publishes to ttywall's own
  topics and ttywall's own ack/mute state. Never acknowledge in Icinga/LibreNMS, never change UniFi, HA, k8s, Talos.
- Secrets reach plugins only through `ctx.secret()` (encrypted settings store, or `*_file:` / `*_env:` keys in
  the bootstrap file); never logged, rendered, returned by any API, or exposed in state, metrics, exports or
  unencrypted backups. Recorded API fixtures must be scrubbed by a script that fails closed on unknown patterns.

## Rules for plugin work

A plugin is a class against `ttywall.plugin_api` (`docs/plugins.md` is the full contract). Each rule is enforced
by a check where one is possible.

| Rule | Enforced by |
|---|---|
| A plugin only reads from its source. No write, acknowledge, restart or configuration call, ever. | Fake servers record non-GET requests and the tests assert none; `plugin-check` flags write calls; review |
| Secrets only through `ctx.secret()`; never in logs, exceptions, facts, item text, fixtures or docs. | The secret-leak test plants a marker and searches logs and snapshots |
| Import only `ttywall.plugin_api`, the standard library and `aiohttp`. No new dependency without asking. | `plugin-check` import scan; `pyproject.toml` review |
| Network only through `ctx.http()`: no own sessions, no blocking calls, no threads, no subprocess. | `plugin-check` static scan |
| `config_schema` describes only the plugin's own options (`additionalProperties: false`, a title or description on each); never the common options (`id`, `type`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`) or `<secret>_file`/`_env`, which the runtime owns. | `plugin-check` 1a/1b; the store and the scheduler validate every source against it |
| No real host names, addresses or domains; fixtures are synthetic or scrubbed. | `scripts/scan-addresses.py` and the fixture check of `scripts/scrub-fixture.py` (both in `tests/test_docs_checks.py`); review |
| Staleness over invention: when the source cannot be read, raise (`AuthError` for rejected credentials); never publish made-up or cached-as-fresh data. | Tests: unreachable, wrong credentials, malformed answer |
| Data whose terms ask for a credit: publish the facts `credit`, `licence`, `credit_required` (docs/plugins.md section 4); ttywall prints them, no widget does. | Test that the snapshot states them |
| Widgets render from 40x8, use ASCII-safe glyphs from `caps.glyphs`, draw no borders, do no I/O. | Golden frames at 40x8 and 80x24, `linux` and `xterm` |
| Do not change the plugin API, the wire protocol or the database schema as a side effect of writing a plugin. | `tests/plugin_api/` contract tests; review |

## Writing a plugin: the short path

1. Read `docs/plugins.md` (30 minutes) and look at `examples/plugin-template/example.py`.
2. Copy `examples/plugin-template/`; rename the class and `name`; change the options (`config_schema`, `secrets`),
   `poll` (or `run` for a stream) and the widget.
3. Write the fake server and tests first or beside it (in this repository: `tests/plugins/fakes/<name>.py`, `tests/plugins/test_<name>.py`, helpers in `tests/plugins/harness.py`; `docs/plugins.md` section 13): healthy, every problem condition (appears and clears),
   wrong credentials, unreachable, malformed answer, read-only, secret leak, golden frames.
4. Write `docs/plugins/<name>.md`: what it shows, the least-privilege account to create at the source, the options
   table (`scripts/plugin-check --write-docs` fills it), what counts as a problem, the request rate.
   A plugin with a full-screen page (`page_scenes`) also adds the page's picture (made by `scripts/gfx-screenshots.py`,
   synthetic data only) at the top of its docs page and in `docs/gallery.md`, then runs `scripts/readme-pages.py --write`
   for the README (`tests/test_docs_pictures.py`).
   A new or changed graphics page or pixel box follows `docs/design/style-guide.md` (layout, type, colour, states,
   checklist; `tests/render/gfx/test_style.py`).
5. Register it (built-in table in `plugins/base.py` and `[project.entry-points."ttywall.plugins"]` in
   `pyproject.toml`, or ship it as a package with that entry point).
6. Run `scripts/plugin-check <name>` (with the venv's Python in a worktree) and the whole suite.

## Done means

- `scripts/plugin-check <name>` has no FAIL (items marked REVIEW are for a human), and the full suite passes.
- No secret or real address appears in code, tests, fixtures, docs, logs or commit messages.
- Public docs describe what you built; `docs/INTERFACES.md` and `CLAUDE.md` "Commands"/"Current state" stay true.
- A new plugin is listed only in `BUILTIN_PLUGINS` and the `pyproject.toml` entry points (one sorted entry per line; `scripts/plugin-check` lists only shared helper modules) and gets its `docs/plugins/<name>.md`; README/AGENTS/CLAUDE need no edit (`docs/plugins.md`, end).
- A changelog fragment `changelog.d/<issue>.<type>.md` describes it (`changelog.d/README.md`); `CHANGELOG.md` itself is not edited.
- You did not touch what was not yours: other modules' files, `ARCHITECTURE.private.md`, `.gitignore`.
