#!/usr/bin/env bash
# Dev helper: scripts/dev.sh {keys|test|run|docker-build|up|down|view|logs}
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
cmd=${1:-help}

case "$cmd" in
  keys)   # throwaway keys under .dev/ + gitignored config copies with the real public keys
    mkdir -p .dev
    for k in view_key desk1_key ssh_host_key; do
      [ -f ".dev/$k" ] || ssh-keygen -q -t ed25519 -N "" -f ".dev/$k"
    done
    chmod 0644 .dev/ssh_host_key   # dev only: container uid 10001 must read it
    for f in ttywall.yaml ttywall.local.yaml; do
      $PY - "deploy/dev/$f" ".dev/$f" <<'PY'
import re, sys
src, dst = sys.argv[1], sys.argv[2]
s = open(src).read()
def key(n): return " ".join(open(f".dev/{n}.pub").read().split()[:2])
s = re.sub(r'(view:\n    public_key: ")[^"]*"', lambda m: f'{m.group(1)}{key("view_key")} view"', s)
s = re.sub(r'(desk-1:\n    public_key: ")[^"]*"', lambda m: f'{m.group(1)}{key("desk1_key")} desk-1"', s)
assert "REPLACEME" not in s, "placeholder key left in " + dst
open(dst, "w").write(s)
PY
    done
    echo "wrote .dev/ttywall.yaml and .dev/ttywall.local.yaml" ;;
  test)         $PY -m pytest -q ;;
  run)          exec $PY -m ttywall --config .dev/ttywall.local.yaml ;;
  docker-build) docker build -t ttywall:dev . ;;
  up)           docker compose up -d ;;
  down)         docker compose down ;;
  logs)         docker compose logs -f ttywall ;;
  view)         # attach as display "view" (pty mode); q quits
    exec ssh -tt -p "${PORT:-2222}" -i .dev/view_key -o IdentitiesOnly=yes \
      -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null view@127.0.0.1 ;;
  *) echo "usage: $0 {keys|test|run|docker-build|up|down|view|logs}"; exit 1 ;;
esac
