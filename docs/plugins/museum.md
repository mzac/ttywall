# Museum picture frame plugin (`museum`)

Public-domain paintings, prints, drawings and textiles from open museum collections, one at a time, each in a frame
with its title, artist and year. For a living room, a café, a waiting room or an art classroom.

![The museum page (the painting, its title, artist and museum are invented)](../images/museum.webp)

Read-only: only `GET` requests. No account and no key.

## The account to create

None: no account and no permission anywhere. The ttywall host must reach `openaccess-api.clevelandart.org` and
`openaccess-cdn.clevelandart.org` (Cleveland), or `collectionapi.metmuseum.org`, `images.metmuseum.org` and
`images2.metmuseum.org` (The Met).

## The museums and their terms

| `provider` | Collection | Which works | Picture |
|---|---|---|---|
| `cleveland` (default) | [Cleveland Museum of Art Open Access](https://www.clevelandart.org/open-access) | only those the museum marks `CC0` | its web size, about 900 to 1200 pixels |
| `met` | [The Met Collection API](https://metmuseum.github.io/) | only those with `isPublicDomain: true` | `primaryImageSmall`, about 600 pixels on the long side: soft on a large screen |

**Terms.** The Cleveland Museum of Art releases CC0 works "in any application"; citing the museum is appreciated, not
required, and its trademarks may not be used or an endorsement implied. The Met publishes its data set under CC0, asks
for at most 80 requests a second (ttywall sends a few an hour, never more than 600) and its terms and conditions apply to the API. The
museum is named in plain words on the page and in the footer; no logos. The Art Institute of Chicago is not offered:
its API answered automated requests with a bot challenge.

A work is shown only when the museum itself marks it. A work without the mark, whatever else the record says, is
skipped and its picture is never asked for.

## For a public room

`family` is on by default. It leaves out works whose department, title or subject words say nudity, death or violence
(for example `nude`, `bathers`, `crucifixion`, `skull`, `battle`, the department Arms and Armor). **It is a word list:
it cannot see the picture**, so it lowers the chance and does not promise. Add words of your own with `exclude`, or
narrow the choice with `department` and `keyword`, and look at what a wall shows before you rely on it. Turn it off
with `family: false`.

## Changes, requests and limits

* The list of works (at most 500) is asked for once a day; a larger collection gives another 500 each day. With The
  Met each work's record is asked for when its turn comes. If the list cannot be renewed, yesterday's stays.
* `change`: `hourly` (default), `daily` (at midnight of `timezone`) or a number of seconds, at least 60.
* One picture per change, at most 8 MB and 40 megapixels, only from the museum's own picture host. It is fetched only
  while a display shows it, kept in memory only and forgotten 30 seconds after the last one stopped.
* `orientation` uses the size the museum states; with The Met, a work without a measured size is left out.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `provider` | `cleveland` / `met` | `"cleveland"` | **Museum.** cleveland = Cleveland Museum of Art, Open Access (CC0); met = The Metropolitan Museum of Art, works marked public domain |
| `kind` | `paintings` / `prints` / `drawings` / `textiles` / `any` | `"paintings"` | **Kind of work.** |
| `department` | string |  | **Department.** A department of the museum, for example European Paintings (The Met) or European Painting and Sculpture (Cleveland) |
| `keyword` | string |  | **Keyword.** Only works the museum finds for this word |
| `from_year` | integer |  | **Made from the year.** |
| `to_year` | integer |  | **Made up to the year.** |
| `change` | string | `"hourly"` | **Change the work.** hourly, daily, or a number of seconds (at least 60) |
| `orientation` | `any` / `landscape` / `portrait` | `"any"` | **Orientation.** landscape for a 16:9 screen without a label beside the work |
| `family` | boolean | `true` | **For a public room.** Leaves out works whose department, title or subject words are unsuited to a public room. A word list, it cannot see the picture |
| `exclude` | list of text |  | **Words to leave out.** |
| `timezone` | string |  | **Time zone.** For the hourly and daily change (empty: the server's) *Advanced.* |
| `mirror` | string (uri) |  | **Service URL.** A mirror or a test server instead of the museum *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

Nothing. A museum that cannot be read is the usual problem of a failed source; the page keeps the last picture and
says since when it has not been updated.

## Widgets

| Widget | Shows |
|---|---|
| `label` | Title, artist, date, medium and museum: the text version, as text cannot show the picture. Renders from 40x8 |
| `work` | A pixel box on graphics displays (`fit`: `fit` or `fill`; `caption`); title and artist as text elsewhere |

The source also has one camera, `work`, so that it can stand on a camera page.

## The page

`graphics: {scene: museum, source: <id>}`, or "Museum page" under New page. Options: `fit` (`fit`: the whole work, the
default; `fill`: cropped to a fixed frame), `tz`, `hour_format`, `alerts`.

A work wider than about 1.2:1 has one caption line below it; any other has its label beside it. The corner holds the
clock, the time of the next picture and "all well" while no unacknowledged problem is open; those problems take its place with their
count. Text displays show the `label` widget.

To show the frame only while nothing happens, choose the page as a display's screensaver (`page:<name>`, see
[screensavers](../screensavers.md)): a problem takes it away.

There is no fade between works.

## Facts

For value widgets and rules: `work` (the picture's id), `title`, `artist`, `date`, `medium`, `museum`, `next_at` (epoch
seconds), `works` (how many are in today's list), `credit`, `credit_required`.
