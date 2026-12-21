# Nginx Proxy Manager plugin (`npm`)

Shows the proxy hosts of an Nginx Proxy Manager (NPM) instance (enabled, online, with or without SSL) and its
certificates with their expiry. It polls every 2 minutes. Read-only towards NPM: `GET /api/nginx/proxy-hosts` and
`GET /api/nginx/certificates`. The only other request is the sign-in, `POST /api/tokens`, which exchanges the
user's credentials for a one-hour bearer token (kept in memory, renewed when NPM rejects it); it changes nothing in
NPM. The plugin never creates, edits, enables, disables or deletes a host or certificate.

## The account to create

Create a **dedicated, non-admin user** for ttywall (Users in the NPM interface): leave the Administrator role off and,
under Permissions, set **Item Visibility** to *All Items*, **Proxy Hosts** and **Certificates** to *View Only*, and
everything else to *Hidden*. With *Created Items Only* the user sees only what it created itself (normally nothing), so
the widgets stay empty; a section set to *Hidden* makes the source `auth failed` with HTTP 403.

NPM's view permission is coarse: a *View Only* user can still see the host details NPM shows in its interface (targets,
advanced nginx configuration, access lists it is allowed to see). If you sign in as an administrator instead, treat that
password as **admin-equivalent**: an NPM administrator can change every host, certificate and user. Enter the user's
email as the `email` option and the password as the `password` secret. Use `ca_file` or `fingerprint` for an internal
certificate authority; avoid `verify: false`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Nginx Proxy Manager URL.** Base URL of the admin interface, e.g. https://npm.example.com (the plugin adds /api) |
| `email` * | string |  | **User (email).** The NPM user that ttywall signs in as |
| `cert_warn_days` | integer | `14` | **Certificate warning.** Warn when a certificate expires in fewer days (days) |
| `cert_crit_days` | integer | `3` | **Certificate critical.** Critical when a certificate expires in fewer days (or has expired) (days) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.host_offline` | `ok` / `info` / `warn` / `crit` | `"warn"` | **host offline.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the Nginx Proxy Manager user (use a dedicated non-admin user with View Only permissions) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| An enabled proxy host that NPM reports offline (`meta.nginx_online` false; the nginx error is shown) | warn (`severity.host_offline`) |
| A certificate expires in fewer than `cert_warn_days` days (default 14) | warn |
| A certificate expires in fewer than `cert_crit_days` days (default 3), or has expired | crit |
| Disabled hosts | never a problem (shown as `DISABLED`) |
| NPM not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong user or password, or the user may not view hosts or certificates (HTTP 403) | `auth failed`, not retried quickly |

Certificates are all certificates NPM holds, including ones no host uses.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: hosts and how many are online, offline, certificates, expiring. Renders from 40x8 |
| `hosts` | Table of the proxy hosts, offline first: state, domain names, SSL, target. Options `max`, `only_problems` |
| `certs` | Table of the certificates, soonest expiry first: name, expiry date, days left. Options `max`, `only_problems` |
| `problems` | The problems of this source |

## Request rate

Two `GET` requests per poll (default every 120 seconds), plus one sign-in about once an hour.
