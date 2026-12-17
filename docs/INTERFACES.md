# ttywall internal interfaces

Contracts between modules written independently. Code against these; use fakes
in tests. Python 3.13, asyncio, type hints everywhere. The authoritative design
is `docs/architecture.md`; this file only pins signatures and behaviour.

Already implemented (read the source, do not change signatures without telling
the integrator):

| Module | What it gives you |
|---|---|
| `ttywall.core.severity` | `Severity` (IntEnum: OK<INFO<WARN<UNKNOWN<CRIT), `worst()`, `is_problem()` |
| `ttywall.core.state` | `Item`, `Snapshot`, `SourceState`, `SourceStatus`, `SourceView`, `Problem`, `FlashPolicy`, `ProblemsPolicy`, `Store` |
| `ttywall.config` | `Config`, `DisplayConfig`, `PluginConfig`, `load_config`, `get_secret`, `get_value`, `parse_duration`, `parse_listen`, `ConfigError` |
| `ttywall.render.cells` | `Grid`, `Canvas`, `ATTR_BOLD`, colour ints 0-15 |
| `ttywall.render.term` | `TermProfile`, `GlyphSet`, `LINUX`, `XTERM`, `XTERM_ASCII`, `profile_for_term` |
| `ttywall.render.info` | `HeaderInfo` |
| `ttywall.plugins.base` | `Plugin`, `Context`, `AuthError`, `Widget`, `PluginRegistry`, `load_registry` |
| `ttywall.control.metrics` | `Metrics` (counter/gauge/histogram, `exposition()`) |
| `ttywall.control.controller` | `Controller`, `ViewerControl`, `StoreController` |

## 0. Conventions

- Colours are ints 0-15 in ANSI order (0 black, 1 red, 2 green, 3 yellow/amber,
  4 blue, 5 magenta, 6 cyan, 7 grey, 8-15 bright). Cell = `(codepoint, fg, bg, attrs)`,
  `attrs & ATTR_BOLD`. Named constants for colours are NOT provided: define a
  private table in your module (`render/widgets.py` owns the shared palette
  names `C_RED`, `C_AMBER`, ... that `layout.py` and plugin widgets import).
- All text goes through `Canvas.text` / `Canvas.box`; glyphs come from
  `canvas.glyphs` / `profile.glyphs`, never hard-coded box characters, so the
  ASCII fallback works.
- Time: epoch seconds as `float`. Anything time-dependent takes a clock
  (`Callable[[], float]`, default `time.time`) so tests are deterministic.
- Never log or render secrets. Never put real hostnames in tests: use
  `example.com`, `192.0.2.0/24`, `node1`.
- The Store is the only shared mutable state. It is not thread-safe: call it
  from the event loop only. `store.version` / `await store.wait_changed(v, timeout)`
  signal changes; `store.tick()` (called by the app at about 1 Hz) expires
  acks/mute and marks stale sources.
- Store extras for the renderer: `store.pages` is the `pages:` mapping from
  the config (raw dict, already schema-validated: `{name: {title?, grid:
  {cols, rows}, boxes: [{widget, at:[x,y,w,h], title?, options?}]}}`, grid
  defaults 12x12); `store.widget_factories(source_id)` returns that source's
  `Plugin.widgets` mapping; `store.source_ids()`; `store.counts()` ->
  `{crit, warn, unknown, acked, unacked, total}`; `store.problems()`,
  `store.is_flashing(p)`, `store.screen_flash()`, `store.needs_flash_clock()`,
  `store.is_muted`, `store.muted_until`, `store.flashing_enabled`,
  `store.display_state(id)` -> `{"page": str, "screen": bool}` (keys optional).

## 1. render/diff.py (owner: renderer-diff agent)

```python
def diff(prev: Grid | None, new: Grid, profile: TermProfile) -> bytes: ...
def attach_sequence(profile: TermProfile) -> bytes: ...
def detach_sequence(profile: TermProfile) -> bytes: ...
```

- `diff(None, new, p)` = full repaint of every cell (no clear-screen, no attach
  sequence: that is `attach_sequence`'s job; the viewer sends attach, then the
  full diff). If `prev` has a different size than `new`, treat as `None`.
- Output is bytes (UTF-8). Absolute cursor addressing only (`ESC[r;cH`, 1-based),
  never CR/LF/scroll. Skip unchanged cells; one cursor move per changed run;
  when two runs are separated by a gap of unchanged cells shorter than the cost
  of a cursor move, write through the gap instead.
- SGR only when attributes differ from the last emitted ones. Start of output
  assumes unknown attributes (emit a full SGR first); end the output with
  nothing special (the next `diff` call starts from unknown again, so the first
  SGR of every call is always absolute: `ESC[0;...m`).
- Bold = attr bit; on `linux`, fg 8-15 maps to `1;3x`/`9x` per what the Linux
  console renders as bright (`ESC[1;3Nm` for 8-15 on linux is acceptable; xterm
  uses `9N`). Background 8-15: linux profile folds to 0-7 (no bright
  backgrounds); xterm uses `10N`.
- Never write the bottom-right cell (`cols-1, rows-1`) unless autowrap is off.
  Wrap IS off after `attach_sequence` (`ESC[?7l`), so writing it is allowed;
  but a unit test must prove the output never contains a line-feed and that
  the cursor never needs to wrap.
- `attach_sequence`: `ESC[0m`, palette (linux only: `ESC]P` + hex digit + `rrggbb`
  for each of 16 entries from `profile.palette`), `ESC[?25l` (hide cursor),
  `ESC[?7l` (wrap off), `ESC[2J`, `ESC[H`.
- `detach_sequence`: `ESC[0m`, `ESC[?7h`, `ESC[?25h`, `ESC[2J`, `ESC[H`.
- Required tests: a tiny terminal model (apply CSI cursor/SGR + text to a
  `Grid`) proving `model(diff(prev,new)) == new` for random grids and for
  incremental sequences; byte counts for 240x67 (one cell change < 20 bytes).

## 2. render/layout.py (owner: layout agent)

```python
def render_page(
    store: Store, page_name: str, cols: int, rows: int,
    profile: TermProfile, phase: int, header_info: HeaderInfo,
) -> Grid: ...
```

- Returns a fresh `Grid(cols, rows)`. `phase` is 0 or 1 (`int(now) % 2` of the
  viewer registry's 1 Hz pass); everything else is a pure function of store state, so the
  result is cacheable per `(store.version, page_name, cols, rows, profile.name, phase, header_info)`.
- Row 0 = header (display id, page name `i/n`, date and clock in the middle in
  `header_info.timezone`, global counters right from `store.counts()`). Row
  `rows-1` = footer (display id and size, connection age, screen/flash/MUTED
  until HH:MM, source freshness). Boxes live in rows 1..rows-2.
- When `store.screen_flash()` is true, the header counters and a footer
  ` ALERT ` marker invert to red in `phase` rhythm (the whole-screen signal;
  whole rows are not inverted: budget < 2 kB per phase at 240x67). `header_info.identify` replaces the
  page with the display id in large block text.
- Page model: `Page(name, grid_cols, grid_rows, boxes)`, `Box(widget, x, y, w, h,
  title, options)` parsed from `store.pages[page_name]`. Logical grid units are
  mapped onto the cell area with integer scaling that distributes remainders
  so boxes tile without gaps or overlap. Unknown page name: render a box
  saying so (never raise). Must not break at 160x45 and degrade at 40x8.
- Widget resolution for `box.widget`:
  - `"problems"`: built-in. PROBLEMS list: unacked first, then acked, then
    nothing for resolved (no history store in the PoC). Columns: severity
    word, source, title, age. Always draws its own box.
  - `"<plugin_id>.<widget>"`: `factory = store.widget_factories(plugin_id)[widget]`;
    `w = factory(box.options)`; `w.render(store.view(plugin_id), inner_canvas, profile)`.
    The layout draws the box (border + title + state tag) and hands the widget
    the INNER canvas. Missing plugin/widget or a widget that raises: draw the
    box with an error text; never propagate.
- Box title: `box.title` or `plugin_id`/`widget` name on the left; state on the
  right (`ok`, `1 warn`, `2 crit`, `STALE 3 min`, `AUTH FAILED`, `ack`).
  Border style and colour come from `render/widgets.py` `border_style(state, phase)`.
  Box state = worst of that source's problems (use `store.problems()` filtered
  by `source_id`), with `acked`/flashing from `store.is_flashing`.

## 3. render/widgets.py (owner: widgets agent)

```python
# widgets.py
class BoxState(enum.Enum): CALM; WARN; CRIT_FLASH; ACKED; STALE   # + UNKNOWN style = STALE
@dataclass(frozen=True)
class BorderStyle: style: str; fg: int; bg: int; bold: bool      # style in single|double|dotted
def box_state(problems: Sequence[Problem], store: Store) -> BoxState
def border_style(state: BoxState, phase: int) -> BorderStyle
def table(canvas, columns: Sequence[Column], rows: Sequence[Sequence[str|Cell]], ...) -> None
def kv(canvas, pairs, ...) -> None
def bar(canvas, x, y, w, fraction, fg, bg) -> None
def spark(canvas, x, y, w, values: Sequence[float], fg) -> None   # uses canvas.glyphs.spark
# Column(title, min_width, priority, align): columns drop lowest priority first when narrow.
```

- Border per state (docs/architecture.md 7): CALM single, dim grey (fg 8); WARN
  single amber steady; CRIT_FLASH double bright red (fg 9, bold) steady, with
  the corners and title segments (`BorderStyle.accent`, `Canvas.box(accent=)`)
  alternating phase 0 white on dark red / phase 1 bright red; ACKED single red
  steady; STALE dotted grey.
- There is no separate flash clock: the header clock shows seconds, so the
  registry renders at 1 Hz anyway and the phase is `int(now) % 2` of that pass.
- `Canvas.text`/`text_ellipsis`/box titles sanitize text (`cells.sanitize`):
  NFC, zero-width characters (Mn/Me/Cf) dropped, wide/fullwidth characters and
  emoji replaced by `?`, so every character is exactly one cell.

## 4. transport/wire.py (owner: wire agent)

```python
FRAME_TYPES = b"JDHCSR"
MAX_PAYLOAD = 1 << 20
def encode_frame(ftype: bytes | str, payload: bytes = b"") -> bytes: ...   # 1 + 4 BE + payload
def encode_json(ftype: bytes | str, obj: Any) -> bytes: ...                # compact UTF-8 JSON payload
class FrameDecoder:
    def feed(self, data: bytes) -> list[tuple[bytes, bytes]]: ...   # incremental; returns (type, payload) pairs
class WireError(Exception): ...
```

- Unknown type byte or length > MAX_PAYLOAD raises `WireError` (connection is dropped).
- `feed` handles frames split across calls and many frames in one call.
- Payload meanings: see ARCHITECTURE 3.7. `J` JSON `{"proto":1,"client":"...","cols":240,
  "rows":67,"term":"linux","caps":["blank"]}`; `H` payload JSON `{"t": epoch}`;
  `C` JSON `{"screen":"off"|"on"}` | `{"identify":true}` | `{"reconnect":true}`;
  `S` JSON status; `R` empty; `D` raw bytes.
- Document the protocol in `docs/wire.md`.

## 5. transport/viewers.py (owner: viewers agent)

```python
@dataclass
class Viewer:
    display_id: str
    cols: int
    rows: int
    profile: TermProfile
    page: str
    send: Callable[[bytes], None]            # raw terminal bytes (D payload or pty stream); must not block
    send_control: Callable[[dict], None] | None = None   # framed mode only (C frames)
    last_grid: Grid | None = None
    connected_since: float = 0.0
    framed: bool = False
    status: dict = field(default_factory=dict)   # last S frame
    screen_on: bool = True
    rotating: bool = False
    # plus private render bookkeeping fields

class ViewerRegistry:   # implements control.controller.ViewerControl
    def __init__(self, store: Store, config: Config, metrics: Metrics | None = None,
                 clock: Callable[[], float] = time.time) -> None: ...
    max_viewers: int
    def add(self, v: Viewer) -> bool                 # False when at max_viewers; a newer session of the same display_id REPLACES the older (the older gets closed via v.close callback) and counts as no extra viewer
    def remove(self, v: Viewer) -> None              # idempotent
    def get(self, display_id: str) -> Viewer | None
    def viewers(self) -> list[Viewer]
    def request_repaint(self, v: Viewer) -> None     # R frame
    def resize(self, v: Viewer, cols: int, rows: int) -> None
    def set_status(self, v: Viewer, status: dict) -> None   # S frame; also updates metrics
    async def run(self) -> None                      # the render loop task
    # ViewerControl (see controller.py): command_screen/page/next_page/rotate/identify
```

- `Viewer` also gets `close: Callable[[], None] | None` (called when replaced).
- Initial page: `store.display_state(id)["page"]` if valid, else the first of
  `config.page_names_for(id)`. Initial screen: `store.display_state(id).get("screen", True)`;
  framed viewers get `C {"screen":"on"|"off"}` *before* the attach bytes (so a
  client kept dark across a reconnect does not wake up), and rendering goes on.
- Render loop: wakes on `store.wait_changed`, every second (clock, flash phase), and on
  explicit viewer events; **coalesces to at most 10 renders/s** (min 100 ms
  between render passes). Per viewer: `layout.render_page(...)` (cached per
  `(page, cols, rows, profile.name, phase, header_info)` within one pass), then
  `diff.diff(v.last_grid, grid, profile)`, `v.send(bytes)` only when non-empty,
  `v.last_grid = grid`. The header clock means at least one pass per second.
- Full repaint (`last_grid = None`, preceded by `attach_sequence` only on attach):
  attach, resize, page change, every 5 min, `R` frame.
- Page changes: `command_page` (validates against `config.page_names_for`),
  `command_next_page` (wraps), rotation timer from `DisplayConfig.rotate`
  (`command_rotate` toggles; default on iff `rotate > 0`), digit keys in pty
  mode (calls the same internals). Persist with `store.set_display_state`.
- Heartbeat `H` every 2 s to framed viewers (via `send_control`-independent
  path: the sshd module owns frame encoding; the registry calls
  `v.send_heartbeat()` if present). Keep it simple: sshd runs its own heartbeat
  task per framed session; the registry does not.
- Metrics (names): `ttywall_viewers` (gauge), `ttywall_render_seconds`
  (histogram), `ttywall_tx_bytes_total{display}`, `ttywall_full_repaints_total{display}`.

## 6. transport/sshd.py (owner: sshd agent)

```python
async def start_ssh_server(config: Config, registry: ViewerRegistry, store: Store) -> asyncssh.SSHAcceptor: ...
```

- Public-key auth only; key -> display id by comparing against
  `config.displays[*].public_key` (the username in the SSH login is ignored for
  identity; the matching key decides the display id). Password and
  keyboard-interactive off. Host key from `config.host_key_file`; if unset,
  generate an ephemeral ed25519 key and log a warning (dev only).
- Always refused: shell without pty-mode-viewer, exec, SFTP/SCP, agent/X11/port
  forwarding, any subsystem except `ttywall`.
- pty mode: session with a pty request -> Viewer(`framed=False`), size from the
  pty request, `term` -> `profile_for_term`, window-change -> `registry.resize`.
  Keys: `q` quits, digits `1-9` select page, `n` next page, `a` acknowledges all;
  everything else ignored. Output goes through `v.send`. On exit send
  `detach_sequence` and `registry.remove`.
- framed mode: subsystem `ttywall`, frames per section 4. First frame must be
  `J` within 5 s, else close. `S` -> `registry.set_status`, `R` ->
  `request_repaint`. Sends `H` every 2 s. `send_control` encodes `C` frames.
- Non-blocking sends: if the transport write buffer exceeds a limit (256 kB)
  drop the viewer (it will reconnect) rather than buffering unboundedly.
- Tests use a real asyncssh client against `127.0.0.1` with keys under `.dev/`.

## 7. control/http.py (owner: http agent)

```python
async def start_http(config: Config, store: Store, registry: ViewerRegistry | None,
                     metrics: Metrics) -> aiohttp.web.AppRunner: ...
```

- `GET /livez` -> 200 `ok` while the core loops run (optional `alive` probe
  callback; 503 with a reason otherwise). `GET /readyz` -> 200 once the config
  is loaded and SSH listens (optional `ready` callback); source start-up never
  holds readiness back (sources still in their startup grace are listed in
  `/api/state` as `starting_sources`). `GET /metrics` -> `metrics.exposition()` as
  `text/plain; version=0.0.4`. `GET /api/state` -> read-only JSON: `{version,
  now, starting_sources, counts, muted_until, flashing_enabled, sources: [{id, state, last_ok,
  age, items: n}], problems: [{key, source, title, severity, detail, since,
  acked, synthetic}], displays: [{id, connected, size, page, screen_on}]}`.
  No secrets, no config echo, no plugin raw config. Listen address from
  `config.http_host/http_port`.

## 8. control/mqtt.py (owner: mqtt agent)

```python
class MqttBridge:
    def __init__(self, config: Config, store: Store, registry: ViewerRegistry | None,
                 controller: Controller | None = None) -> None: ...
    async def run(self) -> None      # reconnect loop with back-off, never raises on network errors
```

- Conventions: ARCHITECTURE 5.1/5.2. Uses `aiomqtt`; client id
  `ttywall-<instance>-<random hex>`; LWT `<instance>/availability`; discovery
  payloads built by pure functions (`discovery_messages(config, displays) ->
  list[tuple[topic, payload, retain]]`) so tests need no broker.
- Credentials via `config.mqtt` with `config.get_value`/`get_secret`
  (`username`/`password`), resolved at connect time.
- Incoming commands call the `Controller` (`control/controller.py`); default
  `StoreController(store, registry)`. Unknown payloads are ignored and logged.
- Publishes state when `store.wait_changed` fires (debounced 0.5 s) and when
  `homeassistant/status` = `online`.

## 9. core/scheduler.py and core/rules.py (owner: runtime agent)

```python
# rules.py
class RuleSet:
    def __init__(self, rules: Sequence[Mapping], clock: Callable[[], float] = time.time) -> None: ...
    def apply(self, source_id: str, snapshot: Snapshot) -> Snapshot: ...
# scheduler.py
class Scheduler:
    def __init__(self, store: Store, registry: PluginRegistry, rules: RuleSet,
                 metrics: Metrics | None = None, http_factory=None,
                 sleep=asyncio.sleep, clock=time.time) -> None: ...
    def start(self, plugins: Sequence[PluginConfig]) -> None      # one task per instance
    async def stop(self) -> None
    def reconfigure(self, plugins: Sequence[PluginConfig]) -> None # SIGHUP: start new, stop removed, restart changed
```

- Rules (config schema in `config.py`): `match` on `source` (id, glob), `key`
  (glob on `Item.key`), `labels` (all must equal). Actions per rule, applied in
  list order: `ignore` (drop the item), `cap: <sev>` (min(severity, sev)),
  `raise: <sev>` (max), `rename: <title>` (str.format with `{title}`,
  `{key}`, `{labels}` keys), `for: <duration>` (the item counts as `ok` until
  it has held a problem severity continuously that long; state kept in the
  RuleSet per `(source, key)`, reset when it goes ok or disappears). Pure
  apart from `for` state; returns a new Snapshot (items are frozen).
- Scheduler per instance: validate the plugin entry against
  `Plugin.config_schema` (jsonschema; on failure log, set source `failed` with
  a short error, do not start). `store.register_source(id, interval,
  widgets=plugin.widgets)`. Build a `Context` whose `publish` runs the rules
  then `store.publish`. Run `plugin.run(ctx)`; on `AuthError`: `store.set_source_status(id,
  AUTH_FAILED, last_error=str(e))` and **sleep 15 min** (no fast retry) before
  trying again; any other exception: `FAILED` with the exception *type and a
  redacted message*, exponential back-off 1 s, 2 s, ... capped at 5 min (reset
  after a run that published successfully for 60 s). `CancelledError` always
  propagates. A `run()` that returns normally is restarted after `interval`.
- A 5 s task calls `store.sweep_stale()` (or the app's 1 Hz `store.tick()` does).
- Interval = entry `interval` or `Plugin.default_interval`.
- Metrics: `ttywall_source_up{source}`, `ttywall_source_last_success_timestamp_seconds{source}`,
  `ttywall_plugin_errors_total{source,kind}`.
- Plugin instance: `registry.get(cfg.type)()` (no-arg constructor), one per entry.

## 10. Plugins (clock, selftest, ... other agents)

- Subclass `plugins.base.Plugin`; set `name`, `config_schema` (JSON Schema for the
  extra keys of the entry; `additionalProperties: false` recommended, allowing
  `id`, `type`, `interval`), `secrets`, `default_interval`, `widgets`.
- Class names the registry expects (`BUILTIN_PLUGINS` in `plugins/base.py`):
  `clock.ClockPlugin`, `selftest.SelfTestPlugin`, `kubernetes.KubernetesPlugin`,
  `talos.TalosPlugin`, `icinga.IcingaPlugin`, `librenms.LibreNMSPlugin`,
  `unifi.UnifiPlugin`, `tailscale.TailscalePlugin`, `homeassistant.HomeAssistantPlugin`.
- Implement `poll(ctx) -> Snapshot` (simple polling) or `collect(ctx)` (async
  iterator of Snapshots) or `run(ctx)` (streams; call `ctx.publish`). Item keys
  `"<kind>/<object>"` are unique within the source (the store prefixes the
  source id itself in `Problem.key`; do not repeat the plugin id in item keys).
- Widgets: `widgets = {"summary": SummaryWidget}`; the factory is called
  `factory(options: Mapping)`; `render(view: SourceView, canvas: Canvas, caps: TermProfile)`.
  Draw only inside the canvas; use `canvas.text`, `canvas.fill`,
  `canvas.hline`, `canvas.sub`; do not draw borders (the layout does).
- Plugins never touch rendering or flash state; they raise `AuthError` for
  rejected credentials and plain exceptions otherwise.
- Liveness: every `ctx.publish` counts as a successful update. A watch/stream
  plugin that has nothing new to publish calls `ctx.set_status(SourceState.FRESH)`
  as a keepalive at least once per `interval` (it refreshes `last_ok`), else the
  source goes STALE after `stale_factor * interval`.
- Rule `for:` holds are re-checked by the scheduler every 5 s, so a held item is
  promoted even if the plugin publishes nothing new (promotion does not count as
  an update).
- HTTP: `ctx.http(verify=True, ca_file=None, timeout=15)` returns the source's
  shared `aiohttp.ClientSession` (one per source, created lazily, at most 4
  concurrent requests, closed when the instance stops); request durations go to
  `ttywall_source_request_seconds{source}`. `verify: false` (option or entry key)
  logs a warning once. Do not close the session yourself.
- Tests use `Context(id, config, publish=list.append, set_status=..., interval=...)`.
