# ttywall as a Home Assistant app

Home Assistant calls add-ons "apps". The app is an entry in the app repository [mzac/ha-apps](https://github.com/mzac/ha-apps)
(`deploy/homeassistant/ttywall/` here holds the same files). It builds nothing: it names the image
`ghcr.io/mzac/ttywall`, and its `version` is the image tag.

## Install

1. Add the repository to Home Assistant (Settings > Apps > App store > menu > Repositories): `https://github.com/mzac/ha-apps`.
2. Install **ttywall**, start it, open **ttywall** in the sidebar. You are signed in with your Home Assistant account.
3. Displays connect to port **8443** of the Home Assistant host (published by default). The address and the
   certificate pin are under Settings > Display connection (and under Displays > Add display).

## What differs from Docker

| | App mode |
|---|---|
| Detected by | `SUPERVISOR_TOKEN` in the environment and `/data/options.json` (`TTYWALL_HA_MODE=true|false` overrides; for tests) |
| Starts as | root, which fixes the ownership of `/data`, reads the options, then drops to uid/gid 10001 before opening a socket or file |
| Sign-in | Through the panel there is no login page. `X-Remote-User-Id`, `-Name` are believed **only** when the TCP peer is the Supervisor's ingress proxy `172.30.32.2`; on the direct port 8443 they are ignored (a forged header signs nobody in). A user is created on the first visit, linked by the Home Assistant user id (a same-named local account is never taken over; the new one gets `@ha`). The role is re-evaluated at each visit: administrator when the user name is in the `ha_admins` option, or when that list is empty (the panel is `panel_admin`, so only Home Assistant administrators reach it); else viewer. The last active administrator is never demoted |
| Direct port | Local ttywall accounts only. There is **no first-run `admin`/`admin`** in app mode, so the first person to find the port cannot claim it; an administrator adds users under **Users** in the panel |
| Ingress | All URLs are relative, so the panel works under `/api/hassio_ingress/<token>/`. Responses to ingress requests carry no `frame-ancestors`/`X-Frame-Options` (Home Assistant frames the panel); the direct port keeps both. The CSRF token still applies; the `Origin` comparison is skipped for ingress requests |
| MQTT | Asked from the Supervisor at start (`GET /services/mqtt` with the Supervisor token) when the broker app registers itself and you have not entered a broker under Settings > MQTT. The password is kept in memory only: not stored, not logged, not exported. Brokers that do not register with the Supervisor are entered by hand |
| `homeassistant` source | A long-lived token of a dedicated user, stored encrypted, is the default (least privilege). Option `homeassistant_via_supervisor` (off) lets a source tick **Use the Supervisor's proxy** and connect through `ws://supervisor/core/websocket` with no token of its own; that access is broad, the plugin stays read-only |
| Data | `/data` only (included in Home Assistant backups; the app is `backup: cold`, stopped while the copy is taken). The master key is generated in `/data/secret.key`, so a Home Assistant backup restores the stored secrets too |
| Local files | `addon_config` is mapped read-only at `/config`: an optional bootstrap file `/config/ttywall.yaml`, local plugins in `/config/plugins` and font files for the [word wall](plugins/wordwall.md#a-font-file-for-chinese-japanese-and-korean) in `/config/fonts` |

## Sources that listen for broadcasts

The `weatherflow` source listens for the weather hub's UDP broadcast, which never reaches an app: apps run in the
Supervisor's own network, and the manifest does not ask for `host_network` (that would change the app for everyone and
cannot be switched by the user). The app offers the optional port **50222/udp** (off by default; Settings > Apps >
ttywall > Configuration > Network) for a relay: forward the broadcasts from a host on the weather station's network to
that port, for example `ttywall relay udp --listen 0.0.0.0:50222 --to <home assistant host>:50222` (the ttywall image runs it on any
Docker host on that network, docs/docker.md) or `socat -u UDP4-RECV:50222,reuseaddr UDP4-SENDTO:<home assistant host>:50222`. Without it the
source reports "no packets received". See `docs/plugins/weatherflow.md`.

A Raspberry Shake for the [`seismo`](plugins/seismo.md) source sends its datacast straight to the app: publish the
optional port **8888/udp** the same way (no relay is needed).

## Physical buttons

A display usually has no keyboard. Every display gets these MQTT entities (Home Assistant discovery), so any button
Home Assistant knows can drive it: `button` **Next page**, **Previous page**, **Next dashboard**, **Previous dashboard**
(the two dashboard buttons exist when at least one dashboard is defined; they wrap around, and start from the first or
last dashboard when the display has none yet), `select` Page, Dashboard and Screen rotation (devices that support it,
[display-device.md](display-device.md#mounting-the-screen-rotated)), `button` Identify, and the global
**Acknowledge all**. Presses go through the same controller as the web interface, with origin `mqtt`.

Example for one Zigbee button (the full file is `examples/ha-automations.yaml`): single press = next page, double
press = next dashboard, long press = acknowledge all.

```yaml
- alias: Desk button, single press shows the next page
  triggers:
    - trigger: state
      entity_id: event.desk_button_action     # your button's event entity
  conditions:
    - condition: template
      value_template: "{{ trigger.to_state.attributes.event_type == 'single' }}"
  actions:
    - action: button.press
      target: {entity_id: button.ttywall_desk_1_next_page}
# double -> button.ttywall_desk_1_next_dashboard, long -> button.ttywall_acknowledge_all
```

Entity ids follow the display id (`desk-1` becomes `desk_1`). Where a plain step is enough you can also use
`select.select_next` / `select.select_option` on the Page and Dashboard selects. The event type names depend on the
button's integration: check them in Developer tools > States.

## Options

| Option | Default | |
|---|---|---|
| `log_level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `log_format` | `text` | `json` for one JSON object per log line |
| `ha_admins` | `[]` | Home Assistant user names that are ttywall administrators |
| `homeassistant_via_supervisor` | `false` | Allow the Supervisor proxy for a Home Assistant source |

## Releases

A tag `vX.Y.Z` in this repository publishes the image for `linux/amd64` and `linux/arm64` (Home Assistant:
`aarch64`). The app repository's "follow upstream release" workflow opens a pull request that bumps `version` in
`config.yaml` and adds a CHANGELOG entry. `deploy/homeassistant/README.md` lists what to copy.

## Trying app mode without Home Assistant

Run the image with `SUPERVISOR_TOKEN`, an options file at `/data/options.json`, and a stand-in for the Supervisor
(`TTYWALL_HA_SUPERVISOR_URL=http://host:port` serving `GET /services/mqtt`). `TTYWALL_HA_INGRESS_PEERS` replaces
the ingress peer address (default `172.30.32.2`), for tests. The tests in `tests/web/test_m9_ha.py` do the same
in process.
