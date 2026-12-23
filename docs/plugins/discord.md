# Discord plugin (`discord`)

Shows the recent messages of the Discord channels you choose, as a feed (`feed` widget) and as counts (`channels`
widget), and can turn a message that contains a word you choose (`@everyone`, a user id, a service name) into a
problem so it flashes the wall. Read-only: ttywall only sends `GET` requests to `/channels/<id>` and
`/channels/<id>/messages` (checked before every request). It never posts, reacts, shows typing or joins anything,
and with the gateway (see Live updates) the bot identifies as invisible, so it stays shown as offline.

Privacy: as for the [Slack plugin](slack.md): only the listed channels are read, direct and group messages are
refused, text is kept in memory only (not in `/metrics`, MQTT or logs), `show: counts` keeps numbers only, message
text is untrusted (printable characters, cut). `names` applies to authors and to user mentions in the text. Role and
channel mentions show as `@role` and `#channel`. Joins, pins and other events are skipped. A message with only an
embed (alert webhooks) shows the embed's title and description, one with only a file shows `[attachment]`.

## The account to create

A **bot** application (Discord developer portal), never a user account or user token: automating a user account
breaks the Discord rules. Turn on the **Message Content Intent** for the bot (without it Discord returns other
people's messages empty, and they show as `[no text]`). Invite the bot with the permissions **View Channels** and
**Read Message History** only, and give its token as the secret `token`. Channel ids: turn on developer mode in
Discord, then right click the channel > Copy Channel ID. Text channels, announcement channels, threads and the text
chat of voice channels work; a forum channel is read by the id of one of its threads.

## Live updates

With `live` (on by default) the source also connects to the Discord gateway, so a new message shows within seconds.
The bot identifies as **invisible**, asks only for the intent "guild messages" (no privileged intent: that a message
exists is enough, its content is fetched with `GET` as above) and sends nothing but that identify and heartbeats. If
the gateway cannot be reached the source keeps polling and tries again after 90 seconds, doubling to 15 minutes
(Discord allows 1000 identifies a day). `live: false` switches it off.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` | string (uri) | `"https://discord.com/api/v10"` | **API URL.** https://discord.com/api/v10 (change only for a proxy) *Advanced.* |
| `channels` * | list of text |  | **Channels.** Only these are read (nothing else, no direct messages). One per line: channel id (a number), optionally / title=name show=text/counts (counts: no message text is kept) |
| `show` | `text` / `counts` | `"text"` | **What to show.** text: messages on the wall (anyone in the room can read them); counts: only numbers per channel, message text is dropped at once |
| `names` | `full` / `initials` / `hidden` | `"full"` | **People's names.** How authors appear: full, initials or not at all |
| `limit` | integer | `10` | **Messages per channel.** The newest messages kept per channel (memory only) |
| `max_age` | string | `"6h"` | **Forget messages older than.** e.g. 30m, 6h, 1d |
| `mentions` | list of text |  | **Words that raise a problem.** A message containing one of these (case-insensitive), such as @here or a name, becomes a problem item so it can flash the wall; empty: never |
| `mention_severity` | `info` / `warn` / `crit` | `"info"` | **Severity of a match.** *Advanced.* |
| `mention_for` | string | `"1h"` | **A match counts for.** A matching message older than this is an ordinary message again *Advanced.* |
| `live` | boolean | `true` | **Live updates.** Use the gateway so new messages show at once (the bot stays invisible). Polling continues either way |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Discord bot token (never a user token) of a bot that can only view and read the channels | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Channels, mentions, problems, widgets

As in the Slack plugin (see [slack.md](slack.md)): `channels` lines `ID | title=name show=counts`, `mentions`,
`mention_severity`, `mention_for`, `max_age`, `limit`, `names`, `show`; items `msg/<channel>/<id>` and
`channel/<id>`; facts `<channel>_messages`, `<channel>_mentions`, `messages`, `mentions`; widgets `feed` and
`channels`.

## Request rate

Per poll and channel one messages request (at most 15 messages); per channel once its details. Default interval
60 s. A rate-limited channel keeps its last messages.
