# Security policy

## Reporting a vulnerability

Please report security problems **privately**, not in a public issue: use GitHub's
[private vulnerability reporting](https://github.com/mzac/ttywall/security/advisories/new) (Security tab > Report a
vulnerability). Include the version (`/api/v1/system/info` or the About page), how ttywall is deployed (Home Assistant
app, Docker, Kubernetes) and the steps to reproduce. Leave real secrets, host names and addresses out of the report.

You should get an answer within a week. A fix is released as a new version with a note in [CHANGELOG.md](CHANGELOG.md),
and the advisory is published once the fix is out. Credit is given unless you prefer not to be named.

## Supported versions

Only the latest release gets security fixes. Upgrade the server image and the display client
(`ttywall-client-install.sh --upgrade`) to the newest version.

## What ttywall is built to protect

- **Secrets** (passwords, tokens, keys of the sources) are stored encrypted (AES-256-GCM) with a master key kept
  outside the database when you set `TTYWALL_SECRET_KEY`. They are write-only in the web interface and the API and
  never appear in logs, state, metrics, exports or unencrypted backups.
- **Sign-in**: local users with scrypt hashes, server-side sessions, CSRF and cross-site checks, roles (admin, viewer)
  and API tokens with a scope (read, control, admin). The first-run `admin`/`admin` must be changed before pairing or
  the API is enabled. In the Home Assistant app the ingress identity is used.
- **Displays** connect over TLS pinned at pairing (SHA-256 of the server certificate), each with its own API key, stored
  hashed. The server cannot run commands on a display or update its software.
- **Sources** are read-only: ttywall never acknowledges, changes or controls anything in the systems it watches.
  Its only writes are its own MQTT topics and its own acknowledge and mute state.
- **Untrusted text** from sources reaches the screen only as printable characters.

How to run ttywall safely (master key, first start, displays, metrics, backups): [docs/security.md](docs/security.md).
The design and the authorisation model are in [docs/architecture.md](docs/architecture.md) and
[docs/INTERFACES.md](docs/INTERFACES.md) (section 12).

## Out of scope

- A hostile administrator of the host or cluster, or anyone who already has an admin account, the master key or the
  data volume.
- A compromised source lying about its own state.
- Denial of service from the local network.
- The web interface exposed to the internet without a reverse proxy with TLS: put one in front of it
  ([docs/docker.md](docs/docker.md)).
- Weaknesses in the systems ttywall reads from.
