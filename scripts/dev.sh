#!/usr/bin/env bash
# Dev helper: scripts/dev.sh {test|run|docker-build|up|down|view|logs}
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
cmd=${1:-help}

case "$cmd" in
  keys)   # nothing to prepare for displays any more (the server makes its own certificate); viewer keys: ttywall config viewer-key add
    echo "no keys needed: displays pair with the server (Displays page); 'scripts/dev.sh view' makes its own key" ;;
  test)         $PY -m pytest -q ;;
  run)          exec $PY -m ttywall --config deploy/dev/ttywall.local.yaml --data-dir "${DATA:-.dev/data}" ;;
  docker-build) docker build -t ttywall:dev . ;;
  up)           docker compose up -d ;;
  down)         docker compose down ;;
  logs)         docker compose logs -f ttywall ;;
  view)         # the display stream on this terminal (client --view); q or Ctrl-C quits. Local server: scripts/dev.sh run
    DATA=${DATA:-.dev/data}; VIEW=.dev/view; mkdir -p "$VIEW"
    URL=${URL:-https://127.0.0.1:18443}
    if [ ! -f "$VIEW/credentials.json" ]; then
      [ -d "$DATA" ] || { echo "no $DATA: start the local server first (scripts/dev.sh run)"; exit 1; }
      $PY -m ttywall config --data-dir "$DATA" display delete view >/dev/null 2>&1 || true
      $PY -m ttywall config --data-dir "$DATA" display add view | sed -n 's/.*\(ttw_[A-Za-z0-9_-]*\).*/\1/p' | head -n1 > "$VIEW/key"
      chmod 0600 "$VIEW/key"
      python3 client/ttywall-tty --state-dir "$VIEW" --server "$URL" --store-key "$VIEW/key"
      rm -f "$VIEW/key"
    fi
    exec python3 client/ttywall-tty --view --state-dir "$VIEW" --server "$URL" ;;
  *) echo "usage: $0 {test|run|docker-build|up|down|view|logs}"; exit 1 ;;
esac
