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

<p align="center"><a href="docs/images/weather.webp"><img src="docs/images/weather.webp" width="90%" alt="Weather page in graphics mode: temperature, wind, barometer, rain, UV, the next five days and the last 24 hours"></a></p>

<p align="center">
  <a href="docs/images/energy.webp"><img src="docs/images/energy.webp" width="49%" alt="Energy page in graphics mode: power flowing between solar, grid, battery and house, and today's curves"></a>
  <a href="docs/images/studio-clock.webp"><img src="docs/images/studio-clock.webp" width="49%" alt="Studio clock page in graphics mode: segment digits, a seconds ring, two world clocks and an NTP LOCK lamp"></a>
</p>

<p align="center"><img src="docs/images/dashboard-overview.png" width="90%" alt="The text overview page as a 160x45 console shows it: a critical alert, warnings and a stale source"><br>
<sub>Text is the default: an overview page on a plain 160&times;45 console. The pages above need a display in graphics mode.</sub></p>

<p align="center"><img src="docs/images/web-overview.png" width="72%" alt="The web interface: problem, source and display counts with tables of displays and sources"><br>
<sub>Everything is configured in the web interface.</sub></p>

### Graphics pages

Full-screen pages for a display in [graphics mode](docs/display-device.md); every other display shows the same page as
text. All pictures are rendered by the code itself from made-up data. Click one for the full size, its name for the docs.

<!-- BEGIN GENERATED:pages (scripts/readme-pages.py --write) -->

**Weather and sky**

<table>
<tr>
<td align="center" valign="top"><a href="docs/images/weather.webp"><img src="src/ttywall/web/static/preview-weather.webp" width="200" alt="Weather"></a><br><sub><a href="docs/plugins/weather.md">Weather</a></sub></td>
<td align="center" valign="top"><a href="docs/images/weather-pro.webp"><img src="docs/images/weather-pro.webp" width="200" alt="Weather, style pro"></a><br><sub><a href="docs/weather.md">Weather, style pro</a></sub></td>
<td align="center" valign="top"><a href="docs/images/tonight.webp"><img src="src/ttywall/web/static/preview-tonight.webp" width="200" alt="Tonight (astronomy)"></a><br><sub><a href="docs/plugins/sky.md">Tonight (astronomy)</a></sub></td>
<td align="center" valign="top"><a href="docs/images/satellites.webp"><img src="src/ttywall/web/static/preview-satellites.webp" width="200" alt="Satellites"></a><br><sub><a href="docs/plugins/satellites.md">Satellites</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/hfprop.webp"><img src="src/ttywall/web/static/preview-hfprop.webp" width="200" alt="HF propagation"></a><br><sub><a href="docs/plugins/hfprop.md">HF propagation</a></sub></td>
<td align="center" valign="top"><a href="docs/images/quakes.webp"><img src="src/ttywall/web/static/preview-quakes.webp" width="200" alt="Earthquake map"></a><br><sub><a href="docs/plugins/hazards.md">Earthquake map</a></sub></td>
<td align="center" valign="top"><a href="docs/images/seismo.webp"><img src="src/ttywall/web/static/preview-seismo.webp" width="200" alt="Seismograph: the ground as a paper drum of the last 12 hours"></a><br><sub><a href="docs/plugins/seismo.md">Seismograph</a></sub></td>
<td align="center" valign="top"><a href="docs/images/observatory.webp"><img src="src/ttywall/web/static/preview-observatory.webp" width="200" alt="Observatory"></a><br><sub><a href="docs/plugins/observatory.md">Observatory</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/tides.webp"><img src="src/ttywall/web/static/preview-tides.webp" width="200" alt="Tide and surf"></a><br><sub><a href="docs/plugins/tides.md">Tide and surf</a></sub></td>
<td align="center" valign="top"><a href="docs/images/picture.webp"><img src="src/ttywall/web/static/preview-picture.webp" width="200" alt="The Earth from space"></a><br><sub><a href="docs/plugins/picture.md">The Earth from space</a></sub></td>
<td align="center" valign="top"><a href="docs/images/launches.webp"><img src="src/ttywall/web/static/preview-launches.webp" width="200" alt="Rocket launches"></a><br><sub><a href="docs/plugins/launches.md">Rocket launches</a></sub></td>
<td align="center" valign="top"><a href="docs/images/nowplaying.webp"><img src="src/ttywall/web/static/preview-nowplaying.webp" width="200" alt="Now playing"></a><br><sub><a href="docs/plugins/nowplaying.md">Now playing</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/daypicture.webp"><img src="src/ttywall/web/static/preview-daypicture.webp" width="200" alt="The day as a picture: a ring painted from the weather, power and problems of the day"></a><br><sub><a href="docs/daypicture.md">The day as a picture</a></sub></td>
</tr>
</table>

**Energy and home**

<table>
<tr>
<td align="center" valign="top"><a href="docs/images/energy.webp"><img src="src/ttywall/web/static/preview-energy.webp" width="200" alt="Energy"></a><br><sub><a href="docs/plugins/energy.md">Energy</a></sub></td>
<td align="center" valign="top"><a href="docs/images/household.webp"><img src="src/ttywall/web/static/preview-household.webp" width="200" alt="Household board of an invented family: tonight's bin, dinner, whose turn it is and what is coming up"></a><br><sub><a href="docs/plugins/household.md">Household board</a></sub></td>
<td align="center" valign="top"><a href="docs/images/cameras.webp"><img src="src/ttywall/web/static/preview-cameras.webp" width="200" alt="Cameras"></a><br><sub><a href="docs/plugins/camera.md">Cameras</a></sub></td>
<td align="center" valign="top"><a href="docs/images/photos.webp"><img src="src/ttywall/web/static/preview-photos.webp" width="200" alt="Photos"></a><br><sub><a href="docs/photos.md">Photos</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/photos-pair.webp"><img src="docs/images/photos-pair.webp" width="200" alt="Photos, two side by side"></a><br><sub><a href="docs/photos.md">Photos, two side by side</a></sub></td>
<td align="center" valign="top"><a href="docs/images/photos-frame.webp"><img src="docs/images/photos-frame.webp" width="200" alt="Photo frame"></a><br><sub><a href="docs/photos.md">Photo frame with clock and weather</a></sub></td>
<td align="center" valign="top"><a href="docs/images/photos-collage.webp"><img src="docs/images/photos-collage.webp" width="200" alt="Photo collage"></a><br><sub><a href="docs/photos.md">Photo collage</a></sub></td>
<td align="center" valign="top"><a href="docs/images/photos-polaroids.webp"><img src="docs/images/photos-polaroids.webp" width="200" alt="Polaroid prints"></a><br><sub><a href="docs/photos.md">Polaroids</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/photos-filmstrip.webp"><img src="docs/images/photos-filmstrip.webp" width="200" alt="Filmstrip"></a><br><sub><a href="docs/photos.md">Filmstrip</a></sub></td>
<td align="center" valign="top"><a href="docs/images/night-red.webp"><img src="docs/images/night-red.webp" width="200" alt="Red night look"></a><br><sub><a href="docs/display-device.md">Red night look</a></sub></td>
<td align="center" valign="top"><a href="docs/images/rooms.webp"><img src="src/ttywall/web/static/preview-rooms.webp" width="200" alt="Rooms, now and next"></a><br><sub><a href="docs/plugins/rooms.md">Rooms, now and next</a></sub></td>
<td align="center" valign="top"><a href="docs/images/gridmix.webp"><img src="src/ttywall/web/static/preview-gridmix.webp" width="200" alt="Grid now"></a><br><sub><a href="docs/plugins/gridmix.md">Grid now</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/rivers.webp"><img src="src/ttywall/web/static/preview-rivers.webp" width="200" alt="River levels"></a><br><sub><a href="docs/plugins/rivers.md">River levels</a></sub></td>
<td align="center" valign="top"><a href="docs/images/garden.webp"><img src="src/ttywall/web/static/preview-garden.webp" width="200" alt="Field and garden"></a><br><sub><a href="docs/plugins/garden.md">Field and garden</a></sub></td>
<td align="center" valign="top"><a href="docs/images/birds.webp"><img src="src/ttywall/web/static/preview-birds.webp" width="200" alt="Birds heard today"></a><br><sub><a href="docs/plugins/birds.md">Birds heard today</a></sub></td>
</tr>
</table>

**Network and servers**

<table>
<tr>
<td align="center" valign="top"><a href="docs/images/starlink.webp"><img src="src/ttywall/web/static/preview-starlink.webp" width="200" alt="Starlink"></a><br><sub><a href="docs/plugins/starlink.md">Starlink</a></sub></td>
<td align="center" valign="top"><a href="docs/images/internet-graph.webp"><img src="docs/images/internet-graph.webp" width="200" alt="Internet traffic graph"></a><br><sub><a href="docs/graph.md">Internet traffic graph</a></sub></td>
<td align="center" valign="top"><a href="docs/images/icinga.webp"><img src="src/ttywall/web/static/preview-icinga.webp" width="200" alt="Icinga"></a><br><sub><a href="docs/plugins/icinga.md">Icinga</a></sub></td>
</tr>
</table>

**Travel**

<table>
<tr>
<td align="center" valign="top"><a href="docs/images/transit.webp"><img src="src/ttywall/web/static/preview-transit.webp" width="200" alt="Departure board"></a><br><sub><a href="docs/plugins/transit.md">Departure board</a></sub></td>
<td align="center" valign="top"><a href="docs/images/bikeshare.webp"><img src="src/ttywall/web/static/preview-bikeshare.webp" width="200" alt="Bike share"></a><br><sub><a href="docs/plugins/bikeshare.md">Bike share</a></sub></td>
<td align="center" valign="top"><a href="docs/images/radar.webp"><img src="src/ttywall/web/static/preview-radar.webp" width="200" alt="ADS-B radar, atc look"></a><br><sub><a href="docs/plugins/adsb.md">ADS-B radar, atc look</a></sub></td>
<td align="center" valign="top"><a href="docs/images/radar-tracker.webp"><img src="docs/images/radar-tracker.webp" width="200" alt="Radar, tracker look"></a><br><sub><a href="docs/plugins/adsb.md">Radar, tracker look</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/radar-phosphor.webp"><img src="docs/images/radar-phosphor.webp" width="200" alt="Radar, phosphor look"></a><br><sub><a href="docs/plugins/adsb.md">Radar, phosphor look</a></sub></td>
<td align="center" valign="top"><a href="docs/images/ships.webp"><img src="src/ttywall/web/static/preview-ships.webp" width="200" alt="Ships"></a><br><sub><a href="docs/plugins/ais.md">Ships</a></sub></td>
</tr>
</table>

**Public screens, clocks and fun**

<table>
<tr>
<td align="center" valign="top"><a href="docs/images/studio-clock.webp"><img src="src/ttywall/web/static/preview-clock.webp" width="200" alt="Studio clock"></a><br><sub><a href="docs/display-device.md">Studio clock</a></sub></td>
<td align="center" valign="top"><a href="docs/images/prayer.webp"><img src="src/ttywall/web/static/preview-prayer.webp" width="200" alt="Prayer times"></a><br><sub><a href="docs/plugins/prayer.md">Prayer times</a></sub></td>
<td align="center" valign="top"><a href="docs/images/onthisday.webp"><img src="src/ttywall/web/static/preview-onthisday.webp" width="200" alt="On this day"></a><br><sub><a href="docs/plugins/onthisday.md">On this day</a></sub></td>
<td align="center" valign="top"><a href="docs/images/museum.webp"><img src="src/ttywall/web/static/preview-museum.webp" width="200" alt="Museum picture frame"></a><br><sub><a href="docs/plugins/museum.md">Museum picture frame</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/screensaver-scribe.webp"><img src="docs/images/screensaver-scribe.webp" width="200" alt="The scribe screensaver"></a><br><sub><a href="docs/screensavers.md#scribe">scribe: a network learns to write</a></sub></td>
<td align="center" valign="top"><a href="docs/images/screensaver-orb.webp"><img src="docs/images/screensaver-orb.webp" width="200" alt="The orb screensaver"></a><br><sub><a href="docs/screensavers.md#orb">orb: a memory that recalls</a></sub></td>
<td align="center" valign="top"><a href="docs/images/scoreboard.webp"><img src="src/ttywall/web/static/preview-scoreboard.webp" width="200" alt="Scoreboard with two invented teams"></a><br><sub><a href="docs/plugins/board.md#scoreboards">Scoreboard and match clock</a></sub></td>
<td align="center" valign="top"><a href="docs/images/counter.webp"><img src="src/ttywall/web/static/preview-counter.webp" width="200" alt="Counter board of an invented bakery: order numbers ready and preparing, specials and hours"></a><br><sub><a href="docs/plugins/board.md#order-counters">Counter board</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/schoolday.webp"><img src="src/ttywall/web/static/preview-schoolday.webp" width="200" alt="School day of an invented school: Period 3, 12 minutes until the bell, and the day's bells"></a><br><sub><a href="docs/plugins/schoolday.md">School day</a></sub></td>
<td align="center" valign="top"><a href="docs/images/makerspace.webp"><img src="src/ttywall/web/static/preview-makerspace.webp" width="200" alt="Makerspace page of an invented workshop: the OPEN sign, eight machines, what is coming up and a print job"></a><br><sub><a href="docs/plugins/spaceapi.md">Makerspace</a></sub></td>
<td align="center" valign="top"><a href="docs/images/wordwall.webp"><img src="src/ttywall/web/static/preview-wordwall.webp" width="200" alt="Word wall with an invented Greek list: one word across the screen, its reading and meaning, a sentence and the cards back from yesterday"></a><br><sub><a href="docs/plugins/wordwall.md">Word wall</a></sub></td>
<td align="center" valign="top"><a href="docs/images/news.webp"><img src="src/ttywall/web/static/preview-news.webp" width="200" alt="News: a lead story, the next headlines and a timeline per feed"></a><br><sub><a href="docs/plugins/rss.md">News</a></sub></td>
</tr>
<tr>
<td align="center" valign="top"><a href="docs/images/news-open.webp"><img src="docs/images/news-open.webp" width="200" alt="News: a story opened with the keyboard, with its summary and a QR code"></a><br><sub><a href="docs/plugins/rss.md">News, a story opened</a></sub></td>
</tr>
</table>

<!-- END GENERATED:pages -->

<p align="center"><b><a href="docs/gallery.md">More pictures: gallery</a></b> (boxes, screensavers, games, text themes and the web interface)</p>

---

## Why

- **A wall display that is just text.** The Linux console on a Raspberry Pi draws a 240&times;67 character grid at
  1080p with no desktop, no browser and no GPU work. It boots straight to the dashboard and stays readable
  from across the room.
- **Problems first.** Everything is reduced to *ok / warn / crit / stale*. The problem list is always top left,
  a box's border shows its state, and critical problems flash (at most once a second) until someone
  acknowledges them. Colour is never the only signal: the words CRIT, STALE and ack are always on screen.
- **All the work happens on the server.** Collecting, rendering and diffing run in one container. The display
  gets only the characters that changed: a few bytes a second when idle, a few hundred while something flashes (text mode).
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
  `admin` / `admin`, then a forced password change; OIDC and a trusted reverse-proxy header are
  [options](docs/security.md)), Overview, Problems with acknowledge and mute, Messages, Timers, Boards (scores, numbers and lists
  somebody operates, [docs](docs/plugins/board.md)), and configuration of
  everything:
  - **Sources** with forms generated from each plugin's schema, write-only secrets and a Test button;
  - **Rename** for sources, pages, dashboards, themes and schedules that rewrites every reference, with a preview;
  - **Displays**: pairing, assignment, rename, identify, key rotation and revocation, and a live text mirror;
  - **Dashboards and pages** with a page editor and a server-rendered preview at any screen size, page rotation
    with dwell times that pauses on a page holding an unacknowledged critical problem;
  - **Themes**: eight built in (dark, light, high contrast, amber, green, red, colour-blind, console) and your own 16-colour palettes;
  - **Night look**: a red-only mode and a brightness level per display for every text and graphics page, by setting, schedule,
    Home Assistant, API or a key;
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
- **Source plugins** (all read-only, tested against fake servers): Home Assistant, Kubernetes, Icinga 2, Checkmk,
  UniFi, LibreNMS, Prometheus, Uptime Kuma, GitHub, GitLab, Gitea/Forgejo, Jira, YouTrack, Linear, Azure DevOps, ServiceNow, PagerDuty, Tailscale, Talos, cameras, weather,
  calendars, timers and many more, plus HTTP JSON, HTTP snapshot and Command sources for your own services. The
  complete list, one page per source, is the index in [docs/plugins.md](docs/plugins.md) (generated from the
  registry); a plugin template, `scripts/plugin-check` and an author guide are there too ([AGENTS.md](AGENTS.md)).
- **Home Assistant control over MQTT discovery**: problem counts, a *problem* binary sensor for automations,
  acknowledge-all, mute and flashing on/off, and per display: screen on/off, dashboard, page, theme, page rotation,
  schedules on/off, next page, identify.
- **Monitoring of itself**: `/metrics` for Prometheus, health probes, and a read-only state API behind sign-in
  (`/api/v1/state`; every route is listed in [docs/api.md](docs/api.md)).
- **Inbound webhooks:** secret URLs that let Protect, Frigate, Alertmanager, Grafana, Uptime Kuma or a script change what the displays show, with match rules on the JSON body, `for:` to return afterwards, optional HMAC signature and address allow-list ([docs/webhooks.md](docs/webhooks.md)).
- **Optional graphics pages** (a display setting, text stays the default): on displays with a framebuffer, full-screen
  pictures for weather, energy, a departure board, Starlink, satellites, HF propagation, an observatory, tonight's
  astronomy, an earthquake map, an ADS-B radar, cameras, a studio clock, [photos](docs/photos.md) and [the Earth from space](docs/plugins/picture.md), and picture boxes on ordinary pages (also a time-series graph).
  The server renders them and streams changed rectangles with a bandwidth cap per display; the client stays one
  stdlib-only file, and every other viewer shows the page's text layout ([gallery](docs/gallery.md),
  [docs](docs/display-device.md)).
- **Optional screensavers** (a display setting, off by default): digital rain, a starfield, wireframe solids, flying hardware, a bouncing logo, life, pipes, fire, plasma, a maze, an aquarium, fireworks, snow, a flock of boids, bouncing polylines, Langton's ant, sorting bars, a small neural network learning to write, a sphere of units that is a memory recalling patterns, a saver of your own, a page of yours (such as your photos) or a big clock after a quiet time, or on a schedule or
  by MQTT; drawn by the server as ordinary text frames at a few frames per second and a byte cap, ended at once by a problem, a
  message or a key; on a display in graphics mode the built-in ones are drawn in pixels by the display itself ([docs](docs/screensavers.md)).
- **A game page** (snake, paddle ball and maze chase, [docs](docs/games.md)): `game: {name: snake}` on a page, played from the display's keyboard, drawn as
  text, paused by a problem or a message, best score per display.
- **One image, three ways to run it** (amd64 and arm64): a Home Assistant app (sign-in through Home Assistant,
  MQTT broker taken from the Supervisor), Docker Compose, and Kubernetes (Helm chart and plain manifests). The image
  starts as root only to fix the ownership of `/data` and then runs as uid 10001; it also runs non-root with a
  read-only root file system.

Not built yet (see the [architecture](docs/architecture.md), section 9):

- **Release work**: signing of the Helm chart. Images and the installer are signed from the release after 1.0.0 on.
- **More source plugins and pages**: [open issues](https://github.com/mzac/ttywall/issues?q=is%3Aissue+is%3Aopen+label%3Aplugins).
- **Hardware acceptance**: much of the newest work, graphics pages included, has had little or no testing on real devices.

## Quick start

Every release publishes the image `ghcr.io/mzac/ttywall` for amd64 and arm64 (tags `X.Y.Z`, `X.Y`, `latest`;
`edge` follows `main`). A feature that was added to this page after the latest release is in `edge` until the next one. The display client's installer is on the [releases page](https://github.com/mzac/ttywall/releases)
and is also served by your server. Releases after 1.0.0 sign the images and the installer with cosign; see
[Verifying a download](docs/docker.md#verifying-a-download).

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

`X.Y.Z` is a [release](https://github.com/mzac/ttywall/releases) after 1.0.0 (chart and image share the version; 1.0.0
has no chart in the registry). From a clone,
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
Details: [docs/display-device.md](docs/display-device.md). Finding the server by name on the network: [docs/discovery.md](docs/discovery.md).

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
| Per display: **Screen**, **Rotate pages**, **Schedules** (switches), **Dashboard**, **Page**, **Theme**, **Night look** (selects), **Brightness** (number), **Next page**, **Identify** (buttons) | Screen off when the office is empty, another dashboard at night |

Example automations are in [examples/ha-automations.yaml](examples/ha-automations.yaml).

## What's tested

Several thousand pytest tests, no hardware needed:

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
- **Source plugins** against fake servers or recorded synthetic answers, including that they only read, that wrong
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
- **Not a time-series store.** Sparklines and graphs come from a short history kept by ttywall or read from your source.
- **16 colours and one console font** on the Linux console, so the layouts are designed for that.
- **Shows what your systems already know.** Where Icinga, LibreNMS or Prometheus already check something,
  ttywall shows their verdict instead of checking again.

## Docs

[Architecture](docs/architecture.md) · [Docker](docs/docker.md) · [Home Assistant app](docs/home-assistant.md) · [Kubernetes](docs/kubernetes.md) · [Security](docs/security.md) · [Display devices](docs/display-device.md) · [Example dashboards](docs/examples.md) · [In a laboratory](docs/laboratory.md) · [Gallery](docs/gallery.md) · [Pages with an AI agent](docs/ai-agents.md) · [MCP for AI assistants](docs/mcp.md) · [Source plugins](docs/plugins/) · [Writing plugins](docs/plugins.md) · [Inbound webhooks](docs/webhooks.md) · [Display protocol](docs/wire.md) · [Module interfaces](docs/INTERFACES.md) · [Changelog](CHANGELOG.md) · [Development](CLAUDE.md)

## Contributing

Bug reports, plugin ideas and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Questions go to
[Discussions](https://github.com/mzac/ttywall/discussions); security problems to [SECURITY.md](SECURITY.md), never to a
public issue.

## License

[MIT](LICENSE)
