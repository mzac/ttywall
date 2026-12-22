# Web interface: review of the navigation and a reorganisation proposal

Status: approved (2026-12-22; umbrella issue #753, built in #754 to #760). Owner decisions: the recommendation of
section 7 as written: nine entries in two groups, the entry is called "Pages", a Control dialog per display (#759).
The text below is the review as it was written, against `main` at `bb19ac04`, on a throwaway server with synthetic
data, at 1280x800 and 390x844, as administrator and as viewer. The mockup pictures are in `mockups/` (static
pictures of layout and wording, synthetic data). The screenshots of the old interface that the text calls
`current/...` and the files that drew the mockups are not kept in the repository.

## 1. Summary

The interface has 13 top-level entries for an administrator, five more controls beside them, and three
different ideas of what a "page with sections" is. The proposal:

- **Top bar: 9 entries in two groups** instead of 13 in two rows. Use it: Overview, Problems, Messages,
  Timers. Set it up: Displays, Pages, Sources, Alerts, Settings. Account items, theme, documentation and
  sign out go into one account menu. On a phone the header shrinks from 236 px to 50 px.
- **Settings: 13 sections in five groups.** General is split (it holds 38 fields today, most of them about
  sign-in). History and About move in. The display certificate gets one home.
- **One side-menu pattern** for every page with sections, including the Timers redesign of issue #204.
- **No URL changes in the first steps.** Every address and `#anchor` that exists today keeps working.

Before and after of the top bar: `mockups/topbar-before-after-desktop-1280.png`,
`mockups/topbar-before-after-phone-390.png`.

## 2. What is wrong today (worst first)

1. **The top bar is a flat list of 13 unrelated things.** Daily controls (Problems, Messages, Timers), setup
   (Sources, Displays, Walls, Themes, Schedules, Alerts) and server care (Settings, History, About) sit in
   one row with nothing to tell them apart. It wraps to two rows at 1280 px, and on a phone the header takes
   236 of 844 px on every page (`current/m-status.png`).
2. **Settings > General is a 2,800 px form of 38 fields with one Save button at the bottom**
   (`current/d-settings-general.png`). It mixes the instance name and time zone with header-clock defaults
   for displays, a switch for a source ("self"), display transport security, session lifetimes, the
   reverse-proxy sign-in, the whole OpenID Connect set-up and the `/metrics` token. Two thirds of it is
   sign-in, which has nothing to do with the "Users" section three entries below.
3. **Things that belong together are spread over unrelated pages.**
   - Display security: "plain HTTP for displays" is in Settings > General, the certificate, pin and
     "change the certificate" are on About, pairing is on Displays > Add display.
   - What a display shows: Displays (4 sections), Walls, Themes and Schedules are four top-level entries;
     Dashboards and Pages are sections of Displays although they are not displays.
   - Server care: Settings, History and About are three top-level entries; Backup is in Settings, the
     configuration revisions (the other way to undo) are on History.
4. **"Control a display now" is hidden and incomplete.** It is the sixth section ("Right now") of a
   *settings* dialog, next to Save and Cancel buttons that do not apply to it
   (`current/d-dlg-display-now.png`). It offers dashboard, theme and mode only. Screen on/off, page, next
   page, rotation, camera and screensaver exist as API commands (`api_displays.COMMANDS`) and for walls
   (Walls has "Screen on"), but there is no button for a single display. The landing page lists displays
   with no link to them at all.
5. **Three different patterns for a page with sections, and Save behaves differently in each.**
   - Settings, Alerts, Displays: side menu (`sidenav-layout`), sections in the URL hash.
   - Timers, Schedules, History, Themes, Walls, Sources, Messages: sections stacked on one page under `h2`s.
   - About: a generated document, 5,100 px tall, with an action (change the certificate) in the middle and
     the log below a table of 100 plugins (`current/d-about.png`).
   - Save: Settings has one Save per section, labelled four ways ("Save general settings", "Save MQTT",
     "Save schedule", none). Alerts has one Save for two sections (Flashing and Acknowledge and mute share a
     form) and none for the other two (dialogs). The display dialog has Save on the left, not primary; the
     other dialogs have Cancel then a primary Save on the right.
   - Add: above the table (Sources, Themes, Schedules, Users), below the table (Walls, Webhooks), or as a
     side-menu entry (Add display).

Further findings:

6. **The same thing is set in two places.** Built-in source "self": a checkbox in Settings > General *and* a
   row on Sources whose button reads "Turn off in Settings". Header clock: Settings > General, the dashboard
   dialog and the display dialog (an inheritance chain that is only explained in one of the three).
   Per-display alert behaviour: Alerts > Overrides > Displays (never flash, whole-screen signal) and
   Displays > Settings > Alerts and messages (bell, messages). Flashing on/off: a live button on
   Alerts > Flashing, while mute, its sibling, is on Problems.
7. **Orphans.** The documentation page (`/help`) is in no menu: it is reachable only through the "?" panel
   and then "All documents", and the "?" button is missing on the documentation page itself. `/view` (the
   read-only browser view) is open to viewers, but no page a viewer can open links to it. "Password" is a
   bare link between the user name and "Sign out".
8. **Misleading or uneven names.** "Status" is an overview, not a status page of ttywall itself. "History"
   is revisions plus the audit log. "About" is also where the certificate is changed and the log is read.
   Schedules has a section called "Rules", and so has Alerts, and so have Webhooks: three different things.
   The display dialog is titled "Settings - living-room" inside a page that is not Settings.
   Timers asks for a "timer source" before anything works (`current/d-timers.png`; issue #204).
9. **The "New page" row grows by one button per page kind**: New page, New camera page, New clock page,
   New departure board, New from template (`current/d-displays-pages.png`). Issues #743 to #746 add four
   more kinds.
10. **Warnings are only on the landing page.** A stale backup, an expiring certificate or a secret that needs
    re-entry is invisible from every other page. The MQTT connection state is only in Settings > MQTT,
    although the design (docs/architecture.md section 13) puts it on Status.
11. **The side menu on a phone is a sideways-scrolling row.** With eight Settings entries only two or three
    are visible and nothing says there are more (`current/m-settings-users.png`).
12. **Empty states are a table with one grey row** ("nothing here", "no schedules yet", "no timer source yet:
    create one under Definitions") instead of saying what the thing is for and offering the first step.

Two defects found on the way (not navigation; they need their own issues):

- **Displays answers 500** when a connected client reports network checks without a `link` value:
  `templates/displays.html` line 26 tests `{% if n.link %}` under `StrictUndefined`. Reproduced with
  `client/ttywall-tty --view` on a pty as started by `scripts/screenshots.py`; the log shows
  `jinja2.exceptions.UndefinedError: 'dict object' has no attribute 'link'`. So `scripts/screenshots.py`
  cannot produce `displays.png` on `main` at the moment.
- **"Used by" links start with a slash** (`settings/refs.py`: `/displays?page=...#pages`, `/alerts#rules`),
  while every other link is relative so that it works behind Home Assistant ingress or a sub-path. Read in
  the code only; not tried behind a prefix.

## 3. Inventory

Who uses it: D = daily control, O = occasional setup, A = one-time or rare administration.
Roles: V = viewer and up, A = administrator.

### 3.1 Top bar

| Item | Where now | For | Who | Problem |
|---|---|---|---|---|
| Brand / logo | left, links to `./` | home | all | fine |
| Status | 1st entry, `./` | counts, sources, displays, warnings, first-run checklist | D, V | name; no links to act on a display; the only place for warnings |
| Problems | `problems` | list, acknowledge, mute | D, V | no count in the bar: you must open it to know |
| Messages | `messages` | post and delete banners | D, V | fine as a page; sits between Problems and Sources |
| Sources | `sources` | add, edit, test sources | O, A | fine |
| Displays | `displays` (4 sections) | displays, pairing, dashboards, pages | O, A | holds two things that are not displays |
| Walls | `walls` | video walls | A (most never) | top-level for a rarely used feature; empty for most |
| Themes | `themes` | colour themes | O, A | separate from pages and dashboards, which use them |
| Timers | `timers` | timers, countdowns | D, V | page needs the redesign of #204 |
| Schedules | `schedules` | time schedules per display | O, A | separate from Displays, which it acts on |
| Alerts | `alerts` (4 sections) | flashing, ack, mute, overrides, rules | O, A | fine as an entry |
| Settings | `settings` (8 sections) | server settings | A | see 3.3 |
| History | `history` | revisions, audit log | A | top-level for rare use |
| About | `about` | version, certificate, plugins, log | A | top-level for rare use; holds an action |
| "admin (admin)" | right | who is signed in | all | plain text, role in brackets |
| Password | right, `password` | change own password | A (rare) | permanent place in the bar for a rare action |
| Sign out | right | sign out | rare | same |
| "?" | right | help panel for this page | O | missing on Documentation, Change password, View |
| Theme: auto | right | light/dark of the web interface | once | permanent place in the bar; easily confused with display Themes |
| (Documentation) | not in the bar, `help` | bundled docs, search | O | orphan |

### 3.2 Pages and their sections

| Page / section | Where now | For | Who | Problem |
|---|---|---|---|---|
| Status: warnings | `./` | default password, read-only, secrets, backup, plaintext, certificate, restore, refused plugin | A | only here |
| Status: Getting started | `./` | add a source, make a page, pair a display | once | fine; links use `displays#pages` |
| Status: Problems | `./` | four counts | D | not a link to Problems |
| Status: Sources | `./` | state, age, items; click = what the source publishes | D | fine; no link to edit for an administrator |
| Status: Displays | `./` | connected, size, page, screen | D | no link, no control |
| Problems | `problems` | list, Acknowledge, Acknowledge all, Mute/Unmute | D | flashing on/off is elsewhere (Alerts) |
| Messages: Post a message | `messages` | form | D | fine |
| Messages: On the wall now | `messages` | list, Delete, Delete all | D | fine |
| Sources: Add a source | `sources` | one button under its own heading | O | a heading for one button |
| Sources: Configured sources | `sources` | filter, category chips, state chips, table; Edit/Test/Disable/Delete | O | "self" row sends you to Settings |
| Sources: picker and form | dialogs | pick a type; generated form | O | fine |
| Displays > Displays | `displays#displays` | list; Settings, Open, More (Identify, Reset radar view, Rename, Reconnect, Rotate key, Disable, Revoke key, Delete) | O | "Settings" opens a 6-section dialog; live control hidden in it |
| Displays > Add display | `displays#add` | pairing window, installer commands, create a key | A | fine; an action as a menu entry; the certificate it shows is managed on About |
| Displays > Dashboards | `displays#dashboards` | list; dialog: pages in order, rotation, theme, header clock, custom keys | O | not a display |
| Displays > Pages | `displays#pages` | list; five "New ..." buttons; page editor | O | not a display; button row grows |
| Display dialog > Content | dialog | dashboard, theme, schedules on/off, timeline; own pages, rotation | O | fine |
| Display dialog > Screen | dialog | console font; header clock; graphics mode/fps/bandwidth; screensaver; burn-in | O | long (5 groups); header clock repeats Settings > General |
| Display dialog > Alerts and messages | dialog | messages mode, bell, quiet hours | O | named Alerts, holds no alert setting; flash override is on Alerts |
| Display dialog > Keyboard | dialog | mode, hint bar, timers, dashboards, lock, custom keys | A | fine |
| Display dialog > Health | dialog | read-only values | - | not a setting; already shown in the list |
| Display dialog > Right now | dialog | dashboard, theme, mode now | D | wrong place, incomplete (finding 4) |
| Walls | `walls` | list, New wall, dialog, preview, commands | A | New below the table |
| Themes | `themes` | list (7 built-in), New, Copy, Preview, editor | O | heading "Themes" under title "Themes" |
| Timers: Now | `timers` | running timers | D | #204 |
| Timers: Quick timer | `timers` | label, minutes, Start | D | fails without a timer source |
| Timers: Definitions | `timers` | source picker, New timer, New timer source | O | "source" jargon |
| Schedules: Rules | `schedules` | list, New schedule, dialog | O | "Rules" |
| Schedules: Why is each display in this state? | `schedules` | per display: timeline, property table | O | useful, far from the display |
| Alerts > Flashing | `alerts#flashing` | live on/off; per severity; whole-screen signal; rate; after restart | O | live switch among settings; Save shared with next section |
| Alerts > Acknowledge and mute | `alerts#ack-mute` | ack lifetime; mute default, longest, crit ends mute | O | shares the form and Save of Flashing |
| Alerts > Overrides | `alerts#overrides` | per source, per display | O | display part overlaps the display dialog |
| Alerts > Rules | `alerts#rules` | ignore, cap, raise, rename, `for:` | O | fine |
| History: Configuration revisions | `history` | list, Preview, Restore | A | the undo for settings, far from Backup |
| History: Audit log | `history` | last 100 actions | A | a security record next to configuration data |
| About: ttywall | `about` | version, Python, uptime, revision, read-only, secret key | A | fine |
| About: Listeners | `about` | addresses | A | fine |
| About: Display TLS certificate | `about` | fingerprint, pin, expiry | A | needed when pairing; far from it |
| About: Change the certificate | `about` | stage and activate a certificate | A | an action on an "About" page |
| About: Plugins | `about` | 100 rows "loaded, built-in" | A | pushes the log 3,500 px down |
| About: Data directory | `about` | sizes | A | fine |
| About: Log | `about` | last 200 lines | A | at the very bottom |
| About: missing sources | `about` (only when any) | boxes pointing at deleted sources | O | a to-do list on About; nobody looks there |
| Documentation | `help` | index, search, one document | O | orphan |
| Change password | `password` | form | rare | fine |
| View | `view?...` | read-only live view | D, V | no way in for a viewer |
| Sign in | `login` | form, single sign-on button | all | fine |

### 3.3 Settings

| Section / group | Where now | For | Who | Problem |
|---|---|---|---|---|
| General: instance name | `settings#general` | name | once | fine |
| General: time zone (search + list), time format | same | time | once | two fields for one choice |
| General: header clock position, date, seconds, spinner | same | default look of the display header | O | a display default among server settings |
| General: built-in source "self" | same | switch a source on/off | once | duplicate of Sources |
| General: plain HTTP for displays | same | display transport security | rare | far from the certificate |
| General: sign-in ends after N days (idle, at most) | same | sessions | once | far from Users |
| General: sign-in from a reverse proxy (6 fields) | same | trusted header sign-in | once | far from Users |
| General: OpenID Connect (12 fields, 1 secret) | same | single sign-on | once | far from Users |
| General: token for /metrics | same | protect `/metrics` | once | a token, far from API tokens |
| Backup and restore: list, Backup now | `settings#backup` | backups | A | fine |
| Backup: Download (password, passphrase) | same | off-site copy | A | fine |
| Backup: Schedule | same | daily backup, retention | once | own Save |
| Backup: Restore | same | restore from a file | rare | fine |
| Import and export | `settings#import-export` | YAML export; import with dry run | A | fine; overlaps Backup in purpose, differs in content: say so |
| MQTT | `settings#mqtt` | broker, discovery prefix, instance, state, Test | once | fine |
| Users: users | `settings#users` | add, role, disable, password | A | fine |
| Users: active sessions | same | revoke | rare | fine |
| Webhooks | `settings#webhooks` | inbound hooks, rules, test | O | Add below the table |
| API tokens | `settings#tokens` | create, revoke | A | fine |
| SSH viewer keys | `settings#viewer-keys` | keys for the pty viewer | rare | fine |
| (order) | side menu | - | - | General, Backup, Import, MQTT, Users, Webhooks, API tokens, SSH: neither alphabetical nor grouped |

## 4. Proposal

### 4.1 Top bar

```
[logo] ttywall   Overview  Problems (6)  Messages  Timers  |  Displays  Pages  Sources  Alerts  Settings      (! 2)  (?)  [admin v]
                 \------------- use it -------------/        \--------------- set it up ---------------/
```

| Entry | Role | What is under it |
|---|---|---|
| **Overview** (was Status) | V | warnings; counts as links; displays with Open and a Control button; sources |
| **Problems** + count | V | as today. The count is coloured by the worst open severity and updates from the event stream the page already uses |
| **Messages** | V | as today |
| **Timers** | V | side menu of #204 |
| **Displays** | A | Displays, Add display, Walls, Schedules |
| **Pages** | A | Pages, Dashboards, Themes |
| **Sources** | A | as today |
| **Alerts** | A | Flashing, Acknowledge and mute, Overrides, Rules |
| **Settings** | A | see 4.3; includes History and About |
| warning chip "! n" | A | number of server warnings; links to Overview. Hidden at 0 |
| "?" | all | help panel, on every page |
| account menu | all | name and role; Change password; Theme auto/dark/light; Documentation; About this server (A); Sign out |

Behaviour:

- **1280 px**: one row, 49 px (`mockups/overview-1280.png`).
- **390 px**: logo, "Problems (6)" and a Menu button in one 50 px row. Menu opens the same nav as a list with
  the two group labels and the account items below (`mockups/topbar-before-after-phone-390.png`,
  `mockups/overview-menu-open-390.png`). One button with `aria-expanded`, a class on `<header>`, about ten
  lines in `app.js`; it closes on Escape and on navigation.
- **Viewer**: only the first group, no separator, no warning chip (`mockups/overview-viewer-1280.png`). The
  nav is still filtered on the server by level, as `NAV` is today.
- **Home Assistant ingress** and **proxy sign-in**: the account menu shows "signed in by Home Assistant" (or
  "by the proxy") and has no Change password and no Sign out, as today's `base.html` already decides
  (`mockups/topbar-before-after-desktop-1280.png`, last strip). All links stay relative.
- **Forced password change**: no nav at all until it is done (today `base.html` shows the full bar on that page; what its entries then do was not tried).
- **Growth rule**: a new feature becomes a *section* of one of the nine entries. A new top-level entry needs
  to be something a viewer uses daily. Examples: screensaver and games stay in the display; a new page kind
  is a tile in "New page"; notifications out (if ever built) go to Alerts; a new sign-in method goes to
  Settings > Sign-in. There is room for one or two more entries at 1280 px before the bar wraps, and that
  room should stay unused.

The account menu is a `<details>` element: it works without script; a few lines close it on Escape and on a
click outside.

### 4.2 Two alternatives for the top level

**A. Nine entries in two groups (recommended).** As above.

**B. Five entries: Overview, Live, Displays, Sources, Settings.** "Live" holds Problems, Messages and Timers;
"Displays" holds seven sections (Displays, Add display, Walls, Schedules, Pages, Dashboards, Themes);
Alerts becomes a group of Settings.

Why A: Problems is the one page opened every day and by viewers, and under B it is a section behind an
invented word ("Live"); the Timers side menu of #204 would become a menu inside a menu; a seven-entry
Displays menu repeats today's problem one level down; and Alerts in Settings would put a fifth group of
four sections into the longest menu. A costs four more words in the bar and still fits one row. B is only
better if the bar must fit a 1024 px window with long user names, which the account menu already solves.

### 4.3 Full tree: old place to new place

Addresses in brackets are what the browser shows. Unless marked NEW they are today's addresses.

```
Overview                                   [./]
  warnings                                 <- Status: warnings (each with a link to its fix)
  getting started                          <- Status: Getting started
  problems / sources / displays / MQTT     <- Status: Problems counts (now links); MQTT state (NEW here, copy of Settings > MQTT state)
  Displays table: Open, Control            <- Status: Displays (Open = /view?display=, also for viewers; Control = NEW, see Displays)
  Sources table                            <- Status: Sources (name opens "what it publishes"; administrators also get Edit)
  boxes pointing at missing sources        <- About: "... point at missing sources" (as a warning with the same links)

Problems                                   [problems]
  list, Acknowledge, Acknowledge all       <- Problems
  Mute / Unmute                            <- Problems
  Flashing on/off (live switch)            <- Alerts > Flashing: "Flashing is on. Turn off" (stays there too, as a link to here)

Messages                                   [messages]            unchanged

Timers                                     [timers#...]          issue #204
  Running now                              <- Timers: Now
  Quick timer                              <- Timers: Quick timer
  Countdowns                               <- Timers: Definitions (kind countdown)
  Timers and stopwatches                   <- Timers: Definitions (kinds timer, stopwatch)
  Show on a display                        NEW (#204): how to add a timer box, links into the page editor
  Home Assistant timers                    <- Timers: Definitions (`from:` rows)
  (timer source)                           <- "New timer source": made automatically on first use; an Advanced link edits it under Sources

Displays                                   [displays#...]
  Displays                    [#displays]  <- Displays > Displays
    row: Open | Control | Settings | More
    Control (dialog, applies at once)      <- Display dialog > Right now (dashboard, theme, mode)
                                              + NEW buttons for commands the API already has: screen on/off, page,
                                              next/previous page, rotation, camera, screensaver, identify
    Settings (dialog, saved)               title "living-room: settings"
      Content                              <- Display dialog > Content
      Screen                               <- Display dialog > Screen: font, graphics, burn-in
      Header                               <- Display dialog > Screen: header clock (says where the default comes from)
      Screensaver                          <- Display dialog > Screen: screensaver
      Messages and bell                    <- Display dialog > Alerts and messages (renamed); links to Alerts > Overrides
      Keyboard                             <- Display dialog > Keyboard
    Health                                 <- Display dialog > Health: shown in the row (already) and in Control; not a settings section
    More: Identify, Reset radar view, Rename, Reconnect, Rotate key, Disable, Revoke key, Delete   unchanged
  Add display                 [#add]       <- Displays > Add display; shows the pin and links to Settings > Display connection
  Walls                       [walls]      <- top bar: Walls
  Schedules                   [schedules]  <- top bar: Schedules
    Schedules                              <- Schedules: Rules (renamed)
    Why is each display in this state?     <- Schedules: same; also linked from each display's Control dialog

Pages                                      [displays#pages now; pages#... after step 9]
  Pages                       [#pages]     <- Displays > Pages; one "New page" button that opens a kind chooser
                                              (<- New page, New camera page, New clock page, New departure board, New from template,
                                               and the kinds of #743 to #746)
  Dashboards                  [#dashboards]<- Displays > Dashboards
  Themes                      [themes]     <- top bar: Themes

Sources                                    [sources]
  list, filter, chips                      <- Sources: Configured sources
  "Add a source" button in the heading row <- Sources: Add a source
  "self" row: Enable / Disable             <- Settings > General: built-in source "self" (the row's "Turn off in Settings" goes away)

Alerts                                     [alerts#...]
  Flashing                    [#flashing]  <- same; own Save
  Acknowledge and mute        [#ack-mute]  <- same; own Save
  Overrides                   [#overrides] <- same; the Displays table links to each display's "Messages and bell"
  Rules                       [#rules]     <- same

Settings                                   [settings#...]
  Server
    General                   [#general]            <- General: instance name, time zone (one searchable field), time format
    Display defaults          [#display-defaults] NEW <- General: header clock position, date, seconds, spinner
    Display connection        [#display-connection] NEW <- General: plain HTTP for displays
                                                       <- About: Display TLS certificate, Change the certificate
  Access
    Users                     [#users]              <- Users: users, active sessions
    Sign-in                   [#sign-in] NEW        <- General: sign-in ends after (2 fields), reverse proxy, OpenID Connect
    API tokens                [#tokens]             <- API tokens; <- General: token for /metrics (second block "Metrics")
    SSH viewer keys           [#viewer-keys]        <- SSH viewer keys
  Integrations
    MQTT                      [#mqtt]               <- MQTT
    Webhooks                  [#webhooks]           <- Webhooks
  Data
    Backup and restore        [#backup]             <- Backup and restore (list, download, schedule, restore)
    Import and export         [#import-export]      <- Import and export
    History                   [history]             <- top bar: History (revisions, audit log)
  About
    About and log             [about]               <- top bar: About: version, listeners, data directory, log (open),
                                                       plugins (collapsed, with a count; refused ones shown open)

Account menu
  Change password             [password]   <- top bar: Password
  Theme: auto / dark / light               <- top bar: Theme: auto
  Documentation               [help]       <- orphan `help`
  About this server           [about]      <- top bar: About (same page as Settings > About)
  Sign out                                 <- top bar: Sign out

Unchanged, outside the bar: Sign in [login], View [view?...], footer (version, now a link to About for administrators).
```

Every row of the inventory appears above. Nothing is removed; three things are added (Control dialog
buttons, MQTT state on Overview, the warning chip), all on existing data and existing API routes.

### 4.4 One pattern for every page

Built on what exists (`sidenav-layout`, `subtabs`, `data-tabpanel`, the modal of `modal.js`, `table.cards`).
The proposed CSS is about 70 lines (`mockups/nav.css`).

**Page**
- `h1` is the top-bar entry, nothing else.
- A page with more than one kind of content has a side menu. A page with one list has none (Sources,
  Messages, Problems).

**Side menu**
- One partial, `_sidenav.html`, given a list of `(group, label, href, count)`. An entry is a link: `#name`
  shows a section of this page, anything else is another page of the same group (so Walls, Schedules,
  Themes, History and About keep their own addresses and templates and still appear in the menu).
- Optional group labels (Settings only). Counts as today.
- From 900 px: left column, sticky, as today. Below 900 px: up to four entries stay a row of tabs; more
  become one `<select>` with the groups as `<optgroup>` (`mockups/settings-general-390.png`), which #204
  also asks for.
- The first entry is the default; `data-default` stays for Displays (Add display when there is no display).

**Section**
- A heading row: `h2` on the left, the one primary action on the right ("Add a source", "New page",
  "Add display"). Then one or two sentences in plain words. Then the content.
- Lists: filter and chips above the table, row actions on the right, at most three buttons and a "More"
  menu, destructive actions only inside More.
- Forms: Save, the number of unsaved changes and Discard in a bar that stays at the bottom of the window
  (`mockups/settings-general-1280.png`). The button says "Save". One form, one section, one Save. Leaving a
  section with unsaved changes asks first (the display dialog already marks changed sections with a dot).
- A switch that acts at once is not put inside a saved form; it is a button with its state beside it
  ("Flashing is on. Turn off").

**Add and edit**
- Always the modal: title "New wall" or "Wall living-room", Cancel then a primary Save at the bottom right.
  The display settings dialog and the page editor follow the same order.
- A choice of kind comes before the form as a grid of tiles (the source picker already works this way;
  "New page" gets the same, `mockups/pages-new-1280.png`).

**Empty state**
- Not an empty table. A box with one sentence on what the thing is for and the button for the first step:
  "No walls. A wall shows one page across several displays. [New wall]". Read-only mode shows the sentence
  and says why the button is missing.

**Words**
- "Schedules", "Alert rules" and "Webhook rules" instead of three sections called "Rules".
- "Control" = now, not saved. "Settings" = saved. Never both in one dialog.

### 4.5 Steps for common tasks

Clicks from the landing page until the form or button is in front of you. "Scroll" counts as a step when
the target is more than a screen away.

| Task | Before | After |
|---|---|---|
| Acknowledge a problem | 2 (on a phone: scroll past the header, 3) | 2 (count visible on every page) |
| Post a message | 1 + form | 1 + form |
| Turn one display's screen off now | not possible in the web interface | 1 (Overview) or 2 (Displays, Control) |
| Show another dashboard on a display now | 4: Displays, Settings, Right now, Show it | 3: Displays, Control, Show it |
| Make a camera page | 3: Displays, Pages, New camera page | 3: Pages, New page, Cameras |
| Add a page to a dashboard | 4: Displays, Dashboards, Edit, Add page | 4: Pages, Dashboards, Edit, Add page |
| Connect a source | 2: Sources, Add a source | 2 |
| Stop a noisy item alerting | 3: Alerts, Rules, Add a rule | 3 |
| Set up single sign-on | 3: Settings, General, scroll 1,400 px | 2: Settings, Sign-in |
| Find the pin for a display | 2: About, scroll | 2: Displays, Add display (shown there) |
| Replace the display certificate | 2: About, scroll | 2: Settings, Display connection |
| Read the server log | 2: About, scroll 4,900 px | 2: account menu, About (log is the first open block) |
| Undo a settings change | 1: History | 2: Settings, History |
| Edit a schedule | 1: Schedules | 2: Displays, Schedules |
| Change a theme | 1: Themes | 2: Pages, Themes |
| Change my password / sign out | 1 | 2: account menu, entry |
| Open the documentation | 2: "?", All documents (not from every page) | 2: account menu, Documentation |

Daily tasks stay equal or get shorter. Five rare tasks cost one click more; that is the price of four fewer
rows of clutter on every page view.

## 5. Compatibility

**API**: no route under `/api/v1` changes. The Control dialog uses `POST /api/v1/displays/{id}/command`.

**Page addresses**: none is removed. Steps 1 to 8 of the build plan change no address at all. What has to be
kept, and who depends on it:

| Address | Kept how | Depends on it |
|---|---|---|
| `./`, `problems`, `messages`, `sources`, `timers`, `alerts`, `settings`, `walls`, `themes`, `schedules`, `history`, `about`, `help`, `password`, `login`, `view` | unchanged | everything |
| `users`, `webhooks` (old pages) | already redirect to `settings#users`, `settings#webhooks`; keep | `tests/e2e/test_web_users.py`, `test_web_sidenav.py`, `test_web_webhooks.py`, `config.js` |
| `pages`, `dashboards` | redirect to `displays#...` today; become the real page in step 9 | `pages.py` |
| `settings#general` | still General. A link to a field that moved (`settings#g-selfsource` from Sources) is retargeted in the same PR | `templates/sources.html`, 8 e2e uses, about 20 mentions of "Settings > General" in docs and plugin option texts |
| `settings#backup`, `#import-export`, `#mqtt`, `#users`, `#webhooks`, `#tokens`, `#viewer-keys` | unchanged | `test_web_sidenav.py` (asserts the exact list and order of the eight entries: must be updated), `test_web_m10.py`, `test_web_m12.py`, `scripts/screenshots.py` (clicks the MQTT tab), status warnings text "See Settings > Backup", `hamode.py` log text, plugin option texts "Settings > MQTT" (25 mentions) |
| `displays#displays`, `#add` | unchanged | 4 + 19 e2e uses, `app.js` |
| `displays#pages`, `displays#dashboards`, with `&edit=`, `&sort=`, `?page=..&box=..` | unchanged until step 9; after it `displays.html` forwards these hashes to `pages#...` with `location.replace` (a hash never reaches the server), and the server redirects `displays?page=` to `pages?page=` | 27 + 12 e2e uses, `settings/refs.py` ("used by" links), first-run checklist, `config.js` (`#dashboards&edit=`), `app.js` (`#pages&sort=`), `scripts/screenshots.py`, docs ("Displays > Pages" 7 times, "Displays > Dashboards") |
| `alerts#flashing`, `#ack-mute`, `#overrides`, `#rules` | unchanged | `refs.py`, `test_web_alerts.py`, `test_web_sidenav.py` |
| `schedules#schedule=`, `sources#edit=`, `sources#sort=` | unchanged | `config.js`, `sourcedata.js`, e2e |

**Element ids**: forms keep their ids (`#general-form`, `#g-*`, `#mqtt-form`, `#assign-form`, ...). Splitting
General means its fields are saved by more than one form into the same `general` settings section: each
form must send only its own keys (a PATCH-style merge in `config.js`; the API already takes the whole
section, so the script reads the current document and changes its keys). This is the one place where care
is needed; `tests/e2e/test_web_m10.py`, `test_web_oidc.py`, `test_web_proxy_auth.py` and
`test_web_header_clock.py` cover it.

**Top bar markup**: `#logout`, `#theme-toggle`, `#help-toggle` keep their ids inside the new menu.
Tests that read the nav: `tests/e2e/test_web_nav_tabs.py` (reads the text between "Displays" and "Themes"),
`test_web_theme_view.py`, `test_web_messages.py`, `test_web_walls.py`, `test_web_webhooks.py`,
`test_web_help.py`. `web/help.py` keys its help by page name and filters links by nav hrefs: it needs the
new entries ("overview", "pages") and to treat section pages (Walls, Themes, Schedules, History, About) as
reachable.

**Docs and pictures**: `docs/architecture.md` section 13 (the page table), `docs/INTERFACES.md` section 12,
`docs/home-assistant.md`, `docs/docker.md`, `docs/security.md`, `docs/display-device.md`,
`docs/video-wall.md`, `docs/webhooks.md`, `docs/plugins/timer.md`; README screenshots `docs/images/`
`settings.png`, `displays.png`, `sources.png`, `page-editor.png` (regenerated by `scripts/screenshots.py`,
which also has to follow the new buttons). Texts that say "Settings > General" for a moved field change to
the new section name in the PR that moves the field.

**Home Assistant app**: the panel opens `./` through ingress; nothing in `deploy/homeassistant/ttywall/`
names a page. `docs/home-assistant.md` mentions "Settings > MQTT", which stays.

## 6. Build plan

Small pull requests, in this order. Size: S = under about 150 changed lines, M = up to about 500, L = more.
"Conflict" = touches files the graphics-page work of #743 to #746 is changing now (`templates/displays.html`
Pages section, `static/config.js` page editor, a new `static/*page.js` each, `base.html` script list).

| # | Pull request | Size | Conflict with #743-#746 |
|---|---|---|---|
| 1 | **Top bar**: `NAV` gets groups; `base.html` header (two groups, Problems count, warning chip, account menu, Menu button on phones); CSS; "Status" becomes "Overview"; Documentation in the menu; Walls, Themes, Schedules, History, About leave the bar but keep their pages and get a "part of ..." link row until step 2. `help.py`, nav tests. | M | `base.html` only (they add one `<script>` line each; trivial) |
| 2 | **Side-menu partial** `_sidenav.html`: groups, page links beside hash links, `<select>` on phones. Used by Settings, Alerts, Displays unchanged in content. Walls and Schedules show the Displays menu; Themes the Pages menu; History and About the Settings menu. | M | `displays.html` top 15 lines (the `<nav>`), not the Pages section: small |
| 3 | **Pages as its own top entry without moving code**: `displays.html` shows the Displays menu or the Pages menu depending on the hash; `h1` and the highlighted top entry follow. Addresses unchanged. | S | same lines as 2 |
| 4 | **Settings: split General** into General, Display defaults, Sign-in; `/metrics` token to API tokens; "self" switch to Sources; menu groups and order; one "Save" bar. | M | none |
| 5 | **Settings: Display connection** (certificate panel and plaintext switch together; link from Add display). About gets shorter: log open, plugins collapsed. | S | none |
| 6 | **Overview**: tiles as links, MQTT state, missing-source warning, display rows with Open (also viewers). | S | none |
| 7 | **Display Control dialog**: "Right now" leaves the settings dialog; buttons for the existing commands; also on Overview. Settings dialog sections renamed and split (Header, Screensaver, Messages and bell); Health leaves it. | M | none (`displays.html` display dialog, `config.js` lines 3250+, away from the page editor) |
| 8 | **Pattern clean-up**, one page per PR, each S: heading row with the Add button, empty states, Save order in dialogs, "Rules" names; Alerts gets a Save per section. Order: Sources, Walls, Themes, Schedules, Alerts, Webhooks, History. | S each | none |
| 9 | **Pages becomes a real page** (`/pages` with Pages and Dashboards; `displays#pages` forwards). Moves the Pages and Dashboards sections out of `displays.html` into `pages.html`. | L | **yes: do it only after #743 to #746 are merged** |
| 10 | **"New page" kind chooser** replacing the row of buttons. | S | **yes: after #743 to #746**; until then each of them adds one more button as today |
| 11 | **Timers (#204)** on the side-menu partial of step 2. | M to L | none |
| 12 | Docs and README screenshots, in the PR that makes each change; a last pass over `docs/architecture.md` section 13. | S | none |

Steps 1 to 3 give the owner the new top bar and menus with no address changed and no form touched. Steps 4
to 8 are independent of each other after step 2. Steps 9 and 10 wait for the graphics-page work. Step 11
can start any time after step 2.

## 7. Decisions for the owner

1. Alternative A (nine entries, two groups) or B (five entries)? Recommended: A.
2. The name of the entry that holds Pages, Dashboards and Themes: "Pages" (recommended, the word already
   used everywhere) or "Dashboards" or "Content".
3. "Status" renamed to "Overview"? The address stays `./`.
4. History and About inside Settings (recommended), or kept in the top bar as a third group.
5. Walls and Schedules under Displays (recommended), or Schedules under Pages.
6. May the display get a Control dialog with buttons for commands the API already has (screen, page,
   camera, screensaver)? It is the only part of the proposal that adds function.
7. The built-in "self" source: its switch moves from Settings > General to the Sources row. Agreed?
8. Step 9 changes the visible address of Pages from `displays#pages` to `pages#pages` (old links forward).
   Do it, or stay with step 3 for good?
9. File the two defects of section 2 (Displays 500 without `link`; absolute "used by" links) as issues?

## 8. Not checked

- Home Assistant ingress and proxy sign-in were read in `base.html` and `auth.py`, not run (they need the
  app mode and the ingress peer address).
- OIDC sign-in button on the login page: not configured on the test server.
- A display in graphics mode, a camera, a wall with members, a timer with a source, a webhook with
  deliveries, a file-managed (locked) object and `TTYWALL_CONFIG_READONLY`: the test server had none of
  these, so their dialogs were seen empty or not at all. "New timer" is disabled without a timer source.
- Light theme: screenshots are dark only; the mockups use the palette variables, so they follow it.
- The mockups are static pictures of layout and wording. Menu opening, focus order and keyboard use were
  designed but not exercised.
- The screenshots in `current/` of the Displays page were taken after stopping the test display client
  (see the defect in section 2), so they show the display as offline.
