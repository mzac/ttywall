# Mattermost plugin (`mattermost`)

Shows the recent posts of the Mattermost channels you choose, as a feed (`feed` widget) and as counts (`channels`
widget), and can turn a post that contains a word you choose (`@all`, `@here`, a service name) into a problem so it
flashes the wall. Read-only: ttywall only sends `GET` requests to `/api/v4/channels/<id>`,
`/api/v4/channels/<id>/posts` and `/api/v4/users/<id>` (checked before every request); it never posts or marks
anything read. The source polls; live updates over the websocket are optional (below).

Privacy: as for the [Slack plugin](slack.md): only the listed channels are read, direct and group messages are
refused, text is kept in memory only (not in `/metrics`, MQTT or logs), `show: counts` keeps numbers only, post text
is untrusted (printable characters, cut). System posts (joins, header changes) and deleted posts are skipped; a post with only an attachment (alert
integrations) shows the attachment's `fallback` (else its title and text). A channel the account cannot read (HTTP
403/404) fails the poll with that message.

## The account to create

A dedicated account (or bot account) that is a member of the channels and has no other rights, with a **personal
access token** (or the bot's token) as the secret `token`. Give the channel id (Channel info > View info; a 26
character id), not its name.

## Live updates (optional, off by default)

`live: true` also listens on `/api/v4/websocket`, so a new post shows within seconds. The token goes in the upgrade
request and nothing is ever sent on the socket. It is off by default because Mattermost shows an account with an open
websocket as **online**. An event only says which channel changed; its posts are then fetched with `GET`, and the
source keeps polling if the websocket fails.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Server URL.** e.g. https://chat.example.com |
| `channels` * | list of text |  | **Channels.** Only these are read (nothing else, no direct messages). One per line: channel id, optionally / title=name show=text/counts (counts: no message text is kept) |
| `show` | `text` / `counts` | `"text"` | **What to show.** text: messages on the wall (anyone in the room can read them); counts: only numbers per channel, message text is dropped at once |
| `names` | `full` / `initials` / `hidden` | `"full"` | **People's names.** How authors appear: full, initials or not at all |
| `limit` | integer | `10` | **Messages per channel.** The newest messages kept per channel (memory only) |
| `max_age` | string | `"6h"` | **Forget messages older than.** e.g. 30m, 6h, 1d |
| `mentions` | list of text |  | **Words that raise a problem.** A message containing one of these (case-insensitive), such as @here or a name, becomes a problem item so it can flash the wall; empty: never |
| `mention_severity` | `info` / `warn` / `crit` | `"info"` | **Severity of a match.** *Advanced.* |
| `mention_for` | string | `"1h"` | **A match counts for.** A matching message older than this is an ordinary message again *Advanced.* |
| `live` | boolean | `false` | **Live updates.** Also listen on the websocket so new posts show at once. The account then appears online. Polling continues either way |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Personal access token or bot token of an account that can only read the channels | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Channels, mentions, problems, widgets

Identical to the Slack plugin (see [slack.md](slack.md)): `channels` lines `ID | title=name show=counts`,
`mentions`, `mention_severity`, `mention_for`, `max_age`, `limit`, `names`, `show`; items `msg/<channel>/<id>`
and `channel/<id>`; facts `<channel>_messages`, `<channel>_mentions`, `messages`, `mentions`; widgets `feed` and
`channels`. The channel title is the display name (or the `title=` you give). Author names are the user names;
`names` applies to authors only, an `@username` written in a post stays as written.

## Request rate

Per poll and channel one posts request (at most 15 posts); per channel once its details, and per new author once
the user (cached). Default interval 60 s.
