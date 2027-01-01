# Boards plugin (`board`)

Boards are a small local state that somebody in the room operates (issue #812): a score at the scorer's table, an
order number behind a counter, today's timetable variant, whose turn it is. Nothing is fetched from anywhere: the
definitions are the options of the source, the values are kept in the runtime state (they survive a restart; a lost
state starts empty, never with invented values). Read-only towards everything outside ttywall; the only writes are
ttywall's own state and its own MQTT topics. A board raises no problems.

Do not put personal data on a board: free text is your responsibility and is shown on the wall, sent to your MQTT
broker and returned by the API.

## Scoreboards

A board of kind `scoreboard` is a match: two names, a score read across a sports hall or club room, and a match clock.
No network, no data source; the names are typed in (no logos, no league data). It has its own fields, so you give it
none; on the Boards page choose **Kind: Scoreboard**.

![The scoreboard page with two invented teams](../images/scoreboard.webp)

```yaml
plugins:
  - id: hall
    type: board
    boards:
      - {id: court, label: Court 1, kind: scoreboard, sport: basketball, horn: true}
pages:
  match: {graphics: {scene: scoreboard, source: hall, title: Example Sports Hall}}
```

| `sport` | Clock | Periods | One key adds | Also shown |
|---|---|---|---|---|
| `generic` (default; quiz, darts, games) | none | rounds, no end | 1, 2 or 3 | |
| `football` | up | 2 halves of 45 min | 1 | |
| `basketball` | down | 4 quarters of 10 min | 1, 2 or 3 | team fouls (5 marks), 3 timeouts |
| `handball` | up | 2 halves of 30 min | 1 | 3 timeouts |
| `volleyball` | none | sets to 25 (deciding 15), best of 5 | 1 | serve, 2 timeouts a set |
| `table_tennis` | none | games to 11, best of 5 | 1 | serve, 1 timeout a game |
| `badminton` | none | games to 21, best of 3 | 1 | serve |

Options of a board entry: `sport`, `clock` (`auto`, `up`, `down`, `none`; not for sports in sets), `period_minutes`,
`periods`, `set_points`, `best_of`, and `horn` (off by default: ring the display bell, on displays with a bell setting,
when a period's time is up). The fields are `home`, `away` (names, 24 characters), `home_score`, `away_score`,
`period`, `home_colour` / `away_colour` (`teal`, `violet`, `blue`, `sky`, `white`: never a state colour), `history`
(the finished periods or sets) and, by sport, `*_fouls`, `*_timeouts` (taken), `*_sets` and `serving`.

- **Clock.** It runs on the server: a display that reconnects, and a restarted server, show the right time. A
  count-down stops at zero; a clock that counts up goes on past the period (stoppage time). No tenths are shown.
- **Next period / set.** Stop the clock first. It keeps the score, writes the period's points into the results, starts
  team fouls and the clock again; in a sport in sets it gives the set to the side that leads and starts the points again.
  The two-points-clear rule is not enforced: the operator says when a set is over. Past the last period the page says
  "Overtime", with the same length.
- **Undo** takes back the last entry (points, fouls, timeouts, serve, names, a set clock, next period, reset). Starting
  and stopping the clock are not entries: press again.
- **A running match keeps its page.** While the clock runs, or something has been counted, the match is not decided and
  somebody changed it in the last two hours, a display that shows it does not rotate away, does not jump to another
  page for a critical problem and starts no screensaver. The problem still shows: the alert border, the count in the
  page's top line, the banner and the bell. Page keys and commands still work. The page option `hold: false` turns
  this off (a `score` box on a text page always holds).

**Page** (`graphics: {scene: scoreboard, source, ...}`, graphics displays; text displays get the `score` widget):
`board` (default: the first scoreboard of the source), `title`, `tz`, `hour_format`, `alerts`, `operator` (the strip
with the last entry and the keys; turn it off on a screen only the public sees), `hold`. A change of score pulses the
team's card once; a stopped clock says so in words with a pause mark.

**Display keys** (keyboard mode `operate`, while the page is on screen; arrows and `n` still change the page):

| Key | Does |
|---|---|
| `1` `2` `3` / `8` `9` `0` | home / guests +1 +2 +3 (one-point sports: `1` home, `0` or `8` guests) |
| `4` / `7` | home / guests one point less |
| Space | start or stop the clock |
| `f` / `g` | foul home / guests |
| `t` / `y` | timeout home / guests |
| `s` | serve to the other side |
| `p` | next period or set |
| `u` | undo |
| `r` `r` | reset (press twice; names and colours stay) |

**Web, API, MQTT.** The Boards page has large buttons for all of it. Over the API, besides the field actions
(`inc`/`dec` with `value` for the points, `set`, `undo`, `reset`), a scoreboard has `clock` (`value`: `start`, `stop`,
`toggle`, `reset` or a time such as `07:30`) and `next_period`. Over MQTT it has the entities of its fields plus
`Clock` (the word running, stopped or ready), `Clock start` / `stop` / `reset` and `Next <period>` buttons.

## Order counters

A board of kind `counter` is the screen behind a counter: which order numbers are ready to collect, which are being
prepared, today's specials and the opening hours. **Numbers only, never names**: the two number lists take nothing but
whole numbers from 1 to 9999. It has its own fields, so you give it none; on the Boards page choose **Kind: Order
counter**.

![The counter page of an invented bakery](../images/counter.webp)

```yaml
plugins:
  - id: shop
    type: board
    boards:
      - {id: counter, label: Mill Lane Bakery, kind: counter}
pages:
  serving: {graphics: {scene: counter, source: shop}}
```

| Field | What |
|---|---|
| `preparing` | the orders being made, the one waiting longest first (at most 30) |
| `ready` | the orders that can be collected (at most 30; when full, the one waiting longest makes room) |
| `specials` | up to 500 rows of Name, Note and Price; the page shows four (six without opening hours). The price is the text you type, with or without a currency |
| `status` | `open`, `closed` or nothing: the word in the page's header. Nothing is worked out from the hours |
| `hours` | today's hours as text, for example `7:00 - 18:00`; with `open` the header adds "until 18:00" |
| `hours_note`, `hours_note2` | two short lines under it, for example the Sunday hours and the closed day |

A number moves through three steps. **New order** (`order`): the next number, or the one the till gives. **Ready**
(`call`): it moves to "Ready to collect". **Collected** (`collect`): it leaves the board. Without a number, `call`
takes the order waiting longest and `collect` the one ready longest. A number that was never ordered can be called
directly. Each step is one **Undo**; **Reset** takes all numbers off and counts from 1 again, and keeps the specials,
status and hours.

Options of a counter entry: `ready_keep_minutes` (a ready number leaves by itself after so many minutes; default: it
stays until collected), `bell` (ring the display bell, on displays with a bell setting, when a number becomes ready) and
`number_prefix` (up to two letters shown before every number, `A47`; you still type and send `47`).

**Page** (`graphics: {scene: counter, source, ...}`; text displays get the `numbers` and `specials` widgets): `board` (default: the
first counter of the source), `title` (default: the board's label), `tz`, `hour_format`, `alerts`. The newest ready
number is very large. It is inverted for two seconds when it arrives and marked **Just ready** for two minutes. Up to
three earlier ones stand below it and five orders under "Preparing"; when there are more, the last tile says "+3".

**Display keys** (keyboard mode `operate`, while the page is on screen; arrows and `n` still change the page):

| Key | Does |
|---|---|
| `0` to `9` | type an order number (forgotten after 15 s, or with Esc) |
| Enter | ready: the typed number, or the order waiting longest |
| `o` | new order: the typed number, or the next one |
| `c` | collected: the typed number, or the one ready longest |
| `u` | undo |
| `r` `r` | take all numbers off (press twice) |

**Web, API, MQTT.** The Boards page has a number box, New order, Ready now, and a button per number; specials and hours
are under "Specials, opening hours and corrections". A till uses the API: `POST
/api/v1/boards/<source>/<id>/order|call|collect` with `{}` or `{"value": 47}` and a token of scope `control`, or an
[inbound webhook](../webhooks.md) with the `counter` action. Over MQTT
the board has buttons New order, Next ready and Collected, a text entity for each of the three with a number
(`<instance>/board/<source>/<id>/call/set` with `47` or `PRESS`), a sensor "Now serving" and the entities of its
fields.

## The account to create

None: this plugin reads nothing from outside ttywall.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `boards` | list of rows |  | **Boards.** The boards (the Boards page edits these and their fields) |
| `fields` | list of rows |  | **Fields.** The fields of the boards, in the order they are shown |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

Two lists: `boards` (`id`, `label`, `kind`) and `fields`, each field naming its board. The Boards page edits both.

| Field option | Meaning |
|---|---|
| `board` | id of the board |
| `id` | letters, digits, `-` and `_` (not `undo` or `reset`); used in topics, commands and widget options |
| `label` | shown on the wall (default: the id) |
| `type` | `number` (default), `text`, `choice` or `list` |
| `min`, `max`, `step` | number: limits, and what `+` and `-` add (default 1) |
| `max_length` | text: most characters (default and most: 200) |
| `choices` | choice: separated by commas |
| `columns` | list: column names separated by commas (default: one column, named like the field) |

```yaml
plugins:
  - id: hall
    type: board
    boards:
      - {id: match, label: Match}
      - {id: counter, label: Counter}
    fields:
      - {board: match, id: home, label: Home, type: number, min: 0}
      - {board: match, id: away, label: Guests, type: number, min: 0}
      - {board: match, id: period, label: Period, type: choice, choices: "1st, 2nd, extra"}
      - {board: counter, id: ready, label: Ready, type: list}
      - {board: counter, id: specials, label: Specials, type: list, columns: "Dish, Price"}
```

## Limits

| What | Limit |
|---|---|
| boards per source, fields per board | 20, 30 |
| text field, list cell | 200, 120 characters |
| choices, list columns | 50, 6 |
| rows and size of one list | 500, 48 KiB |
| changes from one origin | 120 a minute |
| undo | the last 20 changes of each board (at least 10 when long lists are involved) |

## Operating a board

Every way goes through the same controller; the latest change wins, each one is audited (with who and from where,
never with the text of a text field or a list) and can be undone. In the web interface and the API a change
needs an administrator or a token of scope `control`: a viewer account and a `read` token can only look (a viewer may
acknowledge and operate timers, but not change boards).

- **Boards page**: large buttons for numbers and choices, a box for texts, rows to add and remove, Undo and Reset.
  Works on a phone. Administrators add, edit and delete boards there.
- **Display keyboard** (operate mode): Tab to a `board` box, Enter opens it. Up/Down pick a field (or a row of a
  list), `+` and `-` change a number or a choice, `-` removes a list row (with none picked: the last), `u` undoes.
  Text and new rows are typed on the Boards page.
- **API**: `GET /api/v1/boards`; `POST /api/v1/boards/<source>/<id>/<action>` with `{"field": ..., "value": ...}`
  (`set`, `inc`, `dec`, `next`, `prev`, `clear`, `add`, `remove`, `reset`, `undo`). `remove` takes a row number from 0,
  the first cell, or the whole row as a list of cells (409 `gone` when it is no longer there); without a value the last
  row goes.
- **MQTT**: see below.

### Filling a list

On the Boards page, **Import...** takes a file or pasted lines, shows a preview (how many rows, what is left out) and
changes nothing until you press Import; replacing or appending is one step to undo. A list with one column takes each
line whole; with more columns the cells are separated by tabs, semicolons or commas (as the first line has), quotes
work as in CSV, and a first line with the column names is skipped. The same over the API: `POST
/api/v1/boards/<source>/<id>/import` with `{"field", "text", "mode": "replace"|"append", "dry_run": false}` (without
`"dry_run": false` it is a preview).

## What counts as a problem

Nothing.

## Home Assistant over MQTT

With MQTT on, every board is a device (via the ttywall server) with `unique_id`s `<instance>_board_<source>_<id>_<entity>`:

| Entity | For | What |
|---|---|---|
| `number` + two `button`s (+, -) | number fields | set or step |
| `text` | text fields | set |
| `select` | choice fields | set |
| `sensor` (rows, the first 50 as attributes), `text` add, `button` remove last | list fields | a new row is the text (for several columns one CSV line, or a JSON array) |
| `button` Undo, `button` Reset | the board | |

The state is one retained JSON document on `<instance>/board/<source>/<id>/state`; commands are
`<instance>/board/<source>/<id>/<field>/set`, `.../<field>.up|.down|.add|.remove/set` and `.../undo|reset/set`
(`PRESS`). Retained commands are ignored. A field with no value shows as unknown.

Renaming a `board` source keeps the values, but the Home Assistant entities carry the source id: Home Assistant sees
new entities and the old ones are removed.

## Widgets

The text widgets are the default and the fallback: any board can be put on a page before it has a page of its own.

| Widget | Shows | Options |
|---|---|---|
| `board.fields` | one row per field: label and value (`-` = not set; a list shows its number of rows) | `board` (default: the first), `fields` (ids, in that order) |
| `board.list` | the rows of one list field, with column headers when it has several | `board`, `field` (default: the first list) |
| `board.score` | a scoreboard: names, the score in block digits, period and clock (from 40x8) | `board` (default: the first scoreboard) |
| `board.line` | a scoreboard on one line, for a status row | `board` |
| `board.numbers` | an order counter: ready (the newest large when there is room) and preparing numbers | `board` (default: the first counter) |
| `board.specials` | its specials and opening hours | `board` |

## Request rate

None: no request leaves ttywall. The source publishes on every change, and about every `interval` / 2 seconds.

## Built-in exception to `scripts/plugin-check`

`board` is a built-in: it imports `ttywall.core.boards` (the engine the controller, MQTT bridge and keyboard share), so
check 3c reports it, as for `timer`. It has no fake server (checks 2b, 3a, 3b) since it reads nothing.
