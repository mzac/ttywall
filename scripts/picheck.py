#!/usr/bin/env python3
"""Run client/ttywall-tty against the compose server on a pty and exercise stop/pause recovery.

Pair the client once first (state under .dev/run/client): approve its code on the Displays page. Writes everything under
.dev/run/. Prints a timeline of events. Usage: scripts/picheck.py [stop] [pause]
"""
import fcntl, os, pty, re, select, struct, subprocess, sys, termios, time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
os.chdir(ROOT)
os.makedirs(".dev/run/client", exist_ok=True)
master, slave = pty.openpty()
fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
tty = os.ttyname(slave)
log = open(".dev/run/client.log", "wb")
proc = subprocess.Popen(
    [sys.executable, "client/ttywall-tty", "--server", os.environ.get("URL", "https://127.0.0.1:18443"),
     "--state-dir", ".dev/run/client", "--name", "desk-1", "--tty", tty, "--blank-method", "black",
     "--term", "xterm-256color"],
    stdout=log, stderr=log, stdin=subprocess.DEVNULL)
buf = bytearray(); t0 = time.time()
def pump(secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        r, _, _ = select.select([master], [], [], 0.05)
        if r:
            try: buf.extend(os.read(master, 65536))
            except OSError: return
def ev(msg): print(f"[{time.time()-t0:6.1f}s] {msg}", flush=True)
def wait_for(pat, timeout, since=0):
    s = time.time()
    while time.time() - s < timeout:
        pump(0.1)
        if re.search(pat, bytes(buf[since:])): return time.time() - s
    return None
def dc(*a): return subprocess.run(["docker", "compose", *a], capture_output=True, text=True)

steps = sys.argv[1:] or ["stop", "pause"]
r = wait_for(rb"TTYWALL", 60); ev(f"first frame (TTYWALL header) after {r}s" if r else "NO FRAMES (not paired yet? see the code on the pty / Displays page)")
ev(f"bytes so far {len(buf)}")
for step in steps:
    mark = len(buf)
    if step == "stop":
        dc("stop", "ttywall"); ev("docker compose stop ttywall")
        r = wait_for(rb"D I S C O N N E C T E D", 15, mark); ev(f"DISCONNECTED drawn after {r}s" if r else "DISCONNECTED NOT drawn in 15s")
        mark = len(buf); dc("start", "ttywall"); ev("docker compose start ttywall")
        r = wait_for(rb"TTYWALL ", 30, mark); ev(f"recovered (TTYWALL frame) after {r}s" if r else "NOT recovered in 30s")
    elif step == "pause":
        dc("pause", "ttywall"); ev("docker compose pause ttywall")
        r = wait_for(rb"D I S C O N N E C T E D", 20, mark); ev(f"DISCONNECTED drawn after {r}s" if r else "DISCONNECTED NOT drawn in 20s")
        mark = len(buf); dc("unpause", "ttywall"); ev("docker compose unpause ttywall")
        r = wait_for(rb"TTYWALL ", 30, mark); ev(f"recovered after {r}s" if r else "NOT recovered in 30s")
proc.terminate()
