# Contributing to ttywall

Thanks for helping. Bug reports, plugin ideas and pull requests are all welcome. Questions go to
[Discussions](https://github.com/mzac/ttywall/discussions); security problems go to [SECURITY.md](SECURITY.md), never to a
public issue.

## Set up

```sh
python3 -m venv .venv && .venv/bin/pip install -e . pytest pytest-asyncio
scripts/dev.sh test        # the whole suite
scripts/dev.sh run         # a local server: web on :18080, displays on :18443, data in .dev/data
scripts/dev.sh view        # watch it as a display would (client/ttywall-tty --view)
scripts/dev.sh up          # or: the container plus mosquitto with demo content
```

Browser tests (`tests/e2e/`) need Playwright in the venv and Chromium at `/usr/bin/chromium`; they are skipped without
it. CI runs them in the job "Browser tests" (Playwright's own Chromium, linked as `/usr/bin/chromium`); to do the same
locally: `pip install playwright && playwright install --with-deps chromium`, link the binary
(`python -c 'from playwright.sync_api import sync_playwright as s; p=s().start(); print(p.chromium.executable_path)'`)
to `/usr/bin/chromium` and run `TTYWALL_E2E_REQUIRE=1 python -m pytest -q tests/e2e` (the variable turns skips into failures); `TTYWALL_E2E_SCREENS=<dir>` keeps the screenshots (CI
uploads them when the job fails). `TTYWALL_E2E_VIDEO=<dir>` (opt-in, needs `playwright install ffmpeg`) records videos of
the page editor's fast drag and resize test (`tests/e2e/test_web_page_editor_mixed.py`) to watch for flicker. Golden frames are regenerated only for an intended visual change: `UPDATE_GOLDEN=1`.

Read [docs/architecture.md](docs/architecture.md) (the design and its decisions), [docs/INTERFACES.md](docs/INTERFACES.md)
(the contracts between modules) and, for the display protocol, [docs/wire.md](docs/wire.md).

## Rules every change keeps

- **No real infrastructure in the repository**: no real domains, host names, IP addresses, tailnet names, SSIDs,
  coordinates or screenshots of a real network. Use `example.com`, `*.example.net`, `192.0.2.0/24`,
  `198.51.100.0/24`, `203.0.113.0/24`, names like `node1` or `ups-rack`. Recorded API answers must be scrubbed
  (`scripts/scrub-fixture.py` does it, for JSON and for text recordings such as XML or logs, and refuses what it does not know; binary files are not accepted). `tests/test_docs_checks.py` scans every tracked
  file for other addresses and domains (`scripts/scan-addresses.py`; a public software host goes into its allow-list) and
  keeps `llms.txt` current (`scripts/plugin-check --write-docs` or `scripts/gen-llms-txt.py` after changing the docs).
- **Sources are read-only.** A plugin reads; it never acknowledges, changes or controls anything in the system it
  watches.
- **Secrets** reach a plugin only through `ctx.secret()` and never appear in logs, rendered text, API answers, state,
  metrics or exports.
- **The display console**: 16 colours, no blinking attributes, no cursor movement but absolute addressing; widgets must
  render from 40x8. Graphics mode is optional and never the default.
- The display client (`client/ttywall-tty`) stays a single stdlib-only Python file.

## Hashed requirements

`requirements.lock` pins every runtime dependency with hashes (CI installs it with `--require-hashes`). After changing
`dependencies` in `pyproject.toml`: `pip install pip-tools && pip-compile --generate-hashes --strip-extras --allow-unsafe -o requirements.lock pyproject.toml`.

## Writing a source plugin

Start from [examples/plugin-template/](examples/plugin-template/) and read [docs/plugins.md](docs/plugins.md) and
[AGENTS.md](AGENTS.md). `scripts/plugin-check <name>` runs the checklist; tests use the fake servers in
`tests/plugins/fakes/`.

## Pull requests

- One topic per pull request, with tests, and docs for anything a user sees (README, `docs/`).
- Changelog: don't edit `CHANGELOG.md`. Add a fragment `changelog.d/<issue>.<type>.md` (type `added`, `changed`,
  `deprecated`, `removed`, `fixed` or `security`; the pull request number when there is no issue), see
  [`changelog.d/README.md`](changelog.d/README.md). Releases collect them with `scripts/changelog.py release X.Y.Z`.
- `scripts/dev.sh test` passes.
- Commit messages: a short subject, a blank line, then what changed and why.
- If you don't want your email address public, commit with your GitHub noreply address.

## Making a release

1. Collect the fragments: `scripts/changelog.py release X.Y.Z`; set `version` and `appVersion` in `charts/ttywall/Chart.yaml`
   and the package version (`pyproject.toml`, `src/ttywall/__init__.py`) to `X.Y.Z`; merge that through a pull request.
   The release jobs refuse a tag that does not match the chart or the package version.
2. Tag the merge commit `vX.Y.Z` and push the tag. `.github/workflows/publish.yml` then publishes the image, pushes the
   Helm chart and, in the job `release-assets`, builds the installer with `scripts/build-installer.py`, checks that the
   pushed image serves byte-identical `/client/install.sh` and `/client/ttywall-tty`, and attaches
   `ttywall-client-install.sh`, `ttywall-tty` and `SHA256SUMS` to the GitHub release (created with generated notes if it
   does not exist; edit the notes afterwards).
3. Update the app entry in `mzac/ha-apps` if the app changed.

By contributing you agree that your work is released under the [MIT License](LICENSE).
