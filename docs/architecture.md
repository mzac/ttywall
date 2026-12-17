# ttywall architecture

Design document for ttywall, a text-mode wall/desk status display. Items marked **VERIFY** are checked by a PoC milestone. References like "Q1" point to open questions tracked outside this document.

---

## 1. Inventory of status sources

Severity vocabulary used below: **crit** (flash until acknowledged), **warn** (coloured, steady by default),
**info** (shown, never a problem), **unknown/stale** (the source itself cannot be read).

"Realtime" column: W = watch/stream available and recommended, P = polling only (interval given).

### 1.1 PoC sources (D5)

| Source (plugin) | API / protocol | Auth, least privilege | Realtime | A "problem" is |
|---|---|---|---|---|
| Kubernetes (`kubernetes`) | API server list + watch (HTTP streaming, bookmarks); `metrics.k8s.io` for CPU/memory | In-cluster ServiceAccount; ClusterRole with get/list/watch on nodes, pods, events, deployments, statefulsets, daemonsets, jobs, cronjobs, pvc, pdb. NO secrets, NO write verbs, no `pods/exec` | W (changes arrive in under 1 s); metrics P 30 s | Node NotReady / pressure condition / unexpectedly cordoned; pod CrashLoopBackOff, ImagePullBackOff, Pending > 5 min, OOMKilled in the last 15 min; workload with unavailable replicas > 5 min; failed Job; CronJob with no success within 2 periods. Warning events are info. |
| Talos (`talos`) | Talos API (gRPC over mTLS, port 50000); COSI resources (`machinestatus`, `services`, `members`, `etcdmembers`, `addressstatus`, `volumestatus`, `extensions`) | A Talos ServiceAccount (CRD `talos.dev/v1alpha1`) with role `os:reader`; Talos writes a Secret holding a talosconfig and renews it in place (mount WITHOUT subPath). The cluster's machine config must allow the namespace and role (`KubeTalosAPIAccessConfig`) | W possible (COSI watch); PoC: P 30 s through the `talosctl` binary with a fixed allow-list of read commands | Stage not `running`; a system service unhealthy; etcd member missing, no leader, alarm; node on a different Talos version or install image than the others; system volume > 85 %; API VIP held by nobody. `os:reader` is still sensitive (can read service logs): keep the credential in one container only. |
| Icinga 2 (`icinga`) | REST API, HTTPS port 5665: `GET /v1/objects/hosts|services` (filter `state != 0`), `GET /v1/status/CIB`, `POST /v1/events` (event stream) | An `ApiUser` with permissions only `objects/query/Host`, `objects/query/Service`, `status/query`, `events/StateChange`, `events/AcknowledgementSet`, `events/AcknowledgementCleared`, `events/DowntimeStarted`, `events/DowntimeRemoved`. Basic auth. Icinga's CA is private: pin its CA certificate, do not disable verification | W (event stream, one long HTTP response, one JSON object per line) + full resync every 5 min | Host DOWN (hard state) = crit; service CRITICAL = crit, WARNING = warn, UNKNOWN = warn. Soft states are info. Acknowledged in Icinga or in a downtime = shown as acknowledged, never flashes. Event stream lost > 60 s = stale. |
| LibreNMS (`librenms`) | REST API `/api/v0`: `/alerts?state=1`, `/alerts?state=2`, `/devices`, `/ports?columns=...`, `/system` | API token (`X-Auth-Token`) of a dedicated user with the global read role | P 30-60 s (LibreNMS itself polls devices every 5 min; faster buys nothing). Later option: LibreNMS alert transport "API" pushing to a ttywall webhook | Active alert: severity from its rule (critical/warning); device down = crit; alert acknowledged in LibreNMS = acknowledged. Poller not run for > 15 min = warn. |
| UniFi Network (`unifi`) | Gateway HTTPS: classic `/proxy/network/api/s/<site>/stat/health`, `stat/device`, `stat/sta`; v2 `/proxy/network/v2/api/site/<site>/...`; official Integration API `/proxy/network/integration/v1/...` (smaller) | Local API key in header `X-API-KEY`. A key has the rights of the admin that made it: create a dedicated local admin with the View Only role and make the key as that user. **VERIFY** which paths a view-only key may read (some v2 statistics paths have needed a full admin). Self-signed certificate: pin it | P: `stat/health` 10 s, `stat/device` 30 s, `stat/sta` 60 s. A WebSocket event feed exists (`/proxy/network/wss/s/<site>/events`) but is undocumented and session-cookie based: **VERIFY** with an API key before relying on it. Keep at most 2 requests in flight; the gateway API times out under bursts | WAN down or failed over = crit; adopted device offline = crit (gateway/switch) or warn (AP); device upgrading/provisioning = info; gateway temperature or memory high = warn; WAN loss > 2 % or latency over a threshold for 3 polls = warn. API unreachable only after 180 s of failures (single timeouts are normal). |
| Tailscale (`tailscale`) | Cloud API `https://api.tailscale.com/api/v2/tailnet/-/devices?fields=all` | OAuth client with read-only device scope (`devices:core:read`; add routes read if route approval is shown); access tokens last 1 h and are refreshed by the plugin. Needs outbound internet from the pod | P 60 s (no stream; webhooks need a public endpoint). Alternative for later: a `tailscaled` sidecar or `tsnet` node and its LocalAPI (`status`, bus watch) = realtime peer state without the cloud API, at the price of one tailnet device | Only for devices the config marks as infrastructure (by tag or name): offline > 5 min = crit; key expiry < 14 d = warn; subnet route advertised but not approved = warn; no primary router for a watched route = crit; client update available = info. Phones and laptops going offline are never problems. |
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
| ttywall itself (`self`) | Collector freshness, viewer count, MQTT state; the Pi client reports its own temperature, under-voltage flag (`vcgencmd get_throttled`), uptime in its status frames | - | W | A source stale = unknown for that box (grey border, "STALE 3 min"); Pi under-voltage or > 80 C = warn. |
| Private overview (private plugin) | The owner's private tool's HTTP API (security findings, DNS detail, per-device data) | its own read-only login | P 30 s | Lives in the owner's private repo (section 6). |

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

## 2. Getting the picture from the cluster to the Pi

### 2.1 Requirements

1. Near-zero CPU, memory and writes on the Pi; nothing to build or update often on it.
2. The Pi shows by ITSELF a clear "DISCONNECTED since HH:MM" screen on network loss, pod restart, cluster down,
   or a server that is connected but frozen. A frozen dashboard that looks alive is the worst failure.
3. Reconnect without anyone touching the Pi.
4. The Pi is a physical device on a desk: whatever credential it holds must be worth nothing to a thief
   beyond "can see the dashboard".
5. More displays or viewers later, each with its own size and page.
6. Screen power must be controllable from the cluster side.

### 2.2 Options compared

| | (a) SSH to the app | (b) `kubectl attach/exec` | (c) raw TCP/WebSocket + tiny client | (d) thin client renders locally | (e1) mosh | (e2) `socat` + TLS |
|---|---|---|---|---|---|---|
| How | Pi runs `ssh`; the app is the SSH server (embedded) or sits behind `sshd` + forced command | Pi holds a kubeconfig and attaches to the pod's TTY | Pod streams ANSI; a small program on the Pi writes it to tty1 | Pod sends data (JSON); the Pi lays out and draws | Pi runs `mosh`; state-sync over UDP | Pi runs `socat OPENSSL:host:port /dev/tty1`; mutual TLS |
| Code on the Pi | none (stock OpenSSH) + ~200 lines supervisor | none (kubectl binary, ~50 MB) + supervisor | custom client (must be written, shipped, updated) | most of the project | none + supervisor | none + supervisor |
| Pi load | very low (one cipher stream of < 2 kB/s) | low, but kubectl holds ~40 MB and an HTTP/2-SPDY session | lowest | highest; a TUI stack on the Pi | low | very low |
| Auth / encryption | built in: per-display key pair, pinned host key | Kubernetes token on the desk device | to be built (TLS, client auth) | to be built | bootstrap over SSH, then its own crypto | built in (certificates) |
| Blast radius if the Pi is stolen | view the dashboard until the key is removed | API server reachable from the desk; `attach`/`exec` rights are hard to scope to "view only" (exec = code execution in the pod); RBAC mistakes expose the cluster | view the dashboard | view raw data | as (a) plus a real `sshd` and login user in the pod | view the dashboard |
| Terminal size, resize | native (pty request, window-change) | native | to be built | n/a | native | none (must be sent out of band) |
| Dead-link detection | `ServerAliveInterval` + app heartbeat frames | weak (hangs on API server/kubelet hiccups) | to be built | to be built | shows "last contact N s ago" itself; but a restarted server never comes back (session is gone) | none |
| Survives pod restart | reconnect (new session) | re-attach; the pod name changes | reconnect | reconnect | NO (needs a new bootstrap) | reconnect |
| Path through the cluster | one TCP port on a LoadBalancer (or tailnet) address | API server -> kubelet -> container runtime: three more parts in the display path, and the display dies with the control plane | one TCP port | one TCP port | SSH port + a UDP port range | one TCP port |
| Several viewers | each session = one viewer | all share one TTY (same size, same page) | yes | yes | one server process per viewer | yes |
| View from a laptop for development | `ssh` from any terminal | kubectl | needs the client | needs the client | mosh | `socat`/`openssl s_client` |
| Verdict | **recommended** | rejected (security, fragility) | good, but re-builds what SSH gives for free | rejected (D3) | rejected (pod restarts, UDP range, real sshd) | honourable fallback if SSH is unwanted |

Other ideas looked at and dropped: a shared `tmux`/`screen -x` session over SSH (one size and page for all
viewers, a full shell environment in the container); VNC or video streaming of a rendered screen (is web/graphics
rendering by another name, D2); a serial cable (the Pi is not next to the cluster).

### 2.3 What the Linux framebuffer console can do (it constrains the renderer)

| Topic | Fact | Consequence |
|---|---|---|
| Colours | 16 colours. 256-colour and truecolor SGR codes are accepted but mapped to the nearest of the 16. The palette can be redefined (`ESC ] P n rrggbb`), but on truecolor framebuffers (the Pi's DRM console) a palette change only affects cells drawn afterwards | Design every widget for 16 colours. Send a custom palette once at attach (dark theme), then a full redraw. Do not animate by palette tricks. |
| Blink | The framebuffer console does not blink; the blink attribute shows as a bright background | Flashing is done by the SERVER redrawing border cells at about 1 Hz (two phases). Cost: a few hundred bytes per toggle (section 2.4). |
| Glyphs | A console font holds 256 or 512 glyphs. No fallback fonts, no double-width, no emoji, no braille. Terminus (512-glyph `Uni2` set) has Latin-1/2 (French accents), single and double box drawing, shades and basic blocks | Renderer has a glyph profile per terminal type with ASCII fallbacks. **VERIFY (M0)** which block elements (`▁▂▃▄▅▆▇█`) the packaged Terminus PSF carries; if the sparkline eighths are missing, use a 4-level set (` ░▒▓█`) or build a custom PSF from the Terminus BDF with `bdf2psf` (v1). With a 512-glyph font one attribute bit is used for the glyph index: **VERIFY** that bright foreground colours still work (expected: yes on fbcon; bright backgrounds may not). |
| Font sizes at 1920x1080 | 6x12 = 320x90; 8x14 = 240x77; **8x16 = 240x67**; 10x20 = 192x54; 12x24 = 160x45; 16x32 = 120x33 | 8x16 is an ordinary terminal size on a 22-24 inch 1080p panel at arm's length. 8x14 (77 rows) is the dense option; 12x24 is the "read it from across the room" option. Layouts are defined on a grid and reflow per size; the PoC targets 240x67 and must not break at 160x45. |
| Cursor, wrap, scroll | Cursor hidden with `ESC[?25l`; autowrap off with `ESC[?7l`; never write the bottom-right cell with wrap on | Sent at attach. The differ uses absolute cursor addressing only, never newlines or scrolling. |
| Kernel and boot messages | printk and systemd status lines are written to the active console and would scribble over the dashboard | Move the kernel console off tty1 (section 4.3) and let the server send a full repaint every 5 min as cheap insurance. |
| kmscon | Userspace console with truecolor and full Unicode fonts; packaged in Debian | More RAM/CPU and one more moving part on the Pi, for gains (braille plots, 256 colours) the dashboard does not need. Not in the PoC; possible later as a second terminal profile because the renderer is profile-driven. |
| fbterm | Unmaintained | Avoid. |
| `TERM` | `linux` on the Pi; `xterm-256color` for laptop viewers | Two profiles in `render/term.py`. The server writes escape sequences itself (a small fixed set); no terminfo/curses dependency. |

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
                       Kubernetes cluster                                         desk
 +----------------------------------------------------------------+      +---------------------+
 |  ttywall pod (1 replica, strategy Recreate)                   |      |  Raspberry Pi 4     |
 |                                                                |      |                     |
 |  plugins (asyncio tasks)       state store        renderer     |      |  ttywall-tty       |
 |  kubernetes --watch--+      +--------------+   +------------+  |      |  (python3, stdlib)  |
 |  icinga ----stream---+----> | items, facts | ->| pages      |  | SSH  |    |  spawns        |
 |  homeassistant --ws--+      | problems     |   | widgets    |  | 2222 |    v                |
 |  unifi ------poll----+      | ack / mute   |   | cell grid  |--+----->|  ssh -T -s ttywall |
 |  tailscale --poll----+      +------+-------+   | diff/ANSI  |  |framed|    |  frames        |
 |  talos ------poll----+             |           +-----+------+  |      |    v                |
 |  (sidecar or subprocess)           |                 |         |      |  /dev/tty1 (fbcon)  |
 |                                    v                 v         |      |  blank/unblank      |
 |  control: MQTT client <-------> commands        viewers        |      |  local DISCONNECTED |
 |           HTTP :8080 (/healthz /metrics /api/state)            |      |  screen             |
 +-----------|----------------------------------------------------+      +---------------------+
             | MQTT (discovery, state, commands)
             v
       MQTT broker  <---->  Home Assistant  <----  Zigbee button, presence sensor, automations
```

| Component | Job |
|---|---|
| Plugin runtime | Starts one asyncio task per configured plugin instance, restarts it with back-off when it raises, gives it a `Context` (config, secrets, HTTP session, logger, `publish`). |
| State store | In-memory. Holds per source: `items` (things with a severity), `facts` (numbers and strings for widgets), freshness. Detects changes and wakes the renderer. |
| Problem model | Derives the problem list from items, applies user rules, tracks acknowledge/mute, decides what flashes. |
| Layout engine | Pages = grids of boxes; each box is a widget bound to a plugin instance. Reflows for the viewer's size. |
| Renderer | Draws widgets into a cell grid; per-viewer diff to ANSI for that viewer's terminal profile. |
| Transport | Embedded SSH server: pty mode (any terminal) and framed mode (the Pi client). |
| Control | MQTT discovery + commands; small HTTP listener for probes, metrics, read-only state JSON. |

### 3.2 Language and framework

| | Python 3.13 + asyncio (recommended) | Go | Rust |
|---|---|---|---|
| TUI layer | Own cell grid + differ (about 400 lines). Textual/Rich were considered: Textual is built for one interactive app per terminal with input, focus and CSS; serving several non-interactive remote viewers of different sizes fights the framework. Rich has no per-cell diff output for remote streams | Bubble Tea + Wish (SSH apps) or tcell: mature, frame diffing built in (tcell), Wish serves one program per SSH session out of the box | ratatui (diffing buffer built in) + russh |
| Sources | Everything in the PoC is HTTP/WebSocket/JSON: `aiohttp` does all of it. Talos: call the `talosctl` binary (PoC), gRPC stubs later | client-go informers and the Talos client are native and first-class; best fit for Kubernetes/Talos | kube-rs good; Talos client must be generated |
| Plugin story | Plain Python classes found by entry points or a mounted directory: a private plugin is one file in a ConfigMap. Lowest barrier for home-lab contributors (same language as Home Assistant) | Compiled in; private or third-party plugins need a rebuild or an out-of-process plugin protocol | Compiled in; same |
| Image / memory | ~60-80 MB image, 60-120 MB RSS | ~20 MB image, 20-40 MB RSS | ~10 MB image, 10-20 MB RSS |
| Owner fit | All the owner's projects are Python (stdlib-leaning, pinned and hashed requirements, python-slim images, Helm chart + kustomize). Same tooling, review habits and CI can be reused | new toolchain | new toolchain |
| Pi client | Single-file stdlib Python (Pi OS ships python3) | static binary to cross-build and ship | same |

Recommendation: **Python**. The work is I/O-bound glue with a 240x67 grid; the plugin story and the owner's existing
practice outweigh Go's smaller footprint. Go (tcell + Wish) is the honest runner-up and the better choice if the
project's centre of gravity ever becomes Kubernetes/Talos depth or very many viewers. To keep that door open and
to allow plugins in any language, v1 adds an **external plugin** type: a process or HTTP endpoint that emits the
same JSON snapshots a Python plugin publishes (section 3.4).

Dependencies (PoC): `asyncssh`, `aiohttp`, `paho-mqtt` (2.x, the owner's precedent) or `aiomqtt`, `PyYAML`,
`jsonschema`. The `kubernetes` plugin talks to the API with `aiohttp` directly (list + watch with bookmarks is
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
  New crit problems still break through after `mute_max` if configured.
- **Flash policy** (defaults, configurable per severity): crit = section border flashes at 1 Hz AND the outer
  screen border flashes, until acknowledged; warn = section border steady amber, no flash; unknown = grey
  border, "STALE" tag. Flashing never exceeds 1 Hz (well below the 3 Hz photosensitivity limit).
  Optional `flash_decay`: after N minutes an unacknowledged crit stops flashing and stays solid red.
- **User rules** (config, evaluated after the plugin): match on source, key glob and labels; actions: `ignore`,
  `cap: warn`, `raise: crit`, `rename`, `for: 5m` (must persist before it counts). No expression language in v1.
- **Persistence**: acknowledges, mute, current page and screen state per display are written to a small JSON
  file (`/data/state.json`, atomic replace). With no volume the state resets on restart, which fails safe
  (problems flash again). The chart offers an optional 100 Mi PVC.
- ttywall is a display, not an alerting system: it sends no notifications. Home Assistant can, from the
  problem sensors (section 5).

### 3.4 Plugin interface

```python
class Plugin:                                   # src/ttywall/plugins/base.py
    name = "icinga"                             # type name used in the config
    config_schema = {...}                       # JSON Schema: validated at start, rendered into docs/plugins.md
    secrets = {"password": "API user password"} # names only; values come from files/env (section 3.9)
    default_interval = 30

    async def run(self, ctx):                   # long-running; poll loop or stream
        async for snapshot in self.collect(ctx):
            ctx.publish(snapshot)               # Snapshot(items=[...], facts={...}, partial=False)

    widgets = {"summary": IcingaSummary, "problems": IcingaProblems}   # named widgets for the layout
```

- `ctx.publish` replaces the plugin's item set (or merges when `partial=True`, for event streams). The store
  diffs by key; the plugin never thinks about rendering or flashing.
- `ctx.http` is a shared `aiohttp` session factory with per-source TLS settings (CA file or pinned fingerprint;
  `verify: false` exists but logs a warning at every start), time-outs and a concurrency cap.
- Errors: raising `AuthError` marks the source `auth_failed` (no fast retry: avoids lock-outs); any other
  exception = `failed`, retried with exponential back-off up to 5 min. Secrets never appear in exceptions or logs
  (the HTTP wrapper redacts headers and URLs with credentials).
- A **widget** is `render(view, canvas, caps)`: `view` is a read-only snapshot of that plugin's items/facts,
  `canvas` a clipped region of the cell grid with helpers (`text`, `table`, `kv`, `bar`, `spark`), `caps` the
  terminal profile (colours, glyph set). Widgets must render sensibly from 40x8 up; tables drop low-priority
  columns when narrow (each column has a priority).
- **Severity mapping lives in the plugin** (it knows what CRITICAL means for its source), with defaults the
  config can override per instance (`severity: {ap_offline: info}`).
- Discovery: built-ins in `ttywall.plugins`; third-party by Python entry point group `ttywall.plugins`;
  private ones from `plugin_dirs:` in the config (a directory of `.py` files, for a ConfigMap mount).
- **External plugin (v1)**: `type: exec` (a command that prints one JSON snapshot per line on stdout) or
  `type: http_snapshot` (an endpoint returning the snapshot JSON). Same schema as `Snapshot`; documented in
  `docs/plugins.md`. A generic `table` widget renders its items.
- Several instances of one plugin are allowed (`id` differs): two UniFi sites, two clusters.

### 3.5 Configuration

One YAML file (`/config/ttywall.yaml`), validated against a JSON Schema at start (bad config = clear error and
exit, never a half-running dashboard). Reload on SIGHUP or file change (ConfigMap update).

```yaml
server:
  ssh: {listen: "0.0.0.0:2222", host_key_file: /secrets/ssh/host_key}
  http: {listen: "0.0.0.0:8080"}
  timezone: Etc/UTC
  theme: dark16

displays:                       # one entry per viewer key; the key name is the display id
  desk-1:
    public_key: "ssh-ed25519 AAAA... desk-1"
    pages: [overview, kubernetes, network]
    rotate: 0                   # seconds; 0 = only on command
    quiet_hours: {from: "23:00", to: "07:00", action: screen_off}
  laptop:
    public_key: "ssh-ed25519 AAAA... me@laptop"

mqtt:
  host: mqtt.example.com
  port: 1883
  username_file: /secrets/mqtt/username
  password_file: /secrets/mqtt/password
  discovery_prefix: homeassistant
  instance: ttywall            # topic root and device id stem

problems: {ack_ttl: 24h, mute_default: 30m, flash: {crit: until_ack, warn: none}}

plugins:
  - {id: k8s, type: kubernetes}                          # in-cluster ServiceAccount
  - id: icinga
    type: icinga
    url: https://icinga.example.com:5665
    username: ttywall
    password_file: /secrets/icinga/password
    ca_file: /secrets/icinga/ca.crt
  - id: ha
    type: homeassistant
    url: wss://ha.example.com/api/websocket
    token_file: /secrets/homeassistant/token
    label: ttywall
    thresholds: {sensor.freezer_temperature: {crit_above: -12}}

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
```

### 3.6 Renderer details

- Cell = (codepoint, fg 0-15, bg 0-15, bold). Grid = flat arrays (`array('H')`, `bytearray`) for speed.
- Per viewer: last-sent grid, terminal profile, size, current page, flash phase. Different viewers may show
  different pages; rendering is cached per (page, size, profile, phase).
- Flash: a 1 Hz phase clock exists only while something flashes. Phase A draws alert borders in bright red
  double lines, phase B in dark red; only those cells differ, so the differ emits only them.
- Attach sequence (framed or pty): reset attributes, set palette (linux profile), hide cursor, disable wrap,
  clear, full paint. Detach: restore cursor and wrap (pty mode only).
- A full repaint is sent on attach, on resize, on page change, every 5 minutes, and when the client asks
  (`R` frame).
- Golden-frame tests: render a fixed state at fixed sizes and compare text + attributes against files in
  `tests/golden/`; a second test replays the emitted ANSI through a tiny terminal model and checks it equals
  the target grid (proves the differ).

### 3.7 Transport: embedded SSH, two modes

The server uses `asyncssh` as a library. There is no `sshd`, no user database, no shell in the container.

- **Authentication**: public key only. Each display has its own key pair; public keys are in the config under
  `displays:`; the key identifies the display. Password and keyboard-interactive auth are off. The server host
  key comes from a Secret (stable across restarts, so clients can pin it).
- **Refused always**: shell, exec, SFTP, agent/X11/port forwarding, any subsystem but `ttywall`.
- **pty mode** (`ssh -t -p 2222 laptop@host`): for humans and development. Plain ANSI; size and resizes from
  the pty request and window-change messages; `TERM` picks the profile; keys: `q` quits, digits switch page.
- **framed mode** (`ssh -T -s -p 2222 desk-1@host ttywall`): the SSH subsystem `ttywall`, used by the Pi
  client. A trivial binary framing in both directions: 1 byte type, 4 bytes big-endian length, payload.

| Frame | Direction | Payload |
|---|---|---|
| `J` hello | client -> server, first | JSON: protocol version, client version, cols, rows, term profile, capabilities (`blank`) |
| `D` data | server -> client | Bytes to write to the tty unchanged |
| `H` heartbeat | server -> client, every 2 s | Server time (the client shows no data without recent heartbeats) |
| `C` control | server -> client | JSON: `{"screen":"off"|"on"}`, `{"identify":true}`, `{"reconnect":true}` |
| `S` status | client -> server, every 30 s and on change | JSON: screen state, size, client uptime, Pi temperature, throttled flags, link state |
| `R` repaint | client -> server | Ask for a full repaint (after the client drew something itself) |

  The client treats "no frame for 10 s" exactly like a closed connection: this catches a hung server that
  still holds the TCP session. `ssh` itself runs with `ServerAliveInterval=5`, `ServerAliveCountMax=2`,
  `ConnectTimeout=5`, `BatchMode=yes`, `StrictHostKeyChecking=yes`.
- **Exposure**: a Kubernetes Service of type LoadBalancer on the LAN (port 22 or 2222 -> 2222). For a display
  outside the LAN later: a tailnet address through the Tailscale operator; nothing in the design changes.
- **Multiple viewers**: each SSH session is a viewer object; limits `max_viewers` (default 8) and one session
  per display id (a second login with the same key replaces the first).

Why embedded and not `sshd` + forced command: no login users, no PAM, no shell to escape from, no process per
viewer, one port, and the render loop can address every viewer directly.

### 3.8 Kubernetes packaging

- **Helm chart** `charts/ttywall` (+ `values.schema.json`, CI values) and plain manifests in `deploy/kubernetes`.
- Deployment: 1 replica, `strategy: Recreate` (two copies would fight over the MQTT client id and the display
  session). Requests `cpu: 20m`, `memory: 128Mi`; memory limit 256Mi; no CPU limit.
- Pod Security `restricted`: non-root uid, read-only root filesystem, all capabilities dropped, seccomp
  RuntimeDefault, `emptyDir` for `/tmp`, optional PVC for `/data`.
- ServiceAccount + ClusterRole `ttywall-reader` (get/list/watch on the resources of section 1.1; CRDs added
  only for enabled plugins through values). No Secret access. A CI test renders the chart and fails if any rule
  contains `secrets`, `*`, or a write verb.
- Services: `ttywall-ssh` (LoadBalancer; annotations/`loadBalancerIP` from values) and `ttywall-http` (ClusterIP).
- Optional templates: `ServiceMonitor`/`VMServiceScrape`, `HTTPRoute`/`Ingress` for the HTTP listener (off by
  default), the Talos `ServiceAccount` CR (`talos.dev/v1alpha1`, role `os:reader`), PVC.
- Talos plugin packaging: the `talosctl` binary comes from the official image as an image volume (pinned by
  digest) or an init-container copy on clusters without image volumes. Preferred isolation: a sidecar
  `talos-agent` that alone mounts the Talos credential and writes a JSON summary to a shared `emptyDir`; the
  main container reads the file. PoC may call `talosctl` from the main container to save time, v1 uses the sidecar.
- Probes: liveness `/livez` (event loop alive), readiness `/readyz` (config loaded, SSH listening).

### 3.9 Secrets

- The config never contains secret values, only `*_file:` paths (or `*_env:` names).
- Kubernetes: one Secret per source, created by hand (`kubectl create secret generic ...`, never plain
  `kubectl apply` of a manifest with data, which leaves the values in the last-applied annotation). The chart
  mounts each under `/secrets/<plugin-id>/` from `plugins.<id>.existingSecret`. Files are re-read when they
  change (token rotation without a restart).
- The chart can generate nothing secret itself except, optionally, the SSH host key through a pre-install Job;
  default is an existing Secret, because Helm `lookup`-based generation breaks under GitOps renderers that
  cannot look up live objects (the key would change at every render).
- `/api/state`, logs and metrics never include secret-bearing fields; a unit test walks the state JSON for
  configured secret values.

### 3.10 Observability

- `/metrics` (Prometheus text): `ttywall_source_up{source}`, `ttywall_source_last_success_timestamp_seconds`,
  `ttywall_source_request_seconds` (histogram), `ttywall_problems{severity,acked}`, `ttywall_viewers`,
  `ttywall_display_connected{display}`, `ttywall_display_screen_on{display}`, `ttywall_tx_bytes_total{display}`,
  `ttywall_render_seconds`, `ttywall_mqtt_connected`, `ttywall_build_info`.
- Example alert rules shipped in the chart (off by default): a source down for 10 min, the main display
  disconnected for 10 min during the day, MQTT disconnected for 10 min.
- Logs: one line per event, JSON optional; plugin name on every line; no payload dumps at info level.
- On screen: every box shows data age when late; the footer shows "sources 13/14 fresh"; the `self` plugin can
  be a box on a detail page (collector table: last success, duration, error).

---

## 4. The Pi side

All of this becomes `pi/README.md` and `pi/setup.sh` in the public repo. The Pi holds no data worth keeping:
if the SD card dies, re-flash and run `setup.sh` again (about 10 minutes).

### 4.1 Install

1. Raspberry Pi Imager -> Raspberry Pi OS Lite (64-bit). In the Imager's settings: hostname (for example
   `ttywall-pi`), an admin user, **SSH with public-key authentication only**, locale and time zone, no Wi-Fi
   (use Ethernet: a status display should not depend on Wi-Fi).
2. Boot, log in over SSH, `sudo apt update && sudo apt full-upgrade`, reboot.
3. `sudo apt install console-setup kbd` (normally present) and copy `pi/` from the repo; run `sudo ./setup.sh`
   (it does 4.2-4.8 and is safe to re-run).

### 4.2 Display over HDMI -> DVI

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

The server takes the size from the client's hello, so changing the font needs no server change. Other PSF
fonts (Spleen, Tamsyn) work the same way if their glyph coverage is checked with the M0 test pattern.

### 4.5 Autostart on tty1: mgetty, getty autologin, or a service

| Way | What it is | Verdict |
|---|---|---|
| mgetty | A getty for modems and serial lines (answers calls, fax, auto-detects PPP). It has no role on a virtual console | Not suitable. |
| `getty@tty1` autologin override (`raspi-config` -> Console Autologin, or a drop-in with `agetty --autologin user`) + start the client from the user's `~/.profile` | The usual way to "run something on the console at boot" | Works, but: there is a login shell on the desk display (Ctrl-C or a crash of the client drops to a prompt with a logged-in user if a keyboard is plugged in), restart logic lives in shell loops, and logs are scattered. |
| **Dedicated systemd service bound to tty1** | A unit with `TTYPath=/dev/tty1`, the getty on tty1 disabled | **Recommended.** No shell and no login session, systemd restarts it, one place for logs (`journalctl -u ttywall-display`), watchdog integration, clean ordering after the network. |

`/etc/systemd/system/ttywall-display.service`:

```ini
[Unit]
Description=ttywall display client on tty1
After=systemd-user-sessions.service network-online.target console-setup.service getty@tty1.service
Wants=network-online.target
Conflicts=getty@tty1.service

[Service]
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
ReadWritePaths=/run/ttywall

[Install]
WantedBy=multi-user.target
```

plus `systemctl disable --now getty@tty1`, `systemctl mask getty@tty1`, and in
`/etc/systemd/logind.conf.d/`: `NAutoVTs=0`, `ReserveVT=0` (no login prompts appear on other VTs when someone
plugs in a keyboard and presses Alt-F2). The client puts tty1 in raw mode and discards all input.

The client (`pi/ttywall-tty`, single file, Python standard library only):

1. Reads the size of tty1, draws "connecting...".
2. Spawns `ssh -T -s` to the server (options in 3.7), sends the hello frame, copies `D` frames to tty1.
3. Feeds the systemd watchdog (`sd_notify` over the `NOTIFY_SOCKET`, a few lines of socket code) while its
   own loop runs, whether or not the server is reachable.
4. On ssh exit or 10 s without a frame: kills ssh, draws the DISCONNECTED screen (section 7.4) with the time
   of the last frame, the last ssh error line, its own IP and link state, a ticking local clock; retries with
   back-off 1, 2, 5, 10 s (then every 10 s, for ever). After a configurable time disconnected (default 30 min)
   it can dim to a small moving one-line notice to avoid burn-in.
5. On reconnect: clears, the server's attach sequence repaints everything.
6. Executes `C` control frames (blank/unblank, identify = show the display id in huge letters for 5 s).

Why a Python file and not a pure shell loop around `ssh -t`: the heartbeat watchdog, the control frames and
the "since HH:MM" screen need a little state. The shell loop is fine for milestone M1/M2 experiments.

### 4.6 Screen power

The trigger path is: HA switch -> MQTT -> server -> `C` frame in the SSH stream -> the Pi client blanks.
No MQTT client and no extra listening port on the Pi. When the screen is off the server stops sending `D`
frames to that display (only heartbeats), and sends a full repaint just before `screen: on`.

How the client blanks, in order of preference (**VERIFY at M0** on the real Pi + monitor; keep the first that
makes the monitor enter standby and wake reliably):

1. Console blanking with DPMS: `setterm --term linux --powersave powerdown` once, then
   `setterm --term linux --blank force` / `--blank poke` against tty1 (ioctl `TIOCLINUX` blank/unblank; the
   client can issue the ioctl itself since tty1 is its controlling terminal).
2. Framebuffer blank: write `4` (power down) / `0` (on) to `/sys/class/graphics/fb0/blank`. Needs write access:
   a udev rule or `tmpfiles.d` entry giving group `video` write permission.
3. If neither makes this monitor sleep: draw an all-black screen (panel stays lit: poor), or put the monitor on
   a smart plug driven by Home Assistant (check that the monitor powers on by itself when mains returns).

`vcgencmd display_power` is listed in many guides; it only works with the legacy/firmware display stack, not
with KMS. HDMI-CEC does not exist over DVI.

### 4.7 Surviving power cuts, updates

| Topic | Recommendation |
|---|---|
| Writes | `Storage=volatile` in `journald.conf` (logs in RAM), no swap file, `/tmp` on tmpfs, `noatime`. The client writes nothing to disk. |
| Read-only root | `raspi-config` -> Performance -> Overlay File System (root on overlayfs + read-only boot partition) makes the card immune to power cuts. Cost: every change, including security updates, is lost at reboot unless the overlay is switched off first. |
| Updates | `unattended-upgrades` (security + Raspberry Pi archive), automatic reboot at a quiet hour. Conflicts with the overlay. |
| Which one | **PoC: no overlay, low-write settings + unattended-upgrades** (simple; a good card or a USB SSD survives years of this). **Later, if the Pi is ever found corrupted: overlay on**, plus a monthly maintenance script (overlay off -> reboot -> upgrade -> overlay on -> reboot) run by the owner's patch tooling. The Pi is disposable either way. |
| Watchdog | `dtparam=watchdog=on` in `config.txt`; `RuntimeWatchdogSec=15s`, `RebootWatchdogSec=2min` in `/etc/systemd/system.conf.d/`. A hung kernel reboots; a hung client is restarted by its unit's `WatchdogSec`. |
| Time | `systemd-timesyncd` (default). The DISCONNECTED screen needs a right clock; the Pi 4 has no RTC, so right after a power cut with no network the client shows "clock not synchronised" instead of a wrong time. |
| Power | Official 5.1 V 3 A supply. Under-voltage shows in `vcgencmd get_throttled`; the client reports it in status frames and the server shows it in the footer. |

### 4.8 Hardening (the Pi sits on a desk)

- SSH: keys only (`PasswordAuthentication no`, `KbdInteractiveAuthentication no`), admin user with sudo;
  no password login on the console either (there is no getty on tty1, none spawned on other VTs).
- The service user `ttywall` has no password, no sudo, shell `/usr/sbin/nologin`; it owns
  `/etc/ttywall/id_ed25519` (the display key, mode 0600, generated on the Pi by `setup.sh`, never copied off)
  and `/etc/ttywall/known_hosts` (the server's host key, pinned).
- That key can do exactly one thing: open the `ttywall` subsystem and receive the picture. If the Pi is lost,
  remove its `displays:` entry.
- Firewall (nftables): inbound only SSH from the management network; outbound only DNS, NTP, the server's SSH
  port, and the package mirrors.
- Disable what is not used: Wi-Fi, Bluetooth, `avahi-daemon`, `triggerhappy`, `ModemManager`.
  `kernel.sysrq=0`; `systemctl mask ctrl-alt-del.target`.
- USB: a plugged-in keyboard reaches no shell (input is discarded, no gettys). USB storage boot can be disabled
  in the bootloader EEPROM (`BOOT_ORDER`) if physical tampering is a concern; for a home desk this is optional.
- Network placement: a client-type VLAN is enough; the Pi needs to reach one TCP port on the cluster.

---

## 5. Control and Home Assistant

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
| Screen | `switch` | Desired screen power. The state reported is what the Pi client confirms in its status frame. |
| Page | `select` | Options = that display's pages. |
| Next page | `button` | For a single Zigbee button. |
| Rotate pages | `switch` | Auto-rotation on/off. |
| Identify | `button` | Shows the display id full-screen for 5 s. |
| Size | `sensor` (diagnostic) | "240x67". |
| Pi temperature | `sensor` (diagnostic) | From the client's status frames. |
| Under-voltage | `binary_sensor` (diagnostic), device class `problem` | From `get_throttled`. |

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

Quiet hours can be an automation too; the built-in `quiet_hours` exists so the screen still goes dark when
Home Assistant or the broker is down.

### 5.4 Web control page

> **Owner decision D12 (2026-12-16) supersedes the "not in the PoC / optional" reasoning below:** a web settings page is wanted, mainly to configure the alert/flashing behaviour; build it right after the PoC milestones.

Not in the PoC. Home Assistant already gives buttons on every phone, with authentication. The HTTP listener in
the PoC serves only `/livez`, `/readyz`, `/metrics` and a read-only `/api/state` (JSON, for debugging).

For v1, an optional single static page (no framework, served by the same listener, off by default): page select,
acknowledge, mute, screen, and a read-only `<pre>` snapshot of a display's current text for remote checking.
It has no login of its own: it must sit behind the cluster's ingress authentication, and its POST endpoints are
disabled unless `http.control: true`. This keeps D2: the dashboard is still drawn as terminal cells; the page
only mirrors text.

---

## 6. Relation to the private tool, and what already exists

### 6.1 Part of a private tool, or separate?

**Separate public project, with a private plugin for a private tool.** Reasons:

1. Publication: the private tool is full of the owner's network. A public project cannot grow out of it without
   constant scrubbing; a clean repository cannot leak what it never contained.
2. Different shape: a private tool is a database-backed web application with history, findings and a browser UI. This
   project is stateless, in-memory, has no database, and draws terminal cells. They share no layer.
3. Failure independence: the status display should keep working when the web tool is being upgraded or broken,
   and the reverse. Reading the primary sources directly (Kubernetes, Icinga, HA...) for the PoC keeps that.
4. Usefulness to others: nobody else runs a private tool; many people run Icinga/LibreNMS/UniFi/HA/Kubernetes.
5. No duplication where it matters: where a private tool already computes something expensive or private (security
   findings, per-device DNS, routing state), the private plugin shows its verdict through the private tool's read-only
   HTTP API instead of re-implementing it. That plugin lives in the owner's private repo and is mounted through
   `plugin_dirs` (a ConfigMap). The plugin interface in 3.4 is the only contract between the two.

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

So: the combination "rendered in the cluster for a dumb console + source plugins for this stack + problem flashing
with acknowledge + Home Assistant control" does not appear to exist. To avoid: becoming an alerting system (no
notifications, no escalation), a time-series store (no history beyond sparkline buffers in RAM), or an interactive
TUI (no navigation, no forms).

---

## 7. Layout proposal (240 x 67, Terminus 8x16)

Conventions:

- Row 0 = header (name, page, date and clock in the middle, global counters right). Row 66 = footer (display
  id and size, connection age, screen/flash/mute state, source freshness). Everything between is boxes.
- A box title carries the source name left and its state right (`ok`, `1 warn`, `STALE 3 min`).
- Border = state. Calm: thin single line, dim. Warn: single line, amber, steady. Crit and unacknowledged:
  double line, alternating bright red / dark red at 1 Hz. Acknowledged: single line, red, steady, title shows
  `ack`. Stale: dotted/grey with `STALE`. In the mock-ups below, double lines mark boxes with an open problem.
- When any crit is unacknowledged, the header and footer rows invert to red in the same rhythm (the "whole screen
  border" signal, visible from the corner of the eye) and the counters in the header stay readable.
- PROBLEMS is always top-left and lists unacknowledged first, then acknowledged, then the last few resolved.
- Text colours: values in default grey/white; only abnormal values are coloured. Colour is never the only
  signal (words like CRIT, STALE, ack are always present): works on a monochrome or colour-blind view.
- Sparklines are 15-30 cells from an in-memory ring buffer (no history store).
- All names and addresses below are invented.

### 7.1 Page 1: overview

```
 TTYWALL  page 1/3 OVERVIEW                                                                               Wed 2026-12-16   14:32:07                                                             CRIT 1   WARN 3   UNKNOWN 0   ACKED 1   OK 412
╔═ PROBLEMS (unacknowledged first) ══════════════════════════════════════════════════════════════════ 4 open, 1 acked ═╗┌─ WAN / UNIFI ─────────────────────────────────────── ok ─┐┌─ TAILSCALE ───────────────────────────────────────── ok ─┐
║ SEV   SINCE   SOURCE      OBJECT                           DETAIL                                                    ║│ WAN1  up   203.0.113.20   ISP Example Cable              ││ tailnet  example.ts.net     devices 23 (19 online)       │
║ CRIT  14:29   icinga      nas1 / disk-volume1              DISK CRITICAL - free space /volume1 4% (inode 71%)        ║│   down  41.2 Mb/s ▁▂▃▅▇▅▃▂▂▁▁▂▃▃▂  up 3.1 Mb/s           ││ subnet routers   ts-a  PRIMARY  VIP owner  BGP up        │
║ WARN  13:58   kubernetes  media/sonarr-7c9d-x2x1p          CrashLoopBackOff, 6 restarts in 30 min                    ║│   latency 9 ms   loss 0.0%   uptime 34d                  ││                  ts-b  standby             BGP up        │
║ WARN  12:10   longhorn    pvc-3f2a (grafana-data)          degraded: 2/3 replicas, rebuilding 41%                    ║│ gateway  gw1  ok  cpu 12% mem 61% temp 54C               ││ exit nodes  5/5 online                                   │
║ WARN  09:02   certs       wiki.example.com                 certificate expires in 13 days                            ║│ devices  12/12 online   2 sw  6 ap  1 gw  3 other        ││ relays      relay-a ACTIVE(2)   relay-b idle             │
║ ack   08:15   librenms    sw-garage                        port 7 down (acked 08:20, HA button)                      ║│ clients  87  (wifi 61  wired 26  guest 2)                ││ key expiry  laptop-2 in 6 days                           │
║                                                                                                                      ║│ BGP      2/2 peers established                           ││ updates     3 devices behind stable                      │
║                                                                                                                      ║│ IPS      0 alerts / 1h    VPN client up                  ││ k8s proxies 6/6 Ready                                    │
║                                                                                                                      ║│ modem    DS 32/32 locked  SNR 38.9 dB  US 4/4            ││                                                          │
║                                                                                                                      ║│          uncorrectables 0 / 15 min                       ││                                                          │
║                                                                                                                      ║│                                                          ││                                                          │
║ last resolved: 14:11 unifi  ap-attic offline 4 min   |   13:40 homeassistant  sensor.freezer_temp unavailable 2 min  ║│ data 4 s old                                             ││ data 38 s old                                            │
╚══════════════════════════════════════════════════════════════════════════════════════════════════════════════════════╝└──────────────────────────────────────────────────────────┘└──────────────────────────────────────────────────────────┘
╔═ KUBERNETES  v1.xx.y ═══════════════════════════════════════════════ 1 warn ═╗┌─ TALOS  v1.yy.z ──────────────────────────────────────────────────────── ok ─┐╔═ STORAGE / BACKUPS ══════════════════════════════════════════ 1 crit 1 warn ═╗
║ NODE     ROLE  READY  CPU   MEM   PODS  AGE                                  ║│ NODE     STAGE    SVC   ETCD      DISK /var  TEMP  UPTIME                    │║ LONGHORN  volumes 64  healthy 63  degraded 1  faulted 0                      ║
║ node1    cp    yes    21%   71%   38    34d                                  ║│ node1    running  ok    member    41%        52C   6d                        │║   node disks   node1 61%  node2 48%  node3 57%  node4 66%                    ║
║ node2    cp    yes    14%   55%   41    34d                                  ║│ node2    running  ok    LEADER    38%        49C   6d                        │║                node5 59%  node6 63%  node7 35%                               ║
║ node3    cp    yes    33%   78%   35    34d                                  ║│ node3    running  ok    member    44%        47C   6d                        │║   rebuilding   pvc-3f2a (grafana-data) 41%  eta 6 min                        ║
║ node4    wk    yes    27%   62%   44    34d                                  ║│ node4    running  ok    -         52%        58C   6d                        │║   last backup  02:00  64/64 ok      snapshots 09:00 ok                       ║
║ node5    wk    yes    19%   66%   47    34d                                  ║│ node5    running  ok    -         47%        57C   6d                        │║ NAS  nas1  volume1 96% !  volume2 61%  raid healthy                          ║
║ node6    wk    yes    22%   69%   40    34d                                  ║│ node6    running  ok    -         49%        59C   6d                        │║   disks 8/8 ok   temp 38C   last scrub 12d ago                               ║
║ node7    wk    yes     9%   41%   22    19d                                  ║│ node7    running  ok    -         33%        61C   6d                        │║ PBS  datastore main 58%   last night 19/19 ok                                ║
║ node8    wk    yes     4%   37%   11    22d                                  ║│ node8    running  ok    -         28%        44C   6d                        │║   verify ok   gc 2d ago   oldest unverified 0                                ║
║                                                                              ║│                                                                              │║ DB dumps  etcd 06:15 ok  ipam 06:30 ok  photos 06:45 ok                      ║
║ pods 278 running  1 CrashLoop  0 Pending  0 Evicted                          ║│ etcd 3/3 healthy  db 31 MB  raft idx in sync                                 │║ CNPG  3 clusters  primaries ok  replicas 5/5 streaming                       ║
║ deploy 96/97 ready   sts 21/21   ds 14/14                                    ║│ API VIP 192.0.2.10 held by node2                                             │║                                                                              ║
║ argo   58 synced  1 out-of-sync (wiki)    0 degraded                         ║│ config drift: none   schematic: all match                                    │║                                                                              ║
║ events 2 warnings / 15 min                                                   ║│ kernel warnings: 0 / 1h                                                      │║                                                                              ║
║ watch: live                                                                  ║│ watch: live                                                                  │║ data 22 s old                                                                ║
╚══════════════════════════════════════════════════════════════════════════════╝└──────────────────────────────────────────────────────────────────────────────┘╚══════════════════════════════════════════════════════════════════════════════╝
╔═ ICINGA ════════════════════════════════════════════════════════════ 1 crit ═╗┌─ LIBRENMS ────────────────────────────────────────────────────────────── ok ─┐┌─ PROXMOX ─────────────────────────────────────────────────────────────── ok ─┐
║ hosts     42 up    0 down   0 unreachable                                    ║│ devices  31 up   0 down   2 ignored                                          ││ HOST   STATE   CPU   MEM   LOAD  TEMP  GUESTS  UPTIME                        │
║ services  389 ok   1 crit   0 warn   0 unknown   2 acked                     ║│ ports    412 up  1 down (acked)   errors 0 / 5 min                           ││ pmx1   online  18%   81%   0.9   51C   5       21d                           │
║                                                                              ║│ alerts   0 active   1 acknowledged                                           ││ pmx2   online  11%   74%   0.5   48C   3       19d                           │
║ CRIT  nas1        disk-volume1     4% free         3 min                     ║│                                                                              ││ pmx3   online  23%   69%   2.1   46C   6       21d                           │
║ ack   printer     toner            8% black        2 d                       ║│ ack   sw-garage    port 7 down                 6 h                           ││ pmx4   online  29%   84%   1.4   57C   2       21d                           │
║ ack   weather-pi  apt              4 updates       5 d                       ║│                                                                              ││ pmx5   online  21%   79%   1.1   56C   3       21d                           │
║                                                                              ║│ TOP PORTS (5 min)          IN         OUT                                    ││ pmx6   online  17%   88%   1.2   58C   3       21d                           │
║                                                                              ║│  gw1 wan            41.2 Mb/s   3.1 Mb/s                                     ││                                                                              │
║                                                                              ║│  sw-core 25 (nas1)  18.0 Mb/s 112.4 Mb/s                                     ││ quorum 6/6   guests 22 running  4 stopped                                    │
║                                                                              ║│  sw-core 1  (gw1)   44.9 Mb/s  21.7 Mb/s                                     ││ storage local-lvm worst 71% (pmx3)                                           │
║ downtimes  1 active (pmx5 until 18:00)                                       ║│                                                                              ││ tasks  0 failed / 24 h    last backup job ok 01:30                           │
║ checks     412 active   latency 0.4 s   late 0                               ║│ poller  last run 2 min ago   31/31 polled in 48 s                            ││ updates  12 pkgs pending (pmx1..6)   reboot needed 6                         │
║ notifications on    flapping 0                                               ║│ syslog  0 err / 15 min                                                       ││                                                                              │
║                                                                              ║│                                                                              ││                                                                              │
║ event stream: live                                                           ║│ data 51 s old                                                                ││ data 12 s old                                                                │
╚══════════════════════════════════════════════════════════════════════════════╝└──────────────────────────────────────────────────────────────────────────────┘└──────────────────────────────────────────────────────────────────────────────┘
┌─ HOME ASSISTANT ──────────────────────────────────────────────────────── ok ─┐┌─ POWER / UPS ─────────────────────────────────────────────────────────── ok ─┐╔═ SERVICES ══════════════════════════════════════════════════════════ 1 warn ═╗
│ core 2026.12.2  ok    supervisor ok   updates 2                              ││ UPS         STATUS  LOAD  CHARGE  RUNTIME  INPUT                             │║ DNS    ns-a ok  ns-b ok   qps 41   blocked 11%                               ║
│ unavailable entities 3 (watched: 0)                                          ││ ups-rack    OL      38%   100%    41 min   121 V                             │║        resolve example.com 12 ms   internal 2 ms                             ║
│                                                                              ││ ups-desk    OL      22%   100%    58 min   121 V                             │║ CERTS  41 ok   1 expiring <14 d   0 expired                                  ║
│ office     21.4C  38%   presence yes   desk light on                         ││ ups-net     OL      17%   100%    1h32     120 V                             │║ ALERTS (vmalert)  0 crit  0 warn firing                                      ║
│ basement   18.9C  44%   rack 26.1C     door closed                           ││                                                                              │║ UPTIME monitors   37 up  0 down   avg 48 ms                                  ║
│ freezer   -18.2C        fridge 3.9C                                          ││ last on-battery  2026-12-02 03:14 (41 s)                                     │║ SSO    2/2 ready      outpost n/a                                            ║
│ outside    -7.3C  81%   wind 14 km/h   snow tonight                          ││ battery age      ups-rack 2.1 y   ups-desk 0.8 y                             │║ MQTT   broker ok      142 clients                                            ║
│                                                                              ││                                                                              │║ FLEET  9 hosts  0 offline  2 failing policies                                ║
│ doors/windows  all closed     alarm disarmed                                 ││ GPU   gpu1  util 0%  vram 1.2/16 GB  44C  18 W                               │║ MEDIA  plex 2 streams  transcode 1  queue 3                                  ║
│ leak sensors   5/5 dry       smoke 4/4 ok                                    ││       holders: none      queue 0                                             │║                                                                              ║
│ batteries low  1 (hall motion 12%)                                           ││                                                                              │║ VERSIONS  3 updates available  0 security                                    ║
│ power now 1.42 kW   today 21.6 kWh                                           ││ cluster power (est.)  212 W                                                  │║                                                                              ║
│                                                                              ││                                                                              │║                                                                              ║
│                                                                              ││                                                                              │║                                                                              ║
│ websocket: live                                                              ││ data 9 s old                                                                 │║ data 30 s old                                                                ║
└──────────────────────────────────────────────────────────────────────────────┘└──────────────────────────────────────────────────────────────────────────────┘╚══════════════════════════════════════════════════════════════════════════════╝
 display desk-1 (240x67)   connected 6d 02:11   latency 3 ms   screen ON   flash ON   mute off                                                                      sources 14/14 fresh   server 0.1.0   next page: HA button / auto-rotate off
```

### 7.2 Page 2: Kubernetes detail (top 34 rows shown)

```
 TTYWALL  page 2/3 KUBERNETES                                                                             Wed 2026-12-16   14:32:07                                                             CRIT 1   WARN 3   UNKNOWN 0   ACKED 1   OK 412
╔═ PODS NOT HEALTHY ═══════════════════════════════════════════════════════════════════════════════════════════════ 1 ═╗┌─ ARGO CD APPLICATIONS (58) ────────────────────────────────────────────────────────────────────────── 1 out-of-sync ─┐
║ NAMESPACE     POD                                STATUS             RESTARTS  NODE    AGE    LAST MESSAGE            ║│ OUT OF SYNC / DEGRADED                                                                                               │
║ media         sonarr-7c9d-x2x1p                  CrashLoopBackOff   6         node5   34 m   back-off 5m0s restartin ║│  wiki               OutOfSync  Healthy    2 resources differ    since 13:50                                          │
║                                                                                                                      ║│                                                                                                                      │
║                                                                                                                      ║│ LAST SYNCS                                                                                                           │
║ RECENT WARNING EVENTS                                                                                                ║│  13:12  monitoring        Synced  Healthy   rev 3602f9d                                                              │
║ 14:28  media/sonarr-7c9d-x2x1p        BackOff           Back-off restarting failed container sonarr                  ║│  11:47  grafana           Synced  Healthy   rev 1278ceb                                                              │
║ 14:02  longhorn-system/pvc-3f2a       DegradedVolume    volume pvc-3f2a degraded, rebuilding on node4                ║│  09:30  root              Synced  Healthy   rev 1278ceb                                                              │
║                                                                                                                      ║│                                                                                                                      │
║ ROLLOUTS IN PROGRESS                                                                                                 ║│ all others: 57 Synced + Healthy                                                                                      │
║ (none)                                                                                                               ║│                                                                                                                      │
║                                                                                                                      ║│ app   ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ##                         │
║ PDB at limit: 0    Pending PVC: 0    Jobs failed 24 h: 0    CronJobs late: 0                                         ║│ grid  ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## ## !!                         │
║                                                                                                                      ║│       (one cell per app, coloured by health; !! = out of sync)                                                       │
║                                                                                                                      ║│                                                                                                                      │
╚══════════════════════════════════════════════════════════════════════════════════════════════════════════════════════╝└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
┌─ NODES ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────── 9/9 Ready ─┐
│ NODE    ROLE  READY  VERSION   KERNEL     CPU req/use   MEM req/use   PODS    PRESSURE      CORDON  LONGHORN  CPU 1h                    MEM 1h                                                                                               │
│ node1   cp    yes    v1.xx.y   6.18.9     61% / 21%     79% / 71%     38/110  none          no      ok        ▂▂▃▂▂▂▃▅▃▂▂▂▂▃▂▂▂▂▃▂      ▆▆▆▆▆▇▇▇▆▆▆▆▆▆▆▇▆▆▆▆                                                                                 │
│ node2   cp    yes    v1.xx.y   6.18.9     44% / 14%     52% / 55%     41/110  none          no      ok        ▁▂▂▂▁▁▂▂▂▂▁▁▂▂▂▁▁▂▂▁      ▄▄▄▄▅▅▅▅▅▄▄▄▅▅▅▅▅▄▄▄                                                                                 │
│ node3   cp    yes    v1.xx.y   6.18.9     58% / 33%     63% / 78%     35/110  none          no      ok        ▃▃▃▃▄▃▃▃▃▃▃▅▃▃▃▃▃▃▄▃      ▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇▇                                                                                 │
│ node4   wk    yes    v1.xx.y   6.18.9     55% / 27%     52% / 62%     44/110  none          no      rebuild   ▂▃▃▂▂▃▃▂▃▃▂▂▃▅▆▅▃▃▂▂      ▅▅▅▅▅▅▅▆▆▆▅▅▅▅▅▅▆▆▅▅                                                                                 │
│ node5   wk    yes    v1.xx.y   6.18.9     49% / 19%     66% / 66%     47/110  none          no      ok        ▂▂▂▂▂▂▂▂▃▂▂▂▂▂▂▂▂▃▂▂      ▆▆▆▆▆▆▆▆▆▆▆▆▆▆▆▆▆▆▆▆                                                                                 │
│ node6   wk    yes    v1.xx.y   6.18.9     51% / 22%     78% / 69%     40/110  none          no      ok        ▂▂▃▂▂▂▂▂▂▃▂▂▂▂▂▃▂▂▂▂      ▆▆▆▆▆▆▆▇▆▆▆▆▆▆▆▆▆▇▆▆                                                                                 │
│ node7   wk    yes    v1.xx.y   6.18.9     31% /  9%     40% / 41%     22/110  none          no      ok        ▁▁▁▁▁▁▂▁▁▁▁▁▁▁▂▁▁▁▁▁      ▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄                                                                                 │
│ node8   wk    yes    v1.xx.y   6.18.9     22% /  4%     41% / 37%     11/110  none          no      -         ▁▁▁▁▁▁▁▁▅▇▇▅▁▁▁▁▁▁▁▁      ▃▃▃▃▃▃▃▃▅▅▅▅▃▃▃▃▃▃▃▃                                                                                 │
│                                                                                                                                                                                                                                              │
│ control plane: apiserver 3/3   scheduler 3/3   controller-manager 3/3   etcd 3/3 (leader node2, db 31 MB)   API latency p99 41 ms   VIP 192.0.2.10 -> node2                                                                                  │
│                                                                                                                                                                                                                                              │
│                                                                                                                                                                                                                                              │
│                                                                                                                                                                                                                                              │
└──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
 display desk-1 (240x67)   connected 6d 02:11   (rows 34-66 not shown: workloads by namespace, PVC usage)
```

### 7.3 Page 3: network (described)

Left third: WAN (per uplink: state, address, rates with 30-cell sparklines, latency/loss, modem signal table per
channel group). Middle: UniFi devices table (name, model, state, uptime, clients, CPU/memory, firmware), top
talkers. Right: Tailscale infrastructure devices table (name, online, last seen, routes, key expiry, version),
subnet-router and relay state, DNS resolvers (answer time per resolver), BGP sessions. Bottom strip: LibreNMS
top ports.

Further page ideas for v1: POWER/ENVIRONMENT (UPS detail, temperatures, fans), BACKUPS (one row per job: newest
good run, size, next run), HOME (Home Assistant entities by area), and a QUIET page (clock, weather, problem
count: for evenings).

### 7.4 The screen the Pi draws by itself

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
║                                                                                                     server    ttywall.example.com:2222                                                                                                      ║
║                                                                             last error    ssh: connect to host ttywall.example.com port 2222: No route to host                                                                              ║
║                                                                                                          retry    #38, next in 10 s                                                                                                          ║
║                                                                                                                                                                                                                                              ║
║                                                                                  this display    desk-1    192.0.2.50 (eth0 up, gateway reachable, DNS ok)                                                                                   ║
║                                                                                                    local time    Wed 2026-12-16  14:39:53                                                                                                    ║
║                                                                                                                                                                                                                                              ║
║                                                                      The picture above this line is drawn by the Pi itself. Nothing shown here comes from the cluster.                                                                       ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
║                                                                                                                                                                                                                                              ║
╚══════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════╝
```

(Shown at reduced height. The frame is static, not flashing: a lost connection is a fact, not an alarm; the
server-side `Connected` binary sensor in Home Assistant is what should alert.)

---

## 8. Security summary

| Asset | Exposure | Control |
|---|---|---|
| Source credentials | Only in the pod, as mounted Secret files | Read-only accounts per source (section 1); one Secret per source; nothing on the Pi; redaction in logs; the Talos credential in a sidecar. |
| Kubernetes API | ServiceAccount of the pod | get/list/watch on named resources, no Secrets, no writes; chart test enforces it. |
| The picture itself | Hostnames, addresses, problem texts are visible on a monitor and to anyone holding a display key | Accept for a desk at home; pages can be limited per display; no secrets are ever rendered (plugins expose no credential fields). |
| SSH endpoint | One TCP port on the LAN | Embedded server, public-key only, no shell/exec/forwarding, per-display keys, viewer limit, connection rate limit, pinned host key on clients. Not exposed to the internet. |
| MQTT | Broker user | ACL to `homeassistant/#` + `<instance>/#`. Commands can only switch the screen, change page, acknowledge, mute: nothing reaches a source. |
| The Pi | Physical access at the desk | No login on the console, no credentials of value, firewall, updates (section 4.8). |
| Supply chain | Public image | Pinned, hashed Python requirements; base image by digest; non-root; release images signed (cosign) in v1. |

---

## 9. PoC plan, then the road to v1

Milestones M0-M5 with their acceptance tests are in section 0.7. Where each part runs:

| M | Runs on the Pi | Runs in the cluster | Runs on a dev machine | Needs from the owner |
|---|---|---|---|---|
| M0 | OS, console, test pattern, blank test | - | - | The Pi, monitor, adapter; answers to Q1-Q4 |
| M1 | - | - | `python -m ttywall`, tests, viewing over `ssh` in a terminal | Repository created (name: Q16) |
| M2 | `ttywall-tty` + unit | - (server still on the dev machine or a test pod) | server | Network path Pi -> server |
| M3 | same | container, chart, `kubernetes` plugin | CI builds the image | Namespace, a LoadBalancer address, DNS name |
| M4 | same | + MQTT | - | Broker user; Home Assistant check |
| M5 | same | + six plugins | fakes and tests | Read-only credentials per source; one induced problem per source |

Suggested order inside M5 (easiest and most telling first): `homeassistant` (WebSocket push), `icinga` (event
stream), `unifi`, `librenms`, `tailscale`, `talos` (needs the cluster-side access change).

PoC exit criteria: two weeks on the desk without a manual restart; no false flash that was not traceable to a
real state; the owner used acknowledge and the presence automation daily; Pi load average under 0.1.

Road to v1:

1. Plugins: `alerts`, `promql`, `http_json`, `argocd`, `longhorn`, `certs`, `proxmox`, `pbs`, `nut`, `kuma`, `dns`;
   the Home Assistant display widgets (1.4); then the common home-lab services in the order of 1.3.
2. External plugin protocol (`exec`, `http_snapshot`) and `plugin_dirs`; `docs/plugins.md` with a template plugin
   and the fake-server test pattern.
3. Layout: reflow tested at 160x45 and 320x90; per-display pages; page rotation; QUIET page; themes.
4. Talos sidecar isolation; Talos COSI watch instead of polling.
5. Optional web control page (5.4); state persistence on a PVC.
6. Release engineering: multi-arch image (amd64, arm64), signed, Helm chart in an OCI registry, changelog,
   `values.schema.json`, example Grafana panel and alert rules, CI with unit + golden tests + chart lint.
7. Pi: `setup.sh` hardened and re-runnable, optional overlay mode, a tiny `.deb` or `curl | sh`-free install
   path (download + checksum), custom PSF font with sparkline glyphs if M0 showed they are missing.
8. Second terminal profile for kmscon (truecolor, more glyphs) only if someone wants it.

---

## 10. Risks

| Risk | Likelihood | Mitigation |
|---|---|---|
| The monitor does not enter standby on console blank through the DVI adapter | medium | M0 tests three methods; fallback smart plug. |
| EDID not read through the adapter; wrong mode | low-medium | Forced `video=` mode; EDID file as last resort. |
| Console font lacks wanted glyphs (sparkline eighths) | medium | ASCII/shade fallbacks in the glyph profile; custom PSF in v1. |
| Flashing is annoying and gets switched off for good | medium | Crit only, acknowledge on a physical button, mute, decay option, quiet hours. The defaults matter more than features. |
| Problem noise: sources disagree or flap, the PROBLEMS box is never empty | high at first | `for:` durations, user rules, upstream acknowledge honoured, "info" as the default for doubtful conditions; tune during the two-week PoC. |
| UniFi undocumented API paths change with a controller upgrade; view-only key too limited | medium | Prefer the documented Integration API where it has the data; fakes per controller version; the box degrades to STALE, not a crash. |
| Extra polling load on the gateway API (already polled by other tools) | medium | Concurrency cap 2, modest intervals, long failure threshold. |
| Home Assistant token can read everything | certain | Dedicated user; token only in the pod; documented. |
| Python render cost grows with viewers/pages | low | Cache per (page, size, profile, phase); event-driven ticks. |
| SD card corruption on power cuts | low-medium | Low-write settings; disposable Pi; overlay mode later. |
| Burn-in / image retention on an always-on LCD with static boxes | low | Screen off by presence and at night; optional 1-cell jitter of the layout every hour in v1. |
| A cluster outage takes the display down exactly when it is wanted | certain by design (D3) | The Pi's own DISCONNECTED screen says so with a time; Home Assistant (outside the cluster) still alerts. A future "last-resort" mode could let the Pi client ping 3-5 addresses itself: out of scope now. |
| Scope creep into an alerting system or an interactive TUI | medium | Stated non-goals (6.2). |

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

Package/import name, container image, chart name, MQTT instance default and the Pi client (`<name>-tty`) follow
the chosen name; this document uses `ttywall` throughout.
