# Photo pages

A page with `graphics: {scene: photos}` shows the photos of one source, one at a time, full screen, on displays in
[graphics mode](display-device.md). The first source for it, `immich` (albums of an [Immich](https://immich.app)
server), is the next step of [#905](https://github.com/mzac/ttywall/issues/905); until then only an external plugin
with photos can feed the page ([plugin API 1.18](plugins.md#photos-api-118)).

![The photo page: a photo on a blurred copy of itself](images/photos.webp)

**Everyone who can see the display sees the photos.** Give the page only photos that were meant for the wall.

## The page

In the web interface: Dashboards > Pages > **New photo page**. In YAML:

```yaml
pages:
  family:
    boxes: []
    graphics: {scene: photos, source: album, layout: fit, background: blur, duration: 30, order: shuffle}
```

| Option | Values | Default |
|---|---|---|
| `source` | the id of a source with photos | required |
| `title` | heading of the text version, at most 40 characters | the page name |
| `layout` | `fit`: the whole photo. `fill`: cropped to the screen; a photo that would lose more than 30 % is shown whole instead | `fit` |
| `background` | around a whole photo: `blur` (a darkened, blurred copy of it), `black`, `mat` (a mat with a thin frame line) | `blur` |
| `duration` | seconds per photo, 10 to 3600 | `30` |
| `order` | `shuffle` (every photo once before a new round), `newest` / `oldest` (by when it was added to the source), `chronological` (by date taken) | `shuffle` |
| `caption` | `none`, or `date` (month and year the photo was taken) | `none` |
| `tz` | time zone of the date and the "since" time | the server's |
| `alerts` | coloured border while there is a problem | `true` |

## What happens

- A photo added to the source is shown next, once, with a small "NEW" mark. A removed photo disappears at once when the
  source lists its photos again.
- The next photo is fetched before it is due. Photos are cut, not faded.
- A picture that cannot be fetched or decoded is skipped.
- While the source is stale or failed, the page says since when and keeps showing the pictures it still holds (the
  current one and a few before it).
- Upright (rotated) displays work the same way.
- Text displays, the web mirror and `/view` show one line, `[photos] 12 of 348`, never a picture.
- One photo on a 1920x1080 display is 2 to 4 MB on the wire (twice that for a 32-bit framebuffer), inside the default
  bandwidth limit at 30 s per photo. It is not meant for a slow link.
- Displays with the same source, order and duration show the same photo.

## Privacy

Pictures, the list of photos and captions are kept in the server's memory only, are fetched only while a display shows a
photo page, and are forgotten 30 seconds after the last one stopped. They are never written to the database, a backup,
an export or a log, and are not part of metrics, MQTT, the API, the MCP endpoint, the text mirror or `/view`. What the
server keeps until it restarts is which photo ids it has shown (random strings), so that a page in a rotation goes on
where it was. The page editor previews with a drawn placeholder. The last picture stays on a display's screen until
something else is drawn there.
