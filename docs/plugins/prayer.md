# Prayer times plugin (`prayer`)

Today's prayer times with a countdown to the next one, for mosques, prayer rooms, community centres and homes. The
times are calculated on the ttywall server from the sun's position, or read from a timetable your community enters.
No network, no account, and it works on text displays.

![The Prayer times page](../images/prayer.webp)

**People rely on these times. Compare them with your community's timetable before you trust a wall with them.** The
conventions below are the values other people publish; none was confirmed with the body it is named after for this
plugin. Where your community differs, enter its timetable (it wins) or use `adjust`.

Read-only: nothing is requested and nothing is changed anywhere. Names are in Latin letters: neither the bundled fonts
nor the Linux console shape Arabic script.

## The account to create

None: no account, no permission and no network access.

## The place (`location`)

A secret, as for [weather](weather.md): `lat,lon` in decimal degrees or a grid square. It is used only for the
calculation; it is never shown, logged, published as a fact or sent anywhere. It is not needed when the timetable has
every day. The place's height is not used.

## Methods

The sun's angle below the horizon at which Fajr begins and Isha begins. Both tables listed under references give the
same values.

| `method` | Convention | Fajr | Isha |
|---|---|---|---|
| `mwl` (default) | Muslim World League | 18° | 17° |
| `isna` | Islamic Society of North America | 15° | 15° |
| `egypt` | Egyptian General Authority of Survey | 19.5° | 17.5° |
| `umm_al_qura` | Umm al-Qura, Makkah | 18.5° | 90 min after Maghrib, 120 in Ramadan |
| `karachi` | University of Islamic Sciences, Karachi | 18° | 18° |
| `singapore` | Majlis Ugama Islam Singapura | 20° | 18° |
| `custom` | yours | `fajr_angle` | `isha_angle` or `isha_minutes` |

References:

- PrayTimes.org, "Prayer Times Calculation": <https://praytimes.org/docs/calculation> (the table of methods, the Asr
  rule and the high latitude rules)
- AlAdhan, "Calculation methods": <https://aladhan.com/calculation-methods>

How they are tested (`tests/plugins/fixtures/prayer/published.json`): every preset against the times the AlAdhan
calculator publishes for invented places, and `singapore` also against the official "Muslim Prayer Timetable 2027" of
Majlis Ugama Islam Singapura on <https://data.gov.sg/collections/2312/view> (Singapore Open Data Licence). The times
agree within 2 minutes. That shows the calculation does what the angles say; it does not show that your community uses
them. Published timetables often add a few minutes of caution of their own.

Other rules:

- Dhuhr is the sun's highest point. Maghrib is sunset. Starts are rounded up to the minute and sunrise down.
- `asr`: `standard` (a shadow is the object plus its noon shadow) or `hanafi` (twice the object plus it).
- `high_latitude`: where the sun does not go low enough, or only very late, Fajr and Isha are limited to a part of the
  night: `angle` (default: the angle divided by 60), `middle_of_night`, `one_seventh`, or `none`. The page says when
  the rule set a time today. Where the sun does not rise or set at all, no rule helps and the times show `–`: use a
  timetable.
- The Hijri date is the tabular calendar and can differ by a day from a local sighting: `hijri_offset`. It changes at
  midnight, not at Maghrib.

## Your timetable

`timetable` takes CSV lines, typed or pasted into the form (comma, semicolon or tab, so a paste from a spreadsheet
works), at most 800 lines:

```
date,fajr,sunrise,dhuhr,asr,maghrib,isha
2027-03-01,05:12,06:38,12:20,15:31,18:02,19:25
2027-03-02,05:10,,12:20,,18:04,
```

The first line may name the columns; without it they are in the order above. Dates are `YYYY-MM-DD`, times `HH:MM`
(24 hours) in the source's time zone; an Isha before 04:00 is in the night after that date. What the table has wins
over the calculation, cell by cell, and `adjust` does not change it. An empty cell or a day that is not in the table
is calculated, and marked; without a `location` it stays empty.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `method` | `mwl` / `isna` / `egypt` / `umm_al_qura` / `karachi` / `singapore` / `custom` | `"mwl"` | **Method.** The convention for Fajr and Isha; ask your community which one it follows |
| `asr` | `standard` / `hanafi` | `"standard"` | **Asr.** standard (shadow = object + noon shadow) or hanafi (twice the object) |
| `high_latitude` | `angle` / `middle_of_night` / `one_seventh` / `none` | `"angle"` | **High latitude rule.** Limits Fajr and Isha to a part of the night when the sun does not go low enough, or only very late |
| `place` | string |  | **Place name.** Shown on the page, e.g. the name of the prayer room |
| `timezone` * | string |  | **Time zone.** Of the place: the times are shown in it |
| `hour_format` | `24h` / `12h` |  | **Clock.** Empty: 24h in the boxes, the server's setting on the page |
| `congregation` | list of rows |  | **Congregation.** A fixed time (13:00) or minutes after the start (+10); jumuah is the Friday prayer |
| `adjust` | list of rows |  | **Adjust.** Minutes added to a calculated time |
| `timetable` | list of text |  | **Timetable.** CSV lines, which win over the calculation: date,fajr,sunrise,dhuhr,asr,maghrib,isha (YYYY-MM-DD, HH:MM) |
| `hijri_offset` | integer | `0` | **Hijri date, days.** Added to the calculated Hijri date to follow a local sighting (days) |
| `notify_before` | integer | `0` | **Announce before.** An info item this many minutes before a prayer. 0: none (min) |
| `fajr_angle` | number |  | **Fajr angle.** Method custom: degrees of the sun below the horizon *Advanced.* |
| `isha_angle` | number |  | **Isha angle.** Method custom: degrees below the horizon *Advanced.* |
| `isha_minutes` | integer |  | **Isha after Maghrib.** Method custom: minutes, instead of an Isha angle (min) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | The place as 'lat,lon' in decimal degrees, e.g. 48.86,2.35, or a grid square (write-only, used only for the calculation, never shown or sent anywhere). Not needed when your timetable has every day | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing. With `notify_before` an `info` item appears that many minutes before each prayer (it can hold a page rotation
or ring a bell through your rules). A source that cannot calculate is the usual problem.

## Widgets

Both render from 40x8 and have no options.

| Widget | Shows |
|---|---|
| `today` | The day's times with the congregation times, the next one highlighted with its countdown |
| `next` | The next prayer's name and the countdown, large |

## The page

`graphics: {scene: prayer, source: <id>}` (options `title`, `hour_format`, `alerts`), or "Prayer times" under New
page. The day as a 24-hour ring with noon at the top and the countdown in its middle, today's times beside it (past
ones dimmed, congregation times where set) and the date in both calendars. The footer names the method or says that
the times come from the timetable. When the times are old or of another day, the page says so and counts down nothing.
Text displays show the `today` and `next` widgets.

On Fridays, a `jumuah` congregation time renames the Dhuhr row to Jumu'ah.

## Facts

For value widgets and rules: `next_prayer`, `next_time`, `method_title`, `angles`, `asr`, `high_latitude`, `tz`,
`time_format`, `place`, `calculated`, `has_timetable` and `prayer_days` (yesterday, today and tomorrow). No position.
