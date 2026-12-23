# Camera pages: smooth video (#283)

Level 3 of #149. Question: how far can a camera page go towards video with what is already built, and what would real
video need? Answer in short: **up to 10 pictures a second for up to FOUR cameras, as an opt-in, with the same encodings; real
video (H.264 decoded on the device) would be a separate helper and is not built.** The default is unchanged (a picture every
2 s, never faster than every 0.5 s).

## 1. Measurements

`scripts/measure-video.py` (synthetic moving pictures, no real camera; `PYTHONPATH=src python scripts/measure-video.py
--size 1920x1080`). Server side, one core of a Ryzen 5 9600X, Python 3.13, Pillow 13, zlib level 1, tolerance 8. The
figures are the tolerant differ + native conversion + zlib of one picture; JPEG/H.264 decoding by ffmpeg comes on top.

| scene (1080p) | format | server ms/picture | kB/picture | kB/s at 5 / 10 / 15 / 25 fps |
|---|---|---|---|---|
| a few moving objects on a still scene | RGB565 | 3.0 | 16 | 80 / 161 / 241 / 402 |
| the same | XRGB8888 | 2.4 | 31 | 157 / 313 / 470 / 784 |
| whole picture moves (pan), smooth texture | RGB565 | 5.0 | 96 | 478 / 957 / 1,435 / 2,392 |
| the same | XRGB8888 | 5.4 | 191 | 954 / 1,907 / 2,861 / 4,768 |
| worst case: every pixel noisy (from cameras.md, section 4) | RGB565 | about 70 | 3,600 | 18,000 at 5 fps |

The first four rows are a lower bound: the synthetic texture is smoother than a camera at night. 1280x720 is 0.6 to 0.7
of those figures, 960x540 (the `resolution: half` path) a third.

Client side (the owner's Pi 4 measurement, docs/design/cameras.md section 4): inflate + row copies of a **full** 1080p
RGB565 picture 65 ms, half resolution 25 ms, one core. The differ means a picture with a few moving objects touches a
few percent of the pixels: well below 10 ms. So the device can follow 10 pictures a second when little moves, about 15
at most when everything moves, and then it is the only thing it does.

Camera side: `ffmpeg` already runs as one stream per camera with `fps=1/interval` and a PPM pipe (`plugins/_ffmpeg.py`);
`fps=10` makes it decode every frame it keeps, about 1 core for 1080p H.264 in software on the server, and a 1080p PPM is
6 MB, so 60 MB/s through the pipe at 10 fps (local, but not free).

## 2. What this means

* Bandwidth: with a still scene, 10 fps fits in 200 to 400 kB/s; a busy scene needs 1 to 2 MB/s. The display's
  `bandwidth` cap (default 500 kB/s) stays the limit: the pump delays pictures that exceed it and halves the rate
  (`GfxPump`, down to 5 fps). Nothing new is needed to stay inside the caps; a user who wants video raises `bandwidth`
  and `fps` on the display.
* Server CPU: one stream is fine (decode about 1 core, encode under 10 ms). Four 1080p streams could be 4+ cores, so
  substreams are the advice for several cameras (section 2a); the hub still runs a stream only while a display shows it.
* Device CPU: a Pi 4 draws at most about 10 full pictures a second; Pi 3 and Zero are not for this.
* No audio, no buffering, latency about 0.3 s plus the network. Not video in the sense of a player: motion jerks when
  the cap lowers the rate, and tearing is possible (the differ pastes rectangles).

## 2a. Several cameras, measured

`scripts/measure-video.py --cameras N --source WxH --fps F` runs the real path: N ffmpeg processes read an H.264 test
clip at real time, the camera hub decodes their pictures, the camera scene composes one 1920x1080 RGB565 page and the
encoder makes the bytes. Ryzen 5 9600X, Python 3.13, no bandwidth cap (what a display would be offered), 10 s each:

| cameras x stream | pictures/s each | server cores | ffmpeg cores | kB/s |
|---|---|---|---|---|
| 1 x 640x360 | 5 / 10 | 0.16 / 0.28 | 0.03 / 0.03 | 1,122 / 2,005 |
| 4 x 640x360 | 5 / 10 | 0.16 / 0.27 | 0.10 / 0.11 | 993 / 1,517 |
| 1 x 1920x1080 | 5 / 10 | 0.18 / 0.35 | 0.14 / 0.16 | 1,153 / 1,803 |
| 4 x 1920x1080 | 5 / 10 | 0.44 / 0.79 | 0.62 / 0.70 | 840 / 1,619 |

The test clip decodes much more cheaply than a real camera (section 1 assumes about a core for 1080p): read the ffmpeg
column as a floor and the differences between rows. What several cameras do NOT change: they share one picture, so the
bytes and the device's drawing are bounded by the screen, as for one camera (a moving whole screen: section 1), and the
display's `fps` and `bandwidth` caps hold (the default 500 kB/s halves the resolution). So `video: true` allows one to
four cameras. More than four is refused: nine streams is a server's worth of decoding for tiles of 640x360. The device
side was not measured with several cameras on real hardware.

## 3. Step 1 (built): `video: true`

* Page option `graphics.video: true` (YAML, import or the "smooth video" checkbox of the camera page editor):
  allows `interval` (page or entry) from **0.1 s** instead of 0.5 s, so 2 to 10 pictures a second. Validated at load
  and on every write (`core/camentry.py`): `video` needs one to four cameras (section 2a), otherwise the page is refused; without
  `video` an interval below 0.5 is refused (it used to be refused by the schema).
* Nothing else changes: same encodings, same differ, the display's `fps` and `bandwidth` caps, the pump's load
  control and `resolution: auto` (half resolution when the cap would be spent, using the interval).
* `snapshot` cameras keep their floor of one picture a second (an HTTP request per picture); RTSP (`mode: stream`) and
  sources whose `frames` deliver faster are the ones that can use it. A 10 fps wish on a snapshot camera shows a
  picture a second.
* The hub clamp lowered from 0.5 to 0.1 s; only validated pages reach it.

```yaml
pages:
  driveway-live:
    graphics:
      scene: cameras
      cameras: [cams/Driveway]
      video: true
      interval: 0.2          # 5 pictures a second
      resolution: half       # a quarter of the bytes; auto picks it when the bandwidth cap needs it
displays:
  hall:
    fps: 15
    bandwidth: 1500          # kB/s
```

## 4. Not built (needs its own decision)

* **A helper on the device that decodes H.264 itself** (installer `--with-video`, an RTSP/HLS stream straight to the
  display, hardware decoding through V4L2/DRM without X11, e.g. `ffmpeg -hwaccel drm` or `gstreamer kmssink`). It
  bypasses the server (so no pause/priority/keys/overlays on the picture), needs the camera credentials on the
  device, and is a large new surface: the server could never again claim "a display only writes received bytes".
  Recommendation: do not build it in this design; if wanted, a separate design with the credential question
  (a short-lived restream URL from the server's own ffmpeg `-c copy` would keep credentials on the server).
* Built later (#283): several cameras at video rates (section 2a), uploaded still pictures and half-block thumbnails in
  text mode (docs/plugins/camera.md). The device-side helper above stays decided against.
