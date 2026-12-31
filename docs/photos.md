# Photo pages

A page with `graphics: {scene: photos}` shows the photos of one source, one at a time, full screen, on displays in
[graphics mode](display-device.md). The built-in source for it is [`immich`](plugins/immich.md) (albums of an
[Immich](https://immich.app) server); a plugin of your own can feed it too
([plugin API 1.18](plugins.md#photos-api-118)).

![The photo page: a photo on a blurred copy of itself](images/photos.webp)

**Everyone who can see the display sees the photos.** Give the page only photos that were meant for the wall.

## The page

In the web interface: Dashboards > Pages > **New photo page**. In YAML:

```yaml
pages:
  family:
    boxes: []
    graphics: {scene: photos, source: album, layout: auto, duration: 30, order: shuffle}
  frame:
    boxes: []
    graphics: {scene: photos, source: album, layout: frame, weather: home, night_from: "22:00", night_to: "07:00"}
```

| Option | Values | Default |
|---|---|---|
| `source` | the id of a source with photos | required |
| `title` | heading of the text version, at most 40 characters | the page name |
| `layout` | `auto`, `fit`, `fill`, `pair`, `frame` (below) | `auto` |
| `background` | around a whole photo: `blur` (a darkened, blurred copy of it), `black`, `mat` (a light mat with a thin frame line), `mat-dark` | `blur` |
| `duration` | seconds per photo (or pair), 10 to 3600 | `30` |
| `order` | `shuffle` (every photo once before a new round), `newest` / `oldest` (by when it was added to the source), `chronological` (by date taken) | `shuffle` |
| `caption` | `none`, or `date` (month and year the photo was taken) | `none` |
| `weather` | layout `frame`: the id of a source with the [weather data](weather-contract.md) (temperature and symbol) | none |
| `hour_format` | layout `frame`: `inherit`, `24h`, `12h` (with a small AM or PM) | `inherit` |
| `night_from`, `night_to` | the picture is dimmed between these times, `"HH:MM"` in quotes; both or neither | no dimming |
| `tz` | time zone of the clock, the night and the dates | the server's |
| `alerts` | coloured border while there is a problem | `true` |

## Layouts

A photo is never cut by more than 18 % to fill a place; if more would be lost, it is shown whole.

| `layout` | What is shown |
|---|---|
| `auto` | By the photo and the screen: **filled** when at most 18 % is lost (3:2 and 16:9 on a 16:9 screen); else two upright photos **side by side** when another one is among the next five; else **whole** on the background. On an upright screen it is the mirror image: two wide photos, one above the other. |
| `fit` | The whole photo, never cut. |
| `fill` | Cropped to the screen when at most 18 % is lost, else whole. |
| `pair` | Two upright photos side by side (upright screen: two wide ones stacked); a photo without a partner is shown whole. |
| `frame` | The photo with a panel beside it (below it on an upright screen) for a large clock in hours and minutes, the date and, with `weather`, the temperature and a symbol. |

![Two upright photos side by side](images/photos-pair.webp)

![The frame layout: photo, clock, date and weather](images/photos-frame.webp)

- A pair takes half the screen each when neither photo loses more than 18 % that way (3:4 phone photos do), else both
  are shown whole, at the same height. The photo taken early as the second one does not come again in that round.
- A panorama (2.4:1 or longer) is always shown whole and never in a pair. A photo under 1000 pixels on its long side
  is enlarged at most 1.5 times; under 200 pixels it is left out.
- Where a photo is cut, the middle stays from left to right; from top to bottom more is kept of the top, above all of
  upright photos (faces, ears and gables).
- **Night**: between `night_from` and `night_to` the whole picture is dimmed and warmed by the server, the clock of
  `frame` in a quiet colour that stays readable; a light mat becomes the dark one. It does not switch a screen off
  (use a [schedule](INTERFACES.md) for that), and alerts and messages are not dimmed.

## What happens

- A photo added to the source is shown next, once, with a small "NEW" mark. A removed photo disappears at once when the
  source lists its photos again.
- The next photo is fetched before it is due. Photos are cut, not faded.
- A picture that cannot be fetched or decoded is skipped.
- While the source is stale or failed, the page says since when and keeps showing the pictures it still holds (the
  current one and a few before it). A stale weather source shows no weather.
- With `frame`, a new minute redraws only the figures; the photo is not sent again.
- Upright (rotated) displays work the same way.
- Text displays, the web mirror and `/view` show one line, `[photos] 12 of 348`, never a picture.
- Displays with the same source, order and duration show the same photo. With `auto` and `pair`, screens of another
  shape (and pages with another layout) run their own slideshow, because they group the photos differently.

## Bytes

One 1920x1080 picture is about 0.5 to 2 MB on the wire for a 16-bit framebuffer (up to 4 MB for detailed photos,
about twice that for 32 bit), inside the default bandwidth limit at 30 s per photo. It is not meant for a slow link.

On a 16-bit framebuffer soft gradients would show bands, so the server dithers the blurred and flat areas (and, at
night, the whole picture) with a fixed 4x4 pattern. Measured on test pictures (whole screen, compressed as sent):

| Picture | without | dithered (used) | with random grain |
|---|---|---|---|
| upright photo on its blurred copy | 0.76 MB | 0.81 MB | 1.43 MB |
| two photos side by side, whole | 0.78 MB | 0.84 MB | 1.27 MB |
| frame with panel | 0.83 MB | 0.85 MB | 1.09 MB |
| frame at night | 0.38 MB | 0.52 MB | 1.20 MB |

## Privacy

Pictures, the list of photos and captions are kept in the server's memory only, are fetched only while a display shows a
photo page, and are forgotten 30 seconds after the last one stopped. They are never written to the database, a backup,
an export or a log, and are not part of metrics, MQTT, the API, the MCP endpoint, the text mirror or `/view`. What the
server keeps until it restarts is which photo ids it has shown (random strings), so that a page in a rotation goes on
where it was. The page editor previews with a drawn placeholder. The last picture stays on a display's screen until
something else is drawn there.
