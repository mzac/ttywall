#!/usr/bin/env bash
# Dev helper: scripts/dev.sh {test|run|docker-build|up|down|view|logs}
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
cmd=${1:-help}
# the dev stack = compose.yml + deploy/dev/compose.dev.yml (mosquitto, dev bootstrap file) + your compose.override.yml
DC=(docker compose -f compose.yml)
[ -f compose.override.yml ] && DC+=(-f compose.override.yml)
DC+=(-f deploy/dev/compose.dev.yml)

case "$cmd" in
  keys)   # nothing to prepare for displays any more (the server makes its own certificate); viewer keys: ttywall config viewer-key add
    echo "no keys needed: displays pair with the server (Displays page); 'scripts/dev.sh view' makes its own key" ;;
  test)         $PY -m pytest -q ;;
  run)          export TTYWALL_NO_DROP=1  # a dev checkout as root must not drop to uid 10001
                exec $PY -m ttywall --config deploy/dev/ttywall.local.yaml --data-dir "${DATA:-.dev/data}" ;;
  docker-build) docker build -t ttywall:dev . ;;
  up)           "${DC[@]}" up -d --build
                # demo content (deploy/dev/demo.yaml) goes into the settings database once, as editable objects
                for _ in $(seq 1 30); do "${DC[@]}" exec -T ttywall test -e /data/ttywall.db 2>/dev/null && break; sleep 1; done
                "${DC[@]}" exec -T -u ttywall ttywall sh -c 'test -e /data/.demo-imported || { python -m ttywall config import /config/demo.yaml && touch /data/.demo-imported; }' ;;
  down)         "${DC[@]}" down ;;
  logs)         "${DC[@]}" logs -f ttywall ;;
  view)         # the display stream on this terminal (client --view); q or Ctrl-C quits.
    # Local server (scripts/dev.sh run): scripts/dev.sh view. Compose stack: COMPOSE=1 scripts/dev.sh view
    # (URL defaults to the compose display port; set URL=https://127.0.0.1:PORT if you publish another one).
    if [ -n "${COMPOSE:-}" ]; then
      VIEW=.dev/view-compose; URL=${URL:-https://127.0.0.1:18443}
      cfg() { "${DC[@]}" exec -T -u ttywall ttywall python -m ttywall config "$@" 2>/dev/null; }
    else
      DATA=${DATA:-.dev/data}; VIEW=.dev/view; URL=${URL:-https://127.0.0.1:18443}
      cfg() { $PY -m ttywall config --data-dir "$DATA" "$@"; }
    fi
    mkdir -p "$VIEW"
    if [ ! -f "$VIEW/credentials.json" ]; then
      if [ -z "${COMPOSE:-}" ] && [ ! -d "$DATA" ]; then echo "no $DATA: start the local server first (scripts/dev.sh run)"; exit 1; fi
      cfg display delete view >/dev/null 2>&1 || true
      (umask 077; cfg display add view | sed -n 's/.*\(ttw_[A-Za-z0-9_-]*\).*/\1/p' | head -n1 > "$VIEW/key")
      [ -s "$VIEW/key" ] || { rm -f "$VIEW/key"; echo "could not make a display key (is the server's data dir reachable?)"; exit 1; }
      chmod 0600 "$VIEW/key"
      python3 client/ttywall-tty --state-dir "$VIEW" --server "$URL" --store-key "$VIEW/key"
      rm -f "$VIEW/key"
    fi
    exec python3 client/ttywall-tty --view --state-dir "$VIEW" --server "$URL" ;;
  *) echo "usage: $0 {test|run|docker-build|up|down|view|logs}"; exit 1 ;;
esac
