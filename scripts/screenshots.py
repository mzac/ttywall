#!/usr/bin/env python3
"""Regenerate the text-screen and web-interface screenshots in docs/images/ from a throwaway ttywall server with synthetic data only.

    PYTHONPATH=src .venv/bin/python scripts/screenshots.py [--out docs/images] [--keep]

Starts small fake servers (tests/plugins/fakes) and a ttywall server on ephemeral ports in a temporary directory
(example names only), signs in with Playwright (/usr/bin/chromium) and writes optimised PNGs. Never touches a
running instance or real data."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
CHROMIUM = "/usr/bin/chromium"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Fakes:
    """The fake source servers, on one asyncio loop in a background thread."""

    def __init__(self) -> None:
        from tests.plugins.fakes.alerts import FakeAlerts
        from tests.plugins.fakes.httpjson import FakeHttpJson
        from tests.plugins.fakes.prometheus import FakePrometheus
        self.alerts = FakeAlerts(token=None)
        self.json = FakeHttpJson(token="demo-token")
        self.prom = FakePrometheus(token="demo-token")
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)

    def start(self) -> None:
        self.thread.start()
        a, j, p = self.alerts, self.json, self.prom
        import datetime
        def ago(minutes: int) -> str:
            t = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes)
            return t.strftime("%Y-%m-%dT%H:%M:%SZ")
        a.fire("HighMemoryUsage", "warning", "node2.example.net:9100", "Memory above 90% for 10 minutes",
               starts=ago(14))
        a.fire("DiskAlmostFull", "critical", "node1.example.net:9100", "/var/lib at 96%", starts=ago(38))
        a.fire("CertificateExpiresSoon", "warning", "web.example.com", "TLS certificate expires in 9 days",
               starts=ago(190))
        j.docs["/api/ups"] = {"status": "online", "load_pct": 38, "battery_pct": 100, "runtime_min": 42,
                              "temp_c": 29.5}
        j.docs["/api/backup"] = {"last_ok_hours": 7, "size_gb": 118.4}
        mem = 'node_memory_used_percent'
        p.set("100 - avg by (instance) (rate(node_cpu_seconds_total{mode=\"idle\"}[5m])) * 100",
              ({"instance": "node1"}, 23.4), ({"instance": "node2"}, 61.0), ({"instance": "node3"}, 8.7))
        p.set(mem, ({"instance": "node1"}, 54.2), ({"instance": "node2"}, 91.5), ({"instance": "node3"}, 33.0))
        p.set("node_hwmon_temp_celsius", ({"instance": "node1"}, 48.0), ({"instance": "node2"}, 71.0),
              ({"instance": "node3"}, 39.5))
        p.set("count(up == 1)", ("scalar", 14))
        for f in (a, j, p):
            asyncio.run_coroutine_threadsafe(f.start(), self.loop).result(10)


def config(fk: Fakes, http: int, https: int) -> dict:
    return {
        "server": {"http": {"listen": f"127.0.0.1:{http}"}, "https": {"listen": f"127.0.0.1:{https}"},
                   "timezone": "UTC", "theme": "dark16"},
        "plugins": [
            {"id": "clock", "type": "clock"},
            {"id": "prom", "type": "promql", "url": fk.prom.url, "interval": "5s",
             "queries": [
                 'cpu | title=CPU unit=% warn=70 crit=90 rows=instance | 100 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100',
                 "mem | title=Memory unit=% warn=80 crit=95 rows=instance | node_memory_used_percent",
                 "temp | title=Temperature unit=C warn=65 crit=80 rows=instance | node_hwmon_temp_celsius",
                 'nodes_up | title="Targets up" | count(up == 1)']},
            {"id": "alerts", "type": "alerts", "url": fk.alerts.url, "interval": "5s"},
            {"id": "ups", "type": "http_json", "base_url": fk.json.url, "auth": "bearer",
             "interval": "5s", "endpoints": ["ups /api/ups", "backup /api/backup"],
             "values": ["ups status /status ok_if=online title=UPS",
                        "ups load /load_pct unit=% warn=70 crit=90 title=Load",
                        "ups battery /battery_pct unit=% warn=50 crit=20 dir=below title=Battery",
                        "ups runtime /runtime_min unit=min warn=15 crit=5 dir=below title=Runtime",
                        "backup age /last_ok_hours unit=h warn=26 crit=48 title=\"Last backup\""]},
            {"id": "nas-backup", "type": "selftest", "interval": "2s",
             "items": [{"key": "nas/share", "title": "nas share", "severity": "ok"},
                       {"key": "nas/snapshots", "title": "nas snapshots", "severity": "ok"}],
             "stale": [{"at": "20s", "for": "1h"}]},
        ],
        "pages": {
            "overview": {"title": "Overview", "grid": {"cols": 12, "rows": 12}, "boxes": [
                {"widget": "problems", "at": [0, 0, 7, 6]},
                {"widget": "clock.clock", "at": [7, 0, 5, 3]},
                {"widget": "alerts.summary", "at": [7, 3, 5, 3]},
                {"widget": "prom.meters", "options": {"query": "cpu"}, "at": [0, 6, 7, 6]},
                {"widget": "ups.tiles", "options": {"endpoint": "ups"}, "at": [7, 6, 5, 6]}]},
            "infrastructure": {"title": "Infrastructure", "grid": {"cols": 12, "rows": 12}, "boxes": [
                {"widget": "prom.table", "at": [0, 0, 6, 8]},
                {"widget": "ups.tiles", "options": {"endpoint": "ups"}, "at": [6, 0, 6, 4]},
                {"widget": "prom.meters", "options": {"query": "mem"}, "at": [6, 4, 6, 4]},
                {"widget": "problems", "at": [0, 8, 12, 4]}]},
            "alerts": {"title": "Alerts", "grid": {"cols": 12, "rows": 12}, "boxes": [
                {"widget": "alerts.alerts", "at": [0, 0, 12, 4]},
                {"widget": "nas-backup.summary", "at": [0, 4, 5, 3]},
                {"widget": "alerts.summary", "at": [5, 4, 7, 3]},
                {"widget": "problems", "at": [0, 7, 12, 5]}]},
        },
        "dashboards": {"wall": {"pages": ["overview", "infrastructure", "alerts"], "theme": "dark16"}},
    }


def start_viewer(tmp: Path, key: str, https: int, env: dict) -> subprocess.Popen:
    """A fake display: client/ttywall-tty --view on a 160x45 pty whose output is thrown away."""
    import fcntl
    import pty
    import struct
    import termios
    state = tmp / "view"
    state.mkdir()
    kf = tmp / "view.key"
    kf.write_text(key)
    url = f"https://127.0.0.1:{https}"
    subprocess.run([sys.executable, str(ROOT / "client" / "ttywall-tty"), "--state-dir", str(state), "--server", url,
                    "--store-key", str(kf)], check=True, cwd=ROOT, env=env, capture_output=True)
    kf.unlink()
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 160, 0, 0))
    proc = subprocess.Popen([sys.executable, str(ROOT / "client" / "ttywall-tty"), "--view", "--state-dir",
                             str(state), "--server", url, "--name", "living-room"], stdin=slave, stdout=slave,
                            stderr=subprocess.DEVNULL, cwd=ROOT, env=env, start_new_session=True)
    threading.Thread(target=lambda: [None for _ in iter(lambda: os.read(master, 65536), b"")] if True else 0,
                     daemon=True).start()
    return proc


def optimise(path: Path) -> None:
    """Shrink a PNG: palette-quantise (the UI is a handful of colours) when Pillow is there."""
    try:
        from PIL import Image
    except ImportError:
        return
    im = Image.open(path).convert("RGB")
    im.quantize(colors=96, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(path, optimize=True)


def montage(shots: list[Path], path: Path) -> None:
    """Screenshots two across as one picture at half size; the single ones are removed."""
    from PIL import Image
    ims = [Image.open(p).convert("RGB") for p in shots]
    w, h = ims[0].width // 2, ims[0].height // 2
    sheet = Image.new("RGB", (2 * w + 6, (len(ims) + 1) // 2 * (h + 6) - 6), (90, 90, 90))
    for i, im in enumerate(ims):
        sheet.paste(im.resize((w, h), Image.LANCZOS), ((i % 2) * (w + 6), (i // 2) * (h + 6)))
    sheet.save(path, optimize=True)
    for p in shots:
        p.unlink()
    optimise(path)


TEXT_SAVERS = ("aquarium", "pipes", "maze", "life", "polylines", "ant", "sort", "boids")    # drawn by the server as text on every display


def shoot(base: str, pw: str, out: Path) -> None:
    from playwright.sync_api import sync_playwright
    out.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []

    def save(target, name: str, **kw) -> None:
        path = out / name
        target.screenshot(path=str(path), **kw)
        optimise(path)
        made.append(path)

    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM)
        pg = br.new_context(viewport={"width": 1500, "height": 1000}).new_page()
        pg.goto(base + "login")
        pg.fill("#username", "admin")
        pg.fill("#password", pw)
        pg.keyboard.press("Enter")
        pg.wait_for_url(lambda u: not u.endswith("/login"))
        csrf = pg.evaluate("fetch('api/v1/auth/me').then(r => r.json()).then(d => d.csrf_token)")

        def api(method: str, path: str, body: dict) -> dict:
            r = pg.request.fetch(base + "api/v1/" + path, method=method, data=body,
                                 headers={"X-CSRF-Token": csrf, "Content-Type": "application/json"})
            if not r.ok:
                raise SystemExit(f"{method} {path}: {r.status} {r.text()}")
            return r.json()

        api("PUT", "displays/living-room/assignment", {"dashboard": "wall"})

        # the display itself: Displays > Open (the live view of what the 160x45 console shows)
        for page, theme, name in (("overview", "dark16", "dashboard-overview"),
                                  ("infrastructure", "dark16", "dashboard-infrastructure"),
                                  ("alerts", "amber", "dashboard-alerts-amber"),
                                  ("overview", "light16", "theme-light"),
                                  ("infrastructure", "green", "theme-green")):
            api("POST", "displays/living-room/command", {"command": "theme", "theme": theme})
            api("POST", "displays/living-room/command", {"command": "page", "page": page})
            pg.goto(base + "view?display=living-room")
            pg.wait_for_function("p => document.querySelector('#view-info').textContent.includes(p)",
                                 arg=f"page {page}", timeout=15000)
            pg.wait_for_timeout(1500)
            save(pg.locator("#view-screen"), name + ".png")
        api("POST", "displays/living-room/command", {"command": "theme", "theme": "dark16"})
        api("POST", "displays/living-room/command", {"command": "page", "page": "overview"})

        # the savers as the server draws them for a text display, painted by the live view in place of the dashboard
        shots = []
        for style in TEXT_SAVERS:
            frame = api("POST", "screensaver/preview", {"style": style, "cols": 160, "rows": 45, "theme": "dark16"})
            screen = "**/api/v1/displays/living-room/screen*"
            pg.route(screen, lambda route, _request, f=frame: route.fulfill(json=f))
            pg.goto(base + "view?display=living-room")
            pg.wait_for_timeout(2500)
            save(pg.locator("#view-screen"), f"saver-{style}.png")
            shots.append(made.pop())
            pg.unroute(screen)
        montage(shots, out / "screensavers-text.png")
        made.append(out / "screensavers-text.png")

        pg.goto(base)
        pg.wait_for_timeout(1500)
        save(pg, "web-overview.png")

        pg.goto(base + "displays")
        pg.wait_for_timeout(1500)
        save(pg.locator("#displays"), "displays.png")
        pg.locator("#displays [data-control]").first.click()
        pg.wait_for_selector(".modal .ctl:not(.loading)")
        pg.wait_for_timeout(500)
        save(pg.locator(".modal").first, "display-control.png")
        pg.keyboard.press("Escape")

        pg.goto(base + "sources")
        pg.wait_for_timeout(1500)
        # headless Chromium has no font with the padlock of "read-only": drop it rather than show an empty box
        pg.evaluate("""() => { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            while (w.nextNode()) w.currentNode.nodeValue = w.currentNode.nodeValue.replace(/\\p{Extended_Pictographic}\\uFE0F?/gu, ''); }""")
        save(pg.locator("table").last, "sources.png")
        pg.click("#new-source")
        pg.fill(".sp-search", "promql")
        pg.click(".sp-tile[data-type=promql]")
        pg.wait_for_selector(".modal [id=src-id]")
        modal = pg.locator(".modal").first
        pg.fill(".modal [id=src-id]", "prom-lab")
        pg.fill(".modal [id=f-url]", "http://prometheus.example.net:9090")
        pg.wait_for_timeout(300)
        save(modal, "source-add.png")
        pg.keyboard.press("Escape")

        pg.goto(base + "displays#pages")
        pg.wait_for_timeout(800)
        pg.locator("tr", has_text="overview").filter(has_text="12 x 12").get_by_text("Edit").click()
        pg.wait_for_selector(".modal.modal-editor #page-form")
        pg.wait_for_selector("#preview span")
        pg.select_option("#prev-size", label=pg.locator("#prev-size option", has_text="160 x 45").first.text_content())
        pg.get_by_role("button", name="Refresh preview").click()
        pg.wait_for_timeout(4000)
        save(pg.locator(".modal.modal-editor"), "page-editor.png")
        pg.keyboard.press("Escape")

        pg.goto(base + "settings")
        pg.wait_for_timeout(1200)
        pg.get_by_role("tab", name="MQTT").click() if pg.get_by_role("tab", name="MQTT").count() else pg.get_by_text("MQTT", exact=True).last.click()
        pg.wait_for_timeout(600)
        pg.locator("#m-host").fill("mqtt.example.net")
        pg.locator("#m-port").fill("1883")
        pg.locator("#m-username").fill("ttywall")
        pg.wait_for_timeout(300)
        save(pg, "settings.png", clip={"x": 0, "y": 0, "width": 1500, "height": 640})

        # the Timers page (#204): its own source, made last so that it is in none of the pictures above
        api("POST", "plugins", {"id": "kitchen", "type": "timer", "config": {"timers": [
            {"id": "standup", "label": "Stand-up", "kind": "countdown", "target": "09:30", "repeat": "daily",
             "days": "mon,tue,wed,thu,fri"},
            {"id": "tea", "label": "Tea", "kind": "timer", "duration": "5m"},
            {"id": "run", "label": "Test run", "kind": "stopwatch"}]}})
        pg.set_viewport_size({"width": 1280, "height": 720})
        pg.goto(base + "timers")
        pg.locator(".live-card[data-key='kitchen/tea'] button", has_text="Start").click()
        pg.wait_for_timeout(2500)
        save(pg, "web-timers.png")
        pg.goto(base + "timers#countdowns")
        pg.locator("#countdowns button", has_text="Edit").click()
        pg.wait_for_timeout(500)
        save(pg.locator(".modal").first, "web-timers-countdown.png")
        br.close()
    for f in made:
        print(f"{f.name}: {f.stat().st_size // 1024} KB")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(ROOT / "docs" / "images"))
    ap.add_argument("--keep", action="store_true", help="keep the temporary directory")
    args = ap.parse_args()
    import yaml
    fk = Fakes()
    fk.start()
    tmp = Path(tempfile.mkdtemp(prefix="ttywall-shots-"))
    http, https = free_port(), free_port()
    full = config(fk, http, https)
    # the bootstrap file holds only the listeners: everything else is imported as ordinary (editable) UI objects
    (tmp / "cfg.yaml").write_text(yaml.safe_dump({"server": full.pop("server")}))
    (tmp / "full.yaml").write_text(yaml.safe_dump(full))
    pw = secrets.token_urlsafe(18)
    env = {k: v for k, v in os.environ.items() if not k.startswith("TTYWALL_")}
    env.update(TTYWALL_NO_DROP="1", TTYWALL_ADMIN_PASSWORD=pw, PYTHONPATH=str(ROOT / "src"))
    log = open(tmp / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "ttywall", "--config", str(tmp / "cfg.yaml"), "--data-dir",
                             str(tmp / "data")], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        base = f"http://127.0.0.1:{http}/"
        for _ in range(200):
            try:
                urllib.request.urlopen(base + "livez", timeout=1).read()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise SystemExit("server did not start: " + (tmp / "server.log").read_text())
        cli = [sys.executable, "-m", "ttywall", "config", "--data-dir", str(tmp / "data")]
        subprocess.run(cli + ["import", str(tmp / "full.yaml")], check=True, cwd=ROOT, env=env)
        for pid in ("prom", "ups", "alerts"):
            subprocess.run(cli + ["secret", "set", f"plugins/{pid}", "token"], input=b"demo-token", check=True,
                           cwd=ROOT, env=env)
        cli_display = subprocess.run(cli + ["display", "add", "living-room"], check=True, cwd=ROOT, env=env,
                                     capture_output=True, text=True).stdout
        key = re.search(r"ttw_[A-Za-z0-9_-]+", cli_display).group(0)
        viewer = start_viewer(tmp, key, https, env)
        try:
            time.sleep(25)  # let the sources settle and the demo source go stale
            if os.environ.get("HOLD"):
                print(base, pw, tmp, flush=True)
                time.sleep(float(os.environ["HOLD"]))
            else:
                shoot(base, pw, Path(args.out))
        finally:
            viewer.terminate()
    finally:
        proc.terminate()
        proc.wait(10)
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
