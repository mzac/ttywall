# Picture plugin (`picture`)

One large picture that changes over the day: the whole Earth seen from space, or a picture from an address of your own,
with its caption, age and credit. For schools, science centres, offices and living rooms.

![The picture page with the Earth (a globe drawn for this picture, not a satellite picture)](../images/picture.webp)

Read-only: only `GET` and `HEAD` requests. No account and no key.

## The account to create

None: no account and no permission anywhere. The ttywall host must reach `epic.gsfc.nasa.gov` (preset `epic`),
`cdn.star.nesdis.noaa.gov` (the GOES presets) or your own address.

## The three kinds of picture

| `preset` | Picture | How old | Credit |
|---|---|---|---|
| `epic` (default) | [NASA EPIC](https://epic.gsfc.nasa.gov/about/api): the sunlit side of the Earth from the DSCOVR spacecraft, about 11 pictures a day, shown one per interval | two or three days | NASA EPIC / DSCOVR |
| `goes_east`, `goes_west` | NOAA GOES full disk, GeoColor, one file of about 2 MB at a fixed address, new about every 10 minutes | minutes | NOAA / NESDIS / STAR |
| `custom` | a JPEG or PNG at your own address | as your server says | what you enter (required) |

**Terms.** NASA's media guidance says its pictures are generally not copyrighted and asks that NASA be acknowledged as
the source; there is no endorsement and NASA's logos are not free. That is why EPIC is the default, and it is about two
days old: the page shows the date and the age. NOAA describes the GOES pictures as "for informational purposes only"
and the site as not operational (it may pause without notice); a statement on reuse was not found, so GOES is yours to
switch on. For your own address you are responsible for the right to show the picture. The credit is always on the
page.

## Your own address

`preset: custom`, `url` and `credit`. A URL that holds a token is a secret: leave `url` empty and enter the secret
`private_url` instead. Extra request headers (a token, for example) go in the secret `headers`, one `Name: value` per line.
Neither is ever logged, shown or returned.

The picture's time is the server's `Last-Modified` stamp, asked for with `HEAD` once an interval (when the server refuses
that, with a `GET` whose picture is not read); without one the page says that the time is not known, and the picture is fetched again every interval.

A `Last-Modified` stamp says when the file was published, so the page writes "published" for your own address and for
GOES, whose file appears about a quarter of an hour after the satellite began the scan (NOAA prints the scan time at the
bottom of its picture). Age, the Sun's place and the night's share are for the time shown. Only EPIC tells when a
picture was taken.

## Limits

* Only `http` and `https`, only JPEG and PNG, at most three redirects, followed one by one. The headers of the secret
  are not sent to another host.
* `max_bytes` (default 8 MB, checked while reading) and `max_pixels` (default 40 megapixels, checked before decoding).
* No address in a private network, unless the address you enter is plainly a local one: a private IP address,
  `localhost`, a single-label name or a `.local`, `.lan`, `.home.arpa` or `.internal` name. A public name that points
  into your network is refused.
* The picture is fetched only while a display shows it, scaled once per size, shared by the displays, kept in memory
  only and forgotten 30 seconds after the last one stopped. Never in the database, a backup or an export.
* At most one request per interval (at least 10 minutes) besides the pictures; the EPIC list is read once an hour.
* NASA's service is often slow (20 to 60 seconds for the list): the source waits up to 150 seconds for it and 70 for a
  picture, so the page can take a minute or two after a start. When the list cannot be read again, the last one is used
  for up to a day. The files of the current EPIC set (2 to 3 MB) stay in memory, so each is fetched once.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `preset` | `epic` / `goes_east` / `goes_west` / `custom` | `"epic"` | **Picture.** epic = NASA EPIC, about two days old, clear terms; goes_east/goes_west = NOAA, near live, experimental, reuse terms not stated; custom = your own address |
| `url` | string |  | **Address.** Preset custom: a JPEG or PNG over http(s). With a token in it use the secret private_url |
| `caption` | string |  | **Caption.** What the picture shows (empty: the preset's own) |
| `credit` | string |  | **Credit.** Who to name. Needed for your own address; presets name their source |
| `old_after` | number |  | **Old after.** A picture older than this is marked old (0 = never; default: EPIC 96, GOES 1, own 0) (hours) |
| `stale` | `none` / `info` / `warn` | `"none"` | **Old picture is a problem.** Also raise an item when the picture is old |
| `max_bytes` | integer | `8388608` | **Largest file.** (bytes) *Advanced.* |
| `max_pixels` | integer | `40000000` | **Most pixels.** *Advanced.* |
| `mirror` | string (uri) |  | **Service URL.** Presets only: a mirror or a test server instead of the service *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `private_url` | Address of your own picture when it holds a token (preset custom) | `private_url_file: /path` or `private_url_env: VARIABLE` |
| `headers` | Extra request headers for your own picture, one 'Name: value' per line | `headers_file: /path` or `headers_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing by default. `stale: info` or `warn` raises an item when the newest picture is older than `old_after`. A source
that cannot be read is the usual problem of a failed source; the page keeps the last good picture and says since when
it has not been updated.

## Widgets

| Widget | Shows |
|---|---|
| `info` | Caption, when the picture was taken, its age, the credit: the text version, as text cannot show the picture. Renders from 40x8 |
| `picture` | A pixel box on graphics displays (`fit`: `fit` or `fill`); a line of text elsewhere |

The source also has one camera, `picture`, so that it can stand on a camera page; and it offers its pictures to the
[photo page](../photos.md).

## The page

`graphics: {scene: picture, source: <id>}`, or "Picture page" under New page. Options:

| Option | Default | What it does |
|---|---|---|
| `layout` | `auto` | `earth`: the picture with its time, where the Sun stood and small earlier pictures beside it (`auto` picks it for the Earth presets). `full`: the picture alone with one caption line (`auto` for your own address) |
| `fit` | `fit` | `fit` the whole picture, `fill` cropped to the space |
| `crop` | none | `[x, y, width, height]` in percent of the picture |
| `background` | `black` | layout `full`: `black`, or `blur` for a blurred copy around the picture |
| `title`, `tz`, `hour_format`, `alerts` | | as on the other pages |

The live word says `Live` (GOES), `Latest` (EPIC), `Old` or `Not updated`. The earlier pictures are the day's set for
EPIC. For a source with one picture at a time they are the ones shown since the page came up, about three hours apart,
and are forgotten with the page. The mark "Sun overhead" is drawn on GOES pictures shown whole and uncropped.

Text displays show the `info` widget.

## Facts

For value widgets and rules: `preset`, `caption`, `satellite`, `taken` (epoch seconds, when known), `every`,
`old_after` (seconds), `stamp` (`taken` or `published`: what `taken` means), `frames`, `view_lat` and `view_lon` (the point below the satellite), `credit`,
`credit_required`.

## Reusing the picture path (for other sources)

A source that has one picture returns `[Photo(id, taken=...)]` from `photos()` and the bytes from `picture()`; the
first photo of the list is the current one (docs/INTERFACES.md section 36).
