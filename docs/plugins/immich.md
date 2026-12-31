# Immich photos (`immich`)

![The photo page: a photo on a blurred copy of itself](../images/photos.webp)

The photos of one or more albums of an [Immich](https://immich.app) server (3.2 or newer), full screen on a
[photo page](../photos.md). A photo added to an album shows up by itself. The plugin only reads.

## Privacy

- **Everyone who can see the display sees the photos**, including visitors and anyone who sees it through a window.
  Make an album for the wall and choose only that one. Do not point ttywall at your whole library.
- **Give the key three permissions, nothing else**: `album.read`, `asset.read`, `asset.view`. With them it cannot
  change, upload, share or delete anything, and cannot download original files.
- Those permissions are not limited to one album: whoever holds the key can read the previews and details of
  everything its Immich user sees. To limit that, make a separate Immich user for the wall, share the wall's album
  with it and create the key as that user.
- **Never shown**: videos, archived, hidden, locked-folder, trashed and offline photos. A search always asks Immich
  for the `timeline` visibility and for named albums, and ttywall checks every answer again.
- **Never kept**: file names, paths, places, coordinates, people and descriptions are not read out of the answer.
  Facts and items (which reach MQTT and the API) hold counts only. Album names appear only in the pick list of the
  source form, never in facts, items or logs.
- Pictures and the list of photos are held in memory only: nothing of them is in the database, a backup, an export,
  MQTT, the API, the text mirror or `/view`. A picture is fetched only while a display shows a photo page and is
  forgotten 30 seconds later.
- The text `[photos] 12 of 348` is what text displays, the mirror and `/view` show.
- A photo you archive, trash or hide can stay on the wall until the albums are listed again: at the next check when
  Immich marks the album as changed, at the latest after an hour. To take it off at once, disable the source.

## The account to create (API key and permissions)

1. In Immich, make the album for the wall (Albums > Create album) and add the photos.
2. Optional but advised: create a user for the wall (Administration > Users), share the album with it as a viewer,
   and sign in as that user for the next steps.
3. Click your picture at the top right > **Account Settings** > **API Keys** > **New API Key**.
4. Name it `ttywall`. Untick everything, then tick exactly **`album.read`**, **`asset.read`** and **`asset.view`**.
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
| `albums` | list of text |  | **Albums.** The albums to show: choose from the list (album ids, one per line) |
| `favourites_only` | boolean | `false` | **Favourites only.** Only the photos of these albums that are marked as favourite |
| `max_photos` | integer | `5000` | **Photos at most.** With more, the ones taken most recently are shown *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Immich API key with the permissions album.read, asset.read and asset.view only | `api_key_file: /path` or `api_key_env: VARIABLE` |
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
| No album chosen, or none of the chosen albums can be read | source failed; with no readable album nothing stays on the wall |
| Some of the chosen albums cannot be read | information item (no problem) |
| Immich makes previews in a format ttywall cannot read (JPEG XL) | information item: set the preview format to JPEG or WebP |

## Facts

`albums` (readable), `photos`, `new` (photos that appeared at the last listing), `last_change` (when an album last
changed, seconds since 1970) and `server_version`.

## Widgets

`<source>.library`: how many photos and albums the source has, and how many are new. The photos themselves are shown
by the [photo page](../photos.md).

## Requests and pictures

Per check: `GET /api/server/version`, `GET /api/api-keys/me` and one `GET /api/albums/{id}` per album. When an album
changed, and at least every hour, `POST /api/search/metadata` (1000 photos per request; this search only reads). While
a display shows photos, one `GET /api/assets/{id}/thumbnail?size=preview&edited=true` per photo. The pick list and
Test use `GET /api/albums`. The plugin refuses to send anything else.

The preview is the picture Immich already made (also from HEIC or RAW), 1440 pixels by default: enough for 1080p and
soft on a 4K screen unless the Immich administrator raises the preview size. A photo cropped or rotated in Immich is
shown as edited, never the part that was cropped away. A live photo shows its still picture. With more photos than
`max_photos`, the ones taken most recently are shown, so an old picture added to a very large album may not appear.

Checked against Immich's OpenAPI specification of v3.2.0, v3.4.3 and v4.0.1.
