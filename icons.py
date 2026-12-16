"""Shared crisp vector provider icons for Token Meter (Claude, OpenAI, Google AI, generic)."""

from __future__ import annotations

import math
import tkinter as tk


def draw_provider_logo(
    canvas: tk.Canvas,
    logo_kind: str,
    color: str,
    bg: str,
    size: int = 16,
) -> None:
    """Draws a crisp vector logo scaled cleanly to `size x size` pixels."""
    canvas.config(bg=bg, width=size, height=size)
    canvas.delete("all")
    s = size / 16.0
    cx = 8.0 * s
    cy = 8.0 * s

    if logo_kind == "claude":
        for i in range(8):
            ang = math.radians(i * 45.0 + 15.0)
            r_out = (6.6 if i % 2 == 0 else 5.2) * s
            x2 = cx + math.cos(ang) * r_out
            y2 = cy + math.sin(ang) * r_out
            canvas.create_line(
                cx, cy, x2, y2, fill=color, width=max(1.2, 1.7 * s), capstyle="round"
            )
        r_c = 1.9 * s
        canvas.create_oval(cx - r_c, cy - r_c, cx + r_c, cy + r_c, fill=color, outline="")

    elif logo_kind in ("openai", "codex"):
        for i in range(6):
            ang = math.radians(i * 60.0)
            px = cx + math.cos(ang) * (3.1 * s)
            py = cy + math.sin(ang) * (3.1 * s)
            r_p = 2.9 * s
            canvas.create_oval(
                px - r_p, py - r_p, px + r_p, py + r_p, outline=color, width=max(1.0, 1.25 * s)
            )
        r_h = 1.7 * s
        canvas.create_oval(cx - r_h, cy - r_h, cx + r_h, cy + r_h, fill=bg, outline="")

    elif logo_kind in ("google", "gemini"):
        pts = [
            cx, 1.0 * s,
            cx + 2.1 * s, cy - 2.1 * s,
            15.0 * s, cy,
            cx + 2.1 * s, cy + 2.1 * s,
            cx, 15.0 * s,
            cx - 2.1 * s, cy + 2.1 * s,
            1.0 * s, cy,
            cx - 2.1 * s, cy - 2.1 * s,
        ]
        canvas.create_polygon(pts, fill=color, outline="", smooth=False)

    else:
        pts = []
        for i in range(6):
            ang = math.radians(i * 60.0 - 30.0)
            pts.extend([cx + math.cos(ang) * (6.0 * s), cy + math.sin(ang) * (6.0 * s)])
        canvas.create_polygon(pts, fill="", outline=color, width=max(1.2, 1.5 * s))
        r_c = 1.9 * s
        canvas.create_oval(cx - r_c, cy - r_c, cx + r_c, cy + r_c, fill=color, outline="")
