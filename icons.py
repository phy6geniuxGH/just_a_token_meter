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
    """Draws a crisp, symmetric vector logo scaled cleanly to `size x size` pixels."""
    canvas.config(bg=bg, width=size, height=size)
    canvas.delete("all")
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    r = (size - 2) / 2.0

    if logo_kind == "claude":
        # Crisp 8-ray symmetric starburst with alternating ray lengths
        for i in range(8):
            ang = math.radians(i * 45.0)
            r_out = r * (0.96 if i % 2 == 0 else 0.74)
            x2 = cx + math.cos(ang) * r_out
            y2 = cy + math.sin(ang) * r_out
            canvas.create_line(
                cx, cy, x2, y2, fill=color, width=max(1.4, size * 0.115), capstyle="round"
            )
        r_c = max(1.6, r * 0.30)
        canvas.create_oval(cx - r_c, cy - r_c, cx + r_c, cy + r_c, fill=color, outline="")

    elif logo_kind in ("openai", "codex"):
        # Clean symmetric 6-petal rosette knot with crisp inner hexagon core
        orbit = r * 0.44
        r_p = r * 0.42
        stroke = max(1.2, size * 0.085)
        for i in range(6):
            ang = math.radians(i * 60.0 - 90.0)
            px = cx + math.cos(ang) * orbit
            py = cy + math.sin(ang) * orbit
            canvas.create_oval(
                px - r_p, py - r_p, px + r_p, py + r_p, outline=color, width=stroke
            )
        r_h = max(1.6, r * 0.28)
        canvas.create_oval(cx - r_h, cy - r_h, cx + r_h, cy + r_h, fill=bg, outline=color, width=max(1.0, stroke * 0.8))

    elif logo_kind in ("google", "gemini"):
        # Sharp 4-point Gemini sparkle (slim waist so it never looks like a diamond)
        w = r * 0.28
        pts = [
            cx, cy - r,
            cx + w, cy - w,
            cx + r, cy,
            cx + w, cy + w,
            cx, cy + r,
            cx - w, cy + w,
            cx - r, cy,
            cx - w, cy - w,
        ]
        canvas.create_polygon(pts, fill=color, outline="", smooth=False)

    else:
        pts = []
        for i in range(6):
            ang = math.radians(i * 60.0 - 30.0)
            pts.extend([cx + math.cos(ang) * (r * 0.88), cy + math.sin(ang) * (r * 0.88)])
        canvas.create_polygon(pts, fill="", outline=color, width=max(1.2, size * 0.095))
        r_c = max(1.6, r * 0.28)
        canvas.create_oval(cx - r_c, cy - r_c, cx + r_c, cy + r_c, fill=color, outline="")
