# Inbound webhooks

Other systems can drive the displays without Home Assistant in between: UniFi Protect's Alarm Manager, Frigate,
Uptime Kuma, Grafana, Alertmanager, a script on a NAS. Each system calls a **secret URL** with its own JSON body; the
**rules** of the webhook look at the body and command displays (issue #151).

Webhooks are settings objects like pages and schedules: Settings > Webhooks in the web interface, `/api/v1/webhooks`, or
`webhooks:` in the bootstrap file. They are not available through Home Assistant ingress (a sender cannot sign in there):
use the app's own port, and put a TLS-terminating proxy in front of it when the sender is not on your network.

## The URL

```
POST http://<server>:8080/api/v1/hooks/<id>/<secret>
```

* The secret is made by the server (192 random bits) when the webhook is created or renewed, **shown once**, and kept
  only as a SHA-256 hash. It is compared in constant time. Wrong secret, unknown webhook and a disabled webhook all
  answer the same `404 not_found`. "New secret" in the web interface (or `POST /api/v1/webhooks/<id>/regenerate`) makes
  the old URL stop working at once.
* The body must be a JSON object, at most **64 KiB**. Any `Content-Type` is accepted (some senders cannot set it).
* The answer is `{"ok": true, "matched": N}`. Nothing of the body is echoed, logged or stored.
* Optional **source addresses** (`allow_ips`: addresses or networks such as `192.0.2.0/24`): other addresses get 403.
  Behind a reverse proxy the address is the one the proxy reports only if the proxy is a trusted proxy of ttywall.
* Optional **signature**: set a signing secret (the "Sign" button, `PUT /api/v1/webhooks/<id>/signing-secret`; it is
  stored encrypted and never shown again). Deliveries must then carry
  `X-Ttywall-Signature: sha256=<hex HMAC-SHA256 of the raw body with that secret>` (401 `bad_signature` otherwise).
  For senders that can sign; the URL secret is the credential for those that cannot.
* Limits: 30 deliveries per minute per webhook by default (`rate`, 429 with `Retry-After`), 120 requests a minute and
  10 refused ones a minute from one address.
* Deliveries are commands, not settings changes: they work with `TTYWALL_CONFIG_READONLY`.

## A webhook and its rules

In the web interface the rules are edited with a **form**: per rule a name, conditions (path, operator, value; several
values for "is one of" separated by commas; text without quotes, while numbers, `true`, `false` and `null` are taken
as such, so text that looks like one goes in double quotes: `"0"`), the actions with pickers for pages, dashboards, displays
and cameras (the camera list comes from the camera sources; a name can also be typed), `for` and `cooldown`. The **JSON**
button shows the same rules as the data below and takes edits back. Rules the form cannot show (a condition outside the
simple `path operator value` shape, extra fields, a message `flash`, commas inside list values or `clear` keys) stay in
the JSON editor, which says why.

```yaml
webhooks:
  protect:
    title: UniFi Protect
    allow_ips: [192.0.2.0/24]
    rate: 30
    rules:
      - name: person at the front door
        when:
          - 'alarm.triggers[*].key == "person"'
          - 'alarm.triggers[*].device in ["AABBCCDDEEFF"]'
        displays: [hall]          # a list, one id, or all (the default)
        for: 3m                   # afterwards the display goes back, unless something else commanded it meanwhile
        cooldown: 20s             # a busy camera does not re-trigger
        do:
          page: front-door
```

In a bootstrap file the hash is given as `secret_sha256` (`printf %s "$SECRET" | sha256sum`); a webhook declared there
is locked in the web interface, as other file objects are (its signing secret and test can still be used).

| Rule field | Meaning |
|---|---|
| `name` | Shown in the test result and the audit log. |
| `when` | A condition, or a list of them that must all hold. |
| `displays` | Display ids, or `all` (default). Unknown ids are skipped and reported in the test. |
| `for` | Duration (`90`, `30s`, `5m`, `2h`). Puts back what `page`, `dashboard` and `screen` changed; a camera is shown for that long; a message lasts that long. A pending return is kept in the runtime state: after a restart it still happens on time (at once when it fell due while ttywall was down), under the same "latest command wins" rule. |
| `cooldown` | Another match inside this time is counted as a delivery but does nothing. |
| `do` | One or more actions, below. |

**Returning after `for`.** The previous value is the one before the webhook's first command (a second trigger inside the
window only extends it). When the time is up the display goes back only if the webhook's command is still the latest one
on that property; a command in between (a button, MQTT, the web interface, a schedule boundary) wins, as in
docs/architecture.md 17.5.

### Actions

| `do` | Effect |
|---|---|
| `page: name` | Show that page (command `page`). |
| `dashboard: name` | Switch the display to that dashboard. |
| `screen: on` or `off` | Wake or blank the display. |
| `identify: true` | The full-screen id for five seconds. |
| `camera: name` | A camera full screen on a graphics display for `for` (default 2 minutes), as the `camera` command (docs/plugins/camera.md). |
| `message: {text, title, severity, flash, key}` | Post a message (docs/messages.md) for the rule's displays (all when the rule names none), lasting `for`. With a `key` (text, `{path}` placeholders allowed) a repeated firing replaces its message and a `clear` with the same key removes it. |
| `problem: {title, key, severity, detail}` or `problem: "title"` | Raise a problem item (info, `warn` by default, or `crit`) in the built-in source `webhooks`: it shows in the problem lists, counts in alerts and the MQTT summary like any source's problems, and ends after `for` (a day when there is no `for`) or by a `clear`. The key defaults to the rule name; the same key updates the item instead of adding one. User `rules` (ignore, cap, rename) do not apply to it. When a configured source has the id `webhooks`, the action is refused (the test result says so). |
| `counter: {board, action, number}` | An order counter ([boards](plugins/board.md#order-counters)): `board` is `source/board`, `action` is `call` (a number is ready, the default), `order` or `collect`. `number` is a number or a `{path}` into the body; only digits are taken. Without `number` the next order, the one waiting longest or the one ready longest. Runs once per delivery; `displays` and `for` do not apply. |
| `clear: key` (or a list of up to 10) | End the message and the problem that this webhook keyed with `key` (placeholders allowed). Nothing happens when there is none. Keys belong to the webhook: two webhooks never clear each other's. |

All commands go through the same controller as MQTT and the web interface; the origin is `webhook <id>` in the audit log
(`webhook_fire`: the rule name and the number of actions, never the body) and in the provenance shown on the Schedules page.

Text from the body reaches a display only through `{path}` placeholders of `message.text`, `message.title`,
`problem.title` and `problem.detail` (keys take placeholders too, but are not shown): the first
value at that path, one number, string or boolean, printable characters only, at most 80 characters (`?` when the path is
not there). Page, dashboard and camera names are never taken from the body.

### Conditions

`path operator value`; no code, no regular expressions. Spaces around `==`, `!=`, `<`, `<=`, `>`, `>=` are optional;
`in`, `not in`, `exists` and `not exists` need them.

| Form | True when |
|---|---|
| `status == "firing"`, `heartbeat.status == 0`, `ok == true`, `x == null` | a value at the path equals the JSON literal (type must match: `0` is not `false` or `"0"`) |
| `status != "resolved"` | no value at the path equals it (also when the path is missing) |
| `key in ["person", "vehicle"]` / `key not in [...]` | any value is (is not) in the list (strings, numbers, true/false/null; at most 50) |
| `alarm.name exists` / `not exists` | the path is (is not) in the body |
| `score > 0.8`, `<`, `>=`, `<=` | a number at the path compares so (numbers only) |

Paths: `a.b`, `a[0]`, `a["key with spaces"]`, and `[*]` for every element of a list: `alarm.triggers[*].key == "person"`
is true when **any** trigger is a person; `!=` and `not in` are the exact negations. Names are letters, digits, `_` and `-`;
at most 12 steps and 300 characters. A bad condition is refused when saved, with the place.

## Presets

The "Start from" list fills the rules (form and JSON); the paths and values below are synthetic.

| Preset | For |
|---|---|
| `protect` | UniFi Protect Alarm Manager > Webhook (POST): the `alarm.triggers[*]` `key` (person, vehicle, animal, package, ring) and `device`; maps a camera device id to a page. |
| `frigate` | Frigate events: `type`, `after.label`, `after.camera`. |
| `alertmanager` | Prometheus Alertmanager `webhook_configs` (`send_resolved: true`): messages for firing critical and warning alerts. |
| `grafana` | Grafana's webhook contact point. |
| `librenms` | LibreNMS alert transport (below): `state` (1 alert, 3/4 worse/better, 0 recovery), `severity`, `hostname`, `name`, `rule_id`. |
| `uptime-kuma` | Uptime Kuma's Webhook notification (JSON): a message when `heartbeat.status == 0` (down). |

The Alertmanager, Grafana and Uptime Kuma presets key their messages on the alert name (the monitor name) and carry a
second rule that clears it when the resolved payload arrives (`status == "resolved"`, `heartbeat.status == 1`). Messages
still end after one hour (`for`) when no resolved delivery comes. Existing webhooks keep their rules: add the clearing
rule and a `key` to the message by hand.

Keyed messages, problems and pending returns survive a restart; a page renamed in Layout is renamed in the webhook rules
that show it, and the page's "used by" list names the webhook.

## LibreNMS pushing alerts

The `librenms` source polls; a LibreNMS **alert transport** pushes instead, so an alert shows on the screen the moment
it fires, with no polling interval. Both can run together (the message ends with the recovery or after an hour; the
source's item is the lasting record). In LibreNMS: Alerts > Alert Transports > add a transport of type **API**
(Method `POST`, URL the webhook URL, no authentication headers needed), add it to the alert rules or a transport group,
and set the **body** to a JSON template (the transport replaces each `{{ $name }}` with the alert's value):

```
{"state": {{ $state }}, "severity": "{{ $severity }}", "hostname": "{{ $hostname }}",
 "name": "{{ $name }}", "title": "{{ $title }}", "rule_id": "{{ $rule_id }}",
 "timestamp": "{{ $timestamp }}"}
```

LibreNMS puts the values in as they are, without JSON escaping: a double quote or backslash in a host or rule name
breaks the body, and the webhook refuses it (400 `bad_json`); keep those characters out of rule names.

Create the webhook with the **LibreNMS** preset (see `examples/librenms-webhook.yaml` for a bootstrap file). It shows a
message for `state` 1 (alert), 3 and 4 (worse, better), keyed by host and rule; enable "Alert on recovery" in the rule,
so the transport also sends `state` 0 and the message is cleared (an acknowledged alert, `state` 2, changes nothing).
LibreNMS must be allowed to reach ttywall: put its address in `allow_ips`. The transport never writes anything back to
LibreNMS, and ttywall cannot acknowledge there. Not yet tried against a real LibreNMS: if a value arrives empty, check
the variable names against your LibreNMS version's alert template docs and the webhook's history.

## Test and history

Settings > Webhooks > Test runs a body through the rules. Without "run the actions" it only shows which rules match; with it the
actions happen as for a real delivery. The last 20 deliveries of each webhook are kept in memory as metadata only (time,
address, result, rule names, number of actions) and shown there. Metric `ttywall_webhook_deliveries_total{hook,result}`
(`ok`, `no_match`, `cooldown`, `bad_secret`, `forbidden_ip`, `bad_signature`, `rate_limited`, `too_large`, `bad_body`;
refused calls that do not name a valid webhook count under `hook="-"`).

## Not built yet

A Tailscale LocalAPI sidecar and a UniFi WebSocket event feed (issue #85) are not built.

Dashboards of a rule followed when they are renamed
(dashboards cannot be renamed yet).
