# Slack plugin (`slack`)

Shows the recent messages of the Slack channels you choose, as a feed (`feed` widget) and as message counts
(`channels` widget), and can turn a message that contains a word you choose (`@here`, a service name) into a
problem so it flashes the wall. Read-only, in both senses: ttywall only sends `GET` requests to
`conversations.history`, `conversations.info` and `users.info` (checked before every request), and it never posts,
joins a channel or marks anything read. With live updates (below) it also sends the one `POST`
`apps.connections.open`, which only hands out a websocket address.

Privacy: a chat on a wall is visible to anyone in the room. Only the channels you list are read, direct messages
and group chats are refused, message text is kept in memory only (never in `/metrics`, MQTT or logs; a matching
message's problem is titled with the channel and the author, and that title is published like any problem's), and `show: counts` (for all
channels, or per channel) drops the text at once, looks up no names and keeps numbers only. `names` also applies
to people mentioned in a message (`<@U123>` becomes `@A.E.` with `initials`, `@someone` with `hidden`). A `title=`
on a channel line does not skip the check that the id is a channel and not a direct message. Message text from
Slack is untrusted: only printable characters are kept and long messages are cut.

## The account to create

A Slack app with a **bot token** (`xoxb-...`, the secret `token`) and only the scopes `channels:history`,
`channels:read` and `users:read` (add `groups:history` and `groups:read` for private channels you want to show).
Invite the bot to each channel (`/invite @name`): Slack lets a bot read the history only of channels it is in. The
channel id is in the channel's details (starts with `C` or `G`). Without `users:read` names fall back to user ids.

## Live updates (optional)

Without more setup the source polls. For new messages to show within seconds, switch on **Socket Mode** in the Slack
app, subscribe the bot to the events `message.channels` (and `message.groups` for private channels), create an
**app-level token** (`xapp-...`) with only `connections:write`, and give it as the secret `app_token`. No public
address is needed. On the websocket ttywall sends nothing but the acknowledgement of each event. An event only says
which channel changed; its messages are then fetched as above. If the connection cannot be opened or drops, the
source keeps polling and tries again. Use an app of its own: Slack spreads events over all connections of an app.
`live: false` switches it off.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` | string (uri) | `"https://slack.com/api"` | **API URL.** https://slack.com/api (change only for a proxy) *Advanced.* |
| `channels` * | list of text |  | **Channels.** Only these are read (nothing else, no direct messages). One per line: channel id, optionally / title=name show=text/counts (counts: no message text is kept) |
| `show` | `text` / `counts` | `"text"` | **What to show.** text: messages on the wall (anyone in the room can read them); counts: only numbers per channel, message text is dropped at once |
| `names` | `full` / `initials` / `hidden` | `"full"` | **People's names.** How authors appear: full, initials or not at all |
| `limit` | integer | `10` | **Messages per channel.** The newest messages kept per channel (memory only) |
| `max_age` | string | `"6h"` | **Forget messages older than.** e.g. 30m, 6h, 1d |
| `mentions` | list of text |  | **Words that raise a problem.** A message containing one of these (case-insensitive), such as @here or a name, becomes a problem item so it can flash the wall; empty: never |
| `mention_severity` | `info` / `warn` / `crit` | `"info"` | **Severity of a match.** *Advanced.* |
| `mention_for` | string | `"1h"` | **A match counts for.** A matching message older than this is an ordinary message again *Advanced.* |
| `live` | boolean | `true` | **Live updates.** With an app-level token set, use Socket Mode so new messages show at once. Polling continues either way |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Slack bot token (xoxb-...) with channels:history, channels:read, users:read only | `token_file: /path` or `token_env: VARIABLE` |
| `app_token` | Optional app-level token (xapp-...) with connections:write only, for live updates | `app_token_file: /path` or `app_token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Channels, mentions, problems

`channels` holds one line per channel: `C0123ABCD | title=ops show=counts` (options optional; at most 10 channels).
`mentions` is a list of words; a message that contains one (case-insensitive, after Slack's markup is turned into
text: `<!here>` is `@here`, `<@U123>` is `@name`, links their label) becomes an item with `mention_severity` for
`mention_for` (default 1 h), then an ordinary message again. A word is matched against the text as shown, the
text with full names and the raw markup, so `@Alex Example` still matches under `names: initials`, and a user id
(`U0123ABCD`) matches in every mode, also with `names: hidden` or `show: counts`, where names are not looked up. A message with no text of its own (alert
bots often post only an attachment) shows the first attachment's `fallback` (else its title and text). Ack and mute work as for any problem. Items:
`msg/<channel>/<ts>` per message (OK unless matched) and `channel/<id>`; facts `<channel>_messages`,
`<channel>_mentions`, `messages`, `mentions`. "Messages" are those within `max_age` (default 6 h), at most `limit`
per channel; Slack's read state is not available to a bot, so there are no unread counts.

## Widgets

- `feed`: newest message at the bottom, wrapped; age, channel (when more than one), author, text; a matched
  message in the severity colour and bold. Options `channel` (title), `max`.
- `channels`: per channel the messages in the window, matches and age of the last one.

## Request rate

Per poll and channel: one `conversations.history` (limit at most 15) plus, once per channel and per new user, an
`info` call (cached). Slack limits `conversations.history` much more tightly for some apps (commercially
distributed apps outside the Marketplace: about one request per minute). The source copes: each poll starts at
the next channel, a channel whose request is rate-limited keeps its last messages, and the poll only fails when no
channel answers. Under such a limit each poll refreshes at least one channel, so with N channels a channel's
messages are at most N polls old.

Matrix, Discord, Mattermost and IRC have the same feed: [matrix.md](matrix.md), [discord.md](discord.md),
[mattermost.md](mattermost.md), [irc.md](irc.md). Not built: threads, reactions, files, sending (needs an owner
decision, #136).
