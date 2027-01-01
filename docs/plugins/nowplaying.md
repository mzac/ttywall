# Now playing plugin (`nowplaying`)

What is playing now, title and artist readable from the back of the room: for a café, a record shop, a bar, a
rehearsal room or a living room. The song comes from an [MPD](https://mpd.readthedocs.io/en/latest/protocol.html)
server, or from media players of a [`homeassistant`](homeassistant.md) source.

![The Now playing page](../images/nowplaying.webp)

Read-only: nothing on the wall plays, pauses or skips. To MPD only the commands `password`, `status`, `currentsong`,
`playlistinfo` and `idle` can be sent. No cover art and no lyrics (copyright); a Home Assistant `entity_picture` is
never kept or fetched. No external service.

## The account to create

**MPD.** If the server asks for a password, give ttywall one whose only permission is `read` (in `mpd.conf`:
`password "choose-one@read"`) and enter it as the `password` secret. MPD speaks plain TCP: use it on your own network.

**Home Assistant.** No new account. Add the media players to the `homeassistant` source (its `entities` option or its
display label), then set `mode: homeassistant`, `source` (that source's id) and `entities` here. The first player that
plays is shown, else the first that is paused.

## What you see

* The title, the largest that fits on two lines; a long one gets smaller before it is cut. Artist, album and year.
* A progress bar with the elapsed and total time. A stream without a length has no bar.
* Up next: three songs of the MPD queue (in random order only the next one is known). Home Assistant reports no queue.
* Earlier, and the last hour as one block per song. Colour says which artist, nothing else.
* The history is what ttywall itself saw since it started: it is kept in memory only and is empty after a restart.
* Paused and stopped are said in words; when nothing plays, `idle_text`.
* When the player cannot be read the page says so and shows no song; the earlier ones stay with the time they are from.
* Tags come from your files and streams: they are cleaned to printable text and cut at a length. A file without a title
  is shown by its file name (never its folders, never a stream's address).

## Request rate

MPD: ttywall waits with `idle` for a change and reads again at once; without a change it opens a new connection every
`interval` seconds (default 15). Home Assistant: nothing is asked of Home Assistant; the facts of the other source are
looked at every 2 s.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `mode` | `mpd` / `homeassistant` | `"mpd"` | **Player.** mpd: ask an MPD server; homeassistant: media players of a homeassistant source |
| `host` | string |  | **MPD host.** Host name or address of the MPD server, e.g. music.example.net |
| `port` | integer | `6600` | **MPD port.** |
| `source` | string |  | **Home Assistant source.** Mode homeassistant: id of a homeassistant source of yours; the media players must be selected there (its entities option or display label) |
| `entities` | list of text |  | **Media players.** Mode homeassistant: entity ids; the first that plays is shown |
| `history` | integer | `10` | **Past titles.** How many earlier titles to keep (in memory only) |
| `idle_text` | string |  | **Text when nothing plays.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | MPD password (optional; a password with only the read permission is enough) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## Secrets

`password` (optional) is the MPD password.

## What counts as a problem

Nothing of its own. A player that cannot be read makes the source stale or failed, as with every source.

## Widgets

All render from 40x8 and have no options.

| Widget | Shows |
|---|---|
| `now` | Title, artist, album and year, a progress bar |
| `queue` | The next titles with artist and length (MPD) |
| `history` | The earlier titles with the time they began |

## The page

`graphics: {scene: nowplaying, source: <id>}` (options `title`, `tz`, `hour_format`, `alerts`), or "Now playing page"
under New page. Text displays show the `now`, `queue` and `history` widgets.

## Facts

For value widgets and rules: `state` (`playing`, `paused`, `stopped`, `idle`, `off`, `unavailable`), `mode`, `player`,
`title`, `artist`, `album`, `year`, `duration`, `started` (epoch at which the song was at 0:00, while playing),
`position` (seconds, otherwise), `queue` (`title`, `artist`, `length`), `history` (`title`, `artist`, `at`), `spans`
(the last hour: `a`, `b`, `artist`, `title`, `paused`), `idle_text`, `summary`.
