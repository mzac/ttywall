# ttywall internal interfaces

Contracts between modules written independently. Code against these; use fakes
in tests. Python 3.13+ (the image runs 3.15), asyncio, type hints everywhere. The authoritative design
is `docs/architecture.md`; this file only pins signatures and behaviour.

Already implemented (read the source, do not change signatures without telling
the integrator):

| Module | What it gives you |
|---|---|
| `ttywall.core.severity` | `Severity` (IntEnum: OK<INFO<WARN<UNKNOWN<CRIT), `worst()`, `is_problem()` |
| `ttywall.core.state` | `Item`, `Snapshot`, `SourceState`, `SourceStatus`, `SourceView`, `Problem`, `FlashPolicy`, `ProblemsPolicy`, `Store` |
| `ttywall.config` | `Config`, `DisplayConfig`, `PluginConfig`, `load_config`, `get_secret`, `get_value`, `parse_duration`, `parse_listen`, `ConfigError` |
| `ttywall.render.cells` | `Grid`, `Canvas`, `ATTR_BOLD`, colour ints 0-15 |
| `ttywall.render.raster` | `PixelCanvas(w, h, glyphs)`: pixels `w` x `2h` (half-block profiles, square pixels) or `w` x `h` (stock font, `yscale` 0.5); `set`, `line` (Bresenham), `circle`/`ellipse` (midpoint), `disc_cell`, `flush(canvas)` as `▀ ▄ █` or `·`/`.`; one colour and a priority per pixel |
| `ttywall.render.bignum` | `big_number(canvas, x, y, text, fg, scale)`, `big_size`, `fit_scale` (3x5 pixel digits for `0-9 : . -`; `GlyphSet.half_blocks` selects `▀▄█` or full blocks only) |
| `ttywall.render.term` | `TermProfile`, `GlyphSet`, `LINUX`, `XTERM`, `XTERM_ASCII`, `KMSCON`, `profile_for_term` |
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
  acks/mute and marks stale sources. `store.page_stamp(sources)` (#543) is what a page built only from plain
  `<source>.<widget>` boxes depends on: the versions of those sources, a version of changes that are not one
  source's data, and a version of the header counts (problems, OK items, freshness); `None` = `(store.version,)`.
  The viewer registry skips a render when the stamp and the render key are unchanged.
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
  - Group widgets: when `w.group` is set and `w` has `render_group`, the layout
    calls `w.render_group([store.view(s) for s in group_members(store, group)],
    inner_canvas, profile)`; members = sources with any widget factory whose
    `group` attribute is equal (`render/layout.py`). Box state = worst of all
    members' problems; title-right = `w.group_label(views)` when present.
    `core/dashboards.holding_pages` holds such a box on a crit of any member.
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

## 4. transport/wire.py (wire v2)

```python
PROTO = 2
FRAME_TYPES = b"JDHCSRGPA"
MAX_PAYLOAD = 1 << 20
def encode_frame(ftype: bytes | str, payload: bytes = b"") -> bytes: ...   # 1 type byte + payload (one WebSocket binary message)
def encode_json(ftype: bytes | str, obj: Any) -> bytes: ...                # compact UTF-8 JSON payload
def split_frame(message: bytes) -> tuple[bytes, bytes]: ...                # (type, payload); WireError on an unknown type / too large
def parse_json(payload: bytes) -> dict: ...
class WireError(Exception): ...
```

- The WebSocket supplies the framing, so there is no length field and no decoder class (`FrameDecoder` was v1).
- Protocol in `docs/wire.md`.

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
    send_control: Callable[[dict], None] | None = None   # display streams (C frames); None for pty viewers
    last_grid: Grid | None = None
    connected_since: float = 0.0
    framed: bool = False                         # True for display streams (WebSocket), False for pty viewers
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
    # ViewerControl (see controller.py): command_screen/page/next_page/prev_page/rotate/identify
```

- `Viewer` also gets `close: Callable[[], None] | None` (called when replaced).
- Initial page: `store.display_state(id)["page"]` if valid, else the first of
  `config.page_names_for(id)`. Initial screen: `store.display_state(id).get("screen", True)`;
  display-stream viewers get `C {"screen":"on"|"off"}` *before* the attach bytes (so a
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
  `command_next_page` / `command_prev_page` (wrap), rotation timer from `DisplayConfig.rotate`
  (`command_rotate` toggles; default on iff `rotate > 0`), digit keys in pty
  mode (calls the same internals). Persist with `store.set_display_state`.
- Heartbeat `H` every 2 s to display streams: `DisplaySession` owns it (the registry does not).
- Metrics (names): `ttywall_viewers` (gauge), `ttywall_render_seconds`
  (histogram), `ttywall_tx_bytes_total{display}`, `ttywall_full_repaints_total{display}`; graphics (D26): `ttywall_gfx_frames_total{display}`,
  `ttywall_gfx_skipped_total{display}`, `ttywall_gfx_bytes_total{display}`, `ttywall_gfx_render_seconds_total{display}`,
  `ttywall_gfx_active{display}`.

## 6. transport/sshd.py (optional pty viewer)

```python
async def start_ssh_server(config, registry, store, ctx: SshContext | None = None, host_key_file: str | None = None) -> asyncssh.SSHAcceptor: ...
def viewer_keys(db) -> dict[str, str]    # fingerprint -> name, from the viewer_keys table
def viewer_modes(db) -> dict[str, str]   # name -> keyboard mode (off|navigate|operate), column viewer_keys.keyboard
```

- Started only when `server.ssh.listen` (or `TTYWALL_SSH_LISTEN`) is given; off by default. Public-key auth only; the key
  must be in `viewer_keys` (`ttywall config viewer-key add|list|delete|set-keyboard`). Registry ids are `viewer:<name>`; one session per
  viewer name replaces the older. Host key: `server.ssh.host_key_file`, else `<data>/ssh_host_key` (made once, 0600).
- Always refused: exec, SFTP/SCP, agent/X11/port forwarding, every subsystem (the old `ttywall` framed subsystem included),
  shell without a pty.
- pty session: Viewer from the pty size and `term`, with the `keys` capability. The terminal's bytes go through
  `core/keyboard.KeyParser` (the same table as the display client; a test keeps them equal; a lone ESC is the `esc` key after
  50 ms) and each key name to `ViewerRegistry.keyboard.on_key`: the key session of `transport/keysession.py` serves a pty viewer
  as it serves a display keyboard, with the **keyboard mode of the viewer key** as the display's `keyboard.mode` (#192, #266;
  schema 2: `viewer_keys.keyboard`, default and migration value `off` = view only, no key session at all). The registry asks
  `ViewerRegistry.viewer_modes` (set by `SshContext`; `Keyboard.config_for` for ids `viewer:<name>`, `core/keyboard.VIEWER_PREFIX`)
  and the server re-reads the mode at every key press, so a change applies at once. Other keyboard settings (idle, hold,
  hints, custom keys of the dashboard in force) are the defaults of `KeyboardConfig`. `q` and Ctrl-C always quit (not key actions),
  so it does not close an overlay as it does on a display; `Esc` does. A key with no entry or an unknown value is `off`.
  Set with `ttywall config viewer-key add --keyboard M` / `set-keyboard NAME M`, `POST /viewer-keys` `{keyboard}`,
  `PATCH /viewer-keys/{id}` `{keyboard}` (audit `viewer_key_keyboard`), and the Settings table. Audit actor of a key action:
  `display viewer:<name> keyboard`.
- Non-blocking sends: a write buffer over 256 kB drops the viewer.

## 6-gfx-pages. Graphics pages (D26, step 3: `transport/viewers.py`)

- `DisplayConfig.mode` (`text` default | `graphics`), `fps` (5-20, 15), `bandwidth` (kB/s, 500); the page option
  `pages.<name>.graphics: {scene: radar, source, look, colour_by, period, range, phosphor, clutter, labels, ground}` (`look` atc|tracker|phosphor, default atc; the radar scene's looks are `render/gfx/looks.py`: atc and tracker have a 208-step ramp + 8 altitude bands x 4 levels + 16 accents, phosphor the original 240 + 16; atc and tracker never sweep: `RadarScene.sweeping` is False, `sweep_opt` False, and the `s` key answers `sweep: phosphor look only`);
  `core.dashboards.effective_mode(config, state, display)` (override > display setting) and `page_graphics(config, page)`.
- Override: `Controller.set_mode(display, "text"|"graphics"|None)` (display state `mode`; MQTT select `mode`, web command
  `mode`). Settings: `PUT /api/v1/displays/<id>/assignment` accepts `mode`, `fps`, `bandwidth`; `GET displays/<id>` has
  `mode`, `fps`, `bandwidth`, `effective.mode` and `graphics: {capable, size, format, error, server_can, active, stats}`.
- `Viewer.gfx`, `gfx_start`, `gfx_stop` (set by `DisplaySession`), `gfx_pump`, `mirror_grid`. `ViewerRegistry.graphics_spec(v)`
  says when a page is drawn as pixels (mode graphics, page option, client capability, Pillow, source present); the render pass
  then sends no text, keeps the page's text version in `mirror_grid` (text mirror, never sent), feeds the scene
  (`update`, `set_no_data`, `set_alert`), and on leaving sends the next text paint before `G off`. A pump that died is not
  restarted for 30 s (the page shows its text). `GfxPump(max_kbs=)` is the bandwidth cap (skipped ticks are `capped`).

## 6-gfx. Graphics frames: transport/gfxpump.py, displayws.py, client Fb/Vt/Graphics (D26, docs/wire.md section 5)

- `DisplaySession.gfx`: the client's validated framebuffer (`_clean_gfx`), None = text only. `start_graphics(make_scene,
  fps=, scale=)` -> `GfxPump | None`, `stop_graphics(send_off=True)` (caller has queued the text paint first),
  `send_frame(type, payload, check=True)`; `DisplayHub.start_graphics(display_id, make_scene, **kw)`,
  `stop_graphics(display_id)`. `R` also calls `pump.request_key()`, `A` calls `pump.ack(seq, ms)`.
- `GfxPump(session, make_scene(w, h, fmt), fps, scale)`: one asyncio task, render/diff/encode in ONE shared worker
  thread under `pump.lock` (feed the scene with `pump.with_scene(fn)`); window of one picture, skipped ticks counted
  (`stats()`: fps, frames, skipped, keys, bytes, render_seconds, ack_ms, rtt_ms), rate halves/recovers. Not wired to a
  page option yet (step 3).
- Client: `Fb(path, geometry=None)` (mmap, `set_palette`, `blit(rects, raw, scale, ox, oy)`), `Vt(fd, name, ioctl=)`,
  `Graphics(fb, vt)` (`on_g`, `on_p` -> ack payload, `leave`, `poll`, `hold`), `open_graphics(settings, tty)`;
  `Client(..., graphics=callable)` injects a fake display in tests (`tests/client/gfxfake.py`).

## 6a. transport/pairing.py, displayws.py, web/api_displays.py, web/tls.py, web/clientpack.py (M8)

- `DisplayService` (table `displays`): `create/issue_key/authenticate/begin_rotation/confirm_rotation/revoke/set_enabled/rename/delete/
  record_seen`; keys are `ttw_<8 hex>_<43 base64url>`, only their SHA-256 is stored; revoke sets `key_hash` NULL; rotation keeps
  `prev_key_hash` valid up to 24 h until the client confirms with an `S` frame carrying `key_id`. Every change bumps
  `meta.displays_revision`, which the app watches (with the settings revision) and applies by `reapply`. The display id is the lower-cased name.
- `Pairing`: in-memory window (10 min) and requests (`XXXX-XXXX` codes), 6 starts/min per address, 10 pending at most.
- `DisplayHub` / `DisplaySession`: one live session per display (a newer one replaces the older, close 4409); write queue with a 256 KiB
  limit; `H` every 2 s; key re-checked against the database every 2 s; ends on `ctx.closing` (1001). Display ids in the viewer registry are the plain display id.
  `DisplayHub.rekey(id, key)` sends `C {"rekey"}` and remembers the new key's (id, hash) in the session; the `S` frame that confirms it
  switches the hash the session re-checks (else retiring the old key would close the session as revoked). `MaskGuard` sits in front of
  aiohttp's frame reader (`install_mask_guard`, right after `prepare`): an unmasked client frame closes with 1002 (RFC 6455 5.1).
- Network checks (#310): `S` may carry `net {clock, gateway, dns: bool, link: str}` (client, every 5 min while connected, with the
  health keys); `displayws._clean_net` validates, `record_seen` stores it, `DisplayRow.public()` exposes `net`, the Displays page shows it while the display is connected.
- Clock check (#278): `S` carries `time` (epoch seconds); `DisplaySession._status` turns it into `clock_skew` (device minus server at receipt),
  stored in `displays.last_status`, exposed by `DisplayRow.public()`, gauge `ttywall_display_clock_skew_seconds{display}` (removed on disconnect),
  read by the `displays` plugin (`clock_warn`/`clock_crit`) and shown on the Displays page.
  #391: `S` may echo the last heartbeat (`hb {t, held}`); `displayws._round_trip` gives the round trip, half of it is taken off the receipt time;
  `clock_skew` is the offset of the shortest round trip among the session's last `CLOCK_SAMPLES` (8, at most `CLOCK_SAMPLE_AGE` 300 s old) samples, `rtt_ms` is stored in `last_status` (gauge `ttywall_display_rtt_seconds{display}`, MQTT sensors `rtt` in ms and `clock_source`, #427); no echo (older client) = the old behaviour. `net` may also carry
  `clock_source` / `clock_synced_ago` / `clock_offset_ms` (client `time_service()`, #543; positive offset = the display is behind), shown on the Displays page, MQTT sensors `clock_offset` (ms) and `clock_synced_ago` (s), gauges `ttywall_display_clock_offset_seconds` and `ttywall_display_clock_sync_age_seconds`.
- Health: `S` frames may carry `cpu_pct`, `load1`, `cores`, `mem_pct`, `disk_pct`, `host_uptime` (with `temp_c`, `throttled`);
  `displayws._clean_status` keeps only in-range numbers; `record_seen` stores them in `displays.last_status` and
  `DisplayRow.public()` exposes `health`. The `displays` plugin reads them through `plugins.displays.set_provider`
  (wired in `app.py`; plugins never see the settings store).
- Health object (#16): `S` may carry `health {...}` (docs/wire.md): `displayws._clean_health_extra` keeps a fixed set (`HEALTH_EXTRA_NUMBERS`,
  `HEALTH_EXTRA_TEXT`), `record_seen` stores it in `last_status["health"]`, `DisplayRow.public()` exposes `health_extra`; the `displays` plugin
  copies it into the facts' `displays` entries (+ `online`, `warn`, `crit` counts) for the widgets `health` and `summary`; gauges `ttywall_display_*`
  (`viewers.HEALTH_GAUGES`) and MQTT `health_*` sensors (`control.mqtt.HEALTH_SENSORS`).
- Routes: admin `GET/POST /displays`, `GET/PATCH/DELETE /displays/{id}`, `POST/DELETE /displays/{id}/key`, `POST /displays/{id}/command`,
  `GET /pairing/requests`, `POST /pairing/window`, `POST /pairing/requests/{id}/approve|deny`; device (`@public`) `POST /pair/start`,
  `POST /pair/poll`, `GET /display/ws`; `@public_open` `GET /client/{install.sh,ttywall-tty,SHA256SUMS}`.
- `DELETE /displays/{id}` closes the session, then drops the display's runtime state and provenance (`Store.forget_display`) and
  every metric series labelled with it (`ViewerRegistry.forget_metrics`, which detaches a viewer still attached). A display that is
  only missing from a reloaded config keeps its state for `PRUNE_GRACE` (1 h, `ViewerRegistry.prune_unknown_displays`); the time it
  was first missing is kept in the runtime state (`display_missing`), so the grace survives a restart. A display settings object that
  is switched off (`Config.disabled_displays`) keeps its state; its metric series are dropped.
- TLS: `ensure_certificate(data_dir, cert_file, key_file)` makes an ECDSA P-256 certificate (10 years) in `<data>/tls/` once;
  `TlsMaterial.pin` is `sha256:<hex of DER>`. The listener is `server.https.listen` (default 8443, `""` disables). Displays over plain HTTP are
  refused unless `general.allow_plaintext_displays` or a trusted proxy says `X-Forwarded-Proto: https`.
- Planned certificate change (3.7, #74): `tls.stage(data_dir, cert_pem=None, key_pem=None)` writes `<data>/tls/next.{crt,key}`
  (generated, or the given pair after a load check), `staged()`, `discard()`, `promote()` (current files to `previous.*`, staged to
  `server.*`), `in_data_dir(material, data_dir)`, `resume_staged()` at start. `DisplayHub.announce_pin(pin)` sends `C {"pin"}` to every
  session and at each attach until cleared (`announced_to` = display ids told). API `GET /tls`, `POST|DELETE /tls/next`,
  `POST /tls/activate` (admin, audited; reloads `WebContext.tls_context` in place; 409 `managed_by_env` for a
  `TTYWALL_TLS_CERT_FILE` certificate). `system_doc()["tls_next"]` = `{fingerprint_sha256, pin, self_signed, not_after, announced_to, confirmed_by (displays whose `S` `pins` list the staged pin, #251), connected}` or None. `GET /tls` `current` also has `not_after`, `expires_in_days`, `managed_by_env`. Settings > Display connection has the buttons (`static/tls.js`: stage generated or own PEM, discard, activate with a list of displays not yet told/confirmed); `pages.warnings` warns `TLS_EXPIRY_WARN_DAYS` (60) days before the served certificate expires.
  A staged (not yet active) certificate is not part of backups.
- `clientpack.build_installer(client_dir, version)` fills `client/install/install.sh.in` (`@@FILE name@@`, `@@VERSION@@`); the client files
  are found in `$TTYWALL_CLIENT_DIR`, else the repository `client/`, else `/app/client`.

## 7. control/http.py (owner: http agent)

```python
async def start_http(config, store, registry, metrics, *, ready=None, alive=None,
                     web_ctx: ttywall.web.context.WebContext | None = None) -> aiohttp.web.AppRunner: ...
def make_app(...same...) -> aiohttp.web.Application
```

- Unauthenticated, always: `GET /livez` (200 `ok` while the core loops run; 503 with a reason from the optional
  `alive` callback), `GET /readyz` (200 once the config is loaded and SSH listens; sources in their startup grace
  never hold it back), `GET /metrics` (`metrics.exposition()` as `text/plain; version=0.0.4`). With a web context it adds `ttywall_config_revision`, `ttywall_secrets_undecryptable`, `ttywall_pairing_requests`, `ttywall_auth_failures_total{kind=login|password|token|display_key|metrics_token}` (`AuthService.failures`) and `ttywall_backup_last_success_timestamp_seconds` (newest manual or scheduled backup file; absent without one). If `TTYWALL_METRICS_TOKEN`, `TTYWALL_METRICS_TOKEN_FILE`, `general.metrics_token_file` (bootstrap file; checked in this order) or the secret `metrics_token` (Settings > API tokens) is set (an unreadable file also keeps it closed), `/metrics` answers 401 unless `Authorization: Bearer <token>` matches (a token that cannot be decrypted keeps it closed; the web API accepts 16-512 printable characters without spaces); `/livez` and `/readyz` are always open.
- `build_state(config, store, registry)` is the document of `/api/v1/state` (`{version, now, starting_sources,
  counts, muted_until, flashing_enabled, sources, problems, displays}`); no secrets, no config echo.
- With `web_ctx` the web interface and `/api/v1` are mounted (section 12). Without it nothing else is served.
  `GET /api/state` is an alias of `/api/v1/state` for one release and requires a sign-in or token.
- Listen address from `config.http_host/http_port`. Request bodies are limited to 1 MiB.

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
- Scheduler per instance: refuse a secret given in clear, then
  `plugins.base.validate_options(cls, raw)` (on failure log, set source `failed` with
  `describe_invalid(e)`: path + rule (+ unknown option names), never a value; do not start). `store.register_source(id, interval,
  widgets=plugin.widgets)`. Build a `Context` whose `publish` runs the rules
  then `store.publish`. Run `plugin.run(ctx)`; on `AuthError`: `store.set_source_status(id,
  AUTH_FAILED, last_error=str(e))` and **sleep 15 min** (no fast retry) before
  trying again (`Scheduler.retry_now(id)` ends this wait and the back-off wait; the only caller is a passing Test
  of the saved configuration); any other exception: `FAILED` with the exception *type and a
  redacted message*, exponential back-off 1 s, 2 s, ... capped at 5 min (reset
  after a run that published successfully for 60 s). `CancelledError` always
  propagates. A `run()` that returns normally is restarted after `interval`.
- A 5 s task calls `store.sweep_stale()` (or the app's 1 Hz `store.tick()` does).
- Interval = entry `interval` or `Plugin.default_interval`.
- Metrics: `ttywall_source_up{source}`, `ttywall_source_last_success_timestamp_seconds{source}`,
  `ttywall_plugin_errors_total{source,kind}`.
- Plugin instance: `registry.get(cfg.type)()` (no-arg constructor), one per entry.

## 10. Plugins (clock, selftest, ... other agents)

- Subclass `plugins.base.Plugin`; set `name`, `config_schema` (JSON Schema of the plugin's
  OWN options, `additionalProperties: false`), `secrets`, `default_interval`, `widgets`.
- `plugins.base.RUNTIME_OPTIONS` (`id`, `type`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`) are owned
  by the runtime; `plugin_options(cls, raw)` removes them and the `<secret>_file`/`_env` (and `<option>_file`/`_env`)
  references, `validate_options(cls, raw)` checks the runtime options and then `config_schema` on the rest. Used by
  the scheduler and by the settings store on every write (`snapshot._refuse_clear_secrets`; unknown types pass
  there and fail at start). `plugin-check` fails a schema that declares a runtime option or a secret reference.
- Class names the registry expects (`BUILTIN_PLUGINS` in `plugins/base.py`):
  `clock.ClockPlugin`, `selftest.SelfTestPlugin`, `kubernetes.KubernetesPlugin`,
  `talos.TalosPlugin`, `icinga.IcingaPlugin`, `librenms.LibreNMSPlugin`,
  `unifi.UnifiPlugin`, `tailscale.TailscalePlugin`, `homeassistant.HomeAssistantPlugin`,
  `alerts.AlertsPlugin`, `promql.PromqlPlugin`, `http_json.HttpJsonPlugin`.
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

### 10.1 Source plugins built in S1

- `plugins/homeassistant.py` (`HomeAssistantPlugin`) and `plugins/kubernetes.py` (`KubernetesPlugin`); shared drawing
  helpers (table, spark, bar, `ProblemsWidget`) in `plugins/_common.py` (built-ins only; imports only `plugin_api`).
  Both are streams (`run`) with their own keep-alive (`ctx.set_status("fresh")` every half interval while healthy),
  coalesced publishing (at most 4 snapshots/s) and a constructor `now=` clock for tests.
- Facts layout read by their widgets: Home Assistant `entity/<entity_id>/<field>`, `weather/<id>/<daily|hourly>/<n>/<field>`,
  `energy/<name>`; Kubernetes `node/<name>/<field>`, `nodes/*`, `pods/*`, `workloads/*`, `workload/<Kind>/<ns>/<name>/<field>`.
- Kubernetes keeps at most three watches (nodes, pods, deployments) because `ctx.http()` allows 4 connections; other
  kinds are listed every `poll_interval`. `ca_file` is passed to `ctx.http(ca_file=...)` (in-cluster CA, kubeconfig CA).
  Kubeconfig `certificate-authority-data`, `client-certificate-data` and `client-key-data` are written to private temporary files (0700 dir, 0600 files) for the run; a pasted kubeconfig is the secret `kubeconfig_data` and may not reference files. `kubeconfig` parsing imports
  PyYAML lazily (already a dependency); YAML errors are reported by line only (never quoting the file). A kind the API
  server answers 404 for (group not served) is logged once, treated as empty and re-checked every `resync`.
  `cron_period(schedule)` is the LONGEST gap between runs (weekday jobs: 3 days), `CRON_TZ=` ignored, cached.
- Plugin documentation and tooling: `docs/plugins.md`, `docs/plugins/<name>.md` (option tables generated from
  `config_schema` by `scripts/plugin-check --write-docs`), `examples/plugin-template/`, `AGENTS.md`.
- Test support: `tests/plugins/harness.py` (`Harness`, `check_golden`, `view_of`), fakes `tests/plugins/fakes/ha.py`
  and `k8s.py` (record violations: any non-read request), fixtures `tests/plugins/fixtures/*.json` (synthetic).

### 10.2 Source plugins built in S2

- `plugins/icinga.py` (`IcingaPlugin`, `run`: REST resync every `resync` s + `POST /v1/events` stream, opened before
  each resync; stream lost > 60 s -> `set_status("stale")`), `plugins/unifi.py` (`UnifiPlugin`, `run`: per-endpoint
  rates, at most 2 requests in flight, transport failures tolerated for `unreachable_after` s, TLS/fingerprint
  mismatches never), `plugins/librenms.py` (`LibreNMSPlugin`, `poll`; `timezone` option for its zone-less times),
  `plugins/tailscale.py` (`TailscalePlugin`, `poll`; OAuth token cached in the instance, refreshed 120 s before
  expiry and once after a 401; with `socket_path` instead `plugins/_tailscaled.py`: `GET` only, path allow-list
  `LOCALAPI_PATHS`, on a `tailscaled` Unix socket, with a session of its own), `plugins/talos.py` (`TalosPlugin`, `poll`; `asyncio.create_subprocess_exec` of
  `talosctl ... get <resource> -o json`, `check_argv` allow-list of 7 resources before every exec, `binary` limited
  to `talosctl` or `/.../talosctl`, `etcdmembers` read per node that runs etcd). Entry points in `pyproject.toml`.
- Test support: `tests/plugins/fakes/base.py` (`FakeBase`: request log, `violations` via `allowed(method, path)`,
  in-flight counter, optional TLS with `self_signed`), `tests/plugins/s2_helpers.py` (`scheduled()` runs one source
  through the real Scheduler/Store; `Clock`, `OffsetClock`); `tests/plugins/test_s2_web.py` adds each S2 type through
  the M10 web API.

## 11. settings/ and plugin_api (M6)

The contracts M7 (web), M8 (display API) and S1 (source plugins) build on. Change them only deliberately;
`tests/plugin_api/` pins the plugin side, `tests/settings/` the store side.

### 11.1 Plugin API (`ttywall.plugin_api`, API_VERSION = (1, 9))

```python
# The ONLY module plugins import from. __all__ (pinned by tests/plugin_api/test_contract.py):
#   API_VERSION, Plugin, Context, Snapshot, Item, Severity, AuthError, SourceView, Canvas, TermProfile, Column,
#   big_number, big_size, fit_scale (1.1: big block digits, render/bignum.py),
#   PixelCanvas (1.3: vector drawing flushed to cells, render/raster.py)
#   CATEGORIES, Plugin.category / summary / keywords (1.5: source picker metadata, section 11.1a)
#   Context.load_state / save_state (1.7: a source keeps a small JSON value across restarts, in the runtime state under "plugins")
#   Series, Snapshot.series, SourceView.series, PixelEnv.colours / role (1.8: bounded time series next to items and facts, section 23)
#   Plugin.requires_when (1.9: program -> {field, pattern}, section 11.1a)
#   Plugin.frames / Plugin.check_config (1.4: camera pictures, extra option check; see section 17)
#   Plugin.check_config(options, *, interval) (1.11: the poll interval in seconds, passed only to a check_config that declares `interval` or **kwargs)
class Plugin:
    api: int | None = None      # SET IT: api = 1. Undeclared = assumed 1 (warning), never "whatever is current",
                                # so a future major bump refuses old plugins instead of running them under a new contract.
    name: str; title: str = ""; default_interval: float = 30.0
    config_schema: Mapping       # JSON Schema of the instance's non-secret options (also the web form, M10)
    secrets: Mapping[str, str]   # secret option name -> label. A secret given IN CLEAR in the config (e.g. "password: x")
                                 # is refused: by the store on every write (ConfigError, nothing stored) and by the
                                 # scheduler (source "failed", message names the option only).
    widgets: Mapping[str, factory(options) -> Widget]
    async def poll(ctx) -> Snapshot | collect(ctx) -> AsyncIterator[Snapshot] | run(ctx) -> None
    async def test(ctx) -> str   # optional; NotImplementedError = no Test button
class Context:
    id: str; interval: float; logger: logging.Logger
    config: Mapping              # read-only (MappingProxyType)
    secret(name, *, required=False) -> str | None
        # "<name>_file"/"<name>_env" of the instance first, else the encrypted store. Undecryptable stored value
        # -> AuthError("secret 'x' needs re-entry") -> source auth_failed. Missing + required -> ConfigError -> failed.
    value(name, default=None)    # non-secret option, literal or _file/_env
    http(**options)              # shared aiohttp session of the source; never close it
    publish(snapshot); set_status(state: SourceState | "fresh"|"stale"|"failed"|"auth_failed", error=None)
# Loading: PluginRegistry.register refuses another major -> registry.refused[type] = reason (log + web UI, M7),
#   registry.get(type) raises KeyError(reason); the source shows "failed", everything else runs.
```

### 11.1a Source picker metadata (plugin API 1.5)

`Plugin.category` (a key of `plugin_api.CATEGORIES`; empty or unknown = `generic`), `Plugin.summary` (one line,
at most 100 characters) and `Plugin.keywords` (tuple of search words). `GET /api/v1/plugin-types` and the Sources
page carry, per type, `category`, `category_label`, `summary`, `keywords` and `external` (true for a plugin that is
not built in). Refused types are listed in `refused` (type -> reason). `scripts/plugin-check` fails a missing or
unknown category and a missing or over-long summary.

Groups (#795, plugin API 1.14): `CATEGORIES` is ordered as the menu; `plugins.base.CATEGORY_HEADINGS` (internal) puts
each key under one heading. `GET /api/v1/plugin-types` adds `category_heading` and `category_order` (position in
`CATEGORIES`); the picker, the category filter of the sources table and the index in `docs/plugins.md` use the same
groups. Every built-in type names a category and no group but `builtin` holds more than 14
(`tests/plugins/test_categories.py`). The picker is `web/static/sourcepicker.js`; "recently used"
types are kept in the browser (`localStorage`, key `ttywall.recentSources`).

Full-screen pages (#796, plugin API 1.15): `Plugin.page_scenes` (tuple of `graphics.scene` names).
`GET /api/v1/plugin-types` adds `page_scenes: [{scene, name, text}]` (names and lines from
`core/pagescenes.py` `SCENE_INFO`; unknown scene names are left out). The picker and the form of a new source show
`static/preview-<scene>.webp` (relative URL, so it works under the ingress path; requested only when shown).

### 11.1b Required programs (plugin API 1.6)

`Plugin.requires`: tuple of program names outside ttywall (`("talosctl",)`; `talos` and `camera` (ffmpeg, RTSP only) declare it).
`GET /api/v1/plugin-types` adds `requires: [{name, present}]`, `present` from `shutil.which` on the server. The picker shows a
"needs <program>" badge for a missing one and the add/edit form a note; the type can still be added. `scripts/plugin-check`
validates the attribute. Additive: plugins without it are unchanged.
Plugin API 1.9 adds `Plugin.requires_when` (program -> `{field, pattern}`) and `when: {field, pattern}|null` on each `requires`
entry: the badge reads "needs <program> for some options" and the form note shows only while the field's value matches the
pattern (JavaScript `RegExp`, case-insensitive; the pattern is kept simple so Python `re` agrees).

### 11.2 Settings store (`ttywall.settings`, stdlib sqlite3, no ORM)

```python
SettingsStore.open(ProcessSettings(data_dir=...), env=None) -> SettingsStore   # data_dir None = in memory
    # raises StoreUnusable (SchemaTooNew is a subclass; corrupt file, unwritable dir) / MasterKeyError: printable
app.open_settings(config_path, data_dir) -> (store, Config)   # process settings -> store -> state.json -> bootstrap -> snapshot
app.run(config, config_path, settings)

# Revisions and change notification
.revision                       # int; bumped by every committed configuration change (also by other processes)
.on_change(cb(rev))             # same-process writers only, called synchronously in the WRITER's thread.
                                # The server also polls .revision every 2 s (WATCH_INTERVAL), so a write from the
                                # web (M7) or the CLI is applied through app.apply_config without extra wiring.
.history(limit=20) -> [{revision, at, actor, summary}]   # snapshot column = export(placeholders=False), no secrets
.audit(actor, action, target=None, address=None)          # trimmed to 90 days

# Sections (one JSON row each): general, problems, mqtt, rules   (store.SECTIONS)
#   adding one (M7 "auth", M12 "backup", ...) = add it to config.CONFIG_SCHEMA and store.SECTIONS.
.get_section(name) -> (doc, origin) | None ; .sections()
.set_section(name, doc, *, actor) -> rev ; .delete_section(name, *, actor) -> rev

# Objects (one row each, doc in the bootstrap file's shape): kinds plugins, pages, display_configs
#   (display_configs = YAML "displays": pages/rotate per display name; device identity and API key hashes live in
#   the `displays` table since M8)
.list_objects(kind, *, only_enabled=False) -> [ObjectRow(kind, id, doc, origin, enabled, position, .locked)]
.get_object(kind, id) -> ObjectRow | None
.put_object(kind, id, doc, *, enabled=True, actor) -> rev ; .delete_object(kind, id, *, actor) -> rev
.validate_section(name, doc) / .validate_object(kind, id, doc)   # static, for form pre-checks (raise ConfigError)
.plugin_class(type) -> class | None; .plugin_secret_names(type)   # registry: use_plugin_registry(), else built-ins + entry points
# plugin objects: a known type's options are validated against its config_schema on every write (validate_options)

# Every write: validate -> (in ONE write transaction) lock check -> write -> whole-configuration check
# (build_snapshot) -> revision + history -> commit -> on_change. Errors: ConfigError (invalid; nothing written),
# LockedError (origin "file": the web UI shows it greyed out, "managed by the configuration file"), KeyError (missing).

# Origins: "file" objects come only from import_bootstrap (start, SIGHUP and a change of the file on disk); they win over "ui" objects of the same id
# (ImportReport.overridden, logged) and disappear when the file stops declaring them. "ui" objects are never
# touched by the file. A missing/unreadable bootstrap file at start is an error (never wipes file objects).
.import_bootstrap(data, *, actor="file") -> ImportReport(added, updated, removed, overridden, skipped)
.import_document(data, *, replace=False, actor) -> ImportReport   # CLI/web import as "ui"; locked ones -> skipped
.export(*, placeholders=True) -> dict   # bootstrap shape; each stored secret -> "<name>_file: /secrets/<owner>/<name>"
.snapshot() -> Config                   # consistent read transaction; Config.revision, Config.secret_lookup(kind, owner)

# Secrets (AES-256-GCM, random nonce, AAD = kind/owner/name). kind: plugins|pages|display_configs (owner = object id,
# must exist) or settings (owner = a section name). Names: [A-Za-z0-9_]+. Values never in logs/API/history/export.
.set_secret(kind, owner, name, value, *, actor) -> rev   # a change restarts that plugin instance (PluginConfig.secret_rev)
.delete_secret(kind, owner, name, *, actor) -> rev       # KeyError if not set
.get_secret(kind, owner, name) -> str | None             # runtime only; raises NeedsReentry. NEVER call it for an API answer
.secret_info(kind=None, owner=None) -> [{"kind","owner","name","set": True,"updated","needs_reentry"}]  # what APIs show
.secret_lookup(kind, owner) -> lookup(config, name)      # <name>_file / <name>_env win, then the stored value
.rekey(new_box, *, drop_undecryptable=False) -> rev      # no CLI yet ("ttywall secrets rekey", 3.9)
.plugin_secret_names(type) ; .use_plugin_registry(reg)   # the server passes its registry (incl. TTYWALL_PLUGIN_DIRS)
.box.key_id / .box.source ("env"|"file"|"generated"|"memory")   # safe to show; never the key

# Runtime state (was state.json): Store(runtime=settings) calls these on every ack/mute/display change.
.runtime_read() -> dict | None ; .runtime_write(dict) ; .import_state_json(path) -> bool   # once; -> *.imported

# Raw access for the M7/M8 tables (created by migration 1): users, identities, sessions, api_tokens (web/auth.py),
#   viewer_keys, displays, pairing (transport/pairing.py, displayws.py); columns in settings/db.py
.db.query(sql, params) / .db.one(...) / .db.execute(...)   # thread-safe (one connection behind an RLock)
.db.transaction()   # BEGIN IMMEDIATE, re-entrant;  .db.read(): consistent multi-query read
# Threading: every call is short and synchronous. Calling from the event loop is acceptable for single small
# writes; a handler doing several, or anything heavy (backup), uses `await asyncio.to_thread(...)`.
# Schema changes: append a step to db.MIGRATIONS (never edit a released one); a newer DB refuses to open.
```

### 11.3 Process settings (`settings/process.py`, never in the database or the web UI)

```python
process_settings(bootstrap_data, config_path, env=None, data_dir_flag=None) -> ProcessSettings(
    data_dir,            # --data-dir, $TTYWALL_DATA_DIR, dir of server.state_file, /data if writable, else None (memory)
    config_path, server, # the file's server: block (+ TTYWALL_HTTP_LISTEN)
    plugin_dirs,         # plugin_dirs: + $TTYWALL_PLUGIN_DIRS
    readonly,            # $TTYWALL_CONFIG_READONLY (the web interface answers 409 managed_by_file on every configuration write, M10)
    legacy_state_file,   # server.state_file (imported once)
    https_listen,        # $TTYWALL_HTTPS_LISTEN else server.https.listen; None = unset, "" = disabled   (M8)
    tls_cert_file, tls_key_file,   # $TTYWALL_TLS_CERT_FILE / _KEY_FILE                                     (M8)
    trusted_proxies,     # $TTYWALL_TRUSTED_PROXIES (comma/space list) else server.trusted_proxies          (M7)
    admin_password, admin_password_file,   # $TTYWALL_ADMIN_PASSWORD (repr hidden) / _FILE                  (M7)
    allowed_hosts,       # $TTYWALL_ALLOWED_HOSTS: names the default login accepts besides IP literals/localhost (M10)
    ha_mode)             # $TTYWALL_HA_MODE auto|true|false                                                  (M9)
# Master key: $TTYWALL_SECRET_KEY / $TTYWALL_SECRET_KEY_FILE (hex, base64 or a passphrase -> scrypt),
#   else <data dir>/secret.key (0600, generated). ttywall.db is 0600 (WAL/SHM inherit it).
```

### 11.4 CLI

Operator commands (M10, `admin_cli.py`): `ttywall users add|list|reset-password` and `ttywall secrets rekey` (see CLAUDE.md "Commands").

`ttywall config [--data-dir D] get [path] | set path value|@file|- | delete path [--force] | import FILE [--replace] |
export [--no-placeholders] | history | secret set|delete path name | secret list`. Paths: a section name or
`plugins/<id>`, `pages/<id>`, `displays/<id>`. Secret values come from stdin, `--from-env VAR` or `--from-file F`,
never argv, and are never printed (a note says when a `*_file`/`*_env` key shadows the stored value). Exit codes:
0 ok, 1 not found, 2 invalid input / unusable store, 3 locked by the configuration file.

## 12. web/ (M7): web interface, authentication, `/api/v1`

Package `ttywall.web`, mounted by `control.http.make_app(web_ctx=...)` through `web.app.mount_web(app, ctx)`.
`app.run` builds the `WebContext` (settings store, `AuthService`, controller, live config getter, viewer registry,
plugin registry) and runs `AuthService.bootstrap()` before anything listens.

| Module | Content |
|---|---|
| `passwords.py` | scrypt (N=2^15, r=8, p=1, 16-byte salt) as `scrypt$N$r$p$salt$hash`; `hash_password`, `verify_password` (constant time, same work for an unknown user), `needs_rehash`; minimum length 10 |
| `auth.py` | `AuthService` (first run, login, sessions, tokens, throttle, `client_ip`, `prefix`, `is_https`), decorators, middlewares, `ApiError`, `read_json`, `Principal`, `PRINCIPAL` request key |
| `context.py` | `WebContext`, keys `CTX`/`JINJA`, `visible()` (control characters -> visible symbols, ESC -> U+241B), `redact()` (documents shown by read-only views) |
| `api_auth.py` | `/auth/methods`, `/auth/login`, `/auth/logout`, `/auth/me`, `/auth/password` |
| `api_status.py` | `/state`, `/problems`, `/problems/ack`, `/mute` (POST, DELETE), `/events` (SSE) |
| `api_config.py` | read-only, admin: `/plugin-types`, `/plugins[/{id}]`, `/pages` (each page with `used_by`: a list of `{kind, id, detail}`, kind `dashboard` (its `pages:`), `display` (the pages it shows: its dashboard's, else its own list; a display with neither shows every page and is not listed), `key` (a custom key that goes to the page, on a dashboard or a display) or `schedule` (`set.page`); disabled objects count, detail ends in "(disabled)"; `[]` = used nowhere; computed by `api_layout.page_usage`, never stored), `/settings/{section}`, `/config/history`, `/audit`, `/users`, `/sessions`, `/system/info` (`plugins.origins`, `data_usage`), `/system/log` (last 200 log lines, redacted as written: `{lines}`) |
| `api_write.py` | M10 writes, admin (section 12.1) |
| `api_users.py` | admin: `PATCH/DELETE /users/{id}`, `PUT /users/{id}/password`, `DELETE /users/{id}/sessions`, `DELETE /sessions/{id}`, `GET/POST/DELETE /tokens`, `GET/POST/PATCH/DELETE /viewer-keys` (section 12.3) |
| `api_displays.py` | M8: displays, keys, command, pairing, display WebSocket, `/client/*` (section 6a). The text mirror is M10/M11 |
| `pages.py`, `templates/`, `static/` | server-rendered shell: `/` Overview, `/login`, `/password`, `/problems`, `/messages`, `/sources`, `/displays` (sub-tabs `#displays`, `#add`), `/pages` (sub-tabs `#pages`, `#dashboards`; `/dashboards`, `/displays?page=...` and the old hashes `/displays#pages`, `#dashboards` lead there), `/alerts` (sub-tabs `#flashing`, `#ack-mute`, `#overrides`, `#rules`), `/settings` (sections in groups, `#general`, `#display-defaults`, `#display-connection`, `#users`, `#sign-in`, `#tokens`, `#viewer-keys`, `#mqtt`, `#webhooks`, `#backup`, `#import-export`; a hash naming a field that moved opens its section; all chosen by the URL hash in `config.js`), `/users`, `/history`, `/about`; the top bar is `pages.NAV_GROUPS` (nine entries), the side menus are `pages.SIDE_MENUS` (#756); `static/app.js` (no framework), `app.css`, `logo.svg` |

**Authorisation model (what M8+ must reuse).** Every handler is DEFAULT-DENY: no marker = `admin`, pages included; only `/livez`, `/readyz`, `/metrics` (which checks its own optional bearer token), `/static/` and the router's own 404/405 go unchecked (`auth._unguarded`), so M8's `/client/*` needs `@public_open`.
Mark handlers with `@require("read"|"control"|"admin")`, `@public` (no principal, but answers 403 `setup_required` while
the first-run default password is unchanged: use it for `/pair/start`, `/pair/poll`, `/display/ws`, which then do
their own authentication) or `@public_open` (sign-in itself). `request[PRINCIPAL]` is the `Principal` (`name`, `role`,
`scopes`, `kind` session|token, `actor` for audit). Roles: admin = read+control+admin, viewer = read+control. API tokens
(`ttwa_...`, SHA-256 in `api_tokens`, scope read|control|admin, hierarchical: control includes read, admin includes both) work as `Authorization: Bearer`; created in Users > API tokens, `POST /tokens` or `ttywall tokens create` (section 12.3).
The middleware enforces, before the handler: sign-in (401), forced password change (403 `password_change_required`),
scope (403 `forbidden`), and for POST/PUT/PATCH/DELETE: cross-site check (`Sec-Fetch-Site`, else `Origin` vs host; 403
`cross_site`) and, for cookie sessions, the `X-CSRF-Token` header (403 `csrf`). Bearer-token requests carry no cookie and
skip only the CSRF token. Errors are `{"error": {"code", "message"}}`; a refused value adds `field` (also `POST /plugins` `id`/`type`, `PUT /settings/general` `timezone`/`metrics_token`, `PUT /settings/mqtt` `username`, `POST /users` `name`/`role`/`password`; `POST`/`PUT /plugins` and `POST /plugins/{id}/choices` name the refused option (`interval`, or a path such as `auth.user`; the form marks `f-<option>`); `PUT /settings/problems` and `PUT /settings/rules` the path inside the section (`ack_ttl`, `flash.crit`; for rules `<index>.<path>` such as `0.cap` or `0.match.source`); `PUT /pages|dashboards|themes|schedules/{id}` the path inside the object (`boxes.2.options.title`, `boxes.2.at`: the page editor selects the box and marks its input in the Advanced table); forms mark and focus the input; `PUT /displays/{id}/assignment`: the name of the setting, a dotted path such as `fps` or `keyboard.idle`; the settings dialog marks the section from it). Write JSON-only handlers with
`body = await read_json(request)` (415/400 on anything else) and audit with `ctx.settings.audit(p.actor, action, target,
ctx.auth.client_ip(request))`. Pages are one level below the root and use only relative URLs (path prefix, ingress).
`ctx.readonly` is `TTYWALL_CONFIG_READONLY`; write routes (M10) answer 409 `managed_by_file` for it and for `locked` objects.

**12.3 Users, tokens, viewer keys (`api_users.py`).** All admin scope, audited (`user_role_changed`, `user_disabled`, `user_enabled`,
`user_deleted`, `password_reset`, `session_revoked`, `sessions_revoked`, `token_created`, `token_revoked`, `viewer_key_added`,
`viewer_key_removed`; actor `token:<name>` for a token). Rules: `PATCH /users/{id}` `{role?, disabled?}` and `DELETE` refuse your own
account (409 `self`) and the last active administrator (409 `last_admin`; a disabled admin does not count); a role change or disable
ends the user's sessions; `PUT /users/{id}/password` `{password}` sets `must_change` and ends the sessions (for your own account it
does not force a change); deleting a user deletes its sessions and tokens. `GET /sessions` entries carry `user_id`; `DELETE
/sessions/{id}` takes the 12-character id shown there. Tokens: `POST /tokens` `{name, scope, expires_days?}` answers 201 with `token`
(`ttwa_<id>_<random>`) once and `Cache-Control: no-store`; only its SHA-256 is stored; `GET /tokens` lists id, name, prefix
(`ttwa_<id>_`), scope, created, last_used, expires, owner. A token with scope `read` can change nothing (middleware, 403
`forbidden`); managing tokens, users and keys needs `admin`. A token created by a user never has more than that user's
role allows now (a viewer's caps it at read+control) and stops working while the user is disabled; tokens from the CLI
have no owner. CLI: `ttywall tokens create <name> [--scope S] [--expires-days N]` (prints
the token once), `list`, `revoke <id|name>`. Viewer keys: `POST /viewer-keys` `{name, public_key, keyboard?}` (validated with asyncssh, answers the
fingerprint; `keyboard` off|navigate|operate, default off), `PATCH /viewer-keys/{id}` `{keyboard}` (only that field; 422
otherwise), `GET` returns the mode and never the key text. The "Users and access" tab of Settings (`templates/settings.html`, `static/users.js`; `/users` redirects there) uses these routes.

**First run (14.2).** `AuthService.bootstrap()`: no user -> `admin` (password from `TTYWALL_ADMIN_PASSWORD[_FILE]`, else
`admin` with `must_change` and the `meta.default_admin_pending` row). While pending (`auth.setup_pending`): the login page
and `/auth/methods` show the default, the session can only change its password, tokens are refused, `@public` routes answer
403, and every start logs a warning. A password change deletes all sessions of the user and issues a fresh one.
Sessions: `sessions.id_hash` = SHA-256 of the cookie value, idle 7 d, absolute 30 d by default, set
with `general.session_idle_days` / `general.session_absolute_days` (Settings > Sign-in; `Config.session_idle_timeout` /
`session_absolute_timeout` in seconds, read by `AuthService.idle_timeout` / `absolute_timeout` through `timeouts_getter`;
a lower value also shortens existing sessions at their next use); the CSRF token is derived from the session id (never stored).
Throttle: per user name and per address, delay 2^(n-3) s up to 30 s, answered 429 `throttled` + `Retry-After`; an attempt is counted before its (off-loop) scrypt check so parallel guesses are throttled too, and at most `HASH_CONCURRENCY` (2) scrypt calls run at once.
Long-lived handlers (`/events`, M8's display WebSocket) must end when `ctx.closing` (an `asyncio.Event`, set by `app.on_shutdown`) is set, else a server stop waits `shutdown_timeout` (5 s in `start_http`) for each; `/events` also re-checks the principal each round and ends on logout, password change, revoke or expiry.
Trusted proxies (`ProcessSettings.trusted_proxies`) decide whether `X-Forwarded-For/-Proto/-Host/-Prefix` and
`X-Ingress-Path` are believed.

### 12.1 Configuration writes (M10, `web/api_write.py`)

All admin-only, CSRF-protected, audited; each write goes through the settings store (validated, one transaction, history) and then
`await ctx.reapply("web")` (set by `app.run`; `None` in tests) so the running parts change at once. Rules that hold for ALL of them:
`ctx.readonly` (`TTYWALL_CONFIG_READONLY`) and objects/sections of origin `file` answer 409 `managed_by_file` (message says why);
invalid input is 422 `invalid` (messages never quote a value); a secret is write-only (`secrets: {name: value}`, blank keeps the stored value,
`DELETE .../secrets/{name}` clears it) and never appears in an answer, history, audit or export.

| Route | Purpose |
|---|---|
| `POST /plugins` `{id, type, config, secrets, enabled}`; `PUT /plugins/{id}` `{config, secrets, enabled}`; `PATCH /plugins/{id}` `{enabled}`; `DELETE /plugins/{id}[?remove_boxes=1]`; `GET /plugins/{id}/references` | sources; `config` holds the runtime options (`interval`, `verify`, `ca_file`, `fingerprint`, `timeout`) and the type's own options; `<x>_file`/`<x>_env` references of the stored document survive an edit, but the web interface cannot add or change one (422: references belong in the bootstrap file, 3.9; `ca_file` and other declared options are not references); secrets and URL credentials in `config` are refused; `enabled` must be a boolean. **Delete** (409 `in_use` with `error.references` when pages, dashboards, rules or alert overrides still use the source; `remove_boxes=1`, admin only, first removes the page boxes that name the source (a box on a page managed by the file is not `removable`, so `can_remove_boxes` is false), in one transaction, one history revision ("... and N page boxes that used it") and one audit entry; a page left without boxes stays; rules, per-source alert overrides, graphics sources and camera entries are never removed for you (they carry the user's alert policy or a whole page's picture: dropping them silently would change more than the boxes the dialog names; the dialog says to edit them), they still answer 409 and then nothing changes; a page managed by the file answers 409 `managed_by_file`; the answer is `{deleted, removed_boxes}`); `GET /plugins/{id}/references` answers (`{references, boxes, can_remove_boxes}`; each reference has `kind`, `id`, `box_index`, `widget`, `text`, `link` (relative to the application root, without a leading slash, so that it stays inside a path prefix such as Home Assistant ingress; a page link is `pages?page=<id>&box=<n>#pages`, which opens that page in the editor) and `removable`). A source id is held by page boxes (`<source>.<widget>`, and the sources named in a `value` box's options), page graphics (`graphics.source`, the default ADS-B source, camera entries), user rules and alert overrides; dashboards count through their pages. Schedules, MQTT entities and display settings hold no source id. `GET /system/info` has `missing_sources`: boxes and graphics settings that name a source that does not exist (left by `--force`, a file that went away); Settings > About and log lists them with links, the page editor marks such a box red ("source deleted") and the rendered box says `source "x" does not exist (or is disabled)`; `/readyz` is unaffected |
| `PUT/DELETE /plugins/{id}/secrets/{name}` | set (`{"value"}`) / clear one secret |
| `PUT /plugins/{id}` `{..., secret_moves: {new name: old name or null}}` (#567) | for an option with `x-ttywall.row_secret` `{prefix, first}` (calendar `calendars`: `url2`..`url6`): the stored secrets of rows the form reordered or removed are moved (all read first, then written; `null` deletes; an undecryptable one moves as nothing); typed `secrets` in the same request win; other names 422. `POST /plugins/{id}/test` and `/choices` accept the same map and read the stored values where the save would put them. `_file`/`_env` references stay with their position |
| `POST /plugin-types/{type}/contexts` `{text}` or `{id}` | admin; for types with `context_secret` (kubernetes, talos): `{contexts: [names], current}` of the pasted file (or of the stored secret of source `id`); names only, 422 with a message that never quotes the file; 404 for a type without contexts. Multi-line secrets (`secrets_multiline` in `/plugin-types`) may be 64 KiB, others 8 KiB; saving one runs the plugin's `check_secret` (422 `<name>: <reason>`), and so does a `PUT` that changes the options of a source whose multi-line secret is stored (another context must still work with the stored file) |
| `POST /plugins/{id}/test` | runs the plugin's `test()` once (20 s): the stored configuration, or the form's unsaved `{type, config, secrets}`; `{ok, message}` (redacted; `supported: false` when the type has no test). Stored secrets are used only when the id names a stored source of the same type; no stored source and no `config` is 400. A passing Test of the **saved** configuration of an enabled source (no form, or a form that a save would not change: no typed secret, no moved row) ends the running source's wait after `auth_failed` or a failure, so it retries at once: `retrying: true`, and the message says so. A failed Test or unsaved changes leave it alone |
| `POST /plugins/{id}/choices` `{type, field, config, secrets}` | admin; the plugin's read-only list for a form field (like Test: the stored source, or the unsaved form with typed secrets used for this call only; 20 s). `field` must be named by a `config_schema` property's `x-ttywall.choices`, else 404. Answers `{choices: [{value, label, detail, group, facets: {name: [values]}}], truncated}` (at most 5000, text only, printable); a failure is 502 `upstream` with a redacted message. `/plugin-types` has `has_choices`. Plugin side: `async def choices(self, ctx, field)` (docs/plugins.md) |
| `PUT/DELETE /settings/{general,problems,rules,mqtt}` `{settings, secrets}`; `PATCH /settings/general` `{settings, secrets}` (#757: only the keys given change, `null` or `""` removes one; several web forms share the section, so they use this; no empty section is left when nothing is stored and it has no secret); `DELETE /settings/mqtt/secrets/{name}`; `POST /settings/mqtt/test` (connect once with the form); `GET /settings/mqtt/status` `{state, connected, last_error}` | sections (`mqtt` accepts the secrets `password`, `username`; `general.timezone` must be a name in `zoneinfo.available_timezones()`, else 422; `POST /config/import` checks it too. The zone in use: `general.timezone`, else the file's `server.timezone` / top-level `timezone`, else `TZ` when it is an IANA name, else UTC (`config.fallback_timezone`); displays, schedules and scheduled backups share it) |
| `PUT /flashing` `{on}` | master flash switch now (scope `control`); stored default is `problems.flashing` |
| `PUT /displays/{id}/assignment` `{pages, rotate}` | the `displays.<id>` settings object; `GET /displays/{id}/screen` (scope `read`) text mirror: `{connected, cols, rows, page, lines: [[[text, fg, bg, bold], ...], ...]}` from the viewer's last frame; `camera: {name, seconds_left, until}` (`until` = `HH:MM` in the server's zone; both null for a command without an end; `camera` null when none) while a camera command is active |
| `GET /config/export` | YAML; secrets as `<name>_file: /secrets/<owner>/<name>` placeholders, other `_file`/`_env` references omitted (listed in a header comment) |
| `POST /config/import` | JSON `{yaml, dry_run, replace}` or raw YAML with `?dry_run=1&replace=1`; placeholders are dropped and returned in `reenter_secrets`; any other `<x>_file`/`<x>_env` reference that differs from the stored one is refused (422); `dry_run` rolls back and returns a unified `diff`; `skipped_managed_by_file` lists locked objects |
| `GET /config/history/{rev}`; `POST /config/history/{rev}/revert` `{dry_run}` | revision snapshot (redacted) / restore it (`SettingsStore.revert`: `import_document(snapshot, replace=True)`; disabled sources keep `enabled: false` in exports and snapshots) |

Plugin documents of `/plugins` add `options` (editable, URLs without credentials), `secret_refs`, `secrets_missing` (declared secrets neither stored nor
referenced: "needs entry"; empty once any one of the type's secrets is stored or referenced, since the others are then
optional or alternatives, e.g. Kubernetes `token` vs `kubeconfig_data`), `locked_reason`; `/plugin-types` adds `has_test`. Alert policy (`core/state.py`): `FlashPolicy.modes/calm/flash_decay`,
`ProblemsPolicy.mute_cap` (YAML `mute_max`), `mute_break` (YAML `mute_breakthrough`), `screen_signal`, `flash_rate`, `flashing`, `backups`
(`core/backups.BackupPolicy`, YAML `problems.backups`), `sources` (`SourceAlertPolicy`), `displays` (`DisplayAlertPolicy`); the per-display values reach the renderer through `HeaderInfo.no_flash/screen_signal`.
`AuthService.host_allowed_for_default_login` (DNS rebinding guard) and the 2 s cached `setup_pending` property live in `web/auth.py`.

### 12.2 The shared modal (`web/static/modal.js`, issue #5)

One component for add/edit/confirm on the admin pages; `window.TTYModal`, loaded before `app.js` and `config.js` (no build, no dependency).

| Call | Purpose |
|---|---|
| `TTYModal.openBox(box, {title?, wide?, dirty?, focus?, onClose?, noError?})` | shows an existing `<section hidden>` (its `<h2>` becomes the dialog title and is hidden inside) with its form in a dialog; the element keeps its ids, so the code that fills and reads the form is unchanged. `close` puts it back, hidden. The page's `#form-error` line moves into the dialog while it is open |
| `TTYModal.close(boxOrModal, force?)` | closes; when a control changed since opening (fingerprint of every input/select/textarea, or the `dirty()` callback) it first asks "Discard changes?" (default answer: Keep editing); resolves `true` if it closed |
| `TTYModal.open({title, body, footer, wide, small, cls, dirty, onClose})` | a dialog around any node (`cls` adds a class to the dialog: the page editor uses `modal-editor`; a control with `data-nodirty` is left out of the unsaved-changes check) |
| `TTYModal.confirm({title, message, confirmText, cancelText, danger})` | `Promise<boolean>`; the safe button has the focus; `danger` gives `role=alertdialog` and the red button; used instead of `window.confirm()` |
| `TTYModal.prompt({title, label, value, confirmText, maxlength})` | `Promise<string|null>`, instead of `window.prompt()` |
| `TTYModal.rebase(boxOrModal)` | the form as it is now counts as unchanged (after the page filled a field in by itself, e.g. the Kubernetes/Talos context list read on open) |

Behaviour: `role=dialog` (`alertdialog` for dangerous confirms), `aria-modal=true`, `aria-labelledby` the title; everything outside is `inert` (only
the top dialog is live when stacked); Tab/Shift+Tab stay inside; Esc closes the top dialog (a confirm answers "no"); focus goes to the first
control and returns to the opener; a click on the backdrop closes like Esc (asking first when changed); the page does not scroll behind it; the
Save/Cancel row of a long form stays visible at the bottom of the dialog; an error shown in a dialog is scrolled into view. At 640 px and below a
dialog is a full-screen sheet (a confirm is a bottom sheet). Text is set with `textContent` only. Pages using it: Sources (add/edit, Test, clear
secret, delete), Displays (Settings dialog = saved assignment; Control dialog = commands at once, `static/control.js`, which polls `GET /api/v1/displays/{id}` every 2 s and reads its `control` object: `commanded`, `pages`, `dashboards`, `themes`, `screensavers`, `cameras` (names), `camera` (the one a command shows); rename prompt, revoke/delete), Alerts rules (a list on the page; add/edit in a dialog,
every save or delete stores the whole list with `PUT`/`DELETE /api/v1/settings/rules`), Alerts overrides per source/display (lists with add/edit dialogs that save at once with `PUT /api/v1/settings/problems`, built from the stored document), Displays (dashboards, pages), Themes, Schedules, Users (add), every
delete/restore/import confirmation (Settings > MQTT, Backup, Import; History revert). A locked form (file-managed or read-only) keeps its Cancel
button. Still inline: the page-level Alerts form (flash behaviour and acknowledge/mute only, one shared Save), the General/MQTT/backup
schedule settings, and the Pages editor (next stage). `tests/e2e/test_web_modal.py` covers desktop and phone.

## 13. Backup and restore (M12)

`settings/backup.py` (no web imports), `web/api_backup.py`, `backup_cli.py`. Design: architecture.md 16.2 to 16.4.

**Archive** `ttywall-backup-<UTC>[-scheduled|-premigration|-prerestore][-N].zip`, mode 0600, members `manifest.json`,
`ttywall.db`, optional `keys.enc` (any other member: refused). Manifest: `format` (1), `app_version`, `schema`, `kind`,
`created`, `instance_id`, `db_sha256`, `key_id` (hash prefix of the master key, never the key), `keys` (false, or the file
names inside `keys.enc`), `keys_wrap` (scrypt N=2^15 r=8 p=1, AES-256-GCM; the web restore accepts N up to 2^16).
`ttywall.db` is `SQLite online backup` minus `sessions`, `pairing`, `audit`. `keys.enc` holds `secret.key`,
`tls/server.crt`, `tls/server.key`, `ssh_host_key` (those that exist) and is only written when a passphrase (min. 8
characters) is given; the design's separate `secret.key.enc` and `tls/` members are one authenticated blob here.
Without a passphrase no key material is in the file (tests search for the key in raw, hex, base64 form).

**Functions**: `build_archive(source, kind=, data_dir=, passphrase=, box=) -> bytes`; `create_backup(...)` writes into
`<data dir>/backups` and prunes (`premigration` 3, `prerestore` 5, `scheduled` = the `keep` setting, `manual` never);
`inspect(bytes, passphrase) -> Inspected` checks everything (zip + CRC, members, manifest, schema not newer than
`SCHEMA_VERSION`, SHA-256, `PRAGMA integrity_check`, passphrase) and touches nothing; `stage_restore` + `apply_staged`
swap by renames with roll back (`.restore-undo` is rolled back at the next attempt if the process died); old key files
are kept in `backups/pre-restore-keys-<time>/`. `restore_inspected` / `restore_offline` do safety backup, stage and swap.
`BackupError(code, message)` codes: `bad_archive`, `corrupt`, `too_new`, `needs_passphrase`, `wrong_passphrase`,
`weak_passphrase`, `not_found`, `invalid`, `in_use` (offline restore while another process has the database open:
`database_in_use(path)` tries an exclusive SQLite lock and writes nothing). Every backup names the master key in
`key_id` when one is known (manual, scheduled via `scheduler_loop(..., box)`, CLI when a key exists; never generated),
so `key_note` can warn "needs re-entry" on a restore elsewhere, also into an empty directory. Files written by
`ttywall backup` as root get the owner of their directory (the server runs as uid 10001). `Database._migrate` calls `backup.pre_migration` before any schema step on an
existing file database (if it fails, the migration does not run). Schedule settings are `meta.backup_schedule`
(`enabled` true, `time` "03:00" in the zone in use (section 12.1), `keep` 7; not part of the configuration export) and
`meta.backup_last_scheduled`; `scheduler_loop` wakes each minute and makes the day's backup once the time has passed.

**API** (all `admin`; sessions must send the password again where noted):

| Endpoint | Meaning |
|---|---|
| `GET /system/backups` | `{backups: [{name, kind, size, mtime, created, schema, keys, readable}], schedule, warning, min_passphrase}`; `warning` when scheduled backups are on and the newest is older than 2 days (also shown on Overview) |
| `POST /system/backups` `{passphrase?}` | manual backup into the data directory, 201 |
| `PUT /system/backups/schedule` `{enabled, time, keep}` | 422 on invalid; 409 read-only |
| `POST /system/backups/download` `{password, name?, passphrase?}` | the stored file, or (no `name`) a fresh archive that is not kept; `password` = the signed-in user's password (403 `password_required` / `wrong_password`, throttled like sign-in) |
| `GET /system/backups/latest` | newest manual/scheduled file; API tokens of scope `admin` only (403 for a session) |
| `DELETE /system/backups/{name}` | |
| `POST /system/restore` | multipart: `file`, `password`, `passphrase?`, `dry_run?`. Refused 422 with the code of `BackupError` before anything changes. Otherwise safety backup, staging, 202 `{..., safety_backup, restart}`; the server then stops itself (exit status 75) and swaps the files after its last database write (also at the next start if that did not happen). 409 read-only, no data directory, or a restore already pending |

`ttywall backup [--data-dir D] create [--with-keys] [--passphrase-env V|--passphrase-file F] [-o FILE] | list | restore [--check] FILE [--passphrase-env V|--passphrase-file F]`
(restore with the server stopped; the passphrase is prompted on a tty). Exit 0 ok, 1 archive refused / not found / database in use, 2 usage or IO.

Password asked again: `AuthService.reauthenticate`; a Home Assistant ingress user (no local password, signed in by Home
Assistant on every request: `AuthService.needs_no_reauth`) is not asked, the action is audited as `reauth_ingress`, and the
Settings page hides the password fields (`data-ask-password="0"`). `AuthService.reauth_mode(p)` gives `password|ingress|oidc|proxy|refused`
(#654). `oidc` (no password): `GET /auth/oidc/reauth?action=backup_download|restore` (session, admin) starts the provider flow again with
`prompt=login&max_age=0` (state kept with the session hash, user and action); the callback accepts it only for the same browser
session and the same issuer+subject, and only when the ID token carries a numeric `auth_time` not older than the start of this request
(60 s leeway); it then stores a grant `(session, action)` in `AuthService.reauth_grants` (memory, 5 min, used up by the action; a restore
check with `dry_run` needs it but keeps it) and redirects to `settings?reauth=done|failed|denied|expired|unavailable#backup`. Missing
grant: 403 `reauth_required`. `proxy` users (trusted header, no password): 403 `local_admin_required`, audit `reauth_refused`; the page
shows that a local administrator has to do it. Audit `reauth_oidc` on use, `oidc_reauth_failed` on a refused callback. A web restore claims `WebContext.restore_staged`
before its first await (a parallel upload gets 409) and releases it, discarding the staging, if staging fails. After the
exit status 75 the Home Assistant app re-executes itself (`app._restart_in_place`); Docker and Kubernetes restart it. The
page then waits for the new process (`started` of `/system/info` changes, or 401) and goes to the sign-in page.
`web/context.py`: `WebContext.restart` (set by `app.py`), `restore_staged`, `data_dir`. `AuthService.reauthenticate`.

### 13.1 Writer thread (16.1): not built

The design asks for one writer connection on a dedicated thread behind a queue. The store keeps one connection shared behind
an `RLock` (see `settings/db.py`). Writes are tiny (WAL, `synchronous=NORMAL`, no fsync per commit) and reads are single
indexed lookups, so the event loop is blocked for microseconds; moving to a queue would turn every store call (about 200 call sites,
the CLI, the plugin runtime and the tests all call it synchronously) into an awaitable for no measured gain. The online backup
takes the same lock for the length of the copy (tens of milliseconds for a database of a few MiB); it runs in a worker thread.
Revisit if a write is ever seen to take long on slow storage.


## 14. Three deployments (M9): entrypoint, Home Assistant app mode

- `ttywall.entrypoint.run_entrypoint()` is called by `python -m ttywall` (not by the `config|users|secrets` CLIs and
  not by `app.main()`, so tests never drop privileges). As root: `hamode.load()` reads the options file first, then
  `prepare_as_root()` (create `$TTYWALL_DATA_DIR` or `/data`, `lchown` what is not 10001, mode 0750) and
  `drop_privileges()` (`setgroups([])`, `setgid`, `setuid`). As non-root: only warns when the data directory is not
  writable. `TTYWALL_NO_DROP=1` skips the drop (development).
- `entrypoint.cli_as_data_owner(argv)` is called by `app.main()` for `config|backup|users|secrets`: started as root
  (`docker exec` into a root-started container) they switch to the uid/gid owning the data directory (`--data-dir`,
  `$TTYWALL_DATA_DIR`, else `/data`), so nothing they write is left owned by root. The command's module is imported before the switch (the source
  tree may be unreadable afterwards, e.g. a checkout under `/root`). A root-owned data directory
  (development checkout) or `TTYWALL_NO_DROP=1` changes nothing. `POST /api/v1/users` answers 409 also when a
  concurrent request took the name while the password was being hashed.
- `ttywall.hamode`: `HaMode(enabled, options, ingress_peers, supervisor_url)`; `load()` caches the first detection;
  `detect(env)` is pure. Env: `SUPERVISOR_TOKEN`, `TTYWALL_HA_MODE` (`true|false|auto`), `TTYWALL_HA_OPTIONS_FILE`
  (default `/data/options.json`), `TTYWALL_HA_INGRESS_PEERS` (default `172.30.32.2`), `TTYWALL_HA_SUPERVISOR_URL`
  (default `http://supervisor`). `fetch_mqtt(mode)` returns `{host, port, tls, username?, password?}` or None.
  Options: `log_level`, `ha_admins`, `homeassistant_via_supervisor`.
- `SettingsStore.mqtt_auto` (memory only) is set by `app.open_settings` from `fetch_mqtt`. `snapshot` then yields an
  `mqtt` section (without the password) when none is stored; the password reaches `resolve_credentials` through a
  wrapped `secret_lookup_factory`. A stored section (entered by hand) wins.
- `AuthService(..., ha=HaMode)`: the ingress peers are added to the trusted proxies; `is_ingress(request)`;
  `principal()` tries `ingress_principal()` first (user linked in `identities`, provider `home-assistant`, subject = the
  `X-Remote-User-Id`; password hash NULL; role from `ha_admins`; the last active admin is never demoted; CSRF token is an
  HMAC of the user id under a per-process key). `bootstrap()` creates no `admin`/`admin` in app mode unless
  `TTYWALL_ADMIN_PASSWORD[_FILE]` is set. `cross_site_reason()` skips the `Origin` comparison for ingress requests;
  responses to ingress requests omit `frame-ancestors` and `X-Frame-Options`.
- Trusted proxy header sign-in (14.4, #63): `settings.general.proxy_signin` `{enabled (default false), user_header, groups_header,
  groups_separator (default ","), admin_groups[], viewer_groups[]}`, read by `AuthService.proxy_signin_getter`.
  `principal()` tries ingress, then `proxy_principal()`, then the cookie, then the bearer token. The headers are believed
  only when the TCP peer is inside `TTYWALL_TRUSTED_PROXIES` (`proxy_nets`; the Home Assistant ingress peer does not
  count) and the user header occurs exactly once. Role = admin if a group matches `admin_groups`, else viewer if one
  matches `viewer_groups` (case-insensitive, exact), else no sign-in (audit `proxy_login_refused`, at most once per user
  per 10 min; counter `proxy`). Users are linked in `identities` (provider `proxy`, subject = header value), no password
  (they cannot confirm a backup download or restore: `reauth_mode` is `proxy`), a same-named local user is never taken over (`name@proxy`), the last active
  admin is never demoted, CSRF token as for ingress. `GET /auth/methods` adds `"proxy": true` when the request came
  through the proxy. The proxy must strip these headers from incoming requests; the server must be reachable only
  through it.
- OpenID Connect sign-in (14.4, #62): `web/oidc.py` (`OidcService` as `AuthService.oidc`, conf from `AuthService.oidc.conf_getter` =
  `settings.general.oidc` `{enabled (default false), issuer, client_id, scopes, groups_claim (default "groups", dotted path allowed),
  admin_groups[], viewer_groups[], create_users (default true), redirect_url, button_label}`; the client secret is the write-only
  secret `settings/general/oidc_client_secret`). `GET /auth/oidc/start` (public) discovers the provider, stores `state`/`nonce`/PKCE
  verifier server side (10 min, at most 500, single use) plus a hash of a random binder set as cookie `ttywall_oidc`, and redirects
  (302). `GET /auth/oidc/callback` (public) pops the state, checks the binder, exchanges the code (`client_secret_post`, or basic when
  the provider lists only that), verifies the ID token (JWKS cached 1 h, refetched at most every 30 s for an unknown `kid`; algorithms
  RS/PS/ES 256-512; `iss`, `aud`, `azp`, `exp`, `nbf`/`iat` with 60 s leeway, `nonce`, `sub`), maps groups to a role, links
  `identities(provider='oidc:<issuer>', subject=sub)`, creates a normal session and redirects to the web root (`../../../../`, relative, so a sub-path works). Every refusal redirects to
  `../../../../login?oidc=<failed|denied|expired|unavailable|no_group|no_user|disabled>` (only these fixed texts are shown) and is audited
  (`oidc_login_failed`, `oidc_login_refused`); failures count as `ttywall_auth_failures_total{kind="oidc"}` and feed the throttle
  key `oidc` per address. `GET /auth/methods` adds `oidc: {label, start}` while enabled. Provider requests: no redirects, 10 s,
  1 MiB, https (http only for loopback); discovery is cached 1 h, a failed discovery 15 s (the public start route
  cannot make ttywall hammer a provider that is down). OIDC users have no password: they confirm a backup download or restore by signing in at the provider again
  (see the Backup paragraph above).
- `POST /api/v1/users` (admin): `{name, password, role: viewer|admin}` -> 201; 422 invalid/weak, 409 exists. The Users entry of the Settings side menu has a form for it (API tokens and SSH viewer keys have their own entries, `settings#tokens` and `settings#viewer-keys`).
- `homeassistant` plugin option `supervisor: true` (only works when `hamode.supervisor_proxy`, else `AuthError`): connects to
  `<supervisor_url>/core/websocket` with `SUPERVISOR_TOKEN`, only when the entrypoint set `TTYWALL_HA_SUPERVISOR_PROXY=1` (app mode and option on); the token never leaves the process.
- Packaging: `Dockerfile` has no `USER`; `compose.yml` (named volume, `user: 10001:10001`, ports on 127.0.0.1);
  `deploy/dev/compose.dev.yml`; `charts/ttywall` (`secretKey.existingSecret` and `adminPasswordSecret.existingSecret`
  required, PVC default on); `deploy/kubernetes` (kustomize); `deploy/homeassistant/ttywall/` (app entry).

## 15. Dashboards, rotation, themes, fonts, schedules (M11)

Design: architecture.md sections 9 (M11) and 17.

- **Objects** (settings store kinds `dashboards`, `themes`, `schedules`, plus `pages`; YAML keys of the same names; per-display
  `dashboard`, `font`, `theme`, `schedules` live in `displays.<id>` / the `display_configs` object). Cross references are
  checked in `config._layout_objects` (unknown page, theme or dashboard raises `ConfigError`). Times are quoted `"HH:MM"`.
- **`core/dashboards.py`**: `Dashboard` (`pages`, `every`, `rotate_pages`, `dwell`, `hold_on_problem` default on, `theme`,
  `screensaver` (#556: default saver style for displays whose own style is `off`), `kpi` (#11: the KPI strip cells as hashable `FrozenSpec`s; `HeaderInfo.kpi`, drawn by `render/kpistrip.py` under the header when the body keeps six rows and the screen is 40 columns wide; a video wall draws the lead's strip; the viewer's page stamp adds the cells' sources)), `effective_dashboard/effective_theme_name`, `holding_pages(store, config, pages)` (pages holding an unacknowledged crit),
  `font_cell(name)` and `grid_for_font((w, h), name)` (cell size from the Terminus name: `Uni2-Terminus24x12` is 12 wide, 24 high).
- **`core/schedules.py`**: `Schedule`, `boundaries`, `ScheduleEngine(store, controller, config_getter, clock).evaluate(now)` and
  `explain(display, now)`. A boundary is applied to a display property (`screen`, `dashboard`, `page`, `theme`, `rotate`, `flash`)
  only if it is later than that property's `at` in `Store.display_prov`; at a window end the property goes back to the baseline
  or to another covering schedule. `evaluate` is idempotent: it runs once at start (restart rule) and every second (`app._schedule_loop`).
- **`control/controller.py`**: `command_source("label")` ContextVar stamps who commanded (`web (actor)`, `MQTT command`); `set_dashboard`,
  `set_theme`, `set_schedules`, `set_flash`, `set_rotate_override`; `by=`/`at=` on `set_screen/set_page/rotate`. The rotate command is now persisted.
- **`render/themes.py`**: `Theme` (palette, `roles` onto console slots, `lines` default|single|ascii), `BUILTIN` (dark16, light16,
  high-contrast, amber, green, red, colour-blind, console), `resolve(name, customs)` never fails (falls back to dark16), `apply_profile`, `recolour`.
  Roles `acked`, `flash_a`, `flash_a_bg`, `flash_b`, `flash_b_bg`, `bar`, `bar_empty`, `spark` are slots 16-23 (and `fill`, slot 24, #535) (`render.term` `V_*`,
  defaults `VIRTUAL_DEFAULTS` = today's colours): widgets draw them, `render_page` resolves them unless the profile is a theme's
  (`TermProfile.virtual`, set by `apply_profile`), which the viewer/preview then recolours; a role set in a theme is final, an unset one
  follows the other roles. `bar`/`spark` apply where the widget passes no colour of its own; the source plugins' helpers (`plugins/_common.py` `bar`/`spark`) default to them
  and draw `C_GREEN` bars as `V_BAR` (state colours red/yellow stay), `ntp`/`ping`/`speedtest` sparklines use `V_SPARK` unless the row is down/failed.
  Graphics scenes (#404): `Theme.scene_colours()` (empty for the default look) gives the accent colours (`crit`, `warn`, `ok`, `info`, `cyan` from slots 9-12/14 through the roles, lightened to show on the dark picture, each only when the theme changes it from dark16; `flash_hi`/`flash_lo` only when the theme sets `flash_a_bg`/`flash_b`) as the scene option `tc`: the radar replaces its amber/red/cyan accent palette entries (`looks.themed`), the camera and studio clock scenes their alert border, header counts, banner and key text (`gfx.scene.scene_colours`). A scene with no `tc` keeps its own colours (pixel-identical).
  `render/diff.py: palette_sequence(profile, reset=False)`; `attach_sequence` sends the palette, `detach_sequence` resets it.
- **`transport/viewers.py`**: per-viewer `font/fonts/caps/theme_key/pause_until`; `Registry.refresh/_reselect/sync_font/_retheme`; rotation is
  dashboard aware (`dwell`, pages with `min_size` bigger than the display skipped, hold on crit pauses; a manual page command pauses for one dwell).
  The render cache key includes the theme key.
- **Fonts** (wire.md): `hello.fonts`, `hello.font`, `caps: ["font"]`; `displayws` sends `C {"font": {"file": ...}}` before the first paint
  when the setting differs and the device lists it, then waits up to `FONT_WAIT` (2 s) for the `S` frame carrying the new cols/rows.
  During a session `Registry.sync_font` sets `Viewer.font_wait_until` (no paint for up to 2 s, cleared by the `S` frame with the font or
  a `font_error`, then a full repaint). Font names from the device (`J.font`, `S.font`) must match `FONT_NAME`; `font_error` is cut to
  100 printable characters. The client keeps the font in `<state dir>/font` and loads it at start (`Client.load_saved_font`).
- **MQTT reload**: `MqttBridge.reconfigure` clears (empty retained config) every discovery topic of the old configuration that the new
  one no longer announces (a deleted display, the Dashboard select after the last dashboard is deleted).
- **MQTT connection changes apply live (#87)**: `MqttBridge.connection_signature(config)` covers host, port, TLS, CA file, resolved
  credentials (so a changed stored password counts), instance and discovery prefix. When it changes, `reconfigure` publishes retained
  `offline` (server and displays) on the old connection, clears the old discovery topics if instance/prefix changed, sets the new
  client id and ends the session; `run()` reconnects at once with the new settings (no back-off). `MqttBridge` is always created and
  idles while `config.mqtt` is None (removing the MQTT section disconnects; adding one connects). `restart_needed` is always False.
  New settings also end a running back-off at once. `last_error` (printable, at most 200 characters) is the last failed attempt;
  Settings > MQTT shows it with the state (`web.pages.mqtt_state_text`) and polls `GET /settings/mqtt/status` after a save.
  unique_ids derive from the instance name only, so they stay stable across broker/credential changes.
- **Bootstrap file watch (#73)**: `app.watch_file` polls (inode, mtime_ns, size) every `FILE_WATCH_INTERVAL` (3 s, no inotify), waits for one
  more identical look (debounce) and then runs the same path as SIGHUP (`do_reload`, serialised with it). An invalid file keeps the old
  configuration and is logged once per file version; a missing file is ignored.
- **Web**: objects managed by the file (or everything under `TTYWALL_CONFIG_READONLY`) list a View button and no Delete; schedule times on
  the Schedules page are shown in the server's time zone; the text mirror answers `screen_on` also before the first frame.
- **`web/api_layout.py`** (admin writes): `PUT|DELETE /pages|dashboards|themes|schedules/{id}` (body = the object document, same shape as the
  bootstrap file; 409 `managed_by_file`/read-only as in M10; a theme palette is stored as bare `rrggbb`), `GET /dashboards|schedules|themes`, `GET /widgets` (read scope),
  `GET /schedules/status` (the "why" table; per display `timeline`: `from`/`to` of the local day, `now`, `hours` (`[h, ts]` axis marks for 00/06/12/18/24, so a 23 or 25 hour day is drawn true), and per applicable schedule a lane of today's windows clipped to the day with `starts`/`ends`/`cut_before`/`cut_after`, drawn as a 24 hour bar above the table; also drawn in a display's settings on the Displays page from the same data, and a bar opens that schedule: in the editor on the Schedules page, `schedules#schedule=<id>` from the Displays page), `POST /pages/layout` (see Page editor below), `POST /pages/preview` and `POST /themes/preview` (`page` doc or name, `cols`+`rows` or `display`, `theme` or
  `theme_doc`; answer `lines` as styled runs `[text, fg, bg, bold]` plus `palette`). `POST /pages/preview` also takes `kpi` (#11: KPI strip cells, checked like a dashboard's, drawn under the header; the dashboard editor's live preview). `POST /pages/preview` with `"mode": "graphics"` (#243) takes the
  screen as `display` (what its client reported: framebuffer, cell, grid, font, pixel boxes and true colour or not; 404 without one) or `width`+`height` pixels
  (320x200 to 3840x2160, default 1920x1080, 8x16 cells) and `cameras: "placeholder"|"live"` (default placeholder), and adds `image` (data
  URL; PNG, JPEG with live pictures), `width`, `height`, `cell` `[cw, ch]`, `scene` (a scene name, `boxes` or `text`), `region` (pixels of
  the page's grid; the camera scene's picture area) and `cameras` (`live|placeholder|null`). `web/gfxpreview.py` runs the
  display's own code (`ViewerRegistry._graphics` / `_layer_env` / `_layer`) on a throwaway registry with a made-up display and a
  stand-in pump, and draws text with `fontpreview.draw_grid` (bundled Terminus). Bounds: one render per session at a time (a waiting
  older request answers 409 `superseded`), one worker thread, a 5 s cache keyed on page document, screen, theme and store version
  (not used for live pictures or typed-but-unsaved passwords). `live` is honoured only for a signed-in session (never an API
  token), leaves two hub streams to the displays, waits up to 3 s for first pictures, and nothing is stored. A bad scene option is 422,
  no Pillow 503. `GET /view?dashboard=NAME|page=NAME&index=&cols=&rows=&theme=` (any signed-in
  user, issue #10) renders one page of a stored dashboard like the text mirror and adds `pages`, `index`, `dwell` (seconds per page, 0 = not rotating) for the
  browser to rotate; the header names the page, the status line says `display browser`. The HTML page `/view?dashboard=|page=&size=COLSxROWS` (`web/static/view.js`;
  Open links on Pages (its Pages and Dashboards) and on Displays (the display's dashboard, else its page, at its size); architecture D25) polls it every 2 s and picks cols/rows that
  fit the window (a text-size zoom changes how many) or scales the font so a fixed size fits. Light/dark mode (issue #9):
  CSS variables in `app.css`, `theme.js` (no inline script: CSP) sets `data-theme` on `<html>` from `localStorage['ttywall-theme']` (`light`/`dark`; absent = auto,
  follow `prefers-color-scheme`); the header button cycles auto -> light -> dark -> auto. `api_displays` adds the commands `dashboard`, `theme`,
  `schedules` and the `effective`, `fonts` (`options` with the grid each would give, `assumed`, `can_change`) and `too_small_pages` fields to a display document;
  `PUT /displays/{id}/assignment` also takes `dashboard`, `font`, `theme`, `schedules`. #272: `lock_vt` (setting), `effective.lock_vt`
  (with an MQTT override) and `console_lock` (`supported`: the client lists `vtlock`; `owned`; `locked`: in force at the last `S`, null
  when not reported; `local`: client.conf decides); saving `lock_vt` drops the MQTT override, and the web form sends it only when
  the box was changed. #147: `console_rotate` (0-3, the fbcon rotation the client reported in its hello; not `rotate`, the page rotation interval). A client without `vtlock` (on a display whose lock is off) shows "lacks the console switching setting" (`core.clientver`).
  #85: `jitter` (setting `displays.<id>.jitter`, default false): `ViewerRegistry.render_pass` moves the finished text grid by
  `render.jitter.jitter_offset(now)` (one cell, cycle (0,0) (1,0) (1,1) (0,1) by epoch hour) with `shift_grid` just before the differ;
  never on graphics pictures or pages with pixel boxes; the offset is part of the render-skip key, not of the shared grid cache key.
- **Page editor** (issues #6, #15): `Pages > Edit` opens in the shared modal (`modal-editor`, large; a full-screen sheet
  on phones) with the server-rendered preview beside the controls. `static/config.js` keeps the boxes as a model; the *Advanced* table
  (x, y, width, height, options JSON, min size) is the same data as text. The preview is scaled to the room it has (largest font that fits,
  no scroll bars, `ResizeObserver`) and a transparent overlay of one element per box sits over it, positioned with the renderer's own
  cell-edge arithmetic (`box_rects`: edge i = `i*total // n`; the page spans rows 1..rows-2 of the screen; `POST /pages/preview` also returns
  `area` `[x, y, w, h]` and `layout_problems`). Select a box by click, Tab or the "Selected box" list. Drag: inside = move, within 10 px of an
  edge or corner = resize; snaps to cells; a step that would overlap, leave the grid or go below the widget's minimum is not taken (a move
  slides along one axis instead). Keyboard on a focused box: arrows move 1 cell, Shift = 5 (the biggest step that fits), Alt/Ctrl/Meta +
  arrows resize; the same as buttons (Shift-click = 5). Undo (50 steps) covers every change. All of it announces in an `aria-live` line.
  `static/modal.js`'s fingerprint skips controls with `data-nodirty` (preview size/theme, selection); `lockAll` leaves controls with
  `data-view` enabled, so a page the bootstrap file manages can still be previewed at any size and theme.
  Server rules, `core/pagelayout.py`: `PUT /pages/{id}` and `POST /config/import` answer 422 `invalid` for a box outside the grid, an empty box,
  two overlapping boxes or more than 100 boxes (`MAX_BOXES`; pages declared in the bootstrap file are not touched by this); `POST /pages/layout` `{op: "add", page, widget}` -> `{box: {widget, at}}` (largest
  size up to the widget's default in the first free space, scanning top to bottom, left to right; 422 when not even the minimum fits) and
  `{op: "arrange", page}` -> `{at: [[x,y,w,h], ...]}` for every box in order (rows of boxes filling the grid, Problems first and larger,
  each box at least its minimum, the layout whose boxes are closest to 3:1 in characters wins; 422 when they cannot all fit) and
  `{op: "fill", page}` -> the same shape: every box grows, a cell at a time and in turn, into the free cells next to it without moving or
  overlapping (the editor's "Fill gaps", e.g. after a box was removed); boxes that already overlap or leave the grid stay as they are.
  `layout` takes at most 100 boxes (422).
  `{op: "arrange", page, sizes: "keep" | "natural" | "fill"}` (default `keep` = the call above) -> `{at, leftover}`: `natural` gives every
  box its widget's preferred size and packs them in rows in box order (Problems first), shrinking them together towards their minimums when
  they do not all fit (422 when even that fails); `fill` then grows them to use the page, up to each widget's maximum and only on the axes
  it grows on (the free width of each row is shared out among its boxes, the free height among the rows, the rest as `fill`); `leftover` =
  free cells. `{op: "fit", page, index, gravity}` puts one box at its preferred size, pushing neighbours.
  `{op: "pack", page}` -> `{at: [...]}`: gravity once on demand (every box floats up, nothing else changes).
  `{op: "move", page, index, at: [x,y,w,h], gravity: false, direction: "auto"|"down"|"right"|"left"|"up", edge: ""|"n"|"s"|"e"|"w"|"se"...}` -> `{at: [...]}` for every box
  (issue #91, `pagelayout.push`/`solve`): box `index` is placed at `at` and stays there (unless it trades places, see below); boxes it overlaps are pushed in `direction`
  (`auto`: sideways when the change is mostly horizontal, else down; falls back to the other directions) to its edge, cascading; on a
  move (not a resize) a box hit by box `index` itself first takes the free space on the other side of it (above it when pushing down), so a
  box dragged past its neighbour trades places with it; with
  `gravity: true` (default false: a box stays where it is dropped, gaps are allowed) every box, the moved one too, then floats up as far as it can. `edge` (resize: the dragged edges) makes a resize push towards that
  edge first; on a full page the neighbours on that edge then give up space, their far edge fixed, down to their minimum size, and a move whose
  middle is over another box trades places with it (top-left corners exchanged, each keeps its size) when nothing overlaps then. 422 when `at` leaves the grid, goes below the widget's minimum (unless the box
  already was smaller) or when nothing works ("no room"; nothing moves). The editor (`config.js`) runs the same
  algorithm (`web/static/pagelayout.js`, `tests/fixtures/pagelayout_vectors.json` runs through both) live while dragging: the box follows the pointer, a placeholder shows the nearest feasible
  cell rect, the others are laid out from the start of the drag (so they float back) and animate, no preview reload under a drag, Esc cancels,
  one undo step per drag (Ctrl+Z, Ctrl+Shift+Z redo), keyboard and buttons use the same rules, and the editor sends the dropped rect and
  replaces its result with the server's answer after the drop (equal by construction). On touch only a selected box drags (handles on it). Gravity is off by default; the editor has a **Pack up** button (op `pack`, one undo step) and an opt-in checkbox "Float boxes up" (`pe-float`, remembered in localStorage) that sends `gravity: true`. Auto-arrange and Fill gaps are unchanged.
  Every op takes `cols`+`rows` (or `display`) = the preview size: widget sizes (characters) are converted to cells of the grid for that
  size (without the header and footer lines), default the 160x43 reference.
  Widget sizes: a widget class declares `size_hints = SizeHints(min, preferred, max=None, grow="both")` (`ttywall.plugin_api`, characters;
  additive, the plugin API stays 1); `pagelayout._SIZES` is the fallback. `GET /widgets` lists `min`, `default` (preferred), `max` and `grow`.
  Content sizes (#280): a widget may define `preferred_size(view, cols_available) -> (w, h)` (characters); `arrange` with `natural` or `fill`
  builds each box's widget from its options and asks it with the source's live view and the preview width (`api_layout.content_sizes`), and
  `pagelayout.natural`/`natural_fill(..., content)` use the answer instead of the declared preferred size, kept between min and max. A
  widget that is missing, raises or answers something other than two integers 1-10000 keeps its declared size; `keep`, `fit` and saved
  layouts are not affected. Defined by the shared problems widget (`plugins._common.ProblemsWidget`) and the `http_json` table.
  Tests: `tests/core/test_pagelayout.py`, `tests/web/test_m11.py`, `tests/e2e/test_web_page_editor.py` (drag, arrows, add, auto-arrange at 1280x800;
  arrows and buttons at 390x844).
- **MQTT** per display: `select` dashboard and `button` next_dashboard / prev_dashboard (only when dashboards exist; the buttons step through `config.dashboards` in order, wrap, start from the first / last when the display has none, and call `Controller.set_dashboard` from `MqttBridge`, #14), `select` theme, `switch` schedules, `select` mode (text|graphics, D26), `select` bell (off|once|repeat, #135, `Controller.set_bell`, `core.dashboards.effective_bell`), `text` bell_quiet_from / bell_quiet_to (HH:MM, empty = the setting) and `select` bell_quiet_mode (off|once) (#442, `Controller.set_bell_quiet`, display-state overrides `bell_quiet_from|to|mode`, `core.dashboards.effective_bell_quiet`; the `homeassistant` option `timer_bell` (with `timer_bell_entities`, a list of `timer.*` entity ids, only those; #464) rings through `plugins.homeassistant.TIMER_BELL_HOOK` = `ViewerRegistry.on_timer_event`, on Home Assistant's `timer.finished` event (read-only subscription) or an active -> idle change at the end, once within 30 s; #464: the display document's `effective.bell_quiet` is the quiet hours in force and `effective.bell_quiet_override` lists the overridden parts (`from`, `to`, `mode`); the API command `bell_quiet_clear` (`Controller.clear_bell_quiet`, audited like every display command) drops them, shown as "Drop override" in the display settings), `switch` "Lock console switching" (#272, `Controller.set_vt_lock`, `core.dashboards.effective_vt_lock`; setting `displays.<id>.lock_vt`, default off; `ViewerRegistry.sync_vt_lock` sends `C {"vt_lock"}`); the page select lists the union of all dashboards' pages.
- Web: the Pages entry (`/pages`: tabs Pages, with the page editor, and Dashboards; page Themes), page Schedules under Displays; `/dashboards` redirects to `/pages#dashboards`. Tests: `tests/core/test_schedules.py`,
  `tests/render/test_themes.py`, `tests/transport/test_m11_viewers.py`, `tests/control/test_m11_mqtt.py`, `tests/web/test_m11.py`,
  `tests/client/test_m11_e2e.py`, `tests/e2e/test_web_m11.py`.

**Night look and brightness (#799).** Display settings `displays.<id>.night` (`off`|`red`, default `off`) and
`brightness` (10-100, default 100); runtime overrides of the same names in the display state (with provenance), set by
`Controller.set_night`/`set_brightness` (`None` drops), effective through `core.dashboards.effective_look` ->
`render.night.Look(night, brightness)`. Front ends: schedule `set` properties `night`, `brightness`; API commands `night`
(`night`) and `brightness` (`brightness`), both work offline; display document fields `night`, `brightness` and
`effective.night|brightness`; `PUT .../assignment` takes both and drops the override; MQTT `select` night and `number`
brightness per display; built-in key `N` in navigate/operate (`core.keyboard.NIGHT_KEY`, the action `night` of
`fkey_action`, so a custom key on `N` wins; audited `key N`). Rendering: text = `render.themes.for_look(theme, look)`
(`ViewerRegistry.theme_for`; `base_theme_for` is the theme without the look, used for graphics scene colours), so the
mirror and `/view?display=` show it; graphics = `GfxPump.set_look`: the indexed palette goes through `night.palette`, true
colour and layer tiles through `TrueColourEncoder.post` (`night.image`), then one key picture. A scene reads
`PageScene.night` (every scene gets the attribute) to add a second cue where colour alone told series apart: the energy
house line is dashed, a border that is not critical is dashed (`studioclock.dash_border`), text on a coloured fill is dark, the
grey line map uses `worldmap.TONES_GREYLINE_RED`. The web form sends the two settings only when they were changed, so saving
another setting keeps the command or schedule in force. Nothing changes in the wire protocol or the
client.

Side menu (#756; Displays, Pages, Alerts, Settings): `pages.SIDE_MENUS` lists `(group, page, section, label)` per top-bar entry and `templates/_sidenav.html` draws it on every page of the entry (also Walls, Schedules, Themes, History, About), inside `div.sidenav-layout`. A section of the current page is a tab (`[role=tablist]`, `[data-tabpanel]`, chosen by the URL hash, Up/Down/Left/Right/Home/End move, `config.js`); any other page is a plain link, the current one with `aria-current=page`. A group label is shown above its items (Settings: Server, Access, Integrations, Data, About). Counts: `[data-count=<page or section>]`, kept current by the script of the page that changes the list. From 900 px a sticky column (14.5rem); below, one scrolling row of tabs, or `select.sidenav-select` for more than four items (`app.js`; without script the row stays). All links are relative. `/pages` (#761) holds Pages and Dashboards, `/displays` Displays and Add display. Old addresses lead there: `/dashboards` and `/displays?page=<id>&box=<n>` redirect on the server, `/displays#pages...` and `/displays#dashboards...` in the browser (`theme.js`, the server never sees the hash). "New page" opens a chooser (`templates/_newpage.html`, one line per kind of page, with the `static/preview-<scene>.webp` pictures, searchable).

## 16. Keyboard on the display (M14, D24; architecture.md 17.8 and 18.4)

- **Wire** (`docs/wire.md` section 4): `K` frame (`wire.parse_key`: JSON `{"k": name}`, 1-8 characters, 64 bytes; anything
  else is `WireError` -> close 4400), `J.caps` `keys`, `C {"keys": {"send": [...]}}`. `displayws` hands the name to
  `ViewerRegistry.keyboard.on_key(viewer, name)`.
- **`core/keyboard.py`** (no I/O): `NAMES` (the closed set), the table `resolve(key, context)` -> action
  (contexts `page`, `help`, `problem`, `box`, `chooser`, `confirm`), `needs(action)` / `allowed(mode, action)`
  (`ack`, `ack_all`, `mute`, `yes` need `operate`; `screen_off` (`b`) works in `navigate`, any key wakes), `keys_for(mode, chooser=)` (the list sent to the client:
  `navigate` has no `a`, `A`, `m`, `b`), `hints_for`, `key_help`.
- **`transport/keysession.py`**: `KeyState` (the view state of one attached display: focus, selection by item key, scroll,
  overlay, message, hold/pause deadlines, wake bookkeeping, a token bucket of 30/s with burst 60; memory only) and
  `Keyboard` (`attach` at attach and on a settings change, `on_key` -> `accepted|ignored|rate_limited`, `tick` for idle,
  message, pause end and the `wake_for` end, `footer`, `layer`). All clocks are the registry's (`ViewerRegistry(clock=)`).
  Commands go through `registry.command_by_keyboard(fn)` -> `StoreController` with `by="keyboard at <display name>"`
  (provenance 17.5: the latest command wins; `wake_for` ends the screen only if the keyboard's wake is still the latest
  screen command). A page/rotate command from another origin clears the keyboard's hold (`ViewerRegistry._foreign_command`).
  Audit through `ViewerRegistry.audit(actor, action, target)` (set in `app.py`): actor `display <name> keyboard`, actions
  `ack`, `ack_all`, `mute`, `unmute`, `screen_on`, `screen_off`, `dashboard`. `Store.ack_many(keys, by)` acknowledges a group in one pass (one save, one bump; the keyboard and `POST /problems/ack` use it); `Store.set_ack_by` / `ack_by` keep who
  acknowledged (shown in the details overlay). Metric `ttywall_display_keys_total{display,result}`.
- **Render**: `Canvas.row(y, item_key)` (optional addition to plugin API 1; a no-op when nothing listens), `Canvas.scroll`,
  `BoxMark` and `Grid.marks`, `render_page(..., scroll={box: first_row})`, `HeaderInfo.hints/message/hold` for the footer
  (`widgets.draw_footer`: footer fields yield from the right first, then hints least important first, `? help` last),
  `render/overlays.py` (`draw_selection`, `draw_focus`, `draw_overlay`, the line builders). The layer is drawn on a copy
  of the cached grid, only for a viewer with view state; the text mirror shows the same cells. Hint bar style: key
  bright + bold, label `C_GREY`; `GlyphSet.arrows` (xterm and linux-blocks) turns the key texts `</>` and `^v` into
  `← →` and `↑ ↓` (`widgets.hint_key_text`), the stock linux console keeps ASCII.
- **Graphics radar keys**: the names `+ - = < >` joined the closed set (`CHARS`; client `KEY_NAMES`); `<` `>` are
  `page_prev`/`page_next` in the `page` context everywhere. Two contexts, tried first by
  `resolve(key, "page", graphics=True, control=...)` while the viewer has a graphics pump: `gfx_out` (`core.keyboard.GFX_OUT`,
  outside radar control) has only `+`/`=` `zoom_in`, `-` `zoom_out`, `0` `gfx_centre`, `s` `sweep` and Enter `gfx_control`,
  so Left/Right and the other page keys act as on every page; `gfx` (`GFX`, in control: `GfxView.control`, set by Enter,
  cleared by Esc after the follow and the selection (one level per press), by `GFX_VIEW_IDLE`, and by page or dashboard change since
  `is_default()` includes it) adds the rest: `+`/`=` `zoom_in`, `-` `zoom_out`, `0`
  `gfx_centre`, `s` `sweep`, all four arrows, Shift+arrows (`sleft` `sright` `sup` `sdown`) and PgUp/PgDn `pan_*` (so the arrows do not
  change page in control; digits `1`-`9` still do), Tab/Shift+Tab `gfx_focus`, Enter `gfx_follow`, Esc `gfx_clear` (#185). The focus
  (`GfxView.focus`, "map" at Enter and after leaving control, or "list") picks the table: with `focus="list"` `resolve` uses
  `GFX_LIST`, where Up/Down are `gfx_sel_up`/`gfx_sel_down`, PgUp/PgDn `gfx_sel_pgup`/`gfx_sel_pgdn` (a page = the rows the
  list shows, `RadarScene.list_rows`, minus one) and Left/Right/Shift+arrows still pan. `set_view(..., focus)` takes "map" | "list" | "" (no
  control); the scene draws a thin frame (`_draw_focus`, `hl + 3`) round the scope or the flight panel.
  The names `sleft sright sup sdown` joined the closed set (`SPECIAL`, client `KEY_SEQUENCES`: `ESC [ 1 ; 2 A..D`, rxvt
  `ESC [ a..d`; docs/wire.md 4.2); the Linux console sends plain arrows for Shift+arrows, so there PgUp/PgDn are the
  vertical pan.
  Selection (`GfxView.sel` = hex, `sel_cs`, `follow`, `pre` = the view before the follow): the first Up/Down selects the top
  row of `RadarScene.flight_order()` (the list's order of the last picture), then moves by one (clamped); Enter zooms to
  `FOLLOW_KM` (10 NM in aviation units) or keeps a closer range and sets `follow` (the scene moves the centre: `_follow_step`,
  dead-reckoned with the sweep on, the latest report with it off, only after a drift of `FOLLOW_SLACK` = 2 % of the range);
  Esc restores `pre` and ends the follow (the selection stays; the next Esc clears it, the one after leaves control); Enter again, or moving the selection, stops the follow the same way; a pan key stops it and
  keeps the view and the selection; `0` stops it and recentres. `Keyboard.gfx_view` asks the scene (`track_state`) and, when the
  flight is gone, says `lost <callsign>` (`LOST_NOTE_S`) and returns to the view before the follow (`pre`) or ends only the selection; `_gfx_feed`
  checks again right after new facts. `set_view(range, de, dn, sweep, sel, follow)`: while following, the scene keeps its own
  centre. Scene look: ring (`AMBER + 3`), three-line label (`_sel_line`), trail `TRAIL_SEL`, the list row in reverse, the list
  scrolled by `_list_off`. A `tiles` map whose new centre is still being fetched shows the last picture of the same range
  moved to it (`RadarScene._stand_in`), so a follow step or a pan does not blink the map off.
  `keysession.GfxView` (in `KeyState.gfx`: `range_km` or None = the page's, `de`/`dn` km east/north of the receiver,
  `sweep` or None, `at`) is the view state. The view part (`GfxView.view()` = range, de, dn, sweep) is **remembered per display
  and page until reset** (#339): after every radar key `Keyboard._remember_view` saves it with `Store.set_radar_view` (runtime
  state `displays.<id>.radar.<page>` = `[range, de, dn, sweep]`, at most `Store.RADAR_VIEWS_MAX` = 32 per display, a view equal to
  the default is forgotten, a follow's own zoom is not saved), `_sync_view` restores it on a new keyboard state and on every page
  or dashboard change, `ViewerRegistry.prune_unknown_displays` drops pages that no longer exist and `forget_display` the rest.
  The live part (selection, follow, control) is memory only, reset by `Keyboard.gfx_view`/`tick` after `GFX_VIEW_IDLE` = 120 s
  without a view key (in control any key counts: `dispatch` stamps `at`; the remembered view stays) and by `_sync_view` on page or dashboard change.
  Reset: `0` (`gfx_centre`, in all three radar tables: range, pan and sweep back to the page's) and Esc outside control (`GFX_OUT`
  `esc` -> `gfx_centre`; the hint bar shows `Esc reset view` while a view is set). Zoom steps `zoom_step()` (`ZOOM_KM`, `ZOOM_NM`
  by the scene's units: the nearest step really smaller/larger than the current range), a pan step is a quarter of the
  current range (limit 1500 km). `_gfx_feed` passes `scene.set_view(range_km, de, dn, sweep)`, `scene.set_help(rows)`
  and the hints on every pass (all optional scene methods). The help overlay is the one overlay a picture may keep:
  `RadarScene._paste_help` draws `keyboard.gfx_key_help(mode)` as a framed box over the scope.
- **Key bar on graphics pages**: outside control (`control=False`) `Enter radar control`, `</> page` (drawn as arrows), `+/- zoom`, `Space pause`,
  `? help`; in control (the footer's hold text is then `RADAR CONTROL`, with `  PAUSED` appended while rotation is paused): `keyboard.hints_for(..., graphics=True, control=True, focus=...)` = on the map (`focus="map"`) `Tab list`, `<^v> pan`, `+/- zoom`,
  `0 centre`, `Esc back`, `s sweep`, `< > page`, (`m mute` in operate), `Space pause`, `? help`; in the list `Tab map`, `^v select`, then the same;
  with a flight selected (`flight=True`) `Enter follow` is added and `Esc` reads `clear`, and the footer's third value is `FOLLOW <callsign>` while following; `KeyboardSession.footer(v, now, graphics=True)` gives
  `(hints, message, hold)` by the same `hints` setting and idle rule as the text footer. The scene option `keybar`
  (set by `graphics_spec` when the display has a keyboard and `hints` is not `off`) reserves a strip of `bar_h` pixels at
  the bottom (`plan_layout(w, h, bar_h)`: scope and panel are planned above it, so the scope does not resize with the
  idle timeout); `RadarScene._hint_strip` draws the bar in it, keys bright, labels grey, least important hints dropped
  until it fits the width. `TEXT_ONLY` actions (details, select, ack) answer "text pages only" there; the `gfx` actions
  need `navigate`.
- **Radar view in the scene** (`render/gfx/radar.py`): `set_view` changes `range_km` (view range or `base_range_km`) and
  the centre; the static layer, the map (its projection is centred on the view's centre; tiles are fetched by a new
  background `TileJob` under the 2-download limit once the view has stayed `TILE_SETTLE_S` (1 s), unfinished jobs of
  other views are cancelled (`TileJob.cancel`: no further downloads); the scope draws without tiles until they arrive),
  the beam angle of each blip (bearing from the view centre) and `_px`/`_visible` follow; the panel shows `VIEW centred`
  or `offset 12 NM NE` (no panel: a line under the counts while the view is not the page's).
  Page option `scope` (`square` default | `round`; `config.py` schema, `viewers.py` passes it to `RadarScene(scope=)`):
  `plan_layout(w, h, bar_h, scope)` returns `Layout` with `scope`, `SW` and `SH` (the scope picture, `S` x `S` for round);
  square = scope `SW x SH` at the left, the panel `panel_width(w)` (263 px at 1920, 206 minimum) full height at the right
  (`box`), none below 640 px of width. `RadarScene._px/_visible/_clip/_edge_pt` use the rectangle (the circle for round);
  `render_vector/render_detailed/render_tiles` take `S` as a size or `(w, h)` and `rect=True` (no circle clip; data fetched
  out to `reach_of(...)`, the half diagonal), `TileJob(reach_km=)`. The picture size, palette, encoding and the text mirror
  are unchanged. Page options `sweep` (default true) and `list_size` (`small` default | `normal`, round only); with the sweep off (option or key)
  `render` returns the same image object until the data, the alert state, the hints or the minute change, and
  `GfxPump._work` sends nothing for an identical image object.
- **Settings**: `displays.<id>.keyboard` = `mode` (off|navigate|operate), `hints` (auto|always|off), `idle`, `hold`, `wake`,
  `wake_for`, `dashboards` (`config.KeyboardConfig`, `parse_keyboard`); `PUT /api/v1/displays/{id}/assignment` takes a
  `keyboard` object (null/empty = defaults); `GET /api/v1/displays` has `keyboard` with `capable`, `client_known`,
  `last_key`, `active`. There is deliberately no MQTT entity or command that sets the mode.
- **MQTT**: binary sensor "Keyboard active" per display (`keyboard_active` in the display state topic).
- **Client** (`client/ttywall-tty`): `KeyParser` (`feed`, `timeout`; table `KEY_SEQUENCES`), `KeyBucket` (20/s),
  `Tty.in_fd/read_input/flow_on`, `Client.set_keys/on_input/on_key/start_keys/setup_vt_lock`, `Vt.refuse`;
  settings `keys` / `--no-keys`, `lock_vt` (unset: the server's `C {"vt_lock"}` decides, default off; #272: `Client.set_server_vt_lock/apply_vt_lock`).
- **Installer**: `step_console_keys`, `--keep-console-keys`, `console_keys_status` lines in `--status`.
- The SSH pty viewer uses the same key table and key session (#266, section 6).
- Tests: `tests/transport/test_keys.py`, `test_keys_golden.py` (goldens in `tests/golden/keys/`), `tests/client/test_keys.py`
  (parser fuzz, wire, VT lock, pty, `--view`), `tests/render/test_keys_widgets.py`, `tests/web/test_keyboard_settings.py`,
  `tests/installer/test_installer.py` (console keys).

### 16.y Custom keys (issue #155)

`keys:` on a dashboard and `displays.<id>.keyboard.keys` (the display wins per key) bind a key to an action:
a page name (shorthand for `{page: name}`), `{page|dashboard: name}`, `{screen|rotate: toggle|on|off}`, `{identify: true}`.

- Bindable: `a`-`z`, `A`-`Z` and `f2`-`f4`, `f6`-`f12` (`core.keyboard.BINDABLE`); at most 32 per object. `F6` and `f6` are
  the same key (`norm_key`; a letter keeps its case, `f` is not `F`); a key bound twice is refused. Shown as `F6` in hints
  and help, letters first, function keys in number order. Every key that has
  an action where custom keys act (a page, a radar or camera picture) or in every overlay is reserved, with the reason in
  the error (`n is built in (next page)`): `a A m b d p n q s x G 1-9 0 + - = < >` (`0` recentres a radar picture; `r` is
  free), arrows, Tab, Enter, Esc, Space, F1, F5. Keys that act only inside an opened overlay (`c` in a timer box) stay
  free: custom keys never act while an overlay is open.
  `core.keyboard.key_rules()` hands the same list to the web forms.
- Validation is part of `build_config`, so it runs on every settings write (web, CLI, import, backup restore):
  reserved or unbindable key, bad shape, unknown page or dashboard, a page not among the pages shown (the dashboard's
  pages; for a display: its assigned dashboard's, else its own `pages`, else all). Renaming a page rewrites the
  bindings that name it. A file-managed object with a bad binding fails like any other bad setting (no softer
  "warn" mode).
- Run time (`transport/keysession.py`): `Keyboard.bindings(v)` = dashboard in force + display keys; the client is asked
  (`C {"keys": {"send": [...]}}`) for the built-in names plus those, resent when the dashboard changes (`tick`). A bound key
  acts in the page context (not inside help, problem, box, chooser or confirm overlays) in `navigate` and `operate`,
  never in `off`; it calls the controller with origin `keyboard at <display>` (latest command wins, the hold timer
  runs as for any key) and is audited as `display <name> keyboard`, action `key <k>`, target `<kind> <arg>`. A page
  that is not in the display's current pages or does not fit the screen answers with a message in the footer.
- Default F-keys (#282, `core.keyboard.fkey_action`, not in the key table, so every F-key stays bindable): F12 identifies the
  display; on a camera page F2-F4, F6-F11 pick camera 1-9 of the page (a second press of the picked camera's key shows it
  full screen, a camera without a grid tile goes straight to full screen; no such camera answers in the footer; not while a camera command is showing one). On a radar picture the same keys
  follow flight 1-9 (`radar_pick_N`, #443) of `RadarScene.list_order()` (the rows as drawn; `flight_order()` without a
  list), with or without radar control; the key that started the follow (`GfxView.pick`) or the followed flight's row releases it, as does Esc outside control
  (`resolve(selected=True)` -> `gfx_release`: the view before the follow, nothing selected). Screen and rotation have no
  default F-key (`b` and Space exist; custom keys cover F-keys). A custom key on the same F-key
  wins (display > dashboard > default), the go-to key too. The client is always asked for these names in `navigate`/`operate` (of the 64 names, custom keys come first, the default F-keys last).
  Hints `F2-F11 camera n` on camera pages and `F2-F11 follow n` on radar pictures (dropped first), help rows `F12  N` (identify, night look, #799) and the camera or flight F-keys.
- Hint bar: `core.keyboard.custom_hints` after the built-ins at rank 20+ (dropped first on a narrow screen), `? help`
  last; text pages, radar and camera pictures. The help (text overlay and the picture help) ends with a "Custom keys"
  section. `GET /api/v1/displays` keyboard document has `keys` (the display's own bindings).
- Web: a key/action/target table in the dashboard editor and in Display settings > Keyboard (`KeyTable` in
  `static/config.js`), inline validation, the browser refuses to send an invalid table.
- Tests: `tests/test_custom_keys_config.py`, `tests/transport/test_custom_keys.py`, `tests/web/test_custom_keys_web.py`,
  `tests/e2e/test_web_custom_keys.py`, goldens `tests/golden/keys/custom_*`.

### 16.g Go-to page list (issue #232)

- `G` (page context, `navigate` mode; `core.keyboard.GOTO` is the overlay context) opens the list of every page of the
  display's dashboard (`ViewerRegistry.pages_for`, including pages that do not fit the screen: the digits reach them too),
  the cursor on the page shown. `g` stays free for custom keys; `G` is reserved (not bindable, `key_error`). `G` always opens the list; `goto_key`
  (a dashboard setting and `displays.<id>.keyboard.goto_key`, the display's wins; `core.keyboard.parse_goto_key`: a letter
  or F2-F4/F6-F12 that is not built in and not a custom key of the same object) adds a second key, written as `g  G` in
  the help and named in the hint bars. The display wins per key: the display's `goto_key` beats a dashboard's custom key on it, a display's custom key beats the dashboard's `goto_key`. Names are the page names; `(shown)` marks the current page, `>` and reverse video the cursor.
- In the list: Up/Down, PgUp/PgDn, Home/End move; Enter jumps; Esc/`q` closes; `?` opens help; F5 repaints. Digits
  jump by number: `1` then `2` within `keysession.GOTO_TYPE_GAP` (0.8 s) is page 12; the cursor follows the typed
  number and the typed digits show at the right of the title. A digit jumps at once when no page number can continue it
  (`n * 10 > pages`), else after the pause (`Keyboard.tick`). A number beyond the last page says `no page N`, `0`
  says `pages start at 1`. Outside the list digits 1-9 are unchanged (immediate).
- On a graphics page (radar, cameras, clock) the list is drawn by the picture like the help: `Keyboard.gfx_help` returns
  `goto_picture` rows (a window of at most 20 pages around the cursor). Any other overlay is still dropped there.
- The hint bar shows `G pages` when the dashboard has more than 9 pages (`hints_for(..., pages=N, goto_key=)`, rank 7; the
  radar and camera hint bars too, `picture_hints`; `clock_hints` has it, but the clock scene draws no bar); the studio clock draws the help and the list
  like the other pictures (it had no help box before; `tests/render/gfx/test_goto_picture.py` measures the box on all three scenes); the help
  overlay (`?`) always lists `G`. The client already knows `G` (uppercase letters are in the key set), nothing changes there.
- Tests: `tests/transport/test_keys_goto.py`, goldens `tests/golden/keys/goto_*`.
- Pages in the help (issue #575): the text help overlay ends its key list with a **Pages** section, one row per page of the
  dashboard in force (`ViewerRegistry.pages_for`), in order: `>` and `(shown)` on the page on screen, its number (1-9 jump
  by digit, `G` for the rest), the custom key(s) that go to it (`KeySession.page_rows`, from `bindings`), its title (`title`
  of the page, else its name) and `(too small)` (amber) for a page the display's size cannot show (`dash.page_fits`). A
  note line says when rotation waits on a key-chosen page or a command paused it. `render.overlays.help_lines(page_rows=,
  page_note=, goto_key=)`; the section scrolls with the overlay. Not in the picture help channel. Tests:
  `tests/transport/test_keys_pages.py`, goldens `tests/golden/keys/help_pages_*`.

### 16.z Camera pages: pick, full screen, command (issue #150 follow-up)

- `core/camentry.py` `parse_entry`/`parse_entries`: an entry of `graphics.cameras` is `"<source>/<camera>"` or a mapping
  (`camera` or `source`+`camera`, `label`, `interval` 0.5-60 (0.1 on a `video: true` page: at most 4 cameras), `fit`, `rotate` 0|90|180|270, `crop` [x, y, w, h] percent,
  `sharpen`, `caption`); `build_config` checks it with the page path in the message. `render/gfx/camview.py` `prepare`
  rotates, then crops, before the fit; `tile_key` includes both.
- Keyboard: context `CAM` in `core/keyboard.py` (`resolve(..., cam="grid|sel|full|override")`): Up/Down `cam_up/cam_down`,
  Enter `cam_enter`, Esc `cam_back` (not in `grid`; an override answers Esc only). View state `CamView` per display in
  `KeyState.cam` (cleared on page change and after the idle time); `Viewer.cam_count`/`cam_tiles` bound it.
  `CameraScene.set_view(sel, full)`; only the cameras on screen are `want()`ed (full screen: the one camera, at its own
  interval or 1 s). A camera open full screen holds the page against rotation.
- Command: `Controller.set_camera(display, camera, seconds, by=, at=)` / `clear_camera` -> `ViewerRegistry.command_camera`
  (`CamOverride`, memory only, expiry in `render_pass`, ended by a manual page command, Esc, `camera_clear`); names and
  refusals in `core/camctl.py` (`CameraRefused.code`: `not_connected`, `not_graphics`, `no_truecolour`, `unknown_camera`,
  `ambiguous_camera`, `invalid`). API commands `camera` (`camera`, `seconds`) and `camera_clear`; `reset_radar_view` (optional `page`; no page = all; also for an offline display; #365: `Controller.reset_radar_view`, `ViewerRegistry.reset_radar_view`, MQTT button `reset_radar_view`; the display documents carry `radar_views` = `[{page, range, offset, sweep}]` as text; the view is written to the database at most about once a second while keys change it); MQTT select `camera`
  (`mqtt.camera_options`, discovery republished when the options change; JSON payload `{"camera", "seconds"}`).
- Tests: `tests/transport/test_camera_control.py`.
- **Web editor** (`web/api_cameras.py`, `static/camerapage.js`): `GET /api/v1/cameras` (viewer role, read only) answers
  `{"cameras": [{source, camera, label, kind: snapshot|stream|ha|protect, state: {ok, last_picture_at, width, height,
  error}}], "now"}` from the sources' `camera/<id>/name` facts (sources of type camera, protect, homeassistant) and
  `CameraHub.peek` (`ok` null = not fetched now). **No URL, no credential, no picture** (docs/design/cameras.md); there
  is no endpoint that serves a picture. The page editor shows a Cameras form for `graphics.scene: cameras` (New page > Camera
  page, or Kind on a page) and writes the `graphics` option, keeping keys it does not know. The preview of a camera
  page (`HeaderInfo.camera_tiles`, `render/layout.py _draw_camera_tiles`) draws labelled placeholder tiles in the scene's
  layout, never a picture. "Show on display" sends the `camera` command above (30 s). Page option `layout: custom`:
  `graphics.grid` `[cols, rows]` (1..24, default `[12, 8]`) and `at: [x, y, w, h]` (cells) per camera entry
  (`CamEntry.at`; `camentry.parse_camera_page` checks it on every config build and web write: all present, in the
  grid, no overlap, messages name `...cameras.N.at`); `render/gfx/cameras.py custom_rects` and
  `tile_rects(..., at=, grid=)` draw it; the editor's canvas (`camerapage.js`) uses `static/pagelayout.js`. Tests:
  `tests/web/test_cameras_api.py`, `tests/e2e/test_web_camera_page.py`.

**Uploaded pictures and text thumbnails (#283)**

- `core/pictures.py`: table `pictures (name, width, height, updated, data)` (schema 4), so backups hold it; YAML export does
  not. `process` decodes a JPEG or PNG (8 MiB, 40 MP), applies the EXIF turn and writes the pixels only (at most
  1920x1080; a PNG over 2 MiB becomes JPEG); at most 20. `PICTURE_SOURCE = "ttywall.picture"` (no plugin id may hold a
  "."): `pictures.provider` answers it for the `CameraHub` and leaves every other id to the scheduler. Its frames are
  `still` (never stale, no time of day), do not count against `max_streams`, and `CameraHub.forget` drops one after an
  upload or delete. `Store.pictures` (set by `app.py`) lists them for `camctl.choices` and the text page.
- API (`web/api_cameras.py`): `GET /api/v1/pictures` (read: names and sizes), `POST /api/v1/pictures` (admin, multipart
  `file`, `name`; 201, or 200 when it replaced one), `DELETE /api/v1/pictures/{name}` (admin); both writes are audited and
  refused with `TTYWALL_CONFIG_READONLY`. No endpoint returns a picture.
- Text thumbnails: page option `graphics.thumbnail`. The viewer registry sets `HeaderInfo.thumbnails` for a display that
  is not showing graphics; `render/layout.py _draw_camera_text` then `want()`s each camera (at least 5 s) and
  `render/thumbnail.py` draws `▀ ▄` cells (profiles with `half_blocks`, at most 64x18 per camera). The cells carry
  `cells.ATTR_PICTURE`; `web/api_write.grid_runs` blanks them, so the text mirror and `/view` never show a picture.

### 16.w Weather pages: the span of the graphs (issue #623)

- Page option `graphics.hours` (6, 12, 24 default, 48; `core/weatheropts.py` `SPANS`). Context `WX` in `core/keyboard.py`
  (`resolve(..., weather=True)`): `-` `wx_shorter`, `+` and `=` `wx_longer`, tried first on the page of a weather scene
  (`Keyboard.is_weather`), nowhere else. View state `WxView` per display in `KeyState.wx` (cleared on page change and after the
  idle time, never saved); `Keyboard.wx_span(v, now)` -> `WeatherScene.set_span(hours)` on every render pass (None: the page's).
  The key bar shows `- +  span N h` (`clock_hints(span=)`), the help a row for the keys.
- `render/gfx/weatherdata.py` `window_facts(facts, span)` cuts the contract's history lists (`HIST_LISTS`) to the span before
  either style builds its data; a source's optional `<list>_long` lists and `history_long_hours` (contract, `weatherflow`: 48 h at
  10 minutes) serve spans beyond `history_hours`; `history_hours` of the result is what is shown, `_span_short` says it is less
  than asked (titles read `(all kept)`). Tests: `tests/transport/test_weather_span_keys.py`, `tests/render/gfx/test_weather_scene.py`.

### 16.p Photo pages: keys (issue #905)

- Context `PHOTO` in `core/keyboard.py` (`resolve(..., photo="auto"|"manual")`, tried before `PAGE`): `up` `photo_prev`,
  `down` `photo_next`, `enter` `photo_details`, `-` `photo_fit`, `+`/`=` `photo_fill`, and in `manual` only `esc`
  `photo_back`. All are `navigate` actions and no new key name is sent. `space` stays `pause`; on a photo page
  `_do_pause` also holds the picture. Custom keys cannot collide (none of these names is bindable).
- View state `PhotoView(details, fit, browse, paused)` per display in `KeyState.photo`, cleared on page change, by Esc and
  after the idle time (not while paused). The viewer passes `details`/`fit` to `PhotosScene.set_view`; `fit` replaces the
  layout for composing only, so the slideshow and its pairs are unchanged.
- `PhotoHub.browse(display, source, order, duration, pair, wall)` (`""`, `"none"` or `"full"`) copies the running
  slideshow into a private one (`Sequence.copy`); `view_state(..., paused=)` is its demand, `step(display, +1|-1)` moves
  it (`past`, at most `HELD`, and `future`), `end_view(display)` drops it. A private slideshow records nothing (no shown
  hashes, no memory after it stops) and a reconfigured source ends it. The shared slideshow it left is not fetched for
  but kept as long as the view, so Esc returns at once. A wall of displays has one view, its lead's.

### 16.x Grouped rows in the problems list (issue #160)

Every box takes `collapse: off|auto` (default `off`, #161). With `auto`, a box with nothing to show (a problems box without
problems; a source box whose source is healthy and has no open problem among the items the box shows; values, notes and
messages never collapse) is drawn as one line, `TITLE  all clear`, and the freed rows go to the boxes directly below it
whose columns overlap its own, else to the boxes directly above it (the line then sits at the bottom of the area). A
neighbour wider than the collapsed box (#261) grows too, provided the rows it grows into are free of other boxes in all
of its columns; one that would run into another box stays as it is. With no such neighbour the line stays where it was. Decided per render from the same state, so the layout is stable
within a render, and the box expands as soon as something appears. Lists that cut show `+N more` (the shared table).
The page editor has a "Collapse" field for the selected box (shown for problems and source widgets) that writes the option.

The core `problems` box takes two options in its page definition: `group: auto|off` (default `auto`) and `columns: 1|2`.
`core/problemgroups.py` collapses problems with the same source, check, severity, ack state and detail (digits in the detail
count as equal) into one row `node1-6 / Reboot Required (6)` (age = the oldest member). The check is the part of the title
after the last ` / `, else the kind part of the item key; source problems (stale/failed) never group. Counts, flashing and
acknowledgement stay per problem. `columns: 2` draws a second list when the first is full and the box is at least
2 x 60 + 3 cells wide.

On the keyboard a group row has the key `grp:<hash of what the members share>` (stable while members come and go). Enter opens
its details (members with age and detail), `a` asks "Acknowledge N problems (label)?" and acknowledges exactly those members
(audit action `ack_group`). `A` (all) is unchanged.

## 17. Camera pictures (issue #150; design in `docs/design/cameras.md`)

Built: camera inputs, true-colour pictures, camera pages (step 1) and pixel boxes on text pages with the camera box
widget (step 2, section 17.1).

- **Plugin API 1.4** (`plugins/base.py`): `Plugin.frames(ctx, camera, *, interval)` (optional async generator of
  encoded JPEG/PNG/PPM bytes; `has_frames()`), `Plugin.check_config(options) -> (path, rule) | None` (an extra
  option check run by `validate_options` after the schema; its result is reported by path and rule only). Since 1.11 `validate_options` also passes `interval=` (the `interval`
  option or `default_interval`, seconds) to a `check_config` that declares it (`inspect.signature`); older ones are called as before.
  Web saves (`web/api_write.py`, create and changed configuration only) also call an optional, unversioned
  `Plugin.check_saved(options, *, has_secrets, interval) -> (path, message) | None` with the names (never values) of
  the typed and stored secrets; a result is a 422 (`github`: anonymous search budget).
- **`core/scheduler.py`**: `Scheduler.frame_source(sid) -> FrameSource(plugin, ctx, redact())` for a running instance
  with `frames`.
- **`core/cameras.py`**: `CameraHub(provider, metrics, ...)`: `want(source, camera, interval) -> CameraState` (starts the
  task on demand, renewed by every render pass), `peek`, `reap` (stops what nobody wanted for 30 s and drops its
  frame), `close`. `CameraState.frame` (`CameraFrame`: PIL image, arrival time, size, seq) is read live by the scene.
  `decode()` accepts JPEG/PNG/PPM up to 16 MiB and 40 megapixels and shrinks to 1920x1080. Back-off 1 to 60 s, 15 min
  after `AuthError`; at most 8 cameras at once. Metrics `ttywall_camera_{fetch_seconds,frames_total,bytes_total,
  errors_total,active}` (label `source` only). Wired in `app.py` (`registry.cameras`, `store.cameras`).
- **Sources**: `plugins/_camera.py` (`snapshot_loop`, `read_limited`, `check_url`, `fill`, `describe`),
  `plugins/_ffmpeg.py` (`pictures`: one ffmpeg per camera, PPM on a pipe, watchdog, always killed, redacted stderr),
  `plugins/camera.py` (`camera`), `plugins/protect.py` (`protect`, GET allow-list), `homeassistant.frames`.
- **Render** (`render/gfx/`): `truecolour.py` (`to_native`, `dirty_rects_tol`, `TrueColourEncoder`, `ENCODINGS`),
  `camview.py` (`fit_image`, `tile`, `tile_key`), `cameras.py` (`CameraScene`, `tile_rects`); `make_scene("cameras")`.
  `GfxPump(..., tolerance=)` picks `TrueColourEncoder` for a scene with `truecolour = True` and sends `G` with `enc`.
- **Viewers**: `ViewerRegistry.camera_spec(v)` / `_graphics_cameras` (own branch next to the radar's; `graphics_spec`
  is untouched), `poke()`. The text version of a camera page without boxes is `layout._draw_camera_text`.
- **Client**: `Fb.blit_raw`, `Graphics.hello()` offers the native true-colour name, `on_g`/`on_p` handle `enc`.
- Tests: `tests/client/test_truecolour.py` (client decoder against the server encoder), `tests/core/test_cameras.py`,
  `tests/plugins/test_camera.py` / `test_protect.py` / `test_homeassistant.py` (camera part) with the fakes
  `fakes/camera_http.py`, `fakes/ffmpeg`, `fakes/protect.py`, `tests/transport/test_camera_pages.py`,
  `tests/client/test_camera_e2e.py`, `tests/test_camera_secrets.py`; synthetic pictures from `tests/camfakes.py`.

### 17.1 Pixel boxes (issue #149; docs/wire.md 5.5)

- **Plugin API 1.4** (`plugins/base.py`, exported by `ttywall.plugin_api`): `PixelBox` (protocol: `render` for the text
  version, `pixel_state(view, env, now) -> token | None`, `render_pixels(view, env, w, h, now) -> PIL RGB image`, optional
  `bind(env)`) and `PixelEnv(source, cameras, timezone, fg, bg, accent)`. A widget class that has `pixel_state` is a pixel
  box. `pixel_state` runs on the event loop (no I/O); a token that changes means "draw again"; None means "text now".
  `render_pixels` runs in the gfx worker thread and must return exactly `w` x `h`. Without a display that can show
  pixels `render` is used, so it must always work (never an error).
- **Plugin API 1.13, source health (#571)**: `Context.source_state(source_id) -> SourceHealth | None` (`SourceHealth(state, age)`,
  frozen, `.fresh`; exported by `ttywall.plugin_api`). Wired by the scheduler and by the web Test/choices contexts
  (`plugins.base.source_health_lookup(store)` over `Store.source_health`; those contexts also get `fact_lookup`, so a derived
  source's Test reads the running sources):
  `state` is the `SourceState` value, `age` seconds since `last_ok` (None = never updated). No harness wiring = `None`
  (a plugin must treat that as "cannot tell"). Read-only, no options, secrets or error text.
- **Plugin API 1.12, animation (#562)**: optional `PixelBox.pixel_motion(view, env, now) -> float`, the frames per second the
  box wants now (0 or absent = still). `LayerScene` (render/gfx/layer.py) calls it in the gfx worker thread on every pump tick
  and redraws only the boxes that want motion, each at most `min(value, pump fps)` times a second (`now` is wall time); the
  tile differ then sends only the changed tiles. A box that was moving and now reports 0 is drawn once more (its still frame). A `pixel_motion` or `render_pixels` that raises while moving is logged once and the box stays still until its token changes.
  Display option `motion` (`displays.<id>.motion`, default true; override by MQTT switch "Pixel motion" / `set_motion`;
  `effective.motion` in the API; `PUT /displays/{id}/assignment {"motion": false}`) turns it off for the display. The pump
  (`transport/gfxpump.py`) steps `scene.motion_scale` 1 -> 0.5 -> 0 when it is overloaded while some box asks for motion (`LayerScene.wants_motion`) (load over budget, slow acks, or
  bandwidth cap spent) BEFORE it lowers the picture rate, logs it, and brings it back one step after 60 s of calm; metric
  `ttywall_gfx_motion{display}` (1, 0.5, 0), `ttywall_gfx_fps{display}` (the rate aimed for). Delta pictures use zlib level 1 (`PictureEncoder.delta(cur, level)`) while the pump's load is above `SLOW_LOAD` (#174); while it is above `SLOW_LOAD` the pump also sets `RadarScene.cheap_fade` (afterglow from a 256 step bearing image and a 256 entry table, `_decay_image_cheap`, then no dither, and no clamp when no colours fold and the product stays on the ramp; off again below `SLOW_LOAD * CHEAP_OFF`; the exact path is the default and unchanged); `BUDGET` is 0.4 of a core; `stats()["slow"]` is true once a sweeping radar had to lower its rate for CPU (hint logged once, shown on the Displays page). Text displays, the mirror and `/view` never move.
- **`render/cells.py`**: `PixelMark(index, widget, view, env, token, x, y, w, h)` (interior in cells) and
  `Grid.pixel_marks` (copied by `Grid.copy`). **`render/layout.py`**: `render_page(..., pixels: PixelEnv | None)`: with it a
  pixel box whose widget returns a token leaves its interior blank and appends a mark; interiors smaller than 4x2 cells
  stay text (a built-in widget may ask for more with `pixel_min = (cols, rows)`, as `sky.altitude`, `sky.planets`,
  `satellites.passes`, `hazards.space` and the `skycast` boxes do).
- **`render/gfx/layer.py`**: `LayerScene(w, h, fmt, boxes)` (`make_scene("layer")`): `set(items)` with
  `(widget, view, env, token)` per box, `render(t)` redraws only boxes whose token changed and returns the same object
  while nothing changed. `TrueColourEncoder(clip=boxes)` sends only inside the boxes (`clip_rects`).
- **`transport/gfxpump.py`**: `GfxPump(layer=boxes, cell=(cw, ch))` sends its `G` in `start()` (S2) and not again at
  the first tick; `encoder.g_on(..., layer=, cell=)`. **`displayws.py`**: `_clean_gfx` keeps `cell`/`layer`, `S.cell` updates
  them, `start_graphics(layer=, cell=)`.
- **`transport/viewers.py`**: `_layer_env` (graphics mode, client offered a layer, the grid fits the framebuffer, no failed
  pump: else None, text), `_layer` (S1, boxes in pixels, pump start/replace/stop, `LayerScene.set`, mirror), `_is_layer`
  (`gfx_key[0] == "layer"`). The end-of-pass "stop the pump when text was painted" does not apply to a layer.
- **`plugins/_camera.py`** `CameraWidget`, registered as `camera` in `homeassistant`, `camera`, `protect`: options
  `camera`, `fit`, `interval` (default 5 s), `caption`, `sharpen`; text `[camera Driveway] 12:03:04 640x360`,
  `... no picture yet`, `... text display`; a text display never causes a fetch (only `pixel_state` calls `hub.want`).
- **Client**: `Graphics.cell_size/layer_cell/hello(cols, rows)/on_g_layer/reblit/end_session`, `class Layer` (shadow,
  `put`, `reblit`), `Client` calls `reblit` after every `D` and on VT acquire, `status()` carries `cell`.
- **`plugins/clock.py`** `ClockWidget` is a pixel box (#157): options `style: digital|analog` (pixel face; text styles unchanged)
  and `pixels: auto|off`; the token is `(face, time shown, AM/PM, date, colours)`, so an unchanged second costs nothing;
  `render/gfx/clockface.py` draws it; the widget has an `options_schema`. `PixelEnv.fg/bg/accent` now come from the display's
  theme, slots 15/0/6 through `Theme.remap()` (`_layer_env(v, now, theme)`).
- **Core `qr` box** is a pixel box (#367): `render/qrwidget.py` `QrPixels` (made by `layout._draw_qr_box` when the page is
  rendered with `pixels` and the option `pixels` is not `off`/`false`; `view` is None), token `("qr", sha256 of the modules,
  caption, invert)` (never the payload), `render/gfx/qrpic.py` draws whole-pixel modules as large as the box allows; a
  notice (`qr: set ...`) is text.
- **Core `history` box** is a pixel box (#162): `render/historypixels.py` (`history_model` reads the rows of every source
  in the render pass, `HistoryPixels` made by `layout._draw_weather_box` when the page is rendered with `pixels` and the
  option `pixels` is not `off`/`false`; `view` is None), token `("history", model, colours)` with the time axis quantised
  to the minute and at most 480 points per row; `render/gfx/historypic.py` draws it.
- Tests: `tests/render/test_history_pixels.py`, `tests/render/test_qr_pixels.py`, `tests/render/gfx/test_clockface.py`, `tests/transport/test_clock_layer.py`, `tests/render/test_pixel_layout.py`, `tests/render/gfx/test_layer.py`, `tests/transport/test_layer.py`,
  `tests/client/test_layer.py`, `tests/client/test_layer_e2e.py`, goldens `tests/plugins/golden/*_camera.txt`.

### 16.y Core `value` widget (issue #158)

`render/valuewidget.py` draws the core box `value` (like `problems`, handled in `render/layout.py` `_draw_value_box`, no
source prefix). `OPTIONS_SCHEMA` is checked by `core/pageoptions.py` on writes and loads (`widget == "value"`). `read()`
turns one spec (`source`, `fact`|`item`, `label`, `unit`, `unit_fact`, `digits`, `format`, `thresholds`, `min`/`max`, `trend`) into a
`Reading` (digits, text, unit, colour, dim, bar fraction, trend); `draw_single` fits the digits with
`render/bignum.py` `fit_best` (unit beside, else below; label above; bar under); `values: [...]` draws
`plugins/_common.draw_tile_grid` (one digit size for all tiles), or one text row each when the box is too small for
tiles. The trend uses the source's history when a fact `<prefix>/value` has a list `<prefix>/spark` beside it (Home
Assistant), else up to ten minutes of samples per `(source, key)` kept in memory, taken while the page renders. The
box border follows the problems of the items read (`facts` have none) and `core/dashboards.holding_pages` counts a
`value` box for the sources it reads. Tests: `tests/render/test_value_widget.py`, goldens `tests/golden/value_*.txt`.

### 16.z Core `note` widget (issue #131)

`render/notewidget.py` draws the core box `note` (handled in `render/layout.py` `_draw_note_box`, no source prefix, a dim
single border). `OPTIONS_SCHEMA` (`text` required, `align`, `valign`, `colour`, `bold`, `big`) is checked by
`core/pageoptions.py` (`widget == "note"`). `big` uses `render/bignum.py` `fit_best` for a text of digits and `: . -` only.
`GET /api/v1/widgets` lists it with `source: null`. Tests: `tests/render/test_note_widget.py`.

### 16.z1 Core `template` widget (issue #200)

`core/template.py` is the expression language (hand-written parser, evaluator on the state store only; `render(text,
store, now)` never raises and returns `Seg`s plus error strings; `check(text)` syntax errors, unbalanced `{% if %}`
blocks included (issue #430); `referenced_sources`, conditions included). The text is split by a linear `str.find` scan
(no backtracking regex on user text).
`render/templatewidget.py` draws it (`render/layout.py` `_draw_template_box`, quiet border); `OPTIONS_SCHEMA` (`text`
required, `align`, `valign`, `colour`, `bold`) is checked by `core/pageoptions.py`. Sources read are found statically
(`settings/refs.py` `box_sources`, `core/dashboards.py` hold pages). `POST /api/v1/pages/template-preview`. Syntax and
functions: docs/plugins.md. Tests: `tests/render/test_template_widget.py`, `tests/web/test_template_preview.py`, goldens
`tests/golden/template_*.txt`.

### 16.z2 Core `strip` widget (issue #159)

`render/stripwidget.py` draws the core box `strip` (handled in `render/layout.py` `_draw_strip_box`, no border, exempt from
`MIN_BOX_H`). `OPTIONS_SCHEMA` is checked by `core/pageoptions.py`; `sources` are references like those of a `value` box
(`settings/refs.py` `box_sources`, `core/dashboards.holding_pages`). A source may publish the fact `strip` (short text) as
its cell; no plugin API change. Tests: `tests/render/test_strip_widget.py`, goldens `tests/golden/strip_*.txt`.

### 16.z3 Core `timeline` widget and incident history (issue #133)

`core/timeline.py` keeps `Store.timeline`: per source a list of segments `[start, end|None, level]` for the time the
source was not ok (level `WARN`, `CRIT`, `STALE` = stale/failed source or an unknown item; acked and muted problems still
count). Written on transitions only (`Store._observe` from `publish`, `set_source_status` and `tick`), bounded
(100 sources, 100 segments each, 31 days; dropping the oldest segments moves the start of that source's history past
them, so the time is not counted as up), only ids, times (whole seconds) and levels (no titles, details or secrets). Saved
as the `timeline` key of the runtime state (`Store.save`/`_load`; a bad entry is dropped; while an incident is open
`Store.tick` saves at least every 2 minutes; an incident open at the last save is closed there when ttywall was away for
more than 5 minutes). `Timeline.uptime(sid, window, now, strict)` is the percent
of the window (since first seen at most) not down (crit and stale; `strict` adds warn; time ttywall did not run counts as
up). `Store.view(sid).facts` gets `uptime_24h`, `uptime_7d`, `uptime_30d` (a fact of the plugin with that name wins), so
`value`/`template` boxes can show them.
`render/timelinewidget.py` draws the box `timeline` (`render/layout.py` `_draw_timeline_box`, quiet border):
header row (span, ticks, `now`), one row per source (label, bar of cells = worst level per slice, uptime of the window),
`+N more` when rows do not fit. With `glyphs.half_blocks` each cell is two slices: one problem half and one ok half draw
`▌`/`▐` in the problem's colour, two problem levels draw the worse. Characters come from the glyph profile's shades so it reads without colour (crit
`█`/`#` red, stale `░`/`.` grey, warn `▒`/`:` amber, ok a dim line). `OPTIONS_SCHEMA`: `sources`, `hours` (1-168),
`strict`, `hide_ok`, `uptime`, `objects`, `target`; checked by `core/pageoptions.py`, sources found by `settings/refs.py`.
The box `sla` (`draw_sla`, `_draw_sla_box`, `SLA_OPTIONS_SCHEMA`: `sources`, `window` 24h|7d|30d, `target`, `strict`,
`size`) draws one `KpiTile` per source (`plugins/_common.draw_tile_grid`) with `Timeline.uptime` of the window, green
at or above the target (default 99.9) and red below; one line per source when tiles do not fit. `Store.object_timeline` (a second `Timeline`, keys `source` + `\x1f` + item key, 300 objects of 30 segments, saved as `object_timeline` in the runtime state) records an object from its first problem on (keys longer than `MAX_OBJECT_KEY` are not tracked) and forgets it once it is ok or gone and its history aged out (31 days); both histories are written on transitions only, an ok source or object that stays ok causes no save; `objects: true` draws a row per object with a problem in the window (label = item title, `SRC/title` with several sources). `Store.annotations` (`core/timeline.py` `Annotations`, `[ts, kind, source]`, kinds `ack`/`mute`/`unmute`/`sched`, 200 entries, 31 days, saved as `annotations` in the runtime state) is fed by `ack`/`ack_many`/`ack_all`, `mute`/`unmute` (the end is recorded at mute time and moved to now on an early unmute) and `Scheduler._apply` via `Store.annotate`; option `annotations: true` draws them as a row of letters under the header. Tests:
`tests/render/test_timeline_widget.py`, goldens `tests/golden/timeline_*.txt`.

Added in #543. Options `columns` (`24h`/`7d`/`30d`, up to three further uptime columns, named in the header, dropped
from the right in a narrow box) and `pixels` (`auto`|`off`). On a graphics display that shows pixel boxes the bar area
alone is a `PixelMark` (`render/timelinebars.py` `TimelineBars`; labels, percentages and marks stay text, the mirror
and `/view` keep the text bars); level by colour (`PixelEnv.role` `state_ok`/`state_warn`/`state_crit`/`state_unknown`,
set from the theme) and by height (crit full, unknown three quarters and hatched, warn half). Web: `GET
/api/v1/incidents?hours=1..744&source=&limit=1..2000` (read role; `web/api_incidents.py`) answers `{from, to, hours,
sources: [{source, first, uptime, uptime_24h, uptime_7d, uptime_30d, segments: [{from, to|null, level}]}], incidents:
[{source, key, title, level, from, to|null}] (object history, newest first, `limit`), incidents_total, annotations}`;
level is `warn`, `crit` or `unknown`; only configured sources. The page `/incidents` (linked from Problems) draws the
same data.

### 16.z4 Core `backups` widget (issue #49)

`render/backupswidget.py` draws the core box `backups` (`render/layout.py` `_draw_backups_box`). Convention for sources
(no plugin API change): an item with labels `backup` (job name) and `backup_last_ok` (epoch seconds, empty = never). The
store (`core/backups.py`, `Store._effective`) turns such an item into a warn/crit problem by the `problems.backups` limits (#528; label `backup_judged` = the source judged the age, its severity stays). The widget uses the same limits unless the box sets `warn_age`/`crit_age` (per job through `jobs`). Source ids come from
`sources` (`settings/refs.py`, `core/dashboards.holding_pages`). Tests: `tests/render/test_backups_widget.py`, goldens
`tests/golden/backups_*.txt`.

## 18. Client update tracking (issue #154, part 1)

- **Hello**: `sha256` (client file) and `build` (`<state dir>/build`, written by the installer) kept by `transport/displayws.py`
  (`clientver.clean_hello`, malformed values dropped); `hello.gfx` also keeps `tc` (true colour) and `layer`. `Viewer.client_hello`.
- **Server side**: `web/clientpack.py` `build_id(root)`, `ClientPack.info()` -> `{version, sha256, build}`, `default_pack()`,
  `server_info()` (None without client files); the installer carries `BUILD=`.
- **`core/clientver.py`**: `assess(hello, server_info, wants)` -> `{status, label, outdated, client_version, client_sha256,
  client_build, server_version, server_build, missing, changes}`; status `up_to_date | update_available | newer | unknown |
  features_missing`; `outdated` = update_available or unknown (a hello exists). `wanted(display_cfg, effective_mode)` is what
  the display's settings ask for: `keys` unless its keyboard is `off`, `gfx` in graphics mode (then also true colour and the
  layer); only those can be "missing", each with the reason (`gfx_error`, no key input, `--view`). `changes` holds the build
  change and the reasons. `upgrade_command(url, installer_sha256)`: curl, `sha256sum -c` (as Add display), `--upgrade`.
- **API**: each display of `GET /api/v1/displays` has `client_status` (None until the display has connected);
  `_server_urls` gives `upgrade_command` and `client_build`.
- **MQTT**: per display binary_sensor `update_available` (`device_class: update`, diagnostic, `value_json.update_available`).
  Network checks (#364): per display binary_sensors `net_clock`, `net_gateway`, `net_dns` (`problem`, diagnostic; ON = the check
  failed) and sensor `net_link`, from `net` of the client's status frame (`_net_checks` in `control/mqtt.py`, state keys
  `net_*`); null (unknown) while the display is offline or did not report the value.
  Clock skew (#376): sensor `clock_skew` (whole seconds, device minus server, diagnostic, `_clock_skew`); the Displays page flags a
  clock from the smallest threshold of the enabled `displays` sources, `clock_warn` or `clock_crit` when the warning is 0
  (`clock_warn_seconds` in `web/pages.py`; 60 s without such a source, not flagged when both are 0); chart alert
  `TtywallDisplayClockOff` (`prometheusRule.clockSkewSeconds`).
  **Metric**: `ttywall_display_client_outdated{display}` (connected displays with a client hello).
- Tests: `tests/core/test_clientver.py`, `tests/web/test_displays_api.py`, `tests/control/test_mqtt.py`,
  `tests/transport/test_viewers.py`, `tests/client/test_unit.py`, `tests/e2e/test_web_displays.py`.

### 18.1 Client updates (issue #279; docs/display-device.md "Updating from the web interface")

- **Hint**: `ViewerRegistry.command_update_client(display)` -> `requested | not_allowed | not_connected | no_client |
  up_to_date`; sends `C {"update": {version, sha256}}` (`version` = the `VERSION` line of the served file,
  `ClientPack.info()["client_version"]`). One controller method `update_client(display, by, audit)` (actor audited as
  `client_update`); the server never does more than this.
- **Status**: `S update` cleaned by `clientver.clean_update` (closed states and reasons), `Viewer.update_note` holds the
  server's `requested` / `not_allowed` until the client reports the same `sha256`; recorded in `last_status.update` at
  once on a change. `clientver.update_text` is the line shown everywhere.
- **API**: `POST /api/v1/displays/{id}/client-update` (admin): 200 `{ok, result: requested|not_allowed}`, 409
  `not_connected | no_client | up_to_date`. `GET /api/v1/displays`: `client_update` `{state, reason, version, sha256,
  method, time, text}` or null, and `update_allowed` (the client's hello lists `update`).
- **Console rotation** (#543, wire 2.5 `C {"rotate"}`): `ViewerRegistry.command_console_rotate(display, turns)` ->
  `requested | not_supported | not_connected`; `console_rotation_of(display)` -> 0-3 or None (cannot be turned from
  here). `controller.console_rotate(display, turns, by, audit)`; API command `console_rotate` (409 `not_supported` /
  `not_connected`), display document `console_rotate` + `console_rotate_supported`; MQTT select `console_rotate`
  (`0`/`90`/`180`/`270`, state `not supported by this device` otherwise). Client: capability `rotate`, state file
  `<state dir>/rotate`, marker `$RUNTIME_DIRECTORY/rotate-ready` written by the root step `--apply-rotate`.
  Pixel boxes on a turned console: `GfxPump(layer=...)` takes upright boxes and turns them (`rotate_box`).
- **MQTT**: per display button `update_client` and sensor `client_update` (`value_json.client_update`, `none` when
  nothing to say).
- **Web**: badge link `#display=<id>&section=update`, section "Client update" of the display settings dialog, More menu.
- **Device files**: `/var/lib/ttywall/update/{client.new,request,connected}` (written by the client, hostile to the
  helper); `request` = `{"id": hex, "version": "x.y.z", "sha256": hex}`; `connected` = sha256 of the client that reached
  the server. `/var/lib/ttywall-update/{status.json,pending.json,previous,lock}` (root only). Units
  `ttywall-update.path` (`PathExists` of `request` and `pending.json`) and `ttywall-update.service` (no arguments).
- Tests: `tests/client/test_update.py`, `tests/installer/test_installer.py`.

## 19. Studio clock scene and the ntp source (issues #164, #165)

- `core/clockopts.py`: the `graphics: {scene: clock}` option. `normalise(g, default_tz, where)` returns the scene's options (colours as RGB
  tuples, preset `colour` red|amber|green|blue|white overridden per key by `digits`, `seconds_ring`, `hour_markers`, `seconds_digits`
  (`off` -> None), `unlit`, `background`; `zones` <= 4 `(label, tz)`; `lamps` <= 4 `(label, source, fact, item, on, colour)`;
  `countdown` `(label, "top-of-hour"|"at", epoch|None)`); everything hashable (part of the pump's key). `build_config` calls it, so a bad
  option is a `ConfigError` naming `pages.<name>.graphics.<option>`.
- `core/lamps.py`: `lamp_state(store, source, fact, item, on) -> True|False|None` (None: source stale, failed or missing, or no such fact).
  A fact lights when its text equals `on` (case ignored; `true` also matches on/yes/open/home/1), an item when its severity is `on` or worse.
- `render/gfx/studioclock.py` `ClockScene` (true colour; `make_scene("clock", w, h, fmt=..., **normalise(...))`): `render(t)` is a closed form
  of `t`, returns the same object while no slot changed; `set_alert`, `set_lamps(states)`. `transport/viewers.py` `clock_spec` /
  `_graphics_clock` (pump key tag `studioclock`, so a source id `clock` is never mistaken for it) feed the alert counts and the lamp states
  on every pass. `Keyboard.picture(v)` is `"clock"`; `core/keyboard.py` `clock_hints`, `gfx_key_help(..., clock=True)`.
- Web: the page editor's clock form (`web/static/clockpage.js`, kind `clock`, "New page" > "Clock page") edits the `graphics` option and
  keeps keys it does not show (zones, lamps, countdown). `POST /api/v1/pages/clock-preview` (admin, CSRF) `{"graphics": {...}, "width":
  160..1280}` -> `{"png": "data:image/png;base64,...", "width", "height"}`: the graphics preview (#243, `POST /pages/preview`) of a page that
  is only that clock, at 16:9; a bad option is 422 `invalid` with the option's path, no Pillow is 503.
- Text version: `render/studiotext.py` `draw_clock_text`, used by `render_page` for a clock page without boxes (text displays, mirror, `/view`,
  the web preview).
- `ntp` source (`plugins/ntp.py`, `plugins/_sntp.py`; docs/plugins/ntp.md): facts `targets` (rows), `lock` (`locked|free-run|unknown`),
  `offset_ms`, `stratum`, `refid`, `best`, `max_offset_ms`, `synced`, `reachable`, `total`, `summary`; items `target/<name>` and
  `clock/ttywall`. The clock's lamps read `lock` (`{label: NTP LOCK, source: <ntp id>, fact: lock, on: locked}`).

## 20. Message board (issue #130; user documentation in `docs/messages.md`)

- **`core/messages.py`**: `Message` (frozen: `id`, `text`, `title`, `severity` info|warn|crit, `created`, `expires`, `target`
  `all|display:<id>|dashboard:<id>`, `flash`, `bell` (#256: displays it is shown on ring once), `by`, `origin` web|api|mqtt; `matches(display, dashboard)`, `flashing(now)`,
  `public()` for the API), `MessageBoard` (`post`, `delete`, `clear`, `active(now)` newest first, `prune`, `to_doc`/`load`;
  `on_change` saves and wakes the render loop), `MessageRefused(code, message, status)` (422 `invalid`, 409 `board_full`,
  429 `rate_limited`), `banner_for(messages, now, flash_ok)` -> the hashable tuple `(severity, title, text, flash, more, id)` or `()`.
  Limits: text 300, title 40, default ttl 1 h, max 30 d, 100 on the board, 20 posts per minute per `origin:by`, a message stops
  flashing after 300 s. `Store.messages` is the board; `Store.save()` writes it as `messages` in the runtime state, `_load` reads it
  (a broken entry is skipped). Posting is not a configuration write (no `managed_by_file`, works read-only).
- **Controller**: `post_message(text, *, by, origin, config, audit, **fields)`, `delete_message(id)`, `clear_messages()`; the
  controller's `audit` hook (set by `app.py`) audits what comes in without the web (`message_post`, `message_delete`,
  `message_clear`); the web/API handlers audit themselves with the client address.
- **API** (`web/api_messages.py`): `GET /messages` (read), `POST /messages`, `DELETE /messages/{id}`, `DELETE /messages`
  (control). Unknown body fields are 422. Page `/messages` (nav entry for read; the form for control).
- **MQTT** (`control/mqtt.py`): `text` entities `message` on the server device and every display (`<instance>/message/set`,
  `<instance>/display/<id>/message/set`, state topics `.../message/state` = newest matching text), button `clear_messages`,
  sensor `messages`, `messages` in the state JSON. Command payload: plain text or a JSON object with `text` and optionally
  `title`, `severity`, `ttl`, `until`, `target`, `flash` (other keys: refused). A display topic forces its own display as target.
  `MqttBridge.handle_message(topic, payload, retain)` ignores a retained `message` or `clear_messages` command (a post
  is not idempotent).
- **Display**: `displays.<id>.messages` = `banner` (default) | `widget-only` | `off` (also in the assignment API/form).
  `ViewerRegistry._messages(v, now, no_flash)` returns `(messages, banner)` for a viewer: targets by display and the
  display's effective dashboard, per-viewer `msg_dismissed` (ids, memory only), `Viewer.msg_banner` (the tuple shown now).
  `HeaderInfo.banner` and `.messages` carry them into `render_page`, which draws the banner (`render/messages.py`
  `banner_height`, `draw_banner`; 1 to 3 rows, never when the area has fewer than 5 rows or the screen fewer than 20 columns)
  and shrinks the page area; the `messages` box is drawn by `_draw_messages_box` (options: `limit` 1-50). Graphics scenes get
  `set_banner(tuple)` (radar and camera scenes draw a bar across the top, two flash phases); the layer scene's text carries
  it; `render/messages.py` `picture_line` fits their one line (ellipsis, `+N more` kept). `web/api_layout.render_preview`
  takes `banner`/`messages`: `/api/v1/view?dashboard=` passes the messages for all displays and that dashboard (steady),
  editor previews list every active message in the `messages` box (no banner).
  Flash: banner flash is on only when the message flashes, flashing is enabled, the store is not muted and the display
  does not have flash off; two phases of the page's phase.
- **Keys**: `x` is built in (`msg_dismiss`, PAGE context, navigate mode) and Esc resolves to it while a banner is shown
  (`resolve(..., banner=True)` is tried before everything else); a keyboard page change (`Keyboard._go`) dismisses all of
  the display's messages. `x` is no longer free for custom keys (validated through `key_error`).
- Tests: `tests/core/test_messages.py`, `tests/web/test_messages_api.py`, `tests/control/test_messages_mqtt.py`,
  `tests/transport/test_messages_display.py` (goldens `tests/golden/keys/banner_*`, `widget_*`),
  `tests/render/gfx/test_banner.py`, `tests/e2e/test_web_messages.py`.

## 21. Timers, countdowns and stopwatches (issue #105; docs/plugins/timer.md)

- **`core/timers.py`**: `TimerDef` (from the options of a `timer` source: `parse_defs(source, options, default_tz)`,
  `make_def` raises `ValueError(<option>)`), `TimerEngine(clock, state=, save=, default_tz=)` with `configure(source, defs)`,
  `command(key, action, value, by=)` (`start|pause|resume|cancel|add|label`, raises `TimerError(code, message)`),
  `quick(label, seconds, source=, by=)`, `tick() -> [Event]` (idempotent: fires what finished, drops quick timers ten
  minutes after they finished), `rows(source)` / `row(def)`, `items(source)`, `live()`, `snapshot()` / `flush()` (the state,
  saved through `save`), `add_listener(fn)` (events; `Event.bell` from `TimerDef.bell`, quick timers true: `ViewerRegistry.on_timer_event` rings, #256), `add_waker(fn)`. `describe(row, now)` gives `state`, `value`, `progress`,
  `digits` (the days alone from a day on), `text`, `days` (the line under day digits) for any row (an engine row or a Home Assistant one). `countdown_window(def, now)` does the repeat
  arithmetic in wall-clock time (DST-safe); a daily repeat may carry `days` (`TimerDef.days`, written `"mon,tue"`, #204). `install(engine)` / `engine()` are the process-wide instance.
- **Key** of a timer: `<source>/<id>`; quick timers are `<source>/q<n>`.
- **State**: `Store.timers_state` (a key of the runtime state, `Store.save_timers`): END times, paused remainders, labels,
  quick timers, last fired moments. Losing it only loses running timers.
- **Controller**: `StoreController.timer_command(key, action, value, by=)` and `quick_timer(label, seconds, source=, by=)`
  (`controller.timers` is the engine); callers: MQTT (`MQTT command`), the web API (`web (<user>)`), the display keyboard
  (`keyboard at <display>`).
- **Plugin** `plugins/timer.py`: facts `timers` (rows), `tick` (changes each second while something counts), `count`,
  `running`, `finished`, `next_end`; items `<id>/finished` and `<id>/ending` (off by default); widgets `big`, `list`, `tile`
  (`rows_for(view, options)`; `from` reads the `timers` fact of other sources through `timer.set_store(store)`).
  `homeassistant` publishes a `timers` fact (rows with `ha: true`) for selected `timer.*`, `input_datetime` and
  timestamp sensors.
- **MQTT** (`control/mqtt.py`): `timer_defs(config)`, per timer a device with the entities of docs/plugins/timer.md, topics
  `<instance>/timer/<source>/<id>/{state,event,<entity>/set|state}`, server entities `quick_label`, `quick_minutes`,
  `quick_start` (when a `timer` source exists: `has_timer_source`), `<instance>/timer_event` for every finish; `timer_messages(...)` builds the states (`Remaining` quantised by
  `_quant`).
- **API** (`web/api_timers.py`): `GET /api/v1/timers` (read), `POST /api/v1/timers/{source}/{id}/{action}` and `POST
  /api/v1/timers/quick` (control, audited `timer_command` / `timer_quick`); page `/timers`; definitions are edited with
  `PUT /api/v1/plugins/<id>`. The page (#204) has the
  shared side menu (`SIDE_MENUS["Timers"]`; viewers get running, quick and Home Assistant only) and is given, at page
  load, `boxes` (the `timer.*` boxes of all pages with the displays that show them) and `ha` (the `timers` facts of
  `homeassistant` sources); neither is a new API.
- **Keyboard** (`core/keyboard.py` BOX context, `transport/keysession.py`): `s`, `p`, `c`, `+` in the details of a timer box,
  operate mode only (`timer_start|timer_pause|timer_cancel|timer_add`).
- Tests: `tests/timer/`, `tests/plugins/test_timer.py` (+ goldens `timer_*`), `tests/control/test_timer_mqtt.py`,
  `tests/web/test_timers_api.py`, `tests/transport/test_timer_keys.py`, `tests/e2e/test_web_timers.py`.

### 21.1 Built-in `self` source in `GET /api/v1/plugins` (#474)

While the built-in `self` source runs (`builtin_self_wanted`), `GET /api/v1/plugins` lists it first, as a row of the
usual shape with `origin: "builtin"`, `locked: true`, `builtin: true` (stored rows: `false`), no secrets, and `id_taken` (a disabled stored
`self` holds the id). It is not stored: exports, backups and `GET /plugins/self` (which answers the stored source, or
404) do not include it. Built by `web/api_config.py` `builtin_api_doc`; schema `SourceRow` in `web/openapi_schemas.py`.

## 22. OpenAPI description (#79)

`web/openapi.py` builds an OpenAPI 3.0 document from the aiohttp route table (method, path, path parameters, the
handler's `require`/`public` role) plus `SUMMARIES`. `web/openapi_schemas.py` holds the rest, types only and no
example values: `RESPONSES` (`"METHOD /path"` -> status and schema; `ALSO_CREATED`/`ALSO_OK` name the other status a route
may answer), `REQUESTS` (typed JSON request bodies with `required`; `MULTIPART` describes the restore upload),
`NON_JSON` (the answers that are not JSON: `GET /events` `text/event-stream`, the font preview `image/png`,
`GET /display/ws` WebSocket upgrade 101, the YAML export and the backup archives) and `PENDING` (routes without a schema;
empty). Served at `GET /api/v1/openapi.json` (read role). `scripts/gen-api-docs.py` renders `docs/api.md` from it.
`tests/web/test_openapi.py` fails for a route in none of `RESPONSES`/`NON_JSON`/`PENDING`, for a route without a summary and
for a stale `docs/api.md`; `tests/web/test_openapi_conformance.py` calls every typed route and checks the live answer
against its schema (undeclared keys fail too).

### 16.z Core `qr` widget (issue #132)

`render/qrencode.py` is a pure-Python QR encoder (byte mode, versions 1-40 = 2953 bytes at level L, levels L/M/Q/H, all
eight masks scored); `render/qrwidget.py` draws the core box `qr` (`render/layout.py` `_draw_qr_box`, `widget == "qr"` in
`core/pageoptions.py`, `GET /api/v1/widgets` lists it with `source: null`). Half blocks (two modules per row) where
`glyphs.half_blocks`, else a full block twice per module; light 7, dark 0 (usable as background everywhere); quiet zone 4,
2 when the box is short, else the box says `qr: needs WxH`. Option `scale` (1-8 or `auto`, default 1) draws every module as a square of that many modules a side (a scale that
does not fit falls back to a smaller one). The password is only ever a reference: `password_secret` (a random name
`qr_xxxx`; the value is stored encrypted as secret kind `pages`, owner the page id, written with
`PUT/DELETE /api/v1/pages/{id}/secrets/{name}` `{"value"}`, never returned, read at draw time by `qrwidget.set_secret_lookup`
= `SettingsStore.page_secret`; a page write refuses a name the page does not own, a box that is removed or a page that
is deleted takes its value, a rename moves it; for a page that is not stored yet (#415) the PUT/DELETE answer 200 `{"stored": true, "pending": true}` and keep the value in `web/pending.py` `PendingSecrets` (memory only, per session or token, per page id, 1 h or until sign-out, at most 20), which the first `PUT /pages/{id}` moves into the settings store (a value no box names is dropped); the preview takes `page_id` for the page being edited, and for a page not stored yet draws its code with the session's pending values (`qrwidget.preview_pending`, a context variable for that one render; the value only reaches the browser inside the picture); `POST /pages/{id}/pending-secrets/move` `{"to"}` moves them when the Name changes before the first save (#462; 409 when `to` exists)) or
`password_file`/`password_env` (read at draw time with `config.get_secret`); `qrwidget.web_ref_errors` makes page writes,
imports and previews through the web interface refuse a reference no stored or file-declared page already has (a preview
would otherwise print any readable file as a code). Tests: `tests/render/test_qrencode.py` and `tests/render/qrdecode.py`
(a test-only decoder: format info, unmasking, zigzag, Reed-Solomon check, payload), `tests/render/test_qr_widget.py`
(decodes the drawn grid on every profile), goldens `tests/golden/qr_*.txt`.

The page editor shows these options as a form when a `note` box is selected (#201); other keys in the box options are kept.

## 23. Time series and the `graph` widget (#319; user documentation in `docs/graph.md`)

`core/state.py`: `Series(name, unit, points)` (points `(epoch s, value)`, sorted, finite, newest `MAX_SERIES_POINTS` = 2000 kept),
`Snapshot.series` (at most `MAX_SERIES` = 32; `partial` merges by name, else replaces), `Store._series`, `SourceView.series`
(read-only mapping). In memory only: not in the runtime state, backups or MQTT. A gap is missing points: the widget draws
nothing across two points more than 1.5 usual steps of that series apart (`graphpic.segments`). `render/graphwidget.py` `GraphWidget` is a core
widget a plugin lists in `widgets` (`unifi`, `selftest` do); its options are `OPTIONS_SCHEMA` (checked by `core/pageoptions.py`
like any plugin widget). It is a `PixelBox`: `pixel_state` is a token of the series' lengths/last points, the minute, the
zone, the options and `PixelEnv.colours`, so a quiet page redraws nothing and a minute tick redraws once;
`render/gfx/graphpic.py` `draw(w, h, GraphData)` is the picture (the owner-approved look, scaled by `min(w/1920, h/1080)`).
Text displays, the mirror and `/view` use `GraphWidget.render` (cells: big digits from 26 rows and 56 columns, a half-block
mirrored graph from `PixelCanvas`, a time axis under it from 8 graph rows, a latency line over the whole range (highest value per column) with `!` ticks for loss; from 40x8). Option `link` names the link in the subtitle; the page editor has a form for the options (#330). Theme pixel roles `graph_down`, `graph_up`, `graph_latency`,
`graph_loss` (`render/themes.py` `PIXEL_ROLE_DEFAULTS`, no console slot; `Theme.pixel_colours()` -> `PixelEnv.colours`).
`unifi` (classic API, option `wan_history`, default on) publishes `wan.rx`, `wan.rx_max`, `wan.tx`, `wan.tx_max` (bit/s),
`wan.latency`, `wan.latency_max` (ms) and `wan.loss` (%) from `GET <base>/v2/api/site/<site>/aggregated-dashboard?historySeconds=86400`
every 5 minutes; a failing or forbidden history never fails the source.
`snmp` and `mikrotik` (options `graphs` = `name=pattern` lines, `graph_step` 60-900 s, `sample_interval` 5-300 s) sample
octet counters themselves (`plugins/_rates.py`): series `<name>.rx`, `<name>.tx` (average per step) and `<name>.rx_max`,
`<name>.tx_max`. With `sample_interval` the source publishes partial snapshots holding only series between its polls.
`promql` (option `graphs`, `GET /api/v1/query_range`) and `influxdb` (InfluxQL, Flux, SQL) publish one series per
configured `name | options | query` line (`plugins/_series.py`: at most 16 lines; name `a` or `a.b`; the newest value is the fact
`<name>`). `influxdb` passes every query through `plugins/_influxguard.py` (reads only) in `check_config` and again before
sending; 2.x is the one `POST` (Flux has no `GET`).

### 23.1 Core weather widgets and the history graph (#162; user documentation in `docs/weather-widgets.md`)

`render/weatherwidgets.py`: the core widgets `wind`, `trend`, `suntimes`, `forecast`, `history` (drawn by `draw_weather(widget, canvas, store, options, now)`, option
schemas in `SCHEMAS`, sources read by `shown_sources`, registered like `value` in `render/layout.py`, `core/pageoptions.py`, `core/dashboards.py`,
`settings/refs.py`, `core/pagelayout.py`, `web/api_layout.py`). Facts are read by key with the defaults of `weatherflow`/`weather`; series come from
`view.series` or from an evenly spaced list fact ending now. Stale data (state not fresh, or older than `stale`) shows `---` in dim. Text only; the
pixel versions (#564, #568) reuse the helpers (`row_points`, `nice_range`, `extremes`, `age_line`, `tendency`, `sun_times`).

## 24. Inbound webhooks (#151; user documentation in `docs/webhooks.md`)

`core/webhooks.py`: the condition language (`parse_condition`, `Condition.test`, `fill`), the document (`parse_hook` ->
`Webhook`/`Rule`, `Config.webhooks`, `webhooks:` in the bootstrap file, object kind `webhooks`, table added by schema
migration 3) and `WebhookHub` (one per server, made on first use in `web/api_webhooks.get_hub`, kept in
`WebContext.webhooks`). A hook document holds `title`, `enabled`, `preset`, `secret_sha256` (set by the server; the API
refuses it in a body and keeps the stored one), `allow_ips`, `rate`, `rules[{name, when, displays, cooldown, for, do}]`; its
signing secret is a stored secret (kind `webhooks`, owner the id, name `signing_secret`).

* `WebhookHub.receive(hook_id, secret, raw, ip=, signature=)` is the only unauthenticated write: per-address rate limit,
  constant-time secret compare (unknown/wrong/disabled all `Refused(404)`), allow-list, 64 KiB, signature, per-hook rate,
  JSON object, then `process`. It raises `Refused(status, code, message, result, hook)`; `result` is the metric label.
* `process(hook, body, ip=, run=)` evaluates the rules; with `run` it acts through the `StoreController` with
  `by="webhook <id>"` (commands, provenance) and audits `webhook_fire` as actor `webhook <id>`. The message action posts
  with origin `webhook`. `for` keeps `(display, property) -> previous value + the provenance stamp`; `tick()` (armed with
  `loop.call_later`, callable by hand) restores it only when the stamp is still the latest on that property.
* Routes: `POST /api/v1/hooks/{id}/{secret}` (public, ungated by roles), `GET /webhooks`, `PUT|DELETE /webhooks/{id}`,
  `POST /webhooks/{id}/regenerate|test`, `PUT|DELETE /webhooks/{id}/signing-secret` (admin). `PUT` of a new id answers 201 with
  `secret` and `url` once. The Webhooks section of Settings (`/settings#webhooks`; `/webhooks` redirects there) and `static/webhooks.js` use them.
* `ViewerRegistry.current_page(display)` gives the page a connected display shows (what `for:` restores when the display has
  no stored page).

## 25. Screensavers (issue #89; user documentation in `docs/screensavers.md`)

- `core/screensaver.py`: names (`SAVERS`, `STYLES` = off + savers + random), `ScreensaverConfig` (`displays.<id>.screensaver`:
  `style`, `after` minutes, `fps`, `max_kbytes`, `blocked_by`, `interrupt_on`, `resume_after`, `with_problems` (#792), `allow_heavy`, `playlist`, `every` (#556), `options` (of external savers); JSON schema in `SCHEMA`), `effective(config, state, display)` -> (style, forced):
  the display-state override `screensaver` (command, MQTT select, schedule) wins over the setting, which wins over the effective
  dashboard's `screensaver` when the display's own style is `off` (#556); an override starts the saver after `FORCED_AFTER` (30 s)
  quiet, the setting after `after` minutes. `settings(config, display, state=None)`: the display's options with the display-state
  overrides `ss_after`, `ss_resume_after`, `ss_every` (minutes, 0-1440), `ss_blocked_acked`, `ss_allow_heavy` (bool),
  `ss_interrupt_on` (an `INTERRUPT_CHOICES` label) and `ss_playlist` (`a,b` or `all`) applied (#556). `Store.clear_since`:
  since when no unacknowledged problem is open (None while one is, or a source has not reported yet); in memory only. The
  status line and the client's `since` use it, and send none when it is a day or more old.
- External savers (#89): `render/extsaver.py` (`Screensaver`, `SaverContext`, exported by `ttywall.plugin_api` since 1.16;
  their own `api = 1`). Discovery: entry-point group `ttywall.screensavers` and the files of `TTYWALL_PLUGIN_DIRS`, both from
  `load_registry`. Style name `x-<name>`, registered in `savers.EXTERNAL` and `core.screensaver` (`available()`, `styles()`:
  commands, preview, MQTT options, web option lists). Settings accept any `x-<name>` (`is_style`), installed or not; a missing
  one behaves as `off` with `reason: not_installed`. The wrapper draws on a canvas of its own, replaces glyphs outside the
  profile, masks colours, and raises (hence `failed`) over the time budget.
- Options of an external saver (plugin API 1.17): `Screensaver.options_schema`, checked at registration
  (`check_options_schema`: flat, at most 16 of string/integer/number/boolean); `ScreensaverConfig.options`
  (`{style: {name: value}}`); `option_values(style, raw)` -> (defaults + fitting values, what was wrong), used by
  `_screensaver` (a change starts the saver again), the preview (`options` in the body, else the display's) and
  `display_assign` (422 for a wrong value of an installed saver; those of one not installed are kept). The web form is
  made by `config.js` with the source forms' generator from `external_saver_options()`.
- `render/savers.py`: `Saver(cols, rows, glyphs, seed)` with `step()` (one tick, no clock) and `draw(grid, top)`; `REGISTRY`,
  `make(name, ...)`, `status_row`. Seeded `random.Random`; glyphs per profile (7-bit: ASCII only); console colours 0-15 only.
- `transport/viewers.py` `ViewerRegistry._screensaver` (called per viewer in `render_pass` before any page work): blocking
  conditions in `_saver_blocked`, frame clock `Viewer.ss_next` (the run loop wakes for `saver_due`), byte budget over a 5 s
  window, `end_saver` (called by `Keyboard.on_key`: the key is swallowed), `saver_state(display)` for the web interface.
  `Keyboard.sync_any(v)` (each pass, after `_screensaver`) sends `C {"keys": {"send": <sent_keys>, "any": bool}}` when
  `Viewer.saver` starts or ends (only with cap `keys` and a control channel; `Viewer.sent_any`); `on_key(v, "any")` ends
  the saver whatever the keyboard setting, and is `ignored` with no saver showing (wire 4.3a, #556).
- A key that ends a saver (`end_saver`) calls the controller's `end_screensaver(display)` (#902): a `screensaver` state set
  by a command is cleared (provenance `keyboard at <display>`; rotation and page untouched); one set by a schedule
  (provenance starts `schedules.SCHEDULE_BY`) and an `off` stay.
- Controller `set_screensaver(display, style|None)`, `set_screensaver_option(display, after|resume_after|every|blocked_acked|allow_heavy|interrupt_on|playlist, value|None)`
  (#556); schedule property `screensaver`; MQTT select `screensaver` (`<prefix>/display/<id>/screensaver/set|state`), numbers
  `ss_after` and `ss_resume_after` (minutes) and switch `ss_blocked_acked`, and (discovery `enabled_by_default: false`)
  select `ss_interrupt_on`, text `ss_playlist`, number `ss_every`, switch `ss_allow_heavy` (same topic pattern, #556); API: assignment field `screensaver` (object or null), display command
  `screensaver`, display document fields `screensaver` and `effective.screensaver` (`style`, `showing`, `reason`:
  `off|not_installed|no_page|page_unfit|not_connected|failed|problem|message|key|other|waiting`).
- Pixel savers (#793, wire 2.5a): `PIXEL_SAVERS`, `SPEEDS`, `ScreensaverConfig.speed` (a text saver takes 0.5/1/2 steps a
  frame) and `.pixel_fps`. `Viewer.pixel_savers` (hello `savers`, only with caps `gfx` and `saver`), `Viewer.saver_pixels`
  (None = a text saver or none; else what the client was last told). `ViewerRegistry._draws_pixels` (style offered, `gfx`,
  effective mode graphics), `_saver_tell` (sends on change; renders the text frame once a second into `last_grid` for the
  mirror, never sent), `_saver_pixels_off` (clear + `C {"saver": null}`; from `_saver_end`, also on screen off and joining a
  wall). An `S` with `saver_error` empties `pixel_savers` for the connection.
- Client (`client/ttywall-tty`): `parse_saver`, `SaverCanvas` (rectangles and prepared bitmaps, rotation), one
  `PixelSaver` class per style (`draw(dt)`; boards of cells derive from `_CellSaver`, which writes only the cells a step touched), `LocalSaver` (animation + status line), `Client.saver_start/_loop/_stop`;
  `Graphics.busy` keeps `G off` from leaving graphics mode. Goldens: `tests/golden/client_savers/`. `fire` and `plasma`
  derive from `_ScaledSaver`: a low resolution picture of colour numbers, computed row by row as large integers (a pixel
  per byte) and scaled up by `SaverCanvas.picture`.
- Smooth drawing (#879): shapes are outlines, turned once into framebuffer bytes with coverage edges (`_cover`,
  `_Paint`, `_Kit`; rotation and pixel format are applied there). Moving sprites are composed off screen by `_Stage`
  (flyby, boids, aquarium), lines by `_Lines` (polylines, wireframe). What takes long to make is a generator that yields
  its cost; `_Prep` (one per saver) runs `BUDGET` units of them once a frame and keeps the results up to a byte limit
  (the larger of 8 MB and two screens; 16 MB for `starfield`). A thing that is not ready yet is not drawn.
- `scribe` (#889): the saver trains a small network while it runs. Client: `ScribeSaver` keeps light as one number of
  0..126 a pixel (a row of a dab is compared with the buffer as one large integer), the teacher's trace in a second
  buffer, sparks and the pen as an overlay applied when a row is shown, and flies a finished character as runs of equal
  brightness scaled to any size. Server (text version): `savers.Scribe` with its own copy of the network in
  `render/scribenet.py` (the client is one file). A client that does not list the style gets the text version.
- `orb` (#892): the client's `OrbSaver` keeps a Hopfield memory of up to 900 units on a sphere. The sphere is put
  together behind the screen (a buffer of its own box) 30 times a second and the rows of its disc are copied out; a
  point over the lit middle is made again, blended with the light there; the faint points at the sides and the ring are
  drawn on the screen outside the disc. Server (text version): `savers.Orb` with its own copy of the memory in
  `render/orbnet.py`.
- Page savers (#905): style `page:<name>` (`core.screensaver.page_of`, `page_styles` without game pages,
  `styles(pages)`), accepted by the settings whether the page exists or not (schema pattern, also in `playlist`,
  dashboards and schedules). `ViewerRegistry` keeps a `PageSaver` in `Viewer.saver`; `render_pass` draws that page
  through the normal page path (text, pixel boxes, graphics scenes, photo demand) with `v.page`, `v.keys` swapped for
  that pass only, so page state, provenance, MQTT and API see the page underneath. Rotation is held and the rest of
  the dwell restored (`ss_rot`). `_page_refused` -> reason `no_page` | `page_unfit` (game, `min_size`); `random` picks
  a page only from the playlist. Status line: a row of the grid (`_with_status`) and, for a graphics scene,
  `GfxPump.set_status` (`render/gfx/status.py`, drawn on a copy before rotation). Key ends it as any saver (#902);
  screen off ends it. No wire or client change. `rename_page` rewrites `page:` references (a commanded style and playlist: `Store.rename_saver_page`), `page_usage` counts them;
  the assignment PUT refuses a newly named page that does not exist (422); the preview returns the text version.
- Pixel preview (#89): `POST /api/v1/screensaver/preview` (optional `mode`, else the display's) adds `pixel`
  (`{src, exact}` or null): a still `web/static/savers/<style>-<built-in theme>.webp`, made by
  `scripts/gfx-screenshots.py --savers-only` with the client's code, so the server runs none of it. null for text mode, a
  text-only style, or a connected client that does not list the style (`ViewerRegistry.client_savers`); `exact: false` for
  a custom theme (default colours). Savers drawn in pixels are on black: `themes.for_saver` replaces a light theme by the
  default one, for the display (`_saver_tell`) and the preview. `savers/source.sha256` (`clientpack.saver_pictures_digest`: the client's saver code and
  the built-in palettes) makes a test fail when the pictures are stale.

## 26. Box appearance (#92)

`render/appearance.py`: `APPEARANCE_SCHEMA`, `parse_appearance` (tolerant, used when drawing), `check_appearance`
(`(option, message)` pairs, used by `core/pageoptions.option_errors` on every write; the error path starts at `appearance`),
`draw_frame` (called by `layout._frame` for every widget box; `W.BorderStyle.state` tells it the alert state). The page editor
reads the schema from the layout data (`appearance_schema`, and `defaults_schema` for the page and theme forms). #535:
`merge_defaults(box, page, theme)` (box > page > theme, tolerant) is applied by `layout.parse_page(name, raw, look)`; `look` is
`TermProfile.look`, set by `themes.apply_profile` from `Theme.appearance` (a theme document key `appearance`, checked by
`check_appearance(..., DEFAULT_PROPS)`). `fill_box` paints cells with background 0 with the role slot `V_FILL` (24, theme role
`fill`, 0-7). Page key `appearance` is in `CONFIG_SCHEMA` (a test keeps it equal to `DEFAULT_PROPS`). See docs/architecture.md 17.7.

## 27. Source data on the Overview page (#550)

`GET /api/v1/plugins/{id}/data` (role read, 404 for a source the store does not know): state, `last_ok`, `age`, `last_error` (URL
credentials masked), `interval`, `items` (key, severity, title, detail, since, acked; at most 500, `items_total`), `facts` (key, value as
text up to 300 characters, lists and mappings as JSON text; at most 500, `facts_total`), `series` (name, unit, count, latest, at most 60
points thinned for a sparkline) and `pages` (ids of the pages that use the source). All text has control characters made visible. Options and
secrets are never part of it. `web/static/sourcedata.js` shows it in a dialog from an Overview source row (refreshed every 5 s while open);
the edit link `sources#edit=<id>` (admins only) opens that source's editor on the Sources page.

The page itself (#758): `GET /` renders four tiles (problems, sources, displays, MQTT) and the displays and sources tables. A tile is a
link only when the user may open its target (a viewer gets the Problems link and each display's `view?display=<id>`, nothing else; no
warnings, no broker host). `static/app.js` keeps it current from `GET /api/v1/events`, row by row and in place, so focus and scroll stay.
For that, `/api/v1/state` and the `state` event add per display `name`, `enabled`, `dashboard` (in force, or null) and at the top
`mqtt` (`connected|disconnected|not configured|not running`; no host or error text). `/events` also looks at MQTT, displays, source
states and mute at each keep-alive (15 s) and sends the document if they changed without a new store version.

## 28. The weather scene (#599; user documentation in `docs/weather.md`)

Page option `graphics: {scene: weather, style: dashboard|pro, source, forecast?, title?, ...}`, rules in `core/weatheropts.py`
(`normalise`, checked by `build_config`). `render.gfx.make_scene("weather", w, h, fmt=, **options)` returns a `WeatherScene`
(`render/gfx/weather.py`, true colour like the clock): inputs `set_data(facts, fc_facts)` (the facts of the page's source and of the
forecast source, fed by `ViewerRegistry._graphics_weather` whenever a source's `last_ok`/state changes), `set_alert`, `set_banner`,
`set_hints`, `set_help`, `set_motion(bool)`, `set_motion_scale(0..1)`; `wants_motion` is true while the picture has a windsock. The
scene never sees a source, only facts, through `render/gfx/weatherdata.py` (`dash_data`, `pro_data`: the contract in the units of
the design, missing = None, implausible readings = None). Display units (#587): the data stays in the design units (thresholds,
colours, bands); `core/wxunits.py` (`Units`, made from the normalised option tuple `units`: temperature, wind, pressure, rain,
distance, `""` = not set; in the data as `d["u"]`) converts each value once where the cards and `render/weathertext.py` write
it or place it on a fixed scale, and holds the scales per unit. The default returns values untouched. Boxes on ordinary
pages (#587) use the same option names (`render/boxunits.py`): a widget class declares `unit_quantities` and puts
`unit_options(...)` in its `options_schema`; `render/layout.py` then hands it a `SourceView` whose facts and unit facts are
already converted (`boxunits.box`, limits in the options converted too, unit options removed). The core text widgets
(`wind`, `trend`, `history`) and the Home Assistant `weather` widget convert the values they read with the same
`wxunits.source_conversion`. Thresholds, problems and published facts are never converted. Drawing: `wxcanvas.py` (canvas, palette, icons, windsock), `wxdash.py`,
`wxpro.py` (`make_data`, `draw_static`, `sock_spec`; a card that raises is replaced by `---`). The viewers key of the pump is
`("weather", options, fps, bandwidth)`; `Keyboard.picture` answers `"clock"` (page keys only). The text version is the page's boxes,
or `render/weathertext.py` for a page without boxes.

## 29. Game pages (#604; user documentation in `docs/games.md`)

A page option `game: {name, speed?, walls?}` for snake or `{name: paddle, speed?, players?, skill?, points?}` for paddle ball or `{name: maze, speed?, guards?, lives?}` for maze chase (`core/games/__init__.py` `normalise`, checked in `build_config` and so on every
settings write: unknown name or option, `speed` an integer 1-10, `walls` a boolean, `guards` and `lives` integers 1-5) makes the page a game; the page needs no
boxes. Engine: `core/games/snake.py` (`Snake`: `start`, `key(dir)`, `tick`, `interval`, `toggle_pause`, `frame()` -> hashable
`SnakeFrame`; no I/O, seeded `random.Random`); `core/games/paddle.py` (`Paddle`: same calls, `key('p1_up'|'p1_down'|'p2_up'|'p2_down')`, `PaddleFrame`); `core/games/maze.py` (`Maze`: same calls, `key(dir)`, `MazeFrame`); all engines have `name` and `record`, the number the per-display best keeps: score, longest rally). `game_action(key, state, game)` and `game_hints(state, game, players)` take the game name. Per viewer state: `KeyState.game` (`GameSession`: page, field size, engine, last key,
next step, why a server pause) in `transport/keysession.py`, gone on a page change, a resize and after `GAME_IDLE` (120 s) without a
key. Keys: `core.keyboard.game_action(key, state)`; the client is asked for `GAME_KEYS` only while a game page is on screen
(`Keyboard._names`, so `w`/`a`/`s`/`d` leave the device only then). Steps: `Keyboard.game_step` from `ViewerRegistry.render_pass`
(at most 4 steps per pass; the loop wakes at `game_due`); a message banner on screen or a new unacknowledged critical problem
(one not in `GameSession.crits`, the set the player last started or went on over) pauses a running game (`GameSession.why`); footer
hints `core.keyboard.game_hints`; `_rotate_due` skips a viewer with `game_active`. The drawing is `render/gamewidget.py` (called from
`render_page` with `HeaderInfo.game`); no wire change. Best score: `Store.game_high`/`set_game_high`, runtime state
`displays.<id>.games.<name>`.

Switch: `displays.<id>.games` (`off` default | `on`; `DisplayConfig.games`). `Config.page_names_for` leaves pages with a
`game` option out when off (unless nothing would remain), `ViewerRegistry.rotation_pages` also drops them from a
dashboard's own rotation list; `Keyboard.game_opts` is then None and `game_frame` returns `GAMES_OFF`. A wall follows its lead.

Pixels: `render_page(..., pixels=PixelEnv)` leaves the inside of a game's frame blank and appends a `PixelMark` (index
-1) with `render/gamewidget.py` `GamePixels` (token: game, frame, size, colours), drawn by `render/gfx/games.py` through
`LayerScene`. A layer with a box whose widget has `pixel_live` runs at the display's `fps` instead of 10. Words over the
field (start, pause, over) come from `overlay_lines`, shared with the text drawing.

## 30. Source pages (#742-#746; design notes in `docs/design/new-graphics.md`)

Graphics scenes that show one source: `graphics: {scene: <name>, source, ...}`. `core/pagescenes.py` `PAGE_SCENES` maps
a scene to its options module (`normalise(g, default_tz, where)` -> hashable dict with at least `source`, checked in
`build_config`; `widget_options(widget, options)`) and to the boxes of its text version (the source's own widgets on a
12x12 grid; used by `render_page` when the page has no `boxes`). `ViewerRegistry._graphics_page` runs the pump (key
`("page", scene, source, options, fps, kbs)`, keyboard class `clock`) and feeds the scene `set_alert`, `set_banner`,
`set_hints`, `set_help` and `set_data(SourceView | None)`. `render/gfx/pagekit.py` holds the shared parts: levels
`ok|info|warn|crit|unknown`, `sev_glyph`, `badge`, `card`, `header`, `footer`, `fit`, `strike`, and `PageScene`, whose
subclass implements `model(view, t)` (hashable; the picture is drawn again only when it changes) and `draw(canvas,
model)`, or subclasses `PartsScene` and implements `parts(model)` (each part drawn again only when its own key changes). The page editor's form is `web/static/boardpage.js` (one entry per scene). A new page adds: the `PAGE_SCENES`
entry and options module, the scene in `gfx.make_scene`, the `scene` enum (and any new option) in `config.py`, the form
entry, button and kind in `displays.html`/`config.js`/`app.css`.

Curve card (#806, `pagekit`; rules: `docs/design/style-guide.md`): `curve_card(c, x, y, w, h, label, Curve, note,
level, night)` draws one curve over time; `PartsScene.curve_parts(name, rect, label, Curve, note, level)` returns the
same card as parts, cut beside the "now" line, so that new values redraw only the head while the axes stay (a part whose
`draw` has `overlap = True` is drawn with a margin and cut, without a seam). `Curve(series, t0, t1, ...)` and
`Series(points, colour, name, forecast, line)` are hashable, so they can be part of a page's model. `points` are
`(epoch, value)` in time order; a value `None` or a hole longer than `max_gap` (2.5 usual steps) is a gap, never zero.
Modes: `stacked` (first series at the bottom; `line` series stay on top; a gap in a series is a gap in all above it, series
of a different step still add up, a negative value adds nothing; the forecast stack has only the series that have a forecast), `band` (typical low and
high), forecast (dashed), `dense` (the range of each pixel column); also `fill`, `daylight`, `peak`, `low`, `head`,
`vmin`, `vmax`. The time axis is local time in `tz` (23 and 25 hour days as they are), by day beyond 54 hours. The
energy page keeps its own two-lane day card: its picture stays as approved.

The card can also be named on itself instead of by a legend (#809, all off by default): `Curve.legend=False` (a
`line` series is then named at its line), `days` (day names and a line at midnight), `foot` (room left under the time
axis for the page), `hours_only`, `minor` (faint grid lines every N hours); `Series.name_size`, `name_at`, `name_ink`,
`forecast_name`, `forecast_name_at`, and `forecast_colour` and `dot` for a `line` series.

The card can also carry `marks`, thin dashed lines at a value with their word (#810), and `decimals` for the peak
and low words; both off by default. A mark further from every value than the values span is left out of the axis.

Scene `daypicture` (#827: `core/daypictureopts.py`, `core/daylog.py`, `render/gfx/daypicture.py`; user doc
`docs/daypicture.md`): options `source`, `title`, `inputs` (`{role: "<source>.<fact>"}`, roles `temperature`, `wind`,
`cloud`, `rain`, `solar`, `load`; `sources_of` and a rename include them), `keep_days` (1-7, default 6), `day` (0-7),
`temp_min`, `temp_max`, `power_max`, `tz`, `hour_format`, `alerts`. Unlike the other pages it shows a record of the
store's own: `Store.daylog` (`DayLog.tick` from `Store.tick`) keeps, per distinct `source|tz|inputs` of the configured
pages (at most 4), one int16 array of 288 five-minute means per role, a mask of the slots ttywall saw and the message
slots, compressed, in the runtime state key `daylog` (far below 64 KiB each). Default facts: `temperature` (`temp_unit`),
`wind` (`wind_unit`), `cloud_cover`, `rain_rate` or `precipitation` (the last 15 minutes, times 4) of `source`; `solar`
and `load` only through `inputs`. The scene gets `set_record(DayLog.record(...))` (days newest first, incidents from
`Store.timeline`) and `set_home` (memory only; `weather`, `metno`, `nws` and `weatherflow` call `remember_home`). The
text version is the core widgets `timeline` and `value` (`text_boxes` with an empty source id is a core widget).

Scene `rivers` (#810: `core/riversopts.py`, `render/gfx/rivers.py`, model `render/riversmodel.py`): options `source`,
`title`, `gauge` (name or station of the large one; default the first), `days` (3|5|7, default 5), `tz` (default: the
source's, else the server's), `hour_format`, `alerts`. It reads the facts `unit`, `tz` and `gauges` (per gauge `key`,
`id`, `name`, `river`, `level`, `at`, `old_after`, `rate`, `trend`, `flow`, `typical_low`, `typical_high`, `typical_by`,
`record`, `record_year`, `marks`, `change_24h`, `week_low`, `week_low_at`, `datum`, `error`) and the series
`level.<key>` of a `rivers` source. A reading older than `old_after` seconds, or a source that is not fresh, is drawn
grey with its time and without a trend.

Scene `garden` (#817: `core/gardenopts.py`, `render/gfx/garden.py`, model `render/gardenmodel.py`): options `source`,
`title`, `hour_format`, `alerts`; the time zone is the source's. It reads the facts `tz`, `place`, `read`, `air`,
`layers` (four of `{from, to, temp, moisture, temp_sensor, moisture_sensor}`), `soil_layer`, `probes`,
`probes_silent`, `dry_below`, `wet_above`, `night` (`from`, `to`, `air` and `ground` as `[epoch, °C]`, `low`, `low_at`,
`ground_low`), `frost`, `ground_frost`, `frost_below`, `ground_frost_below`, `water` (`days` of `{date, rain, et0}`, `count`, `rain`, `et0`,
`balance`, `missing`), `deficit`, `next_rain`, `hours` (`{t, rain, wind, calm, dry}`), `window` and `gdd` (`start`,
`base`, `total`, `today`, `lead`, `this`, `last`, `marks`, `error`) of a `garden` source. A source that is not fresh
keeps the water balance and the degree days and shows no current value. `Curve` gained `months` (by day: marks at the
month starts only) and `bare` (no card behind the plot), both off by default.

Scene `gridmix` (#809: `core/gridmixopts.py`, `render/gfx/gridmix.py`, model `render/gridmixmodel.py`, also used by the
`gridmix.mix` pixel box in `plugins/_grid_box.py`): options `source`, `title`, `tz` (default: the region's),
`hour_format`, `hero` (`renewable`|`wind_solar`|`carbon`), `stack` (source keys from the bottom up), `alerts`. It reads
the facts `provider`, `region`, `unit`, `at`, `mix`, `load_mw`, `renewable_pct`, `share_of`, `carbon_g_kwh`, `tz` and
the series `day.<source>`, `day.load`, `day.renewable`, `day.carbon`, `forecast.wind|solar|load|renewable|carbon` of a
`gridmix` source. The hourly lane is the renewable share, or the carbon intensity where only that is forecast. A source
that is not fresh, or a newest value 6 h old, draws grey with the reason. It also reads the facts
`missing` (`key`, `name`, `renewable`: sources not published yet, drawn `---`) and through them what the share leaves
out. A provider in `core/gridmixopts.NO_FORECAST` (`hydroquebec`) gets the last 24 hours up to `at` instead of today,
no lane, and one "Last 24 hours" card in place of greenest hours and tomorrow.

Scene `icinga` (#832: `core/icingaopts.py`, `render/gfx/icinga.py`, model `render/monitormodel.py`, also used by the
`icinga.status` widget and pixel box in `plugins/_icinga_box.py`): options `source`, `title`, `tz`, `hour_format`,
`hours` (6|12|24), `group_checks`, `agent_checks`, `outage_hosts`, `outage_problems`, `comments`, `alerts`. The model is not tied to
Icinga; another monitoring source can use it by publishing the same contract:

- problem items (severity warn or crit) with the labels `host`, `service` (the check's name; absent for a host),
  `state` (the source's word; `UNKNOWN` is drawn as unknown), `soft` (not counted), `parent` (key of the problem it is
  behind), `handled` (`ack`|`downtime`|`maintenance`), `handled_since` and `until` (epoch seconds as text), `comment`,
  `agent` (the kind of agent or connection failure; `agent_checks` or more services of one host with the same value are
  one cause; set it only when the check could not reach what it asks; icinga: `plugins/_agentfail.py`);
- facts `hosts_up`, `hosts_down`, `services_ok|warning|critical|unknown`, `soft`; health (each optional): `stream`
  (`connected`|`lost`|`polling`), `read_every` (s), `last_event` (epoch), `latency_avg`, `latency_max` (s),
  `late_checks`, `notifications`, `checks_off`, `flapping`, `flapping_name`, `endpoints`, `endpoints_connected`,
  `endpoints_missing`;
- history the source keeps itself (`plugins/_problem_day.py`): `history`, rows `(bucket epoch, critical, warning and
  unknown, handled, worst level that began 0-3, recovered)` in 5-minute buckets, 24 hours; `last_recovered`
  `(title, state word, when, lasted seconds)`.

The scene keeps at most `MAX_CAUSES` causes, so an outage of thousands of items draws like a small one.

Scene `bikeshare` (#821: `core/bikeshareopts.py`, `render/gfx/bikeshare.py`, model `render/bikesharemodel.py`, also used
by the `stations` text widget): options `source`, `title`, `tz`, `hour_format`, `alerts`. It reads the facts `stations`
(`[{key, name, bikes, ebikes, docks, broken, mark, since, reported, trend: [change, epoch], metres, walk_min}]`, nearest
first when the source has a place; a value the feed does not give is null; `mark` is `empty`, `full`, `few_bikes`,
`few_docks`, `closed`, `no_rentals`, `no_returns`, `missing` or empty), `updated` (epoch of the feed's station status)
and `system` of a `bikeshare` source. No count is shown when the source is not fresh or `updated` is more than 15
minutes old, and none for a station silent for 2 hours. The position is in no fact; distances are rounded to 10 m.

Scene `prayer` (#814: `core/prayeropts.py`, `render/gfx/prayer.py`, model `render/prayermodel.py`, also used by the
`prayer` text widgets): options `source`, `title`, `hour_format` (`inherit`: the source's, else the server's),
`alerts`; the time zone is the source's. It reads the facts `prayer_days` (yesterday, today and tomorrow: `{date, times: {fajr,
sunrise, dhuhr, asr, maghrib, isha: epoch|null}, from_table, moved, congregation: {prayer: epoch}, hijri: [d, m, y],
jumuah}`), `tz`, `time_format`, `place`, `method_title`, `angles`, `asr`, `high_latitude`, `calculated` and
`has_timetable` of a `prayer` source. The next prayer and the countdown come from the display's clock; when no day
is today, no time is shown. The position is in no fact.

Scene `rooms` (#811: `core/roomsopts.py`, `render/gfx/rooms.py`, model `render/roomsmodel.py`, also used by the
`rooms` text widgets): options `source`, `title`, `tz` (empty: the source's zone), `hour_format`, `turn` (5-120 s per
page when more than 8 rooms), `alerts`. It reads the facts `rooms` (`[{id, name, read, stale, since}]`, in the order
shown), `tz`, `free_text`, `soon_minutes`, `hide_empty`, `allday` (`notice`|`booking`), `busy_only`, `fetched` and
`time_format`, and the items with the labels `kind` = `event`, `room` (the id), `start`, `end`, `allday`, `speakers`.

Shared instruments (#994): `kind: instruments` on the source adds the fact `kind`, hides titles ("Busy") unless
`show_titles`, and configures the board `<source>/out` (kind `outoforder`, one list field `out` with columns `Name`,
`Note`; a new row must name a configured resource, once, with a note of at most 60 characters). A marked row carries
`out: <note>` in the `rooms` facts; an item of an event that matches `out_keywords` has the label `out: "1"` (title
"Out of order" when titles are hidden). `render/resourcemodel.py` has the state `out` (`Row.note`), which wins over a
booking and over "never read". A board change republishes the facts without a new poll. The `rooms` widget is a pixel
box (`render/gfx/roomsbox.py`).

Scene `museum` (#816: `core/museumopts.py`, `render/gfx/museum.py`): options `source`, `fit` (`fit|fill`),
`tz`, `hour_format`, `alerts`. The picture comes from `PhotoHub.picture_set` (section 36). It reads the facts `work`
(the photo id the words belong to), `title`, `artist`, `date`, `medium`, `museum`, `next_at` (epoch) and `credit` of a
`museum` source; the caption is kept per photo id, so the one on the screen never gets the next one's words. A picture
wider than 1.2:1 has its label below, any other beside it; it is never cropped with `fit`.

**Resource rows** (for #794, #822, #823 too). `render/resourcemodel.py`: `Resource(name, slots, stale_since, known)`
with `Slot(start, end, title, detail)` in epoch seconds; `row(resource, now, day_end=..., soon_s=0)` gives
`Row(name, state, now, until, next, slots, stale_since)`, `state` = `free`|`busy`|`soon`|`unknown`.
`render/gfx/resourcerows.py` draws it: `axis(now, tz, hours=7)` (the full hour before now plus `hours`),
`hour_scale`, `row(c, y, h, row, board, axis, hour_format)` (card with name, on-now column and time bar; `board` gives
`tz`, `now`, `free_text`, `state`, `age`), `now_line`, `heights(n)` for up to 8 rows. A page with other resources
builds its own rows and reuses these.

Scene `seismo` (#826: `core/seismoopts.py`, `render/gfx/seismo.py`, model `render/seismomodel.py`): options `source`,
`title`, `tz`, `hour_format`, `hours` (6|12|24), `gain` (`auto` or counts per line height), `hazards` (companion: a
`hazards` source; its items with label `kind: quake` are marked where the first waves are due), `alerts`. It reads the
facts `station`, `channel`, `rate`, `last`, `unit`, `scale` (counts per unit), `rms` (counts, last 60 s), `word`,
`usual` (`(lo, hi)` counts or none), `quarters` (`(epoch, sum of squares, samples, peak)` per quarter hour), `drum`
(`seismomodel.Trace` envelopes of 450 s in 0.75 s steps, 24 h; an unchanged one is the same object) and `live` (the
last 60 s in 0.1 s steps) of a `seismo` source. No severities.

Scene `makerspace` (#823: `core/makerspaceopts.py`, `render/gfx/makerspace.py`, model `render/makerspacemodel.py`):
options `source` (a `spaceapi` source), `title`, `subtitle`, `welcome`, `machines`, `calendar`, `printer`, `tz`,
`hour_format`, `alerts`; the companions are `calendar` (items of kind `event`) and `printer` (a `printer3d` source). It
reads the facts `space`, `open` (`true|false|null`), `since`, `message`, `readings`, `events`, `events_on`, `read`, `tz`.
`machines` is a list of `{name, source, fact|item|room, free, busy, out, note, note_fact, note_item}` (the value lists are
comma-separated text); `render/machinesmodel.py` turns a row into `free|busy|out|unknown` (unknown whenever the source is
not fresh or the value is none of the listed ones; `room` reads the resource rows of a `rooms` source). The same rows are
the option `rows` of the core box `machines`. A scene that needs views of sources named inside an option sets
`extra_sources`; the viewers hand them to `set_companions` as `source:<id>`, and `pagescenes.sources_of` counts them as
used by the page.

Scene `transit` (`core/transitopts.py`, `render/gfx/transit.py`, model `render/transitmodel.py`, also used by the
`transit.board` pixel box in `plugins/_transit_board.py`): options `source`, `title`, `stops`, `tz`, `hour_format`,
`alerts`. It reads the source's items and the facts `stops` (`[{id, name}]`), `look_ahead_minutes`, `feed_age`,
`static_names`, `cancelled`, `alerts`; the departure label `late` (`delay_warn_minutes`).

Scene `energy` (#743: `core/energyopts.py`, `render/gfx/energy.py`, model `render/energymodel.py`, also used by the
`energy.flow` pixel box of the `energy`, `enphase`, `fronius`, `p1`, `shelly_em`, `solaredge` and `victron` sources in `plugins/_energy_box.py`):
options `source`, `title`, `tz`, `hour_format`, `px_per_kw` (`auto`: fitted to the installation), `alerts`. It reads
the facts `<key>_kw`, `battery_pct`, `grid_ok`, `*_today_kwh`, the two shares, the items `grid`, `battery` and `data`,
and the day history those sources keep (`plugins/_energy_day.py`): series `day.pv`, `day.load`, `day.grid`,
`day.battery` (W) and `day.outage` (1 = grid down), one point per 5-minute epoch bucket (mean), 50 hours, saved in the
plugin state (at most once a minute and on a new bucket; a source's own saved values go in its `extra` key, used by
`p1` and `solaredge` for the day's start of the lifetime totals); facts `source_type` and `outage_since` (epoch). Local
midnight, the time zone and clock changes are applied when the picture is drawn.

Scene `observatory` (#802: `core/obsopts.py`, `render/gfx/observatory.py`, model `render/obsmodel.py`, sky
`render/obssky.py`): options `source`, `sky` (optional `sky` source, a companion), `title`, `east` (`left`|`right`),
`stars`, `tz`, `hour_format`, `alerts`. From the `sky` source (only while it is fresh) it reads `sky` (the Moon and
planets for the chart; with `ra`/`dec` also the targets, to name what a tracking mount points at: the nearest object
within 1 degree, the Moon 1.5, unless `target.name` is set) and `targets` (`name`, `type`, `const` of that object). The
text version adds `<sky>.altitude` beside the equipment. Pixel boxes `observatory.guiding` and `observatory.pointing`
(`plugins/_observatory_box.py`) see their own source only. It
reads the facts of `docs/plugins/observatory.md` (`adapters.*` tells which cards exist) and the items `adapter/*`,
`safety/monitor`, `guiding/*`, `mount/tracking`, `<device>/cooler|temperature|roof` for the levels. Read when a source
publishes them (the Alpaca and PHD2 adapters do not): `target.name`, `target.note`; `sequence.name`, `.exposure`,
`.total`, `.filter`, `.elapsed_s`, `.exposure_s`, `.ends_at` (epoch) and the parallel lists `.filters`, `.done`,
`.planned`, `.seconds`; `frame.hfr`, `.stars`, `.background`, `.filter`, `.exposure_s`, `.at` (epoch), `.hfr_history`.
The stars of the chart need no position: `obssky.tilt` derives the tilt of the sky from hour angle, declination,
altitude and azimuth of the tracking mount; `SkyTracker` keeps it and the sidereal time in memory only.

Scene `satellites` (`core/satopts.py`, `render/gfx/satellites.py`, model `render/satmodel.py`, also used by the
`satellites.sky` pixel box in `plugins/_satellites_pixels.py`): options `source`, `title`, `hours` (6|12|24|48, the
pass lane), `tz`, `hour_format`, `alerts`. It reads the facts `tracked`, `sats`, `passes`, `tracks`
(`[{norad, period, t0, step, points: [[lat, lon]]}]`, from element set and time only, never the observer),
`no_location`, `elements_age_days`, `min_elevation`, `hours`, `max_passes`, `stale_days`, `refresh_error`,
`refresh_tried`, `refresh_retry_s`, and the items `elements/stale`, decayed `sat/*` and `pass/*`. The countdown ticks
each second, so the scene draws the page in parts (`SatellitesScene.parts`: name, rectangle, key, draw) and redraws
only those whose key changed.

World map (`render/gfx/worldmap.py`, for this page and `hfprop`): `WorldMap(c, x, y, w, h, lon0, lat_top, lat_bot)` on a
`wxcanvas.C`; `base(when)` draws land (from `mapdata/world.bin`), graticule and day/twilight/night at `when` (5 minute
steps, cached per size; `tones=TONES_GREYLINE` = the stronger look with both edges of the twilight band drawn), `sun_mark()`, `xy(lat, lon)`, `runs`/`track(points, colour, width, dash)` (cut at the map
edge); `sun_point(when)`, `sun_altitude(lat, lon, sun)`.

Scene `hfprop` (#745: `core/hfpropopts.py`, `render/gfx/hfprop.py`, model `render/hfpropmodel.py`, also used by the
`hfprop.bands` pixel box in `plugins/_hfprop_box.py`): options `source`, `title`, `tz`, `hour_format`, `alerts`. It reads
the items `solar/k`, `solar/xray` (severity), `band/*`, `vhf/*` and the facts of `docs/plugins/hfprop.md`, including the
limits `warn_kp`, `crit_kp`, `warn_xray`, `crit_xray` when set. A source without `solar/`, `band/` or `vhf/` items is
reported as not an hfprop source; a source that is not fresh shows the reason and no values; a feed whose `updated` time
is 12 h old or more is marked "Old feed". The grey line uses the clock only and is drawn again every 5 minutes.

Scene `quakes` (#540: `core/quakeopts.py`, `render/gfx/quakes.py`, model `render/quakemodel.py`, also used by the
`hazards.region` widget): options `source`, `title`, `region` (a key of `quakeopts.REGIONS`, default `world`), `tz`,
`hour_format`, `alerts`. It reads only the facts `map_quakes`, `map_period`, `map_min_magnitude` and the item
`quakes/error`: the quakes of the whole feed, not filtered by the source's location and without distances, so the
region is the only thing the picture takes from the user. `WorldMap(..., lon0, span=)` draws a region (`span` degrees
of longitude, default 360; below 360 no coast line along the date line).

A scene may name **companion sources** (#800): `PageScene.companions` in `core/pagescenes.py` lists the options that
name them. The viewer passes their views with `set_companions({option: SourceView | None})` (only the options the page
gives), `sources_of(graphics)` is used by hold-on-problem, the reference checks and source renames, and the options
module may give `text_boxes(options)` as `(source, widget, x, y, w, h, options)`.

Scene `tonight` (#800: `core/tonightopts.py`, `render/gfx/tonight.py`, model `render/tonightmodel.py`, also used by the
`sky.tonight` pixel box): options `source` (a `sky` source), `conditions` (`skycast`), `satellites`, `space`
(`hazards`), `title`, `pinned` (at most 5 target ids), `tz` (default: the sky source's zone, else the server's),
`hour_format`, `alerts`. From `sky` it reads the night facts, `targets`, `planets`, `moon_curve` and the `curve` of
each (they start an hour before sunset and end an hour after sunrise; the text of `sky.altitude` cuts them to
sunset-sunrise, its pixel box, the same chart over the same axis, does not) and
`target_list` (the ids as one text, for the page editor). From `skycast`: `hourly`, `good`, `limits`, `updated`,
`seeing_from`, the units and the item `dew`; a forecast older than 12 h or of a source that is not fresh is marked old.
From `satellites`: the first visible pass in `passes`; from `hazards`: the item `space/kp` (a pill from the source's
limit, else from Kp 5). The verdict lane is the dark stretches within `good`, so it is the user's own limits, not a
rating.

The `skycast.now`, `hours` and `outlook` pixel boxes (#896: `plugins/_skycast_box.py`, model `render/skycastmodel.py`,
`render/gfx/skycast.py`) read the same `skycast` facts plus `ok`, `nights` and `credit`, and take their cells from
`tonightmodel.conditions(..., full=True)` (the jet stream also beside a seeing provider; every value past a limit marked).

Scene `ships` (#789: `core/shipsopts.py`, `render/gfx/ships.py` and `shipsmap.py`, model `render/shipsmodel.py`, also
used by the `ais.chart` pixel box in `plugins/_ais_chart.py`): options `source`, `title`, `range` (0.5|1|2|5|10|20|40 in
the source's units, or `auto`), `offset` (`"<bearing> <distance>"`), `map` (`detailed`|`coarse`|`none`), `overpass_url`,
`map_file`, `map_refresh_days`, `rings`, `labels` (`all`|`moving`|`watch`|`off`), `max_labels`, `vector_minutes`,
`trails`, `panel` (`right`|`off`), `legend`, `show_observer`, `tz`, `hour_format`, `alerts`. It reads the facts `tracks`,
`names`, `trails`, `trail_step`, `trail_points`, `movements`, `count`, `units`, `messages_per_min`, `interval` and the items
`receiver/feed`, `watch/*`, `safety/*`, `distress/*` (labels `row`: the vessel's row in `tracks`; `heard`: epoch first
heard). The observer's position reaches the scene as `set_home` from process memory (`plugins/_adsb.remember_home`),
never as a fact. The map is `osmmap` with its marine profile (`marine_plan`, `area_for(..., marine=<radius km>)`: coast,
water, piers, breakwaters, docks, marinas, ferry routes, names), asked for round the chart centre; the radar's download
is unchanged. A distress mark's 1 Hz pulse is a part of its own, 64 units square.

Scene `tides` (#786: `core/tidesopts.py`, `render/gfx/tides.py`, model `render/tidesmodel.py`, also used by the
`tides.board` pixel box): options `source` (a `tides` source), `marine` and `weather` (optional companions; `weather`
is any source with the facts `wind`, `wind_unit`, `wind_dir`, `wind_gust`, `temperature`, `temp_unit`), `title`,
`subtitle`, `hours` (24|36|48, the curve from 6 h before now), `tz` (default: the station's zone), `hour_format`,
`units` (`inherit`: the tide source's|`metric`|`imperial`: heights and temperatures), `height_unit`,
`temperature_unit`, `wind_unit` (default `kn`), `beach_facing` (over the marine source's fact; without either there is
no onshore or offshore wording), `alerts` (pills and border). From `tides`: `station_name`, `events`, `curve`, `sun`
(rows `date`, `first_light`, `sunrise`, `sunset`, `last_light`, `moonrise`, `moonset`, `sky` = what the sun does at
noon, yesterday to 8 days ahead), `springs_neaps`, `unit`, `datum`, `estimate`, `fetched`, `water_temp`, the credit
facts, `notice` (CHS: printed in full) and the items `high_water`/`low_water`. From `marine`: `swell_*` (else
`wave_*`), `swell2_*`, `water_temp*`, `buoy_time`, `beach_facing`, `daily` (`swell_height`, `swell_period`,
`swell_direction`, else the `wave` columns) and its warn and crit items. A companion that is not fresh keeps its values
greyed with "as of" for 6 h, then shows the reason. The footer (credits of the sources in use and "Predictions only.
Not for navigation or safety decisions.") cannot be turned off; no position is read or drawn. It is a `PartsScene`: the
header and hero change each minute, the curve every 5 minutes.

`PageScene` reads `model` once a second (and after `set_data`). `dashboards.holding_pages` counts a source page as a box of
its source, so hold-on-problem works without `boxes`.

Scene `starlink` (#746; `core/starlinkopts.py`, `render/gfx/starlink.py`, model `render/starlinkmodel.py`, also used by
the `starlink.status` pixel box in `plugins/_starlink_box.py`): options `source`, `title`, `tz`, `hour_format`,
`alerts`. It reads the items `link`, `obstruction`, `loss`, `latency`, `alert/<name>` for the levels and the facts of
`docs/plugins/starlink.md`; a source without the facts `state` and `outages` is reported as not a starlink source. The
history facts are parallel lists, one entry per poll (failed polls included), placed by `history_at`; a step of more
than 2.5 `interval`s or a `null` breaks the line.

Scene `onthisday` (#807: `core/onthisdayopts.py`, `render/gfx/onthisday.py`, model `render/onthisdaymodel.py`, also
used by the `onthisday` text widgets): options `source`, `title`, `tz`, `hour_format`, `alerts`; what is shown belongs
to the source. It reads the facts `onthisday_date` (the date the set is for), `tz` (whose date that is), `language`,
`entries` (`[{year, kind, text}]`, `year` null for a holiday, negative for BC), `filtered`, `few` (bool: the filter
left only a few), `fetched`,
`rotate_seconds`. The entry that is up follows from the clock (`epoch // rotate_seconds`), so page and text agree. A set
that is not today's, or of a source that is not fresh, is shown under its own date as old.

Scene `launches` (#820: `core/launchesopts.py`, `render/gfx/launches.py`, model `render/launchesmodel.py`, also used
by the `launches` text widgets): options `source`, `title`, `tz` (empty: the source's zone, else the server's),
`hour_format`, `alerts`. It reads the facts `launches` (rows as in `docs/plugins/launches.md`), `count`, `fetched`,
`tz`, `hour_format`, `filtered`. The countdown is computed from `net` and the clock when the picture or box is drawn; a
source that is not fresh shows none. The number is a part of its own, so a tick redraws only it.

Scene `birds` (#819: `core/birdsopts.py`, `render/gfx/birds.py`, model `render/birdsmodel.py`, also used by the
`birds` text widgets): options `source`, `title`, `hour_format`, `alerts`; the time zone is the source's. It reads the
facts of `docs/plugins/birds.md`: counts per species and 10 minutes of the local day, never single detections and never
a position (the sun's times only). Facts of another day than today are not drawn as today's.

Scene `nowplaying` (#824: `core/nowplayingopts.py`, `render/gfx/nowplaying.py`, model `render/nowplayingmodel.py`, also
used by the `nowplaying` text widgets): options `source`, `title`, `tz`, `hour_format`, `alerts`. It reads the facts of
`docs/plugins/nowplaying.md`; the song's progress is counted on the display's clock from `started`. A source that is not
fresh shows no song and no queue; the earlier songs and the last hour stay with the time they are from. It draws the
slim header of its approved design (no status strip).

`plugins/_common.PoliteFetch` (#807, internal to the built-ins; for keyless public services with a usage policy, #820
and #821 next): one instance per plugin instance; `await get(ctx.http(), url, headers=..., what=...) -> bytes`. It
sends `PROJECT_USER_AGENT`, honours `Cache-Control: max-age`, revalidates with `ETag`/`Last-Modified`, caps the answer
size, sends at most `per_hour` requests in any hour and backs off after 403, 429 and 5xx (`Retry-After` honoured).
`PoliteError` (a `ConnectionError`, `status` 0 when nothing was sent) on anything but 200 and 304.
`post(session, url, data=|json=, headers=, what=)` is the same for a POST that only reads (an OAuth token, a query
(#790)): same limits and back-off, nothing cached, no redirect.

Scene `news` (#903: `core/newsopts.py`, `render/gfx/news.py`, model `render/newsmodel.py`, also used by the `rss`
widgets, the `rss.feature` pixel box and the keyboard): options `source`, `title`, `turn` (seconds a story leads,
5-120, default 20), `tz` (default: the source's, else the server's), `hour_format`, `alerts`. It reads the facts
`feeds` (`name`, `colour`, `ok`, `error`, `marks` = epochs of the stories of the last 12 hours), `stories` (newest
first: `key`, `feed` = index into `feeds`, `title`, `summary`, `link`, `at`), `read`, `tz` and `time_format` of an `rss`
source. A `PartsScene`: while one story leads only the bar's strip is drawn again (once a second). The keyboard
(`NewsView` in `transport/keysession.py`, `K.NEWS_KEYS`, `navigate` or `operate`) picks a story with Up/Down, opens it
with Enter (title, summary, QR code of `link` from `render/qrencode.py`) and steps back with Esc; it is not saved and
ends on a page change or after the idle time. The shared feed reading of `rss` and `statuspage` is `plugins/_feed.py`.

### 30.1 Credit and licence of a source (#805; `core/credit.py`, `render/creditline.py`)

A source names its data provider with these facts, cleaned like every text from a source:

| Fact | |
|---|---|
| `credit` | Who to name, one line, at most 100 characters (cut with `~`). |
| `licence` | Optional SPDX id or short name, at most 40 characters. |
| `licence_url` | Optional `http(s)` link to terms that have no short name; shown in the details view only, as text. |
| `credit_required` | True when the provider's terms oblige the wall to show it. No user option hides it. |

The line is `credit, licence`, or `credit` alone when it already names the licence. The rule:

- **Details view** (`i` on a box): `credit`, `licence` and `licence_url` of every source the box shows, required or not.
- **Boxes on a text page** (source widgets, groups, `value`, `template` and the weather boxes; status boxes such as
  `problems`, `strip`, `timeline` and `sla` show none): a required credit goes on the bottom border, right aligned;
  on a box without a border, on its last row when that row is empty (a pixel box
  without a border gives up its last row for it, when it has more than its smallest height). It is never cut: when the line does not fit the
  credit alone is tried, else the box still renders and the details view shows it. Several credits are joined with
  ` · `, as many as fit whole. Nothing is added when the widget printed the credit's words itself, or when the box is
  drawn as a picture that does (the class attribute `pixel_credit = True` of a built-in widget: the `skycast` boxes,
  whose pictures name the providers at every size); text displays and the mirror keep the rule above.
- **A widget that shows none of the credited data** sets the class attribute `shows_credit = False` (the earthquake
  and space weather boxes of `hazards`, whose credit is for the GDACS events): no line, nothing in the details view.
  A comparing group is judged by the widget's class like any other box.
- **Full-screen source pages**: `pagekit.footer` puts the line of the page's source (`PageScene.credit(view)`,
  required or not) before the page's notes, unless a note already names the credit; a scene that shows nothing of the
  credited data returns None (`quakes`). Companion sources and the scenes that are not `PageScene`s (`weather`,
  `radar`, `cameras`, `clock`) do not print it from these facts.

Sources that state one: `weather`, `metno`, `skycast`, `hfprop`, `pskreporter`, `wspr`, `onthisday`, `launches`, `gridmix`, `hazards` (with `gdacs`), `adsb`
(public feeds), `advisories` (with NVD products), `bikeshare` (from the feed).

## 31. Sun and moon (`core/astro.py`, #783)

Standard library only, no I/O, pure functions. Times are epoch seconds, angles degrees, east longitude positive.
Built-in plugins and the renderer import `ttywall.core.astro`; it is not part of `ttywall.plugin_api`. A caller never
publishes the position it passes in: facts carry times only.

| Function | Returns |
|---|---|
| `sun_times(lat, lon, day, tz)` | `SunTimes(first_light, sunrise, noon, sunset, last_light, day_length)` of the civil `day` in `tz`; first and last light are civil twilight (-6 degrees). Events a day does not have are `None`; `day_length` is 86400 in polar day, 0 in polar night, `None` when only one of sunrise and sunset happens |
| `sun_crossings(lat, lon, day, tz, altitude=SUNRISE_ALT)` | `(up, down)` for any altitude (`CIVIL_ALT`, `NAUTICAL_ALT`, `ASTRONOMICAL_ALT`), `None` when not crossed |
| `sun_point(t)`, `sun_altitude(lat, lon, point)` | the sub-solar `(lat, lon)`; the sun's altitude at a place |
| `sun_minutes(lat, lon, t, tz)` | `(sunrise, sunset, now)` in minutes after local midnight, or `None` |
| `moon_phase(t)` | `(lit, waxing, name)`; a principal name (`MOON_NAMES`) covers 22.5 degrees of elongation either side of its instant |
| `moon_age(t)` | days since the last new moon |
| `moon_events(t, n=4)` | the next `n` principal phases in time order, `(name from PHASE_EVENTS, epoch)` |
| `spring_neap(t)` | `SpringNeap(state, to_springs, to_neaps)`: `springs`, `neaps` or `between`, and days to the next of each |
| `moon_altitude(t, lat, lon)`, `moon_times(lat, lon, midnight)` | geocentric altitude; `(rise, set)` in the 24 h from `midnight`, `None` when not crossed |

`spring_neap` is **phase only**: `springs` within 1.5 days of a new or full moon, `neaps` within 1.5 days of a quarter,
and `to_springs`/`to_neaps` count to the moon's instants. The local "age of the tide" (the sea lags by one to two days)
is not modelled; where a tide table is at hand, its range is the better answer.

Accuracy against U.S. Naval Observatory values (`tests/core/test_astro.py`): phase instants within 10 minutes, lit
fraction within 1 %, sunrise, sunset, solar noon, civil twilight, moonrise and moonset within 2 minutes (places up to
80 degrees of latitude). On a day when the sun or moon only skims the horizon a time can be many minutes off, or an
event appear or vanish. Not for navigation or safety decisions.

### 31.1 The night sky (`core/skycalc.py`, `plugins/sky.py`, #797; user documentation in `docs/plugins/sky.md`)

`core/skycalc.py` (stdlib, no I/O) extends it: `planet_j2000`/`planet_position` (JPL approximate elements,
light time, IAU 1976 precession), `altaz`, `moon_altaz` (with parallax), `transit`, `windows(f, t0, t1)` (spans where
`f(t) >= 0`), `intersect`, `jupiter_moons` (x in Jupiter radii, **west** positive). `core/astro.py` gained
`gmst_degrees`, `solar_noon_near`, `moon_equatorial` and `moon_above_horizon`. `core/skycatalogue.py` is ttywall's own table
(Messier and a few NGC, J2000; `find(id)`).

Facts of a `sky` source (the contract for the full-screen pages, #800 and #802). Times are epoch seconds, angles whole
degrees, no coordinate of the observer (all are for the position rounded to 0.1 degree):

- the night: `night_start`/`night_end` (solar noon to solar noon), the eight twilight events (absent when they do not
  happen), `sun_state` (`normal`, `polar_day`, `polar_night`), `dark_wanted`, `dark_kind`, `dark`/`moon_up`/`moonfree`
  (lists of `[start, end]`), `dark_start`, `dark_end`, `dark_hours`, `moonfree_hours`, `moonrise`, `moonset`,
  `moon_curve`;
- now: `moon_lit`, `moon_waxing`, `moon_name`, `moon_age`, `moon_alt`, `moon_az`, `sky` (`{name, kind: moon|planet|
  target, alt, az, ra, dec}` above the horizon; `ra`/`dec` in degrees, of date, independent of the place), `jupiter_moons` (`{name, x, hidden}`);
- `targets`: `{id, name, type, const, mag, suggested, curve: {t0, step, alt}, transit?, best, best_alt, hours, start?,
  end?, moon_sep}`; `planets`: the same without `type`/`const`/`mag`, plus `rise?`, `set?`;
- `name`, `tz` (empty: the server's), `hour_format`, `min_altitude`, `bortle?`, `sqm?`.

### 31.2 The sky forecast (`plugins/skycast.py`, #798; user documentation in `docs/plugins/skycast.md`)

GET only, closed host list (`skycast.HOSTS`, no URL option): Open-Meteo forecast and air quality (`_openmeteo.py`
picks the customer hosts when there is an `api_key`), 7Timer ASTRO, GeoMet `GetFeatureInfo`. The position is rounded
to two decimals for the providers. Facts of a `skycast` source (the contract for the full-screen page #800):

- `hourly`: lists of 96 entries, `t` (whole UTC hours, epoch seconds) from the mean solar noon before the running
  night (never after the current hour), `cloud`, `cloud_low`, `cloud_mid`, `cloud_high`, `temp`, `dew`, `margin`,
  `rh`, `wind`, `gust`, `jet`, `aod`, `ok` (every limit holds: true/false/null), with a seeing provider `seeing_index`
  and `transparency`, with 7timer `seeing_arcsec` (`[low, high]`, null = open end). Null = nobody said; nothing is
  derived. Units: `temp_unit`, `wind_unit`; `margin` in degrees of `temp_unit`.
- `good` (`[{start, end}]`, not cut to darkness: the page combines it with a `sky` source), `limits`, `now` (the
  current hour of `hourly` at poll time), flat `cloud`/`wind`/`temp`/`dew_margin`/`jet`.
- `updated` (epoch of the forecast; older than 12 h = old), `seeing_from` (`7timer`, `geomet` or null),
  `seeing_scale` (`{seeing: [min, max], transparency: [min, max]}`; 7timer 1 is best, geomet 5 is best),
  `seeing_updated`, `errors`, `attribution`, `credit`, `name`, `tz`, `hour_format`, `nights`.
- The last forecast is kept in the plugin state (values only, no position) and published once after a restart when
  Open-Meteo cannot be read, then the source fails.

## 32. Rename (#230)

Names are the ids, so a rename rewrites every place that names the object. `settings/rename.py`
`rename(store, kind, old, new, actor=, dry_run=) -> RenameResult(updated, warnings)` for `plugins` (sources),
`dashboards`, `themes` and `schedules` (pages keep `SettingsStore.rename_page`): one transaction, one history revision
(`rename <kind>/<old> to <new>`), the whole configuration checked before it commits, position and `enabled` kept, the
secrets of a source re-encrypted under the new owner. `REFERENCES` lists every schema path that can hold a name;
`tests/settings/test_rename.py` fails for a new property that looks like one and is listed in neither `REFERENCES` nor
`NOT_REFERENCES`. A plugin of an external directory that names another source in its options is not known and not
rewritten.

- Refused: an object of origin `file` (409 `managed_by_file`); a dashboard or theme that a file object (or
  `server.theme`) names; a taken name (409 `exists`), for sources also the built-in ids `self` and `webhooks`.
- A file object that names a renamed **source** is left alone and reported in `warnings`, as is an alert rule whose
  source pattern (`ha*`) matched the old name and not the new one.
- Runtime state (`core/renamestate.py`; `app.reapply` moves it under its lock just before it applies the configuration,
  by `SettingsStore.renames_since(<revision it runs on>)`, the list in the meta key `renames`): items, facts,
  freshness, acknowledgements, incident history, the plugin's saved state and running timers of a source; dashboard and
  theme overrides of displays, message targets and pending webhook returns; the "set by schedule" note. The mute is
  global. A `for:` hold of a rule starts again (problems may flash again, never the other way).
- API: `POST /api/v1/{plugins,dashboards,themes,schedules}/{id}/rename` `{"to", "dry_run"?}` -> `{"id", "updated",
  "warnings", "dry_run"}` (admin).
- History revert across renames undoes them first, newest first (reverts are recorded as renames too), so the secrets
  and runtime state return with the old name.
- MQTT: display and server entities keep their `unique_id`s (select options change). The entities of a `timer`
  source's timers carry the source id, so Home Assistant sees **new** entities after renaming it; the old discovery
  topics are cleared.

## 33. MCP endpoint (#274; user documentation in `docs/mcp.md`)

- `web/mcp.py`: route `/mcp` (all methods), marked `public_open` and signing in itself: 404 unless
  `Config.mcp_enabled` (`general.mcp`), else a bearer API token (`Principal.kind == "mcp"`, `actor` `mcp:<name>`,
  `via` `mcp` stamps commands). Cross-site checks come from the authentication middleware. Both protocol eras;
  `State` (rate limiter, confirmations) is memory only.
- `web/mcp_tools.py`: `TOOLS` (name, level, description, JSON schema, coroutine). A tool that acts or configures calls
  the `/api/v1` handler through `invoke` (`ToolRequest` stands in for `web.Request`: `app`, principal, `match_info`,
  `query`, `json()`/`read()`, `remote`, `headers`, `scheme`, `host`); the handler's `require` mark is checked there.
  Input schemas of commands come from `web/openapi_schemas.REQUESTS`. A handler reachable this way may use no other
  request attribute.
- Preview: the write handler runs inside `settings.db.transaction()` which is rolled back, with `reapply=None` and a
  store whose `_bump` / `clear_display_state` do nothing. It must not suspend (`_run_now` enforces it): a write handler
  that starts to await real work needs a dry-run path here. A new runtime side effect of a write handler must be added
  to `_StillStore`.
- `POST /api/v1/problems/unack` (`control`) and `Controller.unack_many`: take back ttywall's own acknowledgements.

## 34. Syslog receiver (#138; user documentation in `docs/plugins/syslog.md`)

- `plugins/_syslog.py` (parser, redaction, buffer, listeners), `plugins/_syslog_rules.py` (rules -> items),
  `plugins/syslog.py`. A line lives only in `Buffer`; the one path into state is a rule with `include_line: true`.
- Internal hooks between the runtime and a listening plugin (not part of the plugin API): a class with
  `uses_server_tls` gets `server_tls = (cert_file, key_file) | None` set on the instance by the scheduler (and by the
  web interface's Test); `listen_claims(options) -> [(udp|tcp, address, port, option)]` lets a web/API write refuse a
  port another enabled source uses (422 `invalid`, field = the option; not checked for file, CLI or import);
  `secrets_optional` keeps the sources page from asking for secrets none of which is needed.
- TLS listener: own accept loop, so the sender list and connection caps apply before the handshake
  (`loop.connect_accepted_socket`). PEM secrets are loaded through `memfd_create`, never a file.
- `GET /api/v1/syslog/{id}/lines?after=N` (admin): `{lines: [{seq, time, severity, host, app, message}], seq,
  buffered, senders: [{address, allowed, accepted, dropped, last}], now}`; at most 500 lines, `no-store`; audited as
  `syslog_live_view` when the caller has not asked for 5 minutes. `POST /api/v1/syslog/{id}/regex {pattern}` (admin):
  `{checked, matched, too_slow, lines}` over the newest 200, audited as `syslog_regex_test`. Page: `/syslog?source=id`.
- Keyboard scroll-back: the tail sets `BoxMark.moves` (`up|down|pgup|pgdn|home|end` -> scroll value, 0 = live); the
  box's scroll value (`KeyState.scroll`, part of the render cache key) is the line number at its bottom.

## 35. Video walls (#134)

`core/walls.py`: the `walls` setting and the geometry. `ViewerRegistry`: `wall_for`, `lead_of` (whose pages, dashboard,
rotation and keyboard setting count), `view_size` (the cells a page is laid out in), `keyboard_host` (the member a wall's
keys act as; members share one `KeyState`). `_set_page` and `command_rotate` apply to every member. `Controller.wall_command`
takes `screen`, `page`, `next_page`, `prev_page`, `rotate`, `identify`. Graphics (`transport/wallgfx.py`): the scene code
of one display runs on a stand-in `Viewer` of the combined pixel size whose "pump" is `WallPumps`, one `GfxPump` per
member over one `SharedScene` (one lock, rendered once per frame period at the slowest member's rate), each pump's scene
a `SliceScene`. The wire protocol and the client are unchanged. Rules for users: docs/video-wall.md.

## 36. Photos (#905; user documentation in `docs/photos.md`)

- **Plugin API 1.18** (`plugins/base.py`, exported by `ttywall.plugin_api`): `Photo`, `Plugin.photos(ctx)` (the list,
  no I/O, None = not listed), `Plugin.picture(ctx, id) -> bytes`, `has_photos()`. `Scheduler.photo_source(sid)` ->
  `PhotoSource(plugin, ctx, token)`; `token` is the instance's configuration and secret revisions: another one
  forgets the pictures.
- **`core/photos.py` `PhotoHub`** (`app.py`: `registry.photos`, `store.photos`): one slideshow per
  `(source, order, duration)`, and per screen shape for displays that may show two photos at once.
  `want(source, order, duration, pair=0.0, wall="")` -> shared `PhotoState(frame, count, position, error)`; `pair` is the
  screen's width / height (layouts `auto` and `pair`, `photoopts.PAIRING`), 0 = one at a time. A `PhotoFrame` then
  may carry `partner`/`partner_photo`: the first of the next 5 photos that `pairable()` accepts, which is thereby
  taken out of the round (`Sequence.upcoming`/`claim`). Pictures looked at and not taken are kept until their turn.
  A photo under 200 px on its long side is skipped. `want` never blocks; a show
  not wanted for 5 s stands still, after 30 s its pictures and list are dropped (ids and position stay in memory).
  `peek(...)` never fetches. `decode` runs in one worker thread: JPEG/PNG/WebP, 16 MiB, 40 megapixels, EXIF
  orientation, at most 1920x1920, no metadata. At most 6 shows, 192 MiB of decoded pictures (current, next, then up to
  3 earlier ones per show, which are shown again while the source cannot deliver). `error` is a kind word
  (`auth|timeout|unreachable|decode|http|other`); logs hold the source id and that word only.
- **Walls** (`wall` = `collage|polaroids|filmstrip`, `pair` = the screen's shape, a slideshow per wall and shape):
  `PhotoFrame.wall` and `.tiles` (`Tile(image, photo, serial, slot, box, new, pick)`). Collage and polaroids: the
  tiles are what is shown, `image`/`photo` the newest; a step replaces the oldest print, or the oldest tile the new
  photo fits (`core/photowall.py`: `arrange`, `box` as fractions of the screen; all tiles move only when none fits or
  one has stayed too long). Filmstrip: `image` is the large photo, `tiles` the queue that is large next; a photo not
  yet large goes back into the sequence when the show stops. Tile pictures are reduced to `TILE_SIDE` before they are
  kept and a wall takes fewer rather than pass `MAX_MEMORY`. No held pictures: a wall stays while the source fails.
- **Scene `photos`** (`core/photoopts.py`, `render/gfx/photos.py`): a `PAGE_SCENES` entry (section 30) with `source`,
  the companion `weather`, `title`, `layout` (`auto|fit|fill|pair|frame|collage|polaroids|filmstrip`), `background`
  (`blur|black|mat|mat-dark`), `duration`, `order`, `caption`, `hour_format`, `night_from`/`night_to`, `tz`,
  `alerts`. The viewer calls `want` while the screen is on and passes the state with `set_photos` (and the weather
  source's view with `set_companions`; layout `frame` reads `temperature`, `condition_code` of the weather data
  contract, only while that source is fresh). When the screen goes off the pump is dropped with its composed
  picture (a wall: when all its screens are off). `compose(image, w, h, layout, background, partner)` is the
  shared step for further picture pages (#815, #816); `CROP_MAX` (0.18, `core/photos.py`) is the most that filling
  a place may cut away. Everything but the panel's text is composed once per photo, so a new minute changes only
  those tiles; night dimming and the 4x4 ordered dither for rgb565 are applied there. The text version is
  `render/phototext.py` (`[photos] 12 of 348`). The page editor preview uses a drawn placeholder hub
  (`web/gfxpreview.py`).

- **Still pictures** (#815, `PhotoHub.picture_set(source, fetch=True)` -> hashable-by-identity
  `PictureState(listed, current, shown, image, error, earlier, history)`): for a page that shows one picture, not a
  slideshow. By convention `photos()[0]` is the source's current picture. The last good image is kept (`shown`) while
  a new one cannot be had; failures back off as for slideshows. With several photos, up to 8 of them are fetched as
  small copies (330 px; a plugin with `small_pictures = True` is asked for `<id>#small`); with one, small copies of the
  pictures shown before are kept (3 hours apart, 24 hours, only while shown). Same decode, memory bound, 30 s linger and
  logging rules as above. A source for the museum frame (#816) needs nothing but `photos()` and `picture()`.
- **Source `picture`** (`plugins/picture.py`, `_picture.py`; docs/plugins/picture.md): `photos()`, `picture()`,
  `frames()` (camera `picture`, so the widget `picture` is a camera box) and the facts `preset`, `caption`,
  `satellite`, `taken`, `stamp` (`taken|published`), `every`, `old_after`, `frames`, `view_lat`, `view_lon`, `credit`, `credit_required`.
  `_picture.fetch` is the guarded GET/HEAD (redirect, size and private-address rules) for any source that reads a
  picture from an address the user gave.
- **Scene `picture`** (`core/pictureopts.py`, `render/gfx/picture.py`): `source`, `title`, `layout`
  (`auto|earth|full`), `fit` (`fit|fill`), `crop` (`[x, y, w, h]` percent), `background` (`black|blur`), `tz`,
  `hour_format`, `alerts`. The viewer calls `picture_set` (fetching only while the screen is on) and passes it with
  `set_pictures`. A `PartsScene` whose pictures are scaled once per size and pasted at the display's pixels after the
  parts. The text version is the widget `info`.

**Photo boxes** (`plugins/_photobox.py`: `PhotoWidget`, `StripWidget`; registered by a source with photos, so far
`immich` as `<source>.photo` and `<source>.strip`): pixel boxes that call `env.photos.want(source, order, duration, 1.0,
"row<n>")`. `row<n>` (`photowall.ROW_MAX` = 6) is a wall of `n` numbered places, replaced like the polaroids; pictures
are reduced to `TILE_SIDE` (1280 for one, 960 for more). At most `MAX_BOX_SHOWS` = 6 such slideshows, counted apart from
`MAX_SHOWS`. `PixelEnv.photos` (plugin API 1.20) is the hub, None without one; `PixelEnv.fmt` the pixel format (the surround is dithered for rgb565).
`render` only peeks, `render_pixels` (worker thread) reads `drawn(...)`, exactly the slideshow `want` was called for.
`pixel_photos = True` on the widget makes the server stop the layer when the screen goes off, so no picture is kept. A box is composed with `render.gfx.photos.compose` (same `CROP_MAX`).

**Shown photos across a restart.** `PhotoHub(..., state=store)`: on every change of a slideshow the hub hands
`Store.set_photo_shown(source, "order|duration[|shape[|layout]]", text)` the 12-hex-digit SHA-256 prefixes of the ids
shown (shuffle: in the running round; at most `SHOWN_MAX` = 5000, 8 slideshows per source), kept in the runtime state
under `photos`, by themselves written at most every five minutes and at shutdown, dropped and renamed with the source. A new `Sequence`
reads it with `photo_shown` and resumes at the first listing. A plugin with `marks_new = False` (immich memories, whose
set changes with the day) gets no "NEW" mark for ids that appear.

## 37. Web forms: Save, unsaved changes, Add, empty states (#760)

One pattern for every page with something to change. Shared parts: `web/templates/_forms.html` (macros `head`,
`savebar`, `empty_row`), `web/static/forms.js` (`TTYForms`), `web/static/modal.js`. Use them, do not copy them.

- **Save.** The button says "Save". A form on the page has the bar `savebar()` (Save, the number of unsaved changes,
  Discard) and `TTYForms.track(form, onDiscard)`; one form, one bar. A dialog or editor ends with
  `<p class="modal-actions">`: Cancel, then the primary Save at the right (extra buttons such as Test or Preview before
  Cancel). Buttons that name a different act keep its name (Add user, Create, Post, Start; the page editor's Apply and
  Save and close). A switch that acts at once is a button with its state beside it, not part of a saved form.
- **Unsaved changes.** Closing a dialog with changes asks "Discard changes?" (`modal.js`). Leaving or reloading the
  page asks when a tracked form or an open dialog has changes (the one `beforeunload` listener in `forms.js`; do not
  add another). After saving from a dialog reload with `TTYForms.reload()`. A field the page fills in later is followed
  by `commit()` (page form) or `TTYModal.rebase()` (dialog).
- **Add.** The list's heading with its one primary button on the right (`head()`): "New <thing>" for what is built in
  an editor (page, dashboard, theme, schedule, wall), "Add <a thing>" for what is connected or registered (source,
  user, webhook, rule), "Create" for a secret shown once (token). It opens a dialog (a choice of kind comes first, as
  tiles).
- **Empty list.** Not a bare table: `empty_row()` / `TTYForms.empty()` give a sentence "no <things> yet: what they are
  for" and the button for the first step, which presses the heading's button (so it follows its permission; disabled =
  no button, the button's title is shown instead). The column headers are hidden while the list is empty. Lists that
  only report (problems, incidents, sessions) have the sentence and no button.

## 38. Boards (issue #812; docs/plugins/board.md)

A small local state somebody operates; used by later pages (#813, #818, #822, #825, #828).

- **`core/boards.py`**: `BoardDef(source, id, label, kind, fields)` and `FieldDef` (`number`, `text`, `choice`,
  `list`) from the flat options `boards` and `fields` of a `board` source (`parse_defs`, `check_options`).
  `BoardEngine(clock, state=, save=)`: `configure(source, defs)`, `forget_source`, `rows(source=None)` (the facts and
  the API document: `key`, `label`, `kind`, `fields` with `value`, `undo` steps, `by`, `at`), `value(d, f)`,
  `command(key, action, field, value, by=, origin=)` -> `{key, action, field, changed, value}`,
  `import_rows(key, field, text, mode=, dry_run=, by=, origin=)`, `add_waker`. Refusals are `BoardError(code, message,
  status)`. `boards.engine()` is the installed one. A page feature reads values from the `boards` fact of the source
  (or the engine) and changes them only through the controller; `kind` says which feature a board belongs to.
- **Values**: number or None, text (`""` = none), choice or None, list of rows (lists of `len(columns)` strings).
  Nothing is invented: unset is empty; a value that no longer fits its definition reads as empty.
- **Undo**: per board, newest 20 steps (never fewer than 10; long replaced lists are trimmed past 128 KiB). `add` and
  `remove` keep only the inverse, not the list. A change that changes nothing records nothing.
- **State**: `Store.boards_state` (key `boards` of the runtime state, `Store.save_boards`). Renaming a source moves it;
  a board removed from its source's options loses its values.
- **Limits**: 120 changes a minute per origin and actor; the size limits are the constants of `core/boards.py`.
- **Controller**: `board_command(key, action, field=None, value=None, by=, origin=, audit=True)` and `board_import` are
  the only way in (keys, MQTT, web, API). Audit: `board_<action>` with `<source>/<id> <field> [= value] (origin)`; the
  value only for numbers and choices, never free text.
- **API**: `GET /boards` (read), `POST /boards/{source}/{id}/{action}` and `.../import` (control, and
  `api_boards.may_operate`: never a viewer account, although the viewer role holds `control`).
- **Due dates** (#993, `core/duedates.py`, source `due_dates`): `BoardDef.due`, board `<source>/dates` with one list
  `items` (`Name, Date, Repeat, Warn, Critical`, at most 200 rows). Action `done` (`value`: a row's name or id) keeps
  `{row id: ISO date up to which it is done}` in the board state (`c.done`); a lost mark means the original date.
  `row(d)` adds `due.rows` (`id, name, due, days, done, level, repeat, warn, crit`). `reset` clears the marks, never
  the list. Keys: the overlay of a `due_dates.list|next` box has the context `due` (`up`/`down`, `d` done, `u` undo).
  MQTT: `.../dates/done/set` with the name.
- **Keys**: in the overlay of a `board.*` box the key context is `board` (`up`/`down` pick, `+`/`-` change, `u` undo;
  changing needs operate mode). No new key on the page itself, so custom keys are unaffected.
- **MQTT**: a device per board, state on `<instance>/board/<source>/<id>/state`, commands on
  `<instance>/board/<source>/<id>/<field>[.up|.down|.add|.remove]/set` and `.../undo|reset/set`; retained commands are
  ignored.

**Scoreboards** (#813, `core/scoreboard.py`): a `boards` entry with `kind: scoreboard` takes no `fields` of its own;
`make_def` generates them from the sport's `Rules` and sets `BoardDef.score`. The match clock is a stopwatch of
`core/timers.py` kept under `c` in the board's runtime state (`{state, since, accum}`); a count-down shows the period
length minus it. Two more actions, without a field: `clock` (`value`: start|stop|toggle|reset|time) and `next_period`.
A scoreboard's row in the facts and in `GET /api/v1/boards` (which also gives `now`) has `score: {sport, rules, clock,
last}`; `last` is the entry `undo` takes back. Each change of a scoreboard is one undo step, what goes along included
(serve, the clock of a reset or next period). `BoardEngine.match_running` is what holds a page:
`ViewerRegistry._match_holds` skips rotation, the hold-on-problem jump and screensavers on a page for which
`scoreboard.page_target` answers with hold. `BoardEngine.tick` (from the `board` source's loop) stops a count-down
and, with `horn`, emits a `timers.Event` with `bell` to the registry. Keys: `core.keyboard.SCORE_KEYS`, asked of a
client only while a scoreboard is on screen in operate mode. Scene `scoreboard` (`core/scoreboardopts.py`,
`render/gfx/scoreboard.py`, model `render/scoreboardmodel.py`, also used by the `score` and `line` widgets).

**Counters** (#818, `core/counter.py`): a `boards` entry with `kind: counter` takes no `fields`; `make_def` generates
`preparing` and `ready` (lists with `FieldDef.numbers`: one column, whole numbers 1-9999 stored as text, no number
twice, at most 30), `specials` (Name, Note, Price), `status` (open|closed), `hours`, `hours_note`, `hours_note2`, and
sets `BoardDef.counter`. Three more actions without a field, `value` optional: `order`, `call`, `collect` (answer
`value` = the number). The board's `c` state holds `{called, since, last}`: the newest ready number, when it arrived,
and the last number given out; a generic change of the two lists keeps it too (a number added to one list
leaves the other), `undo` restores it and `reset` clears it. The row has `counter: {called, since, last}` (`last` here is the
entry `undo` takes back). MQTT: `<...>/order|call|collect/set` with `PRESS` or a number, state key `called`. Keys:
`core.keyboard.COUNTER_KEYS`, as for a scoreboard. Scene `counter` (`core/counteropts.py`, `render/gfx/counter.py`,
model `render/countermodel.py`, also used by the `numbers` and `specials` widgets, `plugins/_counter_box.py`).
`BoardDef.counter` is `core.counter.Options` (`ready_keep_minutes`, `bell`, `number_prefix`): `c.at` holds the time each
number on the ready list arrived, `BoardEngine.tick` removes the expired ones without an undo step, and `bell` emits the same
`timers.Event` as a scoreboard's horn. Inbound webhooks have the action `counter: {board, action, number}`. `pagekit.header` has
`strip_mono=False` for a plain sentence in the strip.

**Word wall** (#828, `plugins/wordwall.py`, `render/wordwallmodel.py`): source type `wordwall`, not a `board` source,
but it defines one board `<source>/words` (`kind: wordwall`) with the list `cards` (`Word, Reading, Meaning, Example,
Translation, Note`), so the import with its preview, undo, API and audit are the boards' own. `FieldDef.verbatim` keeps
every printable letter of a list (also wide ones such as CJK, which `clean` would turn into `?`); whoever draws decides
what it can show: `wordwallmodel.console_shows(text, profile)` for text (on `linux*` the glyphs of the bundled Uni2
Terminus), `render/gfx/wordwall.shows` for the page (the bundled DejaVu Sans, then the user's font files; no
right-to-left, no script that needs shaping). Font files (#984, `render/gfx/userfonts.py`): fixed folders set at start
(`configure`: `<data dir>/fonts`, in app mode also `/config/fonts`), at most 4 TTF/OTF/TTC of 64 MiB, each copied
to an unnamed file in `<data dir>/cache` (a mapped font cut short by its owner would be a SIGBUS), opened in a child
process first, read in a thread (`refresh` never blocks; its `generation` is part of the scene's model); the page's
canvas (`FontC`, `PartsScene.canvas_class`) draws mixed strings run by run. No API, setting or option names a path.
`BoardEngine.memory` /
`remember` is a board's own state beside the values (saved with them, no undo step, not in `row()`): here
`{day, last, new, back, seen}` of card keys. `parse_lines` also takes a first line with the first columns' names (two
or more) as the header. Scene `wordwall` (`core/wordwallopts.py`; options `source`, `title`, `tz`, `hour_format`,
`alerts`): facts `tz`, `total`, `language`, `card` (`word`, `reading`, `sound`, `meaning`, `example`, `translation`,
`note`, `index`, `tag`), `show`, `since`, `until`, `revealed`, `reveal_at`, `recent_title`, `recent`, `new_today`,
`back_count`, `credit`.

**School day** (#822, `plugins/schoolday.py`, `core/schoolday.py`): source type `schoolday`, not a `board` source, but
it defines one board `<source>/today` (`kind: schoolday`, `BoardDef.tz`) in the engine while it runs, so keys, MQTT,
API, the Boards page, undo and audit are the boards' own. `FieldDef.today` marks a value for today: the board's `c`
state holds `{day}`, the value reads empty on any other local date, and the first write of a day drops the others.
`FieldDef.times` marks the pasted timetable (`Start, End, Label, Kind, Plan`, checked by `schoolday.check_row`; reset
keeps it). `BoardEngine.bell(key)` emits the `timers.Event` of the school bell. Keys: `core.keyboard.SCHOOL_KEYS`, on a
school day page in operate mode. Scene `schoolday` (`core/schooldayopts.py`, `render/gfx/schoolday.py`, model
`render/schooldaymodel.py`, also used by the `now` and `day` widgets; options `source`, `title`, `hour_format`,
`alerts`): facts `tz`, `today` and `next` (`date`, `week`, `plan`, `override`, `holiday`, `holiday_until`, `periods`
`[start, end, label, kind]` epoch seconds), `empty`, `notice`, `notice_period`, `notice_detail`, `time_format`. Now and
next are a resource row (`render/resourcemodel.py`).

**Household** (#825, `plugins/household.py`, `core/household.py`): source type `household` with one board
`<source>/home` (`kind: household`, `BoardDef.home` = rota, known names, the source's privacy) with the fields `privacy`
(choice) and `dinner` (`FieldDef.dinner`: `Day, Dish, Cook, Time`). Actions `done` and `swap` (`value`: task number or
name; a toggle for the task's current period, kept in the board's clock state; undoable). A change of `privacy` makes no
undo step, and `reset` keeps `privacy` and `dinner`. The level (`names|initials|hidden`, default `initials`) is applied
before anything leaves the engine or the source: `BoardEngine.public_value`/`turns` (API rows, MQTT) and
`household.redact(facts, level)` (the snapshot; run again with a stricter level by the widget option and the page option
`privacy`). `people` is in the facts only at `names`. Keys on a household page in operate mode: `1`-`9` done, `w` then a
digit swap, `v` hide names and back, `u` undo. Scene `household` (`core/householdopts.py`, `render/gfx/household.py`,
model `render/householdmodel.py`; options `source`, `title`, `weather`, `transit`, `walk`, `privacy`, `hour_format`,
`alerts`; companions `weather` and `transit`, only read while fresh). Template `household`.
