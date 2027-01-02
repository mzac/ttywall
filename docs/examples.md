# Example dashboards

Importable YAML files in `examples/dashboards/` show how pages and dashboards fit together. They follow the
mock-ups and page ideas of `docs/architecture.md` section 7 and use only widgets that exist today. All names,
addresses and hosts are placeholders (`example.com`, `192.0.2.1`, `node1`); no file holds a secret.
Recipes for one kind of place, as snippets to copy: [ttywall in a laboratory](laboratory.md).

## Built-in templates (Pages > New page > From a template)

Templates are dashboards whose pages name roles instead of sources (`src/ttywall/templates/*.yaml`, `ttywall.core.templates`).
In the web interface choose **New page** > **From a template** on Pages, or **New dashboard from a template** in a display's
**Settings** (the new dashboard is chosen there at once; **Save** shows it on the display). Pick which source fills each
role (a role may stay empty: the boxes that need it are left out) and a name; ttywall creates ordinary pages
`<name>-<page>` and a dashboard `<name>` that you can edit like any other. Nothing is overwritten (a name in use is
refused). The same through the API: `GET /api/v1/templates`, `POST /api/v1/templates/{id}/instantiate` (admin, `dry_run`
supported; a sensor role is written `<source id>/sensor.<name>`).

| Template | Roles | Pages |
|---|---|---|
| `weather` (text) | `weather` (type weather), `station` (weatherflow), `hazards`, `indoor` and `outdoor` (a temperature sensor of a Home Assistant source) | Now, Next hours, Next days, Forecast graphs (temperature, feels like, rain chance and amount, wind), Around (sun and moon, pressure, indoor and outdoor temperature, earthquakes, air quality and pollen, space weather, alerts). The same as `weather.yaml` below, kept equal by `tests/test_templates.py` |
| `weather-graphics` | `weather`, `station` | the full-screen weather pictures (docs/weather.md): `dashboard` from the station, else the weather source; `pro` only with a station. Text displays show the boxes |

In the Around page the indoor/outdoor box needs an `indoor` sensor (outdoor: the `outdoor` sensor, else the station, else
the weather source), and the air quality box needs the weather source's **air quality and pollen** option. The sensor
lists show the temperature sensors the Home Assistant source has published (display label or listed entities), so the
source has to be running. Records of the day are not shown: no source gives them.

| File | Page and dashboard | Sources (ids) |
|---|---|---|
| `overview.yaml` | `example-overview`: source strip, problems, clock, cluster, Icinga and Tailscale summaries | `clock`, `k8s`, `icinga`, `ts` |
| `kubernetes.yaml` | `example-kubernetes`: cluster summary, nodes with meters, workloads, unhealthy pods, problems | `k8s` |
| `network.yaml` | `example-network`: UniFi summary, WAN uplinks and devices, Tailscale devices, DNS resolver times, time servers, BGP sessions, LibreNMS alerts, problems | `unifi`, `ts`, `dns`, `ntp`, `rt` (mikrotik), `librenms` |
| `power.yaml` | `example-power`: UPS summary and detail, a host's CPU, memory, load and alerts, problems | `ups` (nut), `glances` |
| `backups.yaml` | `example-backups`: one row per backup job, a summary and the jobs that are late or down | `hc` (healthchecks, tag `backup`) |
| `syncthing.yaml` | `example-syncthing`: folders out of sync, devices away and the problems of one Syncthing instance | `sync` (syncthing) |
| `home.yaml` | `example-home`: Home Assistant entities by area, climate, weather, presence, updates | `ha` |
| `quiet.yaml` | `example-quiet`: a big clock, the weather, one line per source and a small problems box, for the evening | `clock`, `ha` |
| `weather.yaml` | dashboards `example-weather` (five text pages: `example-weather-now`, `-hours`, `-days`, `-charts` and `-around`: current weather, a station, wind, history, forecast and forecast graphs, alerts, sun and moon, pressure, earthquakes, space weather), `example-weather-wall` (the pixel weather widgets on a 192x54 graphics display, docs/weather-widgets.md) and `example-weather-pro` (the page Weather (pro): meteogram, station plot, METAR-style line, observation table, wind limit and crosswind, docs/weather-pro.md) | `wx` (weather), `wf` (weatherflow), `hz` (hazards); each optional |
| `sources.yaml` | placeholder sources with the ids above (all but `clock` disabled) | |

The page files hold only `pages:` and `dashboards:`, so importing one never touches your sources. A box names its
source by id (for example `k8s.nodes`): if your sources have these ids the page works at once; if not, a box says
that its source does not exist, and you change the box's source in the page editor (or the id in the file before
importing).

## Import one

1. On a new installation, import `sources.yaml` first: it creates every source the examples use, **disabled**, with
   placeholder addresses and no credentials. An import replaces the options of a source with the same id, so skip
   this file (or delete the lines of the ids you already have) when you have sources of your own.
2. Open **Settings > Import and export**, choose a page file and press **Preview (dry run)** to see the diff.
3. Import. Pages and dashboards are named `example-*`, so nothing you have is overwritten.
4. Open **Sources**, enter each source's address and token or password, and enable it; delete the ones you do not
   have. A box whose source is missing or disabled says so in red.
5. Add the dashboard to a display (**Displays**), or press its page key.

From a shell: `ttywall config import examples/dashboards/sources.yaml`, then
`ttywall config import examples/dashboards/overview.yaml`.

## Notes

- The weather pages are text pages and work on every display. The pages `example-weather-wall` and Weather (pro) hold pixel boxes on graphics displays and draw their text versions everywhere else. A box whose source you do not have
  (no station, no hazards) shows that its source is missing: delete it in the page editor or give the source its id.

- The grid is 24 by 12 cells, scaled to the display. The pages are laid out for 240x67 (every box gets at least its
  widget's smallest size there) and also render at 160x45, where boxes shrink and table columns drop by priority as
  on any page. Golden frames of every example at both sizes are in `tests/golden/example_*`.
- For the evening, add a schedule (**Schedules** in the web interface) that switches a display to the quiet
  dashboard and turns flashing off; it is not in `quiet.yaml` because a schedule without `displays` acts on every
  display. In YAML:

  ```yaml
  schedules:
    quiet-night:
      displays: [desk-1]
      start: "21:00"
      end: "07:00"
      set: {dashboard: example-quiet, flash: false}
  ```
- A dashboard can show a KPI strip: one row under the header with up to eight values from any source's facts or
  items, coloured by their thresholds (the options of the core `value` widget). It shows only when the page keeps
  six rows below it; a narrow screen shows the first cells that get ten columns each, and a video wall shows the
  strip of the lead display's dashboard across its whole width. Set it in the dashboard editor (Pages > Dashboards >
  KPI strip: source, fact or item, label, unit, thresholds, order, with a live preview) or in YAML:

  ```yaml
  dashboards:
    example-overview:
      kpi:
        - {source: glances, fact: mem, label: mem, unit: "%", thresholds: {warn: 80, crit: 95}}
        - {source: glances, fact: cpu, label: cpu, unit: "%", trend: true}
  ```
- `tests/test_example_dashboards.py` imports every file and renders every page, so the examples stay valid when
  widgets or options change.
