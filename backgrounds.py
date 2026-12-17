"""Animated scenic canvas backgrounds for Token Meter's 'Backgrounds' theme mode:
1. Galactic (twinkling stars, spiral galaxy, shooting stars)
2. Jellyfish (bioluminescent ocean with drifting glowing jellyfish & flowing tentacles)
3. Blue Sky (azure sky, warm sun, drifting fluffy clouds)
4. Bubbles (glossy bubbles rising continuously from bottom to top)
5. Day-to-Night (continuous 24h dawn -> day -> sunset -> starry night + moon cycle)
"""

from __future__ import annotations

import math
import random
import tkinter as tk

from themes import blend_hex


class ScenicBackdropCanvas(tk.Canvas):
    """Compact panoramic animated scene banner rendered smoothly on a Tk Canvas."""

    def __init__(self, master: tk.Widget, height: int = 44) -> None:
        super().__init__(master, height=height, bg="#080A16", highlightthickness=0, bd=0)
        self._scene: str = "galactic"
        self._t: float = 0.0
        self._frame_seq: int = 0
        self._cur_tag: str = "f0"
        rng = random.Random(42)

        # Galactic stars: (nx, ny, radius, twinkle_speed, phase)
        self._stars = [
            (rng.random(), rng.random(), rng.choice([0.8, 1.0, 1.3, 1.7]), rng.uniform(1.5, 4.5), rng.uniform(0, 6.28))
            for _ in range(44)
        ]
        # Jellyfish: (nx, base_y, speed, color, size, phase)
        self._jellies = [
            (0.14, 0.55, 0.14, "#22D3EE", 7.5, 0.0),
            (0.36, 0.45, 0.11, "#C084FC", 6.5, 1.7),
            (0.60, 0.58, 0.16, "#F472B6", 7.0, 3.1),
            (0.82, 0.48, 0.12, "#38BDF8", 6.0, 4.6),
        ]
        # Clouds: (x_offset, ny, scale, speed)
        self._clouds = [
            (0.10, 0.42, 1.0, 0.035),
            (0.45, 0.62, 0.85, 0.025),
            (0.78, 0.36, 1.15, 0.042),
            (1.05, 0.56, 0.9, 0.030),
        ]
        # Bubbles: (nx, ny, radius, speed, wobble_phase)
        self._bubbles = [
            (rng.random(), rng.random(), rng.uniform(2.5, 6.2), rng.uniform(0.18, 0.42), rng.uniform(0, 6.28))
            for _ in range(20)
        ]

    def set_scene(self, scene: str) -> None:
        self._scene = scene
        self.render(self._t)

    def render(self, t: float) -> None:
        self._t = t
        w = max(240, self.winfo_width())
        h = max(32, self.winfo_height())
        prev_tag = self._cur_tag
        self._frame_seq += 1
        new_tag = f"f{self._frame_seq}"
        self._cur_tag = new_tag

        # Draw complete new frame tagged with `new_tag`, then delete `prev_tag` (zero blank-frame flash!)
        before_ids = set(self.find_all())
        if self._scene == "jellyfish":
            self._draw_jellyfish(w, h, t)
        elif self._scene == "sky":
            self._draw_sky(w, h, t)
        elif self._scene == "bubbles":
            self._draw_bubbles(w, h, t)
        elif self._scene == "day_night":
            self._draw_day_night(w, h, t)
        else:
            self._draw_galactic(w, h, t)

        for item_id in self.find_all():
            if item_id not in before_ids:
                self.addtag_withtag(new_tag, item_id)
        self.delete(prev_tag)

    def _fill_vertical_gradient(self, w: int, h: int, top_c: str, bot_c: str, bands: int = 8) -> None:
        bh = h / float(bands)
        for i in range(bands):
            col = blend_hex(top_c, bot_c, i / max(1, bands - 1))
            self.create_rectangle(0, int(i * bh), w, int((i + 1) * bh) + 1, fill=col, outline="")

    def _draw_galactic(self, w: int, h: int, t: float) -> None:
        self._fill_vertical_gradient(w, h, "#050712", "#110B26", bands=6)
        # Rotating spiral galaxy glow on right-center
        gx, gy = w * 0.72, h * 0.52
        self.create_oval(gx - 38, gy - 14, gx + 38, gy + 14, fill="#1E1342", outline="")
        self.create_oval(gx - 22, gy - 8, gx + 22, gy + 8, fill="#3B1D70", outline="")
        self.create_oval(gx - 8, gy - 4, gx + 8, gy + 4, fill="#C084FC", outline="")
        for arm in range(2):
            pts = []
            for k in range(12):
                ang = t * 0.6 + arm * math.pi + k * 0.36
                rad = 4.0 + k * 3.0
                pts.extend([gx + math.cos(ang) * rad, gy + math.sin(ang) * rad * 0.36])
            self.create_line(pts, fill="#7C3AED", width=1.4, smooth=True)

        # Twinkling stars
        for nx, ny, r, spd, ph in self._stars:
            tw = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * spd + ph))
            col = blend_hex("#1E293B", "#F8FAFC", tw)
            x, y = nx * w, ny * h
            self.create_oval(x - r, y - r, x + r, y + r, fill=col, outline="")

        # Periodic shooting star
        cycle = (t * 0.45) % 3.2
        if cycle < 0.75:
            p = cycle / 0.75
            sx = w * (0.12 + 0.45 * p)
            sy = h * (0.15 + 0.55 * p)
            self.create_line(sx - 20, sy - 7, sx, sy, fill="#E0F2FE", width=1.5)
            self.create_oval(sx - 1.5, sy - 1.5, sx + 1.5, sy + 1.5, fill="#FFFFFF", outline="")

    def _draw_jellyfish(self, w: int, h: int, t: float) -> None:
        self._fill_vertical_gradient(w, h, "#04111E", "#0B253C", bands=7)
        # Subtle deep-sea light motes
        for nx, ny, r, spd, ph in self._stars[:16]:
            x = (nx * w + math.sin(t + ph) * 4.0) % w
            y = ((ny - t * 0.03) % 1.0) * h
            self.create_oval(x - 1, y - 1, x + 1, y + 1, fill="#1E4E68", outline="")

        for nx, by, spd, col, sz, ph in self._jellies:
            x = nx * w + math.sin(t * 0.8 + ph) * 10.0
            y = by * h + math.sin(t * 1.8 + ph) * 6.0
            glow = blend_hex("#071C2E", col, 0.38)
            # Outer bioluminescent halo
            self.create_oval(x - sz * 1.4, y - sz, x + sz * 1.4, y + sz * 0.9, fill=glow, outline="")
            # Bell dome
            self.create_arc(
                x - sz, y - sz * 0.85, x + sz, y + sz * 0.85,
                start=0, extent=180, fill=col, outline="",
            )
            # Flowing tentacles
            for ti in (-2, -1, 0, 1, 2):
                tx0 = x + ti * (sz * 0.34)
                pts = []
                for step in range(5):
                    ty = y + step * 3.6
                    tx = tx0 + math.sin(t * 3.5 + ph + step * 0.9 + ti) * 2.2
                    pts.extend([tx, ty])
                self.create_line(pts, fill=blend_hex("#071C2E", col, 0.72), width=1.1, smooth=True)

    def _draw_sky(self, w: int, h: int, t: float) -> None:
        self._fill_vertical_gradient(w, h, "#1D6FD1", "#60A5FA", bands=7)
        # Warm sun glow
        sx, sy = w * 0.86, h * 0.28
        self.create_oval(sx - 16, sy - 16, sx + 16, sy + 16, fill="#93C5FD", outline="")
        self.create_oval(sx - 9, sy - 9, sx + 9, sy + 9, fill="#FDE047", outline="")
        # Drifting fluffy clouds
        for x0, ny, sc, spd in self._clouds:
            cx = ((x0 + t * spd) % 1.25 - 0.12) * w
            cy = ny * h
            r = 8.0 * sc
            for ox, oy, rr in ((-r * 1.1, 2, r * 0.78), (0, -2, r), (r * 1.15, 2, r * 0.72)):
                self.create_oval(
                    cx + ox - rr, cy + oy - rr * 0.75,
                    cx + ox + rr, cy + oy + rr * 0.75,
                    fill="#F0F9FF", outline="",
                )

    def _draw_bubbles(self, w: int, h: int, t: float) -> None:
        self._fill_vertical_gradient(w, h, "#061524", "#0E2D45", bands=7)
        for nx, ny, r, spd, ph in self._bubbles:
            # Rise continuously from bottom to top
            y = ((ny - t * spd) % 1.15) * (h + 10) - 5
            x = nx * w + math.sin(t * 1.6 + ph) * 5.0
            fill_c = blend_hex("#0B253A", "#38BDF8", 0.24)
            self.create_oval(x - r, y - r, x + r, y + r, fill=fill_c, outline="#7DD3FC", width=1.0)
            # Specular highlight glint
            hr = max(1.0, r * 0.28)
            self.create_oval(
                x - r * 0.45 - hr, y - r * 0.45 - hr,
                x - r * 0.45 + hr, y - r * 0.45 + hr,
                fill="#E0F2FE", outline="",
            )

    def _draw_day_night(self, w: int, h: int, t: float) -> None:
        # Smooth continuous 24h cycle (period ~18 seconds)
        phase = (t * 0.055) % 1.0  # 0.0=dawn, 0.25=noon, 0.5=sunset, 0.75=midnight
        day_amt = 0.5 + 0.5 * math.sin(phase * 2.0 * math.pi)
        sunset_amt = max(0.0, math.cos(phase * 2.0 * math.pi) ** 2 - 0.5) * 2.0

        top_c = blend_hex("#060A18", "#1E6FD9", day_amt)
        bot_c = blend_hex("#111936", "#7DD3FC", day_amt)
        if sunset_amt > 0.05:
            bot_c = blend_hex(bot_c, "#F97316", sunset_amt * 0.65)
            top_c = blend_hex(top_c, "#581C87", sunset_amt * 0.40)
        self._fill_vertical_gradient(w, h, top_c, bot_c, bands=7)

        # Night stars fade in smoothly
        night_amt = max(0.0, 1.0 - day_amt * 1.4)
        if night_amt > 0.05:
            for nx, ny, r, spd, ph in self._stars[:24]:
                tw = night_amt * (0.4 + 0.6 * (0.5 + 0.5 * math.sin(t * spd + ph)))
                col = blend_hex(top_c, "#F8FAFC", tw)
                x, y = nx * w, ny * h * 0.85
                self.create_oval(x - r * 0.8, y - r * 0.8, x + r * 0.8, y + r * 0.8, fill=col, outline="")

        # Sun arcs across during day half (phase 0.0 -> 0.5)
        if phase < 0.52:
            sp = phase / 0.52
            sx = w * (0.08 + 0.84 * sp)
            sy = h * (0.85 - 0.68 * math.sin(sp * math.pi))
            self.create_oval(sx - 7, sy - 7, sx + 7, sy + 7, fill="#FDE047", outline="")
        else:
            # Crescent moon arcs across during night half (phase 0.5 -> 1.0)
            mp = (phase - 0.5) / 0.5
            mx = w * (0.08 + 0.84 * mp)
            my = h * (0.82 - 0.62 * math.sin(mp * math.pi))
            self.create_oval(mx - 6, my - 6, mx + 6, my + 6, fill="#E2E8F0", outline="")
            self.create_oval(mx - 3, my - 7, mx + 7, my + 5, fill=top_c, outline="")
