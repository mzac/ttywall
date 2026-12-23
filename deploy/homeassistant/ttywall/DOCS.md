# ttywall

ttywall shows the state of your home lab on a text console: a Raspberry Pi or any Linux box with a
monitor writes what the server sends to its terminal. This app is the server.

## Setup

1. Install the app and start it.
2. Open **ttywall** in the sidebar. You are signed in with your Home Assistant account; every Home
   Assistant administrator is a ttywall administrator unless you list names in the **ttywall admins**
   option.
3. Add a source (**Sources**), for example Home Assistant itself, and choose what each display shows.
4. On a display device run the install command shown on the **Displays** page, then pair it there.

Displays connect to **port 8443** of your Home Assistant host (the app publishes it by default). The
address and the certificate pin to check are under **Settings > Display connection**.

## MQTT

If a broker is registered with the Supervisor (the Mosquitto broker app, for example) ttywall uses it
automatically and its entities appear in Home Assistant with nothing to type. The credentials are
asked for at every start and never stored. With another broker, enter it under **Settings > MQTT**.

## A Home Assistant source

Create a long-lived access token for a dedicated user (profile page > Security) and add a **Home
Assistant** source with the URL of your instance and that token. The token is stored encrypted and
never shown again.

If you prefer not to create a token, switch on the app option **Let a Home Assistant source use the
Supervisor**, add the source and tick **Use the Supervisor's proxy** (the URL field is then not used;
enter `http://supervisor/core`). That access is broad; ttywall
only reads. A dedicated user's token is the least-privilege choice.

## Options

| Option | Default | Meaning |
|---|---|---|
| `log_level` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `log_format` | `text` | `json` for one JSON object per log line |
| `ha_admins` | none | Home Assistant user names that are ttywall administrators; others are viewers. Empty: every Home Assistant administrator |
| `homeassistant_via_supervisor` | off | Allows a Home Assistant source to use the Supervisor's proxy instead of a token |

Changes apply after the app is restarted.

## The direct port

The web interface is also reachable on port 8443 for people without a Home Assistant account. They
sign in with ttywall accounts, which an administrator adds under **Users** in the panel. There is no
default account in the app: the first person to find the port cannot claim it.

## Backups

Everything (settings, users, paired displays, the encryption key for stored secrets) is in the app's
data folder and so in Home Assistant backups. The app stops briefly while a backup is taken so the
database is copied consistently. A restore brings the displays back without pairing them again.

## Help

Bugs and ideas: <https://github.com/mzac/ttywall/issues>
