# Writing a ttywall plugin

For people and AI coding agents. Read this file and `AGENTS.md`, copy `examples/plugin-template/`, follow the
checklist at the end, run `scripts/plugin-check <name>`. The design behind it is `docs/architecture.md` 3.4 and
19. Facts that exist in code (names, signatures, schema keywords, option tables) are generated from the code by
`scripts/plugin-check --write-docs`; a test fails when this page is out of date.

A plugin is one Python class that reads from one kind of source (an API, a service) and publishes **items**
(things that can be a problem) and **facts** (values for widgets). It never draws a screen, never flashes
anything, never writes to its source.

## 1. Start here

```
cp -r examples/plugin-template/ my-plugin/        # example.py, fake_server.py, test_example.py, fixtures/
# rename the class and `name`, change the three marked places, keep the tests honest
scripts/plugin-check myname --file my-plugin/myname.py --tests my-plugin --golden my-plugin/golden
```

Make it available: a file in a directory listed in `TTYWALL_PLUGIN_DIRS` (a bind mount, a ConfigMap), a Python
package with an entry point in group `ttywall.plugins`, or (in this repository) a module in
`src/ttywall/plugins/` plus the `BUILTIN_PLUGINS` table in `plugins/base.py` and `[project.entry-points]` in
`pyproject.toml`. Loading a plugin runs its code in the server process; plugin directories are a process setting
that the web interface can never change.

The built-in source types by category (the groups of "Add a source" in the web interface):

<!-- BEGIN GENERATED:index -->
### IT

**Monitoring and metrics**

| Type | Source | What it shows |
|---|---|---|
| `alerts` | [Alerts (Prometheus / Alertmanager)](plugins/alerts.md) | Firing alerts from Prometheus or Alertmanager. |
| `checkmk` | [Checkmk](plugins/checkmk.md) | Host and service problems from Checkmk. |
| `fleet` | [Fleet](plugins/fleet.md) | Fleet device management: offline hosts and failing policies. |
| `gatus` | [Gatus](plugins/gatus.md) | Endpoint health from a Gatus status page. |
| `healthchecks` | [Healthchecks](plugins/healthchecks.md) | Cron and job check-ins from Healthchecks. |
| `icinga` | [Icinga 2](plugins/icinga.md) | Host and service problems from Icinga 2. |
| `influxdb` | [InfluxDB](plugins/influxdb.md) | Time-series graphs and values from InfluxDB 1.x, 2.x and 3.x. |
| `kuma` | [Uptime Kuma](plugins/kuma.md) | Monitors from an Uptime Kuma status page. |
| `logql` | [Loki (LogQL)](plugins/logql.md) | Counts, log lines and ruler alerts from Grafana Loki. |
| `promql` | [PromQL queries](plugins/promql.md) | Values and graphs from Prometheus queries. |
| `syslog` | [Syslog receiver](plugins/syslog.md) | Receives syslog (UDP, TCP, TLS) and shows it scrolling; kept in memory only. |
| `zabbix` | [Zabbix](plugins/zabbix.md) | Active problems and host availability from Zabbix. |

**Servers and virtual machines**

| Type | Source | What it shows |
|---|---|---|
| `glances` | [Glances](plugins/glances.md) | CPU, memory, disk and load of a host running Glances. |
| `netdata` | [Netdata](plugins/netdata.md) | Alarms and key metrics from Netdata. |
| `proxmox` | [Proxmox VE](plugins/proxmox.md) | Nodes, VMs and containers, storage, HA, replication, backups and quorum of a Proxmox VE cluster. |

**Storage and backup**

| Type | Source | What it shows |
|---|---|---|
| `ceph` | [Ceph](plugins/ceph.md) | Cluster health, OSDs, PGs and capacity from the Ceph manager's Prometheus module. |
| `nextcloud` | [Nextcloud](plugins/nextcloud.md) | Free storage, active users, updates and load from the Nextcloud serverinfo app. |
| `pbs` | [Proxmox Backup Server](plugins/pbs.md) | Datastore usage, backup age per group and failed jobs from Proxmox Backup Server. |
| `scrutiny` | [Scrutiny](plugins/scrutiny.md) | Disk health (SMART) from Scrutiny. |
| `syncthing` | [Syncthing](plugins/syncthing.md) | Folders out of sync and devices not seen from Syncthing. |
| `synology` | [Synology DSM](plugins/synology.md) | Synology NAS volumes, disks, SMART state, temperature and pending updates. |
| `truenas` | [TrueNAS](plugins/truenas.md) | Alerts, pool health and usage, disk errors and replication/snapshot tasks from TrueNAS. |
| `unraid` | [Unraid](plugins/unraid.md) | Array state, disk status and errors, parity check and cache usage from the Unraid GraphQL API. |
| `zfs` | [ZFS](plugins/zfs.md) | ZFS pool health and capacity from zfs_exporter or node_exporter. |

**Containers and Kubernetes**

| Type | Source | What it shows |
|---|---|---|
| `argocd` | [Argo CD](plugins/argocd.md) | Argo CD applications (health, sync, failed syncs) from the Kubernetes API, no Argo CD token needed. |
| `cnpg` | [CloudNativePG](plugins/cnpg.md) | CloudNativePG clusters (phase, ready instances, primary, archiving) from the Kubernetes API. |
| `docker` | [Docker](plugins/docker.md) | Unhealthy, restarting and stopped containers and host info of a Docker Engine. |
| `kubernetes` | [Kubernetes](plugins/kubernetes.md) | Nodes, pods and workloads of a Kubernetes cluster. |
| `longhorn` | [Longhorn](plugins/longhorn.md) | Longhorn volumes (health, rebuilds), nodes and disks, and backups, from the Kubernetes API. |
| `portainer` | [Portainer](plugins/portainer.md) | Environments up/down and unhealthy, exited and restarting containers through Portainer. |
| `talos` | [Talos Linux](plugins/talos.md) | Nodes and services of a Talos Linux cluster (talosctl). |

**Network**

| Type | Source | What it shows |
|---|---|---|
| `bgp` | [BGP (RIPEstat)](plugins/bgp.md) | Your prefixes on the internet: visibility, origin AS and RPKI, from RIPEstat. |
| `internet_outages` | [Internet outages (IODA, Cloudflare Radar)](plugins/internet_outages.md) | Regional internet outages for the countries and AS numbers you name: is it us or the internet? |
| `librenms` | [LibreNMS](plugins/librenms.md) | Devices and alerts from LibreNMS. |
| `mikrotik` | [MikroTik RouterOS](plugins/mikrotik.md) | RouterOS health, interfaces and BGP/OSPF state. |
| `npm` | [Nginx Proxy Manager](plugins/npm.md) | Nginx Proxy Manager proxy hosts and certificate expiry. |
| `opnsense` | [OPNsense](plugins/opnsense.md) | OPNsense gateways (status, latency, loss), firmware updates, optionally interfaces and services. |
| `ping` | [Ping](plugins/ping.md) | Reachability and round-trip time of hosts. |
| `snmp` | [SNMP](plugins/snmp.md) | Switches, printers, UPSes and appliances over SNMP v2c/v3 (read-only). |
| `speedtest` | [Speedtest Tracker](plugins/speedtest.md) | Download, upload and latency from Speedtest Tracker. |
| `starlink` | [Starlink dish](plugins/starlink.md) | Link state, throughput, latency, obstruction and outages of a Starlink dish. |
| `tailscale` | [Tailscale](plugins/tailscale.md) | Devices and keys of a tailnet. |
| `traefik` | [Traefik](plugins/traefik.md) | Router, service and middleware errors from the Traefik API. |
| `unifi` | [UniFi Network](plugins/unifi.md) | Devices, clients and alerts of a UniFi Network controller. |

**DNS and domains**

| Type | Source | What it shows |
|---|---|---|
| `adguard` | [AdGuard Home](plugins/adguard.md) | AdGuard Home protection, queries and blocked share. |
| `dns` | [DNS resolvers](plugins/dns.md) | Resolve names against chosen DNS servers and check answers. |
| `domains` | [Domain registration](plugins/domains.md) | Registration expiry of your domain names, read over RDAP. |
| `pihole` | [Pi-hole](plugins/pihole.md) | Pi-hole status, queries and blocked share. |
| `spatiumddi` | [SpatiumDDI](plugins/spatiumddi.md) | DNS and DHCP servers, pool and subnet usage and open alerts from SpatiumDDI. |
| `technitium` | [Technitium DNS](plugins/technitium.md) | Technitium DNS Server blocking, queries, blocked share and zone health. |

**Security and updates**

| Type | Source | What it shows |
|---|---|---|
| `advisories` | [Security advisories (CISA KEV, GitHub, NVD)](plugins/advisories.md) | New known-exploited vulnerabilities (CISA KEV), GitHub advisories and NVD CVEs for what you run. |
| `apt_ui` | [apt-ui](plugins/apt_ui.md) | Pending and security package updates of a fleet of Debian systems, from apt-ui. |
| `certs` | [Certificate expiry](plugins/certs.md) | Expiry and chain problems of the TLS certificates of your services, and expiries you list yourself. |
| `crowdsec` | [CrowdSec](plugins/crowdsec.md) | Active decisions and recent alerts from a CrowdSec Local API. |
| `endoflife` | [End of life (endoflife.date)](plugins/endoflife.md) | End-of-life and support dates of the software you run, from endoflife.date. |
| `updates` | [Updates](plugins/updates.md) | Containers and projects with a newer version (What's Up Docker, Diun, GitHub, GitLab releases). |

**Cloud and status pages**

| Type | Source | What it shows |
|---|---|---|
| `aws` | [AWS](plugins/aws.md) | CloudWatch alarms and AWS Health events. |
| `cloudflare` | [Cloudflare](plugins/cloudflare.md) | Zones, edge certificates, tunnels, DNS records and traffic from Cloudflare. |
| `statuspage` | [Status pages](plugins/statuspage.md) | Status of the SaaS services you depend on, from their public status pages. |

### Work

**Tickets and on-call**

| Type | Source | What it shows |
|---|---|---|
| `azure_devops` | [Azure DevOps](plugins/azure_devops.md) | Work items (WIQL queues) and pipeline builds from Azure DevOps Services or Server. |
| `freshservice` | [Freshservice / Freshdesk](plugins/freshservice.md) | Open Freshservice or Freshdesk tickets by filter query, read-only. |
| `jira` | [Jira](plugins/jira.md) | Open Jira and Jira Service Management issues by JQL, with SLA (Cloud and Data Center). |
| `jsm_ops` | [JSM Operations alerts](plugins/jsm_ops.md) | Open alerts of Jira Service Management Operations (the successor of Opsgenie), read-only. |
| `linear` | [Linear](plugins/linear.md) | Open issues from Linear, with priority and SLA. |
| `pagerduty` | [PagerDuty](plugins/pagerduty.md) | Open PagerDuty incidents and who is on call. |
| `redmine` | [Redmine](plugins/redmine.md) | Open Redmine issues by filter, read-only. |
| `servicenow` | [ServiceNow](plugins/servicenow.md) | ServiceNow incidents, changes and requests by encoded query, with SLA (Table API, read-only). |
| `youtrack` | [YouTrack](plugins/youtrack.md) | Unresolved issues from JetBrains YouTrack (Cloud or self-hosted). |
| `zammad` | [Zammad](plugins/zammad.md) | Open Zammad tickets by search query (self-hosted or cloud), read-only. |
| `zendesk` | [Zendesk](plugins/zendesk.md) | Open Zendesk tickets by search query or view, read-only. |

**Code and builds**

| Type | Source | What it shows |
|---|---|---|
| `gitea` | [Gitea / Forgejo](plugins/gitea.md) | Open issues, pull requests and Actions runs from Gitea or Forgejo (self-hosted, Codeberg). |
| `github` | [GitHub](plugins/github.md) | Open issues, pull requests and Actions runs from GitHub. |
| `gitlab` | [GitLab](plugins/gitlab.md) | Open issues, incidents, merge requests and pipelines from GitLab (gitlab.com or self-managed). |

**Chat**

| Type | Source | What it shows |
|---|---|---|
| `discord` | [Discord](plugins/discord.md) | Recent messages and mentions of chosen Discord channels (read-only bot). |
| `irc` | [IRC](plugins/irc.md) | Messages and mentions of chosen IRC channels, as they arrive (joins and listens only). |
| `matrix` | [Matrix](plugins/matrix.md) | Recent messages and mentions of chosen Matrix rooms (read-only account, unencrypted rooms). |
| `mattermost` | [Mattermost](plugins/mattermost.md) | Recent posts and mentions of chosen Mattermost channels (read-only account). |
| `slack` | [Slack](plugins/slack.md) | Recent messages and mentions of chosen Slack channels (read-only bot). |

**Calendar and time**

| Type | Source | What it shows |
|---|---|---|
| `board` | [Boards (scores, numbers, lists)](plugins/board.md) | Values somebody in the room sets: scores, numbers, short texts and lists. |
| `calendar` | [Calendar (ICS, CalDAV, Home Assistant)](plugins/calendar.md) | Upcoming events of an ICS feed, a CalDAV calendar or Home Assistant calendars: agenda, next, today. |
| `clock` | [clock](plugins/clock.md) | Time and date as a clock box. |
| `due_dates` | [Due dates (calibration, service, documents)](plugins/due_dates.md) | A list of dates that turns amber and red as they come near, with "done" for the ones that repeat. |
| `household` | [Household (bins, turns and dinner)](plugins/household.md) | Which bin goes out tonight, whose turn it is, what is for dinner and what is coming up. |
| `ntp` | [NTP](plugins/ntp.md) | Clock offset and lock against an NTP server. |
| `onthisday` | [On this day](plugins/onthisday.md) | What happened on today's date: events from Wikipedia. |
| `prayer` | [Prayer times](plugins/prayer.md) | Prayer times of the day with a countdown, calculated or from your timetable. |
| `rooms` | [Rooms (now and next)](plugins/rooms.md) | Now and next by room or shared instrument, from calendar feeds or a conference schedule. |
| `schoolday` | [School day (period now and the bell)](plugins/schoolday.md) | Which period it is and how long until the bell, from your own timetable. |
| `timer` | [Timers and countdowns](plugins/timer.md) | Countdowns, timers and stopwatches. |
| `wordwall` | [Word wall (vocabulary cards)](plugins/wordwall.md) | One word of your own list at a time, large, with its reading, meaning and an example. |

### Home and world

**Smart home and sensors**

| Type | Source | What it shows |
|---|---|---|
| `birds` | [Birds heard today (BirdNET-Go)](plugins/birds.md) | The birds your own BirdNET-Go heard today, read from its MQTT messages. |
| `homeassistant` | [Home Assistant](plugins/homeassistant.md) | Entities and problems from Home Assistant. |
| `nowplaying` | [Now playing](plugins/nowplaying.md) | What is playing: an MPD server or Home Assistant media players, title and artist large. |
| `printer3d` | [3D printer](plugins/printer3d.md) | Print job, progress, time left and temperatures from Moonraker (Klipper) or OctoPrint. |
| `rtl433` | [rtl_433 sensors](plugins/rtl433.md) | 433/868/915 MHz sensors (weather stations, thermometers, leak and door sensors) decoded by rtl_433. |
| `spaceapi` | [SpaceAPI (makerspace open or closed)](plugins/spaceapi.md) | Whether a hackerspace or workshop is open, from its own SpaceAPI endpoint. |

**Energy and power**

| Type | Source | What it shows |
|---|---|---|
| `energy` | [Energy (solar, battery, grid)](plugins/energy.md) | Solar, battery and grid power flow from the energy sensors of a Home Assistant source. |
| `enphase` | [Enphase gateway](plugins/enphase.md) | Solar production, house load and grid power from an Enphase IQ Gateway (Envoy) local API. |
| `fronius` | [Fronius inverter](plugins/fronius.md) | Solar, battery and grid power from a Fronius inverter's local Solar API. |
| `gridmix` | [Grid mix](plugins/gridmix.md) | How a country's electricity is made right now: wind, solar and the rest, by source. |
| `nut` | [UPS (NUT)](plugins/nut.md) | UPS status, battery and load from a NUT server. |
| `p1` | [P1 smart meter (DSMR)](plugins/p1.md) | Grid import and export from a smart meter's P1 port, over a serial-to-network bridge. |
| `shelly_em` | [Shelly energy meter](plugins/shelly_em.md) | Grid or solar power from a Shelly EM / 3EM / Pro EM over the local API. |
| `solaredge` | [SolarEdge inverter (Modbus TCP)](plugins/solaredge.md) | Solar and grid power from a SolarEdge inverter over local Modbus TCP, read-only. |
| `victron` | [Victron GX (Modbus TCP)](plugins/victron.md) | Solar, battery and grid power from a Victron GX device over Modbus TCP, read-only. |

**Cameras**

| Type | Source | What it shows |
|---|---|---|
| `camera` | [Camera (snapshot URL or RTSP)](plugins/camera.md) | Camera pictures from a snapshot URL or an RTSP stream. |
| `frigate` | [Frigate](plugins/frigate.md) | Camera and detector health from Frigate (no images). |
| `protect` | [UniFi Protect cameras](plugins/protect.md) | UniFi Protect: cameras (pictures), sensors, lights and NVR status. |

**Media**

| Type | Source | What it shows |
|---|---|---|
| `hdhomerun` | [HDHomeRun](plugins/hdhomerun.md) | HDHomeRun tuners in use, signal quality, firmware and lineup scan. |
| `immich` | [Immich photos](plugins/immich.md) | Immich: photos of albums, favourites or memories on a full-screen photo page. |
| `jellyfin` | [Jellyfin](plugins/jellyfin.md) | Who is streaming from a Jellyfin or Emby server, and how many transcodes. |
| `museum` | [Museum picture frame](plugins/museum.md) | Public-domain paintings and prints from museum collections, one at a time. |
| `picture` | [Picture from a URL (Earth from space)](plugins/picture.md) | One picture that changes over the day: the Earth from space, or a URL of your own. |
| `plex` | [Plex](plugins/plex.md) | Who is streaming from a Plex Media Server, and how many transcodes. |
| `rss` | [News feeds (RSS, Atom)](plugins/rss.md) | Headlines from RSS, Atom and JSON feeds: boxes and a full-screen news page. |
| `servarr` | [Sonarr / Radarr / Prowlarr](plugins/servarr.md) | Health checks of Sonarr, Radarr, Lidarr, Readarr and Prowlarr. |

**Weather and nature**

| Type | Source | What it shows |
|---|---|---|
| `ecowitt` | [Weather station (Ecowitt, local)](plugins/ecowitt.md) | Ecowitt gateway or console read on your network: outdoor, wind, pressure, rain, sun, lightning. |
| `garden` | [Field and garden](plugins/garden.md) | Frost tonight, soil temperature and moisture, water balance, dry hours and growing degree days. |
| `hazards` | [Hazards (earthquakes, space weather, disasters)](plugins/hazards.md) | Earthquakes near you, space weather and, optionally, floods, cyclones and volcanoes. |
| `marine` | [Marine (waves and swell)](plugins/marine.md) | Waves, swell and water temperature (Open-Meteo, NDBC buoys), optional US coastal alerts. |
| `metno` | [Weather (MET Norway)](plugins/metno.md) | Current conditions, hourly and daily forecast from MET Norway (api.met.no), no key. |
| `nws` | [Weather (US National Weather Service)](plugins/nws.md) | Hourly and daily forecast of the US National Weather Service (api.weather.gov), US only, no key. |
| `rivers` | [Rivers](plugins/rivers.md) | How high your river is, rising or falling: public gauges in England, Germany, Canada and the USA. |
| `seismo` | [Seismograph (Raspberry Shake)](plugins/seismo.md) | The ground under the building as a moving line, from a Raspberry Shake's local UDP data. |
| `tides` | [Tides](plugins/tides.md) | High and low water and the tide curve: NOAA (US), CHS (Canada) or a model estimate. |
| `weather` | [Weather (Open-Meteo)](plugins/weather.md) | Current conditions, hourly and daily forecast from Open-Meteo, optional official weather alerts. |
| `weatherflow` | [WeatherFlow Tempest](plugins/weatherflow.md) | A Tempest weather station: the hub's UDP broadcasts, optionally the Tempest cloud API. |
| `weatherlink` | [Weather station (Davis WeatherLink Live, local)](plugins/weatherlink.md) | Davis stations through a WeatherLink Live on your network: outdoor, wind, barometer, rain, sun. |

**Transport**

| Type | Source | What it shows |
|---|---|---|
| `adsb` | [ADS-B aircraft](plugins/adsb.md) | Aircraft near you from your own ADS-B receiver, or (opt-in) a public feed. |
| `ais` | [AIS ships](plugins/ais.md) | Ships from your own AIS receiver or a regional online feed. Not for navigation. |
| `bikeshare` | [Bike share](plugins/bikeshare.md) | Bikes and free docks at your stations, from a bike share system's public GBFS feed. |
| `transit` | [Transit departures (GTFS-realtime)](plugins/transit.md) | Next departures, delays, cancellations and service alerts for your stops (GTFS-realtime). |

**Space and radio**

| Type | Source | What it shows |
|---|---|---|
| `hfprop` | [HF propagation (HAMQSL)](plugins/hfprop.md) | Solar flux, K index, X-ray and calculated day/night HF band conditions (HAMQSL.com). |
| `launches` | [Rocket launches](plugins/launches.md) | The next rocket launches with a countdown, from Launch Library 2 (The Space Devs). |
| `observatory` | [Observatory (ASCOM Alpaca, PHD2)](plugins/observatory.md) | Telescope mount, guiding, camera, roof and safety monitor. Watch only, no commands. |
| `pskreporter` | [Digital-mode spots (PSK Reporter)](plugins/pskreporter.md) | Who hears your station and whom it hears (FT8 and other digital modes), from PSK Reporter. |
| `satellites` | [Satellites (TLE tracking)](plugins/satellites.md) | ISS and other satellites from TLEs: next passes, sky plot, position now (CelesTrak, SGP4). |
| `sky` | [Night sky (observing)](plugins/sky.md) | When it is dark tonight, where the Moon and planets are, which targets are well placed. No network. |
| `skycast` | [Sky forecast (astronomy)](plugins/skycast.md) | Cloud layers, wind, dew margin, optional seeing and transparency for the coming nights. |
| `wspr` | [WSPR spots (wspr.live)](plugins/wspr.md) | Where your WSPR signal is heard and whom your station hears, through wspr.live (WSPRnet data). |

### Build your own

**Generic and scripts**

| Type | Source | What it shows |
|---|---|---|
| `exec` | [Command (exec)](plugins/exec.md) | Run a command of yours that prints snapshot JSON (needs TTYWALL_ALLOW_EXEC=1). |
| `http_json` | [HTTP JSON](plugins/http_json.md) | Any JSON HTTP endpoint turned into items and facts. |
| `http_snapshot` | [HTTP snapshot](plugins/http_snapshot.md) | An endpoint of your own that answers ttywall's snapshot JSON. |
| `mqtt_topic` | [MQTT topics](plugins/mqtt_topic.md) | Values and states from any MQTT topic, read from your broker. |

**Built in**

| Type | Source | What it shows |
|---|---|---|
| `displays` | [Display health](plugins/displays.md) | Health of ttywall's own displays. |
| `self` | [ttywall health](plugins/self.md) | ttywall's own health: every source's state, viewers, MQTT. |
| `selftest` | [selftest](plugins/selftest.md) | Synthetic items to try ttywall out. |
<!-- END GENERATED:index -->

## 2. The public surface

Everything a plugin may import comes from one module, `ttywall.plugin_api`. Anything else in the package is
internal and changes without notice.

<!-- BEGIN GENERATED:public-names -->
`API_VERSION = (1, 20)`. The public surface is exactly `ttywall.plugin_api.__all__`:

| Name | Kind | What it is |
|---|---|---|
| `API_VERSION` | constant | `(1, 20)`: (major, minor) of the contract |
| `AuthError` | class | Raise from a plugin when credentials are rejected. |
| `CATEGORIES` | constant | `{'monitoring': 'Monitoring and metrics', 'servers': 'Servers and virtual machines', 'storage': 'Storage and backup', 'containers': 'Containers and Kubernetes', 'network': 'Network', 'dns': 'DNS and domains', 'security': 'Security and updates', 'cloud': 'Cloud and status pages', 'ticketing': 'Tickets and on-call', 'code': 'Code and builds', 'chat': 'Chat', 'time': 'Calendar and time', 'home': 'Smart home and sensors', 'energy': 'Energy and power', 'cameras': 'Cameras', 'media': 'Media', 'weather': 'Weather and nature', 'transport': 'Transport', 'space': 'Space and radio', 'generic': 'Generic and scripts', 'builtin': 'Built in'}`: the source type groups: key to label |
| `Canvas` | class | A clipped rectangular window onto a Grid. |
| `Column` | class | Table column. |
| `Context` | class | What the scheduler hands to `Plugin.run`. |
| `GraphWidget` | class |  |
| `Item` | class | One thing that can be a problem: key, title, severity, detail, since, upstream_ack, labels. |
| `Photo` | class | One photo of a source (plugin API 1.18, `Plugin.photos`). |
| `PixelBox` | class | A widget that can draw itself as pixels as well as text (plugin API 1.4, docs/plugins.md). |
| `PixelCanvas` | class | `w` x `h` cells of pixels: `w` x `2h` on half-block profiles, `w` x `h` otherwise. |
| `PixelEnv` | class | What a pixel box (`PixelBox`) is told about where it is drawn (plugin API 1.4). |
| `Plugin` | class | Base class for source plugins. |
| `SaverContext` | class | All a screensaver is told. |
| `Screensaver` | class | Base class of an external screensaver (plugin API 1.16). |
| `Series` | class | A bounded time series a source publishes next to its items and facts (plugin API 1.8): `name` (unique in the source, e.g. |
| `Severity` | class | Ordered severity. |
| `SizeHints` | class | What size a widget wants in the page editor, in characters (additive, plugin API stays 1). |
| `Snapshot` | class | What a plugin publishes. |
| `SourceHealth` | class | What `Context.source_state` returns (plugin API 1.13): `state` is `"fresh"`, `"stale"`, `"failed"` or `"auth_failed"`; `age` the seconds since that source last updated successfully (`None` = it never has; a source that is still starting is `"stale"` with `age` `None`). |
| `SourceView` | class | Read-only view of one source, handed to widgets. |
| `TermProfile` | class | The terminal profile a widget draws for: `name` (`linux` or `xterm`), `colors`, `glyphs` (spark, shades, ellipsis, bullet, box characters with ASCII fallbacks). |
| `big_number` | function | `big_number(canvas: Canvas, x: int, y: int, text: str, fg: int, scale: int = 1, bg: int = 0, style: str = auto) -> tuple[int, int]`: Draw `text` as big digits with its top-left cell at (x, y), returning its (width, height) in cells. |
| `big_size` | function | `big_size(text: str, glyphs: GlyphSet, scale: int = 1, style: str = auto) -> tuple[int, int]`: (width, height) in cells of `text` drawn at `scale` in `style`. |
| `fit_scale` | function | `fit_scale(text: str, w: int, h: int, glyphs: GlyphSet, max_scale: int = 32, style: str = auto) -> int`: The largest scale at which `text` fits in `w` x `h` cells; 0 when even scale 1 does not fit. |
<!-- END GENERATED:public-names -->

<!-- BEGIN GENERATED:signatures -->
```python
class Plugin:
    def check_config(options: 'Mapping[str, Any]', *, interval: 'float | None' = None) -> 'tuple[list[str | int], str] | None'
    def check_secret(name: 'str', text: 'str', config: 'Mapping[str, Any]') -> 'None'
    async def choices(self, ctx: Context, field: 'str') -> 'list[dict[str, Any]]'
    async def collect(self, ctx: Context) -> 'AsyncIterator[Snapshot]'
    def contexts(text: 'str') -> 'tuple[list[str], str | None]'
    def frames(self, ctx: Context, camera: 'str', *, interval: 'float') -> 'AsyncIterator[bytes]'
    def has_frames() -> 'bool'
    def has_photos() -> 'bool'
    def photos(self, ctx: Context) -> 'Sequence[Photo] | None'
    async def picture(self, ctx: Context, photo_id: 'str') -> 'bytes'
    async def poll(self, ctx: Context) -> 'Snapshot'
    async def run(self, ctx: Context) -> 'None'
    async def test(self, ctx: Context) -> 'str'
    api = None
    name = ''
    title = ''
    category = ''
    summary = ''
    keywords = ()
    page_scenes = ()
    config_schema = {'type': 'object'}
    secrets = {}
    default_interval = 30.0
    widgets = {}
class Context:
    def fact(self, source_id: 'str', key: 'str', default: 'Any' = None) -> 'Any'
    def http(self, **options: 'Any') -> 'Any'
    def load_state(self) -> 'Any'
    def publish(self, snapshot: 'Snapshot') -> 'None'
    def save_state(self, data: 'Any') -> 'None'
    def secret(self, name: 'str', *, required: 'bool' = False) -> 'str | None'
    def set_status(self, state: 'SourceState | str', error: 'str | None' = None) -> 'None'
    def source_state(self, source_id: 'str') -> 'SourceHealth | None'
    def value(self, name: 'str', default: 'str | None' = None) -> 'str | None'
```
<!-- END GENERATED:signatures -->

A plugin may also import the standard library and `aiohttp` (for types, `ws_connect`, `ClientTimeout`,
`encode_basic_auth`), nothing else; `plugin-check` fails any other import. No new dependency without asking. (Built-ins may also use the internal
`ttywall.plugins._common` and PyYAML, which ttywall already depends on.)

**Subprocesses.** `plugin-check` rejects `import subprocess` (and `threading`, `socket`). A source that is only
reachable through a command line tool (the `talos` plugin runs `talosctl`) uses `asyncio.create_subprocess_exec`
(never a shell, never `shell=True`): pass a fixed argument vector, give it an empty environment, no stdin and a timeout,
kill it on timeout or cancellation, and check the vector against an allow-list immediately before the call (see
`plugins/talos.py`, `check_argv`, and its test that rejects every other command). Say so in the docs page.

## 3. The plugin class

```python
class MyPlugin(Plugin):
    api = 1                    # the major plugin API version this was written for
    name = "mything"           # the type name used in settings (lower case, no spaces)
    title = "My thing"         # shown in the web interface
    category = "generic"       # 1.5: one of ttywall.plugin_api.CATEGORIES; groups the type in "Add a source"
    summary = "One line about what it shows."   # 1.5: shown on the type's tile in the picker (<= 100 characters)
    keywords = ("rest", "api")  # 1.5: optional extra search words
    page_scenes = ()           # 1.15: full-screen graphics scenes that show this type (built-in scenes only)
    config_schema = {...}      # JSON Schema of the instance's options (section 9)
    secrets = {"token": "API token of a read-only user"}   # secret option names -> label; never values
    default_interval = 30.0    # seconds; the instance can override it with `interval`
    widgets = {"summary": SummaryWidget}                     # name -> factory(options) -> widget
```

Implement **one** of three shapes:

| Shape | Use it for | Contract |
|---|---|---|
| `async def poll(self, ctx) -> Snapshot` | A source you ask every `ctx.interval` seconds | Return the complete current state. Raise on failure. |
| `async def collect(self, ctx)` (async generator of `Snapshot`) | Your own loop, one snapshot per iteration | Sleep between iterations yourself. |
| `async def run(self, ctx) -> None` | Streams and watches (WebSocket, Kubernetes watch, event streams) | Run until cancelled; call `ctx.publish(...)`; keep the source alive (section 7). |

Optional: `async def test(self, ctx) -> str`: one cheap authenticated request; the one-line answer is shown by the
"Test" button in the web interface. Raise `AuthError` for bad credentials, any exception for other failures.

A plugin class is instantiated once per configured instance (`id` differs; two clusters, two sites are fine).
Constructor arguments must all have defaults (tests inject a clock this way, see `HomeAssistantPlugin(now=...)`).
Keep per-run state on `self` and reset it at the start of `run` (the task is restarted after errors).

## 4. Items, facts, snapshots

```python test
from ttywall.plugin_api import Item, Severity, Snapshot

disk = Item(key="disk/nas1!volume1", title="nas1 / volume1", severity=Severity.WARN,
            detail="91% full", labels={"host": "nas1"})
snap = Snapshot(items=[disk], facts={"nas1/volume1/used_pct": 91, "nas1/volume1/history": [88, 89, 91]})
assert snap.items[0].severity is Severity.WARN and not snap.partial
event = Snapshot(items=[disk], partial=True, removed=("disk/nas1!old",))   # a merge, for event streams
assert event.removed == ("disk/nas1!old",)
```

| Part | Contract |
|---|---|
| `Item.key` | `"<kind>/<object>"`, unique and **stable** within the source (the store adds the source id). A changing key looks like a problem that resolved and a new one that appeared: acknowledgements are lost. |
| `Item.severity` | `OK`, `INFO` (shown, never a problem), `WARN`, `CRIT`, `UNKNOWN` (we cannot tell). Warn, crit and unknown are problems. |
| `Item.title`, `detail` | One line each, human text. Text from the source is untrusted: only printable characters reach the screen. Keep `detail` short (under about 80 characters). |
| `Item.since` | When it entered this severity (epoch seconds). Give the source's own timestamp when it has one; `None` lets the store use "now", which is right for the first sighting. |
| `Item.upstream_ack` | True when the source says it is acknowledged or in a downtime: shown as acknowledged, never flashes. |
| `Item.labels` | `{str: str}` for user rules and grouping (`host`, `namespace`, `kind`). |
| Facts | `key -> number, string, true/false or list of numbers` for widgets. Never a secret and never a raw API answer; keep only what a widget shows. |
| `partial=False` | Replaces the instance's whole item and fact set. The default; use it unless you stream. |
| `partial=True` | Merges items and facts by key and deletes the keys in `removed`. |

**Open data: say who to name** (plugin API 1.19). If the provider of your data asks for a credit, publish the facts
`credit` (short text, at most 80 characters, e.g. `"Energy-Charts.info"`), `licence` (optional SPDX id or short name,
`"CC BY 4.0"`) and `credit_required` (`True` when the terms oblige the wall to show it; never make it a user option).
ttywall shows them in the details view, prints a required credit on the bottom line of your boxes when it fits whole,
and puts it first in the footer of a full-screen page; you draw nothing. A widget that shows none of the credited data
sets `shows_credit = False` on its class. The exact rule: INTERFACES 30.1.

```python test
from ttywall.plugin_api import Snapshot

snap = Snapshot(facts={"credit": "Example Open Data", "licence": "CC BY 4.0", "credit_required": True})
assert snap.facts["credit_required"] is True
```

Keys must be unique inside one snapshot. When the source can report several things for one object (two health
messages from the same check), number them in the order the source lists them (`health/<check>`, `health/<check>/2`)
and do not put changing text such as a message or a count in the key.

Severity mapping lives in the plugin: it knows what CRITICAL means for its source. Give users defaults they can
override (`severity: {down: warn}` in the schema), and mention them in the plugin's docs page. Do not publish
`ok` items for thousands of healthy objects: publish problems, counts as facts, and OK items only for things a
user would look for (nodes, hosts).

User rules (ignore, cap, raise, rename, `for:`) are applied by ttywall after the plugin. Do not implement
"for 5 minutes" yourself unless the source gives a timestamp that makes it exact (Kubernetes pending age does).

Weather sources follow the weather data contract: one set of fact names and units that every weather source fills and the weather widgets read, declared with `provides = ("weather",)` and `weather_fields` ([weather-contract.md](weather-contract.md)).

## 5. Context

| | |
|---|---|
| `ctx.id` | The instance id. |
| `ctx.config` | The instance's options, read-only, as stored: your options (validated against `config_schema` before `run` starts), the common options (section 9) and any `<secret>_file` / `<secret>_env` reference. Never a secret value. Defaults from the schema are **not** filled in: `ctx.config.get("name", default)`. |
| `ctx.interval` | Seconds between polls (the configured `interval`, else `default_interval`). For streams: the keep-alive period. |
| `ctx.secret(name, required=False)` | The secret's value **at call time**. See section 8. |
| `ctx.value(name, default)` | A non-secret option that may also come from `<name>_file` / `<name>_env`. |
| `ctx.http(**options)` | The source's shared `aiohttp.ClientSession` (`.get(...)`, `.request("POST", ...)`, `.ws_connect(...)`). Options `verify`, `ca_file`, `fingerprint`, `timeout` (call arguments first, then the instance's config). One session per source, **at most 4 concurrent connections**, request metrics, credentials redacted in error text. Never create your own session, never close this one. Use `session.get(...)` as `async with`. For long streams pass a per-request `timeout=aiohttp.ClientTimeout(total=None, sock_read=...)`; `session.ws_connect(...)` works. |
| `ctx.publish(snapshot)` | Publish. Cheap; a stream may call it often, but see section 7. |
| `ctx.set_status(state, error=None)` | `"fresh"` (keep-alive), `"stale"`, `"failed"`, `"auth_failed"`. The error text is redacted but must not hold secrets anyway. |
| `ctx.logger` | A logger that carries the instance id. Never log request headers, bodies or secret values. |

## 6. Errors and what ttywall does with them

A plugin does not catch errors to stay green. When the source cannot be read, **raise**: stale data shown as
fresh is worse than an honest "STALE 3m".

| You raise | The source becomes | Retry |
|---|---|---|
| `AuthError("...")` (credentials rejected, or a stored secret needs re-entry) | `auth_failed`, shown as "auth failed" in its box | Slowly (15 min), to avoid account lock-outs. Fix the secret and the instance restarts at once; when the fix is on the other side (a permission added to the key), a passing Test of the saved source retries at once. |
| Any other exception (`ConnectionError`, `ValueError` for a malformed answer, timeouts) | `failed` | Restart with exponential back-off, 1 s up to 5 min |
| Nothing, but no publish or keep-alive for 3x `interval` | `stale` (set by the store) | n/a |

In every case the previous items stay on screen, marked with the age of the data, and one synthetic `unknown`
problem per source appears. Messages must not contain secrets; the runtime also strips anything that looks like a
URL credential, `Authorization` header or a known secret value, as a second line of defence.

**One legitimate exception: a documented grace period.** Some sources time out under normal load (the UniFi gateway). A
plugin may swallow *transport* failures (timeouts, resets, 5xx) for a stated number of seconds, keep publishing the previous
picture and the keep-alive, and raise once the grace is exceeded (`unifi`: 180 s, option `unreachable_after`). It must
raise at once for credentials, malformed answers, an unknown object and certificate mismatches, and state the grace in
its docs page.

Raise `AuthError` for HTTP 401/403 (and for a WebSocket auth rejection). A 403 on one resource is usually a
missing permission: say which ("check the ClusterRole"). A malformed answer is `ValueError`, never an empty
healthy snapshot.

## 7. Liveness for streams

`poll` and `collect` are alive as long as they publish every interval. A stream (`run`) may be silent for long
stretches, so it must say it is alive:

- call `ctx.set_status("fresh")` at least every `ctx.interval` (the examples do it every half interval), but
  **only while the connection is demonstrably healthy** (pings answered, watch connected);
- notice a hung connection yourself (no frame for 3 x tick: send a ping, then raise `ConnectionError`);
- when the connection drops, raise; ttywall restarts `run` with back-off and the box shows the age;
- coalesce bursts: publish at most about 4 snapshots per second (both built-in stream plugins do), and skip a
  publish when nothing changed.

## 8. Secrets

Two ways in, one way out: `ctx.secret(name)`.

- Declare every secret in `secrets = {"name": "label"}`. Never put it in `config_schema`.
- Entered in the web interface: stored encrypted (AES-256-GCM), write-only, never shown again.
- In a bootstrap file: `<name>_file: /path` (a mounted Kubernetes Secret; re-read at next use, so rotation works)
  or `<name>_env: VARIABLE`. A secret written in clear (`token: abc`) is refused.
- Call `ctx.secret()` when you need the value and **do not cache it across reconnects**. Never put a secret, or
  anything derived from it, in a log line, an exception message, an item, a fact, a docs example or a fixture.
- A stored secret that cannot be decrypted raises `AuthError` from `ctx.secret()` ("needs re-entry"); let it
  propagate.
- Do **not** declare `<name>_file` / `<name>_env` in `config_schema`: the runtime owns those references, removes
  them before your schema is applied and resolves them in `ctx.secret()`.

The secret-leak test plants a marker value as the secret and searches logs, items, facts and statuses for it.

## 9. `config_schema` becomes the web form

Settings are edited in the web interface, so the schema is also the form definition. It is JSON Schema (draft
2020-12) for **your** options only, with `additionalProperties: false` on the root.

The runtime owns the common options every instance has, and the form shows them for every plugin: `id`, `type`,
`interval` (a duration, default `default_interval`), `verify` (boolean), `ca_file`, `fingerprint` (SHA-256 of the
server certificate) and `timeout` (seconds); `ctx.http()` applies the TLS and timeout ones by itself. It also owns
the `<secret>_file` / `<secret>_env` references. **Never declare any of them** in `config_schema`: the runtime
removes them before it validates the rest against your schema (`plugin-check` fails a schema that declares them).
The same check runs when a source is saved (web interface, `ttywall config`, import) and when it starts, so a
bad option is refused at save time with its location (`invalid option at thresholds.0 (type)`), never with its
value.

<!-- BEGIN GENERATED:form-keywords -->
| Keyword | Form behaviour |
|---|---|
| `type` | `string`, `integer`, `number`, `boolean`, `array` (of strings, or of objects as rows), `object` (one level) |
| `enum` | drop-down |
| `default` | pre-filled, and used when the option is absent |
| `title` | field label |
| `description` | help text under the field |
| `minimum` | number input bound |
| `maximum` | number input bound |
| `format` | only `uri` (checked as a URL) |
| `items` | arrays: `{"type": "string"}`, one line per entry; an object with simple properties, one row (a column per property) with add, remove and reorder |
| `properties` | nested object, one level |
| `required` | marks fields as required |
| `additionalProperties` | set `false` on the root |

Accepted and enforced on save, but not shown in the form: `minLength`, `maxLength`, `pattern`, `minItems`, `maxItems`, `exclusiveMinimum`, `exclusiveMaximum`, `multipleOf`.

`x-ttywall` keys:

| Key | Meaning |
|---|---|
| `order` | field order in the form |
| `group` | form section the field belongs to |
| `advanced` | true: collapsed under 'Advanced' |
| `unit` | text shown after the input (s, %, h) |
| `choices` | name of a list the plugin offers through choices() (a Choose from the list button) |
| `string_fields` | arrays of rows: the columns a plain text entry fills (two names: split at its last vertical bar) |
| `row_secret` | arrays of rows: {prefix, first}: row i has its own write-only secret <prefix><first+i>, shown in the row and moved with it |
| `fact_refs` | list of lines: a button picks a fact of a configured source and adds a line from this template ({product}, {ref} = <source id>.<fact key>) |
| `fact_name` | with fact_refs: {label, placeholder, pattern, error} of the name the picker asks for as {product} (default: an endoflife.date product) |
| `source_types` | text or list of lines: plugin types (homeassistant, ...); a Choose a configured source button lists those sources, typing an id stays possible |
| `notice` | a choice: {values, text}: the text stands visibly under the field while one of the values is chosen |
<!-- END GENERATED:form-keywords -->

An array whose `items` is an object of simple properties (each a string, number, integer, boolean or `enum`; or
`anyOf` a string and such an object) is edited as rows. Anything else (`oneOf`, `$ref`, objects inside objects, arrays
of objects with nested properties) does not render: `plugin-check` fails
on it. Give **every** option a `title` or `description`: they are the field label and help text. Use `enum` for
choices, `default` for the value used when the option is absent, `x-ttywall.group` to make sections and
`x-ttywall.advanced` for rarely used options.

A string option with `"format": "timezone"` is shown as the grouped, searchable list of IANA time zones (the
same as Settings > General), and a name the server does not know is refused when the source is saved. It is the
only `format` ttywall checks.

```python test
import jsonschema

schema = {
    "type": "object",
    "additionalProperties": False,
    "required": ["url"],
    "properties": {
        "url": {"type": "string", "format": "uri", "title": "Service URL",
                "description": "Base URL, e.g. https://svc.example.com", "x-ttywall": {"order": 1}},
        "verbose": {"type": "boolean", "default": False, "title": "Verbose detail", "x-ttywall": {"advanced": True}},
    },
}
jsonschema.validate({"url": "https://svc.example.com"}, schema)   # what the runtime checks: your options only
```

That schema renders as a form with a required "Service URL" text field (help text beneath it) and a collapsed
"Advanced" section with one checkbox. Defaults apply when an option is absent; read them with
`ctx.config.get("verbose", False)`, because the config mapping holds only what was stored.

## 10. Widgets

A widget turns the plugin's `SourceView` (items, facts, status, `now`) into text on a `Canvas`:

```python
class SummaryWidget:
    def __init__(self, options): ...                     # the box's `options:` mapping (empty when absent)
    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None: ...
```

Page configuration names it `<instance id>.<widget name>`; `problems` (without a prefix) is the shared problem
list of all sources. Many plugins also offer their own `problems` widget for their source.

**`value`** (core, no source prefix, issue #158) shows a number from any source in big digits readable from across
the room. Options (checked like every widget option; `render/valuewidget.py` `OPTIONS_SCHEMA`):

| Option | |
|---|---|
| `source` | Source instance id (the default for `values`). |
| `fact` / `item` | What to read: a fact key, or an item key (the number is the first number in the item's `detail`, else its `value` label; an item without one shows its detail text; the colour is the item's severity). One of them, or `values`, is required. |
| `label` | Name above the number (overrides the item title; else the key). |
| `unit` | Beside the digits (below when they leave no room). |
| `unit_fact` | A fact that holds the unit (`temp_unit`, `entity/<id>/unit`), used when `unit` is not set. |
| `digits`, `format` | Decimals (0-6; default up to two, trailing zeros dropped); `format: compact` writes 1234 as `1.2` with `k` (M, G, T) put in front of the unit. |
| `min`, `max` | Both set: a bar under the number. |
| `thresholds` | `{warn, crit, direction: above\|below}`: green, amber, red; without them the number is white. |
| `size` | `auto` (the biggest digits that fit, filled blocks, `max_scale` caps them) or `small` (text only). |
| `trend` | `true`: an arrow (up, down) against the value about ten minutes ago: from the source's own history when it keeps one (a fact `<prefix>/spark` beside `<prefix>/value`, e.g. Home Assistant `entity/<id>/value`), else from what ttywall saw itself (the state store keeps no history; then it shows after about a minute on screen and starts again after a restart). |
| `values` | A list (at most 24) of `{source, fact\|item, label, unit, digits, format, thresholds, trend}`: tiles in a grid that share one digit size. |

Missing data (unknown source, item or fact) shows a big `--` in dim; a value of a stale or failed source, or of an
item in state `unknown`, keeps its big digits in dim (no threshold colour). A box too small for digits (under 3 rows, or too narrow) shows `label  value unit`
in bold. A wrong option inside `values` names the tile (`values.2.digits: ...`); when a stored page is loaded only that
option is dropped. The box border follows the problems of the
items shown. Example in `examples/config.example.yaml`.

**`note`** (core, no source, issue #131) shows static text: an on-call number, a Wi-Fi name, instructions. Options
(`render/notewidget.py` `OPTIONS_SCHEMA`; `text` is required; the options are written as JSON in the page editor):

| Option | |
|---|---|
| `text` | The text, several lines allowed, at most 2000 characters. Long lines wrap at words; what does not fit is cut with an ellipsis. |
| `align` | `left` (default), `center` or `right`. |
| `valign` | `top` (default), `middle` or `bottom`. |
| `colour` | `white` (default), `grey`, `dim`, `green`, `amber`, `red`, `cyan` or `blue`. |
| `bold` | `true` for bold text. |
| `big` | `true`: a text made only of digits and `: . -` (a phone number, a room number) is drawn in the big digits, as large as fits; any other text stays normal text. |

The box has a quiet grey border and the box title.

**`template`** (core, no source prefix, issue #200) is text with `{{ expression }}` placeholders filled from the facts
and items of any source, evaluated on the server (`core/template.py`, `render/templatewidget.py`). Options: `text`
(required, at most 2000 characters, several lines), `align`, `valign`, `colour`, `bold` as for `note`, and `border`
(`quiet` or `severity`, below). Example:

```yaml
pages:
  ups:
    boxes:
      - widget: template
        title: UPS
        options:
          text: |
            {{ nut.ups-rack.runtime }} min on battery
            {{ count(problems, sev='crit') }} critical, load {{ nut.load | round(1) }} %
            up {{ nut.uptime | duration }}
```

- **References** are dotted: `<source>.<fact>` (a fact key may hold dots: `nut.a.b`), `<source>.<item key>.<field>` with
  field `value` (the first number of the item's detail, or its `value` label), `severity`, `title`, `detail`, `key`,
  `since` or any label; `<source>.<item key>` alone is the value. Also `<source>.status|age|worst|items|problems` and
  `problems.count|crit|warn|unknown|acked`. A name may contain `-` (`ups-rack`): write spaces around a minus sign
  (`a - b`). Other keys: `fact('src', 'key')`, `item('src', 'key', 'detail')`.
- **Operators**: `+ - * / %`, `== != < <= > >=`, `and or not`, `a if cond else b` (the conditional), `|` filters (`x | round(1)`
  is `round(x, 1)`; the filter applies to the whole expression before it, so write `(a / 60) | round`).
- **Blocks**: `{% if cond %} ... {% elif cond %} ... {% else %} ... {% endif %}` show the first branch whose condition is
  true; conditions are the same expressions (a missing value or a mistake counts as false, a mistake is also reported),
  blocks nest up to 8 deep, and a tag alone on its line takes its line break with it. Unbalanced or misplaced blocks
  (`endif` without `if`, `elif` after `else`, a missing `endif`) are syntax errors: the preview lists them and a page
  save or import is refused. Example: `{% if nut.load > 80 %}HIGH {{ nut.load }} %{% else %}ok{% endif %}`.
- **Functions**: `round(x, n)`, `num(x, n)` (fixed decimals), `int`, `abs`, `min`, `max`, `pct(x, n)`, `duration(seconds)`
  (`1d 2h`, `2h 05m`, `5m 03s`), `bytes(n, digits)` (`3.5 GiB`), `upper`, `lower`, `title`, `trim`, `str`, `len`,
  `default(x, 'n/a')`, `missing(x)`, `count(problems, sev='crit,warn', source='nut', acked=false)` (also `<source>.items`),
  `worst(list)`, `colour(x, 'red')` and `bold(x)` (parts of the text in a colour or bold).
- **Missing and mistakes**: a value that is not there shows as `--` in amber and calculations with it stay missing
  (`default` replaces it); a placeholder with a mistake (unknown function or source, division by zero, a list instead of
  a value) shows `[error: ...]` in red in its place and the rest of the text is unaffected. A value of a stale or failed
  source is dim. The result is sanitised like every text.
- **Safe**: no `eval`, no Jinja, no attribute access to Python objects. An expression reads only the state store (facts,
  items, problems, source status), never settings or secrets.
- `POST /api/v1/pages/template-preview` (`{"text": "..."}`) returns the filled text and the mistakes of each placeholder
  from the live state (admin), plus `syntax` (the placeholders that do not parse). The page editor has a form for the
  box: the text, a live preview next to it (refreshed 0.3 s after typing), align, vertical align, colour, bold and border.
  A page save is refused (422, `field: boxes.<n>.options.text`) when a placeholder does not parse, and so is a YAML
  import through the web interface; a typo already stored (in the bootstrap file, for one) shows as an inline error and
  never drops the text.

The box has a quiet grey border (`border: quiet`, the default). With `border: severity` the border follows the open
problems of the sources the text names (`<source>.x`, `fact('<source>', ...)`, `item('<source>', ...)`) as a `value`
box's does: amber for a warning, red and flashing for a new critical, the acked colour when all are acked, dotted when
one of them is stale or failed. `problems.*` and `count(problems, ...)` name no source and do not colour it. Deleting a source that a template reads is refused like for a `value` box.

**`backups`** (core, no source prefix, issue #49) shows the newest good backup of every backup job across sources, worst
first: job, source, age and `ok` / `warn` / `crit`. A source takes part by publishing an item per backup job with the
labels `backup` (the job name) and `backup_last_ok` (epoch seconds of its newest good backup, empty when there never was
one). The age limits have one home, the settings section `problems.backups` (below); the widget measures the age itself with them. Jobs of
the same name from several sources are one job with the newest time. Options (`render/backupswidget.py`
`OPTIONS_SCHEMA`): `sources` (default every source), `warn_age` (default `26h`) and `crit_age` (`50h`), as seconds or
`30m`/`26h`/`2d`, `jobs` (`match` glob of the job name, `label`, own `warn_age`/`crit_age`; first match wins) and
`hide_ok`. A job that never had a backup is crit. The border is red (double) for a crit job, amber for a warn job, else
follows the stale or failed state of the sources; a page holds on a crit when a backups box reads a source that has one.
The box's `warn_age`/`crit_age`/`jobs` default to `problems.backups` and, when set, change only what the box shows.
**Late jobs are problems** (core, any source, issue #528): the store turns every backup item past the limits into a warn or
crit problem (problems list, flashing, header counters, MQTT, ack and mute like any other; it ends when a newer backup
arrives, an ack ends when it worsens). Limits: `problems: {backups: {warn_age: 26h, crit_age: 50h, jobs: [{match:
"apps/*", warn_age: 8d, crit_age: 10d}], enabled: true}}` (`enabled: false` turns the rule off). A job reported by several
sources is one problem, measured from its newest backup (when that newest backup comes from a source that judged the age
itself, that source's item decides). A job also turns late with time alone, without a new snapshot. An item whose source judged the age itself sets the label
`backup_judged` and keeps its own severity (`kubernetes`, with schedule-aware limits). Built in: `pbs` (one item per backup group) and `kubernetes` (option `backup_cronjobs`,
patterns of `namespace/name`; the source itself raises a warn/crit item, a problem, when a job is late, limits
`backup_warn_age`/`backup_crit_age`, default 26h/50h, at least the schedule's longest gap + 2h, so late backups reach the problems list, flashing and MQTT; the
widget ignores that severity and keeps its own limits, so nothing is counted twice). Stale sources show their jobs dimmed. Works from 30x4 characters.

**`strip`** (core, no source prefix, issue #159) is one line (two when narrow) with one coloured cell per source, such as
`K8S 8/8 · NET ok 14 ms · ICINGA 4c 8w 1c(ack) · UPS 100% 1h`. It has no border and fits in one or two rows. Options
(`render/stripwidget.py` `OPTIONS_SCHEMA`): `sources` (the order; each an id or `{source, label}`; default every source)
`compact` (two spaces instead of the dot between cells) and `hide_ok` (leave out the sources that are ok; `all ok` when none is left).
The page editor shows these as a form when a strip box is selected (Hide ok sources, Compact, All sources, and one tick per
source in the order ticked; up and down buttons and a label field per ticked source). The text of a cell is the source's **fact `strip`** when it
publishes one (an optional convention of a plugin: a short string of at most 40 characters, no API change), else the
state and open problems (`ok`, `4c 8w`: crit, warn, `u` unknown; `1c(ack)` for acknowledged ones; `stale`, `failed`,
`auth failed`). The colour follows the worst severity: green, amber, red (not bold when every open problem is acknowledged); a stale or
failed source is dim. When the cells
do not fit in two lines the rest becomes `+N`. A page holds on a crit when a strip shows a source that has one.

The `strip` fact stays a convention (no plugin API change; decided in #209). Built in: `kubernetes` (ready nodes), `ping`, `nut`, `speedtest`, `unifi` (`ok 14 ms`), `homeassistant` (the `strip_entities` option, such as `100% 1h` for a UPS); `icinga` keeps the problem counts, which already match; other
sources show the problem counts. A plugin author sets `facts["strip"]` in the snapshot: a short
string, at most 40 characters are shown (comment in `examples/plugin-template/example.py`).

**`timeline`** (core, no source prefix, issue #133) shows the last 24 hours of problems: a header row with the span, ticks
and `now`, then one row per source with a bar (each cell is the worst state in that slice of time: red `█` crit, grey `░`
stale, failed or unknown, amber `▒` warning, a dim line for ok; `#` `.` `:` on a console without those glyphs; with half
blocks (xterm, the patched console font) a cell holds two slices, so an incident that starts or ends inside a cell shows as
`▐` or `▌`) and the **uptime** of the window at the right. Options (`render/timelinewidget.py`): `sources` (order and labels, as for `strip`;
default every source with history), `hours` (1 to 168, default 24), `strict` (a warning counts as down; by default only crit
and stale do), `hide_ok` (only sources with an incident in the window), `objects` (one row per object that had a problem, instead of per source), `annotations` (a row of marks under the header: `A` for ttywall's own acknowledgements of the listed sources, `M` and `m` for a mute and its end, `S` for an applied schedule boundary; shown only with the header and room for two rows below it; the marks are kept in the runtime state, at most 200 and 31 days, no problem text), `uptime` (false hides the percentage), `target` (percent: the uptime is green at or above it, red below; without it
green from 99.9 %, amber from 99 %, red below), `columns` (further uptime columns over `24h`, `7d` or `30d`, one per line,
named in the header; a narrow box drops them from the right), `pixels` (`auto`, the default, or `off`: on a graphics
display the bars are drawn in pixels, one column per pixel so a short incident keeps its place; crit fills the row,
unknown is three quarters and hatched, a warning half; the text mirror and `/view` keep the text bars). The same
history is on the web page **Incident history** (linked from Problems) and at `GET /api/v1/incidents`. The history is
kept by ttywall itself (start and end of each incident per source, at most 100 per source and 31 days, saved with the runtime
state, no problem text) and survives a restart; a source starts with no history, the bar is blank before it was first seen.
Every source also gets the facts `uptime_24h`, `uptime_7d` and `uptime_30d` (percent) for `value` and `template` boxes, such
as `{{ net.uptime_7d }}`. It needs 3 rows or more for the header and renders from 40x8.

**`sla`** (core, no source prefix, issue #133) shows the uptime of each source as tiles, such as `NET 30d (SLA 99.9%)`
`99.95%` in big digits: green at or above the target, red below, a dim `--` for a source without history. Options
(`render/timelinewidget.py` `SLA_OPTIONS_SCHEMA`): `sources` (as for `timeline`), `window` (`24h`, `7d` or `30d`, the
default), `target` (percent, default 99.9), `strict` (a warning counts as down), `size` (`auto`, `small`, `big`, as for
`value`). The numbers come from the same incident history as `timeline`; a box too small for tiles shows one line per
source. It renders from 22x3.

**`qr`** (core, no source, issue #132) draws a QR code: join a Wi-Fi network, open the browser view, save a contact.
Options (`render/qrwidget.py` `OPTIONS_SCHEMA`, written as JSON in the page editor):

| Option | |
|---|---|
| `type` | `wifi` (default), `url`, `text` or `vcard`. |
| `ssid`, `security`, `hidden` | Wi-Fi: network name, `WPA` (default), `WEP` or `nopass`, hidden network. |
| `password_secret` | Wi-Fi: the name (`qr_xxxx`) of the password stored write-only for this page. Set by the page editor's "Wi-Fi password" field, never typed by hand. |
| `password_file` / `password_env` | Wi-Fi: where the password is read (a mounted secret file, an environment variable; configuration file only). Never the password itself. |
| `url`, `text` | The link or the text. |
| `name`, `phone`, `email`, `org` | vCard fields. |
| `ecc` | Error correction `L`, `M` (default), `Q` or `H`. |
| `caption` | A line under the code (default: the SSID, the link or the name). It never shows the password. |
| `invert` | Light modules on a dark square instead of dark on light. |
| `scale` | `1` (default) to `8`, or `auto`: each module is drawn as a square of that many modules a side; a scale that does not fit the box falls back to a smaller one, `auto` takes the largest that fits. Text displays only: in pixels the code is always as large as the box allows. |
| `pixels` | `auto` (default): on a graphics display that shows pixel boxes the code is drawn in pixels; `off`: always text. |

Pages and displays with half blocks draw two modules per row; the stock console font draws each module as two full blocks,
so the code is twice as wide. The code is as small as its data allows (up to 2953 bytes, QR version 40) and drawn at
`scale`: a box too small says `qr: needs WxH` (a box filling a 240x67 screen holds up to about version 27 with half blocks).

On a graphics display whose client shows pixel boxes (docs/display-device.md "Graphics mode") the box is a pixel box:
black modules of whole pixels on white, as large as the box allows, with the caption under it, so codes too large for
text cells (up to version 40) fit and scan better. Text displays, the web mirror and `/view` keep the cells; a notice
(no password yet, no ssid) stays text everywhere.

`scale` and `pixels` are fields of the page editor ("QR code": Scale default, auto, 1-8; Graphics displays pixels or text).

The Wi-Fi password is entered in the page editor (select the `qr` box, "Wi-Fi password", Store password; on a new page it can be
typed before the first save: the server keeps it in memory for your session for up to an hour or until you sign out, follows a change of the page name, draws the code in the preview, moves it under the page on
the first save and drops it if the page is never saved). It is stored encrypted with the page, never shown, exported or put in history (backups carry it encrypted only);
removing the box or deleting the page removes it, renaming the page keeps it. A YAML export carries only the name:
on another server the password has to be entered again. A `password_file`/`password_env` reference is set in the
configuration file (the same rule as every `_file`/`_env` reference): the web interface keeps one that is stored but
refuses to add or change it, in saves, imports and previews. Scanning on a real console is not yet checked.

| Rule | |
|---|---|
| Size | Render sensibly from **40x8** cells up to 240x67. Drop low-priority columns when narrow (`Column(title, min_width, priority, align, max_width)` is exported for that), show "+N more" when rows do not fit. Never write outside the canvas (it clips) and never assume a size. |
| Size hints | Declare the size the page editor should give the widget, in characters: `size_hints = SizeHints((32, 8), (80, 16), (160, 40), "both")` as a class attribute (minimum, preferred, optional maximum, and the axes it grows on: `both`, `width`, `height`, `none`). "Natural sizes" and "Size to fit" use the preferred size, "Fill the page" grows boxes up to the maximum, and the minimum is never undercut. The editor converts the characters to grid cells for the preview size it is set to (240x67, 320x90, ...). Additive: the plugin API stays 1; a widget without hints gets a generic 24x6 minimum and 60x12 preferred size, and `scripts/plugin-check` warns. A widget may also define `preferred_size(view, cols_available)` (characters: rows and longest line of its content): "Natural sizes" and "Fill the page" ask it with the source's live view and the width of the page and keep the answer between the minimum and the maximum; "Keep sizes" and saved layouts are not touched. The shared problems widget and the `http_json` table define it. |
| No I/O, no borders | A widget is a pure function of the view. The box, title, border colour and the STALE/age marker are drawn by the layout. |
| Words, not just colour | Say `CRIT`, `open`, `--`; colour only reinforces. |
| Colours | ANSI ints 0-15 (1 red, 2 green, 3 amber, 6 cyan, 7 grey, 8 dim, 15 white). Named theme roles are not in the API yet (see gaps); keep your colours in one small table at the top of the module. |
| Glyphs | Take them from `caps.glyphs` (`spark`, `shades`, `ellipsis`, `bullet`, `box(style)`), never hard-code box or block characters: the `linux` profile and the ASCII fallback depend on it. |
| Empty and stale | Handle "no data yet", a stale source (`view.status.state`, `view.age`) and a canvas of 0x0 without raising. |
| Options | `__init__(options)` reads them; an optional class attribute `options_schema` (same dialect as section 9) lets the page editor offer them as a form (the same generator as the source forms; `GET /api/v1/widgets` returns each widget's schema, and an "Edit as JSON" switch stays as the fallback; the core `problems` and `messages` boxes and the shared `<source>.problems` widget declare theirs too), **and** is checked on every write of a page (web, CLI, import): a wrong or unknown option is refused with the page, box, option and allowed values; pages stored earlier still load (a warning, the option is dropped, the widget uses its default). A box tag and border can describe just what the widget shows: give it `shown_items(view) -> set of item keys` (or None for the whole source). A table drawn with `draw_table` hides columns that are empty in every row. |
| Untrusted text | `Canvas.text` strips control characters; still keep names and details short. |
| Comparing instances | A widget object with a `group` attribute (a string) and a `render_group(views, canvas, caps)` method is handed the views of **every** source whose plugin offers a widget with the same `group`, sorted by source id, instead of its own view (`render` is then not called). The box border and state come from the problems of all of them; an optional `group_label(views) -> (text, colour)` replaces the title-right state. Set `self.group = None` in `__init__` (for example from a box option) to fall back to `render`. The `adguard`/`pihole` `redundancy` widget uses `group = "dns"`. |

`Canvas` offers `text`, `text_ellipsis`, `put`, `fill`, `hline`, `vline`, `box`, `sub` and the size `w`, `h`.

**Keyboard selection (optional).** A display with a keyboard can select rows (docs/architecture.md 17.8). A widget that
draws a list of items says which item each row shows with `canvas.row(y, item_key)` (`y` local to the canvas; a no-op
when nothing is listening, so it is safe to call always). The shared `problems` and `table` widgets do it; a widget
that marks nothing is simply skipped by the Tab key. `canvas.scroll` is the first row to draw when the keyboard has
scrolled the box. This is an optional addition to API 1: no existing widget has to change.
There are no `table`/`spark`/`bar` helpers in the public API yet: the built-in plugins share
`ttywall/plugins/_common.py` (a copy of what you need is in the template widget; copy from there).

Golden frames (`check_golden(name, widget, view)`; the file is `tests/plugins/golden/<plugin>_<widget>.txt` and the
check requires that name): the first run of a new test fails on purpose after writing the file; review it, then run again
(or use `UPDATE_GOLDEN=1`). Render each widget at 40x8 and 80x24 in the `linux` and `xterm` profiles (and one realistic large
size) into a text file with the foreground colours, commit it, and compare in the test. Regenerate with
`UPDATE_GOLDEN=1` only after looking at the diff. `tests/plugins/harness.py` has `check_golden`.

## 11. Rate discipline

Be a polite client; many home-lab APIs are small devices.

- Ask no faster than the source updates its own data (a poller that runs every 5 minutes gains nothing from 5 s).
- One session, at most 4 connections (`ctx.http`), and no bursts: sequence requests, do not `gather` dozens.
- Prefer a stream or watch when the source has one; then publish changes (coalesced), not on a timer.
- Add jitter when you poll more than one endpoint, and let the scheduler's back-off do its job: do not retry in a
  tight loop inside `poll`.
- State the request rate in the plugin's docs page. A stream states how it stays alive.
- Long-lived streams hold one of the 4 connections for as long as they run: the Kubernetes plugin therefore
  watches only three resource kinds and polls the others.

## 12. Read-only

A plugin only reads. No write, acknowledge, restart or configuration call to the source, ever. Where a source
needs a POST for a query, an OAuth token exchange or an event subscription (Icinga `POST /v1/events`, Tailscale
`POST /api/v2/oauth/token`), or a WebSocket command that returns data, say so in the plugin's docs page, and let the
fake server in the tests fail on anything else (see `violations` in the fakes; `tests/plugins/fakes/base.py` has an
`allowed(method, path)` hook for exactly that). `plugin-check` flags every `.post()`, `.put()`, `.patch()` and `.delete()`
call and has **no allowance for a documented read-only POST**: write it as `session.request("POST", url, ...)`, which is
honest (the docs page and the fake's allow-list carry the justification) and passes the scan. Do not pass `auth=` to
aiohttp (deprecated): send `{"Authorization": aiohttp.encode_basic_auth(user, password)}` as a header.
The Home Assistant plugin's only service call is `weather.get_forecasts`, which changes nothing. ttywall's own
writes are its own acknowledgements, mute state and MQTT topics, none of which a plugin touches.

## 13. Testing

Test against a **fake server** you start in the test (`aiohttp.test_utils.TestServer` on an ephemeral port).
Fixtures are synthetic or scrubbed: example names only (`node1`, `example.com`, `192.0.2.0/24`). Never record a
real system by hand into the repository.

A plugin needs tests for: a healthy answer; each problem condition it claims to detect, appearing and clearing;
wrong credentials (`AuthError`, no secret in the text or the log); an unreachable source (raises); a malformed
answer (raises, nothing invented); the read-only check (the fake counts requests that are not reads and the test
asserts none); the secret-leak check; golden frames of every widget. `examples/plugin-template/test_example.py`
shows each one in under 150 lines; `tests/plugins/harness.py` is a reusable `Context` wired to the real shared
HTTP sessions.

Drive time with an injected clock (`Plugin.__init__(now=...)`, and a second `mono=` for a stream that also measures
outages) instead of sleeping: `tests/plugins/s2_helpers.py` has `Clock` (manual) and `OffsetClock` (real time plus a
jump, for loops whose keep-alive must keep flowing).

The first-use claims of the acceptance test ("wrong credentials show *auth failed*, an unreachable source shows
STALE/FAILED with its age") are about the whole chain, not just your `poll`: run the plugin type once through the real
`Scheduler` and `Store` and look at `store.view(id).status.state` and `.age`. `tests/plugins/s2_helpers.py::scheduled`
does it in a few lines (secrets as `<name>_env` references; back-off sleeps parked so the failure stays visible).
`tests/plugins/fakes/base.py` is a base class for fake servers (ephemeral port, request log, `violations`, in-flight
counter) with an optional TLS listener (`self_signed`) for testing `ca_file` pinning.

### Layout of a built-in plugin's tests, and the helpers

The template keeps everything in one directory. A plugin inside this repository splits it the way `plugin-check <name>`
looks for it, with no options:

| What | Where |
|---|---|
| The plugin | `src/ttywall/plugins/<name>.py` (registered in `BUILTIN_PLUGINS` and `pyproject.toml`, section 16) |
| The fake server | `tests/plugins/fakes/<name>.py`, a subclass of `FakeBase` (`handle(request)`; `requests`, `violations`) |
| The tests | `tests/plugins/test_<name>.py` |
| Golden frames | `tests/plugins/golden/<name>_<widget>.txt`, one file per widget |
| The docs page | `docs/plugins/<name>.md` |

`tests/plugins/harness.py` has `Harness(plugin, config, secrets)` (a `Context` on the real shared sessions:
`await h.plugin.poll(h.ctx)`, then `await h.sessions.close()`), `view_of(snapshot)` (a fresh `SourceView`) and
`check_golden("<name>_<widget>", widget, view)`, which writes all the frames of one widget. The first run of a new
golden test **fails on purpose** after creating the file: read the frames, run it again. `s2_helpers.scheduled` and
`wait_state` run the plugin through the real scheduler (the `auth failed` and `failed` states).

`plugin-check` re-executes itself with `<repository>/.venv` when that exists. In a git worktree or any checkout without
its own `.venv`, run it with the interpreter that has the dependencies:
`PYTHONPATH=src /path/to/.venv/bin/python scripts/plugin-check <name>`.

### Ticketing adapters (shared base `plugins/_tickets.py`)

A source for tickets, issues, incidents or pull requests is a small adapter on `ttywall.plugins._tickets` (the model of
issue #94; `github`, `gitlab`, `jira` and `pagerduty` are the examples). The adapter authenticates, sends one fixed
read request per configured queue (and at most one count request), maps the answer to `Ticket` objects and calls
`queue_result`; the base owns everything else.

- **Queues**: the option `queues` is a list of text lines `name | options | query` (`parse_queues`; the query is sent only
  as a parameter of the adapter's fixed read endpoints; errors name the line, never its text). Line options: `title`,
  `max`, `warn`, `crit`, `oldest`, `kind`, `show`, `count_only`. At most 20 queues.
- **Severity**: priority `p1` crit, `p2` warn, the rest info; a breached or at-risk SLA raises it; `unassigned_after`
  optional; every name overridable in the `severity` option. `acked_when: assigned` sets `upstream_ack` for a ticket
  somebody has, except while an SLA is at stake. Nothing is ever acknowledged or assigned in the source.
- **Privacy** (`show`): `ids` (default), `titles`, `counts`. A queue may be stricter than the instance, never looser.
  What is not shown must not be requested: in `ids` and `counts` mode leave the title out of the field list sent to the
  source and assert it in a test on the fake server's request log. Never request descriptions, comments, requesters or
  e-mail addresses. `show_assignee` (default off) adds the assignee's name.
- **Items and facts**: one item per listed ticket (`ticket/<id>`, `pr/<id>`), one `queue/<name>` item carrying the
  backlog thresholds, facts `<queue>_open`, `_p1`..`_p5`, `_unassigned`, `_oldest_age`, `_more`, `_history`, and the
  totals (`totals`, `record_history`). Counts must come from the source's count endpoint where there is one.
- **Widgets**: `widgets()` returns `tickets`, `queues`, `tiles` (and `runs` for CI); an adapter reuses them and has golden
  frames in all three privacy modes.
- **Tests**: `tests/plugins/test_tickets_base.py` covers the base and checks the contract of every adapter (category
  `ticketing` or `code`, write-only secrets, `show` enum with default `ids`); add yours to its parametrised list. The adapter's own
  tests cover the closed `(method, path)` allow-list (the fake server saw nothing else), the secret in no item, log or
  snapshot, "title not requested", rate limits and a bad query that makes only that queue `unknown`.

### Category, summary and keywords (API 1.5)

"Add a source" in the web interface is a searchable picker. It lists each type by `category` and matches the
search text against `title`, `name`, the category, `summary` and `keywords`. Categories are a closed list,
`ttywall.plugin_api.CATEGORIES` (in menu order; the headings over them belong to the web interface):

| Heading | Keys |
|---|---|
| IT | `monitoring`, `servers`, `storage`, `containers`, `network`, `dns`, `security`, `cloud` |
| Work | `ticketing`, `code`, `chat`, `time` |
| Home and world | `home`, `energy`, `cameras`, `media`, `weather`, `transport`, `space` |
| Build your own | `generic`, `builtin` (built-in plugins only, please) |

API 1.14 added `storage`, `security`, `code`, `chat`, `time`, `energy`, `cameras`, `weather`, `transport` and
`space` and renamed labels; every older key is still valid. A plugin that uses a new key on an older server, or an
unknown one, is listed under "Generic and scripts". `scripts/plugin-check` fails a plugin without a valid `category` and a
`summary` of one line (at most 100 characters). A plugin written for 1.4 or older without them is still
loaded and shown under "Generic and scripts" with its title only.

### Full-screen graphics pages (API 1.15)

`page_scenes` names the full-screen graphics scenes (`graphics.scene` of a page) that show the type, for example
`("transit",)` or `("cameras", "weather")`. The "Add a source" picker then marks the type "Full-screen page", offers
the filter "With full-screen page" (the search finds "graphics" and "full screen") and shows an example picture of
each page on hover, on keyboard focus or, on touch screens, with the "Preview" button; the form of a new source
repeats it. The scenes are built into the server (`core/pagescenes.py` `SCENE_INFO`: `radar`, `cameras`, `weather`,
`clock`, `transit`, `energy`, `starlink`, `satellites`, `hfprop`, `observatory`, `tonight`, `quakes`, `onthisday`, `rooms`, `prayer`, `picture`, `schoolday`, `bikeshare`, `nowplaying`, `news`); any other name is ignored. An
external plugin should name a scene only when it publishes that scene's data. Graphics are an option per display;
text displays show the page's text version.

Graphics pages and pixel boxes follow the [style guide](design/style-guide.md).

A new scene needs its entry in `SCENE_INFO`, the attribute in the plugins that feed it and a picture:
`scripts/gfx-screenshots.py --previews-only` draws `web/static/preview-<scene>.webp` from synthetic data (run it
again when a page changes). `tests/plugins/test_page_scenes.py` fails when one of the three is missing.

### Photos (API 1.18)

A source with photos is shown by the [photo page](photos.md) (`page_scenes = ("photos",)`). Two methods:

- `photos(ctx) -> Sequence[Photo] | None`: the photos the source offers now, from what `run`/`poll` already fetched.
  No I/O (it is called often, on the event loop). `None` = not listed yet, the page keeps the last list; `[]` = there
  are none. Return the same object while nothing changed.
- `async picture(ctx, photo_id) -> bytes`: one of them as JPEG, PNG or WebP, at most 16 MiB and 40 megapixels (stop
  reading at that size). Called only while a display shows the photos; ttywall turns it as its EXIF says, shrinks it
  to 1920 pixels and drops all metadata. Raise `AuthError` for refused credentials, anything else for a failure.

`Photo(id, width=0, height=0, taken=0.0, added=0.0, place="", people=())`: `id` is stable and says nothing (the
service's random id, never a file name); `taken` and `added` are epoch seconds; `place` and `people` are caption parts
a source fills only when the user switched on its own option for them (the page shows the date only, so far). The list,
the ids and the captions live in memory: never put them into items, facts, saved state or a log (facts: counts only).

Since API 1.20 `PixelEnv.photos` is the server's photo hub, for the built-in photo boxes (`immich.photo`,
`immich.strip`); its methods are not part of the versioned API. `PixelEnv.fmt` is the framebuffer's pixel format
(`rgb565`, `xrgb8888`), empty when unknown.

### Required programs (API 1.6)

A plugin that runs a program outside ttywall lists it: `requires = ("talosctl",)`. The server checks each with
`shutil.which` and the "Add a source" picker shows a "needs talosctl" badge (and the form a note) while it is missing;
the type can still be added. Names only, no paths.

If only some options need the program, say which with `requires_when = {"ffmpeg": {"field": "stream", "pattern": "^(low|medium|high)$"}}`
(API 1.9): `field` is an option name, `pattern` a regular expression searched (case-insensitively) in the value the
form holds for it. The picker then says "needs ffmpeg for some options" and the form shows its note only while the
field matches (`camera`: an `rtsp://` URL in `cameras`; `protect`: `stream` other than `off`).

### Animated pixel boxes (API 1.12)

A pixel box (`pixel_state` + `render_pixels`) normally redraws only when its token changes. To move, add the optional
`pixel_motion(view, env, now) -> float`: the frames per second you want right now, 0 for still. A graphics display then
redraws that box alone on its own tick, at most `min(value, the display's fps)` times a second, and sends only the tiles
that changed. Return 0 whenever there is nothing to animate (no wind, no rain): the box is drawn once more and
`render_pixels` must then give its still frame. `render_pixels(..., now)` must be a pure function of the token and `now`.
Text displays, the mirror and `/view` never animate. The operator can turn motion off per display (`motion: false`, the
"Pixel motion" MQTT switch), and the server stops or slows it by itself when a link is overloaded, so the still frame
has to be complete.

### Checking options at save time (API 1.4, interval since 1.11)

`check_config(cls, options)` is an optional classmethod run after the schema on every settings write and at start;
return `None` or `(path, rule)` (never quote a value). Since API 1.11 declare `check_config(cls, options, *, interval=None)`
(or take `**kwargs`) and it is also given the instance's poll interval in seconds (the `interval` option, else the
plugin's `default_interval`), e.g. to check a request budget when the source is saved instead of at the first poll.
A plugin without the keyword is called as before. Secrets are not available there (`github` checks the larger,
token budget there and the exact one when polling).

`check_saved(cls, options, *, has_secrets, interval)` is an optional classmethod the web interface runs when a source
is created or its configuration changes (not on enable/disable alone, not on YAML import or at start). `has_secrets`
is a frozenset of the names of the secrets that are typed in or already stored (never their values; a `<name>_file`
/ `<name>_env` key is in `options`), `interval` the poll interval in seconds. Return `None` or `(path, message)`: the
save is refused with 422. It is not part of the versioned plugin API; `github` uses it to refuse more search requests
a minute than GitHub allows without a token.

### Reading another source's facts (API 1.10)

`ctx.fact(source_id, key, default=None)` returns the last published value of a fact of another source instance,
read-only (facts only: never its options, secrets or items). Sources start side by side, so a fact can be missing
at first: return a grey row and ask again soon (`endoflife` does, for `product:fact:<source id>.<fact key>`).

### Reading another source's health (API 1.13)

`ctx.source_state(source_id)` returns a read-only `SourceHealth(state, age)` (`state` is `fresh`, `stale`, `failed` or
`auth_failed`; `age` the seconds since that source last updated, `None` if it never has; `.fresh` is a shortcut), or
`None` for an unknown source. The store keeps the last facts of a source that went down, so a plugin that derives
values from `ctx.fact` should publish them as current only while the source is `fresh` (`energy` publishes one grey
item instead). A source that is still starting is `stale` with `age` `None`: wait, as for a missing fact.

### Keeping state across restarts (API 1.7)

`ctx.save_state(data)` keeps a small JSON value (at most 64 KiB; no secrets) for this source instance and
`ctx.load_state()` returns it, also after ttywall restarted. It is saved with the runtime state; a value that
is too large or not JSON is dropped with a log line. Use it for what a restart must not forget (a baseline to
compare against), not as a cache.

### Time series (API 1.8)

A source can publish bounded time series next to its items and facts: `Snapshot(items, facts, series=(Series("wan.rx",
"bit/s", ((t0, v0), (t1, v1), ...)), ...))`. `name` is unique in the source (at most 64 characters), `unit` a short label,
`points` are `(epoch seconds, value)`; the newest 2000 points of at most 32 series are kept, points that are not finite
numbers are dropped. A `partial` snapshot merges series by name, any other replaces the set. Widgets read them from
`view.series` (a read-only mapping name to `Series`). The core `graph` widget draws them (see `docs/graph.md`): add
`"graph": GraphWidget` (from `ttywall.render.graphwidget`) to a plugin's `widgets` and publish series with the names
the widget expects. Series are kept in memory only.

`PixelEnv.role(name, default)` gives a pixel widget the colour its theme set for a pixel role (`graph_down`, `graph_up`,
`graph_latency`, `graph_loss`), else `default`.

## 14. Versioning

`API_VERSION = (major, minor)`. Minor versions only add (new optional attributes, canvas helpers, context
methods). A plugin states the major it was written for (`api = 1`). The runtime refuses a different major with a
clear message in the log and the web interface and never crashes because of it; a plugin that declares nothing is
treated as major 1 with a warning. A major version keeps working for at least two minor releases of ttywall after
its successor appears, with a deprecation warning. `tests/plugin_api/` pins the public surface and fails when a
name, signature or documented behaviour changes without a version bump. A plugin change never changes the plugin
API, the wire protocol or the database schema as a side effect.

## 15. Known gaps in API 1

Things a plugin author will notice; they are tracked, not hidden.

- `ctx.http` caps a source at 4 concurrent connections and has no option to raise it, so a plugin cannot hold
  more than three long streams and still make requests.
- `ctx.http` supports a CA file, a pinned fingerprint, `verify: false` and a client certificate
  (`ctx.http(client_cert=<pem path>, client_key=<pem path>)`; the files may be temporary, they are read when the
  session is created; `verify: false` still sends the certificate, a pinned `fingerprint` cannot be combined with one).
- The public API has no `table`, `kv`, `bar` or `spark` helper and no named theme colours; built-ins use
  `plugins/_common.py`, which is internal.
- `Context.config` holds only stored options: apply defaults yourself.
- A credential that is a **file for another program** (a talosconfig, a kubeconfig) can be a path option
  (`talosconfig_path`, do not read the file) and/or a **pasted multi-line secret**: list the secret in `secrets`
  and in `secrets_multiline = ("name",)` (the form shows a text area, limit 64 KiB instead of 8 KiB). If the file
  has several contexts set `context_secret = "name"` and implement `contexts(text) -> (names, default)` (names
  only, errors never quote the text); the web form then fills a drop-down of the `context` option
  (`POST /api/v1/plugin-types/<type>/contexts`). `check_secret(name, text, config)` may refuse a pasted file at
  save time (`ValueError`). Write the text to a 0600 file in a 0700 directory only while a subprocess needs it
  and remove it afterwards.
- **Pick lists** (read-only): mark a `config_schema` property `"x-ttywall": {"choices": "<name>"}` and implement
  `async def choices(self, ctx, field) -> list[dict]`. The form then shows "Choose from the list..." next to the
  field (several values for an array of strings, one for a string) and calls
  `POST /api/v1/plugins/<id>/choices` (admin only) with the unsaved form and typed secrets; `ctx` is built like
  Test's, so use `ctx.http()` and `ctx.secret()`. Return `{"value", "label", "detail", "group", "facets":
  {"area": ["Office"]}}` per entry (`value` is stored; `facets` become filter drop-downs; at most 5000, text only,
  names and current values never credentials). Values the list does not contain stay in the field. Raise for a
  failure (redacted before display). The Home Assistant plugin uses it for entities, labels and the weather entity.
- `plugin-check` rejects `import subprocess` even for a real need; use `asyncio.create_subprocess_exec` (section 2).
- A source that is not an HTTP API, or that you cannot add a plugin for, can still reach the wall through the `exec` and
  `http_snapshot` types and `docs/snapshot.schema.json` (plugins/exec.md, plugins/http_snapshot.md).

## 16. The checklist ("done")

`scripts/plugin-check <name>` runs every automated item and prints pass/fail; paste its output in the pull request.

1. `api = 1`, `name`, `title`, `config_schema` (titles and descriptions, `additionalProperties: false`, none of the
   common options or `_file`/`_env` references), `secrets` declared; the schema validates and renders to a form
   (automated).
2. Unit tests against a fake server: healthy, each problem condition, wrong credentials, unreachable, malformed
   answer (automated).
3. Read-only check, secret-leak check and the static rules (only `ttywall.plugin_api` imports, no own sessions,
   no write calls) pass (automated).
4. Each widget has golden frames at 40x8 and 80x24, `linux` and `xterm` (automated).
5. `docs/plugins/<name>.md` exists with the generated options table, the account to create at the source and what
   counts as a problem (automated for existence and table, human for the content). The page's shape: one paragraph
   (what it shows, that it is read-only), `## The account to create`, `## Options` (the generated block), `## What counts
   as a problem` (a table of condition and severity), `## Widgets`, the request rate; `docs/plugins/pihole.md` is a short
   example. Put an empty
   `<!-- BEGIN GENERATED:options -->` / `<!-- END GENERATED:options -->` pair in the page and run
   `scripts/plugin-check --write-docs` to fill it; the check fails without the markers, and the section headings
   must contain the words *account* (or role, permission) and *problem*.
6. The request rate is stated and reasonable; streams send keep-alives (human).
7. Registered as a built-in or as an entry point (automated). In this repository do **both** (the `BUILTIN_PLUGINS`
   table in `plugins/base.py` and a line in `[project.entry-points."ttywall.plugins"]`): the check reports PASS when only
   the table entry exists.

Lists that every plugin touches are kept so that two plugin pull requests do not edit the same line:

- Do not list the plugin in `README.md`, `AGENTS.md` or `CLAUDE.md`. The index above is generated from the registry
  (`scripts/plugin-check --write-docs`); those files link to it.
- `tests/plugins/test_docs_and_check.py` runs the checklist on every built-in plugin taken from the registry: no edit
  there (only a plugin that cannot follow the checklist is added to `NOT_CHECKLIST_PLUGINS`).
- The `BUILTIN_PLUGINS` table, the entry points in `pyproject.toml` and the import allow-list in `scripts/plugin-check`
  are one entry per line and sorted: insert yours in its alphabetical place, not at the end.
