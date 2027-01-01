# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Current state

Repo: `github.com/mzac/ttywall` (branch `main`). The design is `docs/architecture.md`: read its section 0
(decisions D1-D25) before any work, section 9 for milestones and acceptance tests, and **section 18 for what
changes in the existing code, in order**. Decisions marked "O" there are the owner's and are not to be reopened.

Built (milestones of docs/architecture.md section 9; acceptance on real hardware, a real Home Assistant OS and a
real cluster is still open everywhere):

- PoC core: renderer (`render/`), state/problem model (`core/`), plugin runtime with `clock`/`selftest`, MQTT
  (`control/`), HTTP probes/metrics, container, compose, Helm chart.
- M6 settings store: `src/ttywall/settings/` (SQLite `ttywall.db`, origins file|ui, AES-256-GCM secrets, snapshot ->
  `Config`, `ttywall config` CLI), `ttywall.plugin_api`, runtime state in the DB.
- M7 web foundation: `src/ttywall/web/` (login, first-run `admin`/`admin` with forced change, scrypt users,
  server-side sessions, CSRF + cross-site checks, roles, audit, throttling, Jinja2 shell, `/api/v1`; authorisation
  model in docs/INTERFACES.md section 12).
- M8 display API: TLS listener (`web/tls.py`, self-signed, pin under Settings > Display connection), pairing + hashed API keys + WebSocket stream
  (`transport/pairing.py`, `displayws.py`, `web/api_displays.py`), the stdlib-only client `client/ttywall-tty` (wire
  v2), the generated installer (`client/install/install.sh.in`, `web/clientpack.py`, `scripts/build-installer.py`);
  SSH framed mode is gone, the pty viewer is optional/off by default.
- M9 three deployments: `entrypoint.py` (root drops to uid 10001 after fixing `/data`; CLIs started as root act as
  the data directory's owner), `hamode.py` (app mode: options file, Supervisor MQTT, ingress peer `172.30.32.2`),
  ingress sign-in in `web/auth.py`, the app entry `deploy/homeassistant/ttywall/` (also on branch `ttywall` of
  `mzac/ha-apps`, not merged), `.github/workflows/` (CI, multi-arch publish), compose/chart/`deploy/kubernetes`,
  docs `docs/home-assistant.md`, `docker.md`, `kubernetes.md`.
- M10 configuring in the web interface: `web/api_write.py` (sources with generated forms, write-only secrets, Test;
  alerts/rules/MQTT/general; display assignment and text mirror; YAML export/import with dry-run diff; history revert;
  `TTYWALL_CONFIG_READONLY`; file-managed objects answer 409 `managed_by_file`; web writes cannot add `_file`/`_env`
  secret references), extended alert policy in `core/state.py`/`config.py`, `admin_cli.py` (`ttywall users
  reset-password`, `ttywall secrets rekey`), `TTYWALL_ALLOWED_HOSTS` guards the default login.
- M11 dashboards, rotation, themes, fonts, schedules: `core/dashboards.py`, `core/schedules.py` (a boundary acts
  only if it is later than the property's last command; provenance in `Store._prov`), `render/themes.py` (dark16 +
  five built-in looks, custom palettes, theme roles incl. acked/flash A+B/bar/spark as slots 16-23 (`render.term` `V_*`, resolved by `render_page` unless the profile is a theme's, else by `themes.recolour`), `ESC ] P` on linux, OSC 4/104 on xterm), `web/api_layout.py` (CRUD +
  server-rendered previews), per-display dashboard/theme/font/schedules and MQTT entities, console font applied by
  the client with `setfont` (server waits 2 s for its `S` frame; the client remembers it in `<state dir>/font`);
  docs/INTERFACES.md section 15.
- M12 backup and restore: `settings/backup.py`, `web/api_backup.py` (Settings > Backup), `ttywall backup
  create|list|restore` (`backup_cli.py`); store writes stay on one locked connection (the 16.1 writer thread is
  deliberately not built, docs/INTERFACES.md 13.1).
- D26 graphics pages (option per display, text is the default and the fallback; docs/architecture.md D26,
  docs/display-device.md "Graphics mode", docs/wire.md section 5): `render/gfx/` (radar scene, tile differ, idx8z encoder;
  Pillow is a server dependency imported lazily, bundled DejaVu Sans Mono), `transport/gfxpump.py` (window of one picture,
  fps and bandwidth caps), client `Fb`/`Vt`/`Graphics` in `client/ttywall-tty`, display setting `mode`/`fps`/`bandwidth`
  + MQTT select + web command, page option `graphics`, metrics `ttywall_gfx_*`. The text mirror shows the page's text version
  (`Viewer.mirror_grid`). Not yet run on real hardware.
- Source plugins: the list is the generated index in `docs/plugins.md` (one page per plugin in
  `docs/plugins/<name>.md`; do not add a bullet here per plugin; `talos` runs `talosctl` with a fixed read
  allow-list), `examples/plugin-template/`, `AGENTS.md`, `scripts/plugin-check`; a plugin's `config_schema` holds only its own options (the
  runtime owns `plugins.base.RUNTIME_OPTIONS` and secret `_file`/`_env` references) and is checked on every settings
  write and at start (`validate_options`).

- M14 keyboard on the display (issue #86, D24): `core/keyboard.py` (key table, modes), `transport/keysession.py` (view state, dispatch, timers,
  layer), `render/overlays.py`, `canvas.row` + scroll in the shared widgets, `K` frame and `C {"keys"}` (docs/wire.md section 4), client key
  parser/VT lock/`tcflow`/`--view` keys, installer console-key hardening (`--keep-console-keys`), `displays.<id>.keyboard`, MQTT "Keyboard
  active"; docs/INTERFACES.md section 16, checklist for the device in docs/display-device.md. The SSH pty viewer has a keyboard mode per viewer key (#192, default `off` = view only).
- Client update tracking (#154 part 1): hello `sha256`/`build`, `core/clientver.py`, badge on the Displays page, MQTT "Update available", `ttywall_display_client_outdated` (INTERFACES 18); no pushing, signed updates wait for M13.
- Camera pictures, step 1 (issue #150, `docs/design/cameras.md`, docs/plugins/camera.md): true-colour encodings `rgb565z`/`xrgb8888z` (`render/gfx/truecolour.py`, client `Fb.blit_raw`), `core/cameras.py` `CameraHub` (on demand, memory only), plugin API 1.4 `Plugin.frames`/`check_config`, sources `camera` (snapshot + RTSP via ffmpeg, in the image), `protect`, `homeassistant` camera_proxy, camera pages `graphics: {scene: cameras}` (`render/gfx/cameras.py`). Step 2 (#149, docs/wire.md 5.5, INTERFACES 17.1): pixel boxes on text pages, `PixelBox`/`PixelEnv` in plugin API 1.4, `render/gfx/layer.py` `LayerScene`, `<source>.camera` box widget (`plugins/_camera.py`), client `Layer` (shadow + reblit after `D`). Not run on real hardware.
- Camera control: pick a camera on screen (Up/Down highlight, Enter full screen, Esc back; the camera shown holds rotation), camera command per display (display commands `camera` with optional seconds and `camera_clear`, MQTT select with `none` to clear, controller), per-camera options on camera pages (interval, fit, rotate, crop, sharpen, caption; entry as string or mapping), camera page form in the web page editor (pick, order, settings, Show on display), layout `custom` (`graphics.grid` + `at` per camera: boxes dragged and resized on a grid canvas in the editor, keyboard moves; overlap/outside checked on save and import; picking in reading order), `GET /api/v1/cameras` (names, kind, status only: no URL, no picture). Display client unchanged. Not run on real hardware.
- Camera control (#150 follow-up): per-camera settings (`core/camentry.py`: interval, fit, rotate, crop, sharpen, caption), picking on the screen (Up/Down highlight, Enter full screen, Esc back; `CamView` in `transport/keysession.py`, `CameraScene.set_view`), the `camera`/`camera_clear` command (`core/camctl.py`, `ViewerRegistry.command_camera`, API, MQTT select "Camera"); docs/plugins/camera.md.
- Pixel clock (#157): the `clock` box is a pixel box on graphics displays (`render/gfx/clockface.py`, `style: digital|analog`, `pixels: auto|off`, theme colours via `_layer_env`); text displays, mirror and `/view` keep the text clock.
- Custom keys (#155): `keys:` on dashboards and `displays.<id>.keyboard.keys` (display wins per key), validated in `build_config` against the key table, F2-F4/F6-F12 in the client key set, key tables in the web editors (INTERFACES 16.y).
- Studio clock (#164) and source `ntp` (#165): graphics scene `clock` (`render/gfx/studioclock.py`, options `core/clockopts.py`, lamps `core/lamps.py`, text version `render/studiotext.py`, INTERFACES 19; true colour, fluid sub-second tick fade, per-slot sprites, colours per part with presets) and the SNTP source (`plugins/ntp.py`, `_sntp.py`, docs/plugins/ntp.md; fact `lock` for the clock's lamps). Clock form in the page editor (`web/static/clockpage.js`, colour pickers, picture via `POST /api/v1/pages/clock-preview`). Not run on real hardware.
- Source pages (#742, INTERFACES 30, design notes for #743-#746 in `docs/design/new-graphics.md`): full-screen graphics scenes of one source (`core/pagescenes.py` `PAGE_SCENES`, shared parts `render/gfx/pagekit.py`); first one `scene: transit` (departure board) and the `transit.board` pixel box; `scene: energy` (#743: `render/gfx/energy.py`, `render/energymodel.py`, two days of 5-minute means in the plugin state from `plugins/_energy_day.py`) and the `energy.flow` pixel box; `scene: starlink` (#746) and the `starlink.status` pixel box. Not run on real hardware.
- Core `value` widget (#158): big numbers from any source's facts or items (`render/valuewidget.py`, thresholds, bar, trend, tiles; options checked by `core/pageoptions.py`).
- Message board (#130, docs/messages.md, INTERFACES 20): `core/messages.py` (`MessageBoard` in `Store.messages`, saved in the runtime state; text/title/severity/ttl|until/target all|display|dashboard/flash, limits, rate limit per origin), controller `post_message`, `web/api_messages.py` (`/api/v1/messages`, Messages page), MQTT text entities + Clear button, banner under the header (`render/messages.py`, `HeaderInfo.banner`/`messages`, `ViewerRegistry._messages`; radar/camera scenes `set_banner`), core `messages` widget, `displays.<id>.messages` banner|widget-only|off, dismiss with `x`/Esc (local to the display; `x` is now a built-in key) or a page change by key. Not run on real hardware.
- Timers (#105): `core/timers.py` (engine: countdowns with daily/weekly repeat, timers, stopwatches, quick timers; END times kept in the runtime state), source `timer` (`plugins/timer.py`, widgets `big`/`list`/`tile`, optional finished/last-minutes items), Home Assistant `timer.*` and timestamps as read-only rows (`from:`), MQTT entities per timer + quick timer + finished event, `controller.timer_command`/`quick_timer`, `/api/v1/timers` + Timers page, keys `s`/`p`/`c`/`+` in a timer box's details (operate); docs/plugins/timer.md, INTERFACES 21.
- Source `mqtt_topic` (#107): read-only subscriber (`plugins/mqtt_topic.py`, minimal MQTT 3.1.1 client `plugins/_mqtt.py` that cannot publish), JSON path/regex/scale, thresholds and value tables to severity, wildcards, stale; no `host` = the server's own broker (`plugins.base.inherit_server_mqtt`, `Scheduler.server_mqtt`, restarted when the MQTT settings change); docs/plugins/mqtt_topic.md.
- Source `weatherflow` (#156): Tempest/AIR+SKY stations from the hub's UDP broadcasts (`plugins/weatherflow.py`, listen-only socket and parser in `plugins/_tempest.py`; derived sea-level pressure, 3 h trend, feels like, rain today in the runtime state), widgets `now`/`wind`/`history`/`station`, chart value `hostNetwork`, optional `50222/udp` app port; docs/plugins/weatherflow.md.
- Source `weather` (#123): Open-Meteo current/hourly/daily (`plugins/weather.py`, widgets `current`/`hourly`/`daily`, facts for value widgets, place = write-only secret `location`, `parse_location` in `_common`), optional NWS, Environment Canada or MeteoAlarm alerts (#844); docs/plugins/weather.md.
- Source `zabbix` (#112): problems and host availability over JSON-RPC (`plugins/zabbix.py`; POST only for methods in an allow-list of reads, `user.login` only without an API token; severity 0-5 mapped, acknowledged/maintenance -> upstream_ack, filters for groups/tags/minimum severity; widgets `problems`, `hosts`); docs/plugins/zabbix.md.
- Source `calendar` (#51, first part): ICS feed URL as a secret, RRULE/EXDATE/all-day/VTIMEZONE through `icalendar` + `recurring-ical-events` (only imported by `plugins/_ical.py`), widgets `agenda`/`next`/`today`, `busy_only`, keyword -> info (`plugins/calendar_ics.py`, docs/plugins/calendar.md). CalDAV, Google API, HA `calendar.*` not built.
- External plugins (#66): sources `exec` (a command printing snapshot JSON per line; off unless `TTYWALL_ALLOW_EXEC=1`; no shell, empty environment, killed on timeout/stop; docs/plugins/exec.md) and `http_snapshot`, `docs/snapshot.schema.json` generated from the dataclasses (`scripts/snapshot-schema.py`, `plugins/_snapshot.py` validates untrusted input), generic `table` widget.
- Source `github` (#95): issues, pull requests and Actions runs, read-only (`plugins/github.py`, shared ticketing base `plugins/_tickets.py` for #94: queue lines, priority from labels, privacy modes, widgets `tickets`/`queues`/`runs`); docs/plugins/github.md.
- Source `logql` (#116): Loki, read-only GET (`plugins/logql.py`, reuses the promql row model): LogQL instant metric queries with thresholds, log line tail (memory only, cleaned text), optional ruler alerts, bearer/basic/`X-Scope-OrgID`; widgets `lines`/`alerts` plus the promql ones; docs/plugins/logql.md.
- Source `jira` (#97): Jira Cloud (email + API token, `/rest/api/3/search/jql` with `nextPageToken`) and Data Center (PAT, `/rest/api/2/search`), JQL queues on the ticketing base, JSM SLA custom fields (`Ticket.sla`, severities `sla_breached`/`sla_risk`); `plugins/jira.py`, docs/plugins/jira.md.
- Source `servicenow` (#96): Table + Aggregate API GET only (closed allow-list, only POST is the OAuth token), basic or OAuth client credentials, queues with `table=` on the ticketing base (`Queue.table`), optional `task_sla`; `plugins/servicenow.py`, docs/plugins/servicenow.md.
- Source `hazards` (#124): USGS earthquakes (magnitude/radius around the private `location` secret, distance rounded, never a position) and NOAA SWPC Kp/scales/alerts, thresholds opt-in (`plugins/hazards.py`, docs/plugins/hazards.md); region map and GDACS not built.
- Source `mikrotik` (#110): RouterOS 7 REST, GET only (`plugins/mikrotik.py`): CPU/memory, temperature/voltage, interface down/flapping (from the `link-downs` counter) and traffic rates, BGP sessions, OSPF neighbours, DHCP lease count; widgets `health`/`interfaces`/`routing`; docs/plugins/mikrotik.md.
- Screensavers (#89, docs/screensavers.md, INTERFACES 25): `core/screensaver.py`, `render/savers.py` (rain, starfield, wireframe, flyby, bounce, life, pipes, fire, plasma, maze, aquarium, clock, fireworks, snow, boids; fire and plasma are heavy), `ViewerRegistry._screensaver`; per display `screensaver: {style, after, fps, max_kbytes}` (off by default), schedule property, MQTT select, API command; a problem, message or key ends it. In graphics mode all built-in styles but fire and plasma are drawn by the client itself (#793, D27, docs/wire.md 2.5a: `C {"saver"}`, `LocalSaver` in `client/ttywall-tty`); option `speed`; external savers may have options (`options_schema`, plugin API 1.17); `scripts/saver-bench.py` times the pixel savers. Not run on real hardware.
- MCP endpoint (#274, docs/mcp.md, INTERFACES 33): `/mcp` on the web server (`web/mcp.py`, tools in `web/mcp_tools.py`), off by default (`general.mcp`), API tokens only, tools by token scope, actions run the `/api/v1` handlers (actor `mcp:<token>`), configuration changes in two calls (preview in a rolled-back transaction, then apply), no secrets.

Not built: M13 signed images/installer (OIDC sign-in `web/oidc.py`, #62, and the trusted proxy header are built), S3 plugins, M0
(device bring-up). Released: 1.1.0 (image `ghcr.io/mzac/ttywall`, since 1.1.0 also the chart `oci://ghcr.io/mzac/charts/ttywall` (Chart.yaml version/appVersion must equal the tag), GitHub release with the installer, the app in mzac/ha-apps); `main` is protected, changes go through PRs.
"Commands" below and `docs/INTERFACES.md` describe the code as it is; `docs/wire.md` covers protocol v2.

`ARCHITECTURE.private.md` (the owner's original, git-ignored, only on the owner's machine) is superseded by
`docs/architecture.md` where they differ; its Appendix A is private (rules below).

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

## Architecture (big picture)

Target design (docs/architecture.md). One Python asyncio process (3.13+, the image runs 3.15) in ONE container does all collecting and
rendering; the same image runs as a Home Assistant app, in Docker, or on Kubernetes (amd64 + aarch64, 1 replica).
A display device (Raspberry Pi, mini PC, any Linux console) only writes received bytes to its tty.

- **Plugins** (`src/ttywall/plugins/`): one asyncio task per configured instance, restarted with back-off.
  `run(ctx)` calls `ctx.publish(Snapshot(items, facts, partial))`; plugins never touch rendering or flashing.
  Severity mapping lives in the plugin. `AuthError` -> `auth_failed` (no fast retry); other exceptions ->
  `failed` with exponential back-off to 5 min. The public contract is `ttywall.plugin_api` (versioned:
  `API_VERSION`, plugins declare `api = 1`; section 3.4); `config_schema` also generates the web form, `secrets`
  lists write-only fields. Discovery: built-ins, entry-point group `ttywall.plugins`, `TTYWALL_PLUGIN_DIRS`.
- **State store / problem model** (`core/`): Items (`source/kind/object` keys, severity ok|info|warn|crit|unknown),
  Facts, Source freshness. Problems = warn/crit items plus one synthetic `unknown` per stale/failed source.
  Ack is ttywall's own (ends on resolve, severity rise, or `ack_ttl`); `upstream_ack` counts as acked. Mute is
  global and timed. User `rules` (ignore/cap/raise/rename/`for:`) apply after the plugin. Losing runtime state
  must fail safe (problems flash again).
- **Settings store** (`settings/`, SQLite `/data/ttywall.db`, stdlib `sqlite3`, no ORM): all application
  settings, users, sessions, displays (API key hashes), secrets (AES-256-GCM, master key from
  `TTYWALL_SECRET_KEY[_FILE]` or `/data/secret.key`), runtime state, history, audit. The YAML file is an optional
  bootstrap: objects it declares have origin `file`, win, and are locked in the web interface. The store builds
  the typed `Config` snapshot the rest of the code runs on (built, M6).
- **Renderer** (`render/`): own cell grid (flat arrays) + per-viewer differ to ANSI; **no TUI framework, no
  curses/terminfo**. Constraints come from the Linux framebuffer console (`TERM=linux`): 16 colours only, no
  blink (flashing = server redraws border cells at ≤1 Hz in two phases), 512-glyph font with ASCII fallbacks
  per glyph profile, absolute cursor addressing only (never newlines/scroll), autowrap off. Profiles: `linux`
  and `xterm`. Target 240x67; must not break at 160x45; widgets must render from 40x8. Renders are
  event-driven (coalesced to ≤10/s) and cached per (page, size, profile, theme, phase). Full repaint on attach,
  resize, page change, every 5 min, and on client `R` frame. Text from sources is untrusted: only printable
  codepoints reach the grid.
- **Transport** (`transport/`): target = display API in the web app: pairing (`/api/v1/pair/*`), one API key per
  display (stored hashed), WebSocket `/api/v1/display/ws` with binary frames `1 byte type + payload`: `J` hello,
  `D` data, `H` heartbeat (2 s), `C` control (closed set: screen, identify, reconnect, name, font, rekey, pin),
  `S` status, `R` repaint. TLS required for displays (self-signed cert pinned at pairing, or public cert via
  proxy). Client treats 10 s without a frame as disconnected. SSH (`asyncssh`) is only an optional pty
  viewer (off unless `server.ssh.listen`; keys in the `viewer_keys` table). Built (M8).
- **Web** (`web/`, aiohttp + Jinja2, no front-end build): web interface for all configuration and
  control (it never renders widgets itself: D2; it shows the server's cells as a text mirror and, D25, in a read-only browser view `/view`), REST `/api/v1`, login (local users with scrypt,
  setup token, server-side sessions, CSRF; HA ingress identity in app mode; optional OIDC (`web/oidc.py`) / trusted proxy header).
  `/livez`, `/readyz`, `/metrics` stay unauthenticated.
- **Control** (`control/`): MQTT discovery for Home Assistant (conventions in docs/architecture.md 5.1: stable
  `unique_id`s, random-suffix client id — never fixed, retained availability/LWT). Commands from MQTT, web, API
  and time schedules go through one controller; a schedule acts only at its start/end, in between the latest
  command wins (17.5). Presence and "critical wakes the screen" stay in HA automations (D13).
- **Display client** (`client/ttywall-tty`): single-file, **stdlib-only** Python (3.9+), run by a
  systemd service bound to tty1; own minimal WebSocket client over TLS with a SHA-256 pin, pairing with a code on the
  console, `--view` mode; writes `D` frames to the tty, handles blanking and `setfont`, draws its own
  "DISCONNECTED since HH:MM" screen. One generated installer script (`ttywall-client-install.sh`:
  install/upgrade/pair/status/uninstall, `--root`/`--dry-run`, manifest in the root-only
  `/var/lib/ttywall-install`; nothing in the `ttywall` user's state directory is trusted by root). The server cannot run
  commands on a client; it can offer a new client, which the device decides on and verifies (#279, D28; off by
  default). Docs: `docs/display-device.md`.
- **Packaging**: one image, no `USER` (entrypoint drops root to uid 10001; runs as-is when started non-root).
  Helm chart `charts/ttywall` + kustomize in `deploy/kubernetes`: 1 replica, `Recreate`; Pod Security
  `restricted`; ClusterRole read-only (CI must fail if any rule has `secrets`, `*` or a write verb); chart
  Secrets via `existingSecret` only (GitOps renderers can't `lookup`). HA app entry lives in the owner's app
  repository (`image:` + options; `/data/options.json`, ingress, Supervisor MQTT).
- **Docs for plugin authors and AI agents** (section 19): `AGENTS.md`, `docs/plugins.md` (generated parts come
  from `ttywall.plugin_api` and each `config_schema`), `examples/plugin-template/`, `scripts/plugin-check`.

## Commands

Dev environment: `.venv/` (create with `python3 -m venv .venv && .venv/bin/pip install -e . pytest pytest-asyncio`).
`scripts/dev.sh` wraps the common tasks:

- `scripts/dev.sh test` = `.venv/bin/python -m pytest -q`. One test: `.venv/bin/python -m pytest -q tests/render/test_diff.py::test_name`.
  MQTT integration test runs only with `TTYWALL_TEST_MQTT=host:port` set (e.g. the compose mosquitto). Helm test skips without `helm`.
- `scripts/dev.sh run` (local server: :18080 HTTP, :18443 TLS for displays, data in `.dev/data`), then `scripts/dev.sh view` (`client/ttywall-tty --view`, a throwaway key made with `ttywall config display add`).
- `scripts/dev.sh docker-build` / `up` / `down` / `logs`: container + mosquitto via `compose.yml` + `deploy/dev/compose.dev.yml` (+ your git-ignored `compose.override.yml`; the demo content in `deploy/dev/demo.yaml` is imported once on `up` (marker `/data/.demo-imported`) as editable ui objects, the dev bootstrap file holds only `server:`; `compose.yml` itself is the production-style file, ports on 127.0.0.1:8080/8443, key and admin password from `TTYWALL_SECRET_KEY` / `TTYWALL_ADMIN_PASSWORD`). Chart tests render with `helm` when on PATH (`alpine/helm` via docker works as a shim); `kustomize build deploy/kubernetes` is checked in CI. `COMPOSE=1 scripts/dev.sh view` watches the compose stack's stream (display key made inside the container; `URL=https://127.0.0.1:PORT` if a local override publishes another port).
- `scripts/ptycap.py` records an SSH viewer session on a pty, reports bytes/s and replays the screen (`--replay linux --snap T`); `scripts/picheck.py` drives `client/ttywall-tty` against compose (stop/pause recovery). `scripts/build-installer.py [--out DIR]` builds `ttywall-client-install.sh` (+ `SHA256SUMS`); the server serves the same bytes at `/client/install.sh`. Installer tests run under `--root` without root (`tests/installer/`); client + server end to end in `tests/client/`.
- `ttywall backup [--data-dir D] create [--with-keys|--passphrase-env V|--passphrase-file F] [-o FILE] | list | restore [--check] FILE`: backups in `<data dir>/backups` (`restore` only with the server stopped: it refuses while another process has the database open; exit 1 = archive refused or database in use, 2 = usage/IO). A restore done in the web interface makes the server exit with status 75 after staging, so the platform restarts it (in the Home Assistant app it re-executes itself instead: the Supervisor restarts an exited app only with its watchdog on).
- `ttywall config [--data-dir D] get|set|delete|import|export|history|secret ...` edits the settings database (server picks changes up within 2 s); secret values come from stdin / `--from-env` / `--from-file`, never argv. Data dir: `--data-dir`, `$TTYWALL_DATA_DIR`, dir of `server.state_file`, else `/data`, else in-memory. Master key: `$TTYWALL_SECRET_KEY[_FILE]` else `<data dir>/secret.key`.
- `ttywall users add <name> [--role admin|viewer] [--force-change]`, `ttywall users list`, `ttywall users reset-password <name> [--force-change] [--enable]` `ttywall tokens create <name> [--scope read|control|admin] [--expires-days N] | list | revoke <id|name>` (the token is printed once) and `ttywall secrets rekey [--generate] [--drop-undecryptable]` (`admin_cli.py`) work on the database directly; values from a prompt, stdin, `--from-env` or `--from-file`. Users can also be added in the web interface (Settings > Users) or with `POST /api/v1/users`. Started as root, `config`/`users`/`secrets`/`backup` import their module first and then switch to the data directory's owner.
- Web interface: `http://127.0.0.1:18080/` (HTTP port of the dev server). First run signs in as `admin`/`admin` and forces a new password; `TTYWALL_ADMIN_PASSWORD[_FILE]` presets it. `/api/state` and `/api/v1/*` answer 401 without a session or token (`tests/web/`).
- Browser tests: `tests/e2e/` (Playwright from the venv driving `/usr/bin/chromium`, skipped without it) start a real server on ephemeral ports and click through the web pages at 1280x800 and 390x844; `TTYWALL_E2E_SCREENS=.dev/screens/<milestone>` keeps the screenshots.
- Golden frames live in `tests/golden/` (dashboard) and `tests/plugins/golden/` (plugin widgets); regenerate only on intended visual changes (`UPDATE_GOLDEN=1`).
- Pictures (all of them in `docs/gallery.md`; the README grid of every graphics page is generated from it, `scripts/readme-pages.py --write`): `scripts/screenshots.py [--out DIR]` regenerates the text-screen and web-interface `*.png` in `docs/images/` from a throwaway server with fake sources (Playwright + `/usr/bin/chromium`, synthetic data only). `scripts/gfx-screenshots.py` renders the graphics `*.webp` (full pages, boxes, screensavers) and the `web/static/preview-<scene>.webp` thumbnails from synthetic data and the CC0 photos in `docs/images/src` (credits in `docs/images/CREDITS.md`). A new graphics page adds its picture and gallery entry and runs `scripts/readme-pages.py --write` in the same PR (`tests/test_docs_pictures.py`).
- Changelog: never edit `CHANGELOG.md` in a PR; add `changelog.d/<issue>.<type>.md` (type added|changed|deprecated|removed|fixed|security; PR number if no issue; `changelog.d/README.md`). `scripts/changelog.py check|preview|release X.Y.Z` (release writes them into CHANGELOG.md and deletes them; part of the release steps). `tests/test_changelog_fragments.py` validates the fragments.
- `scripts/plugin-check <name>` runs the plugin checklist (19.3); `--template` checks the template, `--all` the docs pages, `--write-docs` regenerates the generated parts of `docs/plugins.md` and `docs/plugins/<name>.md`. Plugin tests: `tests/plugins/` (fake servers in `fakes/`, synthetic `fixtures/`, `harness.py`); `AGENTS.md` carries the same public-repo rules as this file (`tests/test_docs_rules.py` keeps them identical).

Contracts between modules (as built) are in `docs/INTERFACES.md`; the display protocol (v2, WebSocket; v1 SSH is removed) in `docs/wire.md`.
