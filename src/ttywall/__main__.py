import sys

from ttywall import app

if __name__ == "__main__":
    argv = sys.argv[1:]
    if not argv or argv[0] not in ("config", "users", "secrets", "backup", "tokens"):
        from ttywall import entrypoint

        entrypoint.run_entrypoint()  # as root: fix the data directory, drop to uid 10001 (docs/architecture.md 3.8)
    raise SystemExit(app.main())
