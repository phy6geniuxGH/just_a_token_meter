"""Rounded panel backgrounds with anti-aliased corners for Tk (no third-party packages).

Tk canvas draws arcs without anti-aliasing on Windows, so thin rounded borders look patchy.
Here the straight edges are crisp integer-width rectangles and each corner is a small
PhotoImage whose pixels are blended from exact sub-pixel coverage (fill / border / outside).
The same radius and stroke constants are mirrored in rust/src/main.rs.
"""

from __future__ import annotations

import math
from typing import Any

try:  # tkinter is only needed to draw; coverage maths is testable without it
    import tkinter as tk
except ImportError:  # pragma: no cover
    tk = None  # type: ignore[assignment]

from themes import blend_hex

# Shared panel geometry (mirrored in rust/src/main.rs)
PANEL_RADIUS = 8  # provider cards, Daily Usage, Activity
PANEL_BORDER_W = 2
SUB_PANEL_RADIUS = 6  # Limits sub-cards inside a provider card
SUB_PANEL_BORDER_W = 1

_SUPERSAMPLE = 4
_coverage_cache: dict[tuple[int, int], list[list[tuple[float, float]]]] = {}
_image_cache: dict[tuple[Any, ...], Any] = {}
_IMAGE_CACHE_MAX = 512


def corner_coverage(radius: int, border_w: int, ss: int = _SUPERSAMPLE) -> list[list[tuple[float, float]]]:
    """Top-left corner coverage grid: [row][col] -> (fill_fraction, border_fraction).

    The panel outline is a circle of `radius` centred at (radius, radius); the border is the
    band of width `border_w` inside it. Outside fraction = 1 - fill - border.
    """
    key = (radius, border_w)
    cached = _coverage_cache.get(key)
    if cached is not None and ss == _SUPERSAMPLE:
        return cached
    r = float(radius)
    inner = max(0.0, r - border_w)
    grid: list[list[tuple[float, float]]] = []
    n = ss * ss
    for row in range(radius):
        line: list[tuple[float, float]] = []
        for col in range(radius):
            fill_hits = 0
            border_hits = 0
            for sy in range(ss):
                y = row + (sy + 0.5) / ss
                for sx in range(ss):
                    x = col + (sx + 0.5) / ss
                    d = math.hypot(x - r, y - r)
                    if d <= inner:
                        fill_hits += 1
                    elif d <= r:
                        border_hits += 1
            line.append((fill_hits / n, border_hits / n))
        grid.append(line)
    if ss == _SUPERSAMPLE:
        _coverage_cache[key] = grid
    return grid


def corner_pixel_colors(
    radius: int, border_w: int, fill: str, border: str, outer: str
) -> list[list[str]]:
    """Top-left corner pixel colours, blended from coverage (outer -> border -> fill)."""
    out: list[list[str]] = []
    for line in corner_coverage(radius, border_w):
        row: list[str] = []
        for f_fill, f_border in line:
            f_outer = max(0.0, 1.0 - f_fill - f_border)
            if f_outer >= 1.0:
                row.append(outer)
                continue
            # Blend in two steps: border over outer, then fill over the result.
            covered = f_fill + f_border
            base = blend_hex(outer, border, covered) if covered > 0 else outer
            col = blend_hex(base, fill, f_fill / covered) if covered > 0 and f_fill > 0 else base
            row.append(col)
        out.append(row)
    return out


def _corner_image(radius: int, border_w: int, fill: str, border: str, outer: str, which: str) -> tk.PhotoImage:
    key = (radius, border_w, fill, border, outer, which)
    img = _image_cache.get(key)
    if img is not None:
        return img
    grid = corner_pixel_colors(radius, border_w, fill, border, outer)
    if which in ("tr", "br"):
        grid = [list(reversed(r)) for r in grid]
    if which in ("bl", "br"):
        grid = list(reversed(grid))
    img = tk.PhotoImage(width=radius, height=radius)
    img.put(" ".join("{" + " ".join(r) + "}" for r in grid), to=(0, 0))
    if len(_image_cache) >= _IMAGE_CACHE_MAX:
        _image_cache.clear()
    _image_cache[key] = img
    return img


def draw_rounded_panel(
    canvas: tk.Canvas,
    w: int,
    h: int,
    fill: str,
    border: str,
    outer: str,
    radius: int = PANEL_RADIUS,
    border_w: int = PANEL_BORDER_W,
) -> None:
    """Draws a rounded panel (fill + uniform border) covering the whole canvas."""
    if w < 4 or h < 4:
        return
    r = max(1, min(radius, w // 2, h // 2))
    bw = max(0, min(border_w, r))
    canvas.config(bg=outer)
    canvas.delete("all")
    # Tk rectangles with outline="" cover [x0, x1) x [y0, y1).
    canvas.create_rectangle(r, 0, w - r, h, fill=fill, outline="")
    canvas.create_rectangle(0, r, w, h - r, fill=fill, outline="")
    if bw:
        canvas.create_rectangle(r, 0, w - r, bw, fill=border, outline="")
        canvas.create_rectangle(r, h - bw, w - r, h, fill=border, outline="")
        canvas.create_rectangle(0, r, bw, h - r, fill=border, outline="")
        canvas.create_rectangle(w - bw, r, w, h - r, fill=border, outline="")
    for which, x, y in (("tl", 0, 0), ("tr", w - r, 0), ("bl", 0, h - r), ("br", w - r, h - r)):
        canvas.create_image(x, y, image=_corner_image(r, bw, fill, border, outer, which), anchor="nw")


class RoundedPanelBg:
    """A canvas behind a frame's children that draws a rounded panel over the whole frame.

    The canvas also covers the frame's own padx/pady (place() is relative to the padded area),
    so the border is visible in the padding instead of hidden behind the children.
    """

    def __init__(
        self,
        frame: tk.Frame,
        fill: str,
        border: str,
        outer: str,
        radius: int = PANEL_RADIUS,
        border_w: int = PANEL_BORDER_W,
    ) -> None:
        self.frame = frame
        self.fill = fill
        self.border = border
        self.outer = outer
        self.radius = radius
        self.border_w = border_w
        frame.config(bg=outer)
        px = int(float(str(frame.cget("padx")) or 0))
        py = int(float(str(frame.cget("pady")) or 0))
        self.canvas = tk.Canvas(frame, bg=outer, highlightthickness=0, bd=0)
        self.canvas.place(x=-px, y=-py, relwidth=1.0, relheight=1.0, width=2 * px, height=2 * py)
        tk.Widget.lower(self.canvas)
        self.canvas.bind("<Configure>", self._on_configure)
        self._last: tuple[Any, ...] | None = None

    def _on_configure(self, event: tk.Event[Any]) -> None:
        self._draw(event.width, event.height)

    def _draw(self, w: int, h: int, force: bool = False) -> None:
        key = (w, h, self.fill, self.border, self.outer, self.radius, self.border_w)
        if not force and key == self._last:
            return
        self._last = key
        draw_rounded_panel(self.canvas, w, h, self.fill, self.border, self.outer, self.radius, self.border_w)

    def set_colors(self, fill: str | None = None, border: str | None = None, outer: str | None = None) -> None:
        if fill is not None:
            self.fill = fill
        if border is not None:
            self.border = border
        if outer is not None:
            self.outer = outer
            self.frame.config(bg=outer)
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w >= 4 and h >= 4:
            self._draw(w, h)
