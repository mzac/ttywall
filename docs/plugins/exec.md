# Command plugin (`exec`)

Runs **a command of yours** that prints snapshots as JSON: one object per line on stdout. It is the escape hatch for
what has no plugin: a shell script, a Python script, a binary in any language. The format is the one of
`http_snapshot` and of ttywall's own plugins (items and facts), described by
[`docs/snapshot.schema.json`](../snapshot.schema.json).

## Security model: read this first (the account it runs as)

This plugin **runs programs on the server, with the privileges of the ttywall process** (uid 10001 in the container,
or the Home Assistant app's user). Anyone who may create sources can therefore run commands there. So:

- **It is off.** A source of type `exec` refuses to run, and the web interface refuses to add or change one, unless
  the server's *environment* has `TTYWALL_ALLOW_EXEC=1` (an `exec` source already stored, or in the bootstrap file,
  stays in the configuration and shows as failed while the variable is missing). The web interface cannot change the environment, so enabling it is a
  decision of whoever runs the server (compose `environment:`, the chart's `extraEnv`, the app's environment).
- **`TTYWALL_ALLOW_EXEC=file`** allows only `exec` sources declared in the bootstrap file: one added in the web interface,
  by YAML import or the API is refused when saved, and one already in the database shows as failed instead of running.
  Use it so that administrators of the web interface cannot run commands, while yours keep working.
- **Where the command comes from.** Prefer keeping `exec` sources in the bootstrap file and setting
  `TTYWALL_CONFIG_READONLY=1`, so nobody can add one in the web interface; otherwise every administrator of the web
  interface can run commands. The command and the files it needs must be in the container (a bind mount, a
  ConfigMap), not inside ttywall.
- **No shell.** `command` is an argument list: nothing is split, expanded, piped or interpreted (`;`, `$HOME`,
  `|` reach the program as plain text). Use an absolute path for the program.
- **Almost no environment.** The process gets `PATH`, `HOME=/nonexistent`, `LANG`, the `env` lines you list and, if you
  set `secret_var`, the secret `token` in that variable. ttywall's own environment (its keys, passwords, tokens)
  is **not** passed on. `PATH`, `HOME`, `LD_*` and `PYTHON*` variables cannot be set.
- **Contained process.** No stdin, its own process group (a timeout, a stop or the end of a run kills the command and any
  children it left behind), at most the snapshot size per line (1 MiB), at most 100 snapshots per run.
- **stderr** is read to 4 KiB so the command never blocks, reduced to printable characters, cut to 300 characters and
  written to the server log. It is never shown in the web interface, a status or an API.
- **Output is untrusted** like any source's text: validated against the schema, cut, reduced to printable
  characters (see `http_snapshot`). A bad line fails the source with a message naming where, never the value.
- The command is read-only towards ttywall; what it does to other systems is your responsibility. ttywall never
  passes it anything from the displays or the web.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `command` * | list of text |  | **Command.** Program and arguments, one per line. No shell: nothing is split, expanded or piped. Use an absolute path for the program |
| `mode` | `poll` / `stream` | `"poll"` | **Mode.** poll: run the command every interval, it prints its snapshot(s) and exits; stream: keep it running, it prints a snapshot whenever something changes (at least one per 3 intervals, else the source goes stale) |
| `stale_after` | number | `0` | **Stale after (s).** stream mode: stop and restart the command when it prints nothing for this many seconds (0 = off). An empty line counts as a keep-alive and publishes nothing *Advanced.* |
| `env` | list of text |  | **Environment.** NAME=value lines added to the (otherwise empty) environment *Advanced.* |
| `secret_var` | string |  | **Secret variable.** Environment variable that receives the secret 'token' *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | A secret handed to the command in the environment variable named by 'secret_var' (optional) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

`timeout` (common option) is the time a `poll` run may take, 20 s by default.

## Modes

- **`poll`** (default): every `interval` the command is started, prints one snapshot (several, in order, are
  accepted: the last one wins for a full snapshot) and **exits with status 0**. A non-zero status, a signal, no output
  or a timeout fails the source (shown as failed, restarted with back-off from 1 s to 5 min; the screen keeps the old data
  with its age).
- **`stream`**: the command keeps running and prints a snapshot line whenever something changes (flush stdout). It
  must print at least one line per 3 intervals, otherwise the source goes stale. Set `stale_after` (seconds) to treat a command that prints nothing for that long as hung: it is killed and started again with back-off; an empty line counts as a keep-alive and publishes nothing. When the command exits the source
  fails and the command is started again with back-off. When the source is stopped or removed the command is killed.

## A script

```python
#!/usr/bin/env python3
import json, shutil

total, used, free = shutil.disk_usage("/data")
pct = used * 100 // total
print(json.dumps({
    "items": [{"key": "disk/data", "title": "data volume",
               "severity": "crit" if pct >= 95 else "warn" if pct >= 85 else "ok",
               "detail": f"{pct}% full"}],
    "facts": {"data_used_pct": pct},
}))
```

```yaml
plugins:
  - id: scripts
    type: exec
    command: [/config/scripts/disk.py]
    interval: 5m
```

## What counts as a problem

Whatever the command's items say: `warn`, `crit` and `unknown` severities are problems (see the schema). A command that
fails, times out, prints invalid JSON or nothing makes the source failed, which shows as one `unknown` problem for
the source while the last items stay on screen with their age.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `table` | State, name and detail of every item, worst first; `*` after the state means acknowledged upstream. | `max`, `problems_only`, `labels` (label names shown as extra columns) |
| `problems` | This source's problem list. | `max` |

## Request rate

One process start per `interval` in `poll` mode, one long-running process in `stream` mode. `Test` starts the command
once and checks its first snapshot.
