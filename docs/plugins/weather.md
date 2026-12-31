# Weather plugin (`weather`)

![Weather page](../images/weather.webp)

Shows the weather at one place: current conditions, the next hours and the next days, from
[Open-Meteo](https://open-meteo.com/) (public, **no account and no key** for non-commercial use). It can also show the
official weather alerts of the US National Weather Service, Environment Canada or MeteoAlarm (Europe), see
[Weather alerts](#weather-alerts); off by default. Read-only: it only issues `GET` requests.

Open-Meteo's free service is for non-commercial use with fair-use limits; one poll every 15 minutes (the default)
is far below them, and its "current" values update at that rate anyway. Use `url` for your own Open-Meteo server.
A shop or other business needs a [paid plan](https://open-meteo.com/en/pricing): put its key in the secret `api_key`
and the requests go to the `customer-` hosts of Open-Meteo.

## The account to create: none

Only the place, as the **secret** `location` (`lat,lon` in decimal degrees, e.g. `48.8584,2.2945`, or a Maidenhead grid square
(locator) of 4, 6 or 8 characters such as `JJ00aa`, which means its centre). It is required. 4 characters cover about
2 by 1 degrees: accepted, but 6 or more are better for local weather.

```yaml
sources:
  - id: weather
    type: weather
    name: Home
    location_env: TTYWALL_WEATHER_LOCATION   # or location_file: /run/secrets/weather-location
```

## Privacy: the location

Where you live is private, so the place is a write-only secret like a password: encrypted in the settings store,
never shown back in the web interface, and not in exports or unencrypted backups. ttywall sends it, rounded to four
decimals, only to Open-Meteo (the forecast and, with `air_quality: true`, the air quality service) and (with `alerts: nws`) to NWS, which need it to answer.
Environment Canada and MeteoAlarm are **not** told the place (see below). It is not put in facts, items,
the screen, logs or error texts: without `name` the place shows as "Weather", never as coordinates. An invalid value
fails the source with a message that does not quote it. Nothing else is sent but the units, the time zone and the
number of hours and days.

## Weather alerts

Each active alert is an item `alert/<hash>`, so it is in the problem list, the `problems` widget and the count of the
`current` widget like any other. `alerts` picks one provider:

| `alerts` | Covers | What is sent, to whom | Needs |
|---|---|---|---|
| `nws` | United States | the place, to `api.weather.gov` | nothing more |
| `canada` | Canada | nothing about you, to `api.weather.gc.ca`: all of the country's alerts are downloaded and matched against their polygons here | nothing more |
| `meteoalarm` | the European countries in the `alert_country` list | the country only (it is in the address), to `feeds.meteoalarm.org` | `alert_country` and the secret `alert_area` |

All requests carry the User-Agent `ttywall (+https://github.com/mzac/ttywall)`; none needs a key.

```yaml
sources:
  - id: weather
    type: weather
    location_env: TTYWALL_WEATHER_LOCATION
    alerts: meteoalarm
    alert_country: austria
    alert_area_env: TTYWALL_WEATHER_ALERT_AREA   # a code such as XX001, or the area name; several with ';'
```

**The warning area (MeteoAlarm).** The feeds name areas instead of drawing them, so the area is matched by its code
(`EMMA_ID`; the feed's own `NUTS3` and similar codes work too) or by its exact name. Open
[meteoalarm.org](https://meteoalarm.org), click your area and take the code from the address (`geocode=EMMA_ID:...`)
or the name from the page. Because it says roughly where you live it is a write-only secret. A wrong value is not
reported: it simply matches no alert, so check it once while your area has a warning.

**An active alert names its area.** The published text is shown unchanged and it contains the area ("... Warning issued
for Austria - ..."), on the wall and wherever problems go (web interface, API, MQTT, notifications). That is a district, never your
coordinates, and only while an alert is active. Environment Canada alerts name their region in the same way.

**How often.** With `canada` or `meteoalarm` the alerts are read at least every 5 minutes, also when `interval` (the
weather poll) is longer. The download is the whole country each time: about 1 MB compressed for Canada on a winter
day, up to a few MB for a large European country; more in a storm. The limit is 16 MiB per answer; a feed over it
shows "alerts unavailable". MeteoAlarm asks for at most 10 minutes of delay, so keep it so.

**Updates, cancellations, expiry.** Only actual alerts, not tests or exercises. A newer message of the same alert
replaces the older one and keeps its key (an acknowledgement stays until the severity rises; a MeteoAlarm warning
acknowledged before it begins is a new item once it is in force). An ended or cancelled
alert and one past its expiry time are removed; so is one the provider stops listing. An alert Environment Canada
marks as replaced is kept only when no other alert published at the same time or later is listed for the place. When
one read fails, the alerts of the last good one stay for up to 10 minutes, next to the "alerts" item that says what
failed. At most 20, the most severe first.

**Severity** (`alert_severity`, the same setting for all three; `ok` hides that level): MeteoAlarm yellow is
`moderate`, orange `severe`, red `extreme`, green is no warning; Environment Canada's yellow, orange and red risk
colours map the same way, and without a colour a warning is `severe`, a watch or advisory `moderate`, a statement
`minor`.

**Language.** English. `alert_language: fr` gives French for Canada. National-language MeteoAlarm texts are not used.

**Terms and attribution.**

Boxes of this source carry the credit "Open-Meteo.com, CC BY 4.0" on their bottom line when it fits (always in the details view, `i`).

- Environment Canada: [ECCC Data Server End-use Licence](https://eccc-msc.github.io/open-data/en/licence/); the
  content of an alert must not be altered. ttywall shows the alert's name and area as published (not the long text),
  and "Data Source: Environment and Climate Change Canada" on the `current` widget; each item says ECCC and the time
  of issue. [Usage policy](https://eccc-msc.github.io/open-data/en/usage-policy/): under one request a second.
- MeteoAlarm: [terms](https://meteoalarm.org/en/live/page/terms-and-conditions) (CC BY 4.0 with conditions). ttywall
  shows the alert's title unchanged, the name of the country's weather service, the time of issue (and the start, for a warning that has not begun) and
  `www.meteoalarm.org`. If others see your display, publish their disclaimer with it: "Time delays between this website
  and the www.meteoalarm.org website are possible. For the most up-to-date awareness information as published by the
  participating National Meteorological and Hydrological Services, please refer to www.meteoalarm.org."

Do not rely on a wall display for your safety.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `name` | string |  | **Place name.** Shown on the current widget. Empty: Weather (never the coordinates) |
| `units` | `metric` / `imperial` | `"metric"` | **Units.** metric: C, km/h, mm. imperial: F, mph, inch |
| `wind_unit` | `kmh` / `ms` / `mph` / `kn` |  | **Wind speed unit.** Empty: km/h (metric) or mph (imperial) |
| `timezone` | string | `"auto"` | **Time zone.** IANA name such as Europe/Paris, or auto (the place's own zone) |
| `days` | integer | `7` | **Forecast days.** |
| `hours` | integer | `24` | **Forecast hours.** |
| `air_quality` | boolean | `false` | **Air quality and pollen.** Also ask the Open-Meteo air quality service (one more request per poll, the same place) for the air quality index, particles and gases and, in Europe, pollen |
| `alerts` | `none` / `nws` / `canada` / `meteoalarm` | `"none"` | **Weather alerts.** Official alerts for the place, each one an item (a problem from warn up). nws: US National Weather Service. canada: Environment Canada (matched here, the place is not sent). meteoalarm: Europe; also set the country and the secret warning area. MeteoAlarm: time delays between this display and www.meteoalarm.org are possible |
| `aqi_scale` | `eu` / `us` | `"eu"` | **Air quality index.** eu: the European index (0-100 and above). us: the US AQI (0-500) |
| `alert_country` | `andorra` / `austria` / `belgium` / `bosnia-herzegovina` / `bulgaria` / `croatia` / `cyprus` / `czechia` / `denmark` / `estonia` / `finland` / `france` / `germany` / `greece` / `hungary` / `iceland` / `ireland` / `israel` / `italy` / `latvia` / `lithuania` / `luxembourg` / `malta` / `moldova` / `montenegro` / `netherlands` / `norway` / `poland` / `portugal` / `republic-of-north-macedonia` / `romania` / `serbia` / `slovakia` / `slovenia` / `spain` / `sweden` / `switzerland` / `ukraine` / `united-kingdom` |  | **MeteoAlarm country.** With alerts: meteoalarm. Only the country is in the request |
| `alert_language` | `en` / `fr` | `"en"` | **Alert language (Canada).** Language of Environment Canada alerts. MeteoAlarm is English |
| `alert_severity` | group |  | **Alert severity mapping.** What each alert severity means here; ok hides that alert. MeteoAlarm yellow is moderate, orange severe, red extreme; Canada yellow, orange and red the same, else warning severe, watch and advisory moderate, statement minor *Advanced.* |
| `alert_severity.extreme` | `ok` / `info` / `warn` / `crit` | `"crit"` | **extreme.** |
| `alert_severity.severe` | `ok` / `info` / `warn` / `crit` | `"warn"` | **severe.** |
| `alert_severity.moderate` | `ok` / `info` / `warn` / `crit` | `"info"` | **moderate.** |
| `alert_severity.minor` | `ok` / `info` / `warn` / `crit` | `"info"` | **minor.** |
| `nws_events` | list of text |  | **NWS: only these events.** With alerts: nws. One event name per line, * allowed (Tornado Warning, *Flood*). Empty: all events *Advanced.* |
| `nws_events_ignore` | list of text |  | **NWS: ignore these events.** Same form; wins over the list above *Advanced.* |
| `url` | string (uri) | `"https://api.open-meteo.com"` | **Open-Meteo URL.** Only for your own Open-Meteo server *Advanced.* |
| `canada_url` | string (uri) | `"https://api.weather.gc.ca"` | **Environment Canada URL.** *Advanced.* |
| `meteoalarm_url` | string (uri) | `"https://feeds.meteoalarm.org"` | **MeteoAlarm feeds URL.** *Advanced.* |
| `nws_url` | string (uri) | `"https://api.weather.gov"` | **NWS URL.** *Advanced.* |
| `air_url` | string (uri) | `"https://air-quality-api.open-meteo.com"` | **Air quality URL.** Only for your own Open-Meteo server *Advanced.* |
| `warn_temp_above` | number |  | **Warn: temperature above.** Problem for a forecast temperature at or above this, in the source's temp unit. Unset: off *Advanced.* |
| `crit_temp_above` | number |  | **Critical: temperature above.** Problem for a forecast temperature at or above this, in the source's temp unit. Unset: off *Advanced.* |
| `warn_temp_below` | number |  | **Warn: temperature below.** Problem for a forecast temperature at or below this, in the source's temp unit. Unset: off *Advanced.* |
| `crit_temp_below` | number |  | **Critical: temperature below.** Problem for a forecast temperature at or below this, in the source's temp unit. Unset: off *Advanced.* |
| `warn_wind` | number |  | **Warn: wind.** Problem for a forecast wind speed at or above this, in the source's wind unit. Unset: off *Advanced.* |
| `crit_wind` | number |  | **Critical: wind.** Problem for a forecast wind speed at or above this, in the source's wind unit. Unset: off *Advanced.* |
| `warn_gust` | number |  | **Warn: gusts.** Problem for a forecast gust at or above this, in the source's wind unit. Unset: off *Advanced.* |
| `crit_gust` | number |  | **Critical: gusts.** Problem for a forecast gust at or above this, in the source's wind unit. Unset: off *Advanced.* |
| `warn_rain` | number |  | **Warn: rain.** Problem for forecast rain over the whole window at or above this, in the source's rain unit. Unset: off *Advanced.* |
| `crit_rain` | number |  | **Critical: rain.** Problem for forecast rain over the whole window at or above this, in the source's rain unit. Unset: off *Advanced.* |
| `warn_hours` | integer | `24` | **Thresholds look ahead.** Hours of the forecast the thresholds above judge (at most Forecast hours) (hours) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | The place as 'lat,lon' in decimal degrees, e.g. 48.8584,2.2945, or a grid square (locator, such as JJ00aa; 6 or more characters are better for local weather) (required; write-only, sent only to Open-Meteo and, with alerts: nws, to NWS) | `location_file: /path` or `location_env: VARIABLE` |
| `api_key` | An Open-Meteo customer API key (needed for commercial use); requests then go to the customer hosts | `api_key_file: /path` or `api_key_env: VARIABLE` |
| `alert_area` | For alerts: meteoalarm: your warning area, as the area code (EMMA_ID, such as XX001) or the area name as MeteoAlarm writes it; several separated by ';' (write-only, matched here, never sent) | `alert_area_file: /path` or `alert_area_env: VARIABLE` |
<!-- END GENERATED:options -->

**NWS events.** `nws_events` keeps only the named events (`Tornado Warning`, `*Flood*`; case does not matter, `*`
matches anything), `nws_events_ignore` drops them and wins. They apply to `alerts: nws` only, before the limit of 20.

## Forecast thresholds

Off until you set one. Each pair makes one item, `ok` until the forecast of the next `warn_hours` hours (default 24, at
most `hours`) reaches the value:

| Options | Item | Judges |
|---|---|---|
| `warn_temp_above`, `crit_temp_above` | `forecast/heat` | the highest hourly temperature |
| `warn_temp_below`, `crit_temp_below` | `forecast/cold` | the lowest hourly temperature |
| `warn_wind`, `crit_wind` | `forecast/wind` | the strongest hourly wind speed |
| `warn_gust`, `crit_gust` | `forecast/gust` | the strongest hourly gust |
| `warn_rain`, `crit_rain` | `forecast/rain` | the rain of all those hours together |

Values are in the source's units (`units`, `wind_unit`): changing the units does not convert your thresholds. The items
read the `hourly` rows of the [weather data contract](../weather-contract.md). Without such values the item is
`unknown`. These are model forecasts, not official warnings.

## What counts as a problem

| Condition | Severity |
|---|---|
| The current weather | never a problem: item `current` is always `ok` (it carries the text) |
| A forecast threshold you set is reached ([Forecast thresholds](#forecast-thresholds)) | warn / crit |
| A weather alert (`alerts`) | by the alert's severity, mapped by `alert_severity`: extreme crit, severe warn, moderate info, minor info by default; `ok` hides that severity. See [Weather alerts](#weather-alerts) |
| The alert provider unreachable or unreadable | item `alerts` is `unknown` ("NWS answered HTTP 503"); the weather stays fresh |
| Open-Meteo unreachable, HTTP error, malformed answer | the source is `failed`: the last data stays on screen with its age, nothing is invented |

For a threshold on the current values use a `value` widget with thresholds on the facts below.

## Facts (for the `value` widget and rules)

`temperature`, `apparent`, `humidity` (%), `wind`, `wind_gust`, `wind_dir` (degrees), `precipitation`, `pressure`
(hPa), `condition` (text), `weather_code` (WMO), `is_day`, `high`, `low`, `rain_chance` (today, %), `temp_unit`,
`wind_unit`, `rain_unit`, `place`, `observed` (local time of the reading), `alerts` (count, with `alerts` set), `alerts_source` (the attribution, Canada and MeteoAlarm),
and `hourly` / `daily` (lists for the widgets; an hour has `temp`, `pop`, `feels`, `rain`, `wind` and `gust`), today's
`sunrise_ts` and `sunset_ts` (epoch seconds) and `day_length_change` (minutes, from today to tomorrow: the forecast has no yesterday). The `strip` text is such as `21C Partly cloudy`.
The core `forecast` widget with `mode: chart` graphs the hours ([weather widgets](../weather-widgets.md)).
There are no `latitude`/`longitude` facts: the place stays private.

With `air_quality: true` one more request per poll asks `air-quality-api.open-meteo.com` for the same place and adds
`aqi` and `aqi_scale` (`eu`, the default, or `us`, option `aqi_scale`), `pm2_5`, `pm10`, `ozone`, `no2`, `so2` (ug/m3) and the
pollen sums `pollen_tree` (alder, birch, olive), `pollen_grass`, `pollen_weed` (mugwort, ragweed) in grains/m3. Pollen is
only modelled for Europe; elsewhere those facts are left out. If the air quality service fails the weather stays fresh and
the fact `air_error` says why. The `air_quality` widget shows them.

## Widgets

| Widget | Shows |
|---|---|
| `current` | Place, temperature (in big digits when the box is at least 10 rows high) and condition, feels-like, humidity, wind with compass direction and gust, rain now, today's amount and chance, today's high/low, the number of alerts. From 30x6 |
| `hourly` | The next hours as columns: hour, temperature, condition tag, rain chance and a temperature sparkline. Option `step` (hours per column, default 3) |
| `daily` | The next days as columns: weekday and date, high, low, condition tag, rain chance and amount, and high/low bars on one shared scale ([temperature colours](../weather-widgets.md#temperature-colours-and-bars)) |
| `problems` | The alerts (and a failed alert check) of this source |
| `station_plot`, `metar_line`, `wind_components` | the professional panels of the weather data contract (pixel boxes on graphics displays, text elsewhere): [docs/weather-pro.md](../weather-pro.md). Without a history or a wind limit here, the meteogram, observation table and wind limit panels are not offered; Open-Meteo values are model values, not an observation |

Conditions are drawn as plain ASCII tags (`CLR`, `PCLD`, `CLD`, `FOG`, `DRZL`, `RAIN`, `SHWR`, `SNOW`, `ICE`, `TSTM`),
so every glyph profile shows them; only the sparklines use the profile's glyphs. The number of columns follows the
width of the box.

## Request rate

One `GET /v1/forecast` per poll (default every 15 minutes), plus one `GET /alerts/active?point=...` with
`alerts: nws`; with `canada` or `meteoalarm` one alert download at least every 5 minutes (Canada: pages of 500 alerts).
The NWS requests carry the User-Agent `ttywall (+https://github.com/mzac/ttywall)`, which NWS asks
for; no personal data is sent.

## Weather data contract

This source fills the shared weather facts described in [weather-contract.md](../weather-contract.md) (the fields it fills are its `weather_fields`), so the core `wind`, `trend` and `forecast` widgets and the weather pages work with it.
