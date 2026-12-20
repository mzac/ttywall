# Updates plugin (`updates`)

Shows what has a newer version: container images that [What's Up Docker](https://getwud.github.io/wud/) (WUD) found
newer, or the latest GitHub or GitLab release of projects you run. One row per available update with the version you have, the
new version and how long ago it was published. A pending update is `info`; it becomes a warning when it is old, a
new major version (option) or the release notes mention a security fix.

Read-only: only `GET <url>/api/containers` (WUD) and `GET /repos/<owner>/<repo>/releases/latest` (GitHub) and
`GET /api/v4/projects/<id or path>/releases/permalink/latest` plus the release it redirects to (GitLab). It never
pulls an image, never triggers or acknowledges anything in WUD and never changes a repository.

## The account to create

- **wud**: none when WUD has no login (the default). If you turned on basic auth in WUD, create a user there and
  give its name in `username` and its password as the write-only `password` secret.
- **github**: none for public repositories. Unauthenticated, GitHub allows 60 requests an hour per address;
  ttywall sends one request per repository per poll and uses the ETag, so a 304 answer does not count towards
  the limit, but with many repositories set a `token` (a fine-grained token with no permissions is enough, public
  data only). The token is write-only and never shown.

- **gitlab**: none for public projects on gitlab.com or a self-hosted GitLab (`gitlab_url`). For private projects
  create a token with the `read_api` scope (a project or group access token with the Reporter role is enough);
  it is sent as the `PRIVATE-TOKEN` header, shares the write-only `token` secret and is never shown.

## Request rate

Default interval one hour. WUD: one request per poll to your own WUD. GitHub: one request per listed repository per poll
(ETag, so unchanged answers are 304 and cheap), one after the other, with a `User-Agent` of `ttywall`. GitLab: two
requests per listed project per poll (`permalink/latest` answers with a redirect to the release), no ETag. The redirect
is followed only to the same scheme, host and port, so the token never goes to another server.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `backend` | `wud` / `github` / `gitlab` | `"wud"` | **Backend.** wud: What's Up Docker (needs the URL). github: releases of the repositories listed. gitlab: releases of the projects listed |
| `url` | string (uri) |  | **What's Up Docker URL.** Backend wud: e.g. http://wud.example.net:3000 |
| `username` | string |  | **Username.** Backend wud: only when its basic auth is on (the password is a secret) *Advanced.* |
| `repositories` | list of text |  | **Repositories.** Backend github, one per line: 'owner/repo:1.2.3' (your running version) or 'owner/repo' (shows the latest release only) |
| `projects` | list of text |  | **GitLab projects.** Backend gitlab, one per line: 'group/project:1.2.3' (your running version), 'group/project' or a numeric project id (shows the latest release only) |
| `gitlab_url` | string (uri) | `"https://gitlab.com"` | **GitLab URL.** Backend gitlab: change it for a self-hosted GitLab *Advanced.* |
| `warn_days` | integer | `30` | **Warn after.** An update published longer ago than this is a warning; 0 never (days) |
| `warn_major` | boolean | `false` | **Warn on a major version.** A new major version is a warning at once |
| `api_url` | string (uri) | `"https://api.github.com"` | **GitHub API URL.** Change it only for GitHub Enterprise or a test server *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.update` | `ok` / `info` / `warn` / `crit` | `"info"` | **Update available.** |
| `severity.stale` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Update older than warn_days or a major version.** |
| `severity.security` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Release notes mention a security fix (GitHub, GitLab).** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password for What's Up Docker basic auth (optional) | `password_file: /path` or `password_env: VARIABLE` |
| `token` | GitHub or GitLab token (optional: raises the rate limit; GitHub needs no scope for public repositories, GitLab needs read_api for private projects) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

Backend `wud` needs `url`; backend `github` needs `repositories`; backend `gitlab` needs `projects` (a project path
such as `group/sub/project`, or its numeric id, optionally `:1.2.3`; `gitlab_url` defaults to `https://gitlab.com`).
These are checked when you save the source, not only at the first poll. The same rules as for GitHub apply to the
version you run, to a missing release (grey `unknown` row) and to security wording in the release description.
For the entries below read `owner/repo` as `group/project` for GitLab. An entry `owner/repo:1.2.3` names the version you
run, so ttywall can tell whether the latest release is newer (dotted numbers are compared; other tags count as an
update when they differ). `owner/repo` alone shows the latest release as an `ok` row without a verdict. A repository
without any release is a grey `unknown` row.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| An update is available | info (`update`) |
| The update was published `warn_days` (default 30; 0 = never) or more days ago, or it is a new major version and `warn_major` is on | warn (`stale`) |
| GitHub release notes mention a CVE or a security fix | warn (`security`) |

When more than one condition applies, the row takes the highest severity and its detail names every reason.
| Up to date (GitHub rows only; WUD lists updates only) | ok |
| One repository could not be fetched (others could) | that row is `unknown`; if all fail the source is `failed` |
| Wrong password or token | `auth failed`; HTTP 403/429 from GitHub is a rate-limit error with back-off |

The row disappears (WUD) or turns `ok` (GitHub) when the update is installed. Text from the source (container and
tag names) is shortened and treated as untrusted.

## Widgets

| Widget | Shows |
|---|---|
| `list` | Name, current, latest and age of the new version, warnings first then oldest first; below them (grey) GitHub repositories listed without a version, with their latest release, and rows that could not be fetched. Renders from 32x5. Option `max` limits the rows |
| `problems` | The warn/crit rows only, worst first |

Facts: `updates` (how many have an update), `checked` (containers or repositories looked at), `oldest_days`.

## Not built yet

Diun (it only pushes notifications by webhook or MQTT; there is no read API to poll) and GitLab releases.
