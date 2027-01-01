# Grid mix plugin (`gridmix`)

How the electricity of a country or zone is made right now: wind, solar and the rest by source, the renewable share,
and (in Europe and Great Britain) the greenest hours to come. For schools, energy co-operatives, offices and curious
households. It is about a region's public feed, not about your house: for that see the
[`energy`](energy.md) plugin and its relatives.

Read-only: only `GET` requests. Text widgets, a picture box and the full-screen [Grid now page](#grid-now-page).

![The Grid now page, synthetic data](../images/gridmix.webp)

The `gridmix.mix` box on a graphics display:

![The gridmix.mix box](../images/gridmix-box.webp)

## Grid now page

A page for a lobby, a classroom or a kitchen (`graphics: {scene: gridmix}`; in the web interface **Pages > New page >
Grid now page**):

- the renewable share now as one big number, its split by source against the rest, solar, wind, load and fossil;
- the day as a stacked chart (renewables at the bottom, fossil on top) to tomorrow midnight: measured up to now, then
  the forecast dimmed with dashed edges, the load as a line;
- under it one cell per hour (brighter is greener) with the best four hours in a row of each day;
- the mix now, the greenest hours today and tomorrow, and what tomorrow is expected to bring.

```yaml
pages:
  grid:
    graphics: {scene: gridmix, source: grid}
displays:
  lobby: {pages: [grid], mode: graphics}
```

| Page option | Default | Description |
|---|---|---|
| `source` | | A `gridmix` source |
| `title` | `Grid now` | Heading, at most 40 characters |
| `tz` | the region's | Time zone of the clock and of "today" |
| `hour_format` | `inherit` | `24h`, `12h` or the server's setting |
| `hero` | `renewable` | The big number: `renewable` share, `wind_solar` only, or `carbon` intensity (where the provider gives it) |
| `stack` | renewables below, fossil on top | Sources from the bottom of the chart up, for example `[hydro, wind, solar]`; the others follow |
| `alerts` | `true` | The coloured border while there is a problem |

What the page shows depends on the provider:

- **Forecast:** after now only wind, solar and load are forecast; hydro, biomass and other renewables are held at
  their last value and fossil sources are not drawn. The forecast share under the chart is the provider's.
  Energy-Charts publishes tomorrow during the day; until then tomorrow stays empty and says so.
- **Great Britain** has shares, not megawatts: the chart goes to 100 % and the hourly cells and greenest hours are
  carbon intensity. Its forecast of the mix exists only for a numbered region.
- **USA** has a load forecast only: the chart ends tonight, tomorrow says there is no forecast, and the greenest hours
  are those of today so far.
- **Québec** publishes no forecast at all: the chart shows the last 24 hours up to the newest value, without the lane
  of hours, and one card takes the place of the greenest hours and of tomorrow: highest and lowest generation with
  their times, and the wind peak. The text `day` widget shows the same 24 hours.
- A source that the provider usually publishes but does not have yet for the period shown is `---`, "not published
  yet", never zero; the renewable share says what it leaves out ("without thermal, published later").
- A source that is stale or failed, or whose newest value is older than 6 hours, is drawn grey with the reason; no
  greenest hours and no outlook are given then.

Text displays get the `now`, `share` and `day` widgets of the source instead.

## Providers

| `provider` | Region (`zone`) | Key | Data licence | Credit on the wall | Step |
|---|---|---|---|---|---|
| `energy_charts` (default) | European countries: `de` (default), `fr`, `es`, `uk`, `eu`, `all` ... | none | CC BY 4.0, checked in every answer | Energy-Charts.info | 15 min |
| `carbon_intensity` | Great Britain (empty), or a region number `1` to `18` | none | CC BY 4.0 | National Energy System Operator, Carbon Intensity API | 30 min |
| `eia` | USA, per balancing authority: `CISO`, `ERCO`, `PJM`, `MISO`, `US48` (the lower 48 states) ... | free | U.S. government data, public domain | Source: U.S. Energy Information Administration | 1 h |
| `hydroquebec` | Québec (empty) | none | **CC BY-NC 4.0: non-commercial use only** | Hydro-Québec | 1 h |

The credit and the licence are printed on the boxes; no option hides them.

**Québec:** Hydro-Québec publishes this data for **non-commercial use only**
([CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)). Do not use `provider: hydroquebec` on a wall
with a commercial purpose.

**Energy-Charts:** the data is CC BY 4.0 "unless stated otherwise", and every answer names its licence. When the
answer for a zone says anything else (or nothing), the source fails with "not published under CC BY 4.0" and shows
nothing of it.

Terms: [Energy-Charts API](https://api.energy-charts.info/),
[Carbon Intensity API terms](https://github.com/carbon-intensity/terms),
[EIA copyrights and reuse](https://www.eia.gov/about/copyrights_reuse.php),
[Hydro-Québec dataset](https://donnees.hydroquebec.com/explore/dataset/production-electricite-quebec/).

## The account to create

None for Energy-Charts, Carbon Intensity and Hydro-Québec. For `eia`, register an e-mail address at
<https://www.eia.gov/opendata/register.php> and put the key that arrives in the secret `api_key`. The key can read
public data only. It is sent in the `X-Api-Key` header, never in a URL.

The ttywall host must reach `api.energy-charts.info`, `api.carbonintensity.org.uk`, `api.eia.gov` or
`donnees.hydroquebec.com`.

## Configuration

```yaml
plugins:
  - id: grid
    type: gridmix
    zone: fr
  - id: grid-usa
    type: gridmix
    provider: eia
    zone: CISO
    api_key_file: /run/secrets/eia_key
```

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `provider` | `energy_charts` / `carbon_intensity` / `eia` / `hydroquebec` | `"energy_charts"` | **Provider.** energy_charts: European countries. carbon_intensity: Great Britain. eia: USA (needs a free API key). hydroquebec: Québec, for NON-COMMERCIAL use only (its data is CC BY-NC 4.0) |
| `zone` | string |  | **Zone.** Europe: a country code (de, fr, uk, eu; empty: de). Great Britain: empty, or a region number 1-18. USA: a balancing authority (CISO, ERCO, PJM, US48). Québec: empty |
| `renewable` | list of text | `["wind", "solar", "hydro", "geothermal", "biomass", "other_renewable"]` | **Counts as renewable.** |
| `stale_after` | integer | `0` | **Too old after.** The source fails (a problem on the wall) when the provider's newest value is older than this; 0: never (minutes) |
| `timezone` | string |  | **Time zone.** For times and for where the day starts. Empty: the region's own where the provider says it, else the server's |
| `url` | string (uri) |  | **Service URL.** Only for a mirror of your own or a test server *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Only for provider eia: the free key from eia.gov/opendata (registration by e-mail) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What the numbers mean

- **The mix** is the newest period the provider has published completely. Providers fill in the last periods source by
  source, so a half-filled one is not shown.
- **Share** of a source is its part of all generation in the mix. Pumped storage that is charging, and exports, are
  not generation and are left out (Energy-Charts) or count as 0 (EIA). Great Britain's mix includes imports.
- **Renewable share** is the sum of the sources in `renewable` against the load (Energy-Charts, EIA), against all
  supply including imports (Carbon Intensity) or against generation (Hydro-Québec, which publishes no load). The
  widgets say which. It can pass 100 % where a country exports.
- **Carbon Intensity gives percent, never megawatts**: the widgets show shares.
- **Not published yet:** a source that is in at least half of the periods the provider sent, without gaps up to its
  last value, but not in the period shown, is unknown there, not zero. One that comes and goes is not counted as late. Fossil is `---` while a fossil source is missing, and the renewable share says
  "without ..., published later" when the missing source changes it (against the load only a renewable one does).
- **Hydro-Québec** publishes thermal generation several hours late, so it is usually `---` for the newest value. Its
  thermal generation is called "Thermal" (the key is `gas`).
- **Greenest hours**: the best four hours in a row within the next 24 hours of the provider's forecast (highest
  renewable share in Europe, lowest carbon intensity in Great Britain). None for the USA and Québec.

## Request rate

Never more often than the provider's own step (table above), whatever `interval` says. Per refresh: Energy-Charts one
request for the mix, plus four an hour for the forecast; Carbon Intensity two; EIA two; Hydro-Québec one. `ETag` and
`Cache-Control` are honoured, and after 403, 429 or a server error ttywall waits (`Retry-After` is honoured).
Energy-Charts limits requests per address and endpoint, so several sources for the same provider share that budget.

## What counts as a problem

Nothing about the mix itself: a low renewable share is not a problem of the wall. A source that cannot be read is the
usual problem. With `stale_after` set, a newest value older than that many minutes fails the source too.

## Widgets

All render from 40x8. Only `mix` has options: `hour_format` (`24h`, `12h`) and `pixels` (`auto`, `off`).

| Widget | Shows |
|---|---|
| `now` | One line per source (power, share, bar), wind and solar first; renewable share, load, carbon intensity |
| `share` | The renewable share as one big number, its change in the last hour and the greenest hours |
| `day` | Wind, solar and load (or the renewable share) from midnight to midnight; the forecast is dim |
| `mix` | As `share`; on graphics displays a picture with the share, solar, wind and the stacked day |

## Facts

For value widgets and rules: `region`, `zone`, `provider`, `unit` (`MW` or `%`), `at`, `mix` (`key`, `name`, `mw`,
`pct`, `renewable`), `wind_mw`, `solar_mw`, `load_mw` (where the provider has them), `wind_pct`, `solar_pct`,
`renewable_pct`, `share_of`, `renewable_change_1h`, `carbon_g_kwh` (Great Britain), `greenest_from`, `greenest_to`,
`greenest_start`, `greenest_value`, `greenest_measure`, `missing` (`key`, `name`, `renewable`: sources not published
yet) and `share_without` (the names the share leaves out), `credit`, `licence`, `credit_required`.

Series (for the graph widget): `day.<source>`, `day.load`, `day.renewable`, `day.carbon` and `forecast.wind`,
`forecast.solar`, `forecast.load`, `forecast.renewable`, `forecast.carbon`, where the provider has them. The history
comes with the provider's answers, so it is there right after a restart.
