# Games on a display

A page can be a game (issue #604: **snake**, **paddle ball** and **maze chase**). A game exists only if you add a game
page and switch games on for the display, and nothing in the display client changes. The server runs the game and draws it as ordinary text cells (any
display, the text mirror and `/view`), or as pictures on a [graphics display](#pictures-on-a-graphics-display). It
needs the display's **keyboard** (`navigate`, the default, or `operate`; not `off`).

![Snake, paddle ball and maze chase as a graphics display draws them](images/games.webp)

## Games on or off, per display

Each display has a `games` switch: **Displays > (display) > Keyboard > games may be played on this display**, or

```yaml
displays:
  noc-wall:
    games: on       # off (default) | on
```

(`PUT /api/v1/displays/{id}/assignment {"games": "on"}`). Off leaves every game page out of this display's pages: not
in the rotation, the page keys, the go-to list or a page command, and a running game ends. A display whose pages are
all games keeps the page and says that games are switched off. A video wall follows its lead display.

The default is **off**: a display without a `dashboard` or `pages` list shows **every** page, so a game page added for
one screen would otherwise turn up on all of them. **Upgrading from 1.1**, where there was no switch: switch games on
once for each display that had a game page. An SSH viewer needs an entry under `displays` with its own id for this.

## Add the page

In the YAML file, or in the page editor's JSON:

```yaml
pages:
  snake:
    title: Snake
    game:
      name: snake      # snake | paddle | maze
      speed: 5         # 1-10 (default 5: about 8 steps a second, faster with every segment, at most 12)
      walls: true      # false: the snake comes out on the other side
dashboards:
  main:
    pages: [overview, snake]
```

Over the API the same document is `PUT /api/v1/pages/snake`. Wrong values (an unknown game, a speed outside 1-10) are
refused with the option named.

Paddle ball is a page of its own:

```yaml
pages:
  paddle:
    title: Paddle
    game:
      name: paddle
      players: 1       # 1: against the computer, 2: two players on one keyboard
      skill: 5         # 1-10, how well the computer plays (players: 1)
      points: 7        # first to this many wins (1-21)
      speed: 5         # 1-10, the ball also gets faster in a long rally
```

## Playing

| Key | Start screen / game over | While it runs or is paused |
|---|---|---|
| Space, Enter | start, play again | pause / go on |
| arrows, `w` `a` `s` `d` | (the page keys: left/right change page) | steer (a turn straight back is ignored) |
| `p` | previous page, as on any page | pause / go on |
| Esc | start screen: previous page; game over: back to the start screen | stop the game (stays on the page) |

Digits, `Tab`, `<` `>`, `G` (go to) and `?` keep working on a game page. `a` and `d` (acknowledge, dashboard chooser) are
steering keys on a game page while a game runs.

The field is a framed box between header and footer: `@@` is the head, `oo` the body, `**` the food, two columns per game
cell so the cells are roughly square (ASCII only: the stock Pi console font shows it as is). The frame title shows the
score and the best score of this display (kept in the runtime state, per display). The field is at most 60x30 cells in the
middle of a bigger screen; below 40x8 the page says it needs a bigger screen.

## Paddle ball

Same keys for Space, `p` and Esc as above. The left paddle is moved with `w` / `s`, the right one with Up / Down; against
the computer (`players: 1`, the computer has the right paddle) either pair moves your paddle. A key press moves a paddle
two cells; there is no key-release on a terminal, so hold the key for the key repeat. The paddle is `##`, the ball `OO`,
the net `:` (ASCII only). A ball that gets past a paddle gives the other side a point, rests a moment in the middle and is
served toward the side that missed. Where the ball hits the paddle decides its angle. The score and the best rally (returns
in a row, the best score kept per display) are in the frame title. The field needs a screen of at least 26 columns and 8
rows; below that the page says it needs a bigger screen. Left / Right (and `a` / `d`) do nothing while a game runs, so a
stray arrow does not change the page.

## Maze chase

An original maze game: a new maze every level, `::` crystals to pick up (10 points each), then walk to the exit `[]` (it
opens when the last crystal is gone; clearing a level scores 50 plus 10 per level and adds a guard). `XX` guards patrol
and chase you, somewhat slower than you below speed 8; a catch costs a life and puts you back at the start.

```yaml
pages:
  maze:
    title: Maze
    game:
      name: maze
      guards: 2        # 1-5 guards on the first level (one more each level, at most 5)
      lives: 3         # 1-5
      speed: 5         # 1-10
```

Arrows or `w` `a` `s` `d` steer: you keep walking that way, and a turn you ask for is taken at the next opening. Space,
`p` and Esc work as above. The best score is kept per display. The frame is the maze's outer wall, so a 40x8 screen
still plays a maze of three rows; below 9x3 game cells (a screen of 20x7) the page says it needs a bigger screen.

## Pictures on a graphics display

On a display in `graphics` mode (with a client that can draw [pixel boxes](display-device.md)) the field inside the
frame is drawn as pictures: our own shapes, in the theme's colours. Header, footer and the score in the frame stay
text. Rules, speed, field size and keys are the same; the pictures go out at up to the display's `fps` (default 15),
and like the text version the server draws at most 10 new states a second. Only the tiles that changed are sent.
Text displays, the web mirror, `/view` and video walls show the text version. A key overlay (help, go-to list) over
the field shows the text version while it is open.

Measured on a development machine for the largest field (240x67 screen, 60x30 game cells, random steering, one
minute of play each):

| Game | Text | Pictures | Server time per step, pictures (text) |
|---|---|---|---|
| Snake | 0.4 kB/s | 1.0 kB/s | 3 ms (0.2 ms) |
| Paddle ball | 0.6 kB/s | 1.5 kB/s | 3 ms (0.2 ms) |
| Maze chase | 0.4 kB/s | 1.4 kB/s | 2 ms (1 ms) |

The first picture of a field costs 4 to 30 kB.

## Rules of the house

- The server steps the game from a timer only while the game page is on the display and a game is running; a viewer on
  another page, or without a game, costs nothing.
- Rotation does not move away from a page while a game is running or paused by you.
- A **new** unacknowledged critical problem or a message banner **pauses** the game and the usual alert behaviour wins
  (flash, banner, hold on problem). Space goes on when you are ready; a critical problem you went on over does not pause
  the game again (a standing one does not keep you from playing), and Esc or `x` puts a banner away first.
- The footer shows the game's keys on a game page (with `hints: always`, or while you use the keyboard).
- Two minutes without a key end the game; the best score stays (snake and maze: points, paddle ball: longest rally).

## Left for later

Other games, a computer paddle on the left, a high-score board across displays.
