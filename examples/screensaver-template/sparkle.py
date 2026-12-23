"""A screensaver of your own (docs/screensavers.md "Your own saver"): points that light up and fade.

Put this file in a directory listed in ``TTYWALL_PLUGIN_DIRS`` and restart; it is then the saver ``x-sparkle``.
Check it with ``scripts/plugin-check --saver sparkle --file examples/screensaver-template/sparkle.py``.
"""

from ttywall.plugin_api import Canvas, SaverContext, Screensaver


class Sparkle(Screensaver):
    api = 1
    name = "sparkle"
    title = "sparkle"

    def start(self, ctx: SaverContext) -> None:
        self.ctx = ctx
        self.stars: list[list[int]] = []  # x, y, age

    def step(self) -> None:
        r = self.ctx.rng
        for star in self.stars:
            star[2] += 1
        self.stars = [s for s in self.stars if s[2] < 12]
        for _ in range(max(1, int(self.ctx.cols * self.ctx.rows / 600 * self.ctx.density))):
            self.stars.append([r.randrange(self.ctx.cols), r.randrange(self.ctx.rows), 0])

    def draw(self, canvas: Canvas) -> None:
        dot = "." if self.ctx.ascii else "\u00b7"
        for x, y, age in self.stars:
            if age < 3:
                canvas.put(x, y, "*", 7, bold=True)
            elif age < 7:
                canvas.put(x, y, "+", 6)
            else:
                canvas.put(x, y, dot, 8)
