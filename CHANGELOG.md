# Changelog

All notable changes to ttywall are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).
Versions are the image tags (`ghcr.io/mzac/ttywall:X.Y.Z`); the Home Assistant app's `version` follows them.
Changes not yet released are also in [`changelog.d/`](changelog.d/): one file per pull request, collected here at release time
(`scripts/changelog.py preview` shows them together).

## [Unreleased]

### Added
- Box option `collapse: auto` (off by default): a box with nothing to show (no open problem, source healthy) shrinks to one line and its rows go to the box above or below it in the same column; #161 (a page-editor field is not built: set it in the box options JSON).
- Theme roles `acked`, `flash_a`/`flash_a_bg`, `flash_b`/`flash_b_bg`, `bar`, `bar_empty` and `spark` (docs/architecture.md 17.3), editable on the Themes page; the built-in looks are unchanged except that the monochrome and colour-blind themes draw acknowledged borders in their own colour.
- About: where each plugin came from, data directory usage and the last 200 log lines (redacted), `GET /api/v1/system/log` (admin); Status warns while plaintext displays are allowed (part of #71).
- The Helm chart is published on release tags as `oci://ghcr.io/mzac/charts/ttywall` (`helm install ttywall oci://ghcr.io/mzac/charts/ttywall --version X.Y.Z`); the publish workflow fails if `Chart.yaml` version or appVersion differ from the tag.
- Settings database: `PRAGMA quick_check` at start with an error naming the newest backup in `<data dir>/backups`; a warning at start when the data directory is on NFS/SMB/CIFS.
- Core `qr` widget: a QR code for a Wi-Fi network (password from `password_file`/`password_env`), link, text or contact; built-in encoder, half blocks (#132).
- Core `note` widget: static multi-line text in a box (align, colour, big digits for numbers); part of #131 (`template` not built).
- `docs/security.md`: security notes for operators (master key, first start, displays and TLS, metrics, SSH viewer, app mode, backups).
- Helm chart: optional Gateway API `HTTPRoute` (`httpRoute.*`, off by default) as an alternative to the Ingress.
- Sources page: filter chips (All / Problems / Disabled / File-managed, with counts, kept in the URL hash) and a "Sort by" select on phones.
- The text mirror and `/view?display=` say `CAMERA: <name> (until HH:MM)` while a camera command is active (name only, no picture); `GET /api/v1/displays/<id>/screen` has `camera`.
- Detailed radar map: build progress at INFO every few tiles and a per-tile checkpoint (`<key>.partial`) a restart resumes from.
- `/metrics`: the series `ttywall_config_revision`, `ttywall_auth_failures_total{kind}`, `ttywall_pairing_requests`, `ttywall_backup_last_success_timestamp_seconds` and `ttywall_secrets_undecryptable`; an optional bearer token for `/metrics` (Settings > General, stored encrypted, open by default; `/livez` and `/readyz` stay open); chart alert `TtywallBackupStale` (`prometheusRule.backupMaxAgeSeconds`).
- Radar page option `look: atc|tracker|phosphor` (default `atc`) and `colour_by: altitude|none`. `atc`: dark blue scope, aircraft as an
  open square with a centre dot (grey diamond on the ground), data block `340↓45 A320` (level in hundreds, trend, speed in tens, type),
  cyan selection. `tracker`: plane icons with a dark outline coloured by altitude band (eight bands, a colour key at the bottom left, a
  colour chip per list row; the key sits clear of the bearing labels, under the list on the round scope, and is left out on a scope too
  narrow for it), callsign and history dots in the band colour, data block `FL350↑ 480kt` (metric `9800m 890km/h`), white selection. `phosphor`: the
  earlier green scope with the sweep. An emergency squawk is drawn in inverse video (callsign and code on a red bar) on atc and tracker.
  The beam and afterglow exist only on phosphor: atc and tracker never sweep and cost what `sweep: false` costs, the `s` key says
  `sweep: phosphor look only`. Each look is one 256-colour palette, so the display client and the wire format are unchanged.
  `docs/plugins/adsb.md` has a table of the looks.
- Radar page option `scope: round|square` (default `square`). The square scope is the whole area left of a narrow panel: the map,
  the range rings (to the corners, clipped) and the aircraft fill the rectangle (1657 x 1080 at 1920 x 1080 instead of a
  1080 px circle), with bearing ticks and labels along the edges. `round` keeps the circular scope and its wide panel.

### Changed
- Home Assistant: camera names (captions) come from the registries already loaded (the name Home Assistant shows, device name included); `get_states` is read only when the registry cannot be read.
- Radar `detailed` map: the sea is filled (assembled from the coastline, water on its right; only when the coastline closes
  properly, else it stays a line, so land is never flooded), the islands of lakes are land, and the static map layer is
  drawn at twice the size and averaged down, so lines and fill edges are anti-aliased (no new colours: the in-between
  levels are ramp levels; nothing changes per frame, the display client and wire format are unchanged). The cached
  extract is downloaded once more (cache format 4).
- Radar default look is `atc` (was the green phosphor scope with a sweep): a radar page without `look` now shows the atc look and
  no longer sweeps. Pages that must stay as they were set `look: phosphor`. The `data` option has no default any more: each look has
  its own block (`data: plain` and `data: atc` still force one). The README radar picture is the new default.
- Radar panel next to a square scope is condensed: 263 px at 1920 (206 px at 1280) instead of 840, two header lines (TRK, RNG,
  FAR, MSG/S and the counts) and five columns FLIGHT, TYPE, FL with a climb/descent arrow, GS and distance (the bearing is
  gone); selected and emergency rows are bars (the emergency row is pinned to the top and shows the squawk). Pages that
  must stay as they were set `scope: round`. No change to the display client or the wire format.
- Radar: aircraft stand out from the map. The map is held to the dimmest levels of the ramp, icons are brighter (also with the sweep
  off), each aircraft shows up to six fading history dots (newest brightest) instead of a trail line, a one-minute speed vector
  (at most a third of the radius) replaces the short heading leader, data-block text has a dark halo, an emergency squawk (7500/7600/7700) draws a ring that flashes
  at 1 Hz (text never flashes) and its row is pinned to the top of the list. The highlighted
  (selected and emergency) callsigns no longer lose their top pixel row. No change to the display client or the wire format.
- Radar `map: detailed` no more small artifacts: water and built-up areas are drawn as fills only (no outlines), water needs 60 px²
  and a thickness of 2 px at the zoom drawn, closed shapes under 9 px, loose lines under 14 px and runways under 7 px are dropped,
  helipads are never drawn, canals are their own layer (15 km), ways are joined end to end before they are simplified so the size
  cuts apply to the road, new reaches (streets 8 km, secondary roads 30 km, built-up areas 25 km, railways 60 km, primary roads
  80 km, taxiways and aprons 15 km), about 22 place names a picture (cities in capitals, towns to 60 km, villages and suburbs to
  12 km). The rings of one water or built-up area are closed within that area, so two lakes that share a shore are both
  filled; past the water reach the bundled lakes stay lines at the river level. The cache file format is v3: each area is downloaded once more after the upgrade and the old files are removed.

### Fixed
- Camera MQTT select: a camera named `none` is offered as `none (<source>)`, so it no longer clashes with the clear option.
- Deleting a display drops its runtime state, provenance and metric series (including the key counter).
- Radar `detailed` map: the large lakes that OpenStreetMap stores as multipolygon relations (IJsselmeer, Markermeer and the like)
  were never drawn: the query asked for relations without their members. They are asked for with `out body geom` now (in a
  block of their own, so the ways do not grow); the cached extract is downloaded once more anyway (format 4).

## [1.0.0] - 2026-12-18

The first public release: the repository, the multi-arch image and the Home Assistant app.

### Added
- Message board (#130, docs/messages.md): short messages with title, severity, lifetime (`ttl` or `until`), target (all, a display,
  a dashboard) and optional flashing, posted from the web interface (Messages page), `/api/v1/messages` or MQTT (text entity on the
  server and per display, Clear button), kept across restarts. Shown as a banner under the header on text pages and as a bar on the
  radar, camera and studio clock pictures, or in the `messages` widget; `displays.<id>.messages` banner|widget-only|off; `x` (or Esc
  while a banner shows) dismisses it on that display. `x` is now a built-in key and cannot be a custom key.
- Source plugin `timer` (#105, docs/plugins/timer.md): countdowns (to a moment, daily/weekly repeat), timers and stopwatches whose end
  times survive a restart, quick timers, widgets `timer.big`/`list`/`tile`, Home Assistant `timer.*`/`input_datetime`/timestamp
  entities as read-only rows; MQTT entities per timer and a finished event, `/api/v1/timers` and a Timers page, keys `s`/`p`/`c`/`+`
  in a timer box's details (operate mode).
- Studio clock (#164): graphics scene `clock` (`graphics: {scene: clock}`): a full-screen broadcast-style clock with a ring of 60 radial LED ticks for the seconds (elapsed ticks lit, the leading one fades in over its second, the ring sweeps clear at the top of the minute), twelve hour markers, big slanted seven-segment `HH:MM` with a softly breathing colon, small seconds digits, date, up to four zones, up to four indicator lamps read from facts or items of any source (e.g. `NTP LOCK` from the ntp source's `lock`), an optional countdown, round or square face, an analog variant with a sweeping second hand, `seconds: ring|hand|off`. Colours per part (`digits`, `seconds_ring`, `hour_markers`, `seconds_digits`, `unlit`, `background`, names or `#rrggbb`) over the presets red, amber, green, blue and white; `ghost` shows the unlit segments. A clock form in the page editor (New clock page: style, face, preset, a colour picker per part, a picture of the clock). About 10 kB/s (RGB565) at 1080p and 10 fps. Text displays, the mirror and `/view` show a generated text version (big digits, seconds bar, lamps as coloured labels).
- Source plugin `ntp` (#165): SNTP client queries (UDP 123, IPv4 and IPv6, stdlib only) of listed time servers: offset and delay from the four timestamps, stratum, reference id (ASCII for stratum 1, upstream address otherwise), root delay and dispersion, leap indicator, jitter and history; problems for unreachable, unsynchronised, offset above `warn_ms`/`crit_ms`, stratum above the expected one, leap second pending; kiss-o'-death (`RATE`, `DENY`, `RSTR`) honoured with back-off, interval never below 16 s with jitter; an optional check of ttywall's own clock against the servers' median; fact `lock` (`locked`/`free-run`/`unknown`) for clocks; widgets `list` and `summary`. Read-only, no secrets.
- Graphics radar: flight selection (up/down through the list), bright ring, full label, brighter trail and reversed list row; Enter follows the flight at a close range, Esc clears; Shift+arrows (`sleft sright sup sdown`) and PgUp/PgDn pan, Left/Right pan (the arrows no longer pan vertically).
- Clock: 12-hour time (#141). Source option `hour_format` (`24h` default, `12h`), overridable per clock box (`inherit`/`24h`/`12h`);
  hours 1-12 without a leading zero, right-aligned in the big digits, plain `AM`/`PM` (no locale) beside the digits or under them.
  Facts `time_24`, `time_12`, `ampm` are always present. `general.time_format` (Settings > General) sets the header clock and the
  footer's "MUTED until".
- Console font preview (#146): Display settings > Console font shows a sample dashboard in the selected font at 1:1 or 2:1, the grid
  it gives at 1920x1080 and 1280x720, and "Compare all fonts" (`GET /api/v1/fonts/<name>/preview.png?theme=`, read scope, cached).
  The console-setup Terminus fonts (`Uni2-Terminus*`, Terminus Font, OFL-1.1, licence shipped) are bundled and drawn from their own
  bitmaps, with the glyphs the client patches in; other fonts are an approximation with DejaVu Sans Mono, labelled as such.
- Source plugin `ping` (#106): reachability, round trip (average, min, max, jitter), loss and history of listed hosts, by ICMP echo on unprivileged datagram sockets (IPv4 and IPv6; `net.ipv4.ping_group_range`, documented for Docker, Kubernetes, HA) with a clear fallback to TCP connect where ICMP is not permitted; ok/warn/crit by latency and loss, down after N failed polls; widgets `list`, `summary`, `tiles`, `problems`. Read-only, no secrets.
- Kubernetes source (#139): `node_usage` widget (also `nodes` with `long: true`: CPU, memory, disk, network rate, uptime as bars), `pods_unhealthy`, `top_pods`
  and `pods_summary` widgets, summary additions (workloads per kind, PVCs, cluster CPU/memory); new pod problems (Failed/Evicted, not Ready,
  Terminating, restart threshold) with namespace filters. CPU/memory come from `metrics.k8s.io` and disk/network/uptime from the kubelet
  summary (`nodes/proxy` get, opt-in: source option `kubelet_stats` and chart value `rbac.kubeletStats`, both off by default, because
  that permission reaches the whole kubelet API, exec included); a 403/404 hides the columns and the widget says what is missing.
- Graphics pages (D26, #137, #103), an option per display, never the default: a display set to mode `graphics` whose client
  has a framebuffer shows a page with a `graphics` option as pixels (first: the ADS-B radar scope with beam, phosphor
  afterglow and data blocks), streamed by the server as changed rectangles (wire frames `G`, `P`, `A`; docs/wire.md
  section 5) and copied into `/dev/fb0` by the stdlib-only client. Text stays the default and the fallback (browser view,
  text mirror, pty viewer, displays without a framebuffer, a server without Pillow). Per display: mode, fps (default 15)
  and a bandwidth cap (default 500 kB/s; about 38 GB a day at 15 fps while the radar shows); MQTT select "Display mode";
  metrics `ttywall_gfx_*`. Pillow becomes a server dependency (imported lazily) and DejaVu Sans Mono is bundled with its
  licence. Page changes paint the next text page first and then leave graphics, so there is no black frame. The
  picture's alert border follows the flash policy like text pages; VT switching keeps working while a picture shows
  (`VT_PROCESS`), and a guard process returns the console to text even after `kill -9` of the client.
- Source plugin `adsb` (#103, steps 1 and 2 in progress): aircraft from a local readsb/dump1090-fa/tar1090 `aircraft.json` as facts (no
  latitude or longitude is ever published: positions become km east/north of the receiver on arrival), `list` and `stats` widgets,
  receiver and FR24 feeder health, emergency squawks (warn by default). `render/raster.py` `PixelCanvas`: vector drawing
  (Bresenham line, midpoint circle) flushed to half blocks or dots, exported by `ttywall.plugin_api` (plugin API 1.3).
- MQTT settings apply without a restart (#87): changing broker, port, TLS, credentials, instance or prefix in Settings > MQTT
  publishes offline on the old connection and reconnects; the bridge idles when MQTT is removed and connects when it is added.
  The MQTT tab shows the last connection error and refreshes the state after a save.
- The bootstrap file is reloaded when it changes on disk (#73), like SIGHUP: polled every few seconds (inode, mtime, size: a Kubernetes ConfigMap swap counts), debounced; an invalid
  file keeps the old configuration and is logged once.
- `clock` widget (also registered as `clock.big`) draws big block-character digits sized to its box (#90): options
  `size` (auto|small|large), `seconds`, `date`; the new `render/bignum.py` (`big_number`, `big_size`, `fit_scale`,
  exported by `ttywall.plugin_api`, plugin API 1.1) is reusable, and the `selftest` summary
  shows its problem count with it when the box has spare rows. The stock `linux` profile uses only `█`; `linux-blocks`
  and `xterm` also use half blocks (`GlyphSet.half_blocks`). docs/architecture.md 17.4 notes that the console cannot
  mix font sizes.
- Web interface: light and dark mode (#9): a header button cycles Auto (follow the system) / Light / Dark, remembered in
  the browser (no flash of the wrong theme); the terminal text mirror stays dark; the light palette meets WCAG AA contrast.
- Web interface: "Open" on every dashboard and page (Dashboards) and on every display (its dashboard at its size) opens a
  read-only, auto-refreshing view in a new tab (#10; design decision D25 amends D2): rendered by the server like the text
  mirror, rotating the dashboard's pages, sized to the window with a text-size zoom (or a chosen size), for any signed-in
  user including viewers (`/view`, `GET /api/v1/view`).
- Source plugin `dns` (#36): resolver probes with a built-in stdlib DNS client: one A/AAAA lookup per resolver and name over UDP (optional expected address); no answer N times in a row = critical, error code or wrong answer = warning, slow = info; widgets `summary`, `probes`, `problems`; no secrets, read-only.
- Source plugin `speedtest` (#42): Speedtest Tracker 1.x results (download/upload/ping): warns when the latest N completed runs are all below a share of the subscribed speed, info when the last run failed; widgets `summary`, `history` (sparklines), `problems`; read-only, never starts a test.
- Source plugin `glances` (#41): host alerts and load from the Glances REST API (careful = info, warning, critical; ended alerts ignored), optional basic auth, API 4 or 3; widgets `summary` (CPU/memory/swap/load meters), `alerts`, `problems`; read-only.
- Source plugin `netdata` (#23): active alarms of a Netdata agent or parent (critical, warning, silenced = acknowledged), optional child hosts and bearer token; widgets `summary`, `alarms`, `problems`; read-only.
- Display health (#16): the display client pushes CPU, memory, disk, temperature, load, host uptime and (Raspberry
  Pi) under-voltage in its status frames, read from `/proc` only (wire v2, additive fields, validated strictly by the
  server; `report_health = no` in `client.conf` turns it off). New built-in source `displays` turns them into one
  item per display with configurable thresholds (temperature, disk, memory, load per core, under-voltage; optional
  `unknown` for a display offline too long, off by default) and a `table` widget; the Displays page shows the values.
- Users page (#70): edit role, disable/enable, reset password (forces a change), delete (not yourself, not the last active
  administrator), list and revoke sessions, manage SSH viewer keys. API tokens (#64): create (shown once), list, revoke in
  Users or `/api/v1/tokens`, scopes read/control/admin enforced on every route, `ttywall tokens create|list|revoke`; a token follows its owner (a disabled owner ends it, a demoted one caps it).
  Session idle and absolute time-outs are settings (`general.session_idle_days`, `session_absolute_days`).
- Home Assistant source (#50): "Choose from the list..." pickers for the extra entities (searchable, checkboxes,
  grouped by domain, filters for domain, area, label and device, friendly name, id and current value), the weather
  entity and the display and alert labels; saved values the list does not know (globs) stay visible and kept. Works
  with a not-yet-saved source (type the URL and token, then pick). New generic, read-only plugin hook
  `Plugin.choices(ctx, field)` (a property marked `"x-ttywall": {"choices": "<name>"}`), served by the admin-only
  `POST /api/v1/plugins/{id}/choices`. Not done: per-widget pickers in the page editor.
- Page editor, Grafana-style (#91): moving or resizing a box pushes the boxes in its way (down, or sideways for a mostly
  horizontal move, cascading; a box dragged past its neighbour trades places with it) and the others float up into the
  space left; "Keep boxes where they are" turns that off;
  one undo step per drag; keyboard and buttons follow the same rules; a push that would leave the grid is refused
  (`POST /pages/layout` `op: "move"`, `core/pagelayout.py` `push`/`compact`).
- Page editor sizes (#88): Auto-arrange with Keep sizes / Natural sizes / Fill the page, "Size to fit" for one box,
  sizes converted for the selected preview size; widgets declare `size_hints` (`ttywall.plugin_api.SizeHints`,
  additive, API stays 1) and every built-in widget does; `scripts/plugin-check` warns about widgets without.
- Page editor (#15): the preview scales to the window without scroll bars; select a box and drag it (move, resize
  from edges and corners, snapping to cells) or use the arrow keys (Shift = 5 cells, Alt + arrows resize) and
  on-screen buttons; Add box puts a widget in the first free space at a default size; Auto-arrange fills the page
  respecting widget minimum sizes; Fill gaps grows the boxes into free space (e.g. after removing one); Undo;
  overlaps are prevented while editing, shown in red, and refused by the server (`PUT /pages/{id}` and the YAML
  import answer 422, at most 100 boxes per page; new `POST /pages/layout`); x/y/width/height moved under Advanced.
  Preview size and theme can be changed on a page the configuration file manages.
- Source plugin `nut` (#31): UPS state from Network UPS Tools `upsd` (plain TCP, only `LIST UPS`/`LIST VAR`, optional
  login): on battery and low battery critical, replace battery, high load, stale driver data, bypass/overload/alarm as
  warnings; widgets `summary`, `ups`, `problems`.
- Source plugin `kuma` (#35): Uptime Kuma monitors from `/metrics` (API key as Basic-auth password): down critical,
  pending and maintenance info, certificate expiry warning; widgets `summary`, `monitors`, `problems`.
- Source plugins `gatus` and `healthchecks` (#25): Gatus endpoint results (`/api/v1/endpoints/statuses`, newest result only) and
  Healthchecks checks (`/api/v3/checks/`, read-only API key; down critical, grace warning, paused info); same widgets.
- Source plugins `adguard` (#20) and `pihole` (#21): blocking on/off (warn, critical after an hour, configurable),
  DNS not running, Pi-hole gravity older than 14 days, queries, blocked %, clients; Pi-hole v6 with one reused session
  (renewed on 401, `DELETE /api/auth` on stop; v5 optional), AdGuard Home with a dedicated user. Widgets `summary` and
  `redundancy` (one box lists every configured DNS blocker: up/down, blocking, queries, blocked %), read-only.
- Group widgets: a widget with a `group` attribute and `render_group` is handed the views of every source offering
  the same group (docs/plugins.md section 10); its box follows the problems of all of them.
- Source plugin `alerts` (#17): firing alerts of Alertmanager, Prometheus or VictoriaMetrics (vmalert) as problems;
  severity label mapping, silenced/inhibited alerts are acknowledged, ignore list (Watchdog, InfoInhibitor), label
  filter, grouping, optional "alert pipeline" warning when the Watchdog alert is missing.
- Source plugin `promql` (#18): instant PromQL queries with unit and warn/crit thresholds (above or below), one row per
  series, group rows, widgets `table`, `meters`, `tiles`, `kpi` and KPI facts per query.
- Source plugin `http_json` (#19): GET + JSON pointer values with severity rules (numbers, text globs, missing),
  several endpoints per instance (an unreadable endpoint makes only its values unknown), bearer / header / basic
  authentication from secrets (redirects not followed with credentials), widgets `table`, `tiles`, `kpi`.
- Kubernetes source: paste a kubeconfig in the source form (write-only multi-line secret `kubeconfig_data`),
  choose the context from a drop-down filled from the pasted file, token or client-certificate authentication,
  validation when saving and in Test. In-cluster stays the default. (#3)
- Talos source: paste a talosconfig (write-only secret `talosconfig`, written to a 0600 temporary file only for each
  `talosctl` call), choose the context, nodes and endpoints default to the file's. The read allow-list is unchanged. (#4)
- Plugin API: `secrets_multiline`, `context_secret`, `contexts()`, `check_secret()`; `ctx.http` takes
  `client_cert` / `client_key` (also with `verify: false`); `POST /api/v1/plugin-types/{type}/contexts`.
- Sources page: a source no longer shows "to enter: <secret>" for its other secrets once one of them is stored
  (Kubernetes `token` vs a pasted kubeconfig).

### Changed
- Pages open in the shared modal like dashboards do (#6): a large dialog with the controls next to the preview,
  a full-screen sheet on phones. A new dashboard's "Add page" list starts on the first page instead of empty.
- Web interface: one shared modal component (`static/modal.js`, issue #5) for add, edit and confirm. Sources,
  Displays (assign, rename), Dashboards, Themes, Schedules, Users and Alerts rules edit in a dialog (focus trap, Esc,
  focus returns to the opener, `aria-modal`, full-screen sheet on phones, "Discard changes?" when a changed form is
  closed, Save/Cancel stay in reach on long forms); every destructive action asks in a modal instead of the
  browser's `confirm()`/`prompt()`. Alerts rules are now a readable list (match, effect) with Edit/Delete; each save
  stores the rules at once (no separate "Save rules" button). The Pages editor and the page-level Alerts form
  (severity, ack/mute, overrides) are still inline.
- Settings page: sub-tabs (Backup, General, Import and export, MQTT; alphabetical), the tab is kept in the URL hash
  (`/settings#mqtt`), the tab row scrolls sideways on phones.
- Settings > General: the time zone is a searchable drop-down of IANA zones grouped by region; the server rejects
  unknown names (422, also in a YAML import). The chosen zone now wins over the file's `server.timezone`; without
  one the server uses `server.timezone`, else the `TZ` environment variable (IANA names only), else UTC. Scheduled
  backups use the same zone as the displays.
- Home Assistant app: Settings > MQTT says when the Supervisor's broker is in use.
- MQTT on Docker: the development bootstrap file no longer declares `mqtt` (it locked the section); MQTT is a normal
  web setting. File-managed sections now say how to release them (delete the section from the file, restart).

### Fixed
- Pages and Themes on a phone: the preview size list no longer widens the page past the screen.

## [0.2.0] - 2026-12-17

First tagged version. Tested against fake services, containers and a simulated Home Assistant; not yet on real
hardware or real sources.

### Added

- Settings store: one SQLite database in `/data` for settings, users, sessions, displays, runtime state, history and
  audit; secrets encrypted with AES-256-GCM under a master key from `TTYWALL_SECRET_KEY[_FILE]` or `/data/secret.key`;
  the YAML file is an optional bootstrap whose objects are locked in the web interface; `ttywall config`.
- Web interface (aiohttp and Jinja2, no front-end build): sign-in with local users (first run `admin`/`admin` with a
  forced change, or `TTYWALL_ADMIN_PASSWORD[_FILE]`), server-side sessions, CSRF and cross-site checks, a
  DNS-rebinding guard for the default password (`TTYWALL_ALLOWED_HOSTS`), roles, audit log, login throttling.
- Configuration in the web interface: sources with forms generated from each plugin's `config_schema`, write-only
  secrets and Test; alert behaviour per severity (flash until acknowledged, calm to solid, whole-screen signal, flash
  rate) with per-source and per-display overrides; rules; MQTT; general settings; users; configuration history with
  revert; YAML export and import with a dry-run diff. `TTYWALL_CONFIG_READONLY` makes it read-only.
- Display API: an HTTPS listener with a self-signed certificate pinned by the client, pairing with a code approved in
  the web interface, one hashed API key per display (rotate, revoke), the WebSocket stream (protocol v2,
  `docs/wire.md`) and a text mirror of each display in the web interface.
- New display client `client/ttywall-tty` (one file, standard library only) and a generated installer
  (`ttywall-client-install.sh`: install, upgrade, pair, status, uninstall), served at `/client/install.sh`.
- Dashboards (ordered pages with rotation and hold-on-critical), a page editor with a server-rendered preview at
  any size, themes (dark16 and five more built in, custom 16-colour palettes; `ESC ] P` on the Linux console, OSC 4
  in xterm), a console font per display chosen by the server and applied by the client with `setfont`, and
  schedules with the precedence rule of docs/architecture.md 17.5.
- MQTT entities for Home Assistant: flashing on/off, and per display dashboard, theme, page rotation and schedules.
- Backup and restore: manual and daily backups with retention, download, restore from an upload or with
  `ttywall backup restore` (checked first, staged, rolled back on failure; the server restarts itself), a backup
  before each database migration, an optional passphrase that also wraps the master key.
- Operator commands `ttywall users reset-password` and `ttywall secrets rekey`.
- Source plugins, all read-only: `homeassistant`, `kubernetes`, `icinga`, `unifi`, `librenms`, `tailscale` and
  `talos` (runs `talosctl` with a fixed read allow-list); the public plugin contract `ttywall.plugin_api`
  (`API_VERSION` 1), a plugin template, `scripts/plugin-check`, `docs/plugins.md` and `AGENTS.md`.
- Three deployments from one image (amd64, arm64): a Home Assistant app entry (ingress sign-in through Home
  Assistant, MQTT broker taken from the Supervisor, optional Supervisor proxy for the `homeassistant` source),
  Docker Compose, Kubernetes (Helm chart with a required `existingSecret` for the key and the admin password, a PVC by
  default and a read-only ClusterRole; plain kustomize manifests). CI and a multi-arch publish workflow.
- `ttywall users add <name> [--role admin|viewer] [--force-change]` and `ttywall users list`, next to
  `users reset-password` and `secrets rekey`.

### Changed

- The image starts as root only to fix the ownership of `/data` and then runs as uid 10001; it also runs as any
  non-root user with a read-only root file system. `ttywall config|users|secrets|backup` started as root act as the
  owner of the data directory.
- Runtime state (acknowledgements, mutes, display state) moved from `/data/state.json` into the database; an existing
  file is imported once.

### Removed

- The SSH framed display mode (protocol v1). The SSH pty viewer stays as an option and is off by default.

[Unreleased]: https://github.com/mzac/ttywall/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/mzac/ttywall/compare/v0.2.0...v1.0.0
[0.2.0]: https://github.com/mzac/ttywall/releases/tag/v0.2.0
