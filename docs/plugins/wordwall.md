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

The picture page uses the bundled DejaVu fonts: Latin, Greek, Cyrillic, Armenian, Georgian. A text display on the Linux
console has one font of 512 letters: Latin, Greek and Cyrillic, but not Armenian or Georgian. Chinese, Japanese,
Korean, Arabic, Hebrew and Indic scripts cannot be shown: there is no font for them, or they need shaping or
right-to-left layout. Such a word is shown in its reading, and marked; a sentence that cannot be shown is left out. A
font file of your own (for CJK) cannot be added yet.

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
