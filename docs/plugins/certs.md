# Certificate expiry plugin (`certs`)

Watches when TLS certificates expire, so a lapsed certificate is a warning on the wall before it is an outage. It
reads the certificate a service presents (a TLS handshake to each `host:port` you list, optionally after SMTP or IMAP
STARTTLS), reports chain and name problems, and also tracks expiries you list by hand (a client certificate, an API
token). Read-only, no account, no credentials.

## The account to create

None. Probes are ordinary TLS connections to the ports you name; nothing secret is configured or sent.

## How it asks

For each service in `probes`:

1. A TLS handshake that verifies nothing, only to receive the certificate. The certificate is parsed (its validity
   dates and the issuer and subject common names) and is **not trusted for anything**. The SNI name is the host you
   wrote (not sent for a bare address). The connection is closed straight after the handshake; no application data is
   sent.
2. With `check_chain` on (default), a second handshake that verifies the chain and the host name against the system
   trust store, or against the instance's `ca_file` for a private CA (the common option `verify: false` does not
   apply here). A failure is shown as the verifier's reason (self-signed certificate, unable to get local issuer
   certificate, hostname mismatch). An expired certificate is judged by its expiry, not as a chain problem.

Services are written as `host`, `host:port` or `scheme://host[:port]`; the default port is 443.

| Scheme | Port | How |
|---|---|---|
| none, `tls`, `https` | 443 | TLS from the first byte |
| `smtps`, `imaps` | 465, 993 | TLS from the first byte |
| `smtp`, `submission` | 25, 587 | SMTP greeting, `EHLO`, `STARTTLS` |
| `imap` | 143 | IMAP greeting, `STARTTLS` |

Only the leaf certificate is examined; an intermediate that expires is not seen.

`known` is a list of `name` + `expires` (`YYYY-MM-DD`, meaning the end of that day in UTC, or an ISO date-time), for
what cannot be probed. They are judged by the same thresholds.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `probes` | list of text |  | **TLS services.** Services whose certificate to read: host, host:port or a scheme://host[:port] (https 443, smtps 465, imaps 993, submission 587 and smtp 25 and imap 143 with STARTTLS). Default port 443 |
| `known` | list of rows |  | **Known expiries.** Things with an expiry that cannot be probed: a client certificate, an API token |
| `warn_days` | integer | `14` | **Warn within.** Expiry within this many days is a warning (days) |
| `crit_days` | integer | `3` | **Critical within.** Expiry within this many days (or already expired) is critical (days) |
| `check_chain` | boolean | `true` | **Warn on chain problems.** Verify the chain and the name against the system trust store (or the CA file) with a second handshake: self-signed, unknown issuer, wrong name |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Expires within `crit_days` (default 3), or already expired | crit |
| Expires within `warn_days` (default 14) | warn |
| Chain or name does not verify (option `check_chain`) | warn (the worse of this and the expiry) |
| One service cannot be read (refused, timeout, no TLS, STARTTLS not offered) | unknown, for that service |
| Every probe fails and there are no known expiries; an unreadable date in `known` | the source is `failed`; the last data stays on screen with its age |

## Not built yet

cert-manager `Certificates` through the `kubernetes` source (Ready condition and `notAfter`) is left open: it needs
the custom-resource read in the `kubernetes` plugin and its read-only role extended.

## Widgets

| Widget | Shows |
|---|---|
| `list` | Table: name, expiry date, days left, chain problem; soonest first. Box options `max` and `only_problems`. Renders from 40x8 |
| `problems` | The problems of this source |

## Request rate

One or two connections per service per poll (default hourly), at most five at a time.
