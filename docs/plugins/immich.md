# Immich photos (`immich`)

![The photo page: a photo on a blurred copy of itself](../images/photos.webp)

Photos of an [Immich](https://immich.app) server (3.2 or newer), full screen on a [photo page](../photos.md): the
albums you choose, your favourites, or today's "on this day" memories (option `show`). A photo added to an album shows
up by itself. The plugin only reads.

## Privacy

- **Everyone who can see the display sees the photos**, including visitors and anyone who sees it through a window.
  Make an album for the wall and choose only that one. Do not point ttywall at your whole library.
- **`show: favourites` and `show: memories` come from the whole library** of the key's user, not from an album made
  for the wall: whatever is a favourite, or was taken on this day in an earlier year, can appear. Use a separate user
  (below) if that is not what you want.
- **Give the key only the permissions of what you show** ([table](#what-to-show)). With them it cannot change, upload,
  share or delete anything, and cannot download original files.
- Those permissions are not limited to one album: whoever holds the key can read the previews and details of
  everything its Immich user sees. To limit that, make a separate Immich user for the wall, share the wall's album
  with it and create the key as that user.
- **Never shown**: videos, archived, hidden, locked-folder, trashed and offline photos, and birthday memories (they are
  about a person). A search always asks Immich for the `timeline` visibility and for named albums or favourites only,
  partners' photos only show when they are in a chosen album, and ttywall checks every answer again.
- **Never kept**: file names, paths, places, coordinates, people and descriptions are not read out of the answer.
  Facts and items (which reach MQTT and the API) hold counts only. Album names appear only in the pick list of the
  source form, never in facts, items or logs.
- Pictures and the list of photos are held in memory only: nothing of them is in the database, a backup, an export,
  MQTT, the API, the text mirror or `/view`. A picture is fetched only while a display shows a photo page and is
  forgotten 30 seconds later.
- The text `[photos] 12 of 348` is what text displays, the mirror and `/view` show.
- A photo you archive, trash or hide can stay on the wall until the albums are listed again: at the next check when
  Immich marks the album as changed, at the latest after an hour. To take it off at once, disable the source.

## What to show

| `show` | Photos | Permissions of the key |
|---|---|---|
| `albums` (default) | the albums chosen in `albums` | `album.read`, `asset.read`, `asset.view` |
| `favourites` | every photo the key's user has marked as a favourite | `asset.read`, `asset.view` |
| `memories` | Immich's "on this day" photos of today, from earlier years | `memory.read`, `asset.view` |

- **Memories** are made by Immich itself, once a night, and only with memories switched on for the user. On a day
  without any, the page says "No photos". "Today" is the date in the option `timezone` (default UTC); the next day's
  photos come at the next check after midnight there, and are not marked "NEW".
- **Favourites** have no album to watch, so they are listed at every check (`interval`).
- `favourites_only` narrows albums or memories to the favourites among them.
- For two of these on one wall, add two sources and two pages.

## The account to create (API key and permissions)

1. In Immich, make the album for the wall (Albums > Create album) and add the photos.
2. Optional but advised: create a user for the wall (Administration > Users), share the album with it as a viewer,
   and sign in as that user for the next steps.
3. Click your picture at the top right > **Account Settings** > **API Keys** > **New API Key**.
4. Name it `ttywall`. Untick everything, then tick exactly **`album.read`**, **`asset.read`** and **`asset.view`** (for
   favourites or memories, those of the [table](#what-to-show) instead; the next steps then need no album).
5. Press **Create** and copy the key. Immich shows it only once.
6. In ttywall: Sources > Add a source > **Immich photos**. Enter the address of your Immich web interface (for
   example `https://photos.example.com`) and paste the key.
7. At **Albums** press **Choose from the list...** and pick the album. Press **Test**, then save.
8. Pages > **New page** > **Photo page**, choose this source, and put the page on a dashboard of a display in
   [graphics mode](../display-device.md).

**Test** names a missing permission, and warns when the key has `all` or a permission that can change something.
With a self-signed certificate set `ca_file` or `fingerprint` (the certificate's SHA-256) instead of turning
verification off.

## Photos as a screensaver

The wall shows its dashboard, and the photos when nothing needs attention.

1. Set up the source and make the photo page as above (steps 1 to 8), but do **not** put the page on the dashboard.
2. Set the display to [graphics mode](../display-device.md).
3. Displays > the display > **Screensaver**: Style **page: <your photo page>**, "Start after" for example `10` minutes.
   Save.
4. To try it now, open the display's **Control** dialog, choose the page under Screensaver and press **Use**: it shows
   after 30 quiet seconds. A key on the display ends it.

A problem or a message brings the dashboard back. Tick **Open problems: run anyway** to keep the photos up
while known problems are open: the status line then says how many, and a new or worse one still ends the saver. To show
photos only in the evening, use a schedule with `screensaver: "page:family"` instead. The photos are fetched only
while they are on screen. All rules: [screensavers](../screensavers.md#a-page-as-screensaver).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Immich URL.** https://photos.example.com, the address of the web interface |
| `show` | `albums` / `favourites` / `memories` | `"albums"` | **Show.** albums: the albums chosen below. favourites: every favourite of the key's user. memories: Immich's "on this day" photos of today |
| `albums` | list of text |  | **Albums.** With Show: albums. Choose from the list (album ids, one per line) |
| `favourites_only` | boolean | `false` | **Favourites only.** Of the albums or the memories, only the photos marked as favourite |
| `max_photos` | integer | `5000` | **Photos at most.** With more, the ones taken most recently are shown *Advanced.* |
| `timezone` | string | `"UTC"` | **Time zone.** With Show: memories. Which day is today *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Immich API key. Albums: album.read, asset.read and asset.view. Favourites: asset.read and asset.view. Memories: memory.read and asset.view. Nothing more | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

`interval` (common option) is how often each album is checked: 5 minutes by default, at least 1 minute. So a photo
added to an album is on the wall within about six minutes (the check, then the photo on screen ends).

```yaml
plugins:
  - id: album
    type: immich
    url: https://photos.example.com
    api_key_file: /run/secrets/immich_api_key
    albums: [00000000-0000-4000-8000-000000000000]
  - id: memories
    type: immich
    url: https://photos.example.com
    api_key_file: /run/secrets/immich_memories_key    # memory.read and asset.view
    show: memories
    timezone: Europe/Berlin
pages:
  family:
    boxes: []
    graphics: {scene: photos, source: album}
```

`albums` holds album ids (the pick list fills them in; the id is also the last part of the album's address in Immich).

## What counts as a problem

Nothing about your photos is a problem. A source that cannot work says why in its status and, like every failed
source, counts as one `unknown` problem.

| Condition | Result |
|---|---|
| Immich cannot be reached or answers an error | source failed; the page keeps the photos it holds and says since when |
| The key is refused or lacks a permission (the status names it) | source `auth_failed`, tried again after 15 minutes |
| Immich older than 3.2 | source failed: "too old" |
| `show: albums`: no album chosen, or none of the chosen albums can be read | source failed; with no readable album nothing stays on the wall |
| No favourites, or no memories today | no problem; the page says "No photos" |
| Some of the chosen albums cannot be read | information item (no problem) |
| Immich makes previews in a format ttywall cannot read (JPEG XL) | information item: set the preview format to JPEG or WebP |

## Facts

`albums` (readable; only with `show: albums`), `photos`, `new` (photos that appeared at the last listing), `last_change` (when an album last
changed, seconds since 1970) and `server_version`.

## Widgets

`<source>.library`: how many photos and albums the source has, and how many are new. `<source>.photo` (one photo) and
`<source>.strip` (a few side by side) put photos into boxes of an ordinary page
([options](../photos.md#boxes-on-an-ordinary-page)). Full screen they are shown by the [photo page](../photos.md),
which also has [keys](../photos.md#keys-on-a-photo-page).

## Requests and pictures

Per check: `GET /api/server/version`, `GET /api/api-keys/me` and, for albums, one `GET /api/albums/{id}` per album
(for favourites the search below; for memories `GET /api/memories?for=<date>&type=on_this_day`). When an album
changed, and at least every hour, `POST /api/search/metadata` (1000 photos per request; this search only reads). While
a display shows photos, one `GET /api/assets/{id}/thumbnail?size=preview&edited=true` per photo. The pick list and
Test use `GET /api/albums`. The plugin refuses to send anything else.

The preview is the picture Immich already made (also from HEIC or RAW), 1440 pixels by default: enough for 1080p and
soft on a 4K screen unless the Immich administrator raises the preview size. A photo cropped or rotated in Immich is
shown as edited, never the part that was cropped away. A live photo shows its still picture. With more photos than
`max_photos`, the ones taken most recently are shown, so an old picture added to a very large album may not appear.

Checked against Immich's OpenAPI specification of v3.2.0, v3.4.3 and v4.0.1.
