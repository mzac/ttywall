# IRC plugin (`irc`)

Shows the messages of the IRC channels you choose as they arrive, as a feed (`feed` widget) and as counts
(`channels` widget), and can turn a message that contains a word you choose into a problem so it flashes the wall.
Read-only: the source joins and listens. The only commands it can send are `CAP`, `AUTHENTICATE`, `NICK`, `USER`,
`JOIN`, `PONG` and `QUIT` (one function builds every line and refuses anything else). It cannot send `PRIVMSG` or
`NOTICE`, so it never speaks and answers no CTCP query. Joining is visible: the others in a channel see the nickname.

IRC keeps no history: the feed starts empty when the source connects and after a restart of ttywall. Behind a
bouncer that replays messages with `server-time`, the replayed ones show with their own time.

Privacy: as for the [Slack plugin](slack.md): only the listed channels are kept (private messages to the nickname
are dropped unread), text stays in memory only (not in `/metrics`, MQTT or logs), `show: counts` drops the text as
it arrives, and `names` applies to authors. A nickname typed inside a message stays as written.

## The account to create

None is needed for an open channel. For a network or bouncer that wants a login, register an account that is used
for nothing else, give it no operator rights, and set `account` and the secret `password`: the source logs in with
SASL PLAIN. The password is only sent over TLS. Server passwords (`PASS`), client certificates and channel keys are
not supported.

## Connection

TLS on port 6697 by default; the certificate is verified. `ca_file` trusts a private CA, `fingerprint` pins the
certificate, `verify: false` switches the check off. `tls: false` (port 6667) is for a trusted network only.

The source cannot send `PING`, so it relies on the server's (every few minutes, the usual case) and on TCP
keepalive; after 10 minutes without a byte it reconnects. A kick, a closed connection or an `ERROR` fail the source,
which connects again with the usual back-off. A channel that cannot be joined is an error that names its line.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `host` * | string |  | **Server.** e.g. irc.example.com |
| `port` | integer |  | **Port.** 6697 with TLS, 6667 without *Advanced.* |
| `tls` | boolean | `true` | **TLS.** Off only for a server on a trusted network; no password is sent then *Advanced.* |
| `nick` | string | `"ttywall"` | **Nickname.** A _ is added when it is taken |
| `account` | string |  | **Account.** SASL account name (default: the nickname) |
| `channels` * | list of text |  | **Channels.** Only these are read (nothing else, no direct messages). One per line: channel name (#ops), optionally / title=name show=text/counts (counts: no message text is kept) |
| `show` | `text` / `counts` | `"text"` | **What to show.** text: messages on the wall (anyone in the room can read them); counts: only numbers per channel, message text is dropped at once |
| `names` | `full` / `initials` / `hidden` | `"full"` | **People's names.** How authors appear: full, initials or not at all |
| `limit` | integer | `10` | **Messages per channel.** The newest messages kept per channel (memory only) |
| `max_age` | string | `"6h"` | **Forget messages older than.** e.g. 30m, 6h, 1d |
| `mentions` | list of text |  | **Words that raise a problem.** A message containing one of these (case-insensitive), such as @here or a name, becomes a problem item so it can flash the wall; empty: never |
| `mention_severity` | `info` / `warn` / `crit` | `"info"` | **Severity of a match.** *Advanced.* |
| `mention_for` | string | `"1h"` | **A match counts for.** A matching message older than this is an ordinary message again *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | SASL password of the account (optional; sent over TLS only) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## Channels, mentions, problems, widgets

As in the Slack plugin (see [slack.md](slack.md)), with channel names: `channels` lines `#ops | title=name
show=counts`, `mentions`, `mention_severity`, `mention_for`, `max_age`, `limit`, `names`, `show`; facts
`<channel>_messages`, `<channel>_mentions`, `messages`, `mentions`; widgets `feed` and `channels`. A channel's
title is its name without the `#`. Channel messages and channel notices are shown, `/me` as `* text`; colour codes
are removed.

## Request rate

Nothing is polled. One connection is kept open; what arrives is shown within about a second, and `interval`
(default 60 s) is how often ages are refreshed.
