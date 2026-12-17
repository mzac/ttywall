# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Current state

Repo: `github.com/mzac/ttywall` (branch `main`). PoC core (M1, M2 client side, container, MQTT) is built; source plugins beyond `clock`/`selftest` are not. The design is `docs/architecture.md` (public; sections 1-10 and 12 of the original). The full original,
`ARCHITECTURE.private.md`, exists only on the owner's machine (git-ignored). If it's present, read its section 0
("Start here") before any work; it lists owner decisions D1-D13 that are **not to be reopened**,
the PoC scope, the repo layout to create (0.6) and milestones M0-M5 with acceptance tests (0.7).
Update this file with real build/test commands once `pyproject.toml` and the test suite exist.

## Public-repo rules (hard constraints)

- `ARCHITECTURE.private.md` contains **Appendix A, which is PRIVATE** (the owner's real network). Never commit
  it (it is in `.gitignore`; keep it there), and never copy anything from Appendix A into code, docs, tests, fixtures, commit
  messages or issues. The public copy is `docs/architecture.md` = sections 1-12 only, with the private tool's name replaced by
  "a private tool" and section 11 (owner questions) dropped.
- No real domains, hostnames, IPs, tailnet names, SSIDs or screenshots. Use `example.com`, `*.example.net`,
  `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`, `node1`, `ups-rack`.
- Git author/committer email must be `10270879+mzac@users.noreply.github.com` (set `git config user.email`
  before the first commit; check `git log --format=%ae` before pushing).
- The owner's private tool is not a code or design source: do not read, copy or paraphrase it.
- Every source plugin is **read-only** towards its source. The only writes: MQTT publishes to ttywall's own
  topics and ttywall's own ack/mute state. Never acknowledge in Icinga/LibreNMS, never change UniFi, HA, k8s, Talos.
- Secrets only via `*_file:` / `*_env:` config keys; never logged, rendered, or exposed in `/api/state` or
  metrics. Recorded API fixtures must be scrubbed by a script that fails closed on unknown patterns.

## Architecture (big picture)

One Python 3.13 asyncio process in a Kubernetes pod does all collecting and rendering; a Raspberry Pi only
pipes received bytes to `/dev/tty1`.

- **Plugins** (`src/ttywall/plugins/`): one asyncio task per configured instance, restarted with back-off.
  `run(ctx)` calls `ctx.publish(Snapshot(items, facts, partial))`; plugins never touch rendering or flashing.
  Severity mapping lives in the plugin. `AuthError` -> `auth_failed` (no fast retry); other exceptions ->
  `failed` with exponential back-off to 5 min. Each plugin declares `config_schema` (JSON Schema), `secrets`
  (names only) and named `widgets`. Discovery: built-ins, entry-point group `ttywall.plugins`, `plugin_dirs:`.
- **State store / problem model** (`core/`): Items (`source/kind/object` keys, severity ok|info|warn|crit|unknown),
  Facts, Source freshness. Problems = warn/crit items plus one synthetic `unknown` per stale/failed source.
  Ack is ttywall's own (ends on resolve, severity rise, or `ack_ttl`); `upstream_ack` counts as acked. Mute is
  global and timed. User `rules` (ignore/cap/raise/rename/`for:`) apply after the plugin. State persisted to
  `/data/state.json` (atomic replace); losing it must fail safe (problems flash again).
- **Renderer** (`render/`): own cell grid (flat arrays) + per-viewer differ to ANSI; **no TUI framework, no
  curses/terminfo**. Constraints come from the Linux framebuffer console (`TERM=linux`): 16 colours only, no
  blink (flashing = server redraws border cells at ≤1 Hz in two phases), 512-glyph font with ASCII fallbacks
  per glyph profile, absolute cursor addressing only (never newlines/scroll), autowrap off. Profiles: `linux`
  and `xterm`. Target 240x67; must not break at 160x45; widgets must render from 40x8. Renders are
  event-driven (coalesced to ≤10/s) and cached per (page, size, profile, phase). Full repaint on attach,
  resize, page change, every 5 min, and on client `R` frame.
- **Transport** (`transport/`): embedded `asyncssh` server (no sshd/shell). Public-key auth only; the key
  identifies the display. Refuse shell, exec, SFTP, forwarding, any subsystem but `ttywall`. Two modes:
  pty mode for humans (`ssh -t -p 2222 <display>@host`), framed mode (subsystem `ttywall`) for the Pi with
  frames `1 byte type + 4 byte BE length + payload`: `J` hello, `D` data, `H` heartbeat (2 s), `C` control,
  `S` status, `R` repaint. Client treats 10 s without a frame as disconnected.
- **Control** (`control/`): MQTT discovery for Home Assistant (conventions in docs/architecture.md 5.1: stable
  `unique_id`s, random-suffix client id — never fixed, retained availability/LWT) and HTTP `/livez`,
  `/readyz`, `/metrics`, read-only `/api/state`. Screen on/off logic belongs in HA automations, not ttywall (D13).
  A web settings page for alert/flash behaviour is in scope after the PoC (D12); the dashboard itself is never web (D2).
- **Pi client** (`pi/ttywall-tty`): single-file, **stdlib-only** Python 3, run by a systemd service bound to
  tty1; spawns `ssh -T -s ... ttywall`, writes `D` frames to the tty, handles blanking, draws its own
  "DISCONNECTED since HH:MM" screen.
- **Packaging**: Helm chart `charts/ttywall` + kustomize in `deploy/kubernetes`. 1 replica, `Recreate`;
  Pod Security `restricted`; ClusterRole read-only (CI must fail if any rule has `secrets`, `*` or a write verb);
  chart Secrets via `existingSecret` only (GitOps renderers can't `lookup`).

## Commands

Dev environment: `.venv/` (create with `python3 -m venv .venv && .venv/bin/pip install -e . pytest pytest-asyncio`).
`scripts/dev.sh` wraps the common tasks:

- `scripts/dev.sh keys` once: throwaway SSH keys + gitignored configs under `.dev/` (tracked dev configs hold placeholder keys; never commit real ones).
- `scripts/dev.sh test` = `.venv/bin/python -m pytest -q`. One test: `.venv/bin/python -m pytest -q tests/render/test_diff.py::test_name`.
  MQTT integration test runs only with `TTYWALL_TEST_MQTT=host:port` set (e.g. the compose mosquitto). Helm test skips without `helm`.
- `scripts/dev.sh run` (local server, 127.0.0.1:2222 SSH, :18080 HTTP), then `scripts/dev.sh view` to watch it (`q` quits, digits switch page, `a` acks).
- `scripts/dev.sh docker-build` / `up` / `down` / `logs`: container + mosquitto via `compose.yml` (host HTTP port 18080; 8080 is taken on the dev host).
- `scripts/ptycap.py` records an SSH session on a pty, reports bytes/s and replays the screen (`--replay linux --snap T`); `scripts/picheck.py` drives `pi/ttywall-tty` against compose (stop/pause recovery).
- Golden frames live in `tests/golden/`; regenerate only on intended visual changes.

Contracts between modules are in `docs/INTERFACES.md`; the SSH framed protocol in `docs/wire.md`.
