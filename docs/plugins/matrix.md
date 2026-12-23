# Matrix plugin (`matrix`)

Shows the recent messages of the Matrix rooms you choose, as a feed (`feed` widget) and as counts (`channels`
widget), and can turn a message that contains a word you choose (`@room`, a user id, a service name) into a problem
so it flashes the wall. Read-only: ttywall only sends `GET` requests of the client-server API (checked before every
request): `/account/whoami`, `/user/<me>/account_data/m.direct`, `/rooms/<id>/state/m.room.name`,
`m.room.canonical_alias` and `m.room.encryption`, `/rooms/<id>/messages` and `/profile/<user>/displayname`. It never
joins a room, sends, sends a read receipt or typing notice, or reports presence. It reads each room's history on every
poll.

Privacy: as for the [Slack plugin](slack.md): only the listed rooms are read, text is kept in memory only (not in
`/metrics`, MQTT or logs), `show: counts` keeps numbers only, message text is untrusted (printable characters, cut).
`names` applies to authors, and to full user ids (`@user:server`) written in a message (`@someone` when not `full`);
a display name typed in a message stays as written.

Refused, with an error on the source:

- direct chats: rooms the account lists in `m.direct`, and rooms with neither a name nor an alias (a direct chat
  that was never marked looks like that);
- encrypted rooms (end-to-end encryption is not supported).

Deleted (redacted) messages disappear at the next poll. An edited message shows its new text. The quoted copy at
the start of a reply is dropped. Images, files, audio and video show as `[image]`, `[file]` and so on (no file name,
nothing is downloaded).

## The account to create

A dedicated account that is used for nothing else. Invite it to the rooms and accept the invitations with any Matrix
client (ttywall never joins), then give its **access token** as the secret `token` (in Element: Settings > Help and
about > Access token; signing that session out revokes it). Matrix has no read-only token: the token can do what the
account can do, so give the account no power level in the rooms. Give the room id (in Element: Room settings >
Advanced, it starts with `!`), not the alias.

## Live updates (optional, off by default)

`live: true` also long-polls `/sync` (filtered to the listed rooms, with `set_presence=offline`), so a new message
shows within seconds; the messages themselves are still fetched as above, and the source keeps polling if the sync
fails. Turn it on only with a token that **no other client uses**: a sync also delivers the session's device
messages (encryption keys), and the server deletes them once the next sync has passed.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Homeserver URL.** e.g. https://matrix.example.com |
| `channels` * | list of text |  | **Channels.** Only these are read (nothing else, no direct messages). One per line: room id (!abc:example.com), optionally / title=name show=text/counts (counts: no message text is kept) |
| `show` | `text` / `counts` | `"text"` | **What to show.** text: messages on the wall (anyone in the room can read them); counts: only numbers per channel, message text is dropped at once |
| `names` | `full` / `initials` / `hidden` | `"full"` | **People's names.** How authors appear: full, initials or not at all |
| `limit` | integer | `10` | **Messages per channel.** The newest messages kept per channel (memory only) |
| `max_age` | string | `"6h"` | **Forget messages older than.** e.g. 30m, 6h, 1d |
| `mentions` | list of text |  | **Words that raise a problem.** A message containing one of these (case-insensitive), such as @here or a name, becomes a problem item so it can flash the wall; empty: never |
| `mention_severity` | `info` / `warn` / `crit` | `"info"` | **Severity of a match.** *Advanced.* |
| `mention_for` | string | `"1h"` | **A match counts for.** A matching message older than this is an ordinary message again *Advanced.* |
| `live` | boolean | `false` | **Live updates.** Also long-poll /sync so new messages show at once. Use it only with a token no other client uses (a sync consumes the session's device messages). Polling continues either way |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Access token of a dedicated account that only reads the rooms | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Channels, mentions, problems, widgets

As in the Slack plugin (see [slack.md](slack.md)), with room ids: `channels` lines `!id:server | title=name
show=counts`, `mentions` (also matched against the user ids the sender mentioned), `mention_severity`,
`mention_for`, `max_age`, `limit`, `names`, `show`; items `msg/<room>/<event>` and `channel/<room>`; facts
`<channel>_messages`, `<channel>_mentions`, `messages`, `mentions`; widgets `feed` and `channels`. The channel title
is the room name (else its alias, or the `title=` you give).

## Request rate

Per poll and room one history request; per room once its name and encryption state, once the account's direct chat
list, and per new author once the display name (cached). Default interval 60 s. A room that becomes encrypted or a
direct chat later is noticed after a restart of the source; its encrypted messages are never shown.
