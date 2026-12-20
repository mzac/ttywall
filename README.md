<p align="center">
  <img src="docs/images/logo.svg" width="96" alt="">
</p>

<h1 align="center">ttywall</h1>

<p align="center">
  <b>A text-mode status wall for your home lab, on any spare screen.</b><br>
  Kubernetes, monitoring, network and Home Assistant on one full-screen text dashboard. Boxes flash when something breaks.
</p>

<p align="center">
  <a href="#quick-start"><img src="https://img.shields.io/badge/self--hosted-yes-2ea44f?logo=homeassistantcommunitystore&logoColor=white" alt="Self-hosted"></a>
  <img src="https://img.shields.io/badge/privacy-no%20cloud%20%C2%B7%20no%20telemetry-2ea44f" alt="Privacy: no cloud, no telemetry">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license"></a>
  <br>
  <a href="#quick-start"><img src="https://img.shields.io/badge/docker-one%20container-2496ED?logo=docker&logoColor=white" alt="Docker: one container"></a>
  <a href="charts/ttywall"><img src="https://img.shields.io/badge/helm-chart-0F1689?logo=helm&logoColor=white" alt="Helm chart"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-app%20%C2%B7%20MQTT-41BDF5?logo=homeassistant&logoColor=white" alt="Home Assistant app and MQTT">
  <img src="https://img.shields.io/badge/client-Raspberry%20Pi%20%C2%B7%20any%20Linux%20console-C51A4A?logo=raspberrypi&logoColor=white" alt="Client: Raspberry Pi or any Linux console">
  <img src="https://img.shields.io/badge/python-3.13%2B-3776AB?logo=python&logoColor=white" alt="Python 3.13+">
</p>

<p align="center">
  <b>No browser, no desktop, no load on the display.</b> The server collects and renders everything; the screen
  side is a Raspberry Pi (or a mini PC, or an old laptop) that only writes the bytes it receives to its text console.
</p>

## Screenshots

All screenshots come from a throwaway instance with synthetic data (`scripts/screenshots.py`).

<p align="center"><img src="docs/images/dashboard-overview.png" alt="The overview page as a 160x45 display shows it"><br>
<sub>The overview page as a 160&times;45 display shows it (Displays &gt; Live view). A critical alert, warnings, and a stale source.</sub></p>

<p align="center">
  <img src="docs/images/dashboard-infrastructure.png" width="49%" alt="Infrastructure page: tables, tiles, meters">
  <img src="docs/images/dashboard-alerts-amber.png" width="49%" alt="Alerts page in the amber monochrome theme">
</p>

<p align="center"><img src="docs/images/page-editor.png" width="90%" alt="Page editor with server-rendered preview"></p>

<p align="center">
  <img src="docs/images/sources.png" width="33%" alt="Sources list with a stale source">
  <img src="docs/images/displays.png" width="64%" alt="A connected display with its health">
</p>

<p align="center">
  <img src="docs/images/source-add.png" width="25.5%" alt="Adding a PromQL source">
  <img src="docs/images/settings.png" width="72%" alt="Settings, MQTT tab">
</p>

Displays in the optional graphics mode (framebuffer, no X11) can also show pictures: an ADS-B radar, live camera
pages, a studio clock and a time-series graph (`scripts/gfx-screenshots.py`; made-up flights, CC0 photos, see [credits](docs/images/CREDITS.md)).

<p align="center">
  <img src="docs/images/radar.png" width="49%" alt="ADS-B radar page in graphics mode: the atc look with a map, aircraft squares with data blocks, history dots and a flight list">
  <img src="docs/images/cameras.jpg" width="49%" alt="Camera page in graphics mode: four cameras in a 2x2 grid">
</p>
<p align="center">
  <img src="docs/images/studio-clock.png" width="72%" alt="Studio clock page in graphics mode: blue segment digits, a red seconds ring, AM / PM, the date and time zone, two world clocks and an NTP LOCK lamp">
</p>
<p align="center">
  <img src="docs/images/internet-graph.png" width="72%" alt="Internet page in graphics mode: the WAN address, big current download, upload, latency and 24 hour volume, a mirrored download and upload area graph with 5-minute averages and peaks, and a latency strip with packet-loss ticks">
</p>

---

## Why

- **A wall display that is just text.** The Linux console on a Raspberry Pi draws a 240&times;67 character grid at
  1080p with no desktop, no browser and no GPU work. It boots straight to the dashboard and stays readable
  from across the room.
- **Problems first.** Everything is reduced to *ok / warn / crit / stale*. The problem list is always top left,
  a box's border shows its state, and critical problems flash (at most once a second) until someone
  acknowledges them. Colour is never the only signal: the words CRIT, STALE and ack are always on screen.
- **All the work happens on the server.** Collecting, rendering and diffing run in one container. The display
  gets only the characters that changed: a few bytes a second when idle, a few hundred while something flashes.
- **The screen says when it is lying.** If the server stops talking, the display client draws its own
  *DISCONNECTED since HH:MM* screen within 10 seconds, so a frozen "all green" can never stay on the wall.
- **Read-only towards your systems.** Plugins only read. ttywall never acknowledges, restarts or changes
  anything in Kubernetes, Icinga, UniFi or Home Assistant.
- **Nothing phones home.** No cloud service, account or telemetry.

## Features

Built and tested:

- **Cell-grid renderer** with per-display frame diffing, 16-colour Linux console and xterm profiles, ASCII
  fallbacks for missing glyphs, and layouts that reflow from 80&times;24 up to 320&times;90.
- **Problem model**: acknowledge (one problem or all), timed mute, acknowledgements that end when a problem
  clears or gets worse, user rules (ignore, cap, raise, rename, "must last 5 minutes"), and alert behaviour per
  severity (flash until acknowledged, calm to solid after N minutes, whole-screen signal, flash rate), with
  overrides per source and per display.
- **Display client** (`client/ttywall-tty`): one Python file, standard library only, runs as a systemd service on
  tty1. It connects over TLS with a pinned certificate, pairs with a code you approve in the web interface, and keeps
  an API key (stored hashed on the server). Watchdog, local DISCONNECTED screen, automatic reconnect, screen blanking
  and console font (`setfont`) on command, and it reports the Pi's temperature and under-voltage. One generated
  installer script sets the device up and undoes it.
- **Web interface** (server-rendered, no front-end build, works on a phone): sign-in with local users (first run
  `admin` / `admin`, then a forced password change), Status, Problems with acknowledge and mute, and configuration of
  everything:
  - **Sources** with forms generated from each plugin's schema, write-only secrets and a Test button;
  - **Displays**: pairing, assignment, rename, identify, key rotation and revocation, and a live text mirror;
  - **Dashboards and pages** with a page editor and a server-rendered preview at any screen size, page rotation
    with dwell times that pauses on a page holding an unacknowledged critical problem;
  - **Themes**: six built in (dark, light, high contrast, amber, green, colour-blind) and your own 16-colour palettes;
  - **Schedules** (screen off at night, another dashboard on weekends) with a clear precedence rule: a schedule acts
    at its start and end, in between the latest command wins;
  - **Alerts and rules**, **MQTT**, **Users** and roles, **History** with revert, **YAML export and import** with a
    dry-run diff, and **Backup and restore**.
- **Settings store**: one SQLite database for settings, users, displays and runtime state; secrets encrypted with
  AES-256-GCM; an optional YAML bootstrap file whose objects win and are locked; `ttywall config`, `ttywall users
  reset-password`, `ttywall secrets rekey` and `ttywall backup` on the command line.
- **Backup and restore**: manual and daily backups with retention, download, restore from an upload or the command
  line (checked before anything is touched, rolled back on failure), a backup before every database migration, and
  an optional passphrase that also wraps the master key. A backup without the key contains no credential in clear.
- **Source plugins** (all read-only, tested against fake servers):
  [Home Assistant](docs/plugins/homeassistant.md), [Kubernetes](docs/plugins/kubernetes.md),
  [Icinga 2](docs/plugins/icinga.md), [Checkmk](docs/plugins/checkmk.md), [UniFi](docs/plugins/unifi.md), [LibreNMS](docs/plugins/librenms.md), [Zabbix](docs/plugins/zabbix.md), [Alerts (Prometheus / Alertmanager)](docs/plugins/alerts.md),
  [PromQL](docs/plugins/promql.md), [HTTP JSON](docs/plugins/http_json.md), [HTTP snapshot](docs/plugins/http_snapshot.md) and [Command (exec, off by default)](docs/plugins/exec.md) for your own scripts and services ([snapshot schema](docs/snapshot.schema.json)),
  [AdGuard Home](docs/plugins/adguard.md), [Pi-hole](docs/plugins/pihole.md), [NUT (UPS)](docs/plugins/nut.md),
  [Uptime Kuma](docs/plugins/kuma.md), [Gatus](docs/plugins/gatus.md), [Healthchecks](docs/plugins/healthchecks.md),
  [Cloudflare](docs/plugins/cloudflare.md) (zones, edge certificates, tunnels, DNS records),
  [Syncthing](docs/plugins/syncthing.md), [Netdata](docs/plugins/netdata.md), [Glances](docs/plugins/glances.md), [MikroTik RouterOS](docs/plugins/mikrotik.md), [Speedtest Tracker](docs/plugins/speedtest.md),
  [3D printer](docs/plugins/printer3d.md),
  [DNS probes](docs/plugins/dns.md), [Ping](docs/plugins/ping.md), [NTP](docs/plugins/ntp.md), [MQTT topics](docs/plugins/mqtt_topic.md), [Status pages](docs/plugins/statuspage.md) (Atlassian Statuspage of the SaaS you depend on), [GitHub](docs/plugins/github.md) (issues, pull requests, Actions), [GitLab](docs/plugins/gitlab.md) (issues, incidents, merge requests, pipelines), [CrowdSec](docs/plugins/crowdsec.md) (decisions and alerts), [Loki](docs/plugins/logql.md) (LogQL counts, log tail, ruler alerts), [Jira](docs/plugins/jira.md) (JQL queues, JSM SLA), [PagerDuty](docs/plugins/pagerduty.md) (incidents, on call), [BGP](docs/plugins/bgp.md) (your prefixes: RIPEstat visibility, origin, RPKI), [Domain expiry](docs/plugins/domains.md), [End of life](docs/plugins/endoflife.md), [Calendar](docs/plugins/calendar.md) (ICS feeds: agenda, next, today), [Hazards](docs/plugins/hazards.md) (earthquakes near you, space weather), [WeatherFlow Tempest](docs/plugins/weatherflow.md) (local UDP broadcasts), [Weather](docs/plugins/weather.md) (Open-Meteo, NWS alerts), [Security advisories](docs/plugins/advisories.md) (CISA KEV, GitHub), [Updates](docs/plugins/updates.md) (What's Up Docker, GitHub releases), [display health](docs/plugins/displays.md), [ttywall health](docs/plugins/self.md) (collector table), [Clock](docs/plugins/clock.md), [Timers and countdowns](docs/plugins/timer.md) (Home Assistant can start them),
  [Camera pictures](docs/plugins/camera.md) (snapshot URL or RTSP) and [UniFi Protect](docs/plugins/protect.md) for camera pages on graphics displays,
  [Tailscale](docs/plugins/tailscale.md) and [Talos](docs/plugins/talos.md) (`talosctl` with a fixed read-only
  allow-list), plus a plugin template, `scripts/plugin-check` and an author guide ([docs/plugins.md](docs/plugins.md),
  [AGENTS.md](AGENTS.md)).
- **Home Assistant control over MQTT discovery**: problem counts, a *problem* binary sensor for automations,
  acknowledge-all, mute and flashing on/off, and per display: screen on/off, dashboard, page, theme, page rotation,
  schedules on/off, next page, identify.
- **Monitoring of itself**: `/metrics` for Prometheus, health probes, and a read-only state API behind sign-in
  (`/api/v1/state`; every route is listed in [docs/api.md](docs/api.md)).
- **Inbound webhooks:** secret URLs that let Protect, Frigate, Alertmanager, Grafana, Uptime Kuma or a script change what the displays show, with match rules on the JSON body, `for:` to return afterwards, optional HMAC signature and address allow-list ([docs/webhooks.md](docs/webhooks.md)).
- **Optional graphics pages** (a display setting, text stays the default): the ADS-B radar can be drawn as pixels (rotating beam,
  phosphor afterglow, blips, data blocks) on displays with a framebuffer; the server renders and streams changed rectangles
  (about 450 kB/s at 15 fps, capped per display), the client stays one stdlib-only file, and every other viewer shows the
  page's text layout. A full-screen **studio clock** (ring of LED ticks, segment digits, zones, indicator lamps fed by any source,
  colours per part) is a graphics page too, at a few kB/s ([docs](docs/display-device.md)).
- **Optional screensavers** (a display setting, off by default): digital rain or a starfield after a quiet time, or on a schedule or
  by MQTT; drawn by the server as ordinary text frames at a few frames per second and a byte cap, ended at once by a problem, a
  message or a key ([docs](docs/screensavers.md)).
- **One image, three ways to run it** (amd64 and arm64): a Home Assistant app (sign-in through Home Assistant,
  MQTT broker taken from the Supervisor), Docker Compose, and Kubernetes (Helm chart and plain manifests). The image
  starts as root only to fix the ownership of `/data` and then runs as uid 10001; it also runs non-root with a
  read-only root file system.

Not built yet (see the [architecture](docs/architecture.md), section 9):

- **Sign-in options**: OIDC and a trusted reverse-proxy header (M13).
- **Release work**: signed images, signed installer, `SECURITY.md` (M13).
- **More source plugins**: Proxmox, Longhorn, Argo CD, certificates, Docker, TrueNAS, Frigate, ADS-B, SNMP,
  ticketing (ServiceNow) and [many more in the issues](https://github.com/mzac/ttywall/issues?q=is%3Aissue+is%3Aopen+label%3Aplugins);
  external plugin types `exec` and `http_snapshot`.

## Quick start

Every release publishes the image `ghcr.io/mzac/ttywall` for amd64 and arm64 (tags `X.Y.Z`, `X.Y`, `latest`;
`edge` follows `main`). The display client's installer is on the [releases page](https://github.com/mzac/ttywall/releases)
and is also served by your server.

### Docker Compose

```bash
mkdir ttywall && cd ttywall
curl -fsSLO https://raw.githubusercontent.com/mzac/ttywall/main/compose.yml
export TTYWALL_SECRET_KEY=$(openssl rand -base64 32)      # master key for stored secrets; keep a copy outside the volume
export TTYWALL_ADMIN_PASSWORD='choose at least 10 characters'
docker compose up -d
```

Open http://127.0.0.1:8080 and sign in as `admin` with that password. Add sources under **Sources** and displays
under **Displays**. Displays connect to `https://<this host>:8443`; both ports are bound to 127.0.0.1 until you set
`TTYWALL_DISPLAY_BIND=0.0.0.0`. Without `TTYWALL_ADMIN_PASSWORD` the first sign-in is `admin` / `admin` and must be
changed at once. Details: [docs/docker.md](docs/docker.md).

### Home Assistant app

[![Open your Home Assistant instance and install the ttywall app (adds the repository if needed).](https://my.home-assistant.io/badges/supervisor_app.svg)](https://my.home-assistant.io/redirect/supervisor_app/?app=3f6e2cf8_ttywall&repository_url=https%3A%2F%2Fgithub.com%2Fmzac%2Fha-apps)

Or add the app repository `https://github.com/mzac/ha-apps` under **Settings > Apps > App store > Repositories**,
install **ttywall** and open it from the sidebar (you are signed in with your Home Assistant account). The app entry's
source is [`deploy/homeassistant/ttywall`](deploy/homeassistant/ttywall). Displays connect to
port 8443 of the Home Assistant host. Details: [docs/home-assistant.md](docs/home-assistant.md).

### Kubernetes

```bash
kubectl create namespace ttywall
kubectl -n ttywall create secret generic ttywall-key   --from-literal=key="$(openssl rand -base64 32)"
kubectl -n ttywall create secret generic ttywall-admin --from-literal=password='choose at least 10 characters'
helm install ttywall oci://ghcr.io/mzac/charts/ttywall --version X.Y.Z -n ttywall \
  --set secretKey.existingSecret=ttywall-key --set adminPasswordSecret.existingSecret=ttywall-admin
```

`X.Y.Z` is a [release](https://github.com/mzac/ttywall/releases) (chart and image share the version). From a clone,
`helm install ttywall charts/ttywall ...` installs the chart of that checkout.

One replica, a PVC for `/data`, a read-only ClusterRole with no access to Secrets, Pod Security `restricted`.
Plain manifests are in [deploy/kubernetes](deploy/kubernetes). Details: [docs/kubernetes.md](docs/kubernetes.md).

### A display (Raspberry Pi or any Linux console)

On the device, as root (the exact commands, with your server's address and certificate pin filled in, are on the
**Displays** page):

    curl -fsSLk -o ttywall-client-install.sh https://SERVER:8443/client/install.sh
    sh ttywall-client-install.sh --server https://SERVER:8443 --pin sha256:...

Open a pairing window under **Displays**; the screen shows a code, approve it there. The installer sets up the
console, font, a tty1 service, blanking and a quiet, low-write system; `--uninstall` restores every file it changed.
Details: [docs/display-device.md](docs/display-device.md).

One Raspberry Pi 4 can also run the server and the display together; measured load and what to expect are in
[docs/display-device.md](docs/display-device.md#server-and-display-on-the-same-machine).

### From source, for development

You need Python 3.13 or newer (the image and CI use 3.15).

```bash
python3 -m venv .venv && .venv/bin/pip install -e . pytest pytest-asyncio
scripts/dev.sh run        # server with demo data: web 127.0.0.1:18080, displays (TLS) 127.0.0.1:18443, data in .dev/data
scripts/dev.sh view       # in another terminal: watch the display stream (q quits)
scripts/dev.sh test       # the test suite
```

The first sign-in is `admin` / `admin` (the login page offers to fill it in) and forces a new password. While the
default password is unchanged, sign-in works only when the page is opened by IP address or as `localhost`
(protection against DNS rebinding; `TTYWALL_ALLOWED_HOSTS` lists host names to allow). Locked out later:
`ttywall users reset-password <name>` on the server; `ttywall users add <name> --role admin` creates a user. More commands are in [CLAUDE.md](CLAUDE.md) ("Commands").

## How it works

<p align="center"><img src="docs/images/how-it-works.svg" alt="Sources feed plugins in the ttywall server; the store and renderer send only changed cells to the display; MQTT links to Home Assistant"></p>

Each plugin publishes items with a severity. The store turns them into problems, applies your rules and
acknowledgements, and wakes the renderer. The renderer draws each display's page into a grid of character
cells, compares it with what that display already shows, and sends only the changed cells. Flashing is the
server redrawing a box's corners and title once a second, because the Linux console cannot blink.

Read more in [docs/architecture.md](docs/architecture.md). The display protocol is in [docs/wire.md](docs/wire.md).

## Home Assistant

ttywall shows up in Home Assistant through MQTT discovery, with no YAML:

| Entity | Use it for |
|---|---|
| **Problem** (binary sensor) | Turn a desk light red, send a notification |
| **Problems**, **Critical problems**, **Warnings**, **Top problem** (sensors) | Dashboards, conditions |
| **Acknowledge all** (button), **Mute** (switch) | A Zigbee button on the desk |
| **Flashing** (switch) | Calm the wall during a meeting |
| Per display: **Screen**, **Rotate pages**, **Schedules** (switches), **Dashboard**, **Page**, **Theme** (selects), **Next page**, **Identify** (buttons) | Screen off when the office is empty, another dashboard at night |

Example automations are in [examples/ha-automations.yaml](examples/ha-automations.yaml).

## What's tested

About 850 pytest tests, no hardware needed:

- **Golden frames** at 80&times;24, 160&times;45 and 240&times;67, and a small terminal model that replays the
  emitted bytes and checks they produce exactly the intended screen.
- **Byte budgets**: an idle screen sends under 100 B/s, and a flash phase change at 240&times;67 is about 200 bytes.
- **The display client against the real server** on ptys: pairing, pinning, a changed certificate refused before the
  key is sent, key rotation and revocation, watchdog and DISCONNECTED, malformed WebSocket frames, font changes and
  reflow, theme palettes on both terminal profiles, two displays with different dashboards and sizes.
- **The installer** under a fake root: a second run changes nothing, uninstall restores every file byte for byte.
- **The web interface**: every route refused without sign-in, CSRF and cross-site checks, DNS-rebinding guard,
  throttling, roles, an automated walk that no answer contains a secret, and browser tests (Playwright and
  Chromium) of every page at desktop and phone size.
- **Schedules** with an injectable clock: precedence, midnight crossing, restarts in the middle of a window.
- **Backup and restore**: backup, new instance, restore, with and without the key; damaged, truncated and newer
  archives refused with nothing touched; no credential in clear in a key-less archive.
- **Source plugins** against fake servers for each of the seven services, including that they only read, that wrong
  credentials show "auth failed" without the secret in the log, and that escape sequences from a source reach the
  screen only as printable text.
- **Deployment**: the Helm chart's RBAC stays read-only, the app entry matches its linters, every CI action is pinned.
- **MQTT** topic and payload generation, plus a broker integration test.

## Designing pages with an AI agent

Drag boxes in the page editor, or let an AI agent of your choice do the first draft: give it a **read-only API
token** and your exported configuration, and it can see which widgets your sources offer and what they actually
report, then write a whole dashboard as one YAML file. You check the dry-run diff in Settings > Import and export
and press Import; every import can be reverted from History. The agent never needs an admin token or a secret.
Steps and a ready-to-paste prompt: [docs/ai-agents.md](docs/ai-agents.md).

## Limits (by design)

- **Not an alerting system.** It sends no notifications and has no escalation. Home Assistant can notify from
  the *Problem* sensor.
- **Not a time-series store.** Sparklines come from a few hours kept in memory.
- **16 colours and one console font** on the Linux console, so the layouts are designed for that.
- **Shows what your systems already know.** Where Icinga, LibreNMS or Prometheus already check something,
  ttywall shows their verdict instead of checking again.

## Docs

[Architecture](docs/architecture.md) · [Docker](docs/docker.md) · [Home Assistant app](docs/home-assistant.md) · [Kubernetes](docs/kubernetes.md) · [Security](docs/security.md) · [Display devices](docs/display-device.md) · [Example dashboards](docs/examples.md) · [Pages with an AI agent](docs/ai-agents.md) · [Source plugins](docs/plugins/) · [Writing plugins](docs/plugins.md) · [Inbound webhooks](docs/webhooks.md) · [Display protocol](docs/wire.md) · [Module interfaces](docs/INTERFACES.md) · [Changelog](CHANGELOG.md) · [Development](CLAUDE.md)

## Contributing

Bug reports, plugin ideas and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Questions go to
[Discussions](https://github.com/mzac/ttywall/discussions); security problems to [SECURITY.md](SECURITY.md), never to a
public issue.

## License

[MIT](LICENSE)
