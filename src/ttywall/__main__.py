import sys

from ttywall import app

if __name__ == "__main__":
    argv = sys.argv[1:]
    if argv and argv[0] == "relay":
        from ttywall.relay import main as relay_main

        raise SystemExit(relay_main(argv[1:]))  # no data directory, no entrypoint: it drops root itself
    if argv and argv[0] == "talos-sidecar":
        from ttywall.talos_sidecar import main as sidecar_main

        raise SystemExit(sidecar_main(argv[1:]))  # no data directory, runs non-root; holds the Talos credential
    if not argv or argv[0] not in ("config", "users", "secrets", "backup", "tokens"):
        from ttywall import entrypoint

        entrypoint.run_entrypoint()  # as root: fix the data directory, drop to uid 10001 (docs/architecture.md 3.8)
    raise SystemExit(app.main())
