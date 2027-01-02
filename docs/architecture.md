# ttywall architecture

Design document for ttywall, a text-mode wall/desk status display. Items marked **VERIFY** have not been tested
yet and are checked by a milestone (section 9).

Reading order: section 0 (decisions), 3 (design), 13-17 (web interface, authentication, API, persistence,
dashboards), 9 (milestones) and 18 (what changes in the code that exists today).

---

## 0. Decisions and scope

### 0.1 What is being built

A small Linux device (a Raspberry Pi, a mini PC, an old laptop) drives a monitor and shows a full-screen TEXT
dashboard of a home lab on its console: monitoring systems, network, Kubernetes, Home Assistant and so on. When
something is wrong, the box around that section flashes; for critical problems the whole screen border flashes.
All collecting and rendering happens in ONE server container. The display device only writes the bytes it
receives to its console (the one exception: screensavers on a graphics display, D27). It needs no keyboard, mouse or touch; a keyboard, when one is plugged in, can page
through the dashboard and, where the administrator allows it, acknowledge and mute (D24, 17.8). Everything is configured in the server's web
interface; day-to-day control (screen on/off, page, acknowledge, mute) is also available as Home Assistant
entities through MQTT discovery.

### 0.2 Decisions

"By": O = decided by the project owner; R = recommendation of this document, to be confirmed.

| # | By | Decision |
|---|---|---|
| D1 | O | Public project, written from scratch, plugin-based. |
| D2 | O | No browser or web rendering for the dashboard itself: it is always terminal cells. The web interface configures and controls; where it shows a display, it mirrors that display's text. (Amended by D26: a page can be drawn as pixels on a display that opts in; text stays the default. Amended by D25: a dashboard or page can also be opened in a browser tab, still drawn as the server's cells.) |
| D3 | O | All work happens in the server container; near-zero load on the display device. (Amended by D14: the server is no longer assumed to be in a Kubernetes cluster.) |
| D4 | O | The display device is non-interactive: on boot its console shows the dashboard by itself. (Amended by D24: this stays true with no keyboard attached; a keyboard is optional and never required.) |
| D5 | O | First sources: Kubernetes + Talos, Icinga + LibreNMS, UniFi + Tailscale, Home Assistant. Then the common home-lab services of 1.3. |
| D6 | O | Control via Home Assistant MQTT discovery. |
| D7 | O | Reference display device: Raspberry Pi 4 with Raspberry Pi OS Lite 64-bit. (Extended by D16.) |
| D8 | O | The owner's private tool is not a code or design source. A plugin for it may exist privately, outside this repository. |
| D9 | O | Near-realtime; only what changed is redrawn. |
| D10 | O | Name: `ttywall`. |
| D11 | O | Python 3.13, asyncio, own renderer. (Its second half, "SSH as the transport", is replaced by D15.) |
| D12 | O | Alert behaviour (which severities flash, until acknowledged or calming to solid, whole-screen signal, acknowledge lifetime, mute length, per-source overrides) is configured in the web interface. |
| D13 | O | Presence logic and "a critical problem wakes the screen" belong in Home Assistant automations, not in ttywall. (Amended by D22: time schedules are now built in.) |
| D14 | O | **Three ways to run the server, one image:** Home Assistant app (formerly "add-on"), plain Docker container, Kubernetes. Architectures: amd64 and aarch64. |
| D15 | O+R | **Display clients authenticate with an API key, one per display, over an API**, not with SSH keys placed in the server's configuration (O). The transport is a WebSocket over HTTP(S) on the server's web port (R, section 2.2). SSH remains only as an optional pty viewer for humans (R). |
| D16 | O+R | **Display devices are generic:** any Linux box with a console and Python 3. The client is one stdlib-only Python file, installed and configured by **one downloadable script** (O, section 4.1). A new display is enrolled by a **pairing code** shown on its screen and approved in the web interface (R); creating a key by hand and pasting it is the alternative. |
| D17 | O | **The web interface is where ttywall is configured**, and it requires a login: local users, first-run setup, optional OIDC or trusted reverse-proxy header, and Home Assistant's own sign-in when it runs as an app. |
| D18 | O+R | **Settings are edited in the web interface and persisted** (O) in one SQLite file in `/data` (R). The YAML file becomes optional: whatever it declares is applied at start and locked in the web interface, so declarative (GitOps) set-ups keep working (R, section 3.5). |
| D19 | O+R | **Credentials entered in the web interface are encrypted at rest**, write-only (never shown back), and never appear in logs, state, metrics or unencrypted backups. |
| D20 | O | **Backup and restore** of the server's settings: download/upload, scheduled copies on the data volume, and Home Assistant backups. |
| D21 | O | **Several dashboards**, one assigned per display; page rotation; colour themes; console font and size chosen on the server and applied by the client; schedules. |
| D22 | O+R | **Time schedules are built into ttywall** (O; this amends D13). They coexist with Home Assistant and the web interface by one rule: a schedule acts only at its start and end times, and between those the latest command wins, whoever sent it (R, section 17.5). |
| D23 | O | **The server never connects to a display.** It cannot be assumed to reach one (NAT, Wi-Fi client isolation, another site), so every display opens the connection itself and pushes everything it has to say over it: its status, its health (CPU, memory, disk, temperature, uptime, link), its fonts. A display listens on no port; nothing is scraped from it. Prometheus and Home Assistant get display data from the server (`/metrics`, MQTT). |
| D24 | O+R | **A keyboard on the display device controls that display** (O): left/right change page, a hint bar with the hotkeys at the bottom, and more. Designed in 17.8 (R): the client parses keys into names from a closed set and sends only the ones the server asked for, in a new `K` frame over the stream it already has (D23); the server stays authoritative and renders selection, overlays (help, problem details) and the hint bar as cells (D2); what a keyboard may do is a per-display setting, `off` / `navigate` (default) / `operate` (acknowledge, mute), because physical presence is not a login; keyboard commands follow the latest-command-wins rule of D22; no key reaches settings, a shell, or anything outside ttywall. Not built (M14). |
| D25 | O | **A dashboard can be opened in a browser tab** (owner, issue #10; this amends D2). From Pages (each dashboard and page) and Displays (that display's dashboard at its size), "Open" shows a read-only view in a new tab for any signed-in user (viewer is enough, no display key): the server renders the page as cells exactly like the text mirror, the browser draws those cells (theme's 16 colours, monospace) and rotates the dashboard's pages. There is still no browser-side dashboard rendering: widgets, layout and colours come only from the server's cell grid. |
| D26 | O | **A page can be drawn as pixels, as an option per display** (owner, issues #137 and #103; this amends D2). A page with a `graphics` option (first: the ADS-B radar scope) is rendered by the server as a picture and streamed as changed rectangles to a display whose mode is `graphics` and whose client reported a framebuffer it can write (`gfx` capability); the client copies them into `/dev/fb0`. **Text stays the default and the fallback**: a display's mode is `text` unless set to `graphics` (display settings, an MQTT select, or a command), and every page keeps its text layout, which is what the browser view, the text mirror, the pty viewer, `--view`, displays without a framebuffer, and a server without Pillow show. No X11, Wayland or browser on the device; the server never connects to or runs anything on the device (D23); the client stays one stdlib-only file. Graphics runs only while a graphics page is shown: a rotation text -> radar -> text sends the next text page first and then `G off`, so there is no black frame and no stale text. Costs are the owner's to choose: at 15 fps a radar picture is about 450 kB/s (about 38 GB a day per display); a per-display fps ceiling (default 15, 5-20) and bandwidth cap (default 500 kB/s) limit it. Pillow is a server dependency, imported lazily. Design, wire frames `G`/`P`/`A` and measurements: `docs/wire.md` section 5, `docs/display-device.md`. Camera pictures (#150) are a second kind of graphics page: true-colour pictures in the client's own format, fetched only while shown and kept in memory only (`docs/design/cameras.md`). A text page can also hold **pixel boxes** (#149): the console draws the text, the client writes the box pixels over it (wire 5.5). |
| D27 | O | **Screensavers of a graphics display are drawn by the client** (owner, issue #793; the documented exception to "the display only writes received bytes"). The server alone decides when a saver starts and ends, and sends one entry of the closed control set (`C {"saver"}`: style, seed, speed, frame rate, time, count of open problems, colours; every value checked on both sides). The client, still one stdlib-only file, animates it on the framebuffer with its own code and glyphs: no code, script or picture comes from the server (D23 and 4.8 hold). It never shows source data, and ends it itself on disconnect, screen off and exit. Only for displays in graphics mode with a client that announces the styles; everyone else gets the text saver. Wire: `docs/wire.md` 2.5a. |
| D28 | O | **The server can offer a new display client; the device decides and verifies** (owner, issue #279; replaces "the server never updates a client"). Off by default on the device (`update = no`, installer `--allow-updates`). The server only sends a hint in the closed control set; the unprivileged client downloads over its pinned connection, and a root helper installed by the installer (fixed paths, no arguments, everything from the client treated as hostile) installs the file only when it matches `SHA256SUMS` of that version's GitHub release, never an older version, and restores the previous client when the new one does not connect. A second opt-in, `update_trust_server`, installs what the server sent without that check: then the server can run code as root on that device. A signature check (#61) joins the hash later. |

**Answers to the open questions (owner, 2026-12-17).** These settle the "R" parts above:

| Question | Answer |
|---|---|
| Display transport (D15) | WebSocket + per-display API key. SSH stays only as an optional pty viewer, off by default. |
| TLS for displays | On by default: self-signed certificate made by the server, pinned by the client at pairing. Plain HTTP needs an explicit switch. |
| Ports | 8080 web interface / HTTP, 8443 displays over TLS (also the published port of the Home Assistant app). |
| Pairing | Only while an administrator has opened a pairing window (10 minutes). |
| First administrator | The first visitor: default `admin`/`admin` shown on the login page until changed (14.2). |
| Home Assistant app roles | Every HA administrator is a ttywall administrator unless the app options name specific users. |
| `homeassistant` plugin in app mode | A dedicated non-admin HA token by default; the Supervisor token is an option. |
| Schedules (D22) | Act only at their start and end; in between the latest command wins. |
| Helm chart | Data volume (PVC) on by default; the master key and the admin password are required as Secrets. |
| OIDC and proxy-header sign-in | Last (M13). |
| Build order | Platform first (M6-M8), with the `homeassistant` and `kubernetes` plugins built alongside the web interface. |
| Client folder | `pi/` becomes `client/`; the client's config file is `/etc/ttywall/client.conf`. |
| Installer | One script, served by the server and attached to GitHub releases; no `.deb` for now. |
| Agent docs | `AGENTS.md` and `CLAUDE.md` both carry the full rules (19.1). |
| Image name | `ghcr.io/mzac/ttywall` is used in the docs. |

### 0.3 Non-goals

- Not an alerting system (no notifications, no escalation), not a time-series store (no history beyond sparkline
  buffers in memory), not an interactive application on the display (no forms, no text entry, no configuration there; a keyboard
  only navigates and, where allowed, acknowledges and mutes: D24, 17.8).
- No web dashboard (D2). The web interface never lays out status boxes in HTML.
- No remote management of the display device: the server can blank it, change its console font, ask it to
  identify itself or reconnect, replace its key, and nothing else (section 3.7). It cannot run commands; it can
  only offer a new client, which the device decides on and verifies (D28).
- No multi-tenant use and no high availability: one replica, one data volume, a handful of users.

### 0.4 State of the code

Built and tested on a development machine: cell-grid renderer and ANSI differ, layout and widgets, state and
problem model with rules, plugin runtime with the `clock` and `selftest` plugins, embedded SSH server (pty and
framed modes), the display client over SSH, MQTT discovery and control, HTTP probes/metrics/state, a container
image, a compose file and a Helm chart. Configuration is one YAML file; displays are SSH public keys in it; there
is no web interface, no database and no real source plugin yet. Section 18 maps this onto the design below.

---

## 1. Inventory of status sources

Severity vocabulary used below: **crit** (flash until acknowledged), **warn** (coloured, steady by default),
**info** (shown, never a problem), **unknown/stale** (the source itself cannot be read).

"Realtime" column: W = watch/stream available and recommended, P = polling only (interval given).

### 1.1 PoC sources (D5)

| Source (plugin) | API / protocol | Auth, least privilege | Realtime | A "problem" is |
|---|---|---|---|---|
| Kubernetes (`kubernetes`) | API server list + watch (HTTP streaming, bookmarks); `metrics.k8s.io` for CPU/memory | In-cluster ServiceAccount (outside a cluster: a kubeconfig file for an account bound to the same role); ClusterRole with get/list/watch on nodes, pods, events, deployments, statefulsets, daemonsets, jobs, cronjobs, pvc, pdb (optional: get/list on metrics.k8s.io nodes and pods, opt-in get on nodes/proxy for the kubelet summary, off by default because it reaches the whole kubelet API). NO secrets, NO write verbs, no `pods/exec` | W (changes arrive in under 1 s); metrics P 30 s | Node NotReady / pressure condition / unexpectedly cordoned; pod CrashLoopBackOff, ImagePullBackOff, Pending > 5 min, OOMKilled in the last 15 min; workload with unavailable replicas > 5 min; failed Job; CronJob with no success within 2 periods. Warning events are info. |
| Talos (`talos`) | Talos API (gRPC over mTLS, port 50000); COSI resources (`machinestatus`, `services`, `members`, `etcdmembers`, `addressstatus`, `volumestatus`, `extensions`) | A Talos ServiceAccount (CRD `talos.dev/v1alpha1`) with role `os:reader`; Talos writes a Secret holding a talosconfig and renews it in place (mount WITHOUT subPath). The cluster's machine config must allow the namespace and role (`KubeTalosAPIAccessConfig`) | W possible (COSI watch); PoC: P 30 s through the `talosctl` binary with a fixed allow-list of read commands | Stage not `running`; a system service unhealthy; etcd member missing, no leader, alarm; node on a different Talos version or install image than the others; system volume > 85 %; API VIP held by nobody. `os:reader` is still sensitive (can read service logs): keep the credential in one container only. |
| Icinga 2 (`icinga`) | REST API, HTTPS port 5665: `GET /v1/objects/hosts|services` (filter `state != 0`), `GET /v1/status/CIB`, `POST /v1/events` (event stream) | An `ApiUser` with permissions only `objects/query/Host`, `objects/query/Service`, `status/query`, `events/StateChange`, `events/AcknowledgementSet`, `events/AcknowledgementCleared`, `events/DowntimeStarted`, `events/DowntimeRemoved`. Basic auth. Icinga's CA is private: pin its CA certificate, do not disable verification | W (event stream, one long HTTP response, one JSON object per line) + full resync every 5 min | Host DOWN (hard state) = crit; service CRITICAL = crit, WARNING = warn, UNKNOWN = warn. Soft states are info. Acknowledged in Icinga or in a downtime = shown as acknowledged, never flashes. Event stream lost > 60 s = stale. |
| LibreNMS (`librenms`) | REST API `/api/v0`: `/alerts?state=1`, `/alerts?state=2`, `/devices`, `/ports?columns=...`, `/system` | API token (`X-Auth-Token`) of a dedicated user with the global read role | P 30-60 s (LibreNMS itself polls devices every 5 min; faster buys nothing). Later option: LibreNMS alert transport "API" pushing to a ttywall webhook | Active alert: severity from its rule (critical/warning); device down = crit; alert acknowledged in LibreNMS = acknowledged. Poller not run for > 15 min = warn. |
| UniFi Network (`unifi`) | Gateway HTTPS: classic `/proxy/network/api/s/<site>/stat/health`, `stat/device`, `stat/sta`; v2 `/proxy/network/v2/api/site/<site>/...`; official Integration API `/proxy/network/integration/v1/...` (smaller) | Local API key in header `X-API-KEY`. A key has the rights of the admin that made it: create a dedicated local admin with the View Only role and make the key as that user. **VERIFY** which paths a view-only key may read (some v2 statistics paths have needed a full admin). Self-signed certificate: pin it | P: `stat/health` 10 s, `stat/device` 30 s, `stat/sta` 60 s. A WebSocket event feed exists (`/proxy/network/wss/s/<site>/events`) but is undocumented and session-cookie based: **VERIFY** with an API key before relying on it. Keep at most 2 requests in flight; the gateway API times out under bursts | WAN down or failed over = crit; adopted device offline = crit (gateway/switch) or warn (AP); device upgrading/provisioning = info; gateway temperature or memory high = warn; WAN loss > 2 % or latency over a threshold for 3 polls = warn. API unreachable only after 180 s of failures (single timeouts are normal). |
| Tailscale (`tailscale`) | Cloud API `https://api.tailscale.com/api/v2/tailnet/-/devices?fields=all` | OAuth client with read-only device scope (`devices:core:read`; add routes read if route approval is shown); access tokens last 1 h and are refreshed by the plugin. Needs outbound internet from the server | P 60 s (no stream; webhooks need a public endpoint). Option `socket_path` (built): `GET` `status` on a `tailscaled` socket (host or sidecar) without the cloud API; the bus watch is not built | Only for devices the config marks as infrastructure (by tag or name): offline > 5 min = crit; key expiry < 14 d = warn; subnet route advertised but not approved = warn; no primary router for a watched route = crit; client update available = info. Phones and laptops going offline are never problems. |
| Home Assistant (`homeassistant`) | WebSocket API `/api/websocket` (`subscribe_entities` or `subscribe_events: state_changed`); registry lists for labels | Long-lived access token of a dedicated NON-admin user. (HA has no practical per-entity read limits: the token can read every state. Treat it as sensitive.) | W (true push, under 100 ms) | Entities are chosen by an HA **label** (for example `ttywall`): labelled entity `unavailable`/`unknown` > 2 min = warn; labelled `binary_sensor` with device class problem/moisture/smoke/gas/safety/tamper `on` = crit; labelled numeric sensor outside thresholds set in the plugin config = warn/crit; battery < 15 % = info. HA's `update.*` entities = info. WebSocket down = stale. |

### 1.2 Sources worth adding after the PoC (what the first list missed)

| Source (plugin) | API / protocol | Auth, least privilege | Realtime | A "problem" is |
|---|---|---|---|---|
| Prometheus/VictoriaMetrics alerts (`alerts`) | vmalert `GET /api/v1/alerts`, or Alertmanager `GET /api/v2/alerts` (honours silences and inhibitions) | Usually none in-cluster | P 15-30 s | Every firing alert with severity critical/warning; drop `Watchdog`/`InfoInhibitor`; Watchdog absent for 10 min = "alert pipeline" warn. This one plugin covers everything that already has alert rules. |
| Any metric (`promql`) | `GET /api/v1/query` instant queries from the config | None in-cluster | P 15-60 s | Config-defined thresholds per query. Cheapest way to show temperatures, fans, GPU, WAN/modem signal, power, disk usage from existing exporters, without one plugin per product. |
| Any JSON endpoint (`http_json`) | GET + JSON pointer -> value/severity | Per endpoint (header from a secret file) | P as set | Config-defined. Covers small apps and health endpoints. |
| Argo CD (`argocd`) | Kubernetes watch on `applications.argoproj.io` (no Argo token needed) | Same ServiceAccount, get/list/watch on that CRD | W | Health Degraded/Missing = crit; last sync operation failed = warn; OutOfSync = info by default (clusters with manual sync are often OutOfSync on purpose), configurable. |
| Longhorn (`longhorn`) | Kubernetes watch on `volumes`, `nodes`, `backups`, `backupvolumes` (`longhorn.io/v1beta2`) | Same ServiceAccount | W | Volume faulted = crit; degraded > 10 min = warn (rebuild progress shown); node disk unschedulable or > 85 % = warn; newest backup of a volume older than 26 h or failed = warn. |
| Certificates (`certs`) | cert-manager `certificates` CRs (watch) + optional TLS handshake to a list of host:port | ServiceAccount; none for probes | W + probes hourly | Not Ready = warn; expiry < 14 d = warn, < 3 d = crit. Also cluster client certificates and API-token expiry dates given in config ("known expiries"). |
| Postgres operators (`cnpg`) | Kubernetes watch on `clusters.postgresql.cnpg.io` | ServiceAccount | W | Phase not healthy, ready instances < desired, no primary. |
| Proxmox VE (`proxmox`) | HTTPS 8006 `/api2/json`: `/cluster/resources`, `/cluster/status`, `/cluster/tasks` | API token with role `PVEAuditor` on `/`, privilege separation on | P 15-30 s | Node offline = crit; quorum lost = crit; guest with `onboot=1` not running = warn; storage > 85 % = warn; failed task in 24 h (backup, replication) = warn; pending kernel reboot = info. |
| Proxmox Backup Server (`pbs`) | HTTPS 8007 `/api2/json`: `/status/datastore-usage`, `/nodes/localhost/tasks?errors=1`, snapshots list | API token with role `Audit` (Datastore.Audit) | P 5-15 min (snapshot lists are heavy) | Datastore > 85 % = warn; no new backup for 26 h = warn; verify failed = crit; GC/prune/sync task failed = warn. |
| UPS (`nut`) | NUT `upsd` TCP 3493, line protocol (`LIST UPS`, `LIST VAR <ups>`) | Read needs no login on most set-ups; restrict by source IP on the NUT host | P 5-10 s (cheap) | On battery (`OB`) = crit; low battery (`LB`) = crit; replace battery (`RB`) = warn; load > 80 % = warn; stale data from the driver = warn. |
| NAS | Prefer what already watches it (Icinga/LibreNMS/`promql` with an SNMP exporter). A native DSM plugin (session login) is a later, low-priority item | SNMPv3 read-only or a DSM user without admin rights | P 60 s | Volume degraded/crashed = crit; disk failing = crit; volume > 90 % = warn; backup task failed = warn. |
| WAN / cable modem | Existing exporter metrics through `promql`, or its MQTT state topic; UniFi `stat/health` already gives WAN state | none / MQTT user | P 30-120 s | WAN down = crit; downstream SNR low, uncorrectable burst, lost channel lock = warn. |
| DNS (`dns`) | The plugin sends one query per resolver (UDP 53) for one internal and one external name | none | P 60 s (keep it slow: every probe lands in the resolvers' query logs) | No answer 3 times in a row = crit; SERVFAIL or wrong answer = warn; latency > 200 ms = info. |
| Uptime monitors (`kuma`) | Uptime Kuma `/metrics` (Prometheus text) | API key as basic-auth password (keys can only read metrics) | P 30 s | Monitor down = crit; pending = info; in maintenance = info; certificate days low = warn. |
| Device management (`fleet`) | Fleet REST API: host summary, policies | API-only user with the global Observer role | P 10 min | Info by default: hosts offline > N days, failing policies count. |
| MQTT broker | ttywall's own connection + broker `$SYS` topics | its own MQTT user | W | Broker unreachable = warn (controls are dead while it lasts): shown in the footer too. |
| Backups in general | Covered by: `kubernetes` (CronJob freshness), `longhorn`, `pbs`, NAS task state | - | - | "Newest good backup older than X" per job. Worth its own box: STORAGE / BACKUPS. |
| GPU / AI node | `promql` (DCGM exporter), Ollama `GET /api/ps` via `http_json` | none | P 15 s | Info only (utilisation, VRAM, temperature); temperature > 85 C = warn. |
| Media | Tautulli/Plex sessions, `*arr` `/api/v3/health` via `http_json` | per-app API key (these keys are full-access in the *arr apps: weigh it) | P 60 s | Info; `*arr` health errors = warn. Low priority. |
| Time, date, weather, sun | Local clock in the server (cluster NTP); weather from a Home Assistant `weather.*` entity (no extra API) | - | 1 s tick for the clock only | Never a problem. |
| Power and environment | Home Assistant energy sensors, rack temperature; node hwmon through `promql` | - | W / P | Thresholds in config. |
| ttywall itself (`self`) | Collector freshness, viewer count, MQTT state; the display client reports its own temperature, under-voltage flag (`vcgencmd get_throttled`), uptime in its status frames | - | W | A source stale = unknown for that box (grey border, "STALE 3 min"); Pi under-voltage or > 80 C = warn. |
| Private overview (private plugin) | The owner's private tool's HTTP API (security findings, DNS detail, per-device data) | its own read-only login | P 30 s | Lives in the owner's private repo (section 6). |
| Ticketing and work tracking (`github`, `gitlab`, `jira`, `pagerduty`; more per issue #94) | Per-system read APIs, one shared base `plugins/_tickets.py` | Read-only token | P 30-60 s | Open tickets by queue: P1 crit, P2 warn, a breached SLA crit; somebody assigned counts as acknowledged upstream. Titles are hidden by default (`show: ids`). |

Notes that apply to all plugins:

- **Pull through what already aggregates.** If Icinga, LibreNMS or vmalert already watches a thing, show their
  verdict instead of writing a second check. Native plugins are for systems that are themselves the source of
  truth (Kubernetes, Talos, UniFi, Tailscale, Home Assistant, Proxmox).
- **Staleness is a first-class state.** A frozen number is worse than no number. Every box shows its data age
  when it is above twice its interval, and turns "unknown" above five times.
- **Rate discipline.** One connection or session per source, reused; jittered intervals; back-off on errors;
  hard cap on concurrent requests per source.

### 1.3 Common home-lab services (after the PoC)

Many home labs run the same handful of services. Each row below is a small native plugin. A service that is
already in Home Assistant (AdGuard, Pi-hole, Synology, Speedtest and others have HA integrations) can instead be
shown through the `homeassistant` plugin (1.4) with no new code; a native plugin is worth it when it gives
better problem detection or removes the dependency on HA. Rows marked **VERIFY** need their API paths and
permissions checked against a live instance before the plugin is written.

| Source (plugin) | API / protocol | Auth, least privilege | Realtime | A "problem" is / shown |
|---|---|---|---|---|
| AdGuard Home (`adguard`) | REST `GET /control/status`, `GET /control/stats` | Basic auth. AdGuard has no read-only role: use a dedicated user and treat it as admin-equivalent | P 30 s | Protection disabled = warn (crit if disabled > 1 h, configurable); DNS not running = crit; several instances (a pair for redundancy) compared: one down = warn, all down = crit. Shown: queries, blocked %, average processing time, top blocked domain off by default (privacy). |
| Pi-hole (`pihole`) | v6: REST `/api/stats/summary`, `/api/dns/blocking`, `/api/info/ftl`; session from `POST /api/auth` with an application password. v5 (`/admin/api.php?summary`) supported only if cheap | v6 application password. Pi-hole limits concurrent sessions: reuse ONE session, renew it on 401, `DELETE /api/auth` on shutdown (**VERIFY** limits) | P 30 s | Blocking disabled = warn; FTL not running = crit; gravity list older than 14 d = warn; same redundancy logic as `adguard`. Shown: queries, blocked %, clients, gravity domains. |
| Technitium DNS (`technitium`) | REST `/api/dashboard/stats/get` | API token of a user with view-only Dashboard permission (**VERIFY**) | P 60 s | Service down = crit; shown like the other DNS blockers. |
| Docker hosts (`docker`) | Docker Engine API `GET /containers/json?all=1`, `/info`, through a read-only socket proxy (never the raw socket, never `/exec`) | Socket proxy allowing only `CONTAINERS` + `INFO` GETs; TCP from the cluster to the proxy | P 30 s (the events stream `/events` = W later) | Container with a restart policy that is not running = crit; `unhealthy` health check = warn; restarting loop = crit; exited with non-zero code and no restart policy = info. Covers non-Kubernetes hosts. |
| Portainer (`portainer`) | REST `/api/endpoints`, `/api/endpoints/<id>/docker/containers/json` | Access token of a read-only user (**VERIFY** role) | P 60 s | Same as `docker`, for set-ups that already run Portainer. |
| TrueNAS (`truenas`) | REST `/api/v2.0/alert/list`, `/api/v2.0/pool` (newer versions also a JSON-RPC WebSocket) | API key of a user with a read-only admin role (**VERIFY** per version) | P 60 s | TrueNAS alerts by their level (CRITICAL/ERROR = crit, WARNING = warn, dismissed = acknowledged); pool not ONLINE = crit; pool > 85 % = warn; scrub errors = warn. |
| Unraid (`unraid`) | GraphQL API of recent Unraid versions (**VERIFY**) | API key with read role | P 60 s | Array stopped or a disk disabled = crit; parity check errors = warn; cache > 90 % = warn. Low priority. |
| OPNsense (`opnsense`) | REST `/api/routes/gateway/status`, `/api/core/firmware/status`, `/api/diagnostics/system/...` | API key + secret of a user with only the needed page privileges | P 30 s | Gateway down = crit; gateway loss/latency over its own thresholds = warn; firmware update = info. pfSense has no stable official API: through SNMP/`promql` instead. |
| Netdata (`netdata`) | REST `GET /api/v1/alarms?active` per agent or parent | None on the LAN, or bearer token (Netdata Cloud) | P 15-30 s | Netdata's own alarm status: CRITICAL = crit, WARNING = warn. One plugin covers every host Netdata already watches. |
| Glances (`glances`) | REST `/api/4/...` (`quicklook`, `alert`) | None or basic auth | P 30 s | Glances alerts; shown: CPU/memory/load per host. |
| Disks / SMART (`scrutiny`) | Scrutiny REST `GET /api/summary` | None on the LAN | P 15 min | Device status failed = crit; SMART warning = warn; temperature over threshold = warn. |
| Health checks (`gatus`, `healthchecks`) | Gatus `GET /api/v1/endpoints/statuses`; Healthchecks `GET /api/v3/checks/` | Gatus: none; Healthchecks: read-only API key | P 30-60 s | Endpoint/check down = crit; grace period = warn; paused = info. Both cover cron jobs and backups pinging "I ran". |
| Speed tests (`speedtest`) | Speedtest Tracker `GET /api/speedtest/latest` (or its HA integration) | API token (**VERIFY**) | P 10 min | Below the configured share of the subscribed speed for the last N runs = warn; last run failed = info. Shown: down/up/ping sparkline. |
| Cameras / NVR (`frigate`) | Frigate `GET /api/stats` | None, or a viewer user on authenticated ports | P 30 s | Camera fps 0 for > 2 min = crit (a dead camera is a security issue); detector inference time high = warn; storage > 90 % = warn. Never shows images or events. |
| Reverse proxy (`traefik`) | Traefik API `GET /api/http/routers`, `/api/overview` | API exposed on an internal entry point only | P 60 s | Router or service with errors (bad config, missing service) = warn. |
| Nextcloud (`nextcloud`) | `GET /ocs/v2.php/apps/serverinfo/api/v1/info?format=json` | `NC-Token` header (serverinfo token, read-only) | P 5 min | Updates available = info; free space low = warn; shown: active users, storage. |
| Media (`jellyfin`, `plex`, `arr`) | Jellyfin `/Sessions`; Plex `/status/sessions`; Sonarr/Radarr `/api/v3/health`, `/api/v3/queue` | API keys (full-access in the *arr apps and Jellyfin: weigh it, or go through HA) | P 60 s | Info by default (who is streaming, queue); *arr health errors = warn. |

Order after the PoC, by how many home labs run them and how much they add: `adguard`/`pihole` (with the
redundancy view), `docker`, `netdata`, `truenas`, `gatus`/`healthchecks`, `scrutiny`, `opnsense`, `frigate`,
then the rest. Everything else with a JSON health endpoint is reachable through `http_json` (1.2).

### 1.4 Home Assistant as a data source, not only a problem source

Home Assistant already collects much of what a desk display should show: temperatures, power, presence,
weather, energy, and the state of services it integrates. The `homeassistant` plugin therefore has two roles
over the same WebSocket connection:

1. **Problems** (as in 1.1): labelled entities that are unavailable, problem-class binary sensors that are on,
   values outside thresholds.
2. **Display**: entities chosen in Home Assistant are published as facts and shown in boxes, with no
   threshold needed.

Selecting entities, so that the choice is made in Home Assistant's UI, not in ttywall's config:

- An HA **label** `ttywall` (name configurable) marks entities to display; a second label (`ttywall-alert`)
  marks entities whose problems count. An entity may carry both.
- Grouping comes from HA itself: the entity's **area** (or its device's area) and its other labels. A box
  can show "all `ttywall` entities in area Office" or "all with label `rack`".
- The config can also list entity ids directly, or a glob (`sensor.*_temperature`), for set-ups without labels.
- Registry data (`config/entity_registry/list`, `config/device_registry/list`, `config/area_registry/list`,
  `config/label_registry/list`) is read at connect and refreshed on the registry-updated events.
- State updates: `subscribe_entities` restricted to the selected entity ids (one subscription; re-subscribed
  when the selection changes).

Rendering rules (use what HA already knows rather than re-implementing it):

- Name = the entity's display name (`friendly_name`); unit = `unit_of_measurement`; number formatting = the
  entity's display precision from the entity registry options when set.
- Binary sensors show the word that fits their device class (`door` on = `open`, `moisture` on = `wet`,
  `occupancy` on = `occupied`), not `on`/`off`. Words never rely on colour (section 7).
- `unavailable`/`unknown` show as `--` in grey, with the age.
- Numeric sensors keep a small in-memory ring buffer for sparklines. At start it is pre-filled once from
  `history/history_during_period` (last few hours, minimal response, selected entities only) so sparklines
  are not empty after a restart. No history beyond that (section 6.2: not a time-series store).

Widgets (named `<plugin id>.<widget>` in the page config, like every plugin):

| Widget | Shows |
|---|---|
| `entities` | Name / value / unit rows, grouped by area or label, with an optional sparkline column; columns drop when narrow. |
| `tiles` | Big-number tiles (one value each with a sparkline), for a few headline values: rack temperature, house power. |
| `climate` | Per area: temperature, humidity, setpoint and HVAC action from `climate.*` and sensors in that area. |
| `weather` | From one `weather.*` entity: now + next hours/days (via `weather.get_forecasts`, polled every 30 min). |
| `energy` | Power now, energy today, solar/battery if present, from configured sensors (HA's energy dashboard config is not read in v1). |
| `presence` | `person.*` home/away and room occupancy sensors. Off by default (privacy: the monitor is visible to visitors). |
| `updates` | `update.*` entities with an update available (info only). |
| `problems` | The problem list of this source (shared `problems` widget). |

Privacy and safety: the token is read-only in practice (the plugin never calls a service except
`weather.get_forecasts`, which changes nothing), and the plugin exposes no attribute that could hold a secret:
only state, unit, name, area and device class are kept, other attributes are dropped unless listed in the
config. Cameras, media artwork and location coordinates are never fetched.

Template sensors cover anything else: a value HA can compute with a template (for example "lights on in the
house") is best made into an HA template sensor and labelled, rather than giving ttywall an expression language.

---

## 2. Getting the picture from the server to the display

### 2.1 Requirements

1. Near-zero CPU, memory and writes on the display device; nothing to build or update often on it; no
   dependency beyond what a minimal Debian-family install has (Python 3 standard library).
2. The device shows by ITSELF a clear "DISCONNECTED since HH:MM" screen on network loss, server restart, or a
   server that is connected but frozen. A frozen dashboard that looks alive is the worst failure.
3. Reconnect without anyone touching the device.
4. The device sits on a desk or a wall: whatever credential it holds must be worth nothing to a thief beyond
   "can see the dashboard", and must be revocable in one click.
5. Several displays and viewers, each with its own size, dashboard and page.
6. Screen power, font and page are controllable from the server side.
7. Adding a display needs no edit of the server's configuration files and no key copied by hand (D15, D16).
8. The same client works against all three deployments (D14): a Home Assistant host port, a Docker port, a
   Kubernetes LoadBalancer, or an ordinary HTTPS reverse proxy / Ingress.

### 2.2 Options compared

| | (a) SSH, key per display (the PoC) | (b) WebSocket over HTTP(S), API key | (c) own framing over raw TCP + TLS | (d) HTTP long-poll or streamed response | (e) thin client renders locally |
|---|---|---|---|---|---|
| How | Client spawns `ssh`; the server embeds an SSH server; frames in the `ttywall` subsystem | Client opens `wss://server/api/v1/display/ws` with `Authorization: Bearer <key>`; frames are binary WebSocket messages | Client opens a TLS socket on a dedicated port, sends the key, then the PoC's length-prefixed frames | `GET` that never ends (or repeated polls) for the picture, `POST` for status | Server sends data (JSON); the device lays out and draws |
| Code on the client | Stock OpenSSH + the supervisor | Supervisor + a WebSocket client written by hand (the standard library has none): handshake, masking, length forms, fragments, ping/pong, close. About 200 lines, well specified (RFC 6455) | Smallest: `ssl` + the existing frame codec | `http.client`; chunk handling; two channels to keep in step | Most of the project |
| Extra packages on the client | `openssh-client` | none | none | none | a TUI stack |
| Authentication | SSH key pair; the public key must reach the server's config | Bearer API key, issued by the server at pairing, stored hashed | The same key, own handshake | Bearer key | Bearer key |
| Server identity and encryption | Built in (pinned host key) | TLS: a public certificate through a proxy, or the server's own certificate pinned at pairing (3.7) | TLS, same pinning; no proxy can front it | TLS as (b) | TLS as (b) |
| Enrollment | A second channel is needed anyway to hand over the public key (paste, or an HTTP pairing call) | Pairing, key issue and the stream are one HTTP API on one port | Pairing needs HTTP anyway: two protocols, two ports | One API | One API |
| Through a reverse proxy, Ingress or HTTPRoute | No. Needs its own TCP port and LoadBalancer | Yes, everywhere HTTP goes; WebSocket is supported by every common proxy | No | Fragile: response buffering and idle time-outs in proxies break streams silently | Yes |
| Ports to expose | Web port + SSH port | One (the web port) | Web port + stream port | One | One |
| Dead-link detection | App heartbeat frames + `ServerAliveInterval` | App heartbeat frames + WebSocket ping | App heartbeat frames | Polling delay, or the buffering problem above | to be built |
| Server-side cost | `asyncssh` session code (built) | `aiohttp` already serves HTTP and has WebSocket support: about 150 lines | Own TLS listener and handshake | Easy | - |
| View from a laptop | `ssh` from any terminal | The same client in a terminal window (`ttywall-tty --view`), or the web interface's text mirror | needs the client | needs the client | needs the client |
| Verdict | Proven, but fails requirements 7 and 8; kept only as an optional viewer | **Recommended** | Good on a LAN; rejected because it cannot pass a proxy and adds a port | Rejected | Rejected (D3) |

Why (b), stated with its costs:

- **One API, one port.** Pairing, key delivery, the picture and the web interface share the HTTP listener. That
  is what makes "runs in Home Assistant, Docker or Kubernetes" one design instead of three: every platform
  already knows how to publish an HTTP port.
- **The owner's model fits it directly**: an API key per client, managed in the web interface, revocable.
- **Cost 1: a hand-written WebSocket client.** It is small because the client needs a strict subset: no
  extensions, no compression, binary messages only. It is tested against the real server, against fragmented
  and oversized frames, and through a proxy (M8).
- **Cost 2: TLS trust, which SSH gave for free.** Solved the way SSH solves it: the server's own certificate is
  pinned at pairing (3.7). Behind a proxy with a public certificate the system trust store is used instead.
- **Cost 3: the working SSH framed mode is retired.** The frame types and the client's behaviour carry over
  unchanged, so this replaces a transport and nothing else (section 18).

Rejected earlier and still rejected: `kubectl attach/exec` from the device (a Kubernetes credential on a desk,
and the display would die with the control plane); mosh (a restarted server never comes back, UDP port range,
needs a real `sshd`); a shared `tmux`/`screen` session; VNC or video streaming (web/graphics rendering by another
name, D2); a serial cable.

### 2.3 What the Linux framebuffer console can do (it constrains the renderer)

| Topic | Fact | Consequence |
|---|---|---|
| Colours | 16 colours. 256-colour and truecolor SGR codes are accepted but mapped to the nearest of the 16. The palette can be redefined (`ESC ] P n rrggbb`), but on truecolor framebuffers (the Pi's DRM console) a palette change only affects cells drawn afterwards | Design every widget for 16 colours. Send the theme's palette once at attach (17.3), then a full redraw. Do not animate by palette tricks. |
| Blink | The framebuffer console does not blink; the blink attribute shows as a bright background | Flashing is done by the SERVER redrawing border cells at about 1 Hz (two phases). Cost: a few hundred bytes per toggle (section 2.4). |
| Glyphs | A console font holds 256 or 512 glyphs. No fallback fonts, no double-width, no emoji, no braille. Terminus (512-glyph `Uni2` set) has Latin-1/2 (French accents), single and double box drawing, shades and basic blocks | Renderer has a glyph profile per terminal type with ASCII fallbacks. **VERIFY (M0)** which block elements (`▁▂▃▄▅▆▇█`) the packaged Terminus PSF carries; if the sparkline eighths are missing, use a 4-level set (` ░▒▓█`) or build a custom PSF from the Terminus BDF with `bdf2psf` (v1). With a 512-glyph font one attribute bit is used for the glyph index: **VERIFY** that bright foreground colours still work (expected: yes on fbcon; bright backgrounds may not). |
| Font sizes at 1920x1080 | 6x12 = 320x90; 8x14 = 240x77; **8x16 = 240x67**; 10x20 = 192x54; 12x24 = 160x45; 16x32 = 120x33 | 8x16 is an ordinary terminal size on a 22-24 inch 1080p panel at arm's length. 8x14 (77 rows) is the dense option; 12x24 is the "read it from across the room" option. Layouts are defined on a grid and reflow per size; the PoC targets 240x67 and must not break at 160x45. |
| Cursor, wrap, scroll | Cursor hidden with `ESC[?25l`; autowrap off with `ESC[?7l`; never write the bottom-right cell with wrap on | Sent at attach. The differ uses absolute cursor addressing only, never newlines or scrolling. |
| Kernel and boot messages | printk and systemd status lines are written to the active console and would scribble over the dashboard | Move the kernel console off tty1 (section 4.3) and let the server send a full repaint every 5 min as cheap insurance. |
| kmscon | Userspace console with truecolor and full Unicode fonts; packaged in Debian | More RAM/CPU and one more moving part on the Pi, for gains (braille plots, 256 colours) the dashboard does not need. Not in the PoC; possible later as a second terminal profile because the renderer is profile-driven. |
| fbterm | Unmaintained | Avoid. |
| `TERM` | `linux` on a console; `xterm-256color` for terminal-window viewers | Two profiles in `render/term.py`. The server writes escape sequences itself (a small fixed set); no terminfo/curses dependency. |

### 2.4 Bandwidth and CPU of redraws

The server keeps, per viewer, the grid it last sent. Each tick it renders the page into a new grid, compares cell
by cell, and emits for each changed run: one cursor move (`ESC[r;cH`, 6-9 bytes), an SGR only when the attributes
differ from the last emitted ones, and the characters.

| Event | Bytes sent (240x67, estimate) |
|---|---|
| Full repaint | 20-35 kB (16 080 cells + attributes) |
| Clock tick (1/s) | about 10 |
| One table row changes | 50-150 |
| One 80x17 box border changes phase (flash) | 400-700 |
| Whole-screen border flash phase | about 1.5 kB |
| Idle minute, nothing wrong | under 1 kB |

Rendering 16 080 cells and diffing them in Python takes a few milliseconds when written with flat arrays; ticks are
event-driven (a state change or a flash phase schedules a render, coalesced to at most 10 per second), not a fixed
frame rate. On the Pi the kernel console draws changed glyphs with software blits: a full 1080p repaint is some
tens of milliseconds on a Pi 4, incremental updates are not measurable.

---

## 3. Recommended design

### 3.1 Components

```
        server: one container (Home Assistant app, Docker or Kubernetes)                 display device
 +--------------------------------------------------------------------------+      +----------------------+
 |  plugins (asyncio tasks)       state store          renderer             |      |  Pi / mini PC / any  |
 |  kubernetes --watch--+      +--------------+     +-------------+         |      |  Linux console       |
 |  icinga ----stream---+----> | items, facts | --> | dashboards  |         |      |                      |
 |  homeassistant --ws--+      | problems     |     | pages       |         | wss  |  ttywall-tty         |
 |  unifi ------poll----+      | ack / mute   |     | cell grid   |---------+----->|  (python3, stdlib)   |
 |  ...                        +------+-------+     | diff / ANSI |  frames |      |    |                 |
 |                                    |             +------+------+         |      |    v                 |
 |  settings store (SQLite, /data) ---+--- schedules ------+                |      |  /dev/tty1 (fbcon)   |
 |    settings, secrets (encrypted), users, displays, runtime state         |      |  blank, setfont      |
 |                                                                          |      |  local DISCONNECTED  |
 |  web: HTTP :8080 / HTTPS :8443                                           |      |  screen              |
 |    web interface + REST API  <---- browser (direct, proxy, or HA ingress)|      +----------------------+
 |    display API (pairing, WebSocket)                                      |
 |    /livez /readyz /metrics                                               |
 |  control: MQTT client  <---> commands                                    |
 |  optional: SSH pty viewer :2222                                          |
 +-----------|--------------------------------------------------------------+
             | MQTT (discovery, state, commands)
             v
       MQTT broker  <---->  Home Assistant  <----  Zigbee button, presence sensor, automations
```

| Component | Job |
|---|---|
| Plugin runtime | Starts one asyncio task per configured plugin instance, restarts it with back-off when it raises, gives it a `Context` (config, secrets, HTTP session, logger, `publish`). |
| State store | In-memory. Holds per source: `items` (things with a severity), `facts` (numbers and strings for widgets), freshness. Detects changes and wakes the renderer. |
| Problem model | Derives the problem list from items, applies user rules, tracks acknowledge/mute, decides what flashes. |
| Settings store | One SQLite file: every setting the web interface edits, encrypted secrets, users and sessions, displays and their key hashes, runtime state (section 16). Produces the typed configuration snapshot the rest of the server runs on. |
| Layout engine | Dashboards = ordered pages; pages = grids of boxes; each box is a widget bound to a plugin instance. Reflows for the viewer's size. |
| Renderer | Draws widgets into a cell grid; per-viewer diff to ANSI for that viewer's terminal profile and theme. |
| Scheduler for displays | Applies time schedules to displays (screen, dashboard, page, theme) and arbitrates them against commands (17.5). |
| Web | One `aiohttp` application on two listeners: the web interface (13), the REST API (15), the display API (3.7), probes and metrics. |
| Control | MQTT discovery + commands (5). |
| SSH viewer | Optional. pty mode only: watch a dashboard from any terminal with `ssh`. |

### 3.2 Language and framework

| | Python 3.13 + asyncio (recommended) | Go | Rust |
|---|---|---|---|
| TUI layer | Own cell grid + differ (about 400 lines). Textual/Rich were considered: Textual is built for one interactive app per terminal with input, focus and CSS; serving several non-interactive remote viewers of different sizes fights the framework. Rich has no per-cell diff output for remote streams | Bubble Tea + Wish (SSH apps) or tcell: mature, frame diffing built in (tcell), Wish serves one program per SSH session out of the box | ratatui (diffing buffer built in) + russh |
| Sources | Everything in the PoC is HTTP/WebSocket/JSON: `aiohttp` does all of it. Talos: call the `talosctl` binary (PoC), gRPC stubs later | client-go informers and the Talos client are native and first-class; best fit for Kubernetes/Talos | kube-rs good; Talos client must be generated |
| Plugin story | Plain Python classes found by entry points or a mounted directory: a private plugin is one file in a ConfigMap. Lowest barrier for home-lab contributors (same language as Home Assistant) | Compiled in; private or third-party plugins need a rebuild or an out-of-process plugin protocol | Compiled in; same |
| Image / memory | ~60-80 MB image, 60-120 MB RSS | ~20 MB image, 20-40 MB RSS | ~10 MB image, 10-20 MB RSS |
| Owner fit | All the owner's projects are Python (stdlib-leaning, pinned and hashed requirements, python-slim images, Helm chart + kustomize). Same tooling, review habits and CI can be reused | new toolchain | new toolchain |
| Display client | Single-file stdlib Python (every Debian-family system ships python3) | static binary to cross-build and ship | same |

Recommendation: **Python**. The work is I/O-bound glue with a 240x67 grid; the plugin story and the owner's existing
practice outweigh Go's smaller footprint. Go (tcell + Wish) is the honest runner-up and the better choice if the
project's centre of gravity ever becomes Kubernetes/Talos depth or very many viewers. To keep that door open and
to allow plugins in any language, v1 adds an **external plugin** type: a process or HTTP endpoint that emits the
same JSON snapshots a Python plugin publishes (section 3.4).

Dependencies: `aiohttp` (HTTP and WebSocket server, source clients), `aiomqtt`, `PyYAML`, `jsonschema`,
`cryptography`, `Jinja2`, and `asyncssh` for the optional viewer; SQLite and scrypt come from the standard
library (18.3). The `kubernetes` plugin talks to the API with `aiohttp` directly (list + watch with bookmarks is
about 150 lines) rather than pulling the large official client.

### 3.3 State and problem model

```
Item      key            "icinga/service/nas1!disk-volume1"   stable identity (source/kind/object)
          title          "nas1 / disk-volume1"
          severity       ok | info | warn | crit | unknown
          detail         one line of text
          since          when it entered this severity
          upstream_ack   true when the source says it is acknowledged or in a downtime
          labels         {host: nas1, ...}        for rules and grouping
Fact      key -> value (number/string/series)     "unifi/wan/latency_ms": 9
Source    last_ok, last_error, interval, state    fresh | stale | failed | auth_failed
```

- A **problem** is an item with severity warn or crit (or a source in `failed`/`stale`, which yields one
  synthetic item per source, severity unknown).
- **Acknowledge** is ttywall's own, per problem key: acknowledged problems stay visible and coloured but never
  flash. An acknowledge ends when the problem resolves, when its severity rises, or after `ack_ttl` (default 24 h).
  `upstream_ack` counts as acknowledged. "Acknowledge all" acknowledges everything currently open.
- **Mute** is global and timed (default 30 min): nothing flashes, the footer shows "MUTED until HH:MM".
  New crit problems still break through after `mute_breakthrough` if configured (`mute_max` is the longest mute that can be set).
- **Flash policy** (defaults, configurable per severity): crit = section border flashes at 1 Hz AND the outer
  screen border flashes, until acknowledged; warn = section border steady amber, no flash; unknown = grey
  border, "STALE" tag. Flashing never exceeds 1 Hz (well below the 3 Hz photosensitivity limit).
  Optional `flash_decay`: after N minutes an unacknowledged crit stops flashing and stays solid red.
- **User rules** (config, evaluated after the plugin): match on source, key glob and labels; actions: `ignore`,
  `cap: warn`, `raise: crit`, `rename`, `for: 5m` (must persist before it counts). No expression language in v1.
- **Persistence**: acknowledges, mute, and per display the current dashboard, page, screen state and last
  commands are rows in the settings store (table `runtime`, section 16), written debounced. Losing them fails
  safe (problems flash again). The policy values in this section are settings, edited on the Alerts page (17.6).
- ttywall is a display, not an alerting system: it sends no notifications. Home Assistant can, from the
  problem sensors (section 5).

### 3.4 Plugin interface (plugin API version 1)

The plugin contract is the part of ttywall that other people, and AI coding agents, write code against. It is
therefore small, explicit and versioned. Everything a plugin may import is re-exported from one module,
`ttywall.plugin_api`; anything else in the package is internal and may change without notice.

```python
from ttywall.plugin_api import (                # the whole public surface
    API_VERSION,                                # (1, 1): major, minor
    Plugin, Context, Snapshot, Item, Severity, AuthError,
    SourceView, Canvas, TermProfile, Column,    # for widgets
    big_number, big_size, fit_scale,            # big block digits (1.1)
)

class IcingaPlugin(Plugin):
    api = 1                                     # major plugin API version this plugin was written for
    name = "icinga"                             # type name used in settings
    title = "Icinga 2"                          # shown in the web interface
    config_schema = {...}                       # JSON Schema of the instance's options (below)
    secrets = {"password": "API user password"} # secret option names -> label; values never in config
    default_interval = 30
    widgets = {"summary": IcingaSummary, "problems": IcingaProblems}

    async def poll(self, ctx: Context) -> Snapshot:          # simplest form: called every ctx.interval
        ...
    # or: async def collect(self, ctx) -> AsyncIterator[Snapshot]   (own loop)
    # or: async def run(self, ctx) -> None                          (streams; calls ctx.publish)

    async def test(self, ctx: Context) -> str:               # optional: one cheap authenticated request,
        ...                                                   # returns a one-line result for "Test" in the UI
```

| Part | Contract |
|---|---|
| `Snapshot(items, facts, partial=False, removed=())` | `partial=False` replaces the instance's whole item and fact set; `partial=True` merges by key and deletes `removed` (for event streams). The store diffs by key; the plugin never thinks about rendering or flashing. |
| `Item(key, title, severity, detail, since, upstream_ack, labels)` | `key` = `"<kind>/<object>"`, unique and stable within the source (the store adds the source id). `severity`: `ok`, `info`, `warn`, `crit`, `unknown`. `upstream_ack` true when the source says acknowledged or in downtime. `labels` feed user rules and grouping. |
| Facts | `key -> number, string or list of numbers` for widgets. Never a secret, never a raw API answer. |
| `ctx.config` | The instance's validated options (read-only mapping). |
| `ctx.secret(name)` | The secret's value at call time, from wherever it is stored (encrypted store, `*_file`, `*_env`: the plugin cannot tell and must not care). Call it when needed, do not cache it across reconnects (rotation). |
| `ctx.http(verify=, ca_file=, fingerprint=, timeout=)` | The source's shared `aiohttp` session: one per source, concurrency cap, redaction of credentials in logged URLs and headers, request metrics. The plugin never creates its own session and never closes this one. |
| `ctx.publish`, `ctx.set_status`, `ctx.interval`, `ctx.logger` | Publish a snapshot; keep-alive for streams with nothing new (`set_status(fresh)` at least once per interval); the configured interval; a logger that carries the instance id. |
| Errors | Raise `AuthError` when credentials are rejected: the source becomes `auth_failed` and is not retried quickly (avoids lock-outs). Any other exception: `failed`, restart with exponential back-off up to 5 min. Messages must not contain secrets. A plugin does not catch-and-hide errors to "stay green". |
| Widgets | `factory(options) -> widget`; `widget.render(view, canvas, caps)`. `view` is a read-only snapshot of that instance's items and facts, `canvas` a clipped region with helpers (`text`, `table`, `kv`, `bar`, `spark`), `caps` the terminal profile (colours by role, glyph set). Must render sensibly from 40x8 up; tables drop low-priority columns when narrow. Widgets do no I/O and draw no borders. Colours are named roles from the theme (17.3), not palette numbers. A widget may declare `options_schema` so the page editor can offer its options. |
| Severity mapping | Lives in the plugin (it knows what CRITICAL means for its source), with defaults the instance can override (`severity: {ap_offline: info}`); the overridable names are listed in `config_schema`. |
| Read-only | A plugin only reads from its source. No write call of any kind, ever (section 8). |

**`config_schema` drives the web form.** Settings are edited in the web interface (D17), so the schema is also
the form definition. Supported: `type` string/integer/number/boolean, `enum`, `default`, `title`,
`description`, `minimum`/`maximum`, `format: uri`, arrays of strings, arrays of objects with simple properties (as rows), one level of nested object, and `required`.
Extensions under the `x-ttywall` key: `order` (field order), `group` (form section), `advanced: true` (collapsed),
`unit`. Secret options are NOT in `config_schema`: they are listed in `secrets`, rendered as write-only
password fields, stored encrypted (3.9), and in a bootstrap file given as `<name>_file` / `<name>_env`. The
common options `id`, `type`, `interval`, `verify`, `ca_file` are added by the runtime and must not be redeclared.

**Versioning.** `API_VERSION = (major, minor)`. Minor versions only add (new optional attributes, new canvas
helpers, new context methods). A plugin states the major version it was written for (`api = 1`). At load the
runtime refuses a plugin with a different major version with a clear message in the log and in the web
interface, and never crashes because of it. A major version is kept working for at least two minor releases
of ttywall after its successor appears, with a deprecation warning. A contract test suite
(`tests/plugin_api/`) pins the public surface: it fails when a name, signature or documented behaviour of
`ttywall.plugin_api` changes without a version bump.

**Discovery.** Built-ins in `ttywall.plugins`; third-party by Python entry point group `ttywall.plugins`; local
files from `TTYWALL_PLUGIN_DIRS` (a directory of `.py` files: a ConfigMap mount in Kubernetes, a bind mount in
Docker, `/config/plugins` in the Home Assistant app). Loading a plugin runs its code in the server process:
plugin directories are a process setting, never something the web interface can point elsewhere.

**External plugins (v1).** `type: exec` (a command that prints one JSON snapshot per line on stdout) or
`type: http_snapshot` (an endpoint returning the snapshot JSON). Same schema as `Snapshot`, published as
`docs/snapshot.schema.json`; a generic `table` widget renders the items. This is the route for other languages.

Several instances of one plugin are allowed (`id` differs): two UniFi sites, two clusters.

**Documentation for plugin authors, human and AI (section 19).** The table and rules above are the source for
`docs/plugins.md`; the option tables in it are generated from each plugin's `config_schema` and `secrets`, and
the list of public names from `ttywall.plugin_api.__all__`, so the document cannot drift from the code.

### 3.5 Configuration

Configuration has two parts with different owners.

**Process settings** decide how the process starts and how it can be reached. They come only from environment
variables, command-line flags or the `server:` block of the bootstrap file, never from the web interface (a wrong
value there would lock the administrator out, and most need a restart):

| Variable | Default | Meaning |
|---|---|---|
| `TTYWALL_DATA_DIR` | `/data` | Database, keys, certificates, backups. |
| `TTYWALL_CONFIG` | `/config/ttywall.yaml` if it exists | Optional bootstrap file (below). |
| `TTYWALL_HTTP_LISTEN` | `0.0.0.0:8080` | Plain HTTP listener. Empty disables it. |
| `TTYWALL_HTTPS_LISTEN` | `0.0.0.0:8443` | TLS listener. Empty disables it. |
| `TTYWALL_TLS_CERT_FILE`, `TTYWALL_TLS_KEY_FILE` | unset | Certificate for the TLS listener. Unset: a self-signed one is created in `/data/tls/` at first start. |
| `TTYWALL_TRUSTED_PROXIES` | unset | CIDR list. Only from these peers are `X-Forwarded-*` headers (and the proxy-auth header, 14.4) believed. |
| `TTYWALL_ALLOWED_HOSTS` | unset | Comma or space separated host names. While the default `admin` password is unchanged (a fresh install), sign-in is accepted only when the `Host` header is an IP literal, `localhost` or one of these names, so that a DNS-rebinding page cannot reach the default login. Has no effect once the password was changed. |
| `TTYWALL_ALLOW_EXEC` | unset | `1` allows sources of type `exec`, `file` only those declared in the bootstrap file (commands run on the server as the ttywall user; docs/plugins/exec.md). Without it they never run and the web interface refuses to add or change one. Never settable in the web interface. |
| `TTYWALL_SECRET_KEY`, `TTYWALL_SECRET_KEY_FILE` | unset | Master key for secrets at rest (3.9). Unset: generated in `/data/secret.key`. |
| `TTYWALL_ADMIN_PASSWORD` | `admin` | Password of the first administrator `admin`. Unset: `admin`, shown on the login page and changed at first login (14.2). |
| `TTYWALL_ADMIN_PASSWORD_FILE` | unset | Same, read from a file (declarative set-ups, Kubernetes Secrets). |
| `TTYWALL_CONFIG_READONLY` | `false` | `true`: the web interface cannot change configuration at all, only control (acknowledge, mute, page, screen). |
| `TTYWALL_PLUGIN_DIRS` | unset | Directories of extra plugin files. Code is never loaded from a path set in the web interface. |
| `TTYWALL_HA_MODE` | `auto` | Home Assistant app mode (5.4): `auto` = on when `SUPERVISOR_TOKEN` is set and `/data/options.json` exists. |
| `TTYWALL_LOG_LEVEL` | `INFO` | |
| `TTYWALL_LOG_FORMAT` | `text` | `json`: one JSON object per log line (`time`, `level`, `logger`, `message`, `source` = the plugin instance id on lines from a plugin task, `exc` = exception type only, no traceback). Messages are redacted as in the log tail (About page). |

**Application settings** are everything else: sources, dashboards, pages, themes, schedules, displays, alert
behaviour, rules, MQTT, login methods, backup. They live in the settings store and are edited in the web
interface. They are built from three layers, later ones winning:

1. Built-in defaults (one dashboard with the `clock` and problem widgets, theme `dark16`, alert defaults).
2. The **bootstrap file**, optional: the same YAML shape as before. Every object it declares (a source by `id`,
   a page, dashboard, theme, schedule, display by name; a settings section such as `mqtt:` or `problems:`) is
   written into the store at start and on reload (SIGHUP or file change) with origin `file`.
3. Objects created or changed in the web interface, origin `ui`.

Rules that make the two origins coexist:

- An object with origin `file` is **locked in the web interface**: shown, greyed out, labelled "managed by the
  configuration file". The file always wins for what it declares; the web interface cannot make it drift.
- An object that disappears from the file is deleted from the store (it was file-managed). Objects with origin
  `ui` are never touched by the file. A name clash is resolved in favour of the file, and logged.
- The web interface can export everything as YAML in the file's schema (secrets become `*_file:`
  placeholders), so a set-up built by clicking can be moved into Git later.
- Pure GitOps: declare everything in the file and set `TTYWALL_CONFIG_READONLY=true`. Pure click-ops (the Home
  Assistant app's default): no file at all.

Validation is the same on every path: JSON Schema per section and each plugin's own `config_schema`. A bad
bootstrap file at start is a clear error and exit (never a half-running dashboard); a bad file at reload or a bad
request from the web interface is rejected and the running configuration stays. Web forms for sources are
generated from the plugins' schemas, so a new plugin needs no web code.

Applying a change: validate, write one transaction, bump the configuration revision, build a new configuration
snapshot and hand it to the same diff-and-apply path a file reload uses (only the affected plugin tasks, pages
or displays restart). The last 20 revisions are kept (who, when, what) and any of them can be restored from the
web interface.

The bootstrap file, for those who want one:

```yaml
server:                         # process settings; environment variables win
  http: {listen: "0.0.0.0:8080"}
  https: {listen: "0.0.0.0:8443"}
  trusted_proxies: [198.51.100.0/24]

general: {timezone: Etc/UTC, instance: ttywall}

mqtt:
  host: mqtt.example.com
  port: 1883
  username_file: /secrets/mqtt/username
  password_file: /secrets/mqtt/password
  discovery_prefix: homeassistant

problems: {ack_ttl: 24h, mute_default: 30m, flash: {crit: until_ack, warn: none}}

plugins:
  - {id: k8s, type: kubernetes}                          # in-cluster ServiceAccount
  - id: icinga
    type: icinga
    url: https://icinga.example.com:5665
    username: ttywall
    password_file: /secrets/icinga/password              # files and env names only: never a secret value
    ca_file: /secrets/icinga/ca.crt

rules:
  - {match: {source: k8s, key: "pod/ci/*"}, action: ignore}
  - {match: {source: unifi, labels: {type: ap}}, cap: warn}

pages:
  overview:
    grid: {cols: 12, rows: 12}                           # logical grid, mapped onto the viewer's cells
    boxes:
      - {widget: problems,        at: [0, 0, 6, 3]}      # x, y, w, h in grid units
      - {widget: unifi.summary,   at: [6, 0, 3, 3]}
      - {widget: k8s.nodes,       at: [0, 3, 4, 3]}

dashboards:
  main:
    pages: [overview, kubernetes, network]
    rotate: {every: 0}                                   # seconds; 0 = only on command
    theme: dark16

schedules:
  - {id: night, displays: [desk-1], days: all, from: "23:00", to: "07:00", set: {screen: off}}

displays:
  desk-1:
    dashboard: main
    font: {face: Terminus, size: 8x16}
    api_key_file: /secrets/displays/desk-1               # optional: a key you created, instead of pairing
```

### 3.6 Renderer details

- Cell = (codepoint, fg 0-15, bg 0-15, bold). Grid = flat arrays (`array('H')`, `bytearray`) for speed.
- Per viewer: last-sent grid, terminal profile, size, current page, flash phase. Different viewers may show
  different pages; rendering is cached per (page, size, profile, theme, phase).
- Built (M14, 17.8): a viewer whose keyboard is in use also has view state (focus, selection, scroll, overlay,
  hint bar). It is drawn as a layer over a copy of the cached page grid for that viewer alone; viewers without
  view state share the cache as before.
- Flash: a 1 Hz phase clock exists only while something flashes. Phase A draws alert borders in bright red
  double lines, phase B in dark red; only those cells differ, so the differ emits only them.
- Attach sequence (display client or pty viewer): reset attributes, set the theme's palette, hide cursor, disable wrap,
  clear, full paint. Detach: restore cursor and wrap (pty mode only).
- A full repaint is sent on attach, on resize, on page change, every 5 minutes, and when the client asks
  (`R` frame).
- Golden-frame tests: render a fixed state at fixed sizes and compare text + attributes against files in
  `tests/golden/`; a second test replays the emitted ANSI through a tiny terminal model and checks it equals
  the target grid (proves the differ).

### 3.7 Transport: the display API

The display API is part of the web application (same listeners, same process). It has two halves: enrollment
(plain HTTPS requests) and the stream (one WebSocket). `docs/wire.md` is the normative description.

**Listeners and TLS**

| Listener | Default | Purpose |
|---|---|---|
| `http` | `:8080`, plain | Target for whatever terminates TLS in front: Home Assistant ingress, a Kubernetes Ingress/HTTPRoute, a reverse proxy. Also probes and metrics. |
| `https` | `:8443`, TLS | Direct access without a proxy, for displays and browsers. Certificate: the files given, else a self-signed ECDSA P-256 certificate created once in `/data/tls/` (10 years; it is part of backups). |
| `ssh` | off (`:2222`) | Optional pty viewer (end of this section). |

Display traffic carries a bearer key, so it is accepted only when it is protected: on the `https` listener, or
on `http` when the request comes from a trusted proxy that says `X-Forwarded-Proto: https`. Plain HTTP for
displays must be switched on explicitly (`displays.allow_plaintext`, off by default; the web interface then
shows a standing warning). The secure default costs the user nothing, because pairing learns the pin by itself.

How the client decides whom to trust, per server URL:

| URL | Trust |
|---|---|
| `https://ttywall.example.com` behind a proxy with a public certificate | The system trust store, with host name check. No pin (certificates renew every few weeks). |
| `https://192.0.2.10:8443`, the server's own certificate | Trust on first use at pairing: the client records the SHA-256 of the certificate it saw and shows its first 16 hex digits next to the pairing code; the web interface shows the server's real fingerprint in the approval dialog. From then on the client refuses any other certificate ("SERVER IDENTITY CHANGED", no retry storm, no key sent). The install script can also be given the pin up front (`--pin`), which removes the trust-on-first-use step. |
| `http://...` | Nothing. Only if the server allows it; the client's screens say "unencrypted". |

The pin is checked after the TLS handshake and before anything is sent. A planned certificate change is
announced to connected clients as an extra pin (`C {"pin": ...}`) before the switch.

**Enrollment by pairing** (the default; modelled on the OAuth device flow)

1. An administrator opens **Displays > Add display** in the web interface. That opens a pairing window (10
   minutes). Outside a window the server refuses pairing requests, so nothing on the network can queue up
   requests unseen.
2. The client, having a server URL and no key, calls `POST /api/v1/pair/start` with its host name, size,
   capabilities and client version. Answer: a pairing id, a secret poll token, and a code such as `K7QF-3MXD`.
3. The client draws the code full-screen (and prints it, when run from the install script). The dialog in the
   web interface lists pending requests with code, host name, address and size.
4. The administrator picks the request whose code matches the screen, names the display, chooses its
   dashboard, and approves.
5. The client, polling `POST /api/v1/pair/poll` every 3 s with its poll token, receives the display's API key
   exactly once, stores it (mode 0600) with the pin, and connects.

The code is not a secret: it only lets a human match a request to a physical screen. The poll token is the
secret that ties the issued key to the device that asked. Limits: at most 10 pending requests, 10 minutes
lifetime, rate limit per address.

Alternatives to pairing: **Displays > Add display > Create key** shows a new key once, to paste into the install
script (`--key-file`); a bootstrap file can name a key file per display (3.5).

**API keys**

- Format `ttw_<8-char id>_<43 chars>` (32 random bytes, base64url). The server stores only the SHA-256 of the
  key and its 8-character id. A fast hash is right here: the key is random, not a password.
- One key per display; the key identifies the display. It can do one thing: open that display's stream.
- Revoke (or disable the display): the live session is closed at once and the key never works again.
- Rotate: the server sends the new key inside the authenticated stream (`C {"rekey": ...}`), the client stores
  it and confirms in its next status frame; the old key stops working on confirmation, or after 24 h.
- Sent only in the `Authorization` header, never in a URL; never logged (the 8-character id is).

**The stream**

`GET /api/v1/display/ws` with `Authorization: Bearer <key>`, upgraded to a WebSocket. Each binary message is one
frame: 1 byte type + payload. The types are those of the PoC:

| Frame | Direction | Payload |
|---|---|---|
| `J` hello | client -> server, first | JSON: protocol version (2), client version, cols, rows, term profile, capabilities (`blank`, `font`, `rekey`), current font, fonts available |
| `D` data | server -> client | Bytes to write to the tty unchanged |
| `H` heartbeat | server -> client, every 2 s | Server time (the client shows no data without recent heartbeats) |
| `C` control | server -> client | JSON, one of a fixed set: `screen`, `identify`, `reconnect`, `font`, `name`, `rekey`, `pin`; planned (M14): `keys` |
| `S` status | client -> server, every 30 s and on change | JSON: screen state, size, font, client uptime, temperature, throttled flags, link state |
| `R` repaint | client -> server | Ask for a full repaint (after the client drew something itself) |
| `K` key (built, M14) | client -> server | JSON `{"k": "<name>"}`: one key from a closed set of names, sent only after the server asked for keys with `C {"keys": ...}` and only if the name is in the list it gave (17.8) |

- The behaviours proven in the PoC are kept as they are: the client treats "no frame for 10 s" exactly like a
  closed connection (this catches a hung server that still holds the TCP session); it draws DISCONNECTED itself;
  the server commands blanking; the client asks for repaints; reconnect back-off 1, 2, 5, 10 s.
- The control set is closed. There is no frame that runs a command, writes a file other than the client's own
  key and pin, or updates the client. A font name is checked against a pattern and must exist in the system
  font directory (4.4).
- Input goes one way and stays inert (planned, M14): a `K` frame carries a key name, never bytes typed, and
  the server maps names to a fixed table of actions (17.8). Capability `keys` in `J`; the protocol version
  stays 2, and neither an old server nor an old client ever sees the new frame or control.
- A second connection with the same key replaces the first. The server closes sessions whose write buffer
  exceeds 256 kB, and closes with a specific code for "key revoked", "replaced", "protocol error" and "shutting
  down" so the client can say why on its own screen.
- Limits: `max_viewers` (default 8) in total.

**Exposure per deployment**

| Deployment | Web interface | Displays connect to |
|---|---|---|
| Home Assistant app | The sidebar panel (ingress -> `:8080`). Optionally the direct port. | Host port 8443 (published by default), the server's own certificate, pinned. |
| Docker | `:8443` directly, or `:8080` behind a reverse proxy | The same address as the web interface. |
| Kubernetes | Ingress/HTTPRoute -> Service `ttywall-http` | Either the Ingress host name (`wss://ttywall.example.com`, public certificate, no extra Service), or a LoadBalancer Service on 8443 (pinned certificate, works while the ingress controller is down). |

Heartbeats every 2 s keep proxies from closing an idle WebSocket (**VERIFY (M8)** through nginx, Traefik and an
Envoy-based gateway with default time-outs).

**SSH pty viewer (optional, off by default).** `ssh -t -p 2222 view@host`: the embedded `asyncssh` server,
public-key only, pty sessions only; shell, exec, SFTP, forwarding and every subsystem refused. Viewer keys are
added in the web interface (**Settings > Viewer keys**), each bound to a dashboard. Keys: `q` quits, digits
switch page, `n` next page, `a` acknowledges (M14 gives it the key table and the per-key keyboard mode of
17.8). It exists because watching a dashboard with nothing but `ssh` is
handy during development; the framed SSH subsystem of the PoC is removed (section 18). The same client that
drives a console also runs in any terminal window (`ttywall-tty --view`), which covers the laptop case without
SSH.

### 3.8 Packaging: one image, three targets

One multi-arch image (`linux/amd64`, `linux/arm64`; Home Assistant calls the second `aarch64`) built from
`python:3.13-slim`, pinned by digest, with hashed Python requirements.

| | Home Assistant app | Docker | Kubernetes |
|---|---|---|---|
| Delivered as | An entry in the owner's app repository: `config.yaml`, translations, docs, icon. It names the image; it builds nothing | `compose.yml` in this repository | Helm chart `charts/ttywall` + kustomize in `deploy/kubernetes` |
| Data | `/data` (the app's own, in Home Assistant backups) | A named volume on `/data` | PVC on `/data`, now on by default (the database lives there); `emptyDir` only for trying it out |
| Bootstrap file | None by default (optional `/config/ttywall.yaml`) | Optional bind mount | Optional ConfigMap |
| Starts as | root, then drops to uid 10001 after fixing `/data` ownership | The same, or `user: 10001` | uid 10001 from the start (`runAsNonRoot`), read-only root filesystem, all capabilities dropped |
| Web interface | Ingress panel in the sidebar | Port 8443 or a reverse proxy | Ingress/HTTPRoute |
| Sign-in | Home Assistant's (14.3) | Local users, first-run setup | Local users or OIDC / proxy header |
| MQTT | Asked from the Supervisor (5.4) | Entered in the web interface | Web interface, or bootstrap file + Secret |
| Display port | Host port 8443 | Port 8443 | Ingress host name or LoadBalancer 8443 |
| Master key for secrets | Generated in `/data` | Generated in `/data`, or an environment variable | A Secret (`secretKey.existingSecret`), required by the chart |

- **Entrypoint.** The image has no `USER` line. `python -m ttywall` checks its uid: as root it creates and
  chowns `/data`, then drops to uid/gid 10001 (`setgroups`, `setgid`, `setuid`) before opening any socket or
  file; as non-root it just runs. This one rule serves all three platforms (the convention of the owner's
  other Home Assistant apps). **VERIFY (M9)** under the Supervisor, rootless Docker and Pod Security
  `restricted`.
- **Kubernetes.** Deployment with 1 replica, `strategy: Recreate` (two copies would fight over the database,
  the MQTT client id and the display sessions). Requests `cpu: 20m`, `memory: 128Mi`; memory limit 256Mi; no CPU
  limit. `emptyDir` on `/tmp`. ServiceAccount + ClusterRole `ttywall-reader` (get/list/watch on the resources
  of section 1.1; CRDs only for enabled plugins). No Secret access; a CI test renders the chart and fails if any
  rule contains `secrets`, `*` or a write verb. Services: `ttywall-http` (ClusterIP 8080) and, optional,
  `ttywall-display` (LoadBalancer 8443). Optional templates: `ServiceMonitor`/`VMServiceScrape`,
  `HTTPRoute`/`Ingress`, the Talos `ServiceAccount` CR, the SSH viewer Service. Chart Secrets via
  `existingSecret` only (GitOps renderers cannot `lookup`).
- **SQLite needs a real file system**: a ReadWriteOnce block volume or a local path. Not NFS/SMB (locking).
- **Talos plugin packaging** is unchanged: the `talosctl` binary from the official image as an image volume or
  an init-container copy; v1 isolates the credential in a sidecar that writes a JSON summary to a shared
  `emptyDir`. This plugin is Kubernetes-only.
- Probes: liveness `/livez` (event loop and render loop alive), readiness `/readyz` (settings loaded, listeners
  up).

### 3.9 Secrets

Two ways in, one way out (`ctx.secret(name)`).

| | Entered in the web interface | Declared in the bootstrap file |
|---|---|---|
| Where the value lives | Settings store, table `secrets`, encrypted | Outside ttywall: a file (`*_file:`, a mounted Kubernetes Secret) or an environment variable (`*_env:`) |
| Rotation | Type a new value; the plugin instance restarts | Replace the file; it is re-read at next use (no restart) |
| Shown back | Never. The API answers `{"set": true, "updated": <time>}` | Never; the web interface shows "from file" |

- **Encryption at rest**: AES-256-GCM (`cryptography`), a random nonce per value, and the owning object and
  field name as associated data, so a ciphertext cannot be moved to another field. The master key (32 random
  bytes) comes from `TTYWALL_SECRET_KEY[_FILE]`, else it is generated at first start in `/data/secret.key`
  (mode 0600).
- **What this protects, plainly.** With the key outside `/data` (a Kubernetes Secret, a Docker secret), a copy
  of the database or of a backup reveals no credential. With the generated key next to the database, it
  protects against leaks of the database file alone (a downloaded backup, an export attached to an issue), not
  against someone who can read the whole volume. Nothing in software protects a running process's credentials
  from the host's administrator.
- **A lost master key is not fatal**: values that cannot be decrypted are marked "needs re-entry", their
  sources show `auth_failed`, everything else works.
- `ttywall secrets rekey` re-encrypts every value under a new key.
- Never in logs, `/api/v1/state`, metrics, configuration export, the configuration history, or error messages.
  A test collects every stored secret value and searches every API answer, the export, a backup's readable
  parts and the log for it.
- Also secret, also in `/data`, as files rather than rows: the TLS private key, the SSH viewer host key.
- Kubernetes: Secrets are created by hand or by a secrets operator (`kubectl create secret generic ...`, never a
  plain `kubectl apply` of a manifest with data, which leaves the values in the last-applied annotation). The
  chart mounts each under `/secrets/<id>/` from `secrets.<id>.existingSecret`, without `subPath`, so rotation
  works.

### 3.10 Observability

- `/metrics` (Prometheus text): `ttywall_source_up{source}`, `ttywall_source_last_success_timestamp_seconds`,
  `ttywall_source_request_seconds` (histogram), `ttywall_problems{severity,acked}`, `ttywall_viewers`,
  `ttywall_display_connected{display}`, `ttywall_display_screen_on{display}`, `ttywall_tx_bytes_total{display}`,
  `ttywall_render_seconds`, `ttywall_mqtt_connected`, `ttywall_build_info`, `ttywall_config_revision`,
  `ttywall_auth_failures_total{kind}`, `ttywall_pairing_requests`, `ttywall_backup_last_success_timestamp_seconds`,
  `ttywall_secrets_undecryptable`.
- Example alert rules shipped in the chart (off by default): a source down for 10 min, the main display
  disconnected for 10 min during the day, MQTT disconnected for 10 min.
- Logs: one line per event, JSON optional; plugin name on every line; no payload dumps at info level.
  Sign-ins, configuration changes, pairing and key events also go to the audit log (16.1).
- On screen: every box shows data age when late; the footer shows "sources 13/14 fresh"; the `self` plugin can
  be a box on a detail page (collector table: last success, duration, error).

---

## 4. The display device

The reference device is a Raspberry Pi 4 on Raspberry Pi OS Lite 64-bit; the same client and installer run on
any Debian-family Linux with a console. The device holds no data worth keeping: if its disk dies, re-install,
run the installer and pair again (about 10 minutes). Everything here ships in `client/` (the PoC's `pi/`
directory, renamed) and in `docs/display-device.md`.

| Device | Status | Notes |
|---|---|---|
| Raspberry Pi 4 / 5 / Zero 2 W, Raspberry Pi OS Lite 64-bit (current Debian base) | First target, tested at every release | Sections 4.2 and 4.7 are Pi-specific. |
| Mini PC or laptop with Debian 12+ or Ubuntu Server 22.04+ (amd64, arm64) | Supported | Kernel options go through GRUB instead of `cmdline.txt`; no Pi firmware settings; a laptop's backlight is one more blanking method. |
| Other distributions (systemd, a VT, Python >= 3.9, `setfont`) | Manual install documented, not tested | The installer refuses and prints the manual steps. |
| No console at all: a terminal window, tmux, a serial terminal | `ttywall-tty --view` | No blanking, no font control; `xterm` profile. |

### 4.1 One installer script

`ttywall-client-install.sh` is a single POSIX `sh` file with the client (`ttywall-tty`), the systemd unit and
the small configuration snippets embedded in it. It is generated at release time from the files in `client/`,
so there is one thing to download and nothing else to fetch.

**Where to get it**

| Source | For | Integrity |
|---|---|---|
| The ttywall server itself: `GET /client/install.sh` (also `/client/ttywall-tty`), no login needed | The normal path. The file always matches the server's version. **Displays > Add display** shows the exact commands, with this server's URL, its certificate pin and the script's SHA-256 filled in | The SHA-256 is copied from the authenticated web interface, so the download itself may come over a not-yet-trusted connection |
| The GitHub release: the same file, plus `SHA256SUMS` and a signature | Installing before the server exists; audits | Checksum file and signature (cosign, v1) |

The served file is byte-identical to the release asset (the server URL is passed as a flag, not patched into
the script), so one checksum covers both sources.

The documented way is **download, verify, run**:

```sh
curl -fsSLk -o ttywall-client-install.sh https://192.0.2.10:8443/client/install.sh
echo "3f1c...e9  ttywall-client-install.sh" | sha256sum -c
sudo sh ttywall-client-install.sh --server https://192.0.2.10:8443 --pin sha256:9a41...
```

`curl ... | sudo sh` is not documented and not recommended: nothing is verified, and the script needs a
terminal for its questions. It is still safe against a cut-off download (the whole body is one function called
on the last line), and piped use works when every answer is given as a flag.

**What it does** (each step is skipped when already done; `--dry-run` prints the plan and changes nothing)

| Step | Raspberry Pi OS | Generic Debian/Ubuntu | Skip with |
|---|---|---|---|
| Check OS, architecture, Python >= 3.9, systemd, a usable VT | yes | yes | - |
| Packages: `python3`, `kbd`, `console-setup`, the Terminus console fonts | apt | apt | `--no-packages` |
| User `ttywall` (no password, no shell; groups `video`, `tty`) | yes | yes | - |
| `/usr/local/bin/ttywall-tty`, `/etc/ttywall/client.conf` (kept if present), `/var/lib/ttywall/` (0700) | yes | yes | - |
| Unit `ttywall-display.service` on tty1; `getty@tty1` masked; no gettys on other VTs (4.5) | yes | yes | `--tty` picks another VT |
| Default console font and size (4.4) | yes | yes | `--no-font` |
| Quiet console: kernel arguments of 4.3 | `/boot/firmware/cmdline.txt` | `/etc/default/grub.d/ttywall.cfg` + `update-grub` | `--no-boot-config` |
| Display mode and firmware settings (4.2) | `cmdline.txt` `video=`, `config.txt` | not touched | `--no-boot-config` |
| Blanking: permission to write the framebuffer/backlight blank file (udev rule), method probe (4.6) | yes | yes | - |
| Low-write settings and watchdogs (4.7) | yes | journald and `noatime` only | `--no-low-write` |
| Console keys (planned, M14; 17.8): `kernel.sysrq = 0`, `ctrl-alt-del.target` masked, `CtrlAltDelBurstAction=none`, power/suspend/reboot keys ignored by logind | yes | yes | `--keep-console-keys` |
| Firewall rules (4.8) | off unless `--firewall` | off unless `--firewall` | - |
| Enrollment: pair with the server, or store a given key (below) | yes | yes | `--no-pair` |
| Start the service; say whether a reboot is needed (boot settings changed) | yes | yes | `--no-start` |

Every file it writes or edits is recorded in `/var/lib/ttywall-install/manifest` (a directory only root writes,
apart from the `ttywall` user's state directory; #877) with a copy of the original
(`*.ttywall-orig`), and edits to shared files (`cmdline.txt`) are single marked changes. That is what makes
re-runs idempotent and uninstall exact.

**Enrollment from the installer.** The shell script contains no TLS or API logic; it runs
`ttywall-tty --pair`, the client's own pairing code (one implementation, in Python, tested). The pairing code
appears both on the monitor and in the terminal where the installer runs; the installer waits until the
administrator approves it in the web interface (or `--pair-timeout` passes) and reports the display's name.
With `--key-file` (or the key on standard input) it stores the given key instead and pairing is skipped. The
key is never accepted as a command-line argument (it would show in the process list and shell history).
Server identity: `--pin sha256:...` is checked on first contact; without it the fingerprint seen is printed for
comparison with the one in the web interface.

**Modes and flags**

| Invocation | Does |
|---|---|
| `install.sh --server URL [--pin P] [--name N]` | Install or repair. Asks for a missing server URL when run on a terminal. |
| `install.sh --upgrade` | Replace the client and unit with this script's version, apply new steps, restart the service. Configuration, key and pin are kept. |
| `install.sh --pair` | Forget the stored key and pair again (new server, revoked key, restored server without its certificate). |
| `install.sh --status` | What is installed, versions, service state, server reachability, pin and trust mode, blanking method found, console size. Changes nothing. |
| `install.sh --uninstall [--purge]` | Stop and remove the service and client, restore every recorded original (getty on tty1, boot arguments), remove the user. `--purge` also deletes the configuration and the key. |
| `--yes`, `--non-interactive` | Never ask; fail with a clear message when an answer is missing. For Ansible, cloud-init, image builders. |
| `--key-file F`, `--no-pair`, `--pair-timeout S` | Enrollment without a person at the terminal: provision a key made in the web interface, or install now and pair later (the screen shows the pairing code whenever a pairing window is open). |
| `--font FACE:SIZE`, `--tty /dev/ttyN`, `--blank-method M`, `--dry-run`, `--version` | As named. |

Exit codes: 0 done, 2 usage, 3 unsupported system, 4 server unreachable or identity mismatch, 5 pairing timed
out or denied, 6 reboot required (with `--non-interactive`, so automation can act on it).

**What changes from the PoC's `pi/setup.sh`.** That script covers a fraction of this section: it installs the
client and unit, creates the user and masks the getty. It does none of the console, font, boot, blanking,
low-write or watchdog steps (4.2-4.7), which the PoC left to be done by hand, and it has no upgrade, status or
uninstall. Its SSH parts go away entirely: `openssh-client`, `ssh-keygen`, `ssh-keyscan`/`known_hosts`, the
`--host/--port/--display-id` options and the "paste this public key into the server config" ending. Kept: POSIX
`sh`, the idempotent style, the user and unit handling, "configuration is written only when missing".

### 4.2 Display over HDMI -> DVI (Raspberry Pi)

- Use the Pi 4's **HDMI0** port (the micro-HDMI next to the USB-C power socket): the console lands there.
- A passive HDMI->DVI-D adapter or cable is enough; 1920x1080@60 fits single-link DVI. DVI carries no audio and
  no CEC, so the only way to "switch off" the monitor is to stop the video signal (DPMS); the monitor then goes
  to standby by itself.
- Current Raspberry Pi OS uses the KMS driver (`dtoverlay=vc4-kms-v3d`). Under KMS the old firmware settings
  `hdmi_group`, `hdmi_mode`, `hdmi_drive` are ignored, and `vcgencmd display_power` does not work. The mode is
  set on the kernel command line. In `/boot/firmware/cmdline.txt` (one single line), add:

  ```
  video=HDMI-A-1:1920x1080M@60D
  ```

  `D` forces the digital output on even when hot-plug detect is missing (some adapters, or a monitor that is
  off at boot); it replaces the old `hdmi_force_hotplug=1`. Check the connector name and what the monitor
  reports: `cat /sys/class/drm/card*-HDMI-A-1/status /sys/class/drm/card*-HDMI-A-1/modes`.
- If the monitor's EDID is not readable through the adapter (wrong or tiny resolution): the forced mode above
  normally suffices; the last resort is an EDID file (`drm.edid_firmware=HDMI-A-1:edid/1920x1080.bin` with the
  file in `/lib/firmware/edid/` and included in the initramfs). **VERIFY (M0)** with the real monitor.
- VGA is not an option (HDMI->VGA needs an active converter and gives a soft picture for small text).
- In `/boot/firmware/config.txt`: `disable_splash=1`, `dtparam=audio=off`, and if the Pi is wired:
  `dtoverlay=disable-wifi`, `dtoverlay=disable-bt`.

### 4.3 A clean, quiet console

Add to the same `cmdline.txt` line:

```
consoleblank=0 vt.global_cursor_default=0 quiet loglevel=3 logo.nologo systemd.show_status=0
```

and change `console=tty1` to `console=tty3` (keep `console=serial0,115200` if present). Effect: no automatic
blanking (the server decides), no blinking cursor, no boot logo, and kernel/systemd messages go to tty3 instead
of over the dashboard. Also `kernel.printk = 3 4 1 3` in `/etc/sysctl.d/`.

### 4.4 Console font

`/etc/default/console-setup`:

```
ACTIVE_CONSOLES="/dev/tty1"
CHARMAP="UTF-8"
CODESET="Uni2"
FONTFACE="Terminus"        # or "TerminusBold": heavier strokes, easier from a distance
FONTSIZE="8x16"
```

then `sudo setupcon --save` (and `sudo update-initramfs -u` if an initramfs is used). Check:
`stty size < /dev/tty1` -> `67 240`.

| FONTSIZE | Grid at 1920x1080 | Use |
|---|---|---|
| 6x12 | 320 x 90 | maximum density; small on a 24 inch panel |
| 8x14 | 240 x 77 | dense |
| **8x16** | **240 x 67** | default |
| 10x20 | 192 x 54 | comfortable |
| 12x24 | 160 x 45 | readable from 2 m |
| 16x32 | 120 x 33 | wall display across a room |

This file is the device's boot default, written by the installer. From then on the font is a setting of the
display on the server: the client loads the chosen font with `setfont` and reports the new size (17.4). The
installer puts the Terminus sizes of this table on the device so that every choice offered actually exists.
Other PSF fonts (Spleen, Tamsyn) work the same way if their glyph coverage is checked with the M0 test pattern.

### 4.5 Autostart on tty1: mgetty, getty autologin, or a service

| Way | What it is | Verdict |
|---|---|---|
| mgetty | A getty for modems and serial lines (answers calls, fax, auto-detects PPP). It has no role on a virtual console | Not suitable. |
| `getty@tty1` autologin override + start the client from the user's `~/.profile` | The usual way to "run something on the console at boot" | Works, but: there is a login shell on the display (Ctrl-C or a crash of the client drops to a prompt with a logged-in user if a keyboard is plugged in), restart logic lives in shell loops, and logs are scattered. |
| **Dedicated systemd service bound to tty1** | A unit with `TTYPath=/dev/tty1`, the getty on tty1 disabled | **Recommended.** No shell and no login session, systemd restarts it, one place for logs (`journalctl -u ttywall-display`), watchdog integration, clean ordering after the network. |

`/etc/systemd/system/ttywall-display.service`:

```ini
[Unit]
Description=ttywall display client on tty1
After=systemd-user-sessions.service network-online.target console-setup.service getty@tty1.service
Wants=network-online.target
Conflicts=getty@tty1.service

[Service]
Type=notify
User=ttywall
Group=ttywall
SupplementaryGroups=video tty
ExecStart=/usr/local/bin/ttywall-tty --config /etc/ttywall/client.conf
StandardInput=tty
StandardOutput=tty
StandardError=journal
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes
Restart=always
RestartSec=2
WatchdogSec=30
NotifyAccess=main
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
StateDirectory=ttywall
StateDirectoryMode=0700
RuntimeDirectory=ttywall

[Install]
WantedBy=multi-user.target
```

plus `systemctl disable --now getty@tty1`, `systemctl mask getty@tty1`, and in
`/etc/systemd/logind.conf.d/`: `NAutoVTs=2`, `ReserveVT=0` (one login prompt on tty2 for recovery, #272; kernel
messages stay on tty3; `--no-login-console` sets `NAutoVTs=0`, no login prompt on any VT). The client puts tty1 in raw mode and discards all input. Planned
(M14, 17.8): input is still never passed on as bytes; when the server asks for keys, the client parses them
into names from a closed set and sends those; it also holds its VT so that Alt-Fn cannot switch away from the
dashboard. The same drop-in then sets `HandlePowerKey=ignore`, `HandleSuspendKey=ignore` and
`HandleRebootKey=ignore`.

Files of the client:

| Path | Content |
|---|---|
| `/usr/local/bin/ttywall-tty` | The client: one file, Python standard library only. |
| `/etc/ttywall/client.conf` | `key = value` lines: `server` (URL), `tty`, `blank_method`, `dim_after`. Written by the installer, kept on upgrade. |
| `/var/lib/ttywall/credentials.json` (0600, user `ttywall`) | The API key, the certificate pin or "system trust", the display's name as the server calls it. Written by the client at pairing and at key rotation, and at no other time. |

What the client does:

1. Reads the size of tty1, draws "connecting...".
2. No key stored: enters pairing (3.7), drawing the code and the server address, or "waiting for a pairing
   window: open Displays > Add display" when the server is not accepting requests. It retries for ever.
3. Key stored: opens the TLS connection, checks the pin, upgrades to a WebSocket with the key, sends the hello
   frame, copies `D` frames to tty1.
4. Feeds the systemd watchdog (`sd_notify` over the `NOTIFY_SOCKET`) while its own loop runs, whether or not the
   server is reachable.
5. On a closed connection or 10 s without a frame: closes the socket, draws the DISCONNECTED screen (section
   7.4) with the time of the last frame, the last error, its own address and link state, a ticking local clock;
   retries with back-off 1, 2, 5, 10 s (then every 10 s, for ever). After a configurable time disconnected
   (default 30 min) it dims to a small moving one-line notice to avoid burn-in.
6. On reconnect: clears, the server's attach sequence repaints everything.
7. Executes `C` control frames: blank/unblank, identify (the display's name in huge letters for 5 s), font
   change, key replacement, reconnect.
8. Key refused by the server (revoked, display deleted): says so on screen and goes back to step 2. A
   certificate that does not match the pin: says so and waits for `--pair` to be run by a person; it does not
   pair again by itself, since that would turn the pin into decoration.

The WebSocket part of the client is deliberately minimal (about 200 lines): the opening handshake with the
`Sec-WebSocket-Accept` check, masked client frames, the three length forms, continuation frames, ping/pong,
close. No extensions are offered, so none can be negotiated.

### 4.6 Screen power

The trigger path is: a command (Home Assistant switch through MQTT, the web interface, a schedule; section
17.5) -> server -> `C` frame in the stream -> the client blanks. No MQTT client and no listening port on the
device. When the screen is off the server stops sending `D` frames to that display (only heartbeats), and sends
a full repaint just before `screen: on`.

How the client blanks, in order of preference. With `blank_method = auto` the client tries them in this order
and the installer's `--status` reports which one worked (**VERIFY at M0** on the real device + monitor; keep
the first that makes the monitor enter standby and wake reliably):

1. Console blanking with DPMS: `setterm --term linux --powersave powerdown` once, then
   `setterm --term linux --blank force` / `--blank poke` against tty1 (ioctl `TIOCLINUX` blank/unblank; the
   client can issue the ioctl itself since tty1 is its controlling terminal).
2. Framebuffer blank: write `4` (power down) / `0` (on) to `/sys/class/graphics/fb0/blank`. Needs write access:
   a udev rule giving group `video` write permission (installed by 4.1).
3. Laptops and panels with a backlight device: `bl_power` in `/sys/class/backlight/*/` (same udev rule).
4. If none makes this monitor sleep: draw an all-black screen (panel stays lit: poor), or put the monitor on
   a smart plug driven by Home Assistant (check that the monitor powers on by itself when mains returns).

`vcgencmd display_power` is listed in many guides; it only works with the legacy/firmware display stack, not
with KMS. HDMI-CEC does not exist over DVI.

### 4.7 Surviving power cuts, updates

| Topic | Recommendation |
|---|---|
| Writes | `Storage=volatile` in `journald.conf` (logs in RAM), no swap file, `/tmp` on tmpfs, `noatime`. The client writes one small file, at pairing, at key rotation and on a font change. |
| Read-only root | Built as the installer option `--readonly-root` and `--overlay on|off|status` (docs/display-device.md). `raspi-config` -> Performance -> Overlay File System (root on overlayfs + read-only boot partition) makes the card immune to power cuts. Cost: every change, including security updates, is lost at reboot unless the overlay is switched off first; that includes the display's key, so pair (and rotate keys) with the overlay off. |
| Updates | `unattended-upgrades` (security + Raspberry Pi archive), automatic reboot at a quiet hour. Conflicts with the overlay. |
| Which one | **Default: no overlay, low-write settings + unattended-upgrades** (simple; a good card or a USB SSD survives years of this). **Later, if the Pi is ever found corrupted: overlay on**, plus a monthly maintenance script (overlay off -> reboot -> upgrade -> overlay on -> reboot) run by whatever patches the device. The Pi is disposable either way. |
| Watchdog (Pi) | `dtparam=watchdog=on` in `config.txt`; `RuntimeWatchdogSec=15s`, `RebootWatchdogSec=2min` in `/etc/systemd/system.conf.d/`. A hung kernel reboots; a hung client is restarted by its unit's `WatchdogSec`. |
| Time | `systemd-timesyncd` (default). The DISCONNECTED screen needs a right clock; the Pi 4 has no RTC, so right after a power cut with no network the client shows "clock not synchronised" instead of a wrong time. |
| Power | Official 5.1 V 3 A supply. Under-voltage shows in `vcgencmd get_throttled`; the client reports it in status frames and the server shows it in the footer. |

### 4.8 Hardening (the device sits on a desk)

- Administration over SSH: keys only (`PasswordAuthentication no`, `KbdInteractiveAuthentication no`), admin
  user with sudo; no password login on the console either (there is no getty on tty1, none spawned on other
  VTs). The installer does not change the SSH daemon's settings; `--status` warns when password login is on.
- The service user `ttywall` has no password, no sudo, shell `/usr/sbin/nologin`; it owns
  `/var/lib/ttywall/credentials.json`.
- That key can do exactly one thing: open this display's stream and receive the picture. If the device is
  lost: **Displays > (the display) > Revoke** in the web interface.
- The server cannot make the device do anything outside the closed control set of 3.7. The client is never
  updated from the server: upgrades are a person (or their automation) running the installer.
- Firewall (nftables, optional `--firewall`): inbound only SSH from the management network; outbound only DNS,
  NTP, the server's port, and the package mirrors.
- Disable what is not used: Wi-Fi and Bluetooth when wired, `avahi-daemon`, `triggerhappy`, `ModemManager`.
  `kernel.sysrq=0`; `systemctl mask ctrl-alt-del.target`.
- USB: a plugged-in keyboard reaches no shell (input is discarded, no gettys; with keyboard support, 17.8, it
  reaches the dashboard's own closed set of actions and nothing else, and the console's own key combinations
  are closed as listed there). USB storage boot can be disabled
  in the Pi's bootloader EEPROM (`BOOT_ORDER`) if physical tampering is a concern; for a home desk this is
  optional.
- Network placement: a client-type VLAN is enough; the device needs to reach one TCP port of the server.

### 4.9 Devices other than a Pi

| Topic | Mini PC / laptop (amd64) |
|---|---|
| Console | The same framebuffer console (`fbcon` on the DRM driver). Sections 2.3 and 4.4 apply unchanged. |
| Resolution | Usually right from EDID. Force with `video=<connector>:<mode>` in the GRUB drop-in if not. Other panel sizes simply give another grid: cols = width / font width, rows = height / font height. |
| Boot noise | GRUB menu time-out 0, `quiet loglevel=3 vt.global_cursor_default=0 consoleblank=0` in the drop-in; Plymouth removed or disabled. |
| Blanking | DPMS through the console usually works on desktop monitors; laptops use the backlight method (4.6). |
| Laptop extras | Lid switch ignored (`HandleLidSwitch=ignore` in logind); the battery acts as a small UPS. |
| Not available | `vcgencmd` (no under-voltage flag); temperature from `/sys/class/thermal` when present. Missing values are simply absent from the status frame. |
| Suspend | Disabled (`systemctl mask sleep.target suspend.target`): a display that suspends looks like a dead one. |

---

## 5. Home Assistant: control over MQTT, and running as an app

Home Assistant meets ttywall in four independent ways. None requires another.

| Role | What | Section |
|---|---|---|
| Remote control | MQTT discovery entities: screen, page, dashboard, acknowledge, mute, problem sensors | 5.1-5.3 |
| Host | ttywall runs as a Home Assistant app, with its web interface in the sidebar | 5.4 |
| Data source | The `homeassistant` plugin shows entities and their problems | 1.1, 1.4 |
| Backup | App data is part of Home Assistant backups | 16.4 |

### 5.1 MQTT conventions (following the owner's public exporter as precedent)

| Topic | Convention |
|---|---|
| Discovery | Per-entity retained configs: `<prefix>/<component>/<device>/<device>_<object>/config` (prefix default `homeassistant`), QoS 1. An entity that is removed gets an empty retained payload. |
| IDs | `unique_id` = `<device>_<object>`; they never change between releases (history and automations survive). Devices: one for the server (`ttywall`), one per display (`ttywall_<display id>`, `via_device` the server). |
| Availability | `<instance>/availability`: `online`/`offline`, retained, QoS 1, set as the MQTT last will. Per display additionally `<instance>/display/<id>/availability` (online = that display has a live session), listed as a second availability topic (mode `all`) on that display's entities. |
| State | JSON on `<instance>/state` and `<instance>/display/<id>/state`, QoS 0, NOT retained for sensors, re-published right after discovery and whenever Home Assistant announces itself (`homeassistant/status` = `online`). Command-backed entities (switch, select) publish their state retained so HA shows the right value after its restart. |
| Commands | `<instance>/display/<id>/<entity>/set`, `<instance>/<entity>/set`; payloads `ON`/`OFF`, option names, `PRESS`. Unknown payloads are ignored and logged. |
| Client id | `ttywall-<instance>-<random hex>`, the suffix kept in `/data` when there is a volume. Never a fixed id: two clients with one id make the broker (EMQX) disconnect each other in a loop. |
| Session | Clean session; subscriptions re-made on every connect; reconnect with back-off. |
| Origin | Discovery `origin` block with project name, version, URL. |

The broker user needs publish/subscribe on `homeassistant/#` (discovery) and `<instance>/#` only.

Displays now come and go at run time (pairing, deletion, renaming): the bridge publishes discovery for a new
display when it is approved and an empty retained config when it is deleted. A display's MQTT identity is its
immutable id, not its editable name, so renaming a display never creates new entities.

### 5.2 Entities

Server device ("ttywall"):

| Entity | Type | Notes |
|---|---|---|
| Problems | `sensor` | Count of open problems (crit + warn, not acknowledged). Attributes: list of the top 10 (severity, source, title, since). |
| Critical problems | `sensor` | Count. |
| Warnings | `sensor` | Count. |
| Acknowledged | `sensor` | Count. |
| Top problem | `sensor` | Text of the worst, oldest unacknowledged problem ("icinga: nas1 / disk-volume1"), `none` when clear. |
| Problem | `binary_sensor`, device class `problem` | On while anything is unacknowledged. The natural trigger for automations (desk light red, notification). |
| Stale sources | `sensor` | Count; attribute: names. |
| Acknowledge all | `button` | |
| Mute | `switch` | On = muted for the default time; turns itself off. Attribute: until. |
| Mute minutes | `number` | 5-480. |
| Flashing | `switch` | Master switch for flashing (off = colours only). |

Per display device ("ttywall desk-1"):

| Entity | Type | Notes |
|---|---|---|
| Connected | `binary_sensor`, device class `connectivity` | A live session exists. |
| Screen | `switch` | Desired screen power. The state reported is what the client confirms in its status frame. |
| Dashboard | `select` | Options = all dashboards. |
| Page | `select` | Options = the pages of the display's current dashboard. |
| Next page | `button` | For a single Zigbee button. |
| Screen rotation | `select` | 0/90/180/270: turns the console of a device that supports it (the client restarts). |
| Rotate pages | `switch` | Auto-rotation on/off. |
| Schedules | `switch` | Off = ttywall's own schedules do nothing for this display (Home Assistant drives it alone). |
| Identify | `button` | Shows the display's name full-screen for 5 s. |
| Reset radar view | `button` | Forgets the remembered radar zoom, pan and sweep of the display on every radar page (#365). |
| Size | `sensor` (diagnostic) | "240x67". |
| Temperature | `sensor` (diagnostic) | From the client's status frames, when the device reports one. |
| Under-voltage | `binary_sensor` (diagnostic), device class `problem` | Raspberry Pi only (`get_throttled`). |
| Clock / Gateway / DNS check | `binary_sensor` x3 (diagnostic), device class `problem`, unique ids `net_clock`, `net_gateway`, `net_dns` | The client's network checks (#310, #364): on = the check failed; unknown while the display is offline or did not report it. |
| Clock skew | `sensor` (diagnostic, seconds), unique id `clock_skew` | The device's clock minus the server's (#278, #376), so Home Assistant can automate on it; unknown while offline. |
| Time offset / Time since last sync | `sensor` x2 (diagnostic), unique ids `clock_offset` (ms) and `clock_synced_ago` (s) | The display's chrony or ntpd estimate (positive: the display is behind) and the age of the last sync (#543, also Prometheus); unknown while offline or not reported. |
| Round trip / Time service | `sensor` x2 (diagnostic), unique ids `rtt` (ms) and `clock_source` | The heartbeat round trip (#427, also `ttywall_display_rtt_seconds{display}`) and the time service the client names (`chrony`, `systemd-timesyncd`, ...); unknown while offline. |
| Network link | `sensor` (diagnostic), unique id `net_link` | The link text the client reports ("eth0 up, ethernet 1000 Mb/s"); unknown while offline. |
| Keyboard active | `binary_sensor`, device class `occupancy` | Built (M14, 17.8): on from a key press on the display's keyboard until it has been idle. A presence hint for automations (D13); the keyboard mode itself has no entity. |

Commands from MQTT, from the web interface and from schedules go through one controller and follow one
precedence rule (17.5).

### 5.3 Automation examples (generic; shipped in `examples/ha-automations.yaml`)

```yaml
- alias: Desk display follows office presence
  triggers:
    - trigger: state
      entity_id: binary_sensor.office_presence
      to: "on"
    - trigger: state
      entity_id: binary_sensor.office_presence
      to: "off"
      for: "00:10:00"
  actions:
    - action: "switch.turn_{{ trigger.to_state.state }}"
      target: {entity_id: switch.ttywall_desk_1_screen}

- alias: Desk button, single press acknowledges, double press next page
  triggers:
    - trigger: device           # the button's own trigger; shown here as an event for brevity
      ...
  actions:
    - action: button.press
      target: {entity_id: button.ttywall_acknowledge_all}

- alias: A critical problem wakes the screen even when nobody is in the office
  triggers:
    - trigger: numeric_state
      entity_id: sensor.ttywall_critical_problems
      above: 0
  actions:
    - action: switch.turn_on
      target: {entity_id: switch.ttywall_desk_1_screen}
```

Night hours can be an automation like the ones above, or a ttywall schedule (17.5). The built-in schedule keeps
working when Home Assistant or the broker is down; the automation can use anything Home Assistant knows. Both
may exist: between a schedule's start and end, the last command wins.

### 5.4 Running as a Home Assistant app

Home Assistant renamed add-ons to **apps**. The app is an entry in the owner's public app repository, next to
his other apps and following their conventions: the entry only describes the app and names the image; the
image is the ordinary ttywall image; the entry's `version` is the image tag, bumped by that repository's
"follow upstream release" workflow.

```yaml
# <app repository>/ttywall/config.yaml
name: ttywall
version: "1.0.0"                 # = image tag
slug: ttywall
description: Text-mode status wall for your home lab, shown on a console by a Raspberry Pi or any Linux box
url: https://github.com/mzac/ttywall
image: ghcr.io/mzac/ttywall
arch: [amd64, aarch64]
init: false
backup: cold                     # stopped during a backup, so the database is copied consistently
ingress: true
ingress_port: 8080
panel_icon: mdi:monitor-dashboard
panel_title: ttywall
panel_admin: true                # only Home Assistant administrators see the panel
homeassistant_api: true          # lets the homeassistant plugin use the Supervisor's proxy, no token to create
services: ["mqtt:want"]
ports:
  8443/tcp: 8443                 # displays (and the web interface without Home Assistant)
  2222/tcp: null                 # SSH viewer, off
options: {log_level: INFO, ha_admins: []}
schema:
  log_level: list(DEBUG|INFO|WARNING|ERROR)
  ha_admins: [str]
```

plus `translations/en.yaml` (option and port descriptions), `DOCS.md`, `README.md`, `CHANGELOG.md`, icon and
logo. The option list is short on purpose: everything else is set in the web interface, which is in the sidebar.

| Topic | Design |
|---|---|
| Detecting app mode | `SUPERVISOR_TOKEN` in the environment and `/data/options.json` present (`TTYWALL_HA_MODE` overrides, for tests). Options are read from that file at start; Home Assistant restarts the app when they change. |
| Ingress | Home Assistant proxies the panel under a prefix given in `X-Ingress-Path`. The web interface uses only relative URLs and a `<base href>`; redirects and the session cookie's path carry the prefix. Live updates use a WebSocket or server-sent events through ingress (**VERIFY (M9)**). |
| Whom to believe | `X-Ingress-Path` and the `X-Remote-User-*` headers are believed only in app mode and only when the TCP peer is the Supervisor's ingress proxy (`172.30.32.2`). On the direct port they are ignored, so nobody signs in by adding a header. |
| Sign-in | Through the panel there is no login page: Home Assistant did the sign-in (14.3). |
| The direct port | 8443 is published by default because displays need it. The web interface is reachable there too, with local ttywall accounts only (an administrator creates them from the panel; first-run setup is disabled in app mode, so the direct port cannot be claimed by whoever finds it first). |
| MQTT | Default "automatic": `GET http://supervisor/services/mqtt` with the Supervisor token returns host, port, TLS flag, user and password of the broker registered with the Supervisor. The answer is used in memory, never stored or logged. Brokers that do not register with the Supervisor (some broker apps, external brokers) are entered by hand under **Settings > MQTT**, like in Docker. |
| The `homeassistant` plugin | In app mode a source "Home Assistant (this one)" is offered with no URL and no token: it connects to `ws://supervisor/core/websocket` with the Supervisor token (**VERIFY (M9)**). That token is powerful; the plugin stays read-only by construction (1.4). A long-lived token for a dedicated non-admin user remains the choice for anyone who prefers least privilege, and the only way outside app mode. |
| Data | `/data` only. Included in Home Assistant backups (16.4). |
| Local plugin files | Optional: map the app's configuration folder and put `.py` files in `/config/plugins` (3.4). |
| Updates | A new ttywall release -> image published for both architectures -> the app repository's workflow opens a pull request with the new `version`. Database migrations run at start, after an automatic backup (16.2). |

---

## 6. Relation to the private tool, and what already exists

### 6.1 Part of a private tool, or separate?

**Separate public project, with a private plugin for a private tool.** Reasons:

1. Publication: the private tool is full of the owner's network. A public project cannot grow out of it without
   constant scrubbing; a clean repository cannot leak what it never contained.
2. Different shape: a private tool is a database-backed web application with history, findings and a browser UI
   for its data. This project keeps no history: status lives in memory, its one SQLite file holds settings only,
   its web interface configures, and what it shows is terminal cells. They share no layer.
3. Failure independence: the status display should keep working when the web tool is being upgraded or broken,
   and the reverse. Reading the primary sources directly (Kubernetes, Icinga, HA...) for the PoC keeps that.
4. Usefulness to others: nobody else runs a private tool; many people run Icinga/LibreNMS/UniFi/HA/Kubernetes.
5. No duplication where it matters: where a private tool already computes something expensive or private (security
   findings, per-device DNS, routing state), the private plugin shows its verdict through the private tool's read-only
   HTTP API instead of re-implementing it. That plugin lives in the owner's private repo and is mounted through
   a plugin directory (3.4). The plugin interface in 3.4 is the only contract between the two.

The cost: for sources both tools read (UniFi, Tailscale, vmalert), there are two pollers. Keep ttywall's
intervals modest and its UniFi concurrency cap low; if the gateway API suffers, the private plugin can take
those boxes over.

### 6.2 Does this already exist?

A short search (not exhaustive) found pieces, not the whole:

| Project | What it is | Borrow | Why it is not this |
|---|---|---|---|
| WTF (`wtfutil/wtf`, Go, tview) | Personal terminal dashboard, YAML-configured modules on a grid; mature | Module-per-source with YAML placement on a grid; refresh interval per module | Runs where it is displayed, interactive; no problem/acknowledge model, no flashing, no remote-display or HA control; modules for this stack mostly absent. |
| Sampler (`sqshq/sampler`, Go) | Charts and gauges from shell commands, with triggers (visual/sound alerts) | Trigger idea; "anything a command can print" as the escape hatch (our `exec` plugin) | Dormant; shell polling only; local rendering. |
| sys-wall (`phaus/sys-wall`) | Small static TUI meant to run on tty1 from a systemd unit, inspired by the Talos console dashboard | Confirms the tty1-service pattern | Local system information only; early project. |
| Talos console dashboard | Talos nodes draw a text dashboard on their own console | Proof that a cell-based TUI on the bare Linux console looks good | Per node, not a network overview. |
| ServerHub, Glances, btop, k9s | Server monitors and cluster browsers in the terminal | Table density, column priorities | Single host or single system, interactive. |
| Grafana kiosk, MagicMirror, HA wall panels, Nagios TV-style pages | The usual wall displays | Layout ideas (problems first, big clock) | Browser-based: excluded by D2, and heavy for a Pi. |
| mosh | Remote terminal that syncs screen state and shows "last contact" by itself | The idea that the CLIENT must say when the picture is stale | Section 2.2. |

So: the combination "rendered on a server for a dumb console + source plugins for this stack + problem flashing
with acknowledge + Home Assistant control" does not appear to exist. To avoid: becoming an alerting system (no
notifications, no escalation), a time-series store (no history beyond sparkline buffers in RAM), or an interactive
TUI (no navigation, no forms).

---

## 7. Layout proposal (240 x 67, Terminus 8x16)

Conventions:

- Row 0 = header (name, page, clock and date where the user puts it (17.7), activity spinner, global counters). Row 66 = footer (display
  id and size, connection age, screen/flash/mute state, source freshness). Everything between is boxes.
- A box title is inset in the top border, `─ Title · detail ─`, with its state at the right end (`ok`,
  `1 warn`, `STALE 3 min`). Tables use meters (`████░░░░ 62%`) for usage and group rows (`▼`) for hierarchy.
- Border = accent colour of the box, overridden by state (17.7). Calm: thin single line in the box's accent
  colour. Warn: amber. Crit and unacknowledged: red, corners and title alternating bright red / dark red at
  1 Hz. Acknowledged: red, steady, title shows `ack`. Stale: grey with `STALE`. In the mock-ups below, double
  lines mark the box that flashes.
- When any crit is unacknowledged, the header and footer rows invert to red in the same rhythm (the "whole screen
  border" signal, visible from the corner of the eye) and the counters in the header stay readable.
- PROBLEMS is always top-left and lists unacknowledged first, then acknowledged, then the last few resolved.
- Text colours: values in default grey/white; only abnormal values are coloured. Colour is never the only
  signal (words like CRIT, STALE, ack are always present): works on a monochrome or colour-blind view.
- Sparklines are 15-30 cells from an in-memory ring buffer (no history store).
- Keyboard (built, 17.8): the right-hand part of the footer row is the hint bar and message line
  (`</> page  ^v select  Enter details  ? help`); footer fields yield to it from the right on narrow screens.
  A selected row is reverse video with `>` in its first cell, a focused box has its title in brackets and
  reverse video, the border keeps its state colour. Overlays (help, details) are centred boxes that never
  cover row 0 or the footer row.
- All names and addresses below are invented.

### 7.1 Page 1: overview

The look of 17.7 (the owner's reference: a dense cluster console). In this plain-text mock-up colours cannot
show: every box border is drawn in its accent colour (summary grey, Problems red because it holds an
unacknowledged crit, Clock cyan, nodes green, Storage amber because of its warning, Home purple, Network cyan,
Tailscale blue, Monitoring red, the bottom row magenta); a double line here marks the box whose corners and title
flash. Meters are green/amber/red by their thresholds; labels and column headers are dim grey.

```
 ▌TTYWALL▐ home-lab · overview 1/3   CRIT 1   WARN 3   UNKNOWN 0   ACK 1   OK 412   sources 13/14 fresh                                                                                                       Thu 2026-12-17  14:32:07  ▓
┌─ summary ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ NODES   8/8 Ready                      PODS    278/281        ██████████      CPU     23%            ██░░░░░░░░      MEM     61%            ██████░░░░      WAN     41.2/3.1 Mb/s  ▂▃▃▄▆█▆▄▃▃▂▃    LATENCY 9 ms           ▂▂▃▂▂▄▂▂▂▃         │
│                                                                                                                                                                                                                                              │
│ UPS     on mains 18%   █░░░░░░░        POWER   412 W          ▄▄▅▅▆▅▅▄▄▅      RACK    27 C                           BACKUPS 64/64 ok                       CERTS   1 < 14 d                       TAILNET 19/23 on                          │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
╔═ Problems · unacknowledged first ═══════════════════════════════════════════════════════════════════════════════════════════════════ 1 crit 3 warn ═ ┌─ Clock · UTC-5 ───────────────────────────────────────────────────────────────────────┐
║ SEV   SINCE  SOURCE      OBJECT                         DETAIL                                                                                     ║ │                                                                                       │
║ CRIT  14:29  icinga      nas1 / disk-volume1            DISK CRITICAL - free space /volume1 4% (inode 71%)                                         ║ │                                                                                       │
║ WARN  13:58  kubernetes  media/sonarr-7c9d-x2x1p        CrashLoopBackOff, 6 restarts in 30 min                                                     ║ │                ▄▄▄███      ███   ███   ▄▄▄   ▀▀▀▀▀▀███   ▀▀▀▀▀▀███                    │
║ WARN  12:10  longhorn    pvc-3f2a (grafana-data)        degraded: 2/3 replicas, rebuilding 41%                                                     ║ │                   ███      ▀▀▀▀▀▀███   ▄▄▄   ▀▀▀▀▀▀███   ███▀▀▀▀▀▀                    │
║ WARN  09:02  certs       wiki.example.com               certificate expires in 13 days                                                             ║ │                ▀▀▀▀▀▀▀▀▀         ▀▀▀         ▀▀▀▀▀▀▀▀▀   ▀▀▀▀▀▀▀▀▀                    │
║ ack   08:15  librenms    sw-garage                      port 7 down (acked 08:20, HA button)                                                       ║ │                                                                                       │
║                                                                                                                                                    ║ │                                                                                       │
║                                                                                                                                                    ║ │                    Thursday 17 December 2026                                          │
║                                                                                                                                                    ║ │                                                                                       │
║ last resolved: 14:11 unifi ap-attic offline 4 min  ·  13:40 homeassistant sensor.freezer_temperature unavailable 2 min                             ║ │        outside  -4 C  overcast   today -2/-9   tomorrow snow 5 cm                     │
║                                                                                                                                                    ║ │                                                                                       │
╚════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════╝ └───────────────────────────────────────────────────────────────────────────────────────┘
┌─ Kubernetes · nodes ───────────────────────────────────────────────────────────────────────────────────────────── ok ─ ┌─ Storage · backups ────────────────────────────── 1 warn ─ ┌─ Home · ttywall label ───────────────────────────── ok ─
│ node      role  ready  cpu                 mem                 disk /var           pods  up                          │ │ volume          used                                     │ │ area      sensor           value   12 h                │
│ node1     cp    yes    ███░░░░░░░░░  21%  █████████░░░  71%  █████░░░░░░░  41%    38  34d                            │ │ nas1 volume1   █████████████░ 96%                        │ │ office    temperature     21.4 C  ▄▄▄▅▅▅▆▆▅▅▅▅         │
│ node2     cp    yes    ██░░░░░░░░░░  14%  ███████░░░░░  55%  █████░░░░░░░  38%    41  34d                            │ │ nas1 volume2   ██████░░░░░░░░ 41%                        │ │ office    humidity          38 %  ▅▅▅▅▄▄▄▄▄▅▅▅         │
│ node3     cp    yes    ████░░░░░░░░  33%  █████████░░░  78%  █████░░░░░░░  44%    35  34d                            │ │ pbs datastore  █████████░░░░░ 63%                        │ │ rack      temperature     27.1 C  ▅▅▆▆▆▆▆▇▆▆▆▆         │
│ node4     wk    yes    ███░░░░░░░░░  27%  ███████░░░░░  62%  ██████░░░░░░  52%    44  34d                            │ │ longhorn       ███████░░░░░░░ 48%                        │ │ kitchen   freezer        -18.2 C  ▃▃▃▃▃▄▃▃▃▃▃▃         │
│ node5     wk    yes    ██░░░░░░░░░░  19%  ████████░░░░  66%  ██████░░░░░░  47%    47  34d                            │ │                                                          │ │ house     power             412 W  ▄▅▇▅▄▄▆█▅▄▄▅        │
│ node6     wk    yes    ███░░░░░░░░░  22%  ████████░░░░  69%  ██████░░░░░░  49%    40  34d                            │ │ longhorn  1 degraded (rebuilding 41%)                    │ │ basement  leak sensor         dry                      │
│ node7     wk    yes    █░░░░░░░░░░░   9%  █████░░░░░░░  41%  ████░░░░░░░░  33%    22  19d                            │ │ backups   last 02:00  64/64 ok                           │ │ garage    door             closed                      │
│ node8     gpu   yes    ░░░░░░░░░░░░   4%  ████░░░░░░░░  37%  ███░░░░░░░░░  28%    11  22d                            │ │ snapshots 09:00 ok   verify ok                           │ │                                                        │
│                                                                                                                      │ │ oldest unverified  0                                     │ │ presence  office occupied                              │
│ pods 278 running · 1 CrashLoop · 0 Pending   deploy 96/97   sts 21/21   ds 14/14                                     │ │                                                          │ │                                                        │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘ └──────────────────────────────────────────────────────────┘ └────────────────────────────────────────────────────────┘
┌─ Network · UniFi ──────────────────────────────────────────────────────────────────────────────────────────────── ok ─ ┌─ Tailscale · infra ────────────────────────────────── ok ─ ┌─ Monitoring ─────────────────────────────────── 1 crit ─
│ WAN1  up   203.0.113.20   down 41.2 Mb/s ▂▃▃▄▆█▆▄▃▃▂▃▃▄▃   up 3.1 Mb/s ▂▂▂▃▂▂▂▄▂▂▂▂▂▂▂   9 ms  0.0% loss             │ │ device        online  last seen  key expiry              │ │ icinga    hosts 42 up  0 down                          │
│ WAN2  standby (LTE)  signal ▆▆▆▄                                                                                     │ │ ts-router1    yes     now        143 d                   │ │           services 389 ok  1 crit  0 warn              │
│                                                                                                                      │ │ ts-router2    yes     now        143 d                   │ │           2 acked                                      │
│ device        model     state      clients  cpu            mem            up                                         │ │ relay-cloud   yes     now        201 d                   │ │ librenms  devices 31 up  0 down                        │
│ gw-core       UDM       online     -        ██░░░░░░░░ 18%  █████░░░░░ 52%  41d                                      │ │ nas1          yes     now        never                   │ │           ports 412 up  1 down (acked)                 │
│ sw-rack       USW-24    online     -        ░░░░░░░░░░  5%  ███░░░░░░░ 33%  41d                                      │ │                                                          │ │ alerts    0 firing (vmalert)                           │
│ ap-office     U7        online     12       █░░░░░░░░░ 11%  ████░░░░░░ 40%  12d                                      │ │ routes 192.0.2.0/24 primary ts-router1                   │ │ uptime    17/17 monitors up                            │
│ ap-attic      U6        online      4       █░░░░░░░░░  7%  ████░░░░░░ 38%  0d 0h21                                  │ │ exit nodes 2/2                                           │ │                                                        │
│                                                                                                                      │ │                                                          │ │                                                        │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘ └──────────────────────────────────────────────────────────┘ └────────────────────────────────────────────────────────┘
┌─ Unhealthy pods ────────────────────────────────────────────────────────── 1 ─ ┌─ Top pods · CPU cores ───────────────────────────────────────────────────────┐ ┌─ Pod summary · 281 pods ────────────────────────────────────── 278 running ─
│ ns/pod                                 status            restarts            │ │ ns/pod                              cpu                   mem                │ │ namespace      pods                                                        │
│ media/sonarr-7c9d-x2x1p                CrashLoopBackOff         6            │ │ monitoring/prometheus-0           █████████░ 1.31     1.6G                   │ │ monitoring    ██████████████░░░░░░  52                                     │
│                                                                              │ │ media/jellyfin-5d8f-q7k2l         ██████░░░░ 0.94     1.1G                   │ │ kube-system   █████████████░░░░░░░  49                                     │
│                                                                              │ │ home/homeassistant-0              ███░░░░░░░ 0.43     640M                   │ │ media         ████████░░░░░░░░░░░░  31                                     │
│                                                                              │ │ db/postgres-1                     ███░░░░░░░ 0.38     2.1G                   │ │ home          ███████░░░░░░░░░░░░░  25                                     │
│                                                                              │ │ logging/loki-0                    ██░░░░░░░░ 0.31     880M                   │ │ db            ██████░░░░░░░░░░░░░░  21                                     │
│                                                                              │ │ ingress/traefik-6b7c-p2m9n        █░░░░░░░░░ 0.12     140M                   │ │ logging       █████░░░░░░░░░░░░░░░  18                                     │
│                                                                              │ │                                                                              │ │ ingress       ███░░░░░░░░░░░░░░░░░  11                                     │
│                                                                              │ │                                                                              │ │ other         ████████████████████  74                                     │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
└──────────────────────────────────────────────────────────────────────────────┘ └──────────────────────────────────────────────────────────────────────────────┘ └────────────────────────────────────────────────────────────────────────────┘
 ALERT  desk-1 (240x67)  connected 6d 02:11  screen on  flash on  mute off   sources 13/14 fresh   theme console
```

- Row 0: name, dashboard and page, counters, then the clock where the dashboard puts it (here right) with the
  activity spinner (`▓`, 17.7).
- Rows 1-5: the KPI strip. Each block is label, value and a mini meter or sparkline, fed by any plugin.
- The big clock box is optional; with it the header clock can be switched off.
- Bottom row: the reference's "unhealthy / top / summary" trio for Kubernetes.

### 7.2 Page 2: Kubernetes detail

```
 ▌TTYWALL▐ home-lab · kubernetes 2/3   CRIT 0   WARN 1   OK 312   sources 13/14 fresh                                                                                                                         Thu 2026-12-17  14:33:41  ▒
┌─ cluster ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│ NODES   8/8 Ready     PODS   278/281 ██████████     CPU   23% ██░░░░░░░░     MEM   61% ██████░░░░     ETCD   3/3 healthy  db 31 MB     API VIP held by node2                                                                                 │
│ ARGO    58 synced  1 out-of-sync     LONGHORN   1 degraded     CERTS   1 < 14 d     EVENTS   2 warnings / 15 min     WATCH   live                                                                                                            │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
┌─ Nodes · 8 ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────── ok ─ ┌─ Talos ───────────────────────────────────────────────────────────────── ok ─
│ node      role  ready  cpu                   mem                   disk /var             net in/out        pods  kernel   up                                 │ │ stage       running on 8/8                                                  │
│ node1     cp    yes    ███░░░░░░░░░░░  21%  ██████████░░░░  71%  ██████░░░░░░░░  41%  551K/261K           38  6.18.9   34d                                   │ │ services    all healthy                                                     │
│ node2     cp    yes    ██░░░░░░░░░░░░  14%  ████████░░░░░░  55%  █████░░░░░░░░░  38%  46K/62K             41  6.18.9   34d                                   │ │ etcd        3/3 members · leader node2                                      │
│ node3     cp    yes    █████░░░░░░░░░  33%  ███████████░░░  78%  ██████░░░░░░░░  44%  573K/194K           35  6.18.9   34d                                   │ │ versions    all nodes match · schematic match                               │
│ node4     wk    yes    ████░░░░░░░░░░  27%  █████████░░░░░  62%  ███████░░░░░░░  52%  91K/125K            44  6.18.9   34d                                   │ │ volumes     EPHEMERAL max 52%                                               │
│ node5     wk    yes    ███░░░░░░░░░░░  19%  █████████░░░░░  66%  ███████░░░░░░░  47%  140K/80K            47  6.18.9   34d                                   │ │ kernel      0 warnings / 1 h                                                │
│ node6     wk    yes    ███░░░░░░░░░░░  22%  ██████████░░░░  69%  ███████░░░░░░░  49%  122K/120K           40  6.18.9   34d                                   │ │ config      no drift                                                        │
│ node7     wk    yes    █░░░░░░░░░░░░░   9%  ██████░░░░░░░░  41%  █████░░░░░░░░░  33%  61K/52K             22  6.18.9   34d                                   │ │                                                                             │
│ node8     gpu   yes    █░░░░░░░░░░░░░   4%  █████░░░░░░░░░  37%  ████░░░░░░░░░░  28%  59K/261K            11  6.18.9   34d                                   │ │                                                                             │
│                                                                                                                                                              │ │                                                                             │
│ ▼ by role                                                                                                                                                    │ │                                                                             │
│   control plane  3   cpu ███░░░░░░░░░░░ 23%   mem ██████████░░░░ 68%                                                                                         │ └─────────────────────────────────────────────────────────────────────────────┘
│   workers        4   cpu ███░░░░░░░░░░░ 19%   mem ████████░░░░░░ 60%                                                                                         │ ┌─ Workloads ───────────────────────────────────────────────────────── 1 warn ─
│   gpu            1   cpu █░░░░░░░░░░░░░  4%   mem █████░░░░░░░░░ 37%   gpu 0/4 busy  vram ███████░░░ 68%                                                     │ │ kind          ready                                                         │
│                                                                                                                                                              │ │ deployments   ████████████████  96/97                                       │
│                                                                                                                                                              │ │ statefulsets  ████████████████  21/21                                       │
│                                                                                                                                                              │ │ daemonsets    ████████████████  14/14                                       │
│                                                                                                                                                              │ │ jobs          last 24 h  31 ok  0 failed                                    │
│                                                                                                                                                              │ │ cronjobs      all on schedule                                               │
│                                                                                                                                                              │ │ pvc           142 bound · 0 pending                                         │
│                                                                                                                                                              │ │                                                                             │
│                                                                                                                                                              │ │                                                                             │
│                                                                                                                                                              │ │                                                                             │
│                                                                                                                                                              │ │                                                                             │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘ └─────────────────────────────────────────────────────────────────────────────┘
┌─ Unhealthy pods ───────────────────────────────────────────────────── 1 warn ─ ┌─ Top pods · CPU cores ───────────────────────────────────────────────────────┐ ┌─ Pod summary · 281 pods ───────────────────────── 278 running  3 succeeded ─
│ ns/pod                          status            restarts  node             │ │ ns/pod                              cpu                   mem                │ │ by namespace   pods                                                        │
│ media/sonarr-7c9d-x2x1p         CrashLoopBackOff         6  node5            │ │ monitoring/prometheus-0           █████████░ 1.31     1.6G                   │ │ monitoring    ██████████████░░░░░░  52                                     │
│                                                                              │ │ media/jellyfin-5d8f-q7k2l         ██████░░░░ 0.94     1.1G                   │ │ kube-system   █████████████░░░░░░░  49                                     │
│ recent warning events                                                        │ │ home/homeassistant-0              ███░░░░░░░ 0.43     640M                   │ │ media         ████████░░░░░░░░░░░░  31                                     │
│ 14:21  media/sonarr  Back-off restarting failed container                    │ │ db/postgres-1                     ███░░░░░░░ 0.38     2.1G                   │ │ home          ███████░░░░░░░░░░░░░  25                                     │
│ 13:58  media/sonarr  Liveness probe failed: timeout                          │ │ logging/loki-0                    ██░░░░░░░░ 0.31     880M                   │ │ db            ██████░░░░░░░░░░░░░░  21                                     │
│                                                                              │ │ ingress/traefik-6b7c-p2m9n        █░░░░░░░░░ 0.12     140M                   │ │ logging       █████░░░░░░░░░░░░░░░  18                                     │
│                                                                              │ │ kube-system/cilium-agent-x7       █░░░░░░░░░ 0.10     210M                   │ │ ingress       ███░░░░░░░░░░░░░░░░░  11                                     │
│                                                                              │ │ db/redis-0                        █░░░░░░░░░ 0.08      96M                   │ │ other         ████████████████████  74                                     │
│                                                                              │ │ media/radarr-6f9-k2               ░░░░░░░░░░ 0.07     310M                   │ │                                                                            │
│                                                                              │ │ home/zigbee2mqtt-0                ░░░░░░░░░░ 0.05     120M                   │ │ by node        pods                                                        │
│                                                                              │ │                                                                              │ │ node1         ████████████████░░░░  38                                     │
│                                                                              │ │                                                                              │ │ node2         █████████████████░░░  41                                     │
│                                                                              │ │                                                                              │ │ node3         ███████████████░░░░░  35                                     │
│                                                                              │ │                                                                              │ │ node4         ███████████████████░  44                                     │
│                                                                              │ │                                                                              │ │ node5         ████████████████████  47                                     │
│                                                                              │ │                                                                              │ │ node6         █████████████████░░░  40                                     │
│                                                                              │ │                                                                              │ │ node7         █████████░░░░░░░░░░░  22                                     │
│                                                                              │ │                                                                              │ │ node8         █████░░░░░░░░░░░░░░░  11                                     │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
│                                                                              │ │                                                                              │ │                                                                            │
└──────────────────────────────────────────────────────────────────────────────┘ └──────────────────────────────────────────────────────────────────────────────┘ └────────────────────────────────────────────────────────────────────────────┘
 desk-1 (240x67)  connected 6d 02:12  screen on  flash on  mute off   sources 13/14 fresh   rotate 60 s · next: network
```

- Node rows carry three meters each; `▼ by role` is a group row with its children.
- The Talos and Workloads boxes are short status lists; Unhealthy pods also shows recent warning events.
- Footer: rotation state (`rotate 60 s · next: network`).

### 7.3 Page 3: network (described)

Left third: WAN (per uplink: state, address, rates with 30-cell sparklines, latency/loss, modem signal table per
channel group). Middle: UniFi devices table (name, model, state, uptime, clients, CPU/memory, firmware), top
talkers. Right: Tailscale infrastructure devices table (name, online, last seen, routes, key expiry, version),
subnet-router and relay state, DNS resolvers (answer time per resolver), BGP sessions. Bottom strip: LibreNMS
top ports.

Further page ideas for v1: POWER/ENVIRONMENT (UPS detail, temperatures, fans), BACKUPS (one row per job: newest
good run, size, next run), HOME (Home Assistant entities by area), and a QUIET page (clock, weather, problem
count: for evenings).

### 7.4 The screen the device draws by itself

```
╔═  ═══════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════╗
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                           D I S C O N N E C T E D                                                                                                            ║
║                                                                                                                                                                                                                                              ║
║                                                                                     no data from the dashboard server since  14:32:41  (7 min 12 s ago)                                                                                      ║
║                                                                                                                                                                                                                                              ║
║                                                                                                  server    https://ttywall.example.com:8443                                                                                                 ║
║                                                                                   last error    connect to ttywall.example.com port 8443: No route to host                                                                                  ║
║                                                                                                          retry    #38, next in 10 s                                                                                                          ║
║                                                                                                                                                                                                                                              ║
║                                                                                  this display    desk-1    192.0.2.50 (eth0 up, gateway reachable, DNS ok)                                                                                   ║
║                                                                                                    local time    Wed 2026-12-16  14:39:53                                                                                                    ║
║                                                                                                                                                                                                                                              ║
║                                                                     Everything on this screen is drawn by this device itself. Nothing shown here comes from the server.                                                                      ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
╚══════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════╝
```

(Shown at reduced height. The same frame carries the pairing code, the "key revoked" and the "server identity
changed" messages of 4.5. The frame is static, not flashing: a lost connection is a fact, not an alarm; the
server-side `Connected` binary sensor in Home Assistant is what should alert.)

---

## 8. Security summary

The redesign adds what the PoC did not have: a web interface that can change everything, stored credentials,
and bearer keys on display devices. This table is the checklist reviews are held against.

| Asset | Exposure | Control |
|---|---|---|
| Source credentials | In the server only: encrypted rows in the settings store, or mounted files | Read-only accounts per source (section 1). AES-256-GCM at rest, master key preferably outside the data volume (3.9). Write-only in the API. Never in logs, state, metrics, export, history or unencrypted backups; a test searches for them. Nothing on display devices. |
| The web interface | A browser session that can reconfigure ttywall and read every source's status | Login required for everything except probes (14). Sessions server-side, cookie `HttpOnly` + `SameSite=Lax` (+ `Secure` over TLS). Cross-site request checks plus a CSRF token. Login throttling. Roles admin / viewer. Audit log of every change and sign-in. |
| First start | An empty instance on a network | Owner decision: the first visitor signs in with the default `admin`/`admin` and must change it. Until then pairing and the API are off and every start logs a warning. Mitigation: set `TTYWALL_ADMIN_PASSWORD[_FILE]` (required by the Helm chart); open the port to the network only after the first login. In Home Assistant app mode there is no local first login at all. |
| Text from sources | Problem titles, host names and details come from monitored systems: an attacker who can name a host or a Kubernetes pod controls that text | Treated as untrusted everywhere. Terminal: only printable codepoints reach the cell grid (control characters and escape bytes are replaced), so a title cannot inject escape sequences. Web: templates auto-escape; `Content-Security-Policy: default-src 'self'`, no inline script; the text mirror is built from cells, not from HTML. |
| Display API keys | One per display, on a device that can be stolen | A key can only open its own display's stream. Stored hashed on the server. Revoke in one click, rotate in-band. Sent only over TLS (pinned or publicly trusted) unless plaintext is switched on explicitly. |
| Pairing | An unauthenticated endpoint | Closed except during a window an administrator opens; rate-limited; approval needs an admin session and a code matched against a physical screen; the key is delivered once, to the holder of the poll token. |
| The display device | Physical access | No login on the console, no credential of value, a closed set of server commands, no code or update pushed from the server (3.7, 4.8). |
| A keyboard on a display (built, 17.8) | Anyone who can touch the device can press keys; no login is possible there | Per-display mode set by an administrator: `off`, `navigate` (default: look, change page), `operate` (also acknowledge, mute, screen off). Keys are names from a closed set, parsed on the client, sent only when the server asked for them, rate-limited, never forwarded as bytes and never given to a shell; the server maps them to a fixed action table with no path to settings, sources, secrets or other displays. Actions are audited as `display <name> keyboard`. The mode cannot be changed over MQTT. VT switching, Ctrl-Alt-Del, SysRq and power keys are closed on the device by the client and the installer. |
| Server-side request forgery | An administrator (or a stolen admin session) can point a source at any URL the server can reach | Accepted: configuring sources is the administrator's job. Viewers cannot. "Test connection" answers with a status line, never with the response body. |
| Plugin code | Third-party plugins run in the server process with every credential | Only from the image, installed packages, or directories named in process settings; never uploaded through or selected in the web interface. |
| Kubernetes API | ServiceAccount of the pod | get/list/watch on named resources, no Secrets, no writes; chart test enforces it. |
| The picture itself | Host names, addresses, problem texts are visible on a monitor, in the text mirror, and to anyone holding a display key | Accept for a desk at home; a display shows only its assigned dashboard; no secrets are ever rendered. |
| MQTT | Broker user | ACL to `homeassistant/#` + `<instance>/#`. Commands can only switch the screen, change dashboard or page, acknowledge, mute: nothing reaches a source or the configuration. |
| Backups | A file with the whole configuration, password hashes and display key hashes | Admin only, password asked again before download; credentials inside stay encrypted; the master key is included only wrapped by a passphrase (16.3). |
| Home Assistant app mode | Headers that assert a user | Believed only from the Supervisor's ingress address, by TCP peer (5.4). The Supervisor token is used in memory, never stored. |
| Metrics and probes | `/livez`, `/readyz` (no detail), `/metrics` (source ids, display ids, counts) | No secrets. `/metrics` can require a bearer token (**Settings > API tokens**); open by default, as scrapers expect. |
| Supply chain | Public image, a script run as root on devices | Pinned, hashed Python requirements; base image by digest; non-root at run time; release images and the installer signed (cosign) in v1; installer checksum shown in the authenticated web interface (4.1). |
| SSH viewer | One more port, when enabled | Off by default. Public-key only, pty only, no shell/exec/forwarding. |

Not defended against, and said so in `SECURITY.md`: a hostile administrator of the host or cluster; a
compromised source lying about its own state; denial of service from the local network.

---

## 9. Milestones

Re-planned from the state of the code (0.4). Three tracks: **platform** (M6-M14, in order), **sources** (S1-S3,
can run beside the platform track from M6 on), **hardware** (M0, independent of all code).

### 9.1 Done, or built with acceptance still open

| M | What | State |
|---|---|---|
| M1 | Server skeleton: cell grid, differ, `linux` + `xterm` profiles, SSH pty mode, `clock` + `selftest`, one page | Built, tests pass on a development machine. |
| M2 | Framed mode + display client | Built over SSH and tested against a local server. Acceptance on real hardware (boot to dashboard, DISCONNECTED within 10 s on kill and on `kill -STOP`, CPU < 2 %, RSS < 20 MB) is still open and is now taken with the new transport in M8. |
| M4 | MQTT discovery + control | Built; tested with a local broker. Open: the check in a real Home Assistant (entities appear without YAML; broker and Home Assistant restarts recover; no client-id takeover loop). Taken in M9. |
| M3a | Container image, compose file, Helm chart | Built. Reworked in M9. |
| M0 | Device bring-up without project code: OS, 1080p, Terminus 8x16, tty1 service running a test pattern, blanking test | Open. Acceptance unchanged: `stty size </dev/tty1` prints `67 240`; the pattern shows all box glyphs, 16 colours and the sparkline glyphs (or documents which are missing); blank/unblank puts the monitor in standby and wakes it; `setfont` from the service user changes the size; reboot with no keyboard ends on the pattern in under 40 s; power pulled 5 times, boots every time. |

### 9.2 Platform track

| M | Deliverable | Acceptance test |
|---|---|---|
| M6 | **Settings store.** SQLite schema and migrations; settings objects with origin `file`/`ui`; bootstrap-file import; secrets encryption; configuration snapshot feeding the existing apply path; runtime state moved from `state.json`; `ttywall.plugin_api` module with `API_VERSION` and its contract tests. No web interface yet: a `ttywall config` CLI (`get`, `set`, `import`, `export`) exercises it. | The existing example YAML starts the server with identical golden frames. An object changed by CLI survives a restart; an object declared in the file overrides it and is reported as locked; removing it from the file removes it. A secret set by CLI is not found by `strings` on the database, nor in export, log or `/api/state`. A wrong master key yields "needs re-entry", not a crash. An existing `state.json` is imported once (acknowledges survive the upgrade). A database from a newer version refuses to start with a clear message. A plugin declaring `api = 2` is refused with a message, the rest runs. |
| M7 | **Web foundation.** `/api/v1` skeleton; local users; first-run default admin with forced password change; sessions; cross-site and CSRF protection; roles; audit log; login throttling; web shell with Status, Problems (acknowledge, mute) and read-only views of everything. | Fresh start: every API route except probes answers 401; the login page shows the default `admin`/`admin` until it is changed, the first login must change it, and pairing and the API stay off until then; after that, login works and survives a restart. A state-changing request without the CSRF token, or with a foreign `Origin`, is refused. Ten wrong passwords slow the eleventh. A viewer cannot read or change settings. Passwords are stored as scrypt hashes; no secret appears in any API answer (automated walk). A problem title `<script>alert(1)</script>` and one containing `ESC [ 2 J` are shown literally in the browser and on a display. |
| M8 | **Display API and new client.** HTTPS listener with the self-signed certificate; pairing window, pairing, API keys (create, revoke, rotate); WebSocket stream; `ttywall-tty` rewritten transport (TLS, pin, WebSocket, pairing, `--view`); installer script with install/upgrade/status/uninstall; served at `/client/`. SSH framed mode removed; SSH pty viewer optional. | A fresh device runs the installer with `--server` and `--pin`; the code appears on its screen and in the dialog; approval makes the dashboard appear with no file edited on the server. Server killed: DISCONNECTED with the right time within 10 s, recovery within 10 s of its return; `kill -STOP`: the same. Revoke: the screen says "key revoked" within 2 s and the device returns to pairing. Rotate: the stored key changes, the old one is refused. A changed server certificate: the client refuses and sends no key (checked with a capture). Plain `ws://` is refused by default. The stream works through nginx, Traefik and an Envoy-based gateway for 24 h idle. Fragmented, oversized and unmasked frames are handled or rejected as RFC 6455 says. Idle < 100 bytes/s on a page whose screen does not change (a ticking seconds clock is extra, see the note below); client CPU < 2 %, RssAnon < 25 MB on a Pi 4 (see the note below). Installer: a second run changes nothing; `--uninstall` restores the getty and boot arguments byte for byte; `--non-interactive` without `--server` exits 2. |
| M9 | **Three deployments.** Entrypoint with privilege drop; app mode (options file, ingress prefix, sign-in by Home Assistant, Supervisor MQTT, `homeassistant` source with a dedicated token by default (Supervisor proxy as an option)); multi-arch image in CI; the app entry in the app repository; chart and compose reworked (PVC default, `secretKey.existingSecret`, display Service, Ingress with WebSocket). | The same image digest runs: as an app on Home Assistant OS on amd64 and on aarch64 (panel opens signed in, a display pairs through host port 8443, MQTT entities appear with no broker settings typed when a broker is registered with the Supervisor); under `docker compose up` with a named volume; under Pod Security `restricted` with a read-only root file system. Forged `X-Remote-User-Id` on the direct port is ignored. A Home Assistant backup and restore brings back settings, users and paired displays (they reconnect without pairing). The open M4 checks pass. |
| M10 | **Configuring in the web interface.** Sources (forms from `config_schema`, write-only secrets, Test); alert behaviour (D12) and rules; MQTT; displays (assign, rename, identify, text mirror); configuration history and revert; YAML export/import. | A source is added, tested, shown on a display and deleted without a restart or a file. Changing "crit: flash until acknowledged" to "calm to solid after 5 min" takes effect on the next flash. A saved secret is never returned; saving a form without retyping it keeps it. Export -> wipe -> import gives the same golden frames (secrets marked for re-entry). Reverting to an earlier revision restores it. File-managed objects cannot be edited and say why. |
| M11 | **Dashboards, rotation, themes, fonts, schedules.** Several dashboards and per-display assignment; page editor with server-rendered preview at any size; rotation with dwell times and hold-on-problem; themes (five built in, custom palettes); server-chosen font applied by the client; schedules with the precedence rule; the matching MQTT entities. | Two displays show different dashboards at different sizes. Changing a display's font in the web interface changes the console font within 3 s and the layout reflows to the new grid without overlap at 240x67, 160x45 and 120x33. A theme change repaints with the new palette on the framebuffer console and in xterm. Schedule "off 23:00-07:00": off at 23:00; a Home Assistant "on" at 23:30 stays on until 07:00; server restarted at 02:00 with no command since 23:00: the screen is off after reconnect. Rotation pauses on the page holding an unacknowledged crit. |
| M12 | **Backup and restore.** Manual and scheduled backups with retention; download; restore from upload and from the CLI; pre-migration backup; passphrase-wrapped key option. | Backup -> new empty instance -> restore: same settings, users can log in, paired displays reconnect without pairing (same certificate and key hashes), sources work when the master key was included or is supplied, and say "needs re-entry" otherwise. A backup without the key contains no credential in clear (searched). A corrupted or newer-version archive is refused before anything is touched; a failed restore leaves the previous state. Retention keeps N. |
| M13 | **Login options and release.** OIDC (code flow + PKCE, group-to-role mapping); trusted reverse-proxy header; API tokens; signed images and installer; chart in an OCI registry; documentation set of section 19 complete; `SECURITY.md`. | Login through an OIDC provider maps a group to admin and another to viewer; with OIDC down the local break-glass admin still works. A proxy header from an address outside `trusted_proxies` is ignored. An API token with scope `read` cannot change anything. A plugin written by an AI coding agent from `AGENTS.md` and `docs/plugins.md` alone, against a service it has a fake for, passes the plugin checklist without a human editing its code (19.3). |
| M14 | **Keyboard on the display** (D24, 17.8). Client: input reader and key parser, `keys` capability, `K` frame, VT lock, output restart; `--view` keys. Server: `C {"keys"}`, per-session view state, key dispatch through the controller with origin `keyboard`, selection and focus marks, hint bar and message line in the footer, overlays (help, problem details, box details, dashboard chooser, confirmation), hold/pause of rotation, wake on key with `wake_for`, audit and metrics, "Keyboard active" entity. Web: keyboard settings per display. Installer: console-key hardening. Widgets: `canvas.row` in the shared `problems` and `table` widgets. SSH viewer aligned last. | With a USB keyboard on the reference device, mode `navigate`: Right/Left and `1`-`9` change page within 200 ms and the MQTT "Page" select follows; the hint bar appears on the first key and is gone 60 s after the last; Down selects the first problem (reverse video and `>`, readable in the `mono` theme), Enter opens its details, Esc closes; `?` lists only navigate keys; `a` and `m` do nothing and are not sent by the client (checked on the wire); 60 s idle returns the plain dashboard. Mode `operate`: `a` acknowledges the selected problem, the box stops flashing, and the audit log shows `display desk-1 keyboard`; `A` asks first; `m` mutes and the MQTT "Mute" switch turns on. Mode `off`: no `K` frame leaves the client. Rotation: a key holds the page for 5 min; Space pauses and the footer says so; a page command from Home Assistant during the hold wins. Screen: with schedule "off 23:00-07:00", a key at 23:30 turns the screen on without acting on anything else, it goes off again 10 min after the last key, and not if Home Assistant said "on" in between. Holding a key down for 30 s neither disconnects the display nor delays heartbeats (the client sends at most 20 keys a second). A new client against a server without M14, and an old client against a server with it, both work as before, without keys. Typing 1 kB of random bytes and every escape sequence of a fuzz list into the tty produces only key names from the table and never a protocol error. On the device: Alt-F2, Ctrl-Alt-Del (also seven times), Alt-SysRq-B, Scroll Lock and a keyboard's power key leave the dashboard running and updating; no key sequence reaches a shell or a login prompt. Golden frames for hint bar, selection and each overlay at 240x67, 160x45 and 40x8 in both glyph profiles. `ttywall-tty --view` in a terminal: the same keys work, `q` quits, the terminal is restored. |

### 9.3 Source track

| M | Deliverable | Acceptance test |
|---|---|---|
| S1 | `homeassistant` (problems and display roles, 1.4) and `kubernetes` (watch). First because they show real data in the owner's two main deployments. Also the plugin template, its fake-server test and the first version of `docs/plugins.md` and `AGENTS.md` (19), written while the contract is exercised for real. | Each plugin: unit tests against fakes; wrong credentials show "auth failed" in its box (not a crash, not a secret in the log); source unreachable shows STALE with its age; one induced real problem appears and clears. Kubernetes: deleting a test pod changes the screen in under 2 s; the ServiceAccount cannot read Secrets (`kubectl auth can-i`). |
| S2 | `icinga`, `unifi`, `librenms`, `tailscale`, `talos`. | As S1, per plugin. |
| S3 | `alerts`, `promql`, `http_json`, then 1.2 and 1.3 in the order given there; external plugin types `exec` and `http_snapshot`. | As S1, per plugin; every new plugin passes the checklist of 19.3. |

Order across tracks: M6 -> M7 -> M8, then M9 and S1 together (after them the owner can run it for real, in
Home Assistant, with real data), then M10, M11, S2, M12, M13, S3. M14 (keyboard) needs only M11 and can be taken any time after it.

Exit criteria for a first public release: two weeks on a desk without a manual restart; no false flash that was
not traceable to a real state; acknowledge and a presence automation used daily; display device load average
under 0.1; a second person installs server and display from the README alone.

Later: Talos sidecar isolation and COSI watch; for the keyboard (17.8): user-editable key bindings, a PIN before
`operate`, mouse and touch; a second terminal profile for kmscon; a custom PSF font with
sparkline glyphs if M0 shows they are missing; optional read-only-root mode for the device; drag-and-drop page
editing; mDNS discovery of the server by the installer.

---

## 10. Risks

| Risk | Likelihood | Mitigation |
|---|---|---|
| **The web interface becomes most of the project.** Sources, dashboards, a page editor, users, backups: easily more code than everything built so far | high | Server-rendered pages and forms generated from schemas; no front-end build chain; the page editor starts as a table of boxes with a preview, not drag-and-drop; the source track runs in parallel so the display stays the product. |
| The hand-written WebSocket client has protocol bugs that only show behind some proxy | medium | A strict subset (no extensions); tests with fragmented, large and malformed frames; a 24 h soak through three proxy families (M8); heartbeats make any stall visible within 10 s by design. |
| A lost data volume without a backup: every display holds a key and a pin for a server that no longer exists | medium | Scheduled backups; Home Assistant backups; the clients say exactly what is wrong; `install.sh --pair` re-enrols in a minute. Documented as the price of pinning. |
| A lost master key | low-medium | Not fatal by design: affected credentials are re-entered (3.9). Kubernetes users keep the key in a Secret, which their own backups cover. |
| First-run setup claimed by someone else on the network | low | Setup token from the log; none in app mode. |
| Two configuration origins (file and web interface) confuse people | medium | One rule (the file wins for what it declares, and those objects are locked and labelled); export to YAML; a read-only switch for pure GitOps. |
| Schedules and Home Assistant automations fight over the screen | medium | One precedence rule, stated on the Schedules page with "why is this display in this state" (17.5); a per-display switch to turn ttywall's schedules off. |
| Home Assistant ingress breaks absolute URLs, cookies or live updates | medium | Relative URLs and a prefix-aware cookie from the first page on (M7 is tested under a path prefix, before M9); the owner's other apps already solved this. |
| `setfont` is not permitted from the service user, or a font lacks glyphs | medium | M0 tests it; fallback: the installer sets the font at boot and the web interface shows it as fixed for that device; the client reports the fonts it really has. |
| SQLite on an unsuitable volume (network file system) corrupts | low | Documented requirement; integrity check at start; automatic backups before migrations. |
| One privilege-drop entrypoint must suit the Supervisor, Docker and Pod Security `restricted` | medium | A single uid rule (3.8), tested on all three in M9. |
| The monitor does not enter standby on console blank through the DVI adapter | medium | M0 tests the methods of 4.6; fallback smart plug. |
| EDID not read through the adapter; wrong mode | low-medium | Forced `video=` mode; EDID file as last resort. |
| Console font lacks wanted glyphs (sparkline eighths) | medium | ASCII/shade fallbacks in the glyph profile; custom PSF later. |
| Flashing is annoying and gets switched off for good | medium | Crit only, acknowledge on a physical button, mute, decay option, schedules; all tunable in the web interface (D12). The defaults matter more than features. |
| Problem noise: sources disagree or flap, the PROBLEMS box is never empty | high at first | `for:` durations, user rules, upstream acknowledge honoured, "info" as the default for doubtful conditions. |
| UniFi undocumented API paths change with a controller upgrade; view-only key too limited | medium | Prefer the documented Integration API where it has the data; fakes per controller version; the box degrades to STALE, not a crash. |
| Extra polling load on a gateway API already polled by other tools | medium | Concurrency cap 2, modest intervals, long failure threshold. |
| Home Assistant credentials can read everything (a token, or the Supervisor token in app mode) | certain | Read-only by construction and by test; dedicated non-admin user where a token is used; documented. |
| Third-party or AI-written plugins break on upgrades, or misbehave (write to a source, leak a secret, hammer an API) | medium | A versioned, tested plugin API (3.4); a checklist with automated checks (19.3); plugins are opt-in code the administrator installs. |
| Python render cost grows with viewers, dashboards and themes | low | Cache per (page, size, profile, theme, phase); event-driven ticks. |
| SD card corruption on power cuts | low-medium | Low-write settings; disposable device. |
| Burn-in / image retention on an always-on LCD with static boxes | low | Screen off by presence and at night; rotation; optional 1-cell jitter of the layout every hour. |
| A server outage takes the display down exactly when it is wanted | certain by design (D3) | The device's own DISCONNECTED screen says so with a time; whatever hosts Home Assistant alerting should not be the only thing ttywall runs on. Running the server as a Home Assistant app means a Home Assistant outage also takes the display down: stated in the app's documentation. |
| Scope creep into an alerting system, an interactive TUI, or a web dashboard | medium | Stated non-goals (0.3). |

---

## 12. Names

"deskdash" (the first working name) is taken many times on GitHub (about 50 repositories, mostly desktop widgets). Candidates, checked
with a GitHub repository-name search on 2026-12-16:

| Name | Hits | Comment |
|---|---|---|
| **ttywall** | 1 (tiny, unrelated) | Says exactly what it is: a wall display on a tty. Short, greppable. Recommended. |
| **glancewall** | 0 | Friendly; describes the use, not the technique. |
| **lanternboard** | 0 | Distinctive; "lantern" fits the flashing signal. Longer. |
| statusglass | 1 (unrelated) | Fine; a bit generic. |
| wallterm | 3 (unrelated) | Reads like a terminal emulator. |

Package/import name, container image, chart name, MQTT instance default and the display client (`<name>-tty`) follow
the chosen name; this document uses `ttywall` throughout.

---

## 13. Web interface

Purpose: configure and control ttywall. It is not a dashboard (D2): the only place it shows what a display
shows is a text mirror of that display's cells, or (D25) of a dashboard opened in its own tab.

Built with what the server already has: `aiohttp` routes, Jinja2 templates rendered on the server, one small
script file without a framework and without a build step, one stylesheet. Every page works under a path prefix
(Home Assistant ingress, a reverse proxy sub-path). Live parts (status, problems, text mirror, pairing list)
update over one event stream. Forms for sources and widget options are generated from JSON Schemas (3.4).

The top bar (#755; design notes in `docs/design/admin-nav/`) has nine entries in two groups: **Overview**, **Problems**
(with the number of open ones), **Messages**, **Timers**, then, for administrators, **Displays**, **Pages**,
**Sources**, **Alerts**, **Settings**; a chip with the number of server warnings; the "?" help; and an account menu
(change password, theme, documentation, about, sign out). Narrow screens show Problems and a Menu button. Walls and
The pages with more than one page or section have one shared side menu (#756): Displays (Displays, Add display, Walls, Schedules), Pages (Pages, Dashboards, Themes), Alerts and Settings (its sections, History, About). On a narrow screen it is a row of tabs, or a select when it has more than four entries.
Until the first password change there is no menu besides theme and sign out.

| Page | Shows and does | Role |
|---|---|---|
| First login | First run only: change the default `admin` password. | - |
| Login | User name and password; buttons for configured single sign-on. Not shown through Home Assistant ingress. | - |
| Overview | Tiles for problems, sources, displays and MQTT, each a link to its page where the user may open it; displays with connection, dashboard, page, screen and Open (the browser view); sources with state and age. Administrators also get the server's warnings (plaintext displays allowed, secrets needing re-entry, backup overdue, boxes at a missing source), each with a link to its fix. | viewer |
| Problems | The problem list with acknowledge (one, all), mute and unmute. | viewer |
| Displays | List. **Add display**: opens the pairing window, lists pending requests with their codes, shows the installer commands with URL, pin and checksum filled in; or creates a key to paste. Per display: name, dashboard, font and size (only what the device reports it has), theme override, schedules on/off, keyboard (mode, hint bar, wake on key, reachable dashboards: 17.8, planned), screen on/off, identify, reconnect, rotate key, revoke, delete; client version, address, size, temperature, last seen; **text mirror**. | admin (mirror and screen/page: viewer) |
| Pages > Pages, Dashboards | Dashboards: list; per dashboard: ordered pages, rotation, theme. Page editor (a large dialog): grid size; boxes (widget, position, options) moved and resized by drag and drop on a preview that scales to the window, by arrow keys and buttons, Add box (first free space), Auto-arrange, Fill gaps, Undo, with x/y/width/height under Advanced; the server validates every layout; the server-rendered preview at a chosen size (240x67, 160x45, 120x33, or a display's real size). | admin |
| Sources | Configured plugin instances with state and last error; add (pick a type), edit (generated form, write-only secret fields), Test, enable/disable, delete (a source that pages still use is refused with the list; the dialog offers "Delete source and remove those N boxes", INTERFACES 8). | admin |
| Alerts | Flash behaviour per severity, whole-screen signal, calm-to-solid delay, acknowledge lifetime, mute default and maximum, master flashing switch; overrides per source and per display; the rule list (ignore, cap, raise, rename, `for:`). (D12) | admin |
| Themes | Built-in and custom themes: 16 palette colours and the role mapping, with a preview. | admin |
| Schedules | Rules (displays, days, from, to, what to set); per display a timeline of today and "why is it in this state now". | admin |
| Settings > General, Display defaults | Instance name, time zone, time format; the default header of the displays. | admin |
| Settings > Display connection | The display certificate (fingerprint, pin, planned change), plaintext switch. | admin |
| Settings > Sign-in | Session lifetimes, reverse-proxy header sign-in, OpenID Connect. | admin |
| Settings > MQTT | Broker (automatic in app mode, or host, port, TLS, user, password), discovery prefix, connection state. | admin |
| Settings > Users and login | Local users and roles; password change; active sessions; login methods (local, OIDC, proxy header) and their settings. | admin (own password: anyone) |
| Settings > API tokens | Create (shown once), scope, expiry, last used, revoke; the MCP endpoint; the token for `/metrics`. | admin |
| Settings > Viewer keys | SSH public keys for the optional pty viewer; enable/disable the viewer. | admin |
| Settings > Backup | Backup now, download, schedule and retention, restore from upload; YAML export and import (with a dry-run diff). | admin |
| Settings > History | Configuration revisions (who, when, what) with revert; audit log. | admin |
| Settings > About and log | Version, plugin API version, loaded plugins and where they came from, listeners, data directory usage, the last 200 log lines (already redacted). | admin |

File-managed objects (3.5) appear everywhere with a lock and the words "managed by the configuration file".
With `TTYWALL_CONFIG_READONLY=true` every configuration control is disabled and says why.

The text mirror: the server renders the display's current dashboard page at the display's size and sends the
cells as rows of styled text runs; the browser shows them in a monospace `<pre>` with the theme's 16 colours.
It is the same grid the device gets, so "what is on the wall right now" can be checked from a phone.

---

## 14. Authentication and authorisation

### 14.1 Who can be what

| Principal | Authenticates with | Can |
|---|---|---|
| Administrator | A web session (any login method), or an API token with scope `admin` | Everything. |
| Viewer | A web session, or a token with scope `read` / `control` | See status, problems, the text mirror; acknowledge, mute, switch page/dashboard/screen (`control`). Cannot see or change settings. |
| Display | Its API key | Open its own stream. Nothing under `/api/v1` except the display endpoints. |
| A person at a display's keyboard (built, 17.8) | Nothing: physical presence only | What that display's keyboard mode allows: nothing (`off`), navigation within the dashboards made reachable (`navigate`, the default), or also acknowledge, mute and screen off (`operate`). Never settings. Recorded as `display <name> keyboard`, not as a user. |
| Unpaired device | Nothing | Start and poll a pairing during a pairing window. |
| Anyone | Nothing | `/livez`, `/readyz`, `/metrics` (unless a token is set), `/client/*` (the public installer and client). |

Login methods are settings. More than one can be on. Local login cannot be switched off while it is the only
way an administrator can get in.

### 14.2 Local users

- Passwords are hashed with scrypt from the standard library (`N=2^15, r=8, p=1`, 16-byte salt), stored with
  their parameters so they can be raised later; a successful login with old parameters re-hashes. Minimum
  length 10, no composition rules.
- **First run** (owner decision, the OTADeck convention). With no user in the store, ttywall creates the
  administrator `admin` with the password `admin` (or `TTYWALL_ADMIN_PASSWORD[_FILE]`). While that default
  password is unchanged, the login page shows it with a *Fill in for me* button, the first login must set a
  new password before anything else, the server logs a warning at every start, and **display pairing and
  the API are disabled**. The hint disappears once the password is changed. Risk accepted: on a shared LAN
  the first person to open the page becomes administrator; set `TTYWALL_ADMIN_PASSWORD[_FILE]` where that
  matters (the Helm chart requires it; 3.8).
- **Sessions** are rows in the store, keyed by the hash of a random 256-bit id held in a cookie
  (`HttpOnly`, `SameSite=Lax`, `Secure` when the request was HTTPS, path = the application's prefix). Idle
  time-out 7 days, absolute 30 days, both settings. Logout, password change and disabling a user delete the
  user's sessions. Sessions are not part of backups.
- **Cross-site requests.** Every state-changing request (`POST`, `PUT`, `PATCH`, `DELETE`) must (a) not be
  cross-site according to `Sec-Fetch-Site`, falling back to comparing `Origin` with the host for browsers that
  do not send it, and (b) carry the session's CSRF token in `X-CSRF-Token`. Requests authenticated by an API
  token or a display key carry no cookie and are exempt. Request bodies are JSON only, size-limited.
- **Throttling.** Failed logins are counted per user name and per address; delays grow to 30 s; nothing is
  locked permanently. Every login, failure and logout is in the audit log.
- Responses: `Cache-Control: no-store` on API answers, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: same-origin`, the Content-Security-Policy of section 8, `X-Frame-Options: DENY` except
  under Home Assistant ingress, which frames the panel.
- Not built: two-factor login for local users. Use OIDC where that matters.

### 14.3 Home Assistant ingress (app mode)

Requests arriving from the Supervisor's ingress proxy carry `X-Remote-User-Id`, `-Name` and `-Display-Name`.
ttywall creates, on first visit, a user linked to that Home Assistant user id (a row in `identities`, issuer
`home-assistant`; the user has no usable password) and signs it in without a login page. Role: admin when the
user name is listed in the app option `ha_admins`, or when that list is empty (the panel is `panel_admin`, so
only Home Assistant administrators reach it); viewer otherwise. The role is re-evaluated on every visit; the
last active administrator is never demoted. The CSRF token still applies; `Origin` comparison is skipped for
ingress requests because the proxy's host is not the page's.

### 14.4 Optional: OIDC and trusted proxy header

| Method | Design |
|---|---|
| OIDC | Authorisation code flow with PKCE against a discovery URL. Settings: issuer, client id, client secret (encrypted, 3.9), scopes, the claim holding groups, group -> role mapping, "create users on first login". Identities are linked by issuer + subject, never by e-mail. ID tokens are validated (signature against the provider's keys, issuer, audience, expiry, nonce). A local administrator stays as break-glass. |
| Trusted proxy header | For set-ups where an authenticating proxy already sits in front. Settings: header names for user and groups, group -> role mapping. The headers are believed only when the TCP peer is inside `TTYWALL_TRUSTED_PROXIES` (a process setting, so the web interface cannot widen it). Off by default; the page states that the server must then be unreachable except through that proxy. |
| API tokens | `ttwa_<id>_<random>`, stored as SHA-256, scope `read`, `control` or `admin`, optional expiry. For scripts, GitOps import jobs, pulling backups. Sent as `Authorization: Bearer`. |

---

## 15. API

One HTTP API under `/api/v1`, JSON in and out, used by the web interface, by scripts and by display clients.
Errors are `{"error": {"code": "...", "message": "..."}}` with a fitting status. An OpenAPI description is
generated from the route table and served at `/api/v1/openapi.json`; `docs/api.md` is generated from it.
Additive changes stay in `v1`; anything breaking gets `v2` beside it.

### 15.1 Management API (session or API token)

| Area | Endpoints | Notes |
|---|---|---|
| Sign-in | `GET /auth/methods`, `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `POST /auth/password`, `POST /setup`, `GET /auth/oidc/start`, `GET /auth/oidc/callback` | `me` returns user, role and the CSRF token. |
| Status | `GET /state`, `GET /problems`, `GET /events` (server-sent events: state, problems, displays, pairing) | `/state` is the PoC's `/api/state`, now behind login. |
| Control | `POST /problems/ack` (`keys` or `all`), `POST /mute`, `DELETE /mute`, `POST /displays/{id}/command` (`screen`, `dashboard`, `page`, `next_page`, `prev_page`, `rotate`, `identify`, `reconnect`) | The same controller MQTT commands use. Scope `control`. |
| Displays | `GET/POST /displays`, `GET/PATCH/DELETE /displays/{id}`, `POST /displays/{id}/key` (rotate), `DELETE /displays/{id}/key` (revoke), `GET /displays/{id}/screen` (text mirror) | `POST /displays` returns a new key once. |
| Pairing (admin side) | `POST /pairing/window` (open/close), `GET /pairing/requests`, `POST /pairing/requests/{id}/approve`, `POST /pairing/requests/{id}/deny` | |
| Sources | `GET /plugin-types` (schemas, secret names, widgets), `GET/POST /plugins`, `GET/PUT/DELETE /plugins/{id}`, `POST /plugins/{id}/test`, `PUT/DELETE /plugins/{id}/secrets/{name}` | Secrets: write and delete only. |
| Layout | `GET/POST/PUT/DELETE` on `/pages`, `/dashboards`, `/themes`, `/schedules`; `POST /preview` (a page or dashboard definition + size -> cells) | |
| Settings | `GET/PUT /settings/{section}` (`general`, `alerts`, `rules`, `mqtt`, `auth`, `backup`, `viewer`) | |
| Configuration as a whole | `GET /config/export` (YAML), `POST /config/import?dry_run=`, `GET /config/history`, `POST /config/history/{rev}/revert` | |
| Users | `GET/POST /users`, `PATCH/DELETE /users/{id}`, `GET/DELETE /sessions`, `GET/POST/DELETE /tokens`, `GET/POST/DELETE /viewer-keys` | |
| System | `GET /system/info`, `GET/POST /system/backups`, `GET/DELETE /system/backups/{name}`, `POST /system/restore`, `GET /audit`, `GET /system/log` | Backup download and restore ask for the password again. |

Writes to an object with origin `file`, or any configuration write under `TTYWALL_CONFIG_READONLY`, answer 409
with code `managed_by_file`.

### 15.2 Display API (no session)

| Endpoint | Authentication | Purpose |
|---|---|---|
| `POST /api/v1/pair/start` | none; only during a pairing window | Body: host name, client version, size, term, capabilities. Answer: `pairing_id`, `poll_token`, `code`, `expires_in`, `interval`. 403 `pairing_closed` outside a window. |
| `POST /api/v1/pair/poll` | the poll token | `pending`, `denied`, `expired`, or `approved` with `display` (id, name) and `api_key`, once. |
| `GET /api/v1/display/ws` | `Authorization: Bearer <display key>` | The stream (3.7, `docs/wire.md`). 401 unknown or revoked key; 403 plaintext not allowed; 426 protocol version not supported. |
| `GET /client/install.sh`, `GET /client/ttywall-tty`, `GET /client/SHA256SUMS` | none | The installer and client of this server's version (4.1). |

### 15.3 Unversioned

`GET /livez`, `GET /readyz`, `GET /metrics`. The PoC's `GET /api/state` remains for one release as an alias of
`/api/v1/state` (and so requires a login or token), then goes.

---

## 16. Persistence, backup and restore

### 16.1 The data directory

| Path | Content |
|---|---|
| `/data/ttywall.db` | The settings store (SQLite, WAL mode). |
| `/data/secret.key` | Master key, when not supplied from outside (3.9). |
| `/data/tls/server.crt`, `server.key` | The self-signed certificate, when no certificate is supplied. |
| `/data/ssh_host_key` | Host key of the optional SSH viewer. |
| `/data/backups/` | Scheduled and pre-migration backups. |
| `/data/options.json` | Written by the Home Assistant Supervisor (app mode only). Read, never written. |

Why SQLite and not JSON files: users, sessions, pairing requests, the audit log and the history are rows, not
documents; changes touching several objects must be atomic; migrations need a version. It is in Python's
standard library (no new dependency, no ORM: plain SQL in one module). Why not an external database: one more
thing to run for a wall display.

| Table | Holds |
|---|---|
| `meta` | Schema version, instance id, creation time. |
| `settings` | One row per section (`general`, `alerts`, `rules`, `mqtt`, `auth`, `backup`, `viewer`): JSON, origin, revision. |
| `plugins`, `pages`, `dashboards`, `themes`, `schedules` | One row per object: id, JSON in the bootstrap file's shape, origin, enabled. |
| `secrets` | Owner (kind, id), name, nonce, ciphertext, key id, updated. |
| `displays` | Id (immutable), name, key hash and key id, previous key hash with expiry (rotation), enabled, dashboard, font, theme override, schedules on/off, last seen, last address, last hello and status. |
| `pairing` | Pending requests: code, poll-token hash, client details, address, expiry. Short-lived. |
| `users`, `identities`, `sessions`, `api_tokens`, `viewer_keys` | As in section 14. Only hashes of passwords, session ids and tokens. |
| `runtime` | What the PoC kept in `state.json`: acknowledges, mute, per-display page / screen / last command times. Losing it still fails safe (problems flash again). |
| `history` | The last 20 configuration revisions: time, user, summary, snapshot (without secrets). |
| `audit` | Time, actor, action, target, address. Trimmed to 90 days. |

Configuration-shaped objects are stored as validated JSON documents in the same shape as the bootstrap file,
not broken into columns: import, export and the history are then the same mapping in both directions, and a new
plugin option needs no migration.

Access: one writer connection on a dedicated thread behind a queue (the event loop never blocks on disk),
reader connections for queries; `synchronous=NORMAL`; runtime writes are debounced as `state.json` writes are
today. Migrations are numbered steps keyed by `PRAGMA user_version`, each in a transaction, after an automatic
backup. A database newer than the code refuses to start.

Built state (M12): the store uses one shared connection behind a lock, not the writer thread; see docs/INTERFACES.md 13.1 for why.

### 16.2 Backups

A backup is one zip file, `ttywall-backup-<UTC time>.zip`, mode 0600:

| Member | Content | Always |
|---|---|---|
| `manifest.json` | ttywall version, schema version, time, instance id, what is included, how the key is wrapped | yes |
| `ttywall.db` | A consistent snapshot (SQLite's online backup), without `sessions`, `pairing` and `audit` | yes |
| `tls/`, `ssh_host_key` | The server's certificate and private keys, so displays' pins stay valid after a restore | wrapped, see 16.3 |
| `secret.key.enc` | The master key | optional, wrapped, see 16.3 |

| Kind | When | Where | Retention |
|---|---|---|---|
| Scheduled | Daily at a set time (setting; default on) | `/data/backups/` | Last 7 (setting) |
| Pre-migration | Before a schema migration at start | `/data/backups/` | Last 3 |
| Manual | **Backup now**, `POST /system/backups`, `ttywall backup create` | `/data/backups/`, then downloadable | Until deleted |

Scheduled backups sit on the same volume as the data. They protect against a bad change, a failed upgrade and
a damaged database; they do not protect against losing the volume. For that: download them, pull them with an
API token from a job, snapshot the volume, or rely on Home Assistant backups (16.4). The Overview page warns when
the newest backup is older than two schedule periods.

Separate from backups: **configuration export** (15.1) is readable YAML without users, keys or secrets, meant
for Git and for moving between instances.

### 16.3 Secrets in backups

Credentials are already ciphertext inside `ttywall.db` (3.9), so a backup never contains one in clear. What
remains is the master key and the server's private keys:

| Backup made | Contains | Restoring it elsewhere |
|---|---|---|
| Without a passphrase (the default, and all scheduled ones) | Database only. No master key, no TLS or SSH private key | Settings, users and displays' key hashes return. Sources work if the same master key is supplied to the new instance (Kubernetes Secret, environment), else they say "needs re-entry". Without the TLS key, displays that pinned the old certificate must pair again. |
| With a passphrase (asked at download) | Additionally the master key and private keys, encrypted with a key derived from the passphrase (scrypt, AES-256-GCM) | A complete move: nothing to re-enter, no display to pair again. |

The master key is never written into a backup unwrapped. Password hashes and key hashes are in every backup,
which is why downloading one needs an administrator and the password again.

### 16.4 Restore, and per platform

Restore (web upload, or `ttywall backup restore FILE` with the server stopped): the archive is checked first
(manifest, schema version not newer than the code, `PRAGMA integrity_check`, passphrase if wrapped); a safety
backup of the current state is taken; the database and key files are swapped; the server restarts itself
(exit, and the platform starts it again) and migrates forward if the backup was older. Any failure before the
swap leaves everything as it was.

| Platform | Besides ttywall's own backups |
|---|---|
| Home Assistant app | `/data` is in every Home Assistant backup, full or partial. `backup: cold` stops the app while it is copied. This includes `secret.key` and the certificate, so restoring a Home Assistant backup is a complete restore; protect those backups with Home Assistant's backup encryption. |
| Docker | Back up the named volume, or download backups. |
| Kubernetes | Volume snapshots, or a CronJob pulling `GET /system/backups/latest` with an API token. With pure GitOps (bootstrap file + Secrets) the volume holds only users, displays and runtime state. |


---

## 17. Dashboards, rotation, themes, fonts, schedules, alert behaviour

### 17.1 Dashboards and pages

- A **page** is a grid of boxes (3.5, section 7). Pages are objects of their own and can be used by several
  dashboards.
- A **dashboard** is an ordered list of pages, rotation settings and a theme. The PoC's per-display `pages:`
  list becomes a dashboard.
- A **display** is assigned one dashboard. What it shows right now (dashboard, page) can be changed by a
  command or a schedule (17.5) without changing the assignment.
- Sizes differ per display and change with the font (17.4), so a dashboard is never tied to a size: pages
  reflow, widgets drop columns. A page may state a minimum size; a display below it gets a warning on the
  Displays page and the page is skipped in rotation rather than shown broken.

### 17.2 Rotation

| Setting (per dashboard) | Meaning |
|---|---|
| `every` | Seconds per page; 0 = no rotation (pages change only on command). |
| `dwell` | Optional per-page override (a dense page stays longer). |
| `pages` | Optional subset that rotates (a detail page can be reachable on command only). |
| `hold_on_problem` | Default on: while a page holds an unacknowledged crit, rotation jumps to it and stays; it resumes on acknowledge or resolve. |

A page command (button, select, web) shows that page and pauses rotation for one `every` period, then rotation
continues. The per-display "Rotate pages" switch turns it off altogether. A key press on the display's keyboard
holds the page longer (5 minutes by default) and Space pauses rotation until pressed again (17.8).

### 17.3 Themes

A theme is three things:

| Part | Content |
|---|---|
| Palette | 16 RGB colours, sent to the framebuffer console once at attach (`ESC ] P`) before a full repaint (2.3). For `xterm` profiles the same 16 are set with OSC 4 (**VERIFY**), else approximated with direct colours. |
| Roles | Which palette entry is used for what: text, dim text, title, border, `ok`, `info`, `warn`, `crit`, `unknown`, acknowledged, flash phase A and B, bar and sparkline. Widgets ask for roles, never for colour numbers (3.4). |
| Line style | Box drawing: single, double for alerts, or ASCII. |
| Box defaults | Optional `appearance` (border, title, fill) for every box; the role `fill` is the box background (17.7). |

Built in: `dark16` (default), `light16`, `high-contrast`, `amber` and `green` (monochrome looks; severity is
then carried by words, borders and intensity, which every widget already must support, section 7),
`colour-blind` (blue/orange instead of green/red). Custom themes are edited in the web interface. A theme is
set per dashboard and can be overridden per display; schedules can switch it (a dim palette at night). A theme
change costs one full repaint.

### 17.4 Fonts and sizes

On the Linux console the font belongs to the device, not to the stream: it is loaded into the kernel by
`setfont`. So the choice is made on the server and carried out by the client.

1. The client's hello lists the console fonts it has (`/usr/share/consolefonts`, the families and sizes the
   installer put there) and the one in use.
2. The web interface offers, per display, only those. It shows the resulting grid for the display's
   resolution before saving.
3. The server sends `C {"font": {"file": "Uni2-Terminus16"}}` at attach when the display's setting differs
   from what the hello reported, and whenever the setting changes.
4. The client checks the name against a strict pattern and the font directory, runs `setfont -C <tty>` on it,
   re-reads the tty size and reports font and size in an `S` frame. The server waits up to 2 s for that frame,
   then lays out for the new size and sends a full repaint.
5. The client remembers the font in its state directory and loads it at start, so the DISCONNECTED screen has
   the same size as the dashboard.

Loading a console font is allowed for a process whose controlling terminal is that console, which the service
unit arranges (**VERIFY (M0)**; fallback in section 10). Clients without the `font` capability (a terminal
window, the SSH viewer) show the option as not available.

| Font size | Grid at 1920x1080 | Grid at 1280x720 | Grid at 3840x2160 | Use |
|---|---|---|---|---|
| 6x12 | 320 x 90 | 213 x 60 | 640 x 180 | maximum density |
| 8x14 | 240 x 77 | 160 x 51 | 480 x 154 | dense |
| **8x16** | **240 x 67** | 160 x 45 | 480 x 135 | default |
| 10x20 | 192 x 54 | 128 x 36 | 384 x 108 | comfortable |
| 12x24 | 160 x 45 | 106 x 30 | 320 x 90 | readable from 2 m |
| 16x32 | 120 x 33 | 80 x 22 | 240 x 67 | wall display across a room |

The console cannot mix font sizes: one font is loaded for the whole screen, so a widget cannot print a larger
"font" in its box. Bigger content is block-character art instead: `render/bignum.py` (`big_number`, `fit_scale`) draws
digits from a 3x5 pixel font, each pixel a block of cells, at the largest integer scale the box allows. The stock
`linux` profile uses only `█` (the stock font has no half blocks, 17.7); `linux-blocks` and `xterm` also use `▀ ▄`.
The `clock` widget (box options `size`, `seconds`, `date`) and the headline count of the `selftest` summary use it.

Small fonts are the point of a wall display (owner): the default is the smallest size that stays sharp on the
panel (8x16 at 1080p; 8x14 or 6x12 for more detail on a large screen), and every display's font and size are
chosen in the web interface (Displays page), with the resulting grid shown before saving. The installer puts
every Terminus size on the device so all choices are available.

Faces: Terminus and Terminus Bold (512-glyph `Uni2` set) are the tested ones; other PSF fonts on the device are
listed but marked "glyph coverage not checked". A change of font size is a change of layout: 12x24 gives 44 %
of the cells of 8x16, so tables lose columns and some boxes lose rows. The preview in the page editor at the
target size is the way to see that before it is on the wall.

### 17.5 Schedules, and who wins

A schedule is: which displays (some, or all), which days, a start and an end time in the server's time zone,
and what to set at the start: `screen` on/off, `dashboard`, `page`, `theme`, `rotate`, `flash` on/off. At the
end, the display returns to its baseline for those properties (its assigned dashboard and theme, screen on,
flashing as set under Alerts) unless another schedule is then active.

Decision D13 said that screen logic lives in Home Assistant; D22 adds time schedules to ttywall. They coexist
through one rule:

> **A schedule acts at its start and at its end, like a command sent at those two moments. Between them, the
> latest command wins, whoever sent it: Home Assistant over MQTT, the web interface, the API, a key press on
> the display (17.8), or a schedule.**

| Situation | Result |
|---|---|
| Schedule "screen off 23:00-07:00"; nothing else | Off at 23:00, on at 07:00. |
| Home Assistant turns the screen on at 23:30 (someone walked in) | On, and it stays on: the schedule does not re-assert. Off again only if something says so; on at 07:00 is then a no-op. |
| A critical problem at 03:00 | ttywall does nothing about the screen by itself (D13). The example automation "critical wakes the screen" turns it on, and by the rule it stays on. |
| Two schedules overlap | The one that started later holds until it ends; then the other's values apply for the rest of its window. |
| The server was down across a start or end time | At start it works out the last schedule boundary of each display and the last command (kept in `runtime`); the later of the two decides. A display is never left in a state that both the schedule and the last command disagree with. |
| The display was disconnected | Nothing special: the desired state lives on the server and is sent at attach (screen state before the first paint). |
| The broker or Home Assistant is down | Schedules still act. This is the reason to have them at all. |
| "Schedules" switch of a display is off | Its schedules do nothing; only commands count. For people who want Home Assistant to own everything. |
| A key is pressed on the display's keyboard at 23:30, screen off by schedule (built, 17.8) | With "wake on key": a "screen on" command at 23:30. After `wake_for` (10 min) without a key the server sends "screen off", but only if that wake is still the latest screen command; anything said in between by Home Assistant, the web interface or a schedule stands. |
| A key changes the page while Home Assistant also sets pages | Both are commands; the later one shows. Focus, selection and overlays are not commands: they belong to the display's session and are dropped when the page changes. |

Not in ttywall, on purpose: presence, sun position, "wake on critical", any condition that is not a clock.
Those need sensors and logic Home Assistant already has; the entities of 5.2 are the interface. The Schedules
page shows, per display, the current value of each property and what set it ("screen off: schedule `night` at
23:00", "screen on: MQTT command at 23:31").

### 17.6 Alert behaviour (D12)

All of 3.3's policy is a settings section edited on the Alerts page; the values in a bootstrap file are the
file-managed form of the same section.

| Setting | Values | Default |
|---|---|---|
| Flash, per severity | `until_ack`, `calm_after: <minutes>` (then solid), `none` | crit `until_ack`, warn `none` |
| Whole-screen signal for crit | border flash, header bar only, none | border flash |
| Flash rate | 0.5 or 1 Hz (never above 1 Hz) | 1 Hz |
| Acknowledge lifetime | duration, or until resolved | 24 h |
| Mute default / maximum | minutes | 30 / 480 |
| A new crit breaks through a mute | off, or after N minutes | off |
| Per source override | any of the flash settings, or "never flash" | - |
| Per display override | "never flash on this display", whole-screen signal off | - |
| Master switch | flashing on/off (also an MQTT switch) | on |

Changes apply to the next render pass; no restart, no reconnect.

---

### 17.7 Look: the "console" style (owner, 2026-12-17)

The owner's reference for the look is a dense cluster console: every row used, thin coloured borders, inline
meters. Rules (they refine section 7's conventions; all fit the 16-colour palette of 17.3):

| Element | Rule |
|---|---|
| Box | Thin single border in the box's **accent** colour (a theme role per box, chosen in the page editor: green, purple, cyan, magenta, ...). Title inset in the top border in the accent colour: `─ Title · detail ─`, state at the right end (`ok`, `1 warn`, `STALE 3 min`). State wins over accent: warn = amber border, unacknowledged crit = red border whose corners and title flash (3.6), acknowledged = red steady, stale = grey. No padding inside boxes. |
| Table | Column headers dim; numbers right-aligned; text left-aligned and cut with `…`; values coloured only by threshold. **Meter cells**: a shaded track (`░`) with a coloured fill (`█`, eighth blocks when the font has them) and the value beside it, e.g. `████░░░░ 62.3G/149.8G`; colour by the column's thresholds (ok green, warn amber, high orange, crit red). **Group rows**: `▼ name  summary` with child rows indented under them. |
| Header strip | Optional rows of KPI blocks across the top: label (dim), value (bright, coloured by threshold), and a mini meter or sparkline. Any plugin can offer KPI facts; the dashboard chooses which and in what order. |
| Default theme | Near-black background; green, orange, pink-red, cyan, purple, amber; dim grey labels. Severity colours keep their roles, so colour-blind and monochrome themes still work. |
| Density | No blank rows or columns except one-cell gutters between boxes. |

#### Box appearance (#92)

A box may carry `appearance:` next to `title` and `options`; all keys optional, a box without it looks as before.

| Key | Values |
|---|---|
| `border` | unset (single; the alert state keeps its double and dotted lines), `single`, `double`, `heavy`, `rounded`, `ascii`, `dashed`, `none` |
| `accent`, `title_color` | theme role: `dim` (default), `accent`, `cyan`, `green`, `blue`, `magenta`, `grey`, `white`, `info`, `ok` (the console slot the role maps to, so themes recolour it) |
| `title` | `left` (default), `center`, `hidden` |
| `state_tag` | `false` hides the tag (`ok`, `1 warn`) while all is calm |
| `padding` | `0` (default) or `1` empty cell inside the border |

Glyph fallbacks (`render/term.py`): `rounded` is drawn on xterm and linux-blocks, `heavy` and `dashed` on xterm and on linux-blocks when the client reports them in its font (`borders`, docs/wire.md); on a console, `rounded` and `double` look like `single` until the client has patched the font; elsewhere
they fall back to `single`; `ascii` is `+-|` everywhere. State always wins: warn, acknowledged and stale recolour the frame and
crit flashes it whatever the style, the state tag is shown whenever the box is not calm, and with `border: none` the first row
becomes a title bar that turns into a bar in the state colour (flash colours for crit). `border: single` keeps the state's
double/dotted line. Checks: `core/pageoptions.py` (write: error naming box and key; load: the wrong key is dropped with a
warning). Editor: Appearance form in the page editor, generated from `APPEARANCE_SCHEMA` (`render/appearance.py`).

Defaults and fill (#535): a theme (`appearance:` in the theme document) and a page (`appearance:` next to `boxes`) can set `border`,
`title` and `fill` for all their boxes. Precedence per key: the box's own `appearance` over the page's over the theme's. Wrong
values are rejected on write (page: the configuration schema; theme: `ThemeError`). `fill: true` paints the box (frame included)
with the theme role `fill` (slot 24, `V_FILL`): only cells on the plain background are painted, so the state's title bar, flash
colours and a widget's own backgrounds win. The role is a palette entry 0-7 (the console has 8 background colours) and must
differ from the text, dim, title, crit, ok, warn and info colours and from acked, bar, bar_empty and spark so text stays readable; unset it equals the background role, so
`fill: true` shows nothing in a theme without it. The theme editor and the page editor have a "default look" form.

#### Time and liveness on every page

Built (#11): `general.header_clock` (`left|center|right|off`), `header_date`, `header_seconds`, `header_spinner` (Settings > Display defaults; the
spinner is `| / - \` so the stock font draws it) apply to every header; `dashboards.<id>.header` and `displays.<id>.header` (keys `clock`, `date`, `seconds`, `spinner`) override them, the display over the dashboard (`core.dashboards.effective_header`); the web form is a "Header clock" group in the dashboard editor and in Display settings > Screen. The built-in
theme `console` is the palette of the table above; `dark16` stays the default.

KPI header strip (#11, third part): `dashboards.<id>.kpi` is a list of up to eight cells (`source`, `fact` or `item`, `label`, `unit`, `digits`, `format`, `trend`, `thresholds` as the `value` widget) drawn as one row under the header (`render/kpistrip.py`, `HeaderInfo.kpi`), coloured by the thresholds, only when the body keeps six rows and the screen is 40 columns wide (a narrow screen shows the first cells that get ten columns each; a video wall draws the lead's strip across the combined width); set in the dashboard editor (with a live preview), YAML or import. Group rows (`render/widgets.py` `GroupRow`/`group_row`) head the nodes by role and the degraded workloads by namespace in the Kubernetes widgets when the box holds everything; their summary and workload widgets draw meters.

The current time is always on screen, in a place the user chooses (owner requirement):

| Setting (per dashboard, overridable per display) | Values |
|---|---|
| Clock position in the header | `left`, `center`, `right` (default), or `off` when a clock box is on the page |
| Clock content | time with or without seconds, 24 h or 12 h, date (`Thu 2026-12-17`, ISO, or off), time zone label |
| Activity indicator | on (default) / off; next to the clock |
| Big clock box | widget `clock.big` (the same widget as `clock.clock`, whose digits also grow with the box): large digits drawn with block characters (`█ ▀ ▄`), sized to the box (3x5, 5x7 or larger cells per digit), optional seconds, date line and time-zone label; several boxes may show different time zones (world clocks) |

The **activity indicator** is a small spinner that advances on every render the server sends (at least once a
second while the header shows seconds or the spinner is on). It proves the whole path server -> network ->
display is alive, complementing the client's own DISCONNECTED screen (which appears after 10 s without
frames). Glyphs come from the profile's glyph set: `░▒▓█▓▒` on the Linux console, with `|/-\` as the ASCII
fallback. It costs one or two cells per second (a few bytes).

### 17.8 Keyboard on the display (D24; built, milestone M14, except the SSH viewer)

A keyboard plugged into a display device controls what that display shows, and, where the administrator allows
it, acknowledges and mutes. Nothing needs a keyboard: a display without one behaves exactly as before (D4).

Principles:

- **The server stays authoritative.** The client turns key presses into key *names* and sends them; it draws
  nothing and decides nothing. Selection, overlays and the hint bar are cells in the picture the server renders,
  like everything else (D2, D3).
- **A closed set, end to end.** The client knows a fixed table of keys, sends only the ones the server asked
  for, and never forwards raw bytes. The server maps key names to a fixed table of actions. There is no text
  entry, no form and no command line on a display (0.3).
- **The display opens the connection** (D23): keys travel up the stream the display already has.
- **Physical presence is not a login.** What a keyboard may do is a per-display setting made by an
  administrator; the default lets a person look around and change nothing that others see, except the page.

#### Modes

| Mode (per display) | A person at the keyboard can | Default |
|---|---|---|
| `off` | Nothing. The client discards input as it does today. | |
| `navigate` | Change page, focus a box, select and scroll rows, open details and help, pause rotation, ask for a repaint, wake the screen (when "wake on key" is on). Everything they see is something the display's dashboards already show. | yes |
| `operate` | The above, plus: acknowledge the selected problem, acknowledge all (with a confirmation), mute and unmute, turn the screen off. | |

The mode is configuration, not control: it is set on the Displays page (admin) or in the bootstrap file, is
audited, and has no MQTT entity, so nothing on the broker can raise it. Acknowledge is ttywall's own
acknowledge (3.3); no key writes to a source. Mute is global (it silences every display), which is why it needs
`operate`.

#### Keys

Keys act on the innermost thing open: an overlay first, then the focused box, then the page.

| Key | Action | Mode |
|---|---|---|
| Left / Right, `p` / `n` | Previous / next page of the dashboard (wraps; pages below their minimum size are skipped, 17.1). In the details overlay: previous / next problem. | navigate |
| `1`-`9`, `0` | Jump to page 1-9, 10 of the dashboard. | navigate |
| `d` | Dashboard chooser (overlay), when more than one dashboard is reachable from this keyboard (settings below). Changes what the display shows now, not its assignment (17.1). | navigate |
| Tab / Shift-Tab | Focus the next / previous box, in reading order. | navigate |
| Up / Down | Move the selection one row in the focused box. With no box focused: focus the first box that has rows (PROBLEMS by convention, section 7) and select its first row. In an overlay: scroll. | navigate |
| PgUp / PgDn, Home / End | A boxful up / down; first / last row. | navigate |
| Enter | Details of the selected row; with a box focused and no row selected, details of the box. In the chooser and the confirmation: choose / yes. | navigate |
| Space | Pause rotation; again: resume. | navigate |
| `r`, F5 | Full repaint of this display (at most one per 2 s). | navigate |
| `?`, F1 | Help overlay. | navigate |
| Esc, `q` | Close the overlay; else clear the selection; else clear the focus. Never leaves the dashboard. | navigate |
| `a` | Acknowledge the selected problem (or the one shown in the details overlay). Nothing selected: the message line says "select a problem first". | operate |
| `A` | Acknowledge all: a confirmation overlay states the count; Enter confirms, any other key cancels. | operate |
| `m` | Mute for the default time (17.6); when muted: unmute. | operate |
| `b` | Screen off. | operate |
| Any key while the screen is off | Wakes the screen (below) and does nothing else, so a key pressed blind never acknowledges anything. | navigate |

There are no modifiers beyond Shift (Shift-Tab, `A`), no key-release events and no chords. Keys the table does
not name do nothing.

#### Focus, selection and scrolling

- A box is focusable when its widget reports rows. A widget marks, while it draws, which item each row shows
  (`canvas.row(y, item_key)`, an optional addition to plugin API version 1, 3.4). The shared `problems` and
  `table` widgets do this, so most plugins get selection without a change; they also take a scroll offset when
  there are more rows than fit. A widget that marks nothing is skipped by Tab.
- The selection is remembered by item key, not by row number: when the list re-sorts, the highlight follows
  the item. When the item disappears, the selection moves to the row that took its place, or clears.
- **Never colour alone** (section 7): the selected row is drawn in reverse video *and* its first cell becomes
  `>`; the focused box's title is drawn in reverse video inside brackets, `─[ PROBLEMS ]─`. The border keeps
  the colour and the flashing its state demands, so focus never hides an alert. Reverse video uses the theme's
  text and background roles, which exist in every theme including the monochrome one (17.3).

#### Hint bar and message line

The hint bar is the right-hand part of the footer row; it takes no row of its own, so showing or hiding it
never reflows a page.

| Setting `hints` (per display) | Bar is shown |
|---|---|
| `auto` (default) | From the first key press until the keyboard has been idle for `idle` (default 60 s). |
| `always` | Always, while the mode is not `off`. For a display that lives next to a keyboard. |
| `off` | Never; `?` still opens the help. |

```
 ALERT  desk-1 (240x67)  connected 6d 02:11  mute off  HOLD 4:12      </> page  ^v select  Tab box  Enter details  a ack  m mute  Space pause  ? help
```

- Each hint is the key in bright text and a dim label. Arrows are written `</>` and `^v`, which every glyph
  profile has. Only keys that work in the display's mode and in the current context are listed (in an overlay:
  `Esc close  ^v scroll  a ack`).
- Narrow screens: hints are dropped whole, from the end of this order: `? help`, `</> page`, `^v select`,
  `Enter details`, `a ack`, `m mute`, `Tab box`, `Space pause`, `1-9 page`. Footer fields yield before `? help`
  does, from the right (theme, source freshness, flash state, connection age); the alert word and the display's
  name never yield. At 40 columns the footer is the display's name and `? help`.
- The same place is the **message line**: the answer to an action ("acknowledged nas1 / disk-volume1", "muted
  30 min", "select a problem first") replaces the hints for 3 s.
- While rotation is held or paused by the keyboard, the footer says `HOLD m:ss` or `PAUSED`.
- The whole-screen signal for an unacknowledged crit (section 7) inverts the footer row, hints included, as
  before.

#### Overlays

Overlays are pages the server renders over the dashboard for one display. They are centred boxes with a single
border and a title; they never cover the header row or the footer row, so the clock, the counters, the
whole-screen signal and the hints stay visible. On a grid smaller than 100x30 an overlay fills everything
between header and footer. One overlay at a time; opening one closes the other.

| Overlay | Content |
|---|---|
| Help (`?`) | Every key of the display's mode with its action; a line saying which actions are not enabled on this display; display name, dashboard, page n of m, client and server version. |
| Problem details (Enter on a row) | Severity in words, source, kind and object, title, since when and for how long, last change, acknowledge state (by whom, until when; `upstream` when the source reports its own), the item's detail text wrapped to the box, and the source's freshness. Scrolls. Left / Right step through the problems in list order; `a` acknowledges. If the problem resolves while open, the overlay stays and says `RESOLVED hh:mm:ss`. |
| Box details (Enter on a focused box) | Source instance, plugin, state (ok, stale, failed, auth failed) with its age and last error text, item counts per severity, and rows that did not fit. |
| Dashboard chooser (`d`) | The reachable dashboards; Up / Down, Enter. |
| Confirmation (`A`) | "Acknowledge 7 problems? Enter = yes, any other key = no". |

All text in an overlay is source text and passes the same filter as the rest of the grid (only printable
codepoints, section 8). An overlay shows only what the items and facts in the state store hold: no secrets, no
raw API answers, no links to follow.

#### Rotation, screen power, and who wins

Keyboard actions are of two kinds, and only the second kind meets the rule of 17.5:

| Kind | Examples | Lives in | Rule |
|---|---|---|---|
| View state | Focus, selection, scroll position, open overlay, hint bar | The display's session, in memory | Gone on disconnect, on idle, and whenever the display's page or dashboard changes for any reason. Never persisted, never a command. |
| Commands | Page, dashboard, screen on/off, acknowledge, mute | The controller (5.2, 17.5) | Sent through the same controller as MQTT, the web interface and the API, with origin `keyboard`. **The latest command wins, whoever sent it**; a key press is neither stronger nor weaker than a Home Assistant button. |

- **Idle.** After `idle` (default 60 s) without a key, the overlay closes, selection and focus clear and the
  `auto` hint bar goes: an unattended display always returns to the plain dashboard.
- **Rotation.** Any key holds the display on its current page for `hold` (default 5 min) from the last key
  press, then rotation continues (the keyboard's form of 17.2's "a page command pauses rotation"). Space turns
  the hold into a pause that lasts until Space is pressed again, and ends by itself after 60 minutes so a
  forgotten pause does not freeze the wall. A page command from anywhere else during a hold wins: it shows its
  page and starts its own pause of one period.
- **Hold on problem** (17.2). While the keyboard is in use (not idle), a new unacknowledged crit does not pull
  the page away from under the person; the header and footer signal still shows it. Once the keyboard is idle,
  the jump happens, hold and pause notwithstanding.
- **Wake on key** (`wake`, per display, default on in `navigate` and `operate`). A key pressed while the
  screen is off is a "screen on" command with origin `keyboard`, sent at that moment. By 17.5 it then stays on.
  Because a person who woke a screen at night walks away without turning it off, `wake_for` (default 10 min,
  0 = stay on) ends it: after that long without a key the server sends "screen off", but only if the keyboard's
  wake is still the latest screen command for that display (the provenance kept for 17.5). If Home Assistant,
  the web interface or a schedule said anything about the screen in between, the keyboard's wake is over and
  nothing happens. This is the schedule rule applied to a short window: act at the start and at the end, never
  re-assert in between. With `wake` off, keys do nothing while the screen is off.
- **Schedules** are unaffected otherwise. The Schedules page names the keyboard like any other origin ("screen
  on: keyboard at desk-1 at 23:31", "page `network`: keyboard at desk-1 at 21:14").
- **Presence stays in Home Assistant** (D13). ttywall offers the fact and no logic: a per-display "Keyboard
  active" binary sensor (5.2), on from a key press until idle.

The console itself unblanks on a key press when the client blanks with the console method (4.6), before the
server has decided anything. The client therefore re-applies its commanded screen state whenever it reads input
while the screen is meant to be off, and the server's `C {"screen": ...}` that follows the key settles it
(**VERIFY (M14)** on the reference device: no visible flash of the stale picture).

#### How keys travel

`docs/wire.md` section 4 is the normative description. In short:

| Piece | Design |
|---|---|
| Capability | A client that can read keys lists `keys` in the `caps` of its `J` frame. |
| Switching on | The server sends `C {"keys": {"send": [...]}}` at attach and whenever the display's mode changes: the list of key names it wants. An empty list is "off". A client that has not received one sends no key, so a new client stays silent towards an old server, and an old client, which ignores unknown `C` keys and lists no `keys` capability, is never asked. The protocol version stays 2. |
| Parsing | On the client. tty1 stays in raw mode; the client reads bytes, recognises a fixed table of escape sequences of the Linux console and of xterm (arrows, PgUp/PgDn, Home/End, Shift-Tab, F1, F5), resolves a lone Esc after 50 ms, and maps single printable ASCII bytes to themselves. Everything else is dropped: control bytes, bytes above 0x7E, unknown sequences (swallowed to their final byte). |
| Minimal disclosure | A recognised key is sent only if it is in the server's list. In `navigate` mode the list holds no `a` or `m`; a password typed into the wrong keyboard leaves the device only as the few letters that are bound, and the server neither logs nor stores key names (only the actions they cause). |
| Frame | `K`, client -> server, JSON `{"k": "<name>"}`, one key per frame, payload at most 64 bytes. |
| Rate | The client sends at most 20 `K` frames a second and drops the rest (a held key auto-repeats faster). The server applies its own limit (30 a second, burst 60) and drops the excess. A stuck key must not take the display down: excess keys are dropped and counted, never a reason to close. Renders stay coalesced at 10 a second (3.6). |
| Bad input | A `K` frame that is not the JSON above, or is oversized, is a protocol error (close 4400). A well-formed key the server did not ask for, or one arriving while the mode is `off`, is ignored and counted: mode changes race with key presses. |
| Client states | Keys are sent only while a stream is attached. During pairing, DISCONNECTED, identify and the other screens the client draws itself, input is discarded as today. A reconnect starts with keys off until the server asks again. |

Cost on the client: an input reader on the event loop in place of the 0.5 s drain, a parser of about 60 lines
and one more frame type. Standard library only, as before (D16).

#### Server side

- **Session state.** Per display session: mode and key list sent, focused box, selected item key and scroll
  offset per box, open overlay, hint and message timers, last key time, hold and pause deadlines, a rate
  bucket. In memory only (3.6: "per viewer"); not in the settings store, not in `runtime`, not in backups.
- **Rendering.** The page is rendered and cached as today, per (page, size, profile, theme, phase). A session
  with view state gets a copy of that grid with a layer drawn on top: scrolled boxes (re-rendered for that
  session alone), selection and focus marks, the overlay, the footer's hint segment. Sessions without view
  state, which is every display nobody is touching, cost nothing extra. The differ sends only the cells that
  changed, so moving the selection one row costs two rows of cells. Opening and closing an overlay is a diff,
  not a full repaint.
- **Dispatch.** One table: key name x context (confirmation, overlay, box, page) -> action, with the mode each
  action needs. Commands go to the controller with origin `keyboard` and the display's id; the controller
  records them for 17.5 as it does for the other origins.
- **Audit and metrics.** Acknowledge, acknowledge all, mute, unmute, screen on/off and dashboard changes are
  written to the audit log with actor `display <name> keyboard` (actor type `display`; there is no user). An
  acknowledge made this way shows "acknowledged by keyboard at desk-1" wherever the acknowledger is shown.
  Navigation is not audited. `ttywall_display_keys_total{display, result}` counts `accepted`, `ignored`,
  `rate_limited`; key names are not a label.
- **Text mirror.** The web interface's mirror of a display (13) shows the same cells, overlays included.

#### What the keyboard can never do

- Reach settings, users, sources, secrets, pairing, backups or another display. The action table above is the
  whole surface; none of it is configuration.
- Type text. No field on a display accepts characters.
- Reach a shell or run anything on the device. The client has no key that it acts on locally (on a console),
  starts no process on input, and passes input to nothing but the `K` encoder. There is still no getty on any
  VT (4.5).
- Raise its own mode, or see a dashboard the administrator did not make reachable (`dashboards`, below).

A person at the device can also press keys that the kernel, not the client, acts on. These are closed
independently of the keyboard mode, since a keyboard can be plugged in whatever the setting says:

| Keys | Risk | Closed by |
|---|---|---|
| Alt-F1..F12, Alt-Left/Right (VT switching) | The dashboard disappears behind an empty VT, or behind tty3 with kernel messages (4.3). | The client takes its VT in process-controlled mode (`VT_SETMODE` with `VT_PROCESS`, an `ioctl` on its own controlling terminal: no root, standard library) and refuses every release request. Since #272 this is **off by default** (a login prompt must stay reachable at the device); the per-display setting `lock_vt` (web, MQTT switch, `C {"vt_lock"}`) turns it on, and `lock_vt = yes|no` in `client.conf` wins over the server. **VERIFY (M14)**; if a kernel refuses, the installer's fallback is a console keymap include that unbinds the `Console_*` keys. |
| Ctrl-Alt-Del | Reboot. | Installer: `systemctl mask ctrl-alt-del.target` and `CtrlAltDelBurstAction=none` in `/etc/systemd/system.conf.d/` (seven presses in two seconds otherwise force a reboot). |
| Alt-SysRq combinations | Reboot, kill processes, remount. | Installer: `kernel.sysrq = 0` in `/etc/sysctl.d/`. |
| Power, sleep and reboot keys of multimedia keyboards | Power off, suspend. | Installer: `HandlePowerKey=ignore`, `HandleSuspendKey=ignore`, `HandleRebootKey=ignore` in the logind drop-in (4.5). |
| Scroll Lock, Ctrl-S | The console stops output: a frozen picture with a live connection, which the DISCONNECTED screen cannot catch. | Raw mode already disables Ctrl-S. For Scroll Lock the client restarts output (`tcflow(TCOON)`) with every heartbeat. **VERIFY (M14)**. |
| Ctrl-C, Ctrl-Z, Ctrl-\ | Signals to the client. | Raw mode: they arrive as bytes and are dropped. |

The installer applies its part by default (`--keep-console-keys` skips it) and `--status` reports each item.
What stays open is what physical access always gives: the power plug, the SD card, the network cable (4.8).
A device that only pretends to be a keyboard can do what the display's mode allows and no more.

#### In a terminal window, and over SSH

- **`ttywall-tty --view`.** Keys work there too: a `--view` client is a display with its own key, so its
  display's mode applies. When its standard input is a terminal it lists `keys`, switches the terminal to
  no-echo, character-at-a-time input for the session (restored on exit, also after a crash signal), and keeps
  Ctrl-C. Two keys are handled locally and never sent: `q` and Ctrl-C quit. `--no-keys` makes it passive.
  There is no VT to lock and no screen to wake.
- **SSH pty viewer** (optional, 3.7). The server parses the pty's input with the same key table and feeds the
  same dispatch, so the viewer gets the same keys, overlays and hint bar; `q` and Ctrl-C close the session.
  Each viewer key gets the same three-way mode (default `navigate`). This changes one thing that exists today:
  a viewer's `a` acknowledges only when its key is set to `operate`. Audit actor: `viewer <key name> keyboard`.

#### Settings

Per display, on the Displays page (admin) and in the bootstrap file under `displays.<id>.keyboard`:

| Setting | Values | Default |
|---|---|---|
| `mode` | `off`, `navigate`, `operate` | `navigate` |
| `hints` | `auto`, `always`, `off` | `auto` |
| `idle` | 10 s - 10 min | 60 s |
| `hold` | 0 - 60 min | 5 min |
| `wake` | on / off | on |
| `wake_for` | 0 (stay on) - 120 min | 10 min |
| `dashboards` | `assigned` (only the display's own), a list, or `all` | `assigned` |

The Displays page also shows whether the display's client can send keys at all ("client too old for keyboard
support" when the `keys` capability is missing) and when a key was last received. Changes apply to the live
session at once (a new `C {"keys": ...}`), without a reconnect.

Not in the first version, on purpose: mouse and touch; key bindings editable by the user; typing a search;
un-acknowledge from the keyboard (the web interface has it); per-user keyboards (a PIN before `operate`) -
noted under "Later" in section 9.

---

## 18. Migration from the current code

What happens to each part of the PoC, in milestone order. "Stays" means no change required by this redesign.

### 18.1 By module

| Part | Fate | When | Detail |
|---|---|---|---|
| `render/` (cells, diff, layout, widgets, term, info) | Stays; extended | M11 | Colour arguments become theme roles (a compatibility map keeps numeric colours working for `clock`/`selftest` until they are converted); the render cache key gains the theme; layout learns dashboards (a page list is already what it gets). |
| `core/state.py` | Stays; persistence swapped | M6 | `Store.save`/load of `state.json` is replaced by the `runtime` table behind the same methods; a one-time import of an existing `state.json`, which is then renamed `state.json.imported`. |
| `core/rules.py`, `core/severity.py`, `core/httpclient.py` | Stay | - | |
| `core/scheduler.py` (plugin runtime) | Stays; small change | M6 | Checks `Plugin.api`; passes a secret resolver into `Context`. A new, separate `core/schedules.py` handles display schedules (M11); the names are close, the jobs unrelated. |
| `plugins/base.py` | Changes | M6 | `Context.secret` asks a resolver (store, file or env) instead of calling `config.get_secret` directly; `Plugin` gains `api`, `title`, optional `test`. New `ttywall/plugin_api.py` re-exports the public names. `plugins/clock.py`, `selftest.py` switch their imports to it. |
| `config.py` | Splits | M6 | Schema, typed `Config`, `parse_duration`, `get_secret` stay and become the definition of the bootstrap file and of the snapshot. `DisplayConfig.public_key` goes (M8); `dashboards`, `schedules`, `themes` sections are added (M11). New `settings/` package: `db.py` (SQLite, migrations), `store.py` (objects, origins, revisions), `secrets.py`, `snapshot.py` (store -> `Config`). |
| `app.py` | Changes | M6, M7 | Start order becomes: process settings -> open store -> import bootstrap file -> build snapshot -> start as today. `apply_config` stays and is called for store changes as well as SIGHUP. Privilege drop at the very start (M9). |
| `transport/viewers.py` | Stays; extended | M8, M11 | The registry and render loop are transport-neutral already (`send`, `send_control` callbacks). Displays come from the store, not `config.displays`. Gains dashboard, theme and font per viewer, and resize from an `S` frame. |
| `transport/wire.py` | Changes | M8 | Protocol 2: one frame per WebSocket message, so the 4-byte length and the incremental decoder are no longer needed on the server; frame types and payload builders stay. |
| `transport/sshd.py` | Shrinks | M8 | Framed mode (subsystem `ttywall`, hello time-out, heartbeat task, frame handling: about half the file) is removed. pty mode stays as the optional viewer; keys come from `viewer_keys` instead of `displays`. |
| new `transport/displayws.py` | New | M8 | WebSocket handler: key check, hello, heartbeat, control, status, repaint, close codes. Reuses the session logic taken out of `sshd.py`. |
| new `transport/pairing.py` | New | M8 | Pairing window, requests, key issue, rotation, revocation. |
| `control/http.py` | Becomes `web/` | M7 | Probes and metrics stay as they are. `/api/state`'s builder becomes `/api/v1/state`. New: `web/app.py` (routes, middleware), `web/auth.py`, `web/api_*.py`, `web/templates/`, `web/static/`. |
| `control/mqtt.py` | Stays; small changes | M9, M11 | Displays from the store and discovery on display add/remove (the functions already take a display list); "Dashboard" and "Schedules" entities; broker settings from the Supervisor in app mode. |
| `control/controller.py` | Stays; extended | M11 | Remains the single entry for commands. Gains `set_dashboard`, and records who commanded what and when, for the precedence rule. |
| `control/metrics.py` | Stays; new metrics | M7+ | |
| `pi/ttywall-tty` | Changes; moves to `client/` | M8 | Kept: framing codec, frame watchdog, back-off, DISCONNECTED/identify/connecting screens, tty handling, blanking, status collection, `sd_notify`. Removed: `ssh_argv` and the subprocess handling. Added: TLS connection with pin check, the WebSocket subset, pairing, credentials file, font change, key replacement, `--view`, `--pair`. Still one file, still standard library only. |
| `pi/setup.sh` | Replaced | M8 | By the generated `ttywall-client-install.sh` (4.1), built from `client/install/` parts by `scripts/build-installer.py`. |
| `pi/ttywall-display.service`, `pi/README.md` | Change | M8 | Unit: state directory, new config path. README becomes `docs/display-device.md`. |
| `Dockerfile` | Changes | M9 | No `USER`; adds Jinja2 and `cryptography` explicitly; exposes 8080, 8443, 2222; multi-arch build in CI; description label no longer says "over SSH". |
| `compose.yml`, `deploy/dev/` | Change | M8, M9 | Port 8443, a data volume, no mounted host key or config needed; `.dev` SSH keys only for the viewer test. |
| `charts/ttywall`, `deploy/kubernetes` | Change | M9 | `sshHostKey.existingSecret` no longer required; `service.ssh` becomes optional `service.viewer`; new `service.display`, `secretKey.existingSecret`, `adminPassword.existingSecret`; persistence on by default; ConfigMap optional; Ingress/HTTPRoute documented for WebSocket. The RBAC rules and their CI test stay. |
| `examples/config.example.yaml` | Changes | M6, M8, M11 | Follows the bootstrap schema at each step. |
| `scripts/dev.sh`, `ptycap.py`, `picheck.py` | Change | M8 | `view` uses `ttywall-tty --view` or the SSH viewer; `picheck.py` drives the client over the WebSocket; `keys` only makes viewer keys. |
| `docs/INTERFACES.md` | Updated per milestone | M6+ | Sections 4, 6, 7 are rewritten at M7/M8; the plugin section moves to `docs/plugins.md`. |
| Tests | | | `tests/render`, `core`, `chart`, `plugins`, golden frames: stay. `tests/transport/test_sshd.py`: framed cases move to a new `test_displayws.py`, pty cases stay. `tests/pi`: framing and screen tests stay, transport tests are rewritten. New: `tests/settings`, `tests/web`, `tests/plugin_api`, `tests/installer` (runs the script in containers of each supported OS with `--dry-run` and for real). |

### 18.2 Order of work, so that every step leaves a running system

| Step | M | Change | Still works afterwards |
|---|---|---|---|
| 1 | M6 | Add `plugin_api.py`; add `settings/`; the server starts from YAML -> store -> snapshot | Everything, unchanged from outside (same YAML, same SSH displays). |
| 2 | M6 | Secrets resolver in `Context`; runtime state into the store | Same. |
| 3 | M7 | `web/` with auth; `/api/state` behind login | SSH displays; MQTT. Scrapers of `/api/state` need a token (one-release alias). |
| 4 | M8 | Add `displayws.py` + pairing next to the SSH framed mode; new client | Both transports for one release: old clients keep working while devices are re-installed. |
| 5 | M8 | Remove SSH framed mode and `displays.*.public_key`; SSH becomes viewer-only, off by default | New clients only. This is the one breaking step; the changelog says so. |
| 6 | M9 | Entrypoint, app mode, chart/compose rework | All three deployments. |
| 7 | M10-M13 | Web configuration, dashboards and the rest, each additive | - |

### 18.3 Dependencies

| Package | Why | New? |
|---|---|---|
| `aiohttp` | HTTP server, WebSocket server, source clients | no |
| `aiomqtt` | MQTT | no |
| `PyYAML`, `jsonschema` | Bootstrap file, validation of every settings object | no |
| `asyncssh` | Optional viewer | no (could become an optional extra later) |
| `cryptography` | AES-GCM for secrets, the self-signed certificate, OIDC token checks | already installed as a dependency of `asyncssh`; now direct |
| `Jinja2` | Web templates (auto-escaping) | yes |
| standard library `sqlite3`, `hashlib.scrypt`, `secrets`, `zipfile` | Store, password hashes, keys, backups | - |

The display client and the installer add nothing: Python standard library and POSIX `sh`.

### 18.4 Keyboard support (M14), by module

Built (all but the `transport/sshd.py` row, still open). What 17.8 changes in the code as it stands after M12:

| Part | Change |
|---|---|
| `client/ttywall-tty` | `drain_input` and the 0.5 s `_drain_loop` become an input reader on the event loop feeding a key parser (fixed sequence table, lone-Esc timer); `keys` in `J.caps`; handling of `C {"keys"}`; `K` frames with the client-side rate limit; VT lock (`VT_SETMODE`) and `tcflow(TCOON)` on the owned tty; no-echo input, `q` and `--no-keys` in `--view`. Still one file, standard library only. |
| `client/install/` | Console-key step (sysctl, systemd and logind drop-ins), `--keep-console-keys`, lines in `--status`, manifest entries so `--uninstall` restores them. |
| `transport/wire.py`, `displayws.py` | Frame type `K` (size cap, JSON check, server-side rate bucket); `C {"keys"}` in the attach sequence and on a settings change. |
| `transport/viewers.py` | Per-session view state; idle, hold, pause and wake timers; the layer pass after the cached page render. |
| new `core/keyboard.py` | Key names, the action table (key x context -> action, mode needed), dispatch. No I/O: unit-testable alone. |
| `render/` | `canvas.row(y, item_key)` and scroll offset in the shared `problems` and `table` widgets; selection and focus marks; overlay boxes; footer hint segment with the narrow-screen order. Exported through `ttywall.plugin_api` as an optional addition to API version 1. |
| `control/controller.py` | Origin `keyboard` with the display id, for provenance (17.5) and audit; the `wake_for` end as a conditional command. |
| `control/mqtt.py` | "Keyboard active" binary sensor per display. |
| `config.py`, `settings/`, `web/` | `displays.<id>.keyboard` (schema, defaults, bootstrap file); fields on the Displays page; audit actor type `display`. |
| `transport/sshd.py` | Last: pty input through the same parser and dispatch; mode per viewer key. |
| Docs | `docs/wire.md` section 4 becomes "built"; `docs/display-device.md` (keys, console hardening); `docs/INTERFACES.md`. |

---

## 19. Documentation, including for AI coding agents

Plugins are where most outside contributions will land, and many will be written with an AI coding agent. The
documentation is planned so that an agent with the repository checked out, and no other context, can write a
correct plugin; a human gets the same benefit. The rule for all of it: **facts that exist in code are generated
from code**, prose explains only what code cannot say.

### 19.1 The set

| File | Reader | Content | Kept correct by |
|---|---|---|---|
| `README.md` | People deciding whether to use it | What it is, a picture, quick start for each deployment, links. | Hand; quick-start commands run in CI. |
| `AGENTS.md` (repository root) | Any AI coding agent; tool-neutral | How to set up, build and run tests; repository map; the hard rules (below); where the plugin guide and template are; what "done" means (19.3). Short: one screen of rules, then pointers. `CLAUDE.md` carries the same full rule set (owner decision) plus what is specific to Claude Code; a CI check fails when the rule blocks of the two files differ. | Hand; a CI check runs every command it quotes. |
| `docs/plugins.md` | Plugin authors, human and AI | The contract of 3.4 in full: `Plugin`, `Context`, `Snapshot`, `Item`, severity and its mapping, errors and `AuthError`, liveness for streams, `ctx.http` and rate discipline (one session, concurrency cap, jitter, back-off, no polling faster than the source updates), secrets, `config_schema` and how it becomes a web form (supported keywords, `x-ttywall` extensions, a schema next to a picture of its form), widgets (`Canvas` helpers, theme roles, column priorities, minimum size, glyph fallbacks), testing with a fake server, versioning policy. | Signatures, the public name list and the supported schema keywords are generated from `ttywall.plugin_api`; examples are doctested. |
| `docs/plugins/<name>.md` | Users of a plugin | What it shows, the least-privilege account to create at the source, options table, what counts as a problem. | Options table generated from `config_schema` and `secrets`; CI fails when a built-in plugin has no page. |
| `docs/snapshot.schema.json` | Authors of external plugins, in any language | JSON Schema of a snapshot. | Generated from the dataclasses; tested against them. |
| `examples/plugin-template/` | Copied to start a plugin | `example.py` (a complete small plugin: options, one secret, `poll`, severity mapping, one widget, `test`), `fake_server.py`, `test_example.py`, `fixtures/`, `README.md`. The template is itself a tested plugin. | Its tests run in CI like any other plugin's. |
| `docs/api.md`, `/api/v1/openapi.json` | Script and integration authors | The management and display APIs. | Generated from the route table. |
| `docs/wire.md` | Authors of other display clients | The display protocol. | Hand; the protocol tests cite it. |
| `docs/display-device.md`, `docs/home-assistant.md`, `docs/kubernetes.md`, `docs/docker.md`, `docs/security.md` | Operators | Installing and running. | Hand. |
| `llms.txt` (repository root, and served by a documentation site if one exists) | Agents arriving without the repository | An index: one line per document above with its purpose, plugin guide and template first. | Generated from the documentation tree. |
| `.claude/skills/ttywall-plugin/SKILL.md` | Claude Code users | A thin wrapper: when asked for a new plugin, read `AGENTS.md` and `docs/plugins.md`, copy the template, follow the checklist, run `scripts/plugin-check`. No rule lives only here. | Hand; small by design. |

### 19.2 Rules an agent is given (in `AGENTS.md`, each enforced by a check where one is possible)

| Rule | Enforced by |
|---|---|
| A plugin only reads from its source. No write, acknowledge, restart or configuration call, ever. | Fake servers fail the test on any method other than GET (or a declared read-only POST such as a query or event subscription, listed per plugin); review. |
| Secrets: only through `ctx.secret`; never in logs, exceptions, facts, item text, fixtures or docs. | The secret-leak test plants a marker value as every secret and searches logs, state and API answers for it. |
| Import only from `ttywall.plugin_api` and the standard library, plus `aiohttp` types. No new dependency without asking. | An import-linter rule; the requirements file is hash-pinned. |
| No real host names, addresses or domains anywhere; fixtures are synthetic or scrubbed by the scrubbing script, which fails closed on unknown patterns. | The scrubber in CI; a pattern scan for non-documentation addresses. |
| Network access only through `ctx.http`. No own sessions, no blocking calls, no threads, no subprocess (except plugins that declare one, such as `talos`). | Lint rule on imports and calls. |
| Staleness over invention: when the source cannot be read, raise; never publish made-up or cached-as-fresh data. | Template tests: unreachable -> `failed`, wrong credentials -> `auth_failed`. |
| Widgets: render from 40x8, theme roles only, no borders, ASCII fallback for every non-ASCII glyph. | Golden frames at 40x8 and 80x24 in both glyph profiles. |
| Do not change the plugin API, the wire protocol or the database schema as a side effect of writing a plugin. | The contract tests; reviewers. |

### 19.3 The plugin checklist ("done" for a human or an agent)

`scripts/plugin-check <name>` runs every automated item and prints the list with pass/fail; a pull request for
a plugin shows its output.

1. `api = 1`, `name`, `title`, `config_schema` (with titles and descriptions, `additionalProperties: false`),
   `secrets` declared; the schema validates and renders to a form (automated).
2. Unit tests against a fake server cover: a healthy answer, each problem condition it claims to detect, wrong
   credentials (`auth_failed`), unreachable source (`failed`), a malformed answer (automated).
3. Read-only check and secret-leak check pass (automated).
4. Each widget has golden frames at 40x8 and at one realistic size, `linux` and `xterm` profiles (automated).
5. `docs/plugins/<name>.md` exists; its options table is regenerated; it says exactly which account, role or
   permission to create at the source (automated for existence and table, human for the content).
6. Request rate is stated and reasonable for the source; streams send keep-alives (human).
7. Registered as a built-in or as an entry point; appears in `GET /plugin-types` (automated).

The acceptance test in M13 is this section's proof: an agent given only the repository writes a plugin for a
service with a recorded fake, and `plugin-check` passes without a person editing the result.

### Note on the M8 memory and idle-traffic targets (#656)

- Memory: the first target ("RSS < 20 MB") was set before the client used asyncio, `ssl` and pixel boxes. Measured on CPython 3.13 (x86-64): the bare interpreter is 8.6 MB RSS / 2.8 MB anonymous, `import asyncio` + `ssl` 19.4 MB / 10.4 MB, the client module on top 24 MB / 12.8 MB (`tests/client/test_memory.py` bounds this). That is the floor without replacing asyncio, so "RSS < 20 MB" is not reachable with this design; the target is now **RssAnon < 25 MB** (VmRSS also counts shared libraries and the mapped framebuffer). The one thing of ours that was large, the pixel-box shadow, was a framebuffer-sized buffer (4 MB at 1920x1080 and 16 bit, 8 MB at 32 bit); it now holds the boxes only. The measurement on a Pi after the change is still open.
- Idle traffic: "< 100 bytes/s" means a page that does not change. Measured on the server side (`tests/render/test_idle_traffic.py`): 0.2 B/s of text for a minute without a seconds clock; the header seconds clock repaints one or two cells (about 13 B/s of terminal bytes, plus the frame and TLS overhead of about 28 bytes per second); a pixel clock with seconds sends one small picture per second (about 330 B/s at 320x160, 600 B/s at 640x360, 1.4 kB/s for an analog face). Turn off `seconds` on the clock (the pixel clock then costs about 4 B/s) to be inside the target.
