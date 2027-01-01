# Boards plugin (`board`)

Boards are a small local state that somebody in the room operates (issue #812): a score at the scorer's table, an
order number behind a counter, today's timetable variant, whose turn it is. Nothing is fetched from anywhere: the
definitions are the options of the source, the values are kept in the runtime state (they survive a restart; a lost
state starts empty, never with invented values). Read-only towards everything outside ttywall; the only writes are
ttywall's own state and its own MQTT topics. A board raises no problems.

Do not put personal data on a board: free text is your responsibility and is shown on the wall, sent to your MQTT
broker and returned by the API.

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

## Request rate

None: no request leaves ttywall. The source publishes on every change, and about every `interval` / 2 seconds.

## Built-in exception to `scripts/plugin-check`

`board` is a built-in: it imports `ttywall.core.boards` (the engine the controller, MQTT bridge and keyboard share), so
check 3c reports it, as for `timer`. It has no fake server (checks 2b, 3a, 3b) since it reads nothing.
