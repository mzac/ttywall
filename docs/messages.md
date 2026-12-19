# Message board

Short notes on the wall: "Dinner's ready", "Change window 22:00 to 23:00", "Washing machine done". A message is shown as
a banner under the header of the pages of the displays it is for, and in the `messages` box. It ends by itself, is
deleted, or is put away at the display with the keyboard. (Issue #130. The bell is #135, video wall members #134: both
build on this.)

## A message

| Field | Meaning |
|---|---|
| `text` | Required. Printable characters only (control characters and line breaks become spaces), at most 300 characters (cut with `~`). |
| `title` | Optional, at most 40 characters. Shown bold above the text (in front of it on a small screen). |
| `severity` | `info` (default), `warn` or `crit`: the colour of the banner (blue, amber, red). |
| `ttl` | Seconds it stays, more than 0, at most 30 days. Default one hour. |
| `until` | Instead of `ttl`: a time, ISO 8601 (`2030-01-01T22:00:00`; without a zone it is the server's time zone) or epoch seconds. Not both with `ttl`. |
| `target` | `"all"` (default), `{"display": "<id>"}` or `{"dashboard": "<id>"}` (every display showing that dashboard now). The string forms `display:<id>` and `dashboard:<id>` work too. An unknown display or dashboard is refused. |
| `flash` | Optional. Default: `crit` flashes, the others do not. `true`/`false` overrides. |
| `bell` | Optional, default `false`. `true` rings the bell of the displays it is shown on once (#256). |

Flashing follows the normal flash rules: the whole of it stops while flashing is switched off (Alerts > Flashing, the
MQTT switch) or the display never flashes, while muted, and a message stops flashing five minutes after it was posted
(it stays shown). Never faster than the page's 1 Hz two-phase flash. A flashing banner alternates its colours; it
never needs more than the banner rows to be redrawn.

Messages are kept in the runtime state (the database), so they survive a restart; the expired ones are dropped.
At most 100 are on the board and one origin (a web user, an API token, MQTT) may post 20 a minute (429
`rate_limited`). Every post, delete and "delete all" is written to the audit log (History). Posting is not a
configuration change: it works with `TTYWALL_CONFIG_READONLY`.

## Posting

**Web interface**: *Messages* in the top menu. Everyone who is signed in can read; posting and deleting need the
`control` scope, which administrators and viewer accounts have (INTERFACES section 12).

**REST** (`Authorization: Bearer` token with scope `control`, or a signed-in session with the CSRF header):

```
POST   /api/v1/messages          {"text": "Dinner's ready", "title": "Kitchen", "severity": "info", "ttl": 600,
                                  "target": {"display": "kitchen"}, "flash": false}   -> 201, the message
GET    /api/v1/messages          -> {"messages": [...newest first...], "limits": {...}}      (read scope)
DELETE /api/v1/messages/<id>     -> 200 or 404 (expired already)
DELETE /api/v1/messages          -> {"deleted": N}
```

```
curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"text":"Change window 22:00-23:00","severity":"warn","ttl":7200}' http://ttywall.example.net:8080/api/v1/messages
```

Errors are `{"error": {"code", "message"}}`: 422 `invalid` (what is wrong is in the message), 409 `board_full`,
429 `rate_limited` (with `Retry-After`).

**MQTT** (Home Assistant discovers these): a `text` entity **Message** on the server device (all displays, or the
`target` you give) and one on every display (that display); a **Clear messages** button; a **Messages** sensor (how
many are active). The command topic takes plain text (an `info` message with the default time) or a JSON object with the
same fields as the API:

```
ttywall/message/set                    {"text": "Change window", "severity": "warn", "ttl": 7200, "target": "dashboard:ops"}
ttywall/display/kitchen/message/set    Dinner's ready
```

The state topics show the text of the newest active message for them (empty when none). A payload that is not valid
posts nothing (the log says why). A message from MQTT is audited as `MQTT command`. Publish without `retain`: a
retained post or clear on a command topic is ignored (it would post again on every reconnect and restart).

### Home Assistant automations

```yaml
# a notify-style action: show the washing machine on the kitchen display for 30 minutes
- alias: Washing machine done
  trigger:
    - platform: state
      entity_id: binary_sensor.washing_machine_running
      to: "off"
  action:
    - service: mqtt.publish
      data:
        topic: ttywall/display/kitchen/message/set
        payload: '{"text": "Washing machine done", "title": "Laundry", "ttl": 1800}'

# a critical note on every display when the freezer door stays open (flashes for five minutes)
- alias: Freezer door open
  trigger:
    - platform: state
      entity_id: binary_sensor.freezer_door
      to: "on"
      for: "00:05:00"
  action:
    - service: mqtt.publish
      data:
        topic: ttywall/message/set
        payload: '{"text": "Freezer door open", "severity": "crit", "ttl": 3600}'

# take it away again
- service: button.press
  target:
    entity_id: button.ttywall_clear_messages
```

With the REST API instead, use `rest_command` with the token in `secrets.yaml`.

## On the display

Option `displays.<id>.messages` (Displays > Edit display > Messages):

- `banner` (default): the banner and the box.
- `widget-only`: only the `messages` box lists them.
- `off`: nothing of the board on this display.

**The banner.** Under the header row, above the page, which gets the remaining rows (nothing is shown when the page area
has fewer than 5 rows or the screen is narrower than 20 columns). It shows the most severe active message of the display
(the newest of equals); `+N more` says how many others wait. Title on its own row, the text wrapped over up to three rows
(one on a small screen, title in front). On graphics pages (radar, cameras, studio clock) the same banner is drawn inside the picture,
as a bar across the top (on the radar it covers the header row with the title and clock while it is shown). Text
displays, the text mirror in Displays and `/view?display=` show it (the mirror of a graphics page shows the text
version, banner included). `/view?dashboard=` shows what every display of that dashboard gets: messages for all
displays and for the dashboard (never flashing), not one display's own.

**The `messages` box** (any page, source-less like `problems`): `{widget: messages, options: {limit: 20}}` lists the
display's messages newest first, `HH:MM SEV title: text`, the border in the colour of the most severe one. In the page
editor it is *Messages (the message board)*; its preview lists every active message.

**Dismissing** is local to the display (a banner is a note, nothing is deleted):

- `x` puts the banner message on screen away; the next one shows. Built in, so it cannot be a custom key. Needs only the
  `navigate` mode of the keyboard.
- `Esc` does the same while a banner is shown (otherwise Esc is the page's own again).
- Changing the page by key (arrows, `n`/`p`, digits, a custom page key) puts away every message on that display. The
  rotation changing the page does not.
- A message posted later shows again. A dismissal is not saved: after a restart of the server or a reconnect of the
  display the banner is back while the message lives.
- Deleting in the web interface or letting it expire removes it everywhere.

## Where it lives

`core/messages.py` (board, checks, expiry, rate limit; saved by `core/state.py` in the runtime state), `control/controller.py`
(`post_message`, `delete_message`, `clear_messages`), `web/api_messages.py`, `control/mqtt.py`, `render/messages.py` (banner
and box), `render/gfx/radar.py` / `cameras.py` / `studioclock.py` (`set_banner`), `transport/viewers.py` (`_messages`: what each display gets),
`transport/keysession.py` (`msg_dismiss`). Interfaces: INTERFACES section 20.

The bell (#256): `bell: true` (web form "Bell", API, MQTT JSON) rings the console bell of the displays the message is shown on
once, when it arrives, if their `bell` setting is not `off` (quiet hours and mute apply; docs/display-device.md).

Not built: video wall members (#134), and acknowledging a message back into Home
Assistant.
