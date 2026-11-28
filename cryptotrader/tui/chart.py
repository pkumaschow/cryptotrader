"""A braille line chart drawn with Rich, for the 30-day price screen (#43).

Each terminal cell holds a 2x4 braille dot grid, so a W x H cell plot has
2W x 4H points of resolution: enough for 720 hourly closes across a normal
terminal. Drawn here rather than with plotext to keep the production image free
of a dependency for one screen.

`render` is pure: series and markers in, `rich.text.Text` out. That is what
lets the chart be tested without a terminal.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from rich.text import Text

# Braille dot bit for (column 0-1, row 0-3) within a cell.
_DOTS = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))
_BLANK = 0x2800

PALETTE = ("cyan", "magenta", "yellow", "green", "blue", "red")


@dataclass
class Series:
    """One line: `points` are (time, value), oldest first."""
    label: str
    points: list[tuple[datetime, float]]
    style: str = "cyan"


@dataclass
class Marker:
    """A trade drawn over the line: ▲ for a buy, ▼ for a sell."""
    when: datetime
    value: float
    buy: bool


def _fmt(v: float, pct: bool) -> str:
    if pct:
        return f"{v:+.1f}%"
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}"


def gutter_for(lo: float, hi: float, pct: bool) -> int:
    """Width of the y-label gutter, so stacked charts can share one and line up."""
    return max(len(_fmt(hi, pct)), len(_fmt(lo, pct))) + 1


def render(series: list[Series], markers: list[Marker], width: int, height: int,
           pct: bool = False, title: str = "", min_gutter: int = 0) -> Text:
    """Draw `series` and `markers` into a `width` x `height` cell chart.

    The left gutter carries the y-axis labels and the last line the date axis,
    so the plot area is a little smaller than `width` x `height`.
    """
    points = [(t, v) for s in series for t, v in s.points]
    # no_wrap: a wrapped line would lose its leading gutter spaces.
    out = Text(no_wrap=True, overflow="crop")
    if title:
        out.append(title + "\n", style="bold")
        height -= 1
    if not points or width < 20 or height < 4:
        out.append("no data", style="dim")
        return out

    t0 = min(t for t, _ in points).timestamp()
    t1 = max(t for t, _ in points).timestamp()
    lo = min(v for _, v in points)
    hi = max(v for _, v in points)
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    gutter = max(gutter_for(lo, hi, pct), min_gutter)
    legend = len(series) > 1
    cols, rows = width - gutter, height - 1 - legend
    span = (t1 - t0) or 1.0

    def cell(t: datetime, v: float) -> tuple[int, int, int, int]:
        """(cell x, cell y, dot column, dot row) for a point; y grows downwards."""
        dx = round((t.timestamp() - t0) / span * (cols * 2 - 1))
        dy = round((hi - v) / (hi - lo) * (rows * 4 - 1))
        return dx // 2, dy // 4, dx % 2, dy % 4

    bits = [[0] * cols for _ in range(rows)]
    owner: list[list[str | None]] = [[None] * cols for _ in range(rows)]
    for s in series:
        prev = None
        for t, v in s.points:
            x, y, cx, cy = cell(t, v)
            # Join consecutive points vertically so a jump reads as a line.
            dots = [(x * 2 + cx, y * 4 + cy)]
            if prev is not None and prev[0] == dots[0][0] - 1:
                step = 1 if dots[0][1] > prev[1] else -1
                dots += [(dots[0][0], yy) for yy in range(prev[1], dots[0][1], step)]
            for px, py in dots:
                bits[py // 4][px // 2] |= _DOTS[py % 4][px % 2]
                owner[py // 4][px // 2] = s.style
            prev = dots[0]

    glyph: dict[tuple[int, int], tuple[str, str]] = {}
    for m in markers:
        if lo <= m.value <= hi and t0 <= m.when.timestamp() <= t1:
            x, y, _, _ = cell(m.when, m.value)
            glyph[(x, y)] = ("▲", "bold green") if m.buy else ("▼", "bold red")

    for y in range(rows):
        label = _fmt(hi, pct) if y == 0 else _fmt(lo, pct) if y == rows - 1 else (
            _fmt((hi + lo) / 2, pct) if y == rows // 2 else "")
        out.append(label.rjust(gutter - 1) + "┤" if label else " " * (gutter - 1) + "│",
                   style="dim")
        for x in range(cols):
            if (x, y) in glyph:
                out.append(*glyph[(x, y)])
            elif bits[y][x]:
                out.append(chr(_BLANK + bits[y][x]), style=owner[y][x] or "")
            else:
                out.append(" ")
        out.append("\n")

    first = datetime.fromtimestamp(t0).strftime("%d %b")
    last = datetime.fromtimestamp(t1).strftime("%d %b")
    axis = first + last.rjust(cols - len(first))
    out.append(" " * gutter + axis, style="dim")
    if len(series) > 1:
        out.append("\n" + " " * gutter)
        for s in series:
            out.append("━ ", style=s.style)
            out.append(s.label + "   ")
    return out
