# MCP: ttywall for AI assistants

ttywall has a built-in [Model Context Protocol](https://modelcontextprotocol.io) endpoint, so an AI assistant can read
the wall's state, act on it and help configure it. It is **off by default**.

## Turn it on

1. Settings > API tokens > "MCP endpoint for AI assistants (/mcp)", or in the bootstrap file:

   ```yaml
   general:
     mcp: true
   ```

2. Create an API token (Settings > API tokens) with the smallest scope that does the job.
3. Point the client at the web address followed by `/mcp` (the About page shows it) with the header
   `Authorization: Bearer <token>`.

It is the same web server and port as the web interface, in Docker, Kubernetes and the Home Assistant app. In the Home
Assistant app use the app's own port: the panel (ingress) address needs a Home Assistant session, which an MCP client
does not have. While the first-run default password is unchanged the endpoint refuses every token.

```sh
claude mcp add --transport http ttywall https://wall.example.com:8443/mcp --header "Authorization: Bearer $TTYWALL_TOKEN"
```

A client configured by file:

```json
{"mcpServers": {"ttywall": {"type": "http", "url": "https://wall.example.com:8443/mcp",
                            "headers": {"Authorization": "Bearer <token>"}}}}
```

The client must trust the server's certificate (a public one through a proxy, or the self-signed one added to its trust
store). Plain HTTP sends the token unencrypted.

## Tools by scope

| Token scope | Tools |
|---|---|
| `read` | `get_status`, `get_problems`, `list_sources`, `list_displays`, `list_layout`, `get_screen_text`, `list_messages`, `list_timers` |
| `control` | the above and `acknowledge_problems`, `unacknowledge_problems`, `mute`, `unmute`, `display_command`, `post_message`, `delete_message`, `clear_messages`, `timer_command`, `quick_timer` |
| `admin` | the above and `get_config`, `get_config_schema`, `export_config`, `preview_config_change`, `apply_config_change` |

A client is only offered the tools of its token; calling another one is refused (HTTP 403).

## Changing the configuration

Two calls. `preview_config_change` (kind `source`, `page`, `dashboard`, `theme`, `schedule`, `settings` or `display`;
action `set` or `delete`) checks the change exactly as the web interface would, saves nothing and returns the YAML
difference with a `confirm` value. `apply_config_change` with that value saves it. A confirmation works once, for the
same token, for 10 minutes, and only while nobody else has changed the configuration.

`get_config` masks secret-looking values as `(hidden)`. Sent back unchanged in the same place they keep the stored value;
anywhere else the change is refused, so a mask is never saved as a value.

## Security

- **Sign-in**: API tokens only. A session cookie, the Home Assistant ingress identity and proxy headers are not
  accepted. `Origin` / `Sec-Fetch-Site` are checked, so a web page in a browser cannot use the endpoint.
- **What each scope can do**: `read` sees state, problem and message text, screens and names; `control` changes what
  runs now (never the configuration); `admin` also changes the configuration. There is no tool for users, tokens,
  backups or restore, whatever the scope.
- **Same rules as the web interface**: `TTYWALL_CONFIG_READONLY`, objects managed by the configuration file, no new
  `_file` / `_env` secret references, the audit log (actor `mcp:<token name>`). Every source stays read-only towards
  what it watches.
- **Limits**: per token 120 tool calls a minute, of which 30 that act or configure.
- **Secrets** are never returned and cannot be set: enter them in the web interface.
- **Refused over MCP** (do them in the web interface): sources of type `exec`; the MQTT settings (the broker may command
  the wall); sign-in, proxy, OpenID Connect, plain-HTTP-display and MCP settings; and, for a source that holds a
  secret (or another option that reads as `(hidden)`), every option except `interval`, `timeout` and `enabled` (the options decide where the secret is sent).
- **Untrusted text**: titles, details, messages and screen text come from monitored systems and users. Results say so
  and control characters are made visible, but no server can stop a model from being talked into something by what it
  reads. Give an assistant that reads the wall a `read` token unless it needs more, and let it ask before it acts.
  Wi-Fi QR codes are blanked in `get_screen_text`.

## Protocol

Streamable HTTP, one JSON answer per POST (no event streams, no sessions; GET and DELETE answer 405). Protocol revision
`2026-07-28` (per-request metadata, `server/discover`) and, for clients that start with `initialize`, `2025-11-25` and
`2025-06-18`. Only tools: no resources or prompts. 404 while the endpoint is off.
