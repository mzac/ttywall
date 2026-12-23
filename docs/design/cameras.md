# Design: camera pictures (issues #150, #149; first user of the pixel box layer, #157 follows)

Status: design for two build steps. Step 1 = camera sources + true-colour encoding + camera pages. Step 2 = pixel
box layer + camera box widget. Everything here is inside D26: graphics is an option per display, text is the default
and the fallback, the client stays one stdlib-only file, the server never runs anything on the device.

Both steps are built. Where step 2 differs from the text below (as built): the layer's layer-pump stores its key in
`Viewer.gfx_key[0] == "layer"` instead of a separate `gfx_layer` field; `PixelEnv` is filled by the layout (`render_page`
builds one for every page, `pixels=` only switches pixel boxes on); a screen off drops the client's shadow (rule 6),
so there is no reblit on "screen on", the key picture follows instead; a VT release keeps the layer and only marks
`r_pending`; the client's `cell` check uses `Graphics.cell_fn` in tests (the ioctl is `KDFONTOP`); the camera box
options are in `plugins/_camera.py` `CameraWidget.options_schema` (no picker for `camera` yet). Wire: docs/wire.md 5.5.

Rules that hold for every part:

- **Read-only.** HTTP `GET` and RTSP `DESCRIBE/SETUP/PLAY` only. Never PTZ, never a setting, never "create stream".
- **Pictures are private and live in memory only.** Never on disk, in the database, in backups, exports, the state
  API, MQTT, logs or metrics. Tests, fixtures and docs use pictures generated in code.
- **Credentials** only through `ctx.secret()`. A camera URL in the settings never holds a credential (refused at
  save and at start); a URL with credentials exists only in memory at fetch time and in ffmpeg's argv (see 3.4).
  Every error text passes `core.scheduler.redact` with the instance's secret values before it is stored, logged,
  drawn or returned.
- `render/gfx/radar.py` is not touched. Changes to `viewers.py`, `gfxpump.py`, `displayws.py` and the client are
  small hooks; new code lives in new files.

## 1. Wire (protocol stays v2; everything is negotiated by capability)

### 1.1 True-colour encodings

Pictures are sent **in the client's own framebuffer format**, so the client only inflates and copies (no
conversion, no Pillow on the client).

| `enc` byte | name | pixel on the wire | offered by a client whose `gfx.fmt` is |
|---|---|---|---|
| 1 | `idx8z` | 1 byte palette index (unchanged, radar) | any |
| 2 | `rgb565z` | 2 bytes little-endian RGB565 | `rgb565` |
| 3 | `xrgb8888z` | 4 bytes B, G, R, X (memory order of little-endian XRGB8888) | `xrgb8888` |

A client lists the name in `J.gfx.enc` only for its own format (`GFX_ENCODINGS = ["idx8z"] + native`). Other
formats (24 bpp, odd channel layouts) offer only `idx8z`: such a display shows camera pages and boxes as text.
A big-endian client offers no true-colour encoding.

`G on` gains an optional key: `{"on": true, "w": .., "h": .., "scale": 1|2, "enc": "rgb565z"}`. With a
true-colour `enc` there is **no `pal`**; without `enc` the frame means `idx8z` and needs `pal` as today. The server
sends a true-colour `G` only to a client that listed that name.

`P` is unchanged except for the `enc` byte: after the rectangle table comes ONE zlib stream with the rectangles'
pixels concatenated (rectangle after rectangle, row after row), `Bpp` bytes per pixel. zlib level 1. `scale` 2
works as for `idx8z` (the client doubles pixels). Message split: `MAX_RAW` is a byte budget, so
`split_rects(rects, MAX_RAW // Bpp)`.

New client checks (protocol errors like the existing ones): `G.enc` not one the client offered; `P.enc` different
from the `enc` of the last `G on`; inflated size not `sum(w*h) * Bpp`; more than `2*w*h*Bpp` bytes.

Compatibility: old client + new server: no true-colour name in the hello, the server never sends one (text
placeholder instead). New client + old server: nothing changes.

### 1.2 Pixel boxes (step 2): a "layer" picture over the text console

A layer is one picture with the size of the framebuffer, of which only some rectangles (the boxes) exist. The VT
**stays in `KD_TEXT`**; the kernel console draws the text, the client writes box pixels into the framebuffer.
Acks, the one-picture window, key pictures, `R`, fps and bandwidth caps are the existing ones.

Hello: `J.gfx` gains `"cell": [cw, ch]` (pixels per character cell) and `"layer": 1`. The client offers them only
when all hold: it offers a true-colour encoding; `KDFONTOP`/`KD_FONT_OP_GET` (ioctl `0x4B72`, `data = NULL`,
`width`/`height` = capacity 64 x 128, else the kernel answers `ENOSPC`; `EINVAL` in `KD_GRAPHICS`, where the last
size read is kept) returned the font size; `cols * cw <= fb.w` and `rows * ch <= fb.h` (fbcon puts cell (0,0) at pixel (0,0), the
remainder is a margin right and below); `/sys/class/graphics/fbcon/rotate` is `0` or missing. The `S` frame carries
`cell` too (it changes with the font). `displayws._clean_gfx` keeps `enc`, `cell` and `layer` (validated: `cw`,
`ch` 4..64).

`G` for a layer:

```json
{"on": true, "layer": true, "w": 1920, "h": 1080, "scale": 1, "enc": "rgb565z", "cell": [8, 16],
 "boxes": [[16, 32, 640, 352], [960, 32, 640, 352]]}
```

`w`/`h` must equal the framebuffer, `scale` 1, 1..16 boxes, each inside the picture, `cell` equal to the client's
current cell size (otherwise the client ignores the frame, drops the layer and sends `S` + `R`: a font race, not an
error). `P` rectangles must each lie inside one box; a key picture covers every box completely.

**Client compose rules** (`class Layer` next to `Graphics` in `client/ttywall-tty`):

1. `G layer`: if the VT is in `KD_GRAPHICS`, `KD_TEXT` first. Same boxes as the running layer: keep the shadow,
   wait for the key picture. Other boxes: drop the shadow, `need_key = True`.
2. The client keeps a **shadow**: one `bytearray(fb.w * fb.h * Bpp)` (4 MB at 1080p/16 bpp) while a layer is on.
   A `P` rectangle is written to the shadow and, when drawing is allowed, to the framebuffer.
3. Drawing is allowed when: screen on, no local screen (`hold`), the VT is on screen, and the key picture has
   arrived. Pictures are always acknowledged.
4. **After every `D` frame written to the tty** the client copies every box from the shadow to the framebuffer
   again (`Layer.reblit()`, row copies; about 1 ms per megabyte). The console write is finished when
   `tty.write` returns, so text can never stay on top of a box. This also heals the 5 minute full repaint.
5. Also reblit: after `screen on` (unblank redraws the text), and on VT acquire (`SIGUSR2`; the kernel has
   redrawn the text), followed by `R` as today.
6. `G off`, a non-layer `G on`, disconnect, identify, a font change, screen off: the layer ends (shadow freed;
   for identify and font the client sends `R` afterwards as today). The client never clears box pixels itself:
   the **server sends a full text repaint after every `G` that ends or changes a layer** (rule S2 below).
7. The cursor is hidden by the text stream (`ESC [?25l`) and all text is addressed absolutely, so the console
   never scrolls and never draws a cursor into a box.

**Server rules** (`viewers.py`):

- S1. A box is a pixel box only while the text cells of its interior are blank in the final grid (after the
  keyboard layer). An overlay or a menu over a box turns it into text until it is gone.
- S2. Order on any change of the box list (page change, overlay, font/size change, box added/removed, leaving):
  `G` (new layer, or off) first, then `v.last_grid = None` so the text diff of the same render pass is a full
  paint, then the key picture at the pump's next tick. Stale pixels live for one network burst.
- S3. Full-screen graphics page -> text page with boxes: the full-screen pump is replaced by the layer pump
  (`G layer` puts the client in `KD_TEXT`), then S2. Text page with boxes -> full-screen page: as today (the new
  `G on` ends the layer).
- S4. Screen off: the pump idles as today; on: `G` + key picture.

## 2. Server pipeline

```
plugin.frames(ctx, camera, interval)  ->  CameraHub task per (source, camera)  ->  CameraFrame (RGB, in memory)
     camera scene (page)  or  LayerScene (boxes)   --render(t)-->  RGB picture
     TrueColourEncoder: tolerant tile differ -> native pixels -> zlib  ->  GfxPump (window, fps, bandwidth cap)
```

### 2.1 Plugin contract (plugin API 1.4, additions only)

`plugins/base.py`, exported from `ttywall.plugin_api`:

```python
class Plugin:
    async def frames(self, ctx: Context, camera: str, *, interval: float) -> AsyncIterator[bytes]:
        """Optional. Encoded pictures (JPEG, PNG or PPM) of one camera, about one per ``interval`` seconds, until
        cancelled. Read-only. Raise AuthError for rejected credentials, anything else for a failure; clean up in
        ``finally`` (the hub closes the generator). Never log the picture or a URL with credentials."""
```

Sources also publish the fact `cameras: [{"id": str, "name": str}]` (names only): it feeds the widget's picker
(`choices`) and the captions. `plugins/_camera.py` holds what the three sources share: `camera_label(view, id)`,
`snapshot_loop(fetch, interval)` (async generator around one `fetch() -> bytes`), `read_limited(resp, 16 MiB)`,
`check_url(url)`, `CameraWidget` (step 2).

`core/scheduler.py`: `_Instance` also keeps `plugin` and `ctx`; `Scheduler.frame_source(sid) -> (plugin, ctx) |
None`. Nothing else changes there.

### 2.2 `core/cameras.py`: `CameraHub`

```python
@dataclass(frozen=True)
class CameraFrame:  image: Image.Image; t: float; size: tuple[int, int]; seq: int; fmt: str   # size = source size
@dataclass
class CameraState:  frame: CameraFrame | None; error: str; last_try: float; interval: float

class CameraHub:
    def __init__(self, provider, metrics, *, clock=time.monotonic, wall=time.time, linger=30.0,
                 max_fetch=4, max_streams=8, on_frame=None): ...
    def want(self, source: str, camera: str, interval: float) -> CameraState   # demand; starts the task; never blocks
    def peek(self, source: str, camera: str) -> CameraState | None            # no demand (text placeholder)
    def active(self) -> list[tuple[str, str]]
    async def close(self) -> None
```

- One task per `(source, camera)`, started by the first `want`, cancelled when no `want` came for `linger`
  (30 s; a reaper task that exists only while cameras run). Its frame is dropped with it.
- The task iterates `plugin.frames(ctx, camera, interval=...)`. Interval = the smallest one wanted in the last
  `linger` seconds, clamped to 0.5..3600 s; a change restarts the generator. A replaced plugin instance
  (`provider(sid)` returns another object) restarts it too.
- Each picture: size limit, decode in a 2-thread executor (`Image.open`, formats JPEG/PNG/PPM only,
  `MAX_IMAGE_PIXELS` 40 MP, `draft("RGB", (1920, 1080))` for JPEG, `convert("RGB")`, shrink to fit 1920x1080).
  The decoded picture replaces the previous one (`seq += 1`); `on_frame` wakes the render loop.
- Failure: `error = redact(...)[:120]`, back-off 1 s doubling to 60 s; `AuthError`: 15 min (no lock-outs).
  The last good frame stays; consumers mark it stale after `max(10 s, 5 * interval)`.
- `max_fetch` snapshots in flight in total; at most `max_streams` cameras at once (the next one reports "too many
  cameras shown at once").
- Metrics, label `source` only (never a camera name or URL): `ttywall_camera_fetch_seconds` (histogram),
  `ttywall_camera_frames_total`, `ttywall_camera_bytes_total`, `ttywall_camera_errors_total{source,kind}`
  (`auth|timeout|http|decode|stream|other`), `ttywall_camera_active` (gauge).
- Wiring in `app.py`: `hub = CameraHub(scheduler.frame_source, metrics, on_frame=<the registry's render wake-up>)`;
  `registry.cameras = hub`; closed at shutdown. Nothing of the hub is reachable from `/api`.

### 2.3 Picture work: `render/gfx/camview.py` (Pillow, runs in the gfx worker thread)

- `fit_image(img, w, h, fit) -> Image`: `fit` = letterbox on black, `fill` = centre crop; `BILINEAR` when
  shrinking by less than 2, `reduce` + `BILINEAR` above; optional `sharpen` (`UnsharpMask(1, 60, 2)`).
- `tile(state, label, w, h, *, fit, sharpen, caption, now, tz) -> Image`: the picture, a caption bar (name left,
  time of the frame right, DejaVu from `scene.font`), `STALE mm:ss` in amber and a dimmed picture when stale, a
  drawn placeholder ("waiting for the camera", or "no picture" + the redacted error) when there is no frame.
- `tile_key(state, ...)`: what `tile` depends on (frame seq, stale flag, error, label, size); consumers cache by it.

### 2.4 `render/gfx/cameras.py`: `CameraScene` (camera pages)

`CameraScene(w, h, fmt, cameras=[(source, camera, label)], layout, fit, sharpen, captions, tz)`, attribute
`truecolour = True`, no `palette()`. `feed(states)` is called from the event loop under the pump lock
(`with_scene`); `render(t)` composes the tiles whose `tile_key` changed onto a kept canvas and returns **the same
object when nothing changed** (the encoder then sends nothing). `set_alert(crit, warn, muted, flash=, unknown=)`
draws a 4 px border in the alert colour and the counts in a 20 px header strip (page title, clock);
`set_hints` draws the key hints at the bottom. Layouts: `auto` (1 -> 1, 2 -> 2x1, 3-4 -> 2x2, 5-6 -> 3x2, 7-9 ->
3x3), `1`, `2x2`, `3x3`, `1+3` (one large tile on two thirds of the width, three stacked). Cameras beyond the
layout are not shown (the page editor says so). `custom` (`graphics.grid` + an `at` per camera entry, `core/camentry.py`
`parse_camera_page`) maps grid cells to pixels with `custom_rects` (edges at `k * size // cells`, the gap split over an
inner edge, empty cells black); `viewers.camera_spec` puts the cameras in reading order (by row, column of `at`) so
Up/Down walks the screen.

`gfx.make_scene("cameras", ...)` builds it. `viewers.graphics_spec` returns `(scene name, source id or "",
options)`; `_gfx_feed` keeps its radar part and, for a scene with `feed`, calls `hub.want(...)` per camera each
render pass and hands the states over. A camera page needs a true-colour encoding in the client's hello,
otherwise it is a text page.

Text version of a camera page (text displays, mirror, `/view`): the page's own boxes; when it has none,
`render/layout.py` draws one box per camera with the placeholder line (2.6).

### 2.5 `render/gfx/truecolour.py`: differ with tolerance, native encoder

```python
def dirty_rects_tol(shown, cur, tol=8, tile=16, gap=1) -> list[Rect]
def to_native(img, fmt) -> bytes            # "rgb565" | "xrgb8888"
def encode_true(seq, cur, rects, key, fmt, level=1) -> list[bytes]
class TrueColourEncoder:                    # same surface as PictureEncoder: reset(), key(cur[, rects]), delta(cur), seq
```

- Differ: `difference(shown.reduce(4), cur.reduce(4))`, max over the channels, threshold `tol`, `reduce(4)`, runs
  as in `differ.py`. Comparing 4x4 means ignores sensor noise but sees a small object. Measured (1080p, noise
  sigma 5): tol 4 -> 92 % of tiles dirty, tol 6 -> 10 %, tol 8 -> 0.15 %, tol 10 -> 0; a 6x6 px object and a
  global brightness step of 6 are still seen at tol 8. 2 ms per 1080p pair.
- `shown` is what the client has: after a delta only the sent rectangles are pasted into it, so slow drift
  (dusk) adds up until it passes the tolerance. `delta(cur)` returns `[]` at once when `cur is` the last object.
- `to_native`: no numpy. RGB565 = four `point` tables and two `ImageChops.add` into the low and high byte,
  `Image.merge("LA", (lo, hi)).tobytes()` (9 ms for 1080p); XRGB8888 = `tobytes("raw", "BGRX")` (3 ms).
  (Pillow 13 has no `BGR;16` packer.)
- `GfxPump.__init__`: `self._enc = TrueColourEncoder(fmt, tol) if getattr(scene, "truecolour", False) else
  PictureEncoder(level)`; `_work` skips `palette()`; `tick` builds `G on` with `enc` instead of `pal`
  (`encoder.g_on(..., pal=None, enc=name, layer=...)`). That is the whole change to the pump.

Resolution of a camera page: option `resolution: auto|full|half`. `half` renders at half size and uses `scale` 2
(a quarter of the bytes). `auto` = half when `w*h*Bpp*0.85 / interval` is more than the display's bandwidth cap
and the client offers scale 2. The bandwidth cap already delays pictures that exceed it (token bucket).

### 2.6 Pixel box layer on the server (step 2)

Generic contract (`ttywall.plugin_api`, 1.4), used by cameras now and by the clock next:

```python
class PixelBox(Protocol):                       # a widget that can also draw itself as pixels
    def render(self, view, canvas, caps) -> None: ...                 # text version, must always work
    def pixel_state(self, view, env, now) -> Hashable | None: ...     # None = text now; else a token: the picture
                                                                      # changes exactly when the token changes
    def render_pixels(self, view, env, w, h, now) -> "Image.Image": ...   # RGB, exactly w x h; worker thread, no I/O

@dataclass(frozen=True)
class PixelEnv:  source: str; cameras: CameraHub | None; timezone: str; fg: tuple; bg: tuple; accent: tuple
```

- `render/layout.py`: `render_page(..., pixels: PixelEnv | None = None)`. In `_draw_box`, for a widget with
  `pixel_state`: without `pixels` it calls `bind(env_for_text)` if present and `render` (text). With `pixels` and
  a token that is not None it leaves the interior blank and appends `PixelMark(index, widget, view, token, ix, iy,
  iw, ih)` to `grid.pixel_marks` (new slot on `Grid`, copied like `marks`).
- `viewers.render_pass`: a viewer is layer-capable when `graphics_spec` is None, mode is graphics, the hello has
  `layer`, a true-colour `enc` and `cell`, Pillow is there and `cols*cw <= w`, `rows*ch <= h`. For those the grid
  is rendered with `pixels=env` (cache key gains that flag). New `_layer(v, grid, now)`, called right before
  `self._diff`: applies S1, turns marks into pixel rectangles (`x*cw, y*ch, w*cw, h*ch`), starts/replaces/stops
  the layer pump per S2/S3 (`v.gfx_start(make, fps=min(fps, 10), max_kbs=..., layer=boxes, cell=cell)`;
  `v.gfx_layer` = the box list), and feeds `LayerScene.set(marks)`. The existing end-of-pass rule "stop the pump
  when text was painted" applies only when `v.gfx_layer is None`. The text mirror of such a display gets the
  `pixels=None` grid (`v.mirror_grid`, at most once a second).
- `render/gfx/layer.py`: `LayerScene(w, h, fmt, boxes)`, `truecolour = True`, `layer = True`; `set(marks)`
  stores widget, view and token per box; `render(t)` calls `render_pixels` for boxes whose token changed, pastes
  them into a kept canvas (black elsewhere), returns the same object when no token changed. The key picture's
  rectangles are the boxes (`encoder.key(cur, rects=boxes)`); deltas are found by the differ.
- `GfxPump`: `layer`/`cell` pass through to `g_on`; with a layer the first `G` is sent in `start()` (S2), later
  ones before each key picture as today.

### 2.7 Camera box widget (step 2): `plugins/_camera.py` `CameraWidget`

Registered as `camera` in `homeassistant`, `camera` and `protect` (`<source>.camera`). Options (`options_schema`):
`camera` (id; picker from the `cameras` fact), `fit` (`fit|fill`, default fit), `interval` (s, default 5, 0.5..3600),
`caption` (bool, default true), `sharpen` (bool).

- `pixel_state`: `env.cameras.want(env.source, camera, interval)`, returns `camview.tile_key(...)`; None when
  there is no hub.
- `render_pixels`: `camview.tile(...)`.
- `render` (text): one centred line, never an error: `[camera Driveway] 12:03:04 640x360` from `hub.peek` (time
  and source size of the last frame), `[camera Driveway] no picture yet`, or `[camera Driveway] text display`
  when nothing fetches it. A text display never causes a fetch. `size_hints = SizeHints((24, 6), (60, 20))`.

## 3. Sources and configuration

### 3.1 `homeassistant` (existing source)

`frames()`: `GET {url}/api/camera_proxy/{entity_id}` with the source's token (`Authorization: Bearer`), through
`ctx.http()`, timeout 10 s, `snapshot_loop`. Minimum interval 1 s (a 4K camera needs about 0.5 s per snapshot).
`entity_id` must match `^camera\.[a-z0-9_]+$`. Fact `cameras` from the `camera.*` entities of the registry the
plugin already loads (id + friendly name); `choices(ctx, "camera")` lists them. 401 -> `AuthError`. No new option.

### 3.2 `camera` (new source, `plugins/camera.py`, docs `docs/plugins/camera.md`)

```yaml
plugins:
  - id: cams
    type: camera
    username: viewer                # optional; secrets: password, token (write-only in the web form)
    auth: digest                    # none | basic | digest | bearer   (snapshot inputs)
    verify: true                    # runtime option, as for every HTTP source
    monitor: false                  # true: one snapshot per camera every `interval` (default 60 s), problem items
    cameras:
      - name: Driveway
        input: snapshot
        url: https://cam1.example.net/snap.jpg
      - name: Rack
        input: rtsp
        url: rtsp://cam2.example.net:554/stream2
        transport: tcp              # tcp | udp
        mode: stream                # stream = one ffmpeg kept running; grab = one frame per interval
```

- Camera id = `name` (unique in the instance, 1..40 printable characters). 1..32 cameras per instance; cameras
  with other credentials go in another instance.
- **No credentials in `url`**: `check_url` refuses userinfo (`user:pass@`) and literal credential query
  parameters (`password`, `passwd`, `pwd`, `token`, `key`, `apikey`, `api_key`, `secret`, `access_token`, `auth`)
  with "put it in the secret and write {password}". Placeholders `{username}`, `{password}`, `{token}` are filled
  at fetch time, percent-encoded. Schemes: `http`, `https` (snapshot), `rtsp`, `rtsps` (rtsp). Checked at start
  (`ConfigError`, a new hook `Plugin.check_config(raw)` called from `validate_options`) and so by the web write path (the form shows the reason, never the value).
- Snapshot: `GET` with `aiohttp.BasicAuth`, `aiohttp.DigestAuthMiddleware` (aiohttp >= 3.12, pinned in
  `pyproject.toml`), or a bearer header; no redirects to another host; 16 MiB limit; 10 s timeout.
- RTSP: `plugins/_ffmpeg.py`.
  - `find_ffmpeg()`: `$TTYWALL_FFMPEG`, else `ffmpeg` on `PATH`; missing -> the camera's error is "ffmpeg is not
    installed (RTSP needs it; snapshot cameras work without)".
  - `stream`: `ffmpeg -nostdin -hide_banner -loglevel error -rtsp_transport tcp -i URL -an -vf
    fps=1/INTERVAL,scale='min(1920,iw)':-2 -f image2pipe -c:v ppm pipe:1`; `read_ppm(stdout)` yields whole PPM
    pictures (header, then `w*h*3` bytes; anything else ends the stream). Watchdog: no picture for `max(15 s, 3 *
    interval)` -> kill. On any exit: `terminate`, 2 s, `kill`, always in `finally`; the hub's back-off restarts it.
  - `grab`: the same with `-frames:v 1`, run once per interval (default for `interval >= 30`).
  - The URL with `username:password@` is built in memory for argv only. stderr (last 2 kB) is redacted with the
    secret values and the URL pattern before it becomes the error; argv is never logged.
  - `subprocess` gets a minimal environment, `stdin=DEVNULL`, `start_new_session=True`.
- `run()`: publishes the `cameras` fact; with `monitor: true` one snapshot/grab per camera per interval and an
  item `camera/<name>` (`ok`, or `severity.no_picture`, default warn: "no picture for 3 min").
- `test()`: fetches one picture of up to four cameras and returns sizes only:
  `Driveway: 1920x1080 JPEG 412 kB in 0.3 s`. The web interface shows no camera picture, with one exception
  since #243: the page editor's Graphics preview when a signed-in administrator ticks **Live camera pictures** (never
  for an API token, `Cache-Control: no-store`, nothing kept); `/view` and the text mirror show the placeholder line.

### 3.3 `protect` (new source, `plugins/protect.py`, docs `docs/plugins/protect.md`)

Checked against Ubiquiti's published OpenAPI document "UniFi Protect API" (`developer.ui.com/protect/v7.2.105/openapi.json`):

| Use | Request | Notes from the spec |
|---|---|---|
| version (`test`) | `GET /proxy/protect/integration/v1/meta/info` | `{"applicationVersion": str}` |
| list | `GET .../v1/cameras` | array of `{id, name (string or null), state: CONNECTED|CONNECTING|DISCONNECTED, mac, modelKey, hasPackageCamera, ...}` |
| picture | `GET .../v1/cameras/{id}/snapshot?highQuality=true|false&channel=main|package` | `200 image/jpeg`; `503` = camera offline; errors `{"error", "name"}` |
| live (optional) | `GET .../v1/cameras/{id}/rtsps-stream` | `{high, medium, low, package}`: URL or null |

Local base `https://<console>/proxy/protect/integration` (the spec's "Local Console" server).
Options: `url`, `fingerprint`/`verify` (runtime), `high_quality` (bool, default false), `stream`
(`off|low|medium|high`, default off), `cameras` (optional list of names/ids to keep), `severity.camera_offline`
(default warn). Secret: `api_key`. Camera id = Protect's `id`; captions use `name`.

- `run()`: `GET cameras` every interval (30 s): fact `cameras`, items `camera/<id>` (`DISCONNECTED` -> offline).
- `frames()`: snapshot loop (min interval 1 s). With `stream` set and a non-null URL from the **GET** above: the
  ffmpeg runner of 3.2 on that URL. The URL carries a token: it is treated as a secret (never stored, logged or
  shown; added to the redaction list). A null URL -> snapshots, and the fact `stream_missing: [names]`.
- The spec also has `PATCH`, `POST .../rtsps-stream` (creates streams), PTZ and talkback operations. The plugin
  has one request helper that can only `GET` and a path allow-list of the four rows above (test: every request of
  the fake is a `GET` on an allowed path).

VERIFY (not in the spec; check on a real console before calling the page final):

1. The header is `X-API-KEY` (as the Network integration API and third-party clients use; the spec has no
   security scheme).
2. Whether a key can be limited: the spec has no scopes, so **the key can probably write**. The docs must say so
   and recommend a key made by a dedicated restricted user, if Protect allows that.
3. Status codes for a bad key (401/403 assumed -> `AuthError`) and any rate limit (429 -> back-off).
4. Snapshot size without `highQuality` (reports say 640x360), and its latency.
5. RTSPS URL form (`rtsps://<console>:7441/<token>?enableSrtp`) and that ffmpeg plays it (`rtsps` needs TLS; the
   console's certificate is self-signed: `-tls_verify 0` is ffmpeg's default).
6. Minimum Protect version that has `/v1/cameras/{id}/snapshot`.

### 3.4 Privacy and security notes for the docs

- A picture is visible to anyone who can see the display; the web interface, the API, MQTT and backups never
  contain one. The last frame of a camera is forgotten 30 s after the last display stopped showing it.
- ffmpeg's command line holds the RTSP URL with the password while it runs; processes of the same user inside
  the container can read it (`/proc/<pid>/cmdline`). Use a camera account that can only view.
- Exports and backups hold camera names and credential-free URLs; secrets stay encrypted as for every source.
- `Dockerfile`: `apt-get install -y --no-install-recommends ffmpeg` in the final stage (owner decision, both
  architectures; note the image size in the release notes). A start-up log line says whether ffmpeg was found.

### 3.5 Page option and schema (`config.py`)

```yaml
pages:
  cams:
    graphics:
      scene: cameras
      cameras: [{source: ha, camera: camera.driveway}, {source: cams, camera: Rack}]   # 1..9
      layout: auto          # auto | 1 | 2x2 | 3x3 | 1+3
      fit: fit              # fit | fill
      interval: 2           # seconds, 0.5..3600
      captions: true
      sharpen: false
      resolution: auto      # auto | full | half
      tolerance: 8          # 0..32, 0 = send every change
```

The `graphics` schema becomes `oneOf` [radar (today's properties), cameras (these)], both
`additionalProperties: false`. Box: `{widget: ha.camera, at: ..., options: {camera: camera.driveway, fit: fill,
interval: 5}}`. Web: the page editor's graphics section gets the scene choice and a camera list (source +
camera picker); the box editor needs nothing new (generated from `options_schema`).

## 4. Measurements and budget

This machine (Ryzen 5 9600X, Python 3.13, Pillow 13), synthetic 1080p photo with noise; a Pi 4 is about 5x slower
per core, and the owner measured 64 ms average decode + draw for a full 1080p RGB565 frame on one.

| Step | Here | Pi 4 estimate |
|---|---|---|
| server: JPEG 2688x1512 decode (`draft`) + scale to 1080p | 32 ms | (server) |
| server: tolerant differ 1080p | 2 ms | (server) |
| server: to RGB565 / XRGB8888 | 9 / 3 ms | (server) |
| server: zlib level 1 of 4.1 MB (levels 3 and 6 are not smaller) | 64 ms | (server) |
| client: inflate + row copies, full 1080p frame | 13 ms | 65 ms (measured 64) |
| client: half resolution, inflate + double + copy | 5 ms | 25 ms |
| client: reblit one 640x360 box from the shadow | under 1 ms | 2 ms |

Sizes (zlib 1, RGB565, noisy synthetic picture = worst case; the owner's real camera gave 2.5 MB at 1080p):
1920x1080 3.6 MB, 960x540 0.9 MB, 640x360 0.4 MB. So: a 640x360 box every 5 s is under 100 kB/s; a 2x2 page at
half resolution every 2 s is about 0.5 MB/s when everything moves and far less for still scenes; a full-resolution
single camera every 2 s needs a bandwidth setting of 2000 kB/s or more (documented in `display-device.md`).

## 5. Build steps

**Step 1: sources, true colour, camera pages.**
New: `core/cameras.py`, `plugins/_camera.py` (without the widget), `plugins/_ffmpeg.py`, `plugins/camera.py`,
`plugins/protect.py`, `render/gfx/camview.py`, `render/gfx/cameras.py`, `render/gfx/truecolour.py`.
Changed: `plugins/base.py` + `plugin_api.py` (`frames`, API 1.4), `core/scheduler.py` (`frame_source`),
`plugins/homeassistant.py` (`frames`, fact, choices), `render/gfx/__init__.py` (`make_scene`), `encoder.py`
(`g_on` keys), `gfxpump.py` (encoder choice), `displayws.py` (`_clean_gfx` keeps `enc`), `viewers.py`
(`graphics_spec`, `_gfx_feed`), `render/layout.py` (camera page text version), `config.py` (schema), `app.py`
(hub), `web` page editor (scene choice), client (`GFX_ENCODINGS`, `Fb.blit_raw`, `Graphics.on_g/on_p`),
`Dockerfile`, `pyproject.toml`. Docs: `plugins/camera.md`, `plugins/protect.md`, `plugins/homeassistant.md`,
`wire.md` 5.1/5.2, `display-device.md`, `INTERFACES.md`, `architecture.md` D26 note, `CLAUDE.md` current state.

**Step 2: pixel box layer, camera box.**
New: `render/gfx/layer.py`. Changed: `plugins/base.py` + `plugin_api.py` (`PixelBox`, `PixelEnv`),
`plugins/_camera.py` (`CameraWidget`, registered in the three sources), `render/cells.py` (`PixelMark`,
`Grid.pixel_marks`), `render/layout.py` (`pixels=`), `viewers.py` (`_layer`, cache key, end-of-pass rule,
mirror), `gfxpump.py`/`encoder.py` (`layer`, `cell`, key rectangles), `displayws.py` (`cell`, `layer`, `S.cell`),
client (`cell_size()`, `Layer`, reblit hooks in `_on_frame`, `set_screen`, `_vt_acquire`, font, identify).
Docs: `wire.md` new 5.5 "Pixel boxes", `display-device.md` (what to check on the device), `plugins.md`
(`PixelBox`), `INTERFACES.md`.

## 6. Tests (synthetic pictures only: `tests/camfakes.py` makes gradients and a test card with Pillow)

Step 1:
- `tests/render/gfx/test_truecolour.py`: `to_native` against per-pixel reference values for both formats; the
  **client's decoder against the server's encoder** (load `client/ttywall-tty` as in `tests/client/gfxfake.py`, a
  file as framebuffer: encode -> `Graphics.on_g/on_p` -> bytes equal `to_native(picture)`), for scale 1 and 2,
  split messages, odd sizes; differ: noise below the tolerance sends nothing, a small object is sent, drift adds
  up, `tol=0` equals `dirty_rects`; client protocol errors (wrong `enc`, short data, zlib bomb).
- `tests/core/test_cameras.py` (fake provider, fake clock): start on demand, shared by two wanters, smallest
  interval wins, stop 30 s after the last `want`, frame dropped, back-off, `AuthError` wait, concurrency limit,
  oversize and non-image bodies refused, instance replaced, metrics without names/URLs, nothing written under
  the data directory.
- `tests/plugins/test_camera.py` with `tests/plugins/fakes/camera_http.py` (aiohttp server: none/basic/digest/
  bearer, wrong password, slow, 404, 20 MiB body, redirect) and `tests/plugins/fakes/ffmpeg` (a Python script
  put on `PATH`/`TTYWALL_FFMPEG`: writes PPM pictures at the asked rate, records its argv to a file, modes
  `--die`, `--hang`, `--garbage`, stderr containing the URL): stream and grab, watchdog, kill on stop (no
  process left), stderr and errors redacted, URL with credentials refused at validation, placeholders, `test()`
  output has sizes only. One test with the real `ffmpeg` (`-f lavfi -i testsrc` to a pipe through the same
  `read_ppm`), skipped without it.
- `tests/plugins/test_protect.py` + `fakes/protect.py`: list, snapshot, 503, bad key, stream URL null/present,
  token never in state/log/error, only allowed `GET`s. `tests/plugins/test_homeassistant.py`: `camera_proxy`
  path and header, entity id check.
- Redaction sweep (`tests/test_camera_secrets.py`): run each source with a marker password/token against failing
  fakes, then search logs (caplog), `/api/state`, `/api/v1/plugins`, the YAML export, an unencrypted backup and
  `/metrics` for the marker and for any picture bytes.
- `tests/transport/test_camera_pages.py`: camera page on a true-colour display (G with `enc`, key picture, delta
  only for the changed tile, nothing sent when no frame changed, bandwidth cap honoured), text on a client
  without the encoding, layouts, `resolution: half`; goldens for the text version (`tests/golden/`).
- Schema tests (`tests/test_config.py`), plugin checklist (`scripts/plugin-check camera`, `protect`), docs rules.

Step 2:
- `tests/render/test_pixel_layout.py`: blank interior + marks with `pixels`, placeholder goldens without;
  placement for 8x16, 12x24, 16x32 cells on 1920x1080 and 1280x720 (rectangles inside the picture, on cell
  borders, margins right/below untouched).
- `tests/client/test_layer.py`: `G layer` validation, shadow, reblit after `D`, after screen on, on VT acquire;
  no reblit before the key picture; same boxes keep the shadow, other boxes drop it; font change, identify,
  `G off`, disconnect end the layer; `cell` mismatch is ignored with `S` + `R`; VT stays `KD_TEXT`.
- `tests/transport/test_layer.py`: frame order `G`, full `D`, key `P` on start, page change, overlay over a box
  (S1), leaving; full-screen page <-> box page (S3); one fetch shared by a box and a page; text display causes
  no fetch; mirror shows the placeholder.
- End to end (`tests/client/test_layer_e2e.py`): real server + client with a file framebuffer and the fake
  camera server: the box's pixels in the file equal the server's picture.

Full suite green after each step (`-m pytest -q -p no:warnings`).

## 7. Risks

- **Not run on hardware.** The layer relies on: fbcon leaves pixels alone until a cell is rewritten; console
  output is drawn before `write()` returns; unblank and VT switch-back redraw text before the client reblits.
  Rule 4/5 plus the server's key picture after `R` heal every case within one picture, but flicker on the
  5 minute full repaint must be looked at on the Pi (checklist in `display-device.md`). Kernel messages printed
  on the console can cover a box until the next `D`.
- fbdev emulation with a shadow buffer (some DRM drivers) is fine for mmap writes (the radar already uses it),
  but a font the kernel reports wrongly disables the layer (`layer` not offered). A rotated console works since #543
  (the server turns the boxes into framebuffer coordinates).
- Sensor noise and H.264 keyframe "breathing" can defeat the tolerance: `tolerance` and `resolution` are the
  knobs; the bandwidth cap is the backstop (pictures arrive later, never queue).
- A Protect API key probably has write rights (VERIFY 2); the plugin's `GET` allow-list is the guard.
- Digest lock-outs: auth failures wait 15 min.
- ffmpeg: argv exposure (3.4), zombie processes (always killed in `finally`, test), image size (+ about 80 MB
  with recommends off; measure in the build).
- Merge conflicts with the parallel radar/pump job: the pump change is three hooks (`__init__`, `_work`, `tick`);
  if that job adds "idle when unchanged", `delta() == []` already is that path.
- Memory: up to 6 MB per shown camera (1080p RGB) on the server, 4 to 8 MB shadow on the client while a layer is on.
