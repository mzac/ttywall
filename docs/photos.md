# Photo pages

A page with `graphics: {scene: photos}` shows the photos of one source, one at a time, full screen, on displays in
[graphics mode](display-device.md). The built-in source for it is [`immich`](plugins/immich.md) (albums of an
[Immich](https://immich.app) server); a plugin of your own can feed it too
([plugin API 1.18](plugins.md#photos-api-118)).

![The photo page: a photo on a blurred copy of itself](images/photos.webp)

**Everyone who can see the display sees the photos.** Give the page only photos that were meant for the wall.

To show photos only while the wall is idle, use the page as
[screensaver](screensavers.md#a-page-as-screensaver) (`page:<name>`).

## The page

In the web interface: Pages > **New page** > **Photo page**. In YAML:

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
| `layout` | `auto`, `fit`, `fill`, `pair`, `frame`, `collage`, `polaroids`, `filmstrip` (below) | `auto` |
| `background` | around a whole photo: `blur` (a darkened, blurred copy of it), `black`, `mat` (a light mat with a thin frame line), `mat-dark` | `blur` |
| `duration` | seconds per photo (or pair; with several at once, seconds between changes), 10 to 3600 | `30` |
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
| `frame` | The photo with a panel beside it (below it on an upright screen) for a large clock in hours and minutes, the date and, with `weather`, the temperature and a symbol (a moon instead of the sun after dark, when the source tells day from night). |
| `collage` | Three to five photos edge to edge with a narrow gap, arranged so that as little as possible is cut. One tile changes at a time. |
| `polaroids` | Up to four white-bordered prints, turned a little, on a dark table. The oldest is replaced, one at a time. The border is empty; `caption: date` writes the month and year in it. |
| `filmstrip` | One photo large and the next five small beside it (below it on an upright screen), a little darker. At each step the next one moves up. |

![Two upright photos side by side](images/photos-pair.webp)

![The frame layout: photo, clock, date and weather](images/photos-frame.webp)

![Collage](images/photos-collage.webp)

![Polaroid prints on a table](images/photos-polaroids.webp)

![Filmstrip: one large photo and the next five](images/photos-filmstrip.webp)

- A pair takes half the screen each when neither photo loses more than 18 % that way (3:4 phone photos do), else both
  are shown whole, at the same height. The photo taken early as the second one does not come again in that round.
- A panorama (2.4:1 or longer) is always shown whole and never in a pair. A photo under 1000 pixels on its long side
  is enlarged at most 1.5 times; under 200 pixels it is left out.
- Where a photo is cut, the middle stays from left to right; from top to bottom more is kept of the top, above all of
  upright photos (faces, ears and gables).
- **Night**: between `night_from` and `night_to` the whole picture is dimmed and warmed by the server, the clock of
  `frame` in a quiet colour that stays readable; a light mat becomes the dark one. It does not switch a screen off
  (use a [schedule](INTERFACES.md) for that), and alerts and messages are not dimmed.

### Several photos at once

- **Collage.** All orders of the photos are tried in a fixed set of arrangements and the one that cuts least wins. A
  new photo takes the oldest tile it fits (at most 18 % cut), so only that tile is sent. All tiles move only when it
  fits none, or when a tile has stayed much longer than the others. If five would cut more than 18 %, four or three are
  shown; if even three would, a photo that does not suit its tile is whole in it, on its own blur.
- **Panoramas** have no tile and no print. In a filmstrip they are small ones only (a new one is
  the next in the strip). Photos too small for their place
  (under 600 pixels on the long side for a tile, under 280 on the short side for a print) are left out too. An album
  with nothing else is shown one at a time, whole.
- **Few photos.** None: "No photos". One photo: a collage or filmstrip shows it on the whole screen, polaroids lay one
  print in the middle. Two: two tiles, two prints, or a large one and one small one. Prints are centred until there
  are four. A short filmstrip leaves its last places dark and repeats nothing. When everything is on the screen,
  nothing changes (a filmstrip still goes round).
- A newly added photo comes at the next change, with the "NEW" mark on its own tile or print. `background` applies only
  where one photo is shown whole. A removed photo goes at once.
- Displays of the same shape with the same source, order, duration and layout show the same.

## Keys on a photo page

On a display with a [keyboard](display-device.md) (mode `navigate` or more), while a photo page is shown:

| Key | Does |
|---|---|
| Down / Up | the next photo / the one before (up to three back) |
| Space | pause and resume: the photo holds, and so does the rotation |
| Enter | details on / off: which photo of how many |
| `-` / `+` (`=`) | the whole photo / fill the screen (a photo is still never cut by more than 18 %); not with `collage`, `polaroids` or `filmstrip` |
| Esc | back to the automatic show (after a message banner, which Esc puts away first) |

Left, Right, the digits and all other keys do what they do on every page; [custom keys](display-device.md) keep their
meaning. What a key changes is for **that display only**: other displays with the same page go on as they were. It
ends with Esc, with a page change, and by itself after the keyboard's idle time (a pause lasts until resumed, at most
an hour). Details show the position only: no album, file or place name, and the date only when the page has
`caption: date`.

After Up, Down or Space the display runs its own copy of the slideshow, which counts as one more of the six that can
run at once; with no room the display says "too many slideshows". On `collage`, `polaroids` and `filmstrip` there is
no earlier picture until Down has been pressed or a change has happened.

## Boxes on an ordinary page

![A page with a photo box and a strip of four](images/photos-box.webp)

A source with photos (`immich`) has two widgets for the boxes of an ordinary page: `<source>.photo`, one photo, and
`<source>.strip`, a few side by side (one above the other in a tall box).

```yaml
pages:
  home:
    boxes:
      - {widget: album.photo, at: [0, 0, 6, 12]}
      - {widget: album.strip, at: [6, 0, 6, 6], options: {count: 4, caption: date}}
```

| Option | Values | Default |
|---|---|---|
| `order` | `shuffle`, `newest`, `oldest`, `chronological` | `shuffle` |
| `duration` | seconds per photo (strip: seconds between changes), 10 to 3600 | `30` |
| `caption` | `none`, or `date` (month and year) | `none` |
| `background` | around a photo shown whole: `blur`, `black` | `blur` |
| `count` | `strip` only: 2 to 6 photos | `3` |

- On a display in graphics mode the box is pixels. A photo fills its place when at most 18 % is cut away, else it is
  whole. The strip replaces its oldest photo, one at a time.
- Text displays, the web mirror and `/view` show one line, `[photos] 12 of 348`, never a picture or a name (the date
  with `caption: date`, and only while a graphics display shows the same box).
- The boxes run their own slideshows (equal options share one), so they do not disturb a photo page of the same
  source. At most six different box slideshows run at once, apart from the six of photo pages.
- Pictures are fetched only while a lit display shows the box and are forgotten as those of the page; decoded ones are
  reduced to 1280 (`photo`) or 960 pixels (`strip`) and count towards the same 192 MB. With a screen off the box holds
  no picture.

Measured at 1920x1080, 16-bit framebuffer, with two `photo` boxes of a quarter screen and strips of 4 and 6 across the
full width, all changing at the same moment: 1.3 MB for the first picture, 0.4 to 1.1 MB per change, about 40 MB of
decoded pictures, and 30 to 90 ms of server time per change (desktop-class x86).

## Dimming

Two ways, which add up:

- **Between two times**, this page only: `night_from` and `night_to` above (dimmed and warmed).
- **The display's brightness**, 10 to 100 % (default 100), which darkens every picture before it is sent, the photos
  too: the display's setting, a schedule (`set: {brightness: 30}`), the Home Assistant number
  "Brightness" or the API command `brightness`. The latest command wins. See
  [night look and brightness](display-device.md#night-look-and-brightness).

```yaml
schedules:
  evening:
    start: "20:00"
    end: "23:00"
    set: {brightness: 40}
```

## What happens

- A photo added to the source is shown next, once, with a small "NEW" mark. A removed photo disappears at once when the
  source lists its photos again.
- A restarted server goes on where it was: `shuffle` finishes the round without the photos already shown, the other
  orders go on after the last one. Photos added while the server was down are not marked "NEW". Changing `order`,
  `duration` or the layout's shape starts over, and at most the last 5000 shown photos of a slideshow are remembered.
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

### Bytes and server time of the layouts with several photos

Measured with 16 photos of different shapes (1440 pixels on the long side), 1920x1080, 16-bit framebuffer, 20 changes,
as compressed for the wire. Server time is the processor time to compose and encode one change on a desktop-class x86
server; a small board takes several times longer.

| Layout | first picture | per change, mean (range) | server time per change | decoded pictures held |
|---|---|---|---|---|
| `auto` (one photo, for comparison) | 0.7 MB | 1.38 MB (0.7 to 2.3) | 80 ms | 43 MB |
| `collage` | 1.5 MB | 0.55 MB (0.1 to 2.2; the large values are rearrangements) | 60 ms | 26 MB |
| `polaroids` | 1.0 MB | 0.18 MB (0.12 to 0.24) | 130 ms (0.5 s for the first picture) | 23 MB |
| `filmstrip` | 0.9 MB | 1.37 MB (0.9 to 2.1; the large photo changes) | 80 ms | 20 MB |

An upright screen is about the same; at night each is about a third smaller. So at 30 s per change `polaroids` needs
about 6 kB/s and `collage` 18 kB/s. The decoded pictures stay inside the bound of 192 MB for all slideshows together:
the pictures of tiles and prints are reduced to 1280 pixels on the long side, those of the strip to 640, and a wall
shows fewer rather than go over it.

## Privacy

Pictures, the list of photos and captions are kept in the server's memory only, are fetched only while a display shows a
photo page, and are forgotten 30 seconds after the last one stopped. They are never written to the database, a backup,
an export or a log, and are not part of metrics, MQTT, the API, the MCP endpoint, the text mirror or `/view`. The one
thing kept is which photos were shown, so that a page in a rotation and a restarted server go on where they were: in the
runtime state (the database, and so also a backup) short hashes of the photo ids, never the ids themselves, names,
dates or pictures. They are deleted with the source. The page editor previews with a drawn placeholder. The last picture
stays on a display's screen until something else is drawn there.
