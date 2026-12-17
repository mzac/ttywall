<p align="center">
  <img src="docs/images/logo.svg" width="96" alt="">
</p>

<h1 align="center">ttywall</h1>

<p align="center">
  <b>A text-mode status wall for your home lab, on any spare screen.</b><br>
  Kubernetes, monitoring, network and Home Assistant on one full-screen text dashboard. Boxes flash when something breaks.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/status-early%20development-orange" alt="Status: early development">
  <a href="#quick-start"><img src="https://img.shields.io/badge/self--hosted-yes-2ea44f?logo=homeassistantcommunitystore&logoColor=white" alt="Self-hosted"></a>
  <img src="https://img.shields.io/badge/privacy-no%20cloud%20%C2%B7%20no%20telemetry-2ea44f" alt="Privacy: no cloud, no telemetry">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license"></a>
  <br>
  <a href="#quick-start"><img src="https://img.shields.io/badge/docker-one%20container-2496ED?logo=docker&logoColor=white" alt="Docker: one container"></a>
  <a href="charts/ttywall"><img src="https://img.shields.io/badge/helm-chart-0F1689?logo=helm&logoColor=white" alt="Helm chart"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-app%20%C2%B7%20MQTT-41BDF5?logo=homeassistant&logoColor=white" alt="Home Assistant app and MQTT">
  <img src="https://img.shields.io/badge/client-Raspberry%20Pi%20%C2%B7%20any%20Linux%20console-C51A4A?logo=raspberrypi&logoColor=white" alt="Client: Raspberry Pi or any Linux console">
  <img src="https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white" alt="Python 3.13">
</p>

<p align="center">
  <b>No browser, no desktop, no load on the display.</b> The server collects and renders everything; the screen
  side is a Raspberry Pi (or a mini PC, or an old laptop) that only writes the bytes it receives to its text console.
</p>

```
 TTYWALL  page 1/2 OVERVIEW      Thu 2026-12-17   00:19:37       CRIT 1   WARN 1   UNKNOWN 0   ACKED 0   OK 1
╔═ PROBLEMS ═══════════════════════════════════════════════════ 1 crit ═╗┌─ clock clock ──────────────── ok ─┐
║SEV   SOURCE    OBJECT        AGE  DETAIL                              ║│                                   │
║CRIT  selftest  Demo disk     15s  volume 98% full                     ║│             00:19:37              │
║WARN  selftest  Demo flapper   3s  latency high                        ║│        Thursday 2026-12-17        │
║                                                                       ║│                UTC                │
║                                                                       ║└───────────────────────────────────┘
║                                                                       ║╔═ selftest summary ═══════ 1 crit ═╗
║                                                                       ║║CRIT                               ║
║                                                                       ║║crit 1  warn 1  unknown 0  info 0  ║
║                                                                       ║║fresh 1s ago                       ║
╚═══════════════════════════════════════════════════════════════════════╝╚═══════════════════════════════════╝
 ALERT  display view (110x26)   connected 00:00:02   screen on   flash on   sources 2/2 fresh
```
<p align="center"><sub>A real frame from today's build, with the built-in demo source, shortened. The target layout for a 1080p screen (240&times;67 cells) is in <a href="docs/architecture.md#7-layout-proposal-240-x-67-terminus-8x16">docs/architecture.md</a>.</sub></p>

> [!NOTE]
> **ttywall is in early development.** The rendering engine, transport, Home Assistant MQTT control and the
> display client work and are tested; the source plugins for real systems, the web interface and the
> Home Assistant app are being built. See [Status](#status). Not ready for daily use yet.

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

Built and tested today:

- **Cell-grid renderer** with per-display frame diffing, 16-colour Linux console and xterm profiles, ASCII
  fallbacks for missing glyphs, and layouts that reflow from 80&times;24 up to 320&times;90.
- **Problem model**: acknowledge (one problem or all), timed mute, acknowledgements that end when a problem
  clears or gets worse, user rules (ignore, cap, raise, rename, "must last 5 minutes").
- **Display client** (`client/ttywall-tty`): one Python file, standard library only, runs as a systemd service on
  tty1. It connects over TLS with a pinned certificate, pairs with a code you approve in the web interface, and keeps
  an API key (stored hashed on the server). Watchdog, local DISCONNECTED screen, automatic reconnect, screen blanking
  on command, and it reports the Pi's temperature and under-voltage. One generated installer script sets the device up.
- **Home Assistant control over MQTT discovery**: problem counts, a *problem* binary sensor for automations,
  acknowledge-all and mute, and per display: screen on/off, page select, next page, identify.
- **Monitoring of itself**: `/metrics` for Prometheus, health probes, and a read-only state API behind the web interface sign-in (`/api/v1/state`).
- **One container** for Docker or Kubernetes: non-root, read-only root filesystem, Helm chart with a
  read-only ClusterRole.

On the way (see the [architecture](docs/architecture.md)):

- **Source plugins**: Kubernetes, Talos, Icinga, LibreNMS, UniFi, Tailscale and Home Assistant first, then
  Prometheus alerts, Proxmox, Longhorn, Argo CD, certificates and UPS, then common home-lab services such as
  AdGuard Home, Pi-hole, Docker, TrueNAS, Netdata and Frigate.
- **Home Assistant sensors on screen**: label entities `ttywall` in Home Assistant and they appear in boxes
  grouped by area, with sparklines, weather, climate and energy widgets.
- **A web interface** to configure everything: sources, dashboards per display, page rotation, colours, fonts,
  schedules and alert behaviour, with sign-in, backups and API keys for display clients.
- **Runs three ways**: as a Home Assistant app, a Docker container or on Kubernetes.

## Status

| Area | State |
|---|---|
| Renderer, layout, problem model | ✅ built, golden-frame tests |
| Display transport and client, DISCONNECTED handling | ✅ built, tested against Docker; real Pi bring-up next |
| Home Assistant MQTT discovery and control | ✅ built, tested against Mosquitto |
| Docker image, compose, Helm chart | ✅ built; Kubernetes deployment not yet tried |
| Source plugins (Kubernetes, Icinga, UniFi, …) | 🚧 next |
| Web interface, sign-in, API keys for clients, backups | 🚧 being designed |
| Home Assistant app | 🚧 being designed |
| Dashboards per client, themes, fonts, schedules | 🚧 being designed |

## Quick start

Today ttywall runs from source with demo data. You need Docker and Python 3.13.

```bash
git clone https://github.com/mzac/ttywall && cd ttywall
python3 -m venv .venv && .venv/bin/pip install -e . pytest pytest-asyncio
scripts/dev.sh run        # server: web 127.0.0.1:18080, displays (TLS) 127.0.0.1:18443, data in .dev/data
scripts/dev.sh view       # in another terminal: watch the display stream (the client in --view mode)
```

<details>
<summary><b>Docker Compose (with an MQTT broker)</b></summary>

```bash
scripts/dev.sh docker-build
scripts/dev.sh up         # ttywall + Mosquitto
scripts/dev.sh view
scripts/dev.sh down
```

The HTTP endpoints (`/livez`, `/readyz`, `/metrics`) and the web interface are on http://127.0.0.1:18080. First run: sign in as `admin` / `admin` (the login page offers to fill it in) and choose a new password; or set `TTYWALL_ADMIN_PASSWORD[_FILE]`.
</details>

<details>
<summary><b>Raspberry Pi display</b></summary>

See [docs/display-device.md](docs/display-device.md). On the device, as root:

    curl -fsSk https://SERVER:8443/client/install.sh -o install.sh
    sh install.sh --server https://SERVER:8443 --pin sha256:...

The pin is on the web interface's About page. The screen then shows a code; approve it under Displays. The installer
(also a release asset, `scripts/build-installer.py`) sets up the console, font, tty1 service, blanking and a quiet,
low-write system, and `--uninstall` restores every file it changed.
</details>

<details>
<summary><b>Kubernetes</b></summary>

A Helm chart is in [charts/ttywall](charts/ttywall). It runs one replica with a read-only ClusterRole
(no access to Secrets) under the `restricted` Pod Security profile. Not yet tested on a real cluster.
</details>

## How it works

```
 sources                         ttywall server (one container)                       display
 Kubernetes ─watch─┐        ┌───────────┐   ┌──────────────┐   ┌────────────┐      ┌──────────────────┐
 Icinga ──stream───┼──────▶ │  plugins  │ ─▶│ state store  │ ─▶│  renderer  │ ───▶ │ Pi / mini PC     │
 Home Assistant ws─┤        └───────────┘   │ problems,    │   │ cell grid, │ only │ ttywall-tty      │
 UniFi ──poll──────┘                        │ ack, mute    │   │ diff, ANSI │ diffs│ → Linux console  │
                                            └──────┬───────┘   └────────────┘      └──────────────────┘
                                                   │ MQTT discovery, state, commands
                                                   ▼
                                     MQTT broker ◀──▶ Home Assistant (buttons, presence, automations)
```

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
| Per display: **Screen** (switch), **Page** (select), **Next page**, **Identify** | Screen off when the office is empty or at night |

Example automations are in [examples/ha-automations.yaml](examples/ha-automations.yaml).

## What's tested

About 320 pytest tests, no hardware needed:

- **Golden frames** at 80&times;24, 160&times;45 and 240&times;67, and a small terminal model that replays the
  emitted bytes and checks they produce exactly the intended screen.
- **Byte budgets**: an idle screen sends under 100 B/s, and a flash phase change at 240&times;67 is about 200 bytes.
- **Real SSH connections** for the transport: wrong keys, shell, exec, SFTP and port forwarding are refused.
- **The display client** against a fake connection: watchdog, reconnect, screen state kept across reconnects.
- **MQTT** topic and payload generation, plus a broker integration test.

## Limits (by design)

- **Not an alerting system.** It sends no notifications and has no escalation. Home Assistant can notify from
  the *Problem* sensor.
- **Not a time-series store.** Sparklines come from a few hours kept in memory.
- **Not interactive.** The display has no keyboard or mouse. You control it from Home Assistant (and soon the web
  interface).
- **16 colours and one console font** on the Linux console, so the layouts are designed for that.
- **Shows what your systems already know.** Where Icinga, LibreNMS or Prometheus already check something,
  ttywall shows their verdict instead of checking again.

## Docs

[Architecture](docs/architecture.md) · [Display protocol](docs/wire.md) · [Module interfaces](docs/INTERFACES.md) · [Display devices](docs/display-device.md) · [Development](CLAUDE.md)

## License

[MIT](LICENSE)
