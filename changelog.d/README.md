# Changelog fragments

Every pull request with a change a user would notice adds **one small file here** instead of editing `CHANGELOG.md`, so
parallel pull requests never conflict on the changelog.

- Name: `<number>.<type>.md`
  - `<number>` is the issue the pull request closes, or the pull request's own number when there is no issue.
  - `<type>` is one of `added`, `changed`, `deprecated`, `removed`, `fixed`, `security`.
  - A second file of the same type for the same number: `<number>.<type>.2.md`.
- Content: one or more Markdown list items (`- ...`), or plain text, which becomes one item. Write for the user, as in
  `CHANGELOG.md`.

```
changelog.d/171.added.md
- Radar detailed map: the build logs its progress and resumes after a restart.
```

`scripts/changelog.py check` validates the files (CI runs it), `scripts/changelog.py preview` shows the next release's
section, and at release time `scripts/changelog.py release X.Y.Z` writes them into `CHANGELOG.md` and deletes them.
