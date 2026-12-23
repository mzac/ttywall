# Security for operators

What to set up, and what to leave alone, when you run ttywall. To report a vulnerability, or to see what is not defended
against, read [SECURITY.md](../SECURITY.md). The full table this page is taken from is section 8 of
[architecture.md](architecture.md).

## Short checklist

1. Keep the master key outside the data volume (`TTYWALL_SECRET_KEY` or `TTYWALL_SECRET_KEY_FILE`).
2. Preset the first administrator password (`TTYWALL_ADMIN_PASSWORD[_FILE]`) and open the port only after the first login.
3. Put a reverse proxy with TLS in front of the web interface if it leaves your own network.
4. Use read-only accounts for every source.
5. Back up with a passphrase and keep the backup apart from the key.

## The master key

Source credentials are stored in the settings database (`ttywall.db`) encrypted with AES-256-GCM. The key comes from, in
this order: `TTYWALL_SECRET_KEY`, the file named by `TTYWALL_SECRET_KEY_FILE`, or else `secret.key` in the data directory,
which ttywall generates (mode 0600) on first start.

- The generated file sits next to the database: anyone who gets a copy of the data volume or a volume snapshot gets
  both. Where you can, supply the key from outside: a Docker or Kubernetes secret, or an environment variable. The Helm
  chart requires it, from `secretKey.existingSecret`.
- Lose the key and the stored credentials cannot be read: the sources say "needs re-entry" and you type them again.
  Nothing else is lost.
- `ttywall secrets rekey` re-encrypts everything under a new key (see [docker.md](docker.md)).
- Secrets are write-only in the web interface and API, and are not in logs, metrics, exports or unencrypted backups.
- Secrets can also be given as `*_file` / `*_env` references in the bootstrap file; web users cannot add those.

## Running commands (`exec`)

The `exec` source runs a command on the server as the ttywall user, so it never runs, and the web interface refuses to
add or change one, unless the server's environment has `TTYWALL_ALLOW_EXEC=1` (or `=file`: only sources declared in the bootstrap file run; the web interface cannot set it). The command is an argument list without a shell, gets an almost
empty environment, no stdin and a timeout, and its output is validated like any source's text. Keep such sources in the
bootstrap file and set `TTYWALL_CONFIG_READONLY=1` when you do not want every administrator to be able to add one:
[docs/plugins/exec.md](plugins/exec.md).

## First start and the default administrator

A new instance accepts `admin` / `admin` and forces a new password at the first sign-in. Until it is changed, pairing and
the API are off and the log warns on every start. Set `TTYWALL_ADMIN_PASSWORD` (or `_FILE`) to skip the default; the Helm
chart requires it. While the password is still unchanged, the default login is accepted only when the page is opened by IP
address or as `localhost` (protection against DNS rebinding); `TTYWALL_ALLOWED_HOSTS` (a list of host names) adds names
that may be used as well. Do not publish the port before the first login.

Sign-in uses scrypt password hashes, server-side sessions, CSRF and cross-site checks, login throttling, and two roles:
admin and viewer. API tokens have a scope (`read`, `control`, `admin`); see [INTERFACES.md](INTERFACES.md) section 12.
Every change and sign-in is in the audit log.

## Displays, pairing and TLS

- A display pairs through a window an administrator opens (10 minutes) and approves with a code shown on its screen.
  Each display gets its own API key, stored hashed on the server. Revoke or rotate it in **Displays**.
- Displays connect over TLS. The server makes a self-signed certificate; the client pins its SHA-256 at pairing and
  refuses a different certificate. The pin is under Settings > Display connection and in the installer command. Behind a proxy with a
  public certificate, no pin is needed.
- Plain `ws://` / `http://` is refused unless you switch on `general.allow_plaintext_displays` (Settings > Display connection). Leave
  it off: the API key would cross the network in clear. A switched-on option is shown as a warning.
- The server cannot run commands on a display. The display accepts a closed set of server commands. It can offer a new
  client, which a device acts on only if it was installed with `--allow-updates`: its root helper then installs the file
  only when it matches the GitHub release. With `--update-trust-server` (off by default) a taken-over server can run code
  as root on that device (`docs/display-device.md`, "Updating from the web interface").
- Anyone with the device can read the key it stores: revoke it if the device is lost.
- A keyboard on a display has no login. The per-display mode decides what a person at the device may do: `off`,
  `navigate` (default: change pages, open details, blank the screen) or `operate` (also acknowledge, mute and run
  timers). Use `operate` only where the device is in a place you trust.

## The web interface and the proxy

Everything except the probes is behind login. Terminate TLS at a reverse proxy (or the ingress) and pass the WebSocket
for the display stream ([docker.md](docker.md), [kubernetes.md](kubernetes.md)). Source text shown on screen and in the
browser is treated as untrusted (printable characters only; templates escape; a strict Content-Security-Policy).

An administrator can point a source at any URL the server can reach. That is by design: give the administrator role to
people you trust with that.

## The MCP endpoint (AI assistants)

`/mcp` is off by default (`general.mcp`). It accepts API tokens only, and the token's scope decides what an assistant
can do; no tool reaches users, tokens, backups or restore, and secrets are never returned or accepted. An assistant
reads text that your sources and users wrote, which may try to steer it: give it a `read` token unless it needs more.
The full list of what each scope can do: [mcp.md](mcp.md).

## Metrics and probes

`/livez`, `/readyz` and `/metrics` need no sign-in. `/metrics` lists source ids, display ids and counts, no secrets, and
by default it is open to anyone who can reach the port. To close it, set a token under Settings > API tokens > Metrics ("Token for
/metrics", 16 or more characters without spaces; stored encrypted, never shown again): `/metrics` then answers 401
unless the scraper sends `Authorization: Bearer <token>`. Failed attempts count in
`ttywall_auth_failures_total{kind="metrics_token"}`; there is no throttle, so use a long random token (for example
`openssl rand -hex 24`). The token can also come from `TTYWALL_METRICS_TOKEN` / `TTYWALL_METRICS_TOKEN_FILE` (or `general.metrics_token_file` in the bootstrap file), which win over the stored one; Settings > API tokens then names the variable or option the token comes from (never the value). The probes stay open either way. Removing the token opens `/metrics` again.

## The SSH viewer

An optional pty viewer, off unless `server.ssh.listen` is set. It takes public keys only (Settings > Users, viewer keys),
gives an interactive pty only (no command execution, forwarding, subsystems or file transfer) and shows the dashboard. Each viewer key has a keyboard mode, the same
modes as a display keyboard: `off` (view only, the default for every new key and for keys that existed before), `navigate`
(the keys of a navigating display keyboard: pages, arrows, details, help, go-to list) and `operate` (also `a` acknowledge, `A` acknowledge all, `m` mute). The viewer is served by the same key table and key session as a display keyboard (docs/display-device.md "Keyboard"). Set it in Settings > SSH viewer keys,
`PATCH /api/v1/viewer-keys/{id}` or `ttywall config viewer-key set-keyboard NAME MODE`; it applies to an open session at the next key. Give `operate` only to keys of people who may acknowledge. `q` and Ctrl-C always quit, `Esc` closes an overlay. Displays do not use it. Leave it off unless you want it; if you enable it, it is one more open port.

## Home Assistant app mode

In app mode ttywall trusts the user name headers sent by Home Assistant's ingress, but only from the Supervisor's address
(`172.30.32.2`), judged by the TCP peer. A forged header on the direct port (8443) is ignored and signs nobody in. Roles
come from the `ha_admins` option: users named there are administrators, others viewers; with the list empty everyone who
reaches the panel is an administrator (the panel is admin-only in Home Assistant). There is no first-run `admin` /
`admin` in app mode: the direct port takes local accounts only. The Supervisor token is held in memory, never stored.
The display port is on your network: pairing and the pin protect it as in any deployment. Details: [home-assistant.md](home-assistant.md).

## Backups

A backup holds the whole configuration, password hashes and display key hashes. Credentials inside stay encrypted.
Settings > Backup (and `ttywall backup create`):

- Without a passphrase the master key is not included: restoring needs the key you keep elsewhere.
- With a passphrase (`--passphrase-env` / `--passphrase-file`, or the field in the web interface) the master key, the TLS
  key pair and the SSH host key are included, encrypted with a key derived by scrypt from the passphrase (AES-256-GCM).
  A restore on a fresh instance then needs only the passphrase, and displays reconnect without pairing.
- Downloading and restoring need the password again. A user signed in with OpenID Connect has none: the page sends them
  through the provider again (`prompt=login`, `max_age=0`) and accepts the action only when the new ID token shows a
  fresh `auth_time`; the confirmation is for that one action, used once, tied to the session and good for 5 minutes (a check of
  a restore file keeps it). A user signed in by the trusted proxy header cannot confirm: a local administrator with a password
  does the backup or restore. Home Assistant ingress users are not asked (Home Assistant signs them in on every request). Keep passphrase and backup in different places: together they are the key to
  everything.

## Sources and Kubernetes

Every source plugin is read-only toward its source, but give it a read-only account anyway. The Helm chart's ClusterRole
only has get/list/watch on named resources, never Secrets, and CI fails if that changes. Plugins run in the server
process with every credential: they come only from the image or from directories you name in the process settings, not
from the web interface.

## Sign-in from a reverse proxy (trusted header)

For set-ups where an authenticating proxy (oauth2-proxy, Authelia, Authentik, ...) already sits in front of ttywall.
Off by default. Turn it on in Settings > Sign-in > "Sign-in from a reverse proxy" (`general.proxy_signin`) by naming the
header that carries the user name, the header that carries the groups, and which groups mean administrator or viewer.

- The headers are believed only when the connection comes from an address in `TTYWALL_TRUSTED_PROXIES` (a server
  setting; the web interface cannot widen it). From any other address they are ignored.
- The server must be reachable only through that proxy, and the proxy must remove these headers from incoming requests
  before it sets its own. Otherwise anyone who can reach the server directly through a trusted address could choose their own role.
- A user whose groups match neither list is not signed in. Roles follow the groups at every request; the last active
  administrator is never demoted. Users are created on first sight, without a password; a local user of the same name
  is not taken over. Local sign-in keeps working as break-glass. Refusals and new users appear in the audit log.

## Sign-in with OpenID Connect

Off by default. Turn it on in Settings > Sign-in > "Sign-in with OpenID Connect" (`general.oidc`). Register ttywall at
your provider (Keycloak, Authentik, Authelia, Entra ID, Google, ...) as a confidential client for the authorisation code
flow with PKCE and the redirect address `https://<your ttywall>/api/v1/auth/oidc/callback` (shown on the form; set
`redirect_url` if ttywall sits behind a proxy that changes the address). Then enter the issuer URL (the page at
`<issuer>/.well-known/openid-configuration` must exist), client ID, the client secret (write-only, stored encrypted:
it is never shown, exported or backed up unencrypted), the claim that holds the groups (default `groups`; a dotted path
such as `realm_access.roles` works) and which groups mean administrator or viewer.

- The ID token is checked completely: signature against the provider's published keys (RS/PS/ES algorithms only, never
  `none` or HMAC), issuer, audience (and `azp` when there are several), expiry, not-before, and the nonce of this sign-in.
  `state` is single use, expires after 10 minutes and is tied to the browser that started the sign-in, so a callback
  link handed to someone else does nothing.
- Users are linked by issuer plus subject, never by e-mail or name. A user whose groups match neither list is not signed
  in. The role follows the groups at each sign-in; the last active administrator is never demoted. Users are created on
  first sign-in without a password (switch that off with "create a user on first sign-in"); a local user of the same name
  is not taken over. Disabling the user in Settings > Users blocks it here too.
- The provider is only read (discovery, keys, token endpoint). Plain `http` is accepted only for a loopback issuer
  (testing); anything else must be `https`.
- Local sign-in stays available as break-glass, also while the provider is down. Failures and new users are in the audit
  log (`oidc_login_failed`, `oidc_login_refused`, `user_created`); the counter `ttywall_auth_failures_total{kind="oidc"}` counts them.
- Not built: logout at the provider (signing out ends the ttywall session only), group lookups through the userinfo
  endpoint (the groups must be in the ID token), refresh tokens.
