# Certificate expiry plugin (`certs`)

Watches when TLS certificates expire, so a lapsed certificate is a warning on the wall before it is an outage. It
reads the certificate a service presents (a TLS handshake to each `host:port` you list, optionally after SMTP or IMAP
STARTTLS), reports chain and name problems, and also tracks expiries you list by hand (a client certificate, an API
token). Read-only, no account, no credentials.

## The account to create

None for probes and known expiries: probes are ordinary TLS connections to the ports you name; nothing secret is
configured or sent.

For cert-manager (`certmanager: true`) the plugin needs read access to `certificates.cert-manager.io`. In a cluster it
uses the ServiceAccount token; the Helm chart or kustomize role must allow it (see below). Outside a cluster, paste a
kubeconfig, name a kubeconfig file or give `api_server` and the `token` secret (the same connection as the
`longhorn` and `kubernetes` plugins).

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
| `certmanager` | boolean | `false` | **Read cert-manager Certificates.** Also list the cert-manager Certificate resources from the Kubernetes API (Ready condition, notAfter, renewalTime). Needs read access to certificates.cert-manager.io (see docs/kubernetes.md) |
| `namespace` | string | `""` | **Namespace.** Only this namespace; empty: all namespaces |
| `ignore_certificates` | list of text |  | **Ignore Certificates.** Patterns (* and ?) of namespace/name: not published |
| `kubeconfig` | string |  | **Kubeconfig file.** Path of a kubeconfig file on the server; or paste one above |
| `context` | string |  | **Kubeconfig context.** Of the pasted kubeconfig or the file; empty: its current-context |
| `api_server` | string (uri) |  | **API server URL.** https://host:6443; needs the token secret. Empty: in-cluster |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token (only with api_server; in a cluster the ServiceAccount token is used) | `token_file: /path` or `token_env: VARIABLE` |
| `kubeconfig_data` | Pasted kubeconfig (YAML; replaces the in-cluster default) | `kubeconfig_data_file: /path` or `kubeconfig_data_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Expires within `crit_days` (default 3), or already expired | crit |
| Expires within `warn_days` (default 14) | warn |
| Chain or name does not verify (option `check_chain`) | warn (the worse of this and the expiry) |
| One service cannot be read (refused, timeout, no TLS, STARTTLS not offered) | unknown, for that service |
| Every probe fails and there are no known expiries; an unreadable date in `known` | the source is `failed`; the last data stays on screen with its age |

## cert-manager Certificates

With `certmanager: true` the plugin lists the `Certificate` resources (`cert-manager.io/v1`, all namespaces or the one
in `namespace`; `ignore_certificates` takes `namespace/name` patterns) with `GET` list requests only. It reads the
resource's status, never the Secret that holds the key pair, and writes nothing. Each Certificate is one item
`certmanager/<namespace>/<name>`, judged by the same `warn_days` / `crit_days` as the probes from `status.notAfter`,
and shown in the same `list` widget (kind `cert-manager`; the last column shows the problem):

| Condition | Severity |
|---|---|
| `notAfter` within `crit_days` or passed / within `warn_days` | crit / warn |
| `Ready` is not `True` (reason shown) | warn (the worse of this and the expiry) |
| Past `status.renewalTime` by more than an hour and still not renewed ("renewal overdue") | warn |
| Not issued yet (no `notAfter`) and not ready | warn |
| The API cannot be read (no permission, cert-manager not installed, no connection) | unknown item `certmanager` when probes or known expiries are also set; otherwise the source is `failed` |

In a cluster the API server is verified with the ServiceAccount's `ca.crt`; with `api_server` the runtime option
`ca_file` (also the CA of the probe chain check) verifies it, with a kubeconfig its own CA does.

Cluster permission (read-only, no Secrets): Helm `rbac.extraResources: [{apiGroups: [cert-manager.io], resources:
[certificates]}]`, kustomize `rbac-certmanager.yaml`; see [docs/kubernetes.md](../kubernetes.md).

## Widgets

| Widget | Shows |
|---|---|
| `list` | Table: name, expiry date, days left, chain problem; soonest first. Box options `max` and `only_problems`. Renders from 40x8 |
| `problems` | The problems of this source |

## Request rate

One or two connections per service per poll (default hourly), at most five at a time. cert-manager: one list request (paged by 500) per poll.
