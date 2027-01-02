# Word wall plugin (`wordwall`)

One word on the wall, large, with its reading, what it means and a sentence. A new one every few minutes, and
yesterday's come back. For a language classroom, a family learning a language or a café with guests from many
countries. The words are your own list; nothing is fetched.

![The word wall with an invented Greek list](../images/wordwall.webp)

Read-only: it talks to no server at all.

## The account to create

None.

## Terms and credit

Your own list. For example sentences, [Tatoeba's downloads](https://tatoeba.org/en/downloads) are released under
CC BY 2.0 FR (a part under CC0): download a file, put the sentences in your list yourself and name them in the `credit`
option, which is then shown with the cards. ttywall never fetches from Tatoeba.

## Setting it up

In the web interface add a source "Word wall (vocabulary cards)", then on the Boards page press "Import..." on its word
list, choose a file or paste the lines, look at the preview and keep it. Then New page, "Word wall page". In the
bootstrap file the source is:

```yaml
plugins:
  - id: greek
    type: wordwall
    language: Greek
    timezone: Europe/Athens
```

The columns are `Word, Reading, Meaning, Example, Translation, Note`, separated by commas, semicolons or tabs; only the
word is needed, and a first line with these names is skipped. A sound written between slashes after the reading
(`thálassa /ˈθalasa/`) is shown smaller beside it. `Note` is a word such as "noun, feminine".

```text
word,reading,meaning,example,translation,note
θάλασσα,thálassa,sea,Η θάλασσα είναι ήρεμη σήμερα.,The sea is calm today.,"noun, feminine"
ψωμί,psomí,bread,Το ψωμί είναι ακόμα ζεστό.,The bread is still warm.,"noun, neuter"
```

A list holds at most 500 rows and 48 KiB (with sentences about 200 to 300 cards), a cell 120 characters. For more,
add another source. The list is runtime state: it is in a backup, not in the YAML export. It can also be changed with
the [boards API](board.md) (`<source>/words`, field `cards`), with undo.

## Order of the cards

| `order` | What it does |
|---|---|
| `spaced` | Every day `new_per_day` words not shown before, in the order of the list. Today's and the last day's new words come round twice as often as a few older ones. After the whole list, the words not shown the longest come back as new |
| `sequence` | The list from top to bottom; the next day goes on where the last one stopped |
| `random` | A new shuffle every day |

Days start at midnight in `timezone`. Which cards were shown is ttywall's own state (keys of cards, nothing about a
person). `meaning_after` keeps the meaning and the translation back for some seconds, so that the room can guess; keep it
shorter than `change_seconds`.

## Scripts and fonts

| Script | Picture page | Text display (Linux console) |
|---|---|---|
| Latin, Greek, Cyrillic | bundled DejaVu fonts | yes |
| Armenian, Georgian | bundled DejaVu fonts | no: shown in its reading |
| Chinese, Japanese, Korean | with a font file of your own (below); else the reading | no: shown in its reading |
| Arabic, Hebrew, Indic, Thai, Khmer and the like | no: shown in its reading | no: shown in its reading |

A word that cannot be drawn is shown in its reading, and the card says so; a sentence that cannot be drawn is left
out. Arabic, Hebrew and Indic scripts are not covered: they need right-to-left layout or shaping, and a font file
alone does not help them.

The console of a text display has one font of 512 letters and no wide letters, so a font file changes nothing there
(nor in the text mirror and `/view`).

## A font file for Chinese, Japanese and Korean

No such font is part of ttywall. Put one in the `fonts` folder of the data directory and the word wall page draws the
letters DejaVu lacks with it. A word with both (`图书馆 (library)`) is drawn run by run, DejaVu first.

**Where to get one.** [Noto Sans CJK](https://github.com/notofonts/noto-cjk) (SIL Open Font License 1.1) has all three
languages. The file `NotoSansCJK-Regular.ttc` is about 19 MB; Debian and Ubuntu have it in the package
`fonts-noto-cjk` (`/usr/share/fonts/opentype/noto/`). Of a `.ttc` collection the first face is used, which for this one
is the Japanese form of the shared Han letters: for Chinese take the Simplified or Traditional Chinese file instead
(`NotoSansCJKsc-Regular.otf`, `NotoSansCJKtc-Regular.otf`), for Korean forms `NotoSansCJKkr-Regular.otf`.

**Rules.**

- TTF, OTF or TTC files directly in the folder; other files, folders and links that lead out of it are ignored.
- At most 4 files, each at most 64 MiB, taken by name. A letter comes from the first file that has it. With a file whose
  name contains `bold` beside a regular one, bold text (the word) takes the bold one.
- The file must be readable by the server (uid 10001 in the containers; mode `0644` does it).
- A change is picked up within a few seconds while the page is shown; no restart.
- The source's **Test** names the files in use, the ones refused and why, and how many words the picture page still
  cannot draw. The server log says the same once.
- Each file is first opened in a separate process, so a broken one is refused and does not stop the server. The letters
  are still drawn by FreeType inside the server: take fonts from a source you trust.
- The server draws from a copy it makes in the `cache` folder of the data directory (an open file without a name), so a
  font file can be replaced while it is in use. Keep room for a second copy on the volume.
- The folder is not part of ttywall's backups. Keep the file, or copy it again after a restore to a new volume.

**Memory.** With the Noto Sans CJK regular file on a 1920 x 1080 page the server used about 50 MB more, of which about
25 MB of its own; the rest is the mapped file, which the system can take back. With a memory limit (the Helm chart sets
256 MiB) watch it or raise it.

**Docker** (compose; the volume on `/data`):

```bash
docker compose exec ttywall mkdir -p /data/fonts
docker compose cp NotoSansCJK-Regular.ttc ttywall:/data/fonts/
```

**Kubernetes** (the volume claim on `/data`; 100 MiB, the chart's default, holds one such file and its copy beside the database):

```bash
kubectl -n ttywall exec deploy/ttywall -- mkdir -p /data/fonts
pod=$(kubectl -n ttywall get pod -l app.kubernetes.io/name=ttywall -o name | head -1)
kubectl -n ttywall cp NotoSansCJK-Regular.ttc "${pod#pod/}":/data/fonts/NotoSansCJK-Regular.ttc
```

**Home Assistant app.** The app's `/data` cannot be reached from outside, so the app also reads the `fonts` folder of
its configuration folder: with the Samba or SSH app, create `fonts` in `addon_configs/<...>_ttywall/` (inside the app it
is `/config/fonts`) and copy the file there.

**Without a container** the folder is `<data directory>/fonts` (`--data-dir` / `TTYWALL_DATA_DIR`).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `language` | string |  | **Language.** Shown on the card, such as Greek |
| `change_seconds` | integer | `300` | **Seconds per card.** |
| `order` | `spaced` / `sequence` / `random` | `"spaced"` | **Order.** spaced: today's new words and yesterday's come round more often; sequence: the list from top to bottom; random: a new shuffle every day |
| `new_per_day` | integer | `6` | **New words a day.** For the spaced order |
| `meaning_after` | integer | `0` | **Seconds before the meaning appears.** So that the room can guess first; 0: at once |
| `show_reading` | boolean | `true` | **Show the reading.** |
| `show_meaning` | boolean | `true` | **Show the meaning.** |
| `show_example` | boolean | `true` | **Show the example sentence.** |
| `show_translation` | boolean | `true` | **Show the translation of the sentence.** |
| `credit` | string |  | **Credit.** Who to name for the list or its sentences, such as Sentences: Tatoeba, CC BY 2.0 FR; shown with the cards |
| `timezone` | string | `"UTC"` | **Time zone.** When a new day starts |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

Nothing. The source raises no items.

## Widgets

| Widget | Shows |
|---|---|
| `card` | The word (plain Latin in block letters where the box is large enough), reading, meaning, sentence and translation |

Renders from 40x8.

## The page

`graphics: {scene: wordwall, source: <id>}` (options `title`, `tz`, `hour_format`, `alerts`; the
clock is in `tz`, else the time zone of the server settings), or "Word wall page" under New
page. The word fills the upper part in the largest type that fits; a long one gets smaller, a long phrase goes on two
lines, and only then is anything cut. Below it the reading and the meaning, at the bottom the sentence with the word
marked and the cards back from yesterday (in the other orders: the cards before this one). The bar shows the time on
this card. Text displays show the `card` widget. Not run on real hardware.

## Facts

`tz`, `total`, `language`, `card` (`word`, `reading`, `sound`, `meaning`, `example`, `translation`, `note`, `index`,
`tag`), `show`, `since`, `until`, `revealed`, `reveal_at`, `recent_title`, `recent`, `new_today`, `back_count`,
`credit`.
