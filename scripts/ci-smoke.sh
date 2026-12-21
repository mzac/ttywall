#!/bin/sh
# Smoke check of a running ttywall, used by the quick-start jobs in .github/workflows/ci.yml:
#   scripts/ci-smoke.sh http://127.0.0.1:8080 'the admin password'
# Waits for /livez and /readyz, then signs in as admin through the API and calls an authenticated route.
set -eu
base=${1:?base url}
pw=${2:?admin password}
for p in /livez /readyz; do
  ok=
  for i in $(seq 1 60); do
    if curl -fs "$base$p" >/dev/null; then ok=1; break; fi
    sleep 2
  done
  [ -n "$ok" ] || { echo "ci-smoke: $p never answered 200 at $base" >&2; exit 1; }
  echo "ci-smoke: $p ok"
done
jar=$(mktemp)
trap 'rm -f "$jar"' EXIT
body=$(python3 -c 'import json,sys; print(json.dumps({"username": "admin", "password": sys.argv[1]}))' "$pw")
out=$(curl -fsS -c "$jar" -H 'Content-Type: application/json' -d "$body" "$base/api/v1/auth/login")
echo "ci-smoke: login answered: $(echo "$out" | head -c 120)"
curl -fsS -b "$jar" "$base/api/v1/auth/me" >/dev/null
echo "ci-smoke: signed in, authenticated call ok"
