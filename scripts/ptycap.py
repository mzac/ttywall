#!/usr/bin/env python3
"""Run a command on a pty, capture timestamped output, report byte rates.

usage: ptycap.py [--cols N --rows N --secs S --term T --keys "1@3,q@9" --out FILE
                  --replay linux|xterm --snap T1,T2] -- cmd...
Prints per-window byte rates and (optionally) the replayed screen at times T.
"""
import argparse, fcntl, os, pty, select, struct, sys, termios, time, signal

ap = argparse.ArgumentParser()
ap.add_argument("--cols", type=int, default=80)
ap.add_argument("--rows", type=int, default=24)
ap.add_argument("--secs", type=float, default=10)
ap.add_argument("--term", default="xterm-256color")
ap.add_argument("--keys", default="")          # "key@sec,..."
ap.add_argument("--out")
ap.add_argument("--replay", default="")
ap.add_argument("--snap", default="")          # seconds list
ap.add_argument("--windows", default="")       # "a-b,c-d" windows for B/s
ap.add_argument("--cell", default="")         # "x,y": print fg/bg at each snapshot
ap.add_argument("cmd", nargs="+")
a = ap.parse_args()

pid, fd = pty.fork()
if pid == 0:
    os.environ["TERM"] = a.term
    os.execvp(a.cmd[0], a.cmd)
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", a.rows, a.cols, 0, 0))
keys = sorted((float(t), k) for k, t in (x.split("@") for x in a.keys.split(",") if x))
snaps = [float(x) for x in a.snap.split(",") if x]
t0 = time.time(); chunks = []; shots = {}
while True:
    now = time.time() - t0
    if now > a.secs: break
    while keys and keys[0][0] <= now:
        os.write(fd, keys.pop(0)[1].encode().replace(b"\\n", b"\n"))
    r, _, _ = select.select([fd], [], [], 0.05)
    if r:
        try: d = os.read(fd, 65536)
        except OSError: break
        if not d: break
        chunks.append((now, d))
    while snaps and snaps[0] <= now:
        shots[snaps.pop(0)] = list(chunks)
try: os.kill(pid, signal.SIGTERM)
except OSError: pass
try: os.waitpid(pid, 0)
except OSError: pass
raw = b"".join(d for _, d in chunks)
if a.out: open(a.out, "wb").write(raw)
print(f"total {len(raw)} bytes in {a.secs}s, {len(chunks)} reads")
wins = [tuple(map(float, w.split("-"))) for w in a.windows.split(",") if w]
for lo, hi in wins:
    n = sum(len(d) for t, d in chunks if lo <= t < hi)
    print(f"window {lo}-{hi}s: {n} B = {n/(hi-lo):.1f} B/s")
if a.replay:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests", "render"))
    from termmodel import TermModel
    for t, ch in sorted(shots.items()):
        m = TermModel(a.cols, a.rows, a.replay == "linux")
        m.feed(b"".join(d for _, d in ch))  # join first: a read can split a UTF-8 sequence
        print(f"--- screen at t={t}s ---")
        if a.cell:
            x, y = map(int, a.cell.split(","))
            print("cell", a.cell, "fg", m.grid.fg[y*a.cols+x] if hasattr(m.grid.fg, "__getitem__") else "?", "bg", m.grid.bg[y*a.cols+x])
        else:
            print("\n".join(m.grid.text_lines()))
