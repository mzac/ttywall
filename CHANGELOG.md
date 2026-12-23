# Changelog

All notable changes to ttywall are documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).
Versions are the image tags (`ghcr.io/mzac/ttywall:X.Y.Z`); the Home Assistant app's `version` follows them.
Changes not yet released are also in [`changelog.d/`](changelog.d/): one file per pull request, collected here at release time
(`scripts/changelog.py preview` shows them together).

## [Unreleased]

## [1.1.0] - 2026-12-23

More than 80 new source types, full-screen pages for many of them, and a web interface with a clearer menu.

**Highlights**

- **Sources:** 109 types (25 in 1.0.0), among them storage and backup systems, tickets and on-call, home energy, media
  servers, network and security tools, and a syslog receiver that keeps lines in memory only.
- **Full-screen graphics pages:** weather, energy, departures, Starlink, satellites, radio propagation, an astronomy page
  for tonight and one for an observatory, next to the radar, cameras and studio clock ([gallery](docs/gallery.md)).
- **Web interface:** a new menu, an Overview page, a Control dialog per display, a page editor with a pixel preview,
  renaming that updates every reference, and pictures in "Add a source".
- **Displays:** screensavers, seven of them drawn in pixels by the display itself, a red night look, keyboard games.
- **AI assistants:** an optional MCP endpoint, off by default ([docs](docs/mcp.md)).
- **Releases** sign the image and the installer, and publish the Helm chart.

Tested mostly against simulated services: many sources and pages have not run against the real product or on real
hardware yet. Reports are welcome.

**When you upgrade from 1.0.0**

- Make a backup first (Settings > Backup).
- Update the display client on each display after the server; an older client keeps working without the new features.
- SSH viewer keys are view only until an administrator sets a keyboard mode (Settings > SSH viewer keys).
- A radar page without `look` now shows the `atc` look. Set `look: phosphor` to keep the green scope with the sweep, and
  `scope: round` to keep the wide flight list.
- Late Kubernetes backup CronJobs (`backup_cronjobs`) are now problems, and `domains` warns on more registry statuses, so
  new alerts can appear.
- A backup download or restore by a user signed in through a proxy header now needs a local administrator.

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
- Header clock options (`clock`, `date`, `seconds`, `spinner`) can be set per dashboard and per display with a `header:` mapping; the display's value wins over the dashboard's, which wins over Settings > General.
- The header clock overrides have a web form: a "Header clock" group in the dashboard editor and in Display settings > Screen (each field can inherit), and `header` in `PUT /api/v1/displays/{id}/assignment` (an empty object removes it).
- Built-in theme `console` (near-black with green, orange, pink-red, cyan and purple; the default theme is unchanged) and header clock options in Settings > General: position (left, centre, right, off), date, seconds and an activity spinner (`| / - \`, ASCII so the stock console font shows it).
- Dashboards can show a KPI strip under the header: `kpi:` cells (up to eight) read from any source's facts or items, coloured by their thresholds (YAML or import for now; the dashboard editor keeps them when saving).
- MQTT buttons Next dashboard and Previous dashboard per display, and a complete Zigbee button example (single = next page, double = next dashboard, long = acknowledge all) in `docs/home-assistant.md` and `examples/ha-automations.yaml`.
- Displays report more of their own health (hottest thermal zone, load 5/15, memory, swap, disk size, Wi-Fi signal, CPU clock, interface, model, OS, kernel, client version): Health section in the display settings dialog, `displays` widgets `health` and `summary`, MQTT diagnostic sensors, `ttywall_display_*` metrics (percentages, byte sizes, disk ratio), optional `health_source = node_exporter` on the client. Old clients keep working.
- New source `docker`: containers (restarting, unhealthy, stopped although a restart policy says otherwise, flapping) and host info of a Docker Engine, read-only through a GET-only socket proxy or a TLS endpoint with a client certificate.
- New source `truenas`: TrueNAS alerts by level (dismissed ones acknowledged), pool state and usage, scrub and disk errors, failed replication and snapshot tasks. Read-only (`GET` on a fixed list of `/api/v2.0` paths, API key), never dismisses an alert; widgets `summary`, `pools`, `alerts`, `problems`.
- New source `scrutiny`: disk health (SMART) from a Scrutiny web app, read-only (`GET /api/summary`). A failed disk is critical, a Scrutiny warning and a temperature over the limit are warnings; widget `disks`.
- New source `opnsense`: OPNsense gateways (status, latency, loss), firmware updates and optionally interfaces and services over the read-only API (GET of an allow-list of endpoints, key and secret as secrets), with gateways and status widgets.
- New source `frigate`: camera and detector health from a Frigate NVR, read-only (`GET /api/stats`, `/api/config`, `/api/version`; no images, events or snapshots). A camera at 0 fps for two minutes is critical, a slow detector and a nearly full storage path are warnings; widgets `cameras` and `detectors`.
- Proxmox: a stopped guest set to start at boot is a warning, failed tasks of the last 24 hours are a warning per node, and an optional info when a newer kernel is installed (config read per stopped guest, cached; GET only).
- New source `proxmox`: nodes, VMs and containers (running against what HA or your list expects), storage usage, HA state, replication failures, vzdump backups (offered to the `backups` widget) and cluster quorum of a Proxmox VE cluster, with a read-only API token and a GET-only allow-list. Widgets `summary`, `nodes`, `guests`, `storage`, `problems`.
- New source `pbs`: Proxmox Backup Server datastore usage (an unavailable datastore is a problem too), failed verify, garbage collection, prune, sync and backup jobs, and every backup group (namespaces included) as a backup job, so late backups become problems by `problems.backups` and show in the core `backups` box. Read-only with an Audit API token; widgets `summary`, `datastores`, `problems`.
- Source `argocd`: Argo CD applications (health, sync status, failed syncs) from the Kubernetes API, read-only, with an opt-in RBAC role for kustomize and `rbac.extraResources` for Helm.
- New source `longhorn`: Longhorn volumes (faulted, degraded with rebuild progress), nodes and disks (not ready, unschedulable, filling up) and backups (newest per volume for the core backups box, failed ones) from the Kubernetes API, read-only; widgets `summary`, `volumes`, `nodes`, `problems`. RBAC is opt-in (`rbac-longhorn.yaml`, or `rbac.extraResources` in the chart).
- Plugin certs reads cert-manager Certificates (Ready condition, notAfter, renewalTime) from the Kubernetes API with list requests only; option `certmanager`, opt-in read-only ClusterRole for certificates.cert-manager.io in the chart (`rbac.extraResources`) and kustomize (`rbac-certmanager.yaml`).
- New source `certs`: certificate expiry of TLS services (host:port, optionally SMTP/IMAP STARTTLS) with chain and name problems, plus a list of known expiries, warn and critical by days left, and a `certs.list` widget. Read-only.
- Source `cnpg`: CloudNativePG PostgreSQL clusters (phase, ready instances, primary, WAL archiving) from the Kubernetes API, read-only, with an opt-in RBAC role for kustomize and `rbac.extraResources` for Helm.
- New source `technitium`: Technitium DNS Server blocking state, queries, blocked share, clients and zone health (expired zones, failed zone transfers or notifies) over the read-only HTTP API, with the same `summary`, `redundancy` and `problems` widgets as `adguard` and `pihole`.
- Source `portainer`: environments up/down and unhealthy, exited and restarting containers through the Portainer API with a read-only access token; same problems as the `docker` source (restart policy from an inspect of stopped containers).
- New source `unraid`: array state, disks (status, temperature, errors), parity check and cache usage from the Unraid GraphQL API, read-only (one fixed query, never a mutation; widgets `summary`, `disks`).
- Source `traefik`: routers, services and middlewares with errors, and services with servers down, from the read-only Traefik API.
- Source `nextcloud`: free storage, active users, updates and load from the serverinfo app (read-only, serverinfo token or app password).
- New sources `jellyfin` (also Emby) and `plex`: who is streaming (client, user, title, paused, transcoding), server version and an optional warning at N simultaneous transcodes. Read-only; user names and titles can be hidden. Widget `sessions`.
- Plugin `fleet`: Fleet (device management) hosts offline for too long and failing global policies, read-only.
- New source `synology`: Synology DSM volumes and storage pools, disks (status, SMART, temperature), system temperature, CPU, memory, Hyper Backup task results and pending updates over the read-only DSM Web API, with health, volumes and disks widgets.
- Source self: optional broker state (`sys_topics`): clients, uptime, messages per second and version from the MQTT broker's `$SYS` topics, read-only; an unreachable broker is a warning.
- New core widget `backups`: the newest good backup of every backup job across sources, with age limits (warn after 26 h, crit after 50 h by default, per job overridable); the `kubernetes` source offers CronJobs listed in its new `backup_cronjobs` option.
- Source `calendar`: `kind: caldav` (read-only `REPORT` calendar-query, user name and app password as secrets) and `kind: homeassistant` (`calendar.*` entities through the API, or the Supervisor proxy in the Home Assistant app) next to ICS feeds. The Google Calendar API is left out on purpose (the secret ICS address covers it).
- New source `calendar`: upcoming events of an ICS calendar feed (Google, Outlook, Nextcloud...) with recurrence, all-day events and time zones; widgets `agenda`, `next`, `today`; per-calendar "Busy" only privacy option; the feed address is a secret. Adds the dependencies `icalendar` and `recurring-ical-events`.
- `protect`: options `locks` and `chimes` (read-only lists), the doorbell message as a fact, and `motion_info_minutes` (a camera with recent motion shows as info).
- Plugin `protect`: option `events` reads the console's event WebSocket (read only, nothing is sent) and keeps a list of recent doorbell rings and detections (person, vehicle, package, motion, sensors) as info items, with a new `events` widget.
- `protect`: sensors (battery, leak, door/window, temperature, humidity), lights and NVR facts from the read-only Integration API, with `nvr` and `sensors` widgets; recording state, firmware, last motion and NVR load/storage are read when a console reports them (not in the published API).
- Source `cloudflare`: optional SSL/TLS mode and DNS record count per zone, and a `traffic` widget with the requests, bandwidth and threats of the last 24 hours (totals and hourly sparklines) from the GraphQL Analytics API. A paused zone is now a warning by default (it was info).
- New source `cloudflare`: zone status and plan, Cloudflare Tunnel health, optional edge certificate expiry and optional DNS record checks through the read-only Cloudflare API v4 (API token as a secret, GET only). Traffic analytics, SSL mode and the DNS record count are not included yet.
- New source `hdhomerun`: an HDHomeRun network tuner on the LAN, read-only (`discover.json`, `status.json`, `lineup_status.json`): tuners in use with channel and signal strength/quality, firmware (info when an upgrade is available), lineup scan state, and a warning for poor signal on an active tuner. Widgets `summary`, `tuners`, `problems`. It never starts a channel scan.
- New source `npm` (Nginx Proxy Manager): proxy hosts online/offline/disabled and certificate expiry (warn under 14 days, critical under 3), read-only; widgets `summary`, `hosts`, `certs`, `problems`.
- The release workflow attaches `ttywall-client-install.sh`, `ttywall-tty` and `SHA256SUMS` to the GitHub release on a version tag, after checking they equal what the published image serves at `/client/install.sh`.
- Release images are signed keyless with cosign, and the installer and SHA256SUMS come with .sigstore.json bundles; verify commands in docs/docker.md. CI installs hashed requirements (requirements.lock).
- Sign-in with OpenID Connect (Settings > General): authorisation code flow with PKCE, ID token checked against the provider's keys, users linked by issuer and subject, group to role mapping, off by default, local sign-in stays as break-glass.
- Sign-in from a trusted reverse proxy's headers (Settings > General): user and groups headers, group to role mapping, believed only from `TTYWALL_TRUSTED_PROXIES`, off by default.
- External plugins: source `http_snapshot` (an endpoint of your own answering snapshot JSON) and source `exec` (a command printing one snapshot per line; off unless `TTYWALL_ALLOW_EXEC=1` is set in the server's environment, no shell, killed on timeout or stop), the snapshot format as `docs/snapshot.schema.json` (generated from the dataclasses, kept current by a test) with size, count and text validation, and a generic `table` widget for their items.
- New source `self`: ttywall's own health, with a collector table (state, last success, duration, interval, redacted last error per source), viewer count and MQTT connection, and the widgets `collectors`, `summary` and `problems`.
- The page editor shows a form for the options of every widget that declares an `options_schema` (the same generator as the source forms), with an "Edit as JSON" switch as the fallback; `GET /api/v1/widgets` returns each widget's `options_schema`, the `problems` (`group`, `columns`) and `messages` (`limit`) boxes now declare and check theirs, and so do every source's `problems` widget (`max`) and the `unifi`/`tailscale` `devices`, `talos` `nodes`, `librenms` `alerts` and `icinga` `alerts` (`max`, `soft`) widgets.
- Planned TLS certificate change: stage the next certificate (`POST /api/v1/tls/next`), the server announces its pin to the connected displays (and to those that connect meanwhile), then `POST /api/v1/tls/activate` switches without pairing again. About shows the staged certificate and which displays were told; the client drops the old pin after the first connection to the new certificate.
- Source `talos`: optional sidecar (`ttywall talos-sidecar`, chart `talos.sidecar`) that holds the Talos credential and writes a JSON summary the server reads (`summary_path`), so the ttywall container needs neither talosctl nor the credential.
- Installer: `--firewall` (nftables table of its own: inbound SSH only, optionally `--ssh-from`; outbound DNS, NTP, DHCP, the server port, 80/443), sleep, suspend and hibernate targets masked (`--keep-sleep`) and the laptop lid ignored (`--keep-lid-switch`); all recorded in the manifest and removed by `--uninstall`.
- Installer: Wi-Fi, Bluetooth, avahi, triggerhappy and ModemManager are masked when present (opt-out `--keep-wifi`, `--keep-bluetooth`, `--keep-avahi`, `--keep-triggerhappy`, `--keep-modemmanager`); Wi-Fi only on a wired display (kept while a wireless interface is up or no wired link is), avahi kept for a `.local` server; listed in `--status`, undone by `--uninstall`.
- CI: the job runs the generated display-client installer in Debian 12 and 13 and Ubuntu 22.04 and 24.04 containers (`scripts/installer-os-check.sh`): packages, `--dry-run`, install, upgrade and uninstall against a copy of the file tree (#76).
- Display client: the DISCONNECTED screen shows `clock not synchronised` instead of a wrong time, and a `network` line with gateway and DNS checks (every 5 s at most, in a thread) (#77).
- `GET /api/v1/openapi.json` (OpenAPI 3.0, behind sign-in) and generated `docs/api.md` (`scripts/gen-api-docs.py`; a test fails when it is stale) (#79).
- Example dashboards as importable YAML in `examples/dashboards/`: overview, Kubernetes, network, power (UPS and host
  load), backups, home and a quiet evening page, plus a file of placeholder sources (imported disabled).
  Described in `docs/examples.md`.
- Source `servarr`: health checks of Sonarr, Radarr, Lidarr, Readarr and Prowlarr (read-only).
- Displays: `jitter: true` moves the text picture one cell every hour against burn-in on an always-on LCD (off by default).
- Discovery: the server can announce itself over mDNS (`server.mdns`, off by default), and `ttywall-client-install.sh --discover` / `--server auto` and `ttywall-tty --discover` find it; docs/discovery.md.
- Display: a `kmscon` terminal profile (`term = kmscon` in `client.conf` or `--term kmscon`): Unicode glyphs, the colours from kmscon's own configuration.
- Webhooks: a `librenms` preset, with docs and `examples/librenms-webhook.yaml`, for LibreNMS's API alert transport, so alerts are pushed instead of polled.
- Display installer: optional read-only root (`--readonly-root`, Raspberry Pi OS via `raspi-config` or the `overlayroot` package) against power cuts, and `--overlay on|off|status` for maintenance; install, upgrade, pair and uninstall refuse while the overlay is active.
- More screensavers: `fireworks`, `snow` (piles up, then melts) and `boids` (a flock), all light, thinned by a low byte budget; the `clock` saver now shows the date under the time.
- Optional screensavers for displays (off by default): digital rain and a starfield, drawn by the server as ordinary text
  frames at a low frame rate and byte cap. They start after a quiet time, on a schedule, or by MQTT, API or the web
  interface, and a problem, a message or a key ends them at once; the time stays on a status line. See
  `docs/screensavers.md`.
- More screensavers: `wireframe` (rotating wireframe solids, finer on half-block profiles), `flyby` (winged home-lab
  hardware in three parallax layers), `bounce`, `life` and `pipes`, all within the same frame rate and byte caps.
- More screensavers: `fire` and `plasma` (marked heavy: not picked by `random` unless `allow_heavy`, which now has a checkbox), `maze`, `aquarium` and a drifting big `clock`; `life` plays on half-block pixels where the font has them; the starfield is thinned on big screens (64 to 27 kB/s at 240x67); a test pins each saver's kB/s.
- Screensavers: the extruded `ttywall` lettering in `wireframe`, a `flyby` terminal that shows the display's name, and a density hint from the byte budget that thins `rain`, `starfield` and `flyby` on a low `max_kbytes`.
- Box appearance: each page box can set `appearance:` (border `single|double|heavy|rounded|ascii|dashed|none`, accent and title colour as theme roles, title `left|center|hidden`, state tag, padding 0 or 1), checked on every write, edited in the page editor with a live preview. A warning, critical or stale state always wins; `border: none` shows the state in a coloured title bar.
- The Add a source button opens a searchable picker: source types are grouped by category (monitoring, network, DNS, containers, servers, home, media, cloud, generic, built-in) with a one-line summary, search by name, type, category or keyword ("ups", "vpn"), Enter on the first match, badges for types already added, and recently used types first. Plugin API 1.5 adds `Plugin.category`, `summary` and `keywords` and `CATEGORIES`; `scripts/plugin-check` requires them.
- Ticketing base: unit tests for the shared model (severity, upstream acknowledgement, privacy modes, queue lines) and a contract test for every ticketing source, plus the adapter-author section in `docs/plugins.md`.
- New source `github`: open issues and pull requests from GitHub search queries (priority from labels, assigned counts as acknowledged, titles only on request) and the latest Actions result per workflow; read-only, rate-limit aware, token only as a secret. Shared base `_tickets.py` for the ticketing sources of #94.
- New source `servicenow`: ServiceNow incidents, changes, requests and tasks by encoded query (Table and Aggregate API, GET only; basic auth or OAuth client credentials), priority to severity, optional SLA from `task_sla`, and the open count per queue in Test so a wrong filter is noticed. Read-only.
- New source `jira`: open Jira and Jira Service Management issues by JQL queue (Cloud with email and API token, Data Center with a personal access token), priority to severity, and JSM SLA fields (a breached SLA is critical, one close to breaching a warning). Read-only.
- `gitlab` source: options `in_progress_labels` (labels that mark a ticket in progress; it then counts as acknowledged) and `due_date_as_sla` (an issue due today is SLA at risk, one past its due day SLA breached).
- New source `gitlab`: open issues, incidents and merge requests from GitLab filters (gitlab.com or self-managed; incident severity and scoped labels give the priority, assigned counts as acknowledged, titles only on request) and the latest finished pipeline per project and ref; read-only, token (role Reporter, scope `read_api`) only as a secret and never sent to another host, built on the shared ticketing base.
- New source `pagerduty`: open PagerDuty incidents (urgency or priority to severity, acknowledged counts as acknowledged) and who is on call for chosen schedules or escalation policies. Read-only, privacy option for people's names; widgets `tickets`, `queues`, `tiles`, `oncall`.
- jsm_ops: on-call schedules (who is on call, nobody on call as a problem, `oncall` widget) and the first team as the alert group, read-only.
- New source `jsm_ops`: open alerts of Jira Service Management Operations (the successor of Opsgenie) as queues, priority P1-P5 as severity, acknowledged and snoozed alerts do not flash; read-only.
- New sources `zendesk` and `freshservice` (Freshservice and Freshdesk) (#101): open tickets by search, view or filter query on the shared ticketing base, read-only, subjects only with `show: titles`, and a rate limit answer keeps the last data for a while.
- New sources `zammad` and `redmine` (#101): open tickets and issues by search or filter on the shared ticketing base, read-only, titles only with `show: titles`.
- Two new ticketing sources, read-only: `youtrack` (unresolved issues of JetBrains YouTrack) and `linear` (open issues of Linear, with priority and SLA).
- New source `gitea`: open issues and pull requests from Gitea or Forgejo (Codeberg too) by filters per owner or repository, and the latest finished Actions run per repository and branch; read-only (closed list of `GET` requests), token with `read:issue` and `read:repository` only as a secret and never sent to another host, built on the shared ticketing base.
- Source adsb: watch list (option `watch`: hex, callsign/registration patterns, type codes, military, interesting) raises an info item per matching aircraft in view (severity key `watch`); those aircraft show in the accent colour in the list and the text radar, and the list widget's new option `only` (`watch`, `military`) narrows it to them.
- New source `satellites`: next passes, a sky plot and position tiles for the ISS and any other satellites from CelesTrak element sets or a pasted TLE list, computed locally with SGP4 (extra `ttywall[satellites]`, included in the container image). Your location is a write-only secret and never published. Optional announcement of visible passes and a warning when the element sets get stale. The ground-track map is not built yet.
- New source `mqtt_topic`: values and states from any MQTT topic (read-only; JSON path or regex, thresholds and value tables to severity, `+`/`#` wildcards, stale detection; widgets `list`, `tile`, `big`). Without a broker of its own it uses the one ttywall is connected to.
- New source `updates`: what has a newer version, from What's Up Docker (container updates) or from the latest GitHub releases of the repositories you name, with age, major-version and security-fix warnings and an `updates.list` widget. Read-only.
- New source `printer3d`: print job, progress, time left and temperatures of a 3D printer from Moonraker (Klipper) or OctoPrint, read-only (widgets `job`, `tile`).
- New source `mikrotik`: RouterOS 7 health (CPU, memory, temperature, voltage), interfaces (down, flapping, traffic rates), BGP/OSPF state and the DHCP lease count over the read-only REST API, with health, interfaces and routing widgets.
- New source `energy`: solar, battery and grid power flow from the energy sensors of a Home Assistant source (no connection of its own). Widgets `energy.flow` (flow diagram with arrows and values) and `energy.today` (daily bars), facts for value boxes, and problems for a grid outage or a low battery.
- New source `zabbix`: active problems and host availability from the Zabbix API (read-only: only `problem.get`, `trigger.get`, `host.get`, `hostgroup.get`, `apiinfo.version`, and `user.login` when no API token is used; Zabbix severities mapped, acknowledged and maintenance-suppressed problems shown as acknowledged, filters for host groups, tags and minimum severity; widgets `problems` and `hosts`).
- New source `checkmk`: host and service problems from the Checkmk REST API (2.2+), read-only (`GET` only, automation user secret), acknowledged and downtime states shown as acknowledged, soft states apart, filters by host/service labels and Setup folders; widgets `summary`, `alerts`, `problems`.
- New source `bgp`: your prefixes on the internet from the public RIPEstat Data API (visibility, origin AS, RPKI validation, new more-specifics, prefixes your ASes announce that are not in your list), with `prefixes` and `problems` widgets; read-only, no key, polite request rate.
- New source `internet_outages`: regional internet outages for the countries and AS numbers you name, from IODA (public) and Cloudflare Radar (API token), read-only (widgets `list`, `tile`).
- New source `logql`: Grafana Loki, read-only. LogQL instant metric queries become rows and facts with warn/crit thresholds, a log line tail of a selector (last lines, memory only), and optional ruler alerts; no auth, basic or bearer, `X-Scope-OrgID` tenant. Widgets `table`, `meters`, `tiles`, `kpi`, `lines`, `alerts`, `problems`.
- New source `statuspage`: the status of the SaaS you depend on, from the Atlassian Statuspage of each vendor (several pages per source, optional component filter, ETag, at most one request a minute per page), with `list` and `tiles` widgets.
- Source `aws`: sign in with a web identity token file (AWS STS, for example EKS IRSA), several regions in one source, and alarm severity from a tag (`severity_tag`, off by default).
- Source `aws`: CloudWatch alarms (metric and composite, severity by name pattern) and optional AWS Health events, signed with SigV4 from the standard library, read-only, with an IAM policy example (`docs/plugins/aws.md`).
- New source `crowdsec`: active decisions by origin and scenario and recent alerts from a CrowdSec Local API, read-only, with source addresses masked by default.
- New source `endoflife`: end-of-life dates of what you run from endoflife.date (products and cycles you list, warning before the end of life, critical after it, support ended as info), daily and cached, with a `list` widget.
- New source `advisories`: security advisories for the software you run, from the CISA known-exploited catalog (KEV) and GitHub security advisories (optional token), filtered by your vendors/products and packages, new ones within N days as rows (KEV `crit`, critical GitHub `warn`), hourly with conditional requests, with a `list` widget.
- New source `domains`: registration expiry of your domain names over RDAP (IANA bootstrap, no WHOIS), warning before a domain expires or when it is put on hold or its nameservers change; widget `domains.list`.
- New source `weather`: current conditions, hourly and daily forecast from Open-Meteo (no key; the place is a write-only `location` secret, never shown or logged; units, time zone) with optional US alerts from the National Weather Service; widgets `weather.current`, `weather.hourly`, `weather.daily`, facts for value widgets (temperature, humidity, wind).
- New source `hazards`: earthquakes near you (USGS summary feed, filtered by magnitude and radius around a private location secret) and space weather (NOAA SWPC Kp index, G/R/S scales, alerts). Public feeds, no keys, nothing is a problem until you set a threshold. Widgets `quakes`, `space`, `problems`.
- New source `transit`: next departures with delay and cancellations for your stops, and service alerts, from a GTFS-realtime feed (TripUpdates and ServiceAlerts, optional static GTFS zip for names); widgets `board` and `alerts`; read-only.
- New source `snmp`: SNMP v2c and v3 (authPriv, AES) polling, read-only (GET/GETBULK only, built-in client), with profiles for IF-MIB, HOST-RESOURCES, UPS-MIB, Printer-MIB and ENTITY-SENSOR temperatures, custom OIDs with thresholds, and interfaces/table/value widgets.
- New source `syncthing`: folders that stay out of sync or report errors and devices not seen for a set time, from the Syncthing REST API (read-only); widgets `syncthing.folders` and `syncthing.devices`.
- New sources `ceph` (cluster health, health checks, OSDs, PGs and capacity from the manager's Prometheus module) and `zfs` (pool state and fullness from zfs_exporter or node_exporter), both read-only (one `GET` of `/metrics`); widgets `ceph.health`, `ceph.osds`, `ceph.capacity`, `zfs.pools`.
- Source `starlink`: link state, throughput, latency, packet loss, obstruction, dish alerts and the outages of the last 24 hours from the dish's local gRPC-Web interface (read-only, no account, no gRPC library), widgets `status`, `outages` and `problems`.
- Core `sla` widget: the uptime of each source over 24 h, 7 d or 30 d as tiles, green at or above a target and red below. The `timeline` widget draws incident edges with half-cell resolution where the font has half blocks, and takes a `target` for the colour of its uptime column.
- Core `timeline` widget: option `objects` draws one row per object (an item that had a problem in the window) instead of one per source, each with its own uptime. ttywall keeps this history per object in the runtime state (only objects that had a problem, bounded, no problem text).
- Core `timeline` widget: option `annotations` adds a row of marks for ttywall's own acknowledgements (`A`), mutes (`M` start, `m` end) and applied schedule boundaries (`S`). The marks are kept in the runtime state (time, kind and for acks the source id; at most 200, 31 days). The page editor's box options form shows `objects` and `annotations` as checkboxes with a description.
- Core `timeline` widget: the last 24 hours (1 h to 7 d) of problems per source as a bar, with the uptime of the window; ttywall keeps the incident history (start and end per source, bounded, survives restarts) and offers `uptime_24h`, `uptime_7d` and `uptime_30d` as facts of every source.
- Video wall (#134, next step): a Walls page in the web interface (grid editor, preview of the whole wall with each display's part outlined), Home Assistant entities and a command for each wall (screen on/off, page, next/previous page, identify; `POST /api/v1/walls/<id>/command`), and identify on one member shows its id on that display only.
- Video wall (#134, first step): `walls:` lets one page span a grid of displays: the server renders it once and sends each display its slice, with optional bezel cells and the lead display driving the page. Text pages only, off unless declared; see `docs/video-wall.md`.
- Bell on critical: a display can ring its console bell when a problem turns critical (Displays > Settings > "Bell on critical", or the MQTT select): once, or every minute until acknowledged. Off by default, never while muted. Needs the new display client (it lists `bell`).
- New sources `matrix` and `discord` for the same chat feed (widgets `feed`, `channels`): read-only, unencrypted Matrix rooms and Discord channels read by a bot; nothing is posted, joined or marked read.
- New sources `slack` and `mattermost`: recent messages of chosen channels as a read-only feed (widgets `feed`, `channels`). Per-channel opt-in, no direct messages, counts-only mode and name privacy, words that raise a problem so a message can flash the wall; text stays in memory only. Posting and IRC are not built.
- Syslog receiver (`syslog` source): point devices at ttywall over UDP or TCP and watch the log scroll, with regex
  filters and highlights, and `tail`, `rate`, `top` and `senders` widgets. Log lines are kept in memory only, so the
  tail is empty after a restart. Nothing listens until a source is configured, the default address is 127.0.0.1 and an
  empty sender list accepts nothing. New dependency: `regex`.
- Displays > Pages has "New from template": a built-in template (Weather first) asks which source fills each role and creates normal, editable pages and a dashboard. API: `GET /api/v1/templates`, `POST /api/v1/templates/{id}/instantiate`.
- Example dashboard: weather, a dashboard of three text pages (Now, Next hours, Next days) from the weather, weatherflow and hazards sources.
- Kubernetes widgets: `role_labels` option for `nodes`/`node_usage`; `top_pods` and `pods_summary` keep the value column in narrow boxes, cut names in the middle and cap bars at 48 cells.
- Screen rotation per display (text mode and graphics pages): `rotate` in `client.conf` / installer `--rotate N` turns the console through fbcon (`ExecStartPre` as root, optional `fbcon=rotate:N` on the boot command line, restored by uninstall); the client reports it in the hello and the server rotates graphics pictures before encoding. The Displays page shows the rotation beside the console size and the page editor previews portrait sizes (135x120, 67x60). See docs/display-device.md.
- Inbound webhooks: secret URLs (`POST /api/v1/hooks/<id>/<secret>`, secret shown once and stored hashed, optional HMAC signature and address allow-list) whose rules match the JSON body of Protect, Frigate, Alertmanager, Grafana, Uptime Kuma or your own scripts and then change a display's page, dashboard or screen, show a camera, identify it or post a message, with `for:` to go back and `cooldown`. New Webhooks page, `/api/v1/webhooks`, `webhooks:` in the bootstrap file, metric `ttywall_webhook_deliveries_total` (docs/webhooks.md).
- Built-in help: a "?" button in the header of every main page opens a side panel with what the page is for, the common steps, related pages and the docs; the generated forms show each field's description in an info tip (hover, focus or tap).
- New source `weatherflow`: a WeatherFlow Tempest (or AIR + SKY) station read from its hub's local UDP broadcasts, listen-only. Temperature, humidity, pressure with 3-hour trend, live wind, rain today (kept over a restart), UV, lightning, battery and sensor problems, an offline item with a host-networking hint, and the widgets `now`, `wind`, `history` and `station`. The Helm chart gets `hostNetwork` (off by default) and the Home Assistant app an optional `50222/udp` port for a relay.
- Core `strip` widget: one coloured cell per source on one or two lines (`sources`, `compact`; a source's fact `strip` is its text).
- The `history` graph is a picture on graphics displays (the same rows and time axis in pixels, limits as dashed lines); option `pixels: off` keeps it text.
- Camera page editor (custom layout): undo and redo, a choice of where a new camera goes (which box to split and which half), and the boxes are drawn over the preview.
- Core `template` widget: text with `{{ placeholders }}` filled from facts, items and problems (round, duration, bytes, conditionals, count); missing values show `--`, mistakes show inline, and a preview endpoint for the page editor.
- Page editor: a form for the note widget options (text, align, vertical align, colour, bold, big digits), written into the box options without touching other keys.
- Optional Gateway API HTTPRoute for the plain Kubernetes manifests (`deploy/kubernetes/httproute.yaml`, commented out in `kustomization.yaml` like `ingress.yaml`), the same route as the chart's `httpRoute`.
- The built-in sources `kubernetes`, `ping`, `nut` and `speedtest` publish a short `strip` fact (such as `8/8`, `2/2 14 ms`, `100% 30m`) for the core `strip` widget.
- Page editor: a Collapse field (off|auto) for the selected box writes the box option `collapse` into its options.
- The Pages list has a "Used by" column with a chip per dashboard, display, custom key and schedule that uses the page, a muted "Not used" badge and a "Not used (N)" filter chip; the page editor shows the same line, and deleting a page still in use says what uses it. `GET /api/v1/pages` carries the same as `used_by`.
- The Schedules page draws a read-only timeline of today for each display: one lane per schedule on a 24 hour axis, with the windows that act today (also those that began yesterday or end tomorrow), the current time and the active ones marked. The status API carries it as `timeline`.
- New opt-in log format: `TTYWALL_LOG_FORMAT=json` (or `--log-format json`, app option `log_format`, chart value `logFormat`) writes one JSON object per line with time, level, logger, message, the plugin instance id on lines from a plugin task, and the exception type (no traceback). Text stays the default; messages are redacted as in the log tail.
- The `/metrics` bearer token can come from `TTYWALL_METRICS_TOKEN`, `TTYWALL_METRICS_TOKEN_FILE` or `general.metrics_token_file`, and the Helm chart takes it from an existing Secret (`metricsToken.existingSecret`) for the server, the ServiceMonitor and the VMServiceScrape.
- QR widget: the Wi-Fi password can be entered in the page editor as a write-only value (stored encrypted, never shown or exported), codes up to QR version 40, and the `scale` option draws bigger modules in a large box.
- Sources, dashboards, themes and schedules can be renamed (Rename next to Delete, or `POST /api/v1/<kind>/{id}/rename`, with `dry_run` to preview). Every reference is rewritten in one history revision, a source keeps its secrets, acknowledgements and history, and reverting the history gives the old name back.
- Display keyboard: `G` opens a list of all the dashboard's pages (Up/Down, Enter, Esc), and typing a number in it (`1` then `2`) jumps to page 10 and up. `G` is now a built-in key and cannot be bound as a custom key; digits 1-9 outside the list are unchanged.
- `endoflife` can take the running version from another source's fact (`product:fact:<source id>.<fact key>`); plugin API 1.10 adds the read-only `Context.fact(source_id, key)`.
- The page editor has a Graphics preview: the picture a graphics display shows (pixel boxes and full-screen scenes) at a display's or a chosen resolution, with box editing on top. Camera pictures are placeholders unless an administrator asks for live ones; they are never stored.
- Source `statuspage` reads RSS and Atom status feeds (`.rss`, `.atom`, `.xml` addresses): an unresolved entry younger than `feed_days` becomes a warn item; feeds with a DOCTYPE or entities are refused. instatus, Better Stack and status.io JSON are still open.
- Source `statuspage`: scheduled maintenance that starts within the look-ahead window (option `upcoming_hours`, default 24 h, 0 = off) shows as an info item and in the list widget.
- About: buttons to stage (generated or own PEM), discard and activate the next display TLS certificate, a per-display confirmation (the client reports its stored pins) and a warning 60 days before the served certificate expires.
- In the camera page editor with the custom layout, a new camera can be dragged from the list onto a chosen place of the grid (or placed with the Place button and the arrow keys); the other boxes make room.
- Source picker: a "needs talosctl" / "needs ffmpeg" badge on types whose external program is missing on the server (plugin API 1.6 `Plugin.requires`, `requires` in `GET /api/v1/plugin-types`).
- The Sources page now has a Category column and category chips next to the existing state chips; the choice is remembered in the browser and in the page address, and the filter field matches the category too.
- A display can have bell quiet hours (`displays.<id>.bell_quiet`, also in Displays > Settings), and a message (`bell: true`) or a finished timer (`bell: true`, quick timers too) can ring the console bell of displays that have a bell setting.
- mqtt_topic: optional QoS 1 subscriptions (`qos` option, PUBACK answered, still read-only), a check of the client against a real broker (`TTYWALL_TEST_MQTT`), and documentation for watching `$SYS` topics.
- The core `strip` widget has a `hide_ok` option and a form for its options in the page editor (hide ok sources, compact, which sources in which order); `unifi` publishes a strip text (`ok 14 ms`) and `homeassistant` builds one from the new `strip_entities` option (up to four sensors, such as `100% 1h` for a UPS, runtimes in s/min/h shown compact).
- Display keyboard: `goto_key` (on a dashboard or in a display's keyboard settings) adds a second key for the go-to page list; the hint bars of radar and camera pictures show the page-list key when a dashboard has more than nine pages; the studio clock now draws the key help and the page list (it drew nothing before).
- AI assistants can use ttywall through a built-in MCP endpoint (`/mcp`, off by default, Settings > API tokens): read the
  wall, act on it and change the configuration with a preview first, within the scope of an API token (docs/mcp.md).
- Acknowledgements can be taken back: `POST /api/v1/problems/unack`.
- Displays report their clock in the status frame; the server flags a display whose clock differs from its own (warn at 60 s, critical at 1 h in the `displays` source), shows it on the Displays page and exports `ttywall_display_clock_skew_seconds`.
- Display keyboard: F12 identifies the display by default, and F2-F4, F6-F11 pick camera 1-9 on camera pages; a custom key on the same F-key wins.
- Camera pages: `video: true` on a one-camera page allows up to 10 pictures a second (interval from 0.1 s, opt-in; the display's fps and bandwidth caps still apply). Design and measurements in `docs/design/camera-video.md`; `scripts/measure-video.py` measures the cost.
- Home Assistant widget options in the page editor (entities, label, area, exclude_areas, weather entity) have a **Choose from the list...** button that reads the entities, labels and areas from the source (read-only); the source form gained an areas list.
- Pages list: the "Not used" filter has a button that deletes the unused pages in view as one change (one revert brings them back; the server checks each page again and keeps any that is used or managed by the file), and the used-by chips open the dashboard editor, the display settings (Content or Keyboard) or the schedule editor itself. API: `POST /api/v1/pages/delete`.
- The display client reports its network checks (clock, gateway, DNS, link) in its status frames every few minutes while connected, and the Displays page shows them.
- Graphs from your own databases (#319): the `promql` source runs range queries for the `graph` widget (also VictoriaMetrics, Thanos, Mimir), and a new read-only `influxdb` source reads InfluxDB 1.x, 2.x and 3.x, with a Telegraf recipe for WAN counters.
- New core `graph` widget and plugin API 1.8 time series (`Series`, `Snapshot.series`, `SourceView.series`): a mirrored download/upload area graph with the WAN address, big numbers and a latency strip, as a smooth pixel picture on graphics displays and in characters (from 40x8) elsewhere; theme roles `graph_down`, `graph_up`, `graph_latency`, `graph_loss`. The `unifi` source publishes its 24 h WAN history (read-only, every 5 minutes, option `wan_history`) for it; see docs/graph.md.
- Helm chart: the `PrometheusRule` adds `TtywallBackupMissing`, which fires when an instance that is scraped has had no backup for `backupMaxAgeSeconds`, also when none was ever made; `prometheusRule.backupExpected: false` turns it off.
- Graph widget: a page editor form for its options, a `link` option naming the link in the subtitle, and time-axis labels and packet-loss ticks in the text version, whose latency line now covers the whole range instead of the last few hours.
- The schedule timeline also shows in a display's settings on the Displays page, a bar opens that schedule in the editor, and narrow bars show a shorter label.
- Web: the Alerts overrides tables (sources, displays), the pairing requests on Displays > Add display, and Settings active sessions, API tokens and SSH viewer keys sort by column header (a Sort by menu on phones) and have a filter field.
- MQTT: each display has Clock check, Gateway check, DNS check (problem sensors) and Network link entities from the client's network checks; unknown while offline.
- Radar: the Displays page shows each display's remembered radar view (range, offset, sweep) and has a Reset radar view action; the same command is in the API (`reset_radar_view`) and an MQTT button. Holding a pan key now writes the view to the database about once a second.
- QR codes on graphics displays: the `qr` box is a pixel box, drawn in whole pixels as large as the box allows, so codes too large for text cells fit (`pixels: off` keeps the text).
- The graph widget has a `subtitle` option (free text instead of the built subtitle) and a Subtitle field in the page editor's Graph form.
- The Displays page flags a display's clock from the `displays` source's `clock_warn` instead of a fixed minute, MQTT has a per display "Clock skew" sensor, and the chart's PrometheusRule has `TtywallDisplayClockOff` (`prometheusRule.clockSkewSeconds`).
- The page editor's strip form moves ticked sources up and down and sets a label per source; the Home Assistant `strip_entities` option takes globs (`sensor.ups_*`, expanded in sorted order, 4 entities in all).
- The generated source form edits an array of objects as rows (a column per property, add, remove, move up and down); the `statuspage` `pages` option takes `{name, url}` entries (the `Name | https://...` text still works), so it has a name and URL row per page. `scripts/plugin-check` accepts such arrays.
- The `kubernetes` source publishes the cluster's API server version as the fact `version` (from `/version`), for example for `endoflife`.
- A picker in the endoflife source form lists the facts the configured sources publish and adds a `product:fact:<source>.<key>` line; new read-only `GET /api/v1/facts`.
- The page editor has a form for `template` boxes: the text with a live preview filled from the current state and the mistakes of each placeholder, align, colour, bold and border, and a default text for a new box. Saving or importing a page whose template has a placeholder that does not parse is refused with the box and field named. New option `border: severity`: the box border follows the problems of the sources the text names (the default stays the quiet grey border).
- The template widget has `{% if %}`/`{% elif %}`/`{% else %}`/`{% endif %}` blocks; unbalanced blocks are refused on save.
- github source follow-ups (#438): widget `tiles` (one tile per queue with a history sparkline, fact `<queue>_history`), a `+N more` row in `tickets` (fact `<queue>_more`), and Actions lines without a branch use the repository's default branch.
- The bell quiet hours of a display can be changed over MQTT (text entities from/to and a select for the mode), and the `homeassistant` source has `timer_bell` to ring the bell when a Home Assistant timer runs out.
- Source `updates`: new backend `gitlab` (latest release of GitLab projects, optional token, self-hosted URL) and checks when saving that the backend's url, repositories or projects are set.
- The `self` source (ttywall's own health, collector table) now exists on every installation without adding it; it raises no problems and can be turned off with `general.self_source: false`.
- Source `updates`: backend `diun` listens (read-only, over MQTT) to Diun's notifier topic and shows the images it reported as pending updates; the list survives a restart and entries are dropped when Diun reports `unchange`, a newer tag replaces them, or after `max_age_days`. Without a `host` it uses the server's own MQTT broker. The list widget now says "everything is up to date" when nothing is pending.
- Example dashboard `examples/dashboards/syncthing.yaml` (folders, devices and problems of a Syncthing source) and a disabled Syncthing source in the examples and the demo content.
- The Sources page shows the built-in `self` source as a read-only "built-in" row with its state, a link to Settings > General to turn it off and a "Make editable" button that stores it as a normal source.
- Bell: the display settings show the quiet hours in force and which parts an MQTT command overrides, with a "Drop override" button (API command `bell_quiet_clear`, `effective.bell_quiet` and `effective.bell_quiet_override` in the display document).
- Home Assistant source: the new option `timer_bell_entities` limits `timer_bell` to a list of `timer.*` entity ids, and the bell rings on Home Assistant's `timer.finished` event, so differing clocks no longer miss a ring (when the user may subscribe to it: Home Assistant allows that only to administrators; otherwise the end of the timer is still recognised as before).
- The self source's $SYS reading also understands EMQX's topic layout (clients summed over the cluster's nodes, uptime, version, messages per second derived from its counters; shown only when they arrive), and the 90 s stale limit is an option (`sys_stale`, 0 for brokers without periodic $SYS values such as NanoMQ and HiveMQ).
- `GET /api/v1/plugins` now lists the built-in `self` source (origin `builtin`, locked, no secrets) while it runs.
- Source `calendar` takes up to six ICS feeds merged into one agenda (own name, colour and Busy-only each, secrets `url2`..`url6`), keeps a failed feed's last good events and marks them stale after `stale_after` failed polls, and expands recurrences lazily with a cap of 3000 occurrences per feed; a rule too long to expand (an old `FREQ=SECONDLY`) is left out instead of costing minutes of CPU.
- Webhooks: a rule action `problem` raises a problem item in the built-in source `webhooks`, `clear` ends a keyed message or problem (the Alertmanager, Grafana and Uptime Kuma presets clear on the resolved payload), pending `for:` returns survive a restart, and renaming a page updates the webhook rules that show it.
- A backup job item that is late by the age limits (`problems.backups`, default 26 h warn / 50 h crit, per job through `jobs`) is now a warn or crit problem from any source: problems list, flashing, header counters, MQTT, ack and mute. The backups box uses the same limits; one problem per job across sources.
- Box appearance defaults: a theme or a page can set the default `border`, `title` and `fill` of its boxes (a box's own `appearance` wins, then the page's, then the theme's), with forms in the theme and page editors. New theme role `fill` and box option `fill: true` paint the inside of a box; state colours keep their own background.
- Screensavers: a "Screensaver showing" MQTT binary sensor per display, and a preview of each saver (rain, starfield) next to the screensaver settings of a display in the web interface (`POST /api/v1/screensaver/preview`).
- `statuspage` source: reads instatus, Better Stack and status.io status pages as well as Atlassian ones and RSS/Atom feeds; a plain page address finds its format by itself.
- `zabbix` source: optional "Maintenance details" shows the name, host count and end of the maintenances hosts are in (read-only `maintenance.get`).
- Weather: official alerts from Environment Canada (`alerts: canada`, English or French) and MeteoAlarm for Europe
  (`alerts: meteoalarm`). Off by default. Neither service is told your position: it is matched on your server.
- CrowdSec: with a Metrics URL, a bouncer that stopped pulling decisions is shown as unknown (option `bouncer_stale_after`). Read-only.
- Source `exec`: in stream mode the new option `stale_after` kills and restarts a command that prints nothing for that many seconds (empty lines are keep-alives).
- Jira: `on_hold_statuses` (such issues count as acknowledged and their SLA is not judged) and per-queue SLA facts `<queue>_sla_breached` / `<queue>_sla_risk`. Read-only.
- Glances widget `sensors`: temperatures and fans of a host, added to the example power page.
- Bell: per-display pattern (`displays.<id>.bell_pattern`: BELs per ring, repeat interval, repeat limit), set in Displays > Settings > Alerts, the configuration or the assignment API.
- Widgets `unifi.wan` (each WAN uplink), `dns.times` (resolver answer times) and `mikrotik.bgp` (BGP sessions); the example network dashboard shows them.
- Display round trip as Prometheus gauge `ttywall_display_rtt_seconds` and as MQTT sensors "Round trip" and "Time service".
- Webhooks: a guided rule editor in Settings > Webhooks (conditions, actions with page, dashboard, display and camera pickers, `for` and `cooldown`); the JSON editor stays for anything the form cannot show.
- Status page: click a source to see what ttywall receives from it: state, last success, age, last error, interval, its items (severity, text, acknowledged) and facts with a filter each, series as a small line, and links to edit the source (admins) and the pages that use it. Viewers can open it read-only. New read-only `GET /api/v1/plugins/{id}/data`.
- New command `ttywall relay udp --listen HOST:PORT --to HOST:PORT`, a stdlib UDP forwarder, and `deploy/docker/compose.weatherflow.yml`: the `weatherflow` source can now receive the Tempest hub broadcasts on a Docker bridge network through a second container with host networking (docs/docker.md).
- Screensaver: a default saver per dashboard (`dashboards.<id>.screensaver`, used by displays that set no style), and MQTT entities per display to change `after`, `resume_after` and "blocked by acknowledged problems" at runtime.
- Screensavers: a display client that can read keys now ends a screensaver on any key press, not only on the keys of the display's key set (wire addition `C {"keys": {"any"}}` and `K "any"`, docs/wire.md 4.3a; older clients and servers keep working as before).
- Screensavers: options `blocked_by` (acknowledged problems keep it away), `interrupt_on` (what ends a showing saver: problem, message, key), `resume_after` (quiet time after an interruption), `allow_heavy`, and a playlist for style `random` (`playlist`, `every`), in the display settings, the YAML file and the API.
- The documentation is now part of the web interface: `/help` shows the bundled guides and plugin pages with a search box, the "Full documentation" link of the page help opens it (works offline and matches the running version), and the Status page has a first-run checklist (add a source, make a page, pair a display) that ticks itself off and can be dismissed.
- Pixel boxes can animate: the optional `PixelBox.pixel_motion()` (plugin API 1.12) asks for frames per second, graphics displays redraw only the moving boxes within the fps and bandwidth caps, and the display option `motion` (default on; Displays settings, MQTT switch "Pixel motion", API) turns it off. The server stops or slows motion first when a link is overloaded (`ttywall_gfx_motion`). The weather graphics design notes are in docs/design.
- weatherflow: data for the weather graphics, all computed from the hub's local packets: 2- and 10-minute wind statistics with the direction range and the METAR variable flag, a 16-sector wind rose with speed bands, today's high and low with times, the WMO pressure tendency code and the 3 h change in words, rain rate, hourly rain and totals (yesterday, month, year), lightning strikes (list, bands, today, month, last), sun times with the new optional `latitude`/`longitude`, peak sun hours and an hourly observation table; totals and history survive a restart.
- Weather graphics, set 1: pixel widgets `wind_compass`, `thermometer`, `wind_sock`, `barometer`, `humidity`, `rain_gauge`, `uv_meter` and `anemometer` for any weather source (the weather data contract), pictures on graphics displays (windsock, anemometer and rain drops move unless the display has `motion: off`) and a text version each down to 40x8. New example page `example-weather-wall` for a 1920x1080 display.
- Weather widgets, set 3: `light_gauge` (daylight and solar radiation), `sky_strip` (cloud cover and visibility), `precip` (type of precipitation, rate, next rain, and a flash when rain starts) and `today` (today at a glance), pictures on graphics displays and text elsewhere.
- Weather widgets, set 4: `comfort` (temperature against humidity with the comfortable box and dew point curves), `air_quality` (index, particles and gases, pollen) and a `span` option (`10m`, `1h`, `6h`, `24h`) for the `wind_rose`. The `weather` source gets `air_quality: true` (Open-Meteo air quality and pollen, `aqi_scale` eu or us).
- Weather widgets, set 2: `wind_rose`, `wind_trace` (direction over time), `lightning` (distance rings), `sun_arc` (with the moon) and `forecast_strip`, pictures on graphics displays and text elsewhere. The `weatherflow` source publishes `wind_dir_history`, a new field of the weather data contract.
- Weather widgets: the sun arc shows moonrise and moonset (from `moonrise_ts`/`moonset_ts`, or worked out from the place), and the lightning rings pulse for a few seconds when a new strike falls.
- Relay sidecar: `ttywall relay forward` runs several forwards in one process (env form `TTYWALL_RELAY_FORWARDS`), receives multicast (presets `mdns`, `ssdp`, custom `mcast:GROUP:PORT`, group joined on a chosen interface), can prefix the original sender (`sender=1`), and never sends onto the LAN; compose example `deploy/docker/compose.relay.yml`.
- Weather (pro): six professional panels for weather sources (all six on `weatherflow`; `station_plot`, `metar_line` and `wind_components` also on `weather`, `homeassistant` and `rtl433`, from the weather data contract), pixel boxes on graphics displays and the same views as text elsewhere: `meteogram` (24 h stacked panels with the WMO tendency code and wind barbs), `station_plot` (the surface station model), `metar_line` (a METAR-style line, clearly not a METAR), `obs_table`, `wind_limits` and `wind_components`. The new source option `wind_limit` (warn and alarm on the 2-min mean, 10-min mean, 10-min max gust or 3-s wind, with a hold) feeds the normal problem model. Example page `example-weather-pro`; see docs/weather-pro.md.
- Two more direct, read-only energy sources: `p1` (a smart meter's P1/DSMR telegrams over a serial-to-network bridge)
  and `victron` (a Victron GX device over Modbus TCP, read function code only). Their facts work with the energy boxes
  and the energy page.
- New source `solaredge`: a SolarEdge inverter over local Modbus TCP (SunSpec registers, read function code only), with
  its export/import meter where there is one. Solar, house and grid power and today's energy, for the energy boxes and
  the energy page. The battery is not read.
- New sources `fronius` (Fronius inverter, local Solar API) and `shelly_em` (Shelly EM / 3EM / Pro EM, local API): direct, read-only energy sources that publish the same facts as `energy`, plus an `energy.power` widget with sparklines (also for the Home Assistant based `energy` source).
- New source `enphase` (Enphase IQ Gateway / Envoy, local API with the owner's token): read-only, same facts and widgets as `energy`.
- Plugin API 1.13: `ctx.source_state(source_id)` tells a plugin whether the source it reads facts from is fresh, stale or failed, and how long ago it updated. `energy` shows one grey item instead of old values while its Home Assistant source is down.
- The display help (`?`) now lists every page of the dashboard with its number, the custom key that opens it, a marker on the page shown and a note on pages too small for the display.
- Home Assistant: option `weather_sensors` maps sensor entities (a station integrated in Home Assistant, such as Ecowitt, Davis, Netatmo or Ambient) to fields of the weather data contract; a sensor wins over the weather entity's value.
- Weather pages: option `fallback` (up to three source ids) fills the fields the page's source lacks from other weather sources, only where the units agree.
- Open-Meteo now fills the pressure trend and the WMO pressure tendency code from the last three hours of sea-level pressure (weather data contract, #587).
- Weather data contract: an MQTT topics source can fill the weather pages (new `weather` option mapping topics to fields),
  and the Home Assistant source shows the pressure trend and tendency when a pressure sensor is mapped.
- Weather data contract (#587): one set of fact names (docs/weather-contract.md, `plugins/_weather.py`) that the `weatherflow`, `weather` and `homeassistant` (weather entity) sources fill and the core `wind`, `trend` and `forecast` widgets read; older names stay as aliases, and the example weather dashboard uses the core widgets so its source can be changed.
  Source `metno` (MET Norway Locationforecast): current conditions, hourly and daily forecast filling the weather data contract (#587).
- New source `rtl433`: 433/868/915 MHz sensors decoded by rtl_433, read over MQTT (subscribe only, the server's own broker by default) or rtl_433's HTTP stream. Nothing is shown until a device is approved by name (model, id, channel); TPMS and unapproved devices are dropped and never stored; battery low, leak, door open too long and field limits become warn/crit, silence becomes unknown; weather stations fill the weather data contract. Widget `list`.
- Weather scene: a page option `graphics: {scene: weather, style: dashboard|pro, source, forecast, title}` draws a whole weather page as one full-screen picture on a graphics display, like the design mockups (header with place, LIVE dot, condition and clock; rounded cards with the temperature, wind compass and windsock, barometer, humidity, rain, UV, sun and moon, lightning, forecast and history; style `pro` with the station plot, meteogram, observation table and METAR-style line; storm look; the windsock follows the display's motion setting). It reads only the weather data contract of any weather source, shows `---` for missing values, and the page's boxes remain its text version. The example pages `example-weather-wall` and `example-weather-pro` use it. See `docs/weather.md`.
- A game page: `game: {name: snake}` on a page makes it a snake game played from the display's keyboard (arrows or WASD, Space to start, p to pause, Esc to leave); text only, paused by a problem or a message, best score kept per display. Part of #604; see docs/games.md.
- A second game, paddle ball: `game: {name: paddle}` plays one player against the computer (`skill` 1-10) or two players on one keyboard (W/S and Up/Down), first to `points` wins; same pause, rotation hold and idle rules as snake, longest rally kept per display. Part of #604; see docs/games.md.
- A third game, maze chase: `game: {name: maze}` is an original maze game (crystals, an exit that opens when they are all taken, guards that chase, `guards`, `lives`, `speed`); same keys, pause, rotation hold and idle rules as the other games, best score kept per display. Part of #604; see docs/games.md.
- The weather scene's forecast cards show a source's own credit (`forecast_credit`, "Tempest") when the page sets no `forecast_label`.
- `weatherflow`: optional Tempest cloud API (`mode: both | api`, a write-only `token`): the history graphs, high and low, pressure trend and rain fill again after a restart or a gap (historic rows, no events or problems), the station's forecast fills `hourly`, `daily`, `condition` and `condition_code` so the weather pages' forecast cards work without Open-Meteo, and `api` mode reads the live data over the cloud WebSocket where UDP broadcasts cannot reach the server. Read-only: five GET paths and `listen_*` messages; the token is scrubbed from every error and log. The default stays `udp`.
- New source `pskreporter`: digital-mode reception reports from PSK Reporter (who hears you and whom you hear, bands, distance and bearing from your locator), widgets `spots` and `bands`, asked at most once in 15 minutes. The callsign (a write-only secret) is sent to that service; the locator is not (part of #621).
- New source `hfprop`: HF propagation from the public HAMQSL solar feed (solar flux, sunspots, A/K index, X-ray, solar wind, calculated day/night band conditions), widgets `bands` and `solar`, opt-in K index and X-ray thresholds, read-only, no callsign needed (first step of #621).
- Weather pages: change the span of the graphs from the display's keyboard: `-` and `+` step 6, 12, 24 and 48 hours (this display only, back to the page's after the idle time or a page change), new page option `graphics.hours` (default 24). `weatherflow` now keeps and publishes 48 hours of history (also fetched from the cloud at a start in `api`/`both` mode); a source with less shows what it has, titled "(all kept)". The page's graphs now follow `hours` (24) instead of the source's `history_hours`, the observation table of style `pro` shows every 2 hours at 48 h, and the 10-minute gust list no longer sits under an axis of hours.
- Graphics page `scene: transit`: a departure board for the `transit` source (a card per stop, minutes as the main
  number, delays, cancellations, service alerts), with a page editor form, a text version, and a picture for the
  `transit.board` box on graphics displays (`pixels: off` keeps the text) (#742).
- Graphics page `scene: energy` for the `energy`, `enphase`, `fronius` and `shelly_em` sources: power flow between
  solar, battery, grid and house, today's totals and the day's curve with yesterday's solar, with a page editor form
  and a text version. The `energy.flow` box is a picture on graphics displays (`pixels: off` keeps the text), and
  these sources now keep their power history in 5-minute steps for two days (#743).
- Graphics page `scene: satellites`: a sky plot of the pass in progress with a countdown, the next passes on a time
  lane and a world map with day and night and the orbit path, with a page editor form, a text version, and a picture
  for the `satellites.sky` box on graphics displays (`pixels: off` keeps the text). The `satellites` source also
  publishes the ground track of each satellite, computed from its element set only (#744).
- HF propagation graphics page (`graphics: {scene: hfprop}`): band conditions by day and night, K index, X-ray class,
  solar figures, VHF phenomena and a grey-line world map; the `hfprop.bands` box is a picture on graphics displays.
- A graphics page `starlink` for the Starlink dish (link state, blocked sky, throughput, latency, loss, the last hour and outages of 24 hours), a picture for the `starlink.status` box, and a loss history; the history series now share one time axis, with gaps where a value or a poll is missing.
- API: `PATCH /api/v1/settings/general` changes only the keys given (`null` removes one), so saving one part of the settings cannot reset another.
- Displays have a Control button (also on the Overview): screen on or off, identify, dashboard, page, rotation, theme, mode, night look, brightness, screensaver and camera for one display, each applied at once with its result, showing the current state. It replaces the "Right now" section of the display settings, whose sections are now Content, Screen, Header, Screensaver, Messages and bell, and Keyboard.
- The `location` secret of `weather`, `metno`, `adsb`, `hazards` and `satellites` also takes a Maidenhead grid square (locator) of 4, 6 or 8 characters such as `JJ00aa`, meaning the centre of the square; `adsb` needs 6 or more.
- Satellites page: the option `show_position` (a tick box in the page editor, off by default) marks where you are on the world map and puts your longitude in the middle.
- Source `satellites`: option `time_format` (24h, or 12h with AM/PM) for the pass times on its page and in its boxes. With the 12-hour clock pass times now always say AM or PM.
- Screensavers: option `with_problems` lets a screensaver run while problems are open (only a new or worse one ends it, and the status line says how many are open). Displays in graphics mode can show a screensaver too.
- Screensavers drawn in pixels on displays in graphics mode: the display client animates rain, starfield, wireframe, bounce, clock, fireworks and snow itself at up to 30 fps (no network traffic), with the time and the number of open problems on screen; other styles and older clients keep the text saver. A new `speed` setting (slow, normal, fast) applies to all savers. Needs a client update.
- "Add a source" marks the types that have a full-screen graphics page, shows an example picture of the page on
  hover, keyboard focus or (touch screens) with a Preview button, and can list only those types. The picture is also
  in the form of a new source. Plugin API 1.15 adds `Plugin.page_scenes`.
- New source `sky` for stargazers: when it gets dark and for how long, moon-free hours, the Moon, the planets and
  Jupiter's moons, and which targets (your own list, or suggested Messier and NGC objects) are high while it is dark, with
  altitude curves. It needs no network; the location is a write-only secret.
- New source `skycast` for stargazers: cloud in three layers, wind, humidity, the dew margin and the jet stream per hour
  for the coming nights (Open-Meteo), with seeing and transparency if you turn on 7Timer! or Environment Canada's
  forecast, and text widgets for now, the next hours and a three night outlook. The location is a write-only secret.
- Night look per display: a red-only mode (`night: red`) and a brightness level (`brightness: 10-100`) for every text page and graphics page, camera pictures included, switched by the display setting, a schedule, MQTT, the API, the web interface or the `N` key; and a built-in theme `red`.
- A "Tonight" page for astronomy planning: a full-screen graphics scene with the time to darkness, the Moon, a night chart of target altitudes, the sky forecast hour by hour (with a `skycast` source) and the targets, plus a `sky.tonight` box. Text displays show the sources' own boxes.
- Source `observatory`: read-only telescope and observatory status from ASCOM Alpaca and PHD2 (mount, guiding, camera, focuser, roof, safety monitor, weather sensors, switches), with four text widgets and opt-in limits (#801).
- A full-screen "Observatory" page for graphics displays: where the telescope points on a sky chart, the time to the meridian, the guiding graph and the equipment of an `observatory` source. Text displays show the source's own boxes.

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
- `protect`: new `cameras` table widget and health items (offline grace, not recording, firmware update, NVR storage, retention, disk failure) when the console reports them.
- Talos: optional `watch` option streams machine status, services and volumes with a read-only `talosctl get --watch` and polls at once on a change (direct mode).
- Display device guide: HDMI to DVI, quiet console, font sizes, why a service on tty1, power cuts and updates, hardening and revoking a lost device, mini PCs and laptops (docs/display-device.md).
- Documentation checks in CI: the README quick-start and the commands in AGENTS.md are checked to still parse and exist, a scan fails on addresses and domains outside the documentation ranges (`scripts/scan-addresses.py`), `scripts/scrub-fixture.py` scrubs recorded API answers and refuses unknown secret-like patterns, and `llms.txt` is generated from the docs (`scripts/gen-llms-txt.py`).
- Video wall: `x` (or Esc) on any member dismisses the message banner for the whole wall; tests and docs for members of mixed sizes and terminal profiles.
- Text weather widgets colour temperatures from cold to hot (blue, cyan, plain, green, magenta; never the warning colours), in °C and °F. The daily forecast shows high/low bars on one shared scale, and the current and daily widgets show the rain amount. These rain amounts have two decimals in inches. The forecast box of the example page and template "Next days" is one grid row higher, so the bars also show at 80x24.
- The example dashboard `example-weather` has a fourth page, `example-weather-around` (sun, pressure, earthquakes nearby, space weather, weather alerts).
- Faster picture and text rendering with byte-identical output: the highlighted camera tile is fitted once, true-colour deltas with many rectangles are converted as one box, and text/line drawing and the web mirror's runs use slice writes.
- Acknowledging a group of problems on the display keyboard or through the API now runs as one pass (one problem list, one save, one change notice) instead of one per problem, and `GET /api/v1/problems` builds only the problems document.
- A sweeping radar fades its afterglow in coarser angle steps (256 per turn instead of 65536, about 1.4 degrees) only while the server is short of CPU, and goes back to the exact afterglow when the load has dropped.
- Graphics on slow servers (Raspberry Pi): picture deltas are compressed at zlib level 1 while the server is short of CPU (about 40% less encode time per radar sweep frame), the pump's CPU budget is 40% of a core, the metric `ttywall_gfx_fps` shows the rate in use, and a sweeping radar that has to slow down for lack of CPU logs a hint and shows it on the Displays page (turn the sweep off or lower the display's fps).
- Radar on slow servers: while the server is short of CPU the sweep also skips the dither and, where no colours fold, the clamp (a 1080p sweep frame about a third cheaper again on a PC); the exact picture is back once the load drops.
- Radar control: Tab (Shift+Tab) switches between the map and the flight list, shown by a frame in each look. Map focus: all four arrows pan; list focus: Up/Down select, PgUp/PgDn page.
- On phones (640px and narrower) the Sources page shows a card per source instead of a sideways-scrolling table; sorting, the filter and the chips work as before.
- The Displays, Users, History (revisions and audit log) and Alerts rules tables now sort by column header and filter with the shared table helper, like Sources and Pages; the Dashboards, Themes and Schedules lists got a filter field. Sorting the rules table only changes the view: rules still apply in the order of the # column.
- Changelog entries are written as one file per pull request in `changelog.d/` (`<issue>.<type>.md`) and collected into
  `CHANGELOG.md` at release time with `scripts/changelog.py release X.Y.Z`, so parallel pull requests no longer conflict on it.
- The Kubernetes `node_usage` widget gives the CPU, MEM and DISK bars their width before the status and role columns grow, so the bars are wider at 160x45. A cordoned node shows `Ready,Cordoned` in `node_usage` and in `nodes` with `long: true`; the short `nodes` table and the details keep `SchedulingDisabled`.
- The OpenAPI description now carries typed response schemas for the auth, state, problems, message, user, session, token and viewer-key routes (the rest are listed as pending and tested), and `docs/api.md` lists the response fields.
- Display client: the DISCONNECTED screen's gateway check also accepts a resolved neighbour (ARP) entry, so a gateway that drops port 80 no longer reads as FAILED; the link part names the default route's interface with Ethernet and its speed, or Wi-Fi.
- Bars and sparklines of the source plugins (ntp, ping, kubernetes, Home Assistant, timer, speedtest) now follow a theme's `bar`, `bar_empty` and `spark` roles; warning and critical colours stay, and the default dark16 look is unchanged.
- Pages, Dashboards, Themes and Schedules lists are alphabetical by default (case-insensitive, natural order: page2 before page10) and sortable by clicking a column header (a "Sort by" menu on phones). The Pages list gains Title and Origin columns and a filter. The sort is remembered and kept in the URL (for example `displays#pages&sort=title`). One shared helper (`TTYSort` in `app.js`) now also drives the Sources list.
- Every list in the web interface now starts with its create button: New page, New camera page and New clock page (New page is the primary one), New dashboard, New theme, New schedule, Add a rule and the Add override buttons sit above their list instead of below it, so they are in reach with a long list and on a phone.
- Page editor: a box now stays exactly where you drop it, and empty space on a page is allowed. The new **Pack up** button floats every box up once (Undo brings the layout back); "Float boxes up" is an opt-in mode that does it after every move and is remembered in the browser. The `move` and `fit` layout operations default to no gravity, and a new `pack` operation floats boxes up once. Auto-arrange still packs.
- A box that collapses (`collapse: auto`) now also gives its freed rows to a neighbour that overlaps its columns only partly, when the rows are free of other boxes.
- SSH viewer: a viewer key in `navigate` or `operate` mode now uses the display keyboard's key table and key session (previous page, arrows, details, help, go-to list, mute, `A` acknowledges all after a confirmation, custom keys). `q` still quits, mode `off` stays view only.
- The installer keeps one login console on tty2 (`NAutoVTs=2`), so Ctrl-Alt-F2 gives a login prompt for recovery; `--no-login-console` turns it off.
- Console switching (Ctrl-Alt-F1..F12) is allowed by default again, so a login prompt stays reachable at the device for recovery. "Lock console switching" is a per-display setting (Displays > Settings) and an MQTT switch, applied live; `lock_vt` in `client.conf` still wins. Needs the new display client for the live switch (it lists `vtlock`); an older client keeps its own `lock_vt = yes` default.
- Natural sizes and Fill the page now size boxes from the widget's content (`preferred_size`): the problems widget and the HTTP JSON table report one line per row and their longest line; saved layouts and Keep sizes are unchanged.
- Camera page editor: a "smooth video" checkbox sets `video: true` (one camera only, interval from 0.1 s).
- Kubernetes `node_usage`: a long kubelet version loses its distribution suffix (`v1.31.4+k3s1` and `v1.30.2-eks-1552ad0` show as `v1.31.4` and `v1.30.2`) and NET RX/TX shows a decimal only below 10 (`117M/43M`), so long values no longer take width from the CPU, MEM and DISK bars and are never cut off with `…`.
- The `protect` source declares `ffmpeg` in `requires`, so the source picker shows the needs-tool badge when it is missing (only the RTSPS `stream` option uses it).
- Source picker: a program that only some options of a source need (ffmpeg for RTSP cameras or a Protect stream) is flagged "for some options", and the form note appears only while such an option is used (plugin API 1.9, `requires_when`).
- The domains source reads the forms real RDAP registries use: no expiry published (.uk, .nl, .no) is said plainly, a 404 shows the registry's reason, a 429 shows Retry-After, and the registries checked are listed in docs/plugins/domains.md.
- Sources that keep a start time in memory (AdGuard Home and Pi-hole "protection off since", Home Assistant threshold items, Kubernetes items without a start time of their own) now save it with `ctx.save_state`, so a restart of ttywall no longer restarts the "since" clock or the critical-after timer.
- Display settings dialog: a menu on the left (tabs on phones) splits the settings into Content, Screen, Alerts and messages, Keyboard and Right now, with marks for unsaved changes and errors, a remembered section and a deep link (`#display=<id>&section=keyboard`).
- Faster full screen paint and a shared result for several open text mirrors of the same display (no change to what is shown).
- The Kubernetes `node_usage` widget uses the headers NET, VER and UP in boxes narrower than 200 columns, so the CPU, MEM and DISK bars get a few more cells at 160x45.
- CI runs the browser tests (`tests/e2e/`, Chromium via Playwright, desktop and phone width) in their own job; screenshots of a failed run are kept as an artifact.
- A refused value in `PUT /api/v1/displays/<id>/assignment` names its setting in `error.field`, so the display settings dialog marks the right section.
- Refused values on other write routes name the form field too (`error.field`: source id/type, general settings timezone and metrics token, new user name/role/password); the forms mark and focus that input. The display settings dialog is checked inside a Home Assistant ingress path prefix.
- The Pages list can pick single unused pages for the bulk delete: a checkbox per unused page in the "Not used" view, "Pick all" / "Pick none", and the button deletes the picked ones as one change.
- Radar picture: zoom, pan and the sweep toggle are now remembered per display and per radar page until reset with `0` or Esc (outside radar control), across idle time, rotation, reconnects and server restarts.
- Camera pictures scale faster for some tile sizes (about 1.7x for a 640x360 tile from a 1080p frame); the picture looks the same (PSNR above 37 dB against the old scaling), other sizes such as 960x540 and 480x270 are unchanged.
- Page editor: the note form lays the text next to its controls and the box tools under the preview are 14 rem instead of 15.5 rem, so the preview is wider.
- Camera page editor, layout custom: the other boxes now follow a drag or resize live as solid tiles, and make room live while a camera is dragged in from the list, instead of the server's tiles being dimmed until the preview is redrawn.
- Kubernetes: the restart history of pods that restarted inside `restart_window` survives a ttywall restart (#366).
- Page editor: the `qr` box has a Scale field (default, auto, 1-8) and a Graphics displays field (pixels or text) instead of the box options JSON only.
- More write routes name the refused input in `error.field`: a bad source option (`POST`/`PUT /plugins`, choices), alerts and rules (`PUT /settings/problems`, `/settings/rules`) and pages, dashboards, themes and schedules (`PUT /pages/{id}` ...). The source form, the alerts tabs, the rule dialog and the page editor mark and focus that input.
- Setting a dashboard's go-to key that is also a custom key on a display that uses it now shows a warning (naming the display) in the dashboard editor, and the display's keyboard settings warn the same way; saving is still allowed.
- Display clock check: the skew is measured against the heartbeat round trip, so a slow link no longer shows as a clock offset; the client reports its time service and the age of the last sync, shown on the Displays page.
- Graphics pages (radar, camera pictures, studio clock) now take their alert, banner, key-help and accent colours from the display's theme; the default dark16 look is unchanged.
- The OpenAPI document (`/api/v1/openapi.json`, `docs/api.md`) now has a response schema for every route (sources, settings, config import/export/history, system, backups, pairing, timers, cameras, audit, previews, view), typed request bodies with their required fields, and the special answers (event stream, PNG font preview, WebSocket upgrade, archives). A test checks every typed answer against the real handler.
- The OpenAPI document types the responses of the display, tls, flashing, page, dashboard, schedule and theme routes (part 2 of #405; `docs/api.md` regenerated).
- endoflife: the release-table cache is kept across restarts (within the 64 KiB saved-state limit), so a restart no longer fetches every product again.
- A refused setting is now also marked next to its input with the message, the per-source alert override dialog and the source form's Test button name the option, and the alerts tabs and rule dialog have a browser test.
- CI runs once per change: on pull requests and on pushes to `main`, no longer a second time for every branch push. Browser tests no longer count a GET request the browser aborted on navigation (for example the logo) as a failure.
- The page editor accepts the `qr` box's Wi-Fi password before the page's first save: the server keeps it in memory for the session (up to an hour), stores it under the page on the first save, and drops it if the page is never saved.
- Page editor end-to-end tests wait for the boxes to come to rest after a drop (shared `settle` helper) and cover handle resizing with a touch pointer at phone size.
- Source `syncthing`: the "out of sync" and "device away" clocks are kept across restarts of ttywall, and the devices facts and widget show the transfer rate per device.
- Camera pictures: displays showing the same camera at the same tile size now share one scaled frame instead of scaling it once each.
- Camera page editor: while a camera is placed with the Place button (keyboard or touch), the boxes already on the grid make room live, as they do during a drag. Escape now cancels placing (and a camera box drag or selection) instead of asking to close the editor.
- github: the search budget is checked when the source is saved (plugin API 1.11 passes the poll interval to `check_config`), `actions` lines list every active workflow even without recent runs, and the cached default branch is looked up again hourly.
- The `self` source keeps one long-lived read-only MQTT subscription for `sys_topics` instead of connecting on every poll; a lost connection or `$SYS` values older than 90 seconds turn `MQTT broker` to warn, and the collector table never waits on the broker.
- End-to-end tests of the page editors wait for the boxes to come to rest with `settle()` instead of fixed sleeps after a drop or a mid-drag move.
- Kubernetes backup CronJobs (`backup_cronjobs`) that are late now raise a warning or critical problem (`backup_warn_age` 26h, `backup_crit_age` 50h by default, at least the schedule's longest gap + 2h), so a late backup reaches the problems list, flashing and MQTT; these CronJobs no longer also raise the generic "no success" CronJob problem.
- Plugin lists no longer sit on shared lines: the checklist test takes the plugins from the registry, the README and AGENTS.md point at the generated index in docs/plugins.md, and the plugin-check import allow-list and the entry points in pyproject.toml are one sorted entry per line, so plugin pull requests stop conflicting.
- Updates, GitLab backend: releases are requested with the ETag, so an unchanged release is answered with 304 and no body.
- With `TTYWALL_ALLOW_EXEC=file` only `exec` sources declared in the bootstrap file run; one added in the web interface, by import or the API is refused, and a stored one with origin `ui` fails instead of running.
- Source `domains` warns on the registry statuses redemption period, pending delete and pending restore (with `warn_on_hold`), and source `checkmk` no longer lists the services of a host that is down or unreachable (option `hide_down_host_services`, on by default).
- Page bodies are drawn once per render pass for displays that differ only in header and footer (cheaper with several displays on one page).
- A page that shows only some sources is no longer drawn again when a different source changes and no header count moves, which saves renders on busy servers.
- The SSH viewer quits on Ctrl-C as well as `q`, in every keyboard mode.
- CI runs the README quick-start for real (Docker Compose, and `helm install` on a kind cluster, then a sign-in), and the fixture scrubber (`scripts/scrub-fixture.py`) now also checks and scrubs non-JSON recordings; binary files are refused. Browser tests: `TTYWALL_E2E_VIDEO=<dir>` records videos of the page editor's fast drag and resize test (opt-in, not in CI).
- The Webhooks page moved from the top menu into Settings (Settings > Webhooks, same features); the old `/webhooks` address redirects there.
- Built-in help, rest: the page editor has an "About this widget" panel (what it is, what it needs, its options, a small 40x12 preview), the display's `?` overlay also shows the web interface address, hand-written forms (Displays, Alerts, Settings) use the same info tips as the generated ones, and `scripts/plugin-check --all` checks that every page of the web interface has a help entry.
- The calendar source form shows each extra calendar's write-only address inside its row, and a stored address moves with its row when rows are reordered or removed.
- OpenID Connect users confirm a backup download or restore by signing in at the provider again (`prompt=login`, `max_age=0`, a fresh `auth_time` is checked; once, 5 minutes, tied to the session). Users signed in by the proxy header can no longer skip the password check: a local administrator has to do these actions.
- Display client: the pixel-box shadow now holds only the boxes (not a framebuffer-sized buffer, 4 to 8 MB less at 1920x1080), small picture updates (a ticking digit) are compressed better (about 15 to 20 % fewer bytes for a pixel clock with seconds), and the M8 memory and idle-traffic targets are restated with the measured floor in docs/architecture.md.
- Web interface: a new top bar with nine entries in two groups, the number of open problems, a warning chip for
  administrators, one account menu (password, theme, documentation, about, sign out) and a Menu button on phones.
  "Status" is now "Overview". Walls and Schedules are reached from Displays, Themes from Pages, History and About from
  Settings; every address stays the same.
- Web interface: one side menu for Displays (Displays, Add display, Walls, Schedules), Pages (Pages, Dashboards,
  Themes), Alerts and Settings (with History and About), instead of rows of links. Pages is its own entry with its
  own heading, menu and page help. On a phone a menu with more than four entries is a select. Every address stays the same.
- Settings is grouped (Server, Access, Integrations, Data, About). The long General section is split into General, Display defaults, Display connection (with the display certificate, moved from About) and Sign-in; the `/metrics` token and the MCP switch are under API tokens and the switch of the built-in `self` source is on its row under Sources. Each form has its own Save and shows unsaved changes. About is shorter: the log is open, the plugin list is folded.
- Web: the Overview page shows problems, sources, displays and MQTT as tiles that link to their pages, display rows with Open (the browser view, also for viewers), and links from each warning to its fix, including boxes that point at a missing source. It updates without moving the focus or scroll position. Warnings are now shown to administrators only. `/api/v1/state` adds `mqtt` and each display's `name`, `enabled` and `dashboard`.
- Weather pages: the moon's phase, lit share and rise and set times are now worked out from the real positions of sun and moon (the phase could be about a day off, rise and set about 15 minutes).
- "Add a source" has 21 groups under four headings (IT, Work, Home and world, Build your own) instead of 11: for
  example storage and backup, security, chat, energy, cameras, weather, transport and space. The menu shows a count
  per group, scrolls on its own and is a drop-down on a phone; the category filter of the Sources page and the plugin
  index in `docs/plugins.md` use the same groups. Plugin API 1.14 adds the new category keys; older ones stay valid.
- The README shows a handful of pictures and links to a new [gallery](docs/gallery.md) of all pages, boxes, themes, screensavers and the web interface; the docs pages of sources with a full-screen page show it at the top, and the pictures are smaller WebP files rendered from synthetic data.

### Fixed
- Camera MQTT select: a camera named `none` is offered as `none (<source>)`, so it no longer clashes with the clear option.
- Deleting a display drops its runtime state, provenance and metric series (including the key counter).
- Radar `detailed` map: the large lakes that OpenStreetMap stores as multipolygon relations (IJsselmeer, Markermeer and the like)
  were never drawn: the query asked for relations without their members. They are asked for with `out body geom` now (in a
  block of their own, so the ways do not grow); the cached extract is downloaded once more anyway (format 4).
- Uninstalling the display client now enables `getty@tty1` again when it was enabled before the install (the install turned it off and masked it, so the console had no login prompt after an uninstall). CI now runs the installer for real in a systemd container and on arm64.
- Metric series of SSH pty viewers are dropped when the session ends or the viewer key is deleted, and series and runtime state of displays removed outside the delete API (bootstrap file, `ttywall config delete`) are pruned (state after one hour missing).
- The `homeassistant` source captions a camera shown on a page that has no registry entry with its friendly name (read from that entity's state), instead of the entity id.
- Page editor: picking or dragging a box no longer resizes the preview under the pointer (the Collapse choice kept re-wrapping the box tools), so the dragged box and placeholder stay in step with the page.
- Source `domains`: the nameserver baseline now survives a restart of ttywall (a change made while it was down is reported), and RDAP requests identify themselves as `ttywall/<version>`. Plugin API 1.6 adds `ctx.load_state()` / `ctx.save_state()`.
- The grace before a display missing from the config loses its runtime state now survives a server restart, and the runtime state of a disabled display settings object is kept.
- A viewer key deleted with the CLI now also ends its attached SSH pty session (the server notices within 2 s), like deleting it in the web interface.
- The friendly name of a Home Assistant camera without a registry entry is now re-read every 10 minutes, so a rename shows without restarting the plugin.
- Camera pictures of a Home Assistant camera no longer wait for the friendly-name lookup (it runs in the background), and that state answer is read with a size cap.
- Display settings deep link: the display id from the URL is matched against the table rows instead of being put into a CSS selector, and a malformed link opens nothing.
- `icinga`: a host that is down no longer makes the source fail with "unexpected answer from Icinga (KeyError)". The host query asked for `host_name`, which only services have, and Icinga 2 answers that with an error row per host. An error row now reports Icinga's reason.
- Page editor: selecting a note box showed its form under the preview and shrank the preview to a few pixels. The box tools now have a fixed height on wide screens (the form scrolls inside it), so the preview keeps its size under every box kind.
- The icinga source tries the event stream again at each resync after Icinga refused it (403/404), so granting `events/*` needs no restart; it logs once when the stream works again.
- The camera page editor dims the preview's placeholder tiles while a camera box is dragged, resized, or dropped in from Available cameras, and keeps them dimmed after a change until the preview for the new layout is drawn, so they never show a stale position.
- On a phone, the filters of the lists in the web interface (text filter, "Not used" pages) now hide the cards they leave out; before, every card stayed on screen.
- Kubernetes node tables (`nodes`, `node_usage`): the AGE column keeps five cells, so a node of 1000 days or more shows `1400d` instead of `14…` on boxes of 80-120 columns.
- Kubernetes unhealthy pods table (`pods_unhealthy`): the AGE column keeps five cells, so a pod of 1000 days or more shows `1400d` instead of `14…` on narrow boxes.
- Studio clock: the key hint bar is drawn on the picture (it was left out), honouring the keyboard setting `hints` (always, auto, off).
- Alerts page: the Rules tab hint is shorter again, which fixes the browser test text budget.
- Display client: when the client restarts while the screen is off (an upgrade, or after `b`), the monitor goes back to sleep instead of staying lit and black.
- Page editor tests: the corner-resize drag test waits for the boxes to come to rest and runs with "Float boxes up" off, and every handle is checked at both screen sizes (the editor itself resized correctly).
- A Wi-Fi password typed for a `qr` box before the page's first save now follows a change of the page name, and the editor preview draws the code with it (the value never reaches the browser outside the picture).
- GitHub source: the web interface refuses, when saving, more search requests a minute than GitHub allows without a token (8), instead of failing at the first poll.
- Self source: values of an EMQX node that left the cluster are dropped, and the message-rate samples are cleared on reconnect, so no departed node counts and no wrong message rate shows (part of #540).
- Page editor: the options form of the timeline widget keeps sources given as `{source, label}` (they showed as `[object Object]` and were lost on the first edit); they are one JSON line each in the sources field.
- A master key in standard base64 (as `openssl rand -base64 32` makes it) no longer logs a Python FutureWarning at start.
- The weatherflow plugin no longer reports a healthy station as having every sensor failed: a sensor flag in the station's status counts only when the latest observation has no value for that sensor, and undocumented status bits are shown raw in the station widget instead of raising problems.
- Schedules timeline: the red "now" marker no longer blocks a click on the schedule window under it (on the Schedules page and in a display's settings), and the browser test for it no longer fails between 12:00 and 13:30 UTC.
- Protect cameras: a camera page no longer shows "Protect answered HTTP 500" when it opens; snapshots go to the console one at a time and a 500 is retried once.
- The example page "example-weather-wall" can be saved in the page editor again (its grid is 48x27 instead of 192x54).
- Weather scene: the picture is no longer covered by the key bar, and the windsock is drawn from the side, stays above the text under it and bobs gently instead of pulsing.
- weatherflow: after a start the cloud backfill now also fills the hourly rows missing in the last 24 hours (without counting rain, lightning or high and low twice), and in `api`/`both` mode the cloud station's position gives the sun facts when `latitude` and `longitude` are empty (memory only).
- weatherflow: with the `timezone` option empty, the Tempest cloud station's time zone is used (modes `api` and `both`), so sunrise, sunset, the hourly rows and the day's totals follow local time in a container running in UTC.
- Display client: after a server restart the client is back within the 10 s target. The wait between attempts is capped at 5 s (1, 2, 3, 5) and the client probes the server's TCP port once a second during the wait, retrying at once when it answers again after being closed.
- Display client: Scroll Lock (or anything else that stops the console's output) no longer freezes the picture; the client's restart of the output had no effect on a stop made by a key, and a write to a stopped console waited without limit.
- The Displays page no longer answers with an error when a connected display reports network checks without a link or a time source.
- The links under "used by" (the "Source in use" dialog and the missing sources on the About page) no longer leave the Home Assistant ingress path or a reverse proxy sub-path.
- Graphics pages and picture boxes no longer keep blocks of an earlier picture where the old and the new colour are close.
- Satellites page: the label of the next pass is no longer cut off by the notice "Nothing above the horizon".
- The display settings say what really keeps a screensaver away (a problem, a message, the keyboard in use, the display being busy) instead of always naming a problem (#793).

### Security
- mDNS: the server's responder binds to the mDNS group instead of every address, and `ttywall-tty --discover` no longer binds explicitly to all interfaces (code scanning alerts 38 and 39).
- SSH viewer: every viewer key now has a keyboard mode (`off` = view only, `navigate`, `operate`), checked at each key press with the same modes as display keyboards. Before, any viewer key could change pages and acknowledge all problems. New keys and keys that existed before are view only until an administrator sets a mode (Settings > SSH viewer keys, `ttywall config viewer-key set-keyboard NAME MODE`, or `PATCH /api/v1/viewer-keys/{id}`).
- Configuration values and console font names are checked in linear time (no slow regular expressions on long input), and the font preview only ever reads the bundled font directory.
- Template widget: splitting the template text into placeholders no longer slows down quadratically on text with many `{{` and no `}}` (code scanning alert py/polynomial-redos).
- The UDP relay binds its multicast sockets to the group address (IPv6: on one interface) instead of every address of the host.
- The UDP relay refuses a non-multicast address for a multicast socket and binds the parsed group address.
- A redirect loop, a bad redirect, a connection timeout or an unreadable answer no longer puts the request address into a source's error message, where it could show the place (`weather`: Open-Meteo, air quality, NWS), the login or session (`synology`) or a password placed in a camera address (`camera`).
- The fake MET Norway server in the tests redirects to a fixed address instead of the request's own one (code scanning alert 41).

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

[Unreleased]: https://github.com/mzac/ttywall/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/mzac/ttywall/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/mzac/ttywall/compare/v0.2.0...v1.0.0
[0.2.0]: https://github.com/mzac/ttywall/releases/tag/v0.2.0
