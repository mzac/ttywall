# Designing pages and dashboards with an AI agent

The page editor in the web interface is enough to build a wall. When you have many sources, though, an AI coding or
chat agent of your choice is often the fastest way to design and fill pages: it can read what your sources actually
report, propose a whole set of pages and a dashboard at once, and rework them when you say "more weather, less
network". ttywall has what an agent needs for this, and a safe way to apply what it writes.

The rule of thumb: **the agent reads, you apply.** The agent gets a read-only token and produces a YAML file. You
look at the dry-run diff in the web interface and press Import. Nothing the agent does can change your wall, and
every import can be reverted.

## 1. Give the agent read access

Create a token with scope `read` (Users > API tokens, or on the server):

```sh
ttywall tokens create design-agent --scope read --expires-days 1
```

A `read` token cannot change anything (every write answers 403) and never sees a secret. With it the agent can call:

| Request | What the agent learns |
|---|---|
| `GET /api/v1/widgets` | every widget your sources offer (`<source>.<widget>`, plus `problems`, `value`, `note`, `template`, `backups` and `qr`), with minimum sizes |
| `GET /api/v1/state` | the live items and facts of every source: what is actually there to show |
| `GET /api/v1/view?page=NAME&cols=240&rows=67` (or `?dashboard=NAME&index=N`) | a stored page rendered as text, the way a display shows it |

Send it as `Authorization: Bearer <token>`. Revoke it when you are done (`ttywall tokens revoke design-agent`); it
also expires on its own.

## 2. Give the agent the current configuration

Export it in **Settings > Import and export** (or `ttywall config export`) and hand the file to the agent: it holds your pages, dashboards and sources, which a `read` token cannot list. Secret values
are never in an export (they appear as `*_file` placeholders), so the file is safe to share with an agent. The
export needs an admin sign-in, which is why you do this step and not the agent.

The agent should also read, from this repository:

- `examples/config.example.yaml`: the shape of `pages:` (a `grid`, then `boxes` with `widget`, `at: [x, y, w, h]`,
  `title`, `options`) and `dashboards:`.
- `docs/plugins.md` and `docs/plugins/<type>.md`: each source's widgets and their options; section 10 of
  `docs/plugins.md` covers the core `value` widget (big numbers from any fact or item).
- `docs/display-device.md`: graphics pages (radar, cameras, clocks) and keyboard keys, including custom keys on a
  dashboard.

## 3. Let it write pages and a dashboard

Ask for a YAML document that holds only `pages:` and `dashboards:` (and `themes:` if you want a new look). A prompt
that works well:

> You are designing pages for a ttywall status wall. Read docs/ai-agents.md, examples/config.example.yaml and
> docs/plugins.md in the ttywall repository. My current configuration is attached (export.yaml). Use the read-only
> API at https://ttywall.example.com with the token I give you: `GET /api/v1/widgets` for the widgets, `GET
> /api/v1/state` for what my sources report. Design a dashboard called `wall` with 5 to 7 pages for a 240x67 display
> (it must still read well at 160x45): an overview with the problems list first, then one page per area. Only use
> widgets from /api/v1/widgets and facts or items that exist in /api/v1/state. Boxes must not overlap and must stay
> inside the grid. Output one YAML document with only `pages:` and `dashboards:`, new names only (do not change my
> existing pages), and a short note per page on what it shows and why.

Good habits to ask for:

- New page names (a prefix such as `wall-`), so nothing you have is overwritten.
- The problems list (or a `problems` box) on the first page: a wall exists to show what is wrong.
- Only widgets and data that exist; `/api/v1/view` lets the agent check how a page it can see renders.
- Sizes that hold at 160x45 as well as 240x67, and nothing smaller than a widget's minimum size.

## 4. Check and apply

In **Settings > Import and export**, choose the agent's file and press **Preview (dry run)**: you get the exact diff
and any validation error (a box outside the grid, an unknown widget, a key that is built in, a page a dashboard does
not have) before anything is saved. Press **Import** when it looks right. Open the new pages with **Open** on
Displays > Pages, or put the dashboard on a display.

Every import is a revision: the **History** page shows it and can revert it.

## What the agent never needs

- An `admin` token. If you do give one to an agent that runs on your machine, make it short-lived, and still have it
  use `POST /api/v1/config/import` with `dry_run` first.
- Secrets, passwords or API keys of your sources: page design never needs them.
- Write access to your sources: ttywall only reads from them, and pages only decide how that is shown.
