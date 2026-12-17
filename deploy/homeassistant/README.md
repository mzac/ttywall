# Home Assistant app entry

`ttywall/` is the entry for the app repository (`mzac/ha-apps`), following the conventions of its `otadeck/` entry:
`config.yaml`, `DOCS.md`, `README.md`, `CHANGELOG.md`, `translations/en.yaml`, `icon.png` (128x128), `logo.png`.
It builds nothing; it names the image `ghcr.io/mzac/ttywall` (`version` = image tag). Nothing is pushed from here.

The branch `ttywall` of `mzac/ha-apps` carries these steps already (entry, README, lint and upstream-release
matrices); merge it only after the first `ghcr.io/mzac/ttywall:<version>` image is published. Until a ttywall
GitHub release exists, that repository's daily upstream-release job fails for `ttywall`.

To publish (a manual step in the app repository):

1. Copy `deploy/homeassistant/ttywall/` to `ttywall/` in `mzac/ha-apps`.
2. `.github/workflows/lint.yml`: add `ttywall` to `matrix.addon`.
3. `.github/workflows/upstream-release.yml`: add `- addon: ttywall` / `upstream: mzac/ttywall` to `matrix.include`.
4. Check that `repository.yaml` is unchanged (name, url, maintainer).

`icon.png` and `logo.png` are made from `docs/images/logo.svg` with headless Chromium (transparent background):

```sh
chromium --headless --default-background-color=00000000 --window-size=128,128 --screenshot=icon.png icon.html
```

The checks that `config.yaml`'s version equals the newest CHANGELOG entry and `pyproject.toml` run in this repository's CI.
See `docs/home-assistant.md`.
