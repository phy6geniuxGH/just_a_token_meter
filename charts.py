"""Data visualization widgets for Token Meter:
1. DailyStackedBarCard — stacked vertical bar OR line-with-faded-area plot
   (3D / 5D / 7D / 2W / 1M / 3M) with clickable day selection and icon-based provider share pills
2. ActivityHeatmapCard — GitHub-style contribution heatmap (3M / 6M / 9M / 1Y)
   with full-width default fill, horizontal scrolling, and icon-based provider toggles
"""

from __future__ import annotations

import tkinter as tk
from datetime import date, timedelta
from typing import Any

from collectors import AgentSummary, format_tokens
from icons import draw_provider_logo
from panels import RoundedPanelBg
from themes import ThemePalette, blend_hex, provider_color


DAILY_RANGES: tuple[tuple[str, int], ...] = (
    ("3D", 3),
    ("5D", 5),
    ("7D", 7),
    ("2W", 14),
    ("1M", 30),
    ("3M", 90),
)

HEATMAP_RANGES: tuple[tuple[str, int], ...] = (
    ("3M", 13),
    ("6M", 26),
    ("9M", 39),
    ("1Y", 53),
)


class DailyStackedBarCard(tk.Frame):
    """Daily token distribution chart supporting both Stacked Bar and Line+Area views."""

    def __init__(self, master: tk.Widget, palette: ThemePalette) -> None:
        super().__init__(
            master,
            bg=palette.bg_card,
            highlightthickness=0,
            padx=9,
            pady=4,
        )
        # Rounded panel fill + border behind the children (covers the padding too)
        self._panel = RoundedPanelBg(self, palette.bg_card, palette.card_border, palette.bg_root)
        self._palette = palette
        self._summaries: list[AgentSummary] = []
        self._range_key: str = "7D"
        self._range_days: int = 7
        self._chart_mode: str = "bar"  # "bar" or "area"
        self._filter_agent: str | None = None  # None = All
        self._days: list[date] = []
        self._selected_idx: int = 6
        self._bar_hitboxes: list[tuple[float, float, int]] = []

        # Header row 1: title + Bar/Area toggle + selected day total
        self.header = tk.Frame(self, bg=palette.bg_card)
        self.header.pack(fill="x")

        self.title_lbl = tk.Label(
            self.header,
            text="DAILY USAGE",
            bg=palette.bg_card,
            fg=palette.text_secondary,
            font=("Segoe UI Semibold", 8),
        )
        self.title_lbl.pack(side="left")

        self.mode_wrap = tk.Frame(self.header, bg=palette.bg_card)
        self.mode_wrap.pack(side="left", padx=(8, 0))
        self.mode_btns: dict[str, tk.Label] = {}
        for mkey, mlbl in (("bar", "Bar"), ("area", "Area")):
            b = tk.Label(
                self.mode_wrap,
                text=mlbl,
                bg=palette.bg_pill_active if mkey == self._chart_mode else palette.bg_pill,
                fg=palette.text_primary if mkey == self._chart_mode else palette.text_muted,
                font=("Segoe UI Semibold", 7),
                padx=5,
                pady=1,
                cursor="hand2",
            )
            b.bind("<Button-1>", lambda _e, m=mkey: self._set_chart_mode(m))
            b.pack(side="left", padx=(0, 2))
            self.mode_btns[mkey] = b

        self.all_filter_btn = tk.Label(
            self.mode_wrap,
            text="All",
            bg=palette.bg_pill_active,
            fg=palette.text_primary,
            font=("Segoe UI Semibold", 7),
            padx=5,
            pady=1,
            cursor="hand2",
        )
        self.all_filter_btn.bind("<Button-1>", lambda _e: self._set_provider_filter(None))
        self.all_filter_btn.pack(side="left", padx=(4, 0))

        self.day_total_lbl = tk.Label(
            self.header,
            text="",
            bg=palette.bg_card,
            fg=palette.text_primary,
            font=("Consolas", 8, "bold"),
        )
        self.day_total_lbl.pack(side="right")

        # Header row 2: range selector pills (3D | 5D | 7D | 2W | 1M | 3M)
        self.range_row = tk.Frame(self, bg=palette.bg_card)
        self.range_row.pack(fill="x", pady=(4, 2))
        self.range_btns: dict[str, tk.Label] = {}
        last_i = len(DAILY_RANGES) - 1
        for idx, (rkey, rdays) in enumerate(DAILY_RANGES):
            self.range_row.grid_columnconfigure(idx, weight=1, uniform="drng")
            pad_x = (0, 2) if idx == 0 else ((2, 0) if idx == last_i else 2)
            b = tk.Label(
                self.range_row,
                text=rkey,
                bg=palette.bg_pill_active if rkey == self._range_key else palette.bg_pill,
                fg=palette.text_primary if rkey == self._range_key else palette.text_muted,
                font=("Segoe UI Semibold", 7),
                padx=4,
                pady=1,
                cursor="hand2",
            )
            b.bind("<Button-1>", lambda _e, k=rkey, d=rdays: self._set_range(k, d))
            b.grid(row=0, column=idx, sticky="ew", padx=pad_x)
            self.range_btns[rkey] = b

        # Chart canvas
        self.canvas = tk.Canvas(
            self,
            height=76,
            bg=palette.bg_card,
            highlightthickness=0,
            cursor="hand2",
        )
        self.canvas.pack(fill="x", pady=(1, 2))
        self.canvas.bind("<Configure>", lambda _e: self._redraw())
        self.canvas.bind("<Button-1>", self._on_click)

        # Provider share pill grid (with icons — cached in-place to prevent flicker!)
        self.share_grid = tk.Frame(self, bg=palette.bg_card)
        self.share_grid.pack(fill="x")
        self._share_pills: dict[str, tuple[tk.Frame, tk.Canvas, tk.Label, tk.Label, str]] = {}
        self._share_empty_lbl: tk.Label | None = None

    def _set_chart_mode(self, mode: str) -> None:
        self._chart_mode = mode
        self._style_controls()
        self._redraw()

    def _set_provider_filter(self, agent: str | None) -> None:
        if agent is not None and self._filter_agent == agent:
            self._filter_agent = None
        else:
            self._filter_agent = agent
        self._style_controls()
        self._redraw()

    def _set_range(self, key: str, days: int) -> None:
        self._range_key = key
        self._range_days = days
        self._style_controls()
        today = date.today()
        self._days = [today - timedelta(days=days - 1 - i) for i in range(days)]
        self._selected_idx = len(self._days) - 1
        self._redraw()

    def _style_controls(self) -> None:
        p = self._palette
        for k, b in self.range_btns.items():
            active = k == self._range_key
            b.config(
                bg=p.bg_pill_active if active else p.bg_pill,
                fg=p.text_primary if active else p.text_muted,
            )
        for m, b in self.mode_btns.items():
            active = m == self._chart_mode
            b.config(
                bg=p.bg_pill_active if active else p.bg_pill,
                fg=p.text_primary if active else p.text_muted,
            )
        all_active = self._filter_agent is None
        self.all_filter_btn.config(
            bg=p.bg_pill_active if all_active else p.bg_pill,
            fg=p.text_primary if all_active else p.text_muted,
        )

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._panel.set_colors(fill=palette.bg_card, border=palette.card_border, outer=palette.bg_root)
        self.header.config(bg=palette.bg_card)
        self.title_lbl.config(bg=palette.bg_card, fg=palette.text_secondary)
        self.mode_wrap.config(bg=palette.bg_card)
        self.day_total_lbl.config(bg=palette.bg_card, fg=palette.text_primary)
        self.range_row.config(bg=palette.bg_card)
        self._style_controls()
        self.canvas.config(bg=palette.bg_card)
        self.share_grid.config(bg=palette.bg_card)
        self._redraw()

    def update_data(self, summaries: list[AgentSummary]) -> None:
        self._summaries = summaries
        today = date.today()
        prev_days_len = len(self._days)
        self._days = [today - timedelta(days=self._range_days - 1 - i) for i in range(self._range_days)]
        if prev_days_len != len(self._days) or not (0 <= self._selected_idx < len(self._days)):
            self._selected_idx = len(self._days) - 1
        self._redraw()

    def _on_click(self, event: tk.Event[Any]) -> None:
        for x0, x1, idx in self._bar_hitboxes:
            if x0 <= event.x <= x1:
                self._selected_idx = idx
                self._redraw()
                return

    def _render_share_pills(
        self, sel_label: str, sel_tot: int, stacks: list[tuple[AgentSummary, int]]
    ) -> None:
        p = self._palette

        if sel_tot <= 0 or not stacks:
            if self._share_pills:
                for child in self.share_grid.winfo_children():
                    child.destroy()
                self._share_pills.clear()
                self._share_empty_lbl = None
            if self._share_empty_lbl is None or not self._share_empty_lbl.winfo_exists():
                self._share_empty_lbl = tk.Label(
                    self.share_grid,
                    text=f"{sel_label}: No recorded CLI usage",
                    bg=p.bg_card,
                    fg=p.text_dim,
                    font=("Segoe UI", 8),
                    anchor="w",
                )
                self._share_empty_lbl.pack(fill="x")
            else:
                self._share_empty_lbl.config(
                    text=f"{sel_label}: No recorded CLI usage",
                    bg=p.bg_card,
                    fg=p.text_dim,
                )
            return

        if self._share_empty_lbl is not None:
            try:
                self._share_empty_lbl.destroy()
            except Exception:
                pass
            self._share_empty_lbl = None

        keys = tuple(s.agent for s, _ in stacks)
        if tuple(self._share_pills.keys()) != keys:
            for child in self.share_grid.winfo_children():
                child.destroy()
            self._share_pills.clear()

            cols = min(3, max(1, len(stacks)))
            for c_idx in range(cols):
                self.share_grid.grid_columnconfigure(c_idx, weight=1, uniform="shpill")

            for idx, (s, _v) in enumerate(stacks):
                r, col = divmod(idx, cols)
                pad_x = (0, 2) if col == 0 else ((2, 0) if col == cols - 1 else 2)
                pill = tk.Frame(
                    self.share_grid,
                    bg=p.bg_chip,
                    padx=6,
                    pady=3,
                    cursor="hand2",
                )
                pill.grid(row=r, column=col, sticky="ew", padx=pad_x, pady=1)

                icon = tk.Canvas(pill, width=16, height=16, bg=p.bg_chip, highlightthickness=0, cursor="hand2")
                icon.pack(side="left", padx=(0, 5))

                pct_lbl = tk.Label(
                    pill,
                    text="0%",
                    bg=p.bg_chip,
                    fg=p.text_primary,
                    font=("Consolas", 8, "bold"),
                    cursor="hand2",
                )
                pct_lbl.pack(side="left")

                tok_lbl = tk.Label(
                    pill,
                    text="0",
                    bg=p.bg_chip,
                    fg=p.text_muted,
                    font=("Consolas", 7),
                    cursor="hand2",
                )
                tok_lbl.pack(side="right")

                for w_item in (pill, icon, pct_lbl, tok_lbl):
                    w_item.bind("<Button-1>", lambda _e, a=s.agent: self._set_provider_filter(a))
                self._share_pills[s.agent] = (pill, icon, pct_lbl, tok_lbl, s.logo_kind)

        # Update existing pill widgets in-place (zero destroy/recreate flicker!)
        for s, v in stacks:
            entry = self._share_pills.get(s.agent)
            if not entry:
                continue
            pill, icon, pct_lbl, tok_lbl, logo_kind = entry
            pct = (v / sel_tot) * 100.0 if sel_tot > 0 else 0.0
            pcol = provider_color(s.agent, s.accent_color, p.colorblind)
            is_selected = self._filter_agent == s.agent
            is_dimmed = self._filter_agent is not None and not is_selected
            pill_bg = (
                blend_hex(p.bg_card, pcol, 0.28)
                if is_selected
                else (p.bg_chip_dim if is_dimmed else p.bg_chip)
            )
            pill.config(
                bg=pill_bg,
                highlightthickness=1 if is_selected else 0,
                highlightbackground=pcol,
            )
            icon_color = blend_hex(pill_bg, pcol, 0.45) if is_dimmed else pcol
            draw_provider_logo(icon, logo_kind, icon_color, pill_bg, size=16)
            pct_lbl.config(
                text=f"{pct:.0f}%",
                bg=pill_bg,
                fg=p.text_dim if is_dimmed else p.text_primary,
            )
            tok_lbl.config(
                text=format_tokens(v),
                bg=pill_bg,
                fg=p.text_dim if is_dimmed else p.text_muted,
            )

    def _draw_faded_area(
        self,
        c: tk.Canvas,
        points: list[tuple[float, float]],
        base_y: float,
        line_color: str,
        bg_color: str,
    ) -> None:
        """Draws a smooth multi-layer faded area under a polyline + crisp stroke."""
        if len(points) < 2:
            return
        # 5 stepped faded fill bands between curve and baseline
        bands = 5
        for b in range(bands):
            frac_top = b / float(bands)
            frac_bot = (b + 1) / float(bands)
            alpha = 0.34 * (1.0 - frac_top * 0.85)
            fill_c = blend_hex(bg_color, line_color, alpha)
            poly: list[float] = []
            for x, y in points:
                yt = y + (base_y - y) * frac_top
                poly.extend([x, yt])
            for x, y in reversed(points):
                yb = y + (base_y - y) * frac_bot
                poly.extend([x, yb])
            c.create_polygon(poly, fill=fill_c, outline="")

        # Crisp top line
        flat: list[float] = []
        for x, y in points:
            flat.extend([x, y])
        c.create_line(flat, fill=line_color, width=2.0, capstyle="round", joinstyle="round")

    def _redraw(self) -> None:
        p = self._palette
        c = self.canvas
        c.delete("all")
        self._bar_hitboxes.clear()

        if not self._days:
            return

        w = max(240, c.winfo_width())
        h = max(96, c.winfo_height())

        pad_l = 34
        pad_r = 8
        pad_t = 15
        pad_b = 24
        plot_w = max(10, w - pad_l - pad_r)
        plot_h = max(20, h - pad_t - pad_b)
        base_y = pad_t + plot_h

        active_summaries = (
            [s for s in self._summaries if s.agent == self._filter_agent]
            if self._filter_agent is not None
            else self._summaries
        )

        n = len(self._days)
        day_stacks: list[list[tuple[AgentSummary, int]]] = []
        day_totals: list[int] = []
        all_day_stacks: list[list[tuple[AgentSummary, int]]] = []
        all_day_totals: list[int] = []
        for d in self._days:
            dk = d.strftime("%Y-%m-%d")
            stack: list[tuple[AgentSummary, int]] = []
            tot = 0
            for s in active_summaries:
                v = int(s.daily_tokens.get(dk, 0))
                if v > 0:
                    stack.append((s, v))
                    tot += v
            day_stacks.append(stack)
            day_totals.append(tot)

            a_stack: list[tuple[AgentSummary, int]] = []
            a_tot = 0
            for s in self._summaries:
                v = int(s.daily_tokens.get(dk, 0))
                a_stack.append((s, v))
                a_tot += v
            all_day_stacks.append(a_stack)
            all_day_totals.append(a_tot)

        max_val = max(day_totals) if day_totals else 0
        scale_max = max(1, max_val)

        # Y-axis ticks & gridlines
        c.create_line(pad_l, base_y, w - pad_r, base_y, fill=p.bg_bar_track, width=1)
        c.create_line(
            pad_l,
            pad_t + plot_h * 0.5,
            w - pad_r,
            pad_t + plot_h * 0.5,
            fill=p.bg_chip_dim,
            dash=(2, 3),
        )
        c.create_text(pad_l - 4, base_y, text="0", anchor="e", fill=p.text_dim, font=("Consolas", 7))
        if max_val > 0:
            c.create_text(
                pad_l - 4,
                pad_t + plot_h * 0.5,
                text=format_tokens(max_val // 2),
                anchor="e",
                fill=p.text_dim,
                font=("Consolas", 7),
            )
            c.create_text(
                pad_l - 4,
                pad_t,
                text=format_tokens(max_val),
                anchor="e",
                fill=p.text_dim,
                font=("Consolas", 7),
            )

        col_w = plot_w / float(n)
        bar_w = max(2.0, min(28.0, col_w * (0.64 if n <= 14 else 0.78)))

        if n <= 7:
            x_step = 1
        elif n <= 14:
            x_step = 3
        elif n <= 30:
            x_step = 6
        else:
            x_step = 18

        # Build hitboxes & point coords
        xs: list[float] = []
        top_ys: list[float] = []
        for i in range(n):
            cx = pad_l + col_w * (i + 0.5)
            xs.append(cx)
            self._bar_hitboxes.append((pad_l + col_w * i, pad_l + col_w * (i + 1), i))
            tot = day_totals[i]
            y_val = base_y - (tot / scale_max) * plot_h if tot > 0 else float(base_y)
            top_ys.append(max(float(pad_t), y_val))

        if self._chart_mode == "area":
            pts = list(zip(xs, top_ys))
            area_color = (
                provider_color(active_summaries[0].agent, active_summaries[0].accent_color, p.colorblind)
                if len(active_summaries) == 1
                else p.accent
            )
            self._draw_faded_area(c, pts, float(base_y), area_color, p.bg_card)
            if len(active_summaries) > 1:
                for s in active_summaries:
                    s_pts = []
                    any_pos = False
                    for i, d in enumerate(self._days):
                        v = int(s.daily_tokens.get(d.strftime("%Y-%m-%d"), 0))
                        if v > 0:
                            any_pos = True
                        sy = base_y - (v / scale_max) * plot_h if v > 0 else float(base_y)
                        s_pts.append((xs[i], max(float(pad_t), sy)))
                    if any_pos and len(s_pts) >= 2:
                        flat = [coord for pt in s_pts for coord in pt]
                        pcol = provider_color(s.agent, s.accent_color, p.colorblind)
                        c.create_line(
                            flat,
                            fill=blend_hex(p.bg_card, pcol, 0.72),
                            width=1.2,
                            dash=(3, 2),
                        )
            # Vertical guide + point dots
            sel_x = xs[self._selected_idx]
            sel_y = top_ys[self._selected_idx]
            c.create_line(sel_x, pad_t, sel_x, base_y, fill=blend_hex(p.bg_card, p.accent, 0.45), dash=(2, 2))
            for i in range(n):
                is_sel = i == self._selected_idx
                if n <= 14 or is_sel:
                    r = 3.5 if is_sel else 2.2
                    c.create_oval(
                        xs[i] - r,
                        top_ys[i] - r,
                        xs[i] + r,
                        top_ys[i] + r,
                        fill=p.text_primary if is_sel else p.accent,
                        outline=p.accent,
                        width=1.2 if is_sel else 0,
                    )
                if (n <= 7 or is_sel) and day_totals[i] > 0:
                    c.create_text(
                        xs[i],
                        max(7.0, top_ys[i] - 8.0),
                        text=format_tokens(day_totals[i]),
                        fill=p.text_primary if is_sel else p.text_secondary,
                        font=("Consolas", 7, "bold" if is_sel else "normal"),
                    )
        else:
            # Stacked vertical bars
            for i in range(n):
                cx = xs[i]
                x0 = cx - bar_w / 2.0
                x1 = cx + bar_w / 2.0
                tot = day_totals[i]
                cur_y = float(base_y)
                if tot > 0:
                    for s, v in day_stacks[i]:
                        seg_h = (v / scale_max) * plot_h
                        if seg_h < 1.5:
                            seg_h = 1.5
                        y0 = max(float(pad_t), cur_y - seg_h)
                        pcol = provider_color(s.agent, s.accent_color, p.colorblind)
                        c.create_rectangle(x0, y0, x1, cur_y, fill=pcol, outline="")
                        cur_y = y0
                    if n <= 7 or i == self._selected_idx:
                        lbl_color = p.text_primary if i == self._selected_idx else p.text_secondary
                        c.create_text(
                            cx,
                            max(7.0, cur_y - 7.0),
                            text=format_tokens(tot),
                            fill=lbl_color,
                            font=("Consolas", 7, "bold" if i == self._selected_idx else "normal"),
                        )
                else:
                    c.create_rectangle(x0, base_y - 2, x1, base_y, fill=p.bg_bar_track, outline="")

        # X-axis date labels + ▲ selection marker
        sel_cx = xs[self._selected_idx]
        for i, d in enumerate(self._days):
            cx = xs[i]
            is_sel = i == self._selected_idx
            day_str = d.strftime("%b %d").replace(" 0", " ")
            if is_sel:
                c.create_polygon(
                    cx, base_y + 3, cx - 3.5, base_y + 8, cx + 3.5, base_y + 8,
                    fill=p.accent, outline="",
                )
                c.create_text(
                    max(pad_l + 16, min(w - pad_r - 16, cx)),
                    base_y + 16,
                    text=day_str,
                    fill=p.accent,
                    font=("Segoe UI Semibold", 7),
                )
            elif i % x_step == 0 or i == n - 1:
                if n <= 7 or abs(cx - sel_cx) > 36:
                    c.create_text(
                        cx,
                        base_y + 15,
                        text=day_str,
                        fill=p.text_muted,
                        font=("Segoe UI", 7),
                    )

        sel_day = self._days[self._selected_idx]
        sel_tot = day_totals[self._selected_idx]
        sel_label = sel_day.strftime("%b %d").replace(" 0", " ")
        self.day_total_lbl.config(text=f"{sel_label} · {format_tokens(sel_tot)}")
        self._render_share_pills(
            sel_label, all_day_totals[self._selected_idx], all_day_stacks[self._selected_idx]
        )


class ActivityHeatmapCard(tk.Frame):
    """GitHub-style contribution heatmap (3M / 6M / 9M / 1Y) with icon-based provider toggles."""

    def __init__(self, master: tk.Widget, palette: ThemePalette) -> None:
        super().__init__(
            master,
            bg=palette.bg_card,
            highlightthickness=0,
            padx=9,
            pady=4,
        )
        # Rounded panel fill + border behind the children (covers the padding too)
        self._panel = RoundedPanelBg(self, palette.bg_card, palette.card_border, palette.bg_root)
        self._palette = palette
        self._summaries: list[AgentSummary] = []
        self._filter_agent: str = "all"
        self._range_key: str = "6M"
        self._weeks: int = 26
        self._tile_meta: dict[int, tuple[str, int]] = {}
        self._hover_text: str = ""
        self._total_range: int = 0
        self._scroll_to_end_pending: bool = True

        # Header row 1: title + icon provider toggles (All | [Claude] | [OpenAI] | [Google])
        self.header = tk.Frame(self, bg=palette.bg_card)
        self.header.pack(fill="x")

        self.title_lbl = tk.Label(
            self.header,
            text="ACTIVITY",
            bg=palette.bg_card,
            fg=palette.text_secondary,
            font=("Segoe UI Semibold", 8),
        )
        self.title_lbl.pack(side="left")

        self.toggle_row = tk.Frame(self.header, bg=palette.bg_card)
        self.toggle_row.pack(side="right")

        self.toggle_all_btn = tk.Label(
            self.toggle_row,
            text="All",
            bg=palette.bg_pill_active,
            fg=palette.text_primary,
            font=("Segoe UI Semibold", 7),
            padx=6,
            pady=2,
            cursor="hand2",
        )
        self.toggle_all_btn.bind("<Button-1>", lambda _e: self._set_filter("all"))
        self.toggle_all_btn.pack(side="left", padx=(2, 0))

        self.icon_toggle_btns: dict[str, tuple[tk.Frame, tk.Canvas, str, str]] = {}
        for key, kind, color in (
            ("claude", "claude", "#E07A5F"),
            ("codex", "openai", "#10A37F"),
            ("gemini", "google", "#4C8BF5"),
        ):
            wrap = tk.Frame(
                self.toggle_row,
                bg=palette.bg_pill,
                padx=4,
                pady=2,
                cursor="hand2",
            )
            wrap.pack(side="left", padx=(3, 0))
            cv = tk.Canvas(wrap, width=15, height=15, bg=palette.bg_pill, highlightthickness=0, cursor="hand2")
            draw_provider_logo(cv, kind, color, palette.bg_pill, size=15)
            cv.pack()
            wrap.bind("<Button-1>", lambda _e, k=key: self._set_filter(k))
            cv.bind("<Button-1>", lambda _e, k=key: self._set_filter(k))
            self.icon_toggle_btns[key] = (wrap, cv, kind, color)

        # Header row 2: range selector pills (3M | 6M | 9M | 1Y)
        self.range_row = tk.Frame(self, bg=palette.bg_card)
        self.range_row.pack(fill="x", pady=(4, 2))
        self.range_btns: dict[str, tk.Label] = {}
        last_i = len(HEATMAP_RANGES) - 1
        for idx, (rkey, wks) in enumerate(HEATMAP_RANGES):
            self.range_row.grid_columnconfigure(idx, weight=1, uniform="hrng")
            pad_x = (0, 2) if idx == 0 else ((2, 0) if idx == last_i else 2)
            b = tk.Label(
                self.range_row,
                text=rkey,
                bg=palette.bg_pill_active if rkey == self._range_key else palette.bg_pill,
                fg=palette.text_primary if rkey == self._range_key else palette.text_muted,
                font=("Segoe UI Semibold", 7),
                padx=4,
                pady=1,
                cursor="hand2",
            )
            b.bind("<Button-1>", lambda _e, k=rkey, w=wks: self._set_range(k, w))
            b.grid(row=0, column=idx, sticky="ew", padx=pad_x)
            self.range_btns[rkey] = b

        # Scrollable heatmap container
        self.canvas_wrap = tk.Frame(self, bg=palette.bg_card)
        self.canvas_wrap.pack(fill="x", pady=(2, 1))

        self.canvas = tk.Canvas(
            self.canvas_wrap,
            height=88,
            bg=palette.bg_card,
            highlightthickness=0,
        )
        self.canvas.pack(fill="x")

        self.hbar = tk.Scrollbar(
            self.canvas_wrap,
            orient="horizontal",
            command=self.canvas.xview,
            width=10,
        )
        self.canvas.configure(xscrollcommand=self.hbar.set)

        self.canvas.bind("<Configure>", lambda _e: self._redraw())
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_move)
        self.canvas.bind("<Shift-MouseWheel>", self._on_mousewheel)

        # Footer row: hover/total info on left + Less [][][][] More legend on right
        self.footer = tk.Frame(self, bg=palette.bg_card)
        self.footer.pack(fill="x", pady=(2, 0))

        self.info_lbl = tk.Label(
            self.footer,
            text="",
            bg=palette.bg_card,
            fg=palette.text_muted,
            font=("Segoe UI", 7),
        )
        self.info_lbl.pack(side="left")

        self.legend_canvas = tk.Canvas(
            self.footer,
            width=102,
            height=12,
            bg=palette.bg_card,
            highlightthickness=0,
        )
        self.legend_canvas.pack(side="right")

    def _on_drag_start(self, event: tk.Event[Any]) -> None:
        self.canvas.scan_mark(event.x, 0)

    def _on_drag_move(self, event: tk.Event[Any]) -> None:
        self.canvas.scan_dragto(event.x, 0, gain=1)

    def _on_mousewheel(self, event: tk.Event[Any]) -> None:
        if self.hbar.winfo_ismapped():
            delta = -1 if event.delta > 0 else 1
            self.canvas.xview_scroll(delta * 2, "units")

    def _set_filter(self, agent: str) -> None:
        self._filter_agent = agent
        self._hover_text = ""
        self._style_buttons()
        self._redraw()

    def _set_range(self, key: str, weeks: int) -> None:
        self._range_key = key
        self._weeks = weeks
        self._hover_text = ""
        self._scroll_to_end_pending = True
        self._style_buttons()
        self._redraw()

    def _style_buttons(self) -> None:
        p = self._palette
        all_active = self._filter_agent == "all"
        self.toggle_all_btn.config(
            bg=p.bg_pill_active if all_active else p.bg_pill,
            fg=p.text_primary if all_active else p.text_muted,
        )
        for k, (wrap, cv, kind, color) in self.icon_toggle_btns.items():
            active = k == self._filter_agent
            bg = p.bg_pill_active if active else p.bg_pill
            pcol = provider_color(k, color, p.colorblind)
            wrap.config(bg=bg, highlightthickness=1 if active else 0, highlightbackground=pcol)
            draw_provider_logo(cv, kind, pcol if active else blend_hex(bg, pcol, 0.55), bg, size=15)

        for k, b in self.range_btns.items():
            active = k == self._range_key
            b.config(
                bg=p.bg_pill_active if active else p.bg_pill,
                fg=p.text_primary if active else p.text_muted,
            )

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._panel.set_colors(fill=palette.bg_card, border=palette.card_border, outer=palette.bg_root)
        self.header.config(bg=palette.bg_card)
        self.title_lbl.config(bg=palette.bg_card, fg=palette.text_secondary)
        self.toggle_row.config(bg=palette.bg_card)
        self.range_row.config(bg=palette.bg_card)
        self._style_buttons()
        self.canvas_wrap.config(bg=palette.bg_card)
        self.canvas.config(bg=palette.bg_card)
        self.footer.config(bg=palette.bg_card)
        self.info_lbl.config(bg=palette.bg_card, fg=palette.text_muted)
        self.legend_canvas.config(bg=palette.bg_card)
        self._redraw()

    def update_data(self, summaries: list[AgentSummary]) -> None:
        self._summaries = summaries
        self._redraw()

    def _ramp_colors(self) -> list[str]:
        p = self._palette
        base_empty = p.bg_chip_dim
        if p.colorblind:
            if self._filter_agent == "all":
                return [base_empty, "#1E4E79", "#2B8CBE", "#7BCCC4", "#F0E442"]
            peak = provider_color(self._filter_agent, "#56B4E9", True)
            return [
                base_empty,
                blend_hex(base_empty, peak, 0.32),
                blend_hex(base_empty, peak, 0.58),
                blend_hex(base_empty, peak, 0.82),
                peak,
            ]
        if self._filter_agent == "claude":
            peak = "#E07A5F"
        elif self._filter_agent == "gemini":
            peak = "#4C8BF5"
        elif self._filter_agent == "codex":
            peak = "#10A37F"
        else:
            peak = "#22C55E"
        return [
            base_empty,
            blend_hex(base_empty, peak, 0.30),
            blend_hex(base_empty, peak, 0.55),
            blend_hex(base_empty, peak, 0.80),
            peak,
        ]

    def _on_motion(self, event: tk.Event[Any]) -> None:
        cx = self.canvas.canvasx(event.x)
        cy = self.canvas.canvasy(event.y)
        items = self.canvas.find_overlapping(cx, cy, cx, cy)
        for item in items:
            if item in self._tile_meta:
                d_str, tok = self._tile_meta[item]
                self._hover_text = f"{d_str} · {format_tokens(tok)} tokens"
                self.info_lbl.config(text=self._hover_text, fg=self._palette.text_primary)
                return
        if self._hover_text:
            self._on_leave(None)

    def _on_leave(self, _event: tk.Event[Any] | None) -> None:
        self._hover_text = ""
        self.info_lbl.config(
            text=f"{self._range_key} total: {format_tokens(self._total_range)}",
            fg=self._palette.text_muted,
        )

    def _redraw(self) -> None:
        p = self._palette
        c = self.canvas
        c.delete("all")
        self._tile_meta.clear()

        daily: dict[str, int] = {}
        for s in self._summaries:
            if self._filter_agent != "all" and s.agent != self._filter_agent:
                continue
            for dk, v in s.daily_tokens.items():
                daily[dk] = daily.get(dk, 0) + v

        today = date.today()
        monday_this_week = today - timedelta(days=today.weekday())
        start_monday = monday_this_week - timedelta(weeks=self._weeks - 1)

        values: list[int] = []
        total_range = 0
        for wk in range(self._weeks):
            for dow in range(7):
                d = start_monday + timedelta(weeks=wk, days=dow)
                if d > today:
                    continue
                v = daily.get(d.strftime("%Y-%m-%d"), 0)
                total_range += v
                if v > 0:
                    values.append(v)
        self._total_range = total_range

        values.sort()
        if values:
            q1 = values[len(values) // 4]
            q2 = values[len(values) // 2]
            q3 = values[(len(values) * 3) // 4]
        else:
            q1 = q2 = q3 = 1

        ramp = self._ramp_colors()

        view_w = max(260, c.winfo_width())
        pad_l = 16
        pad_t = 15
        gap = 3

        # Always keep tiles strictly square (cell_x == cell_y)!
        # 6M (26w) fits full width as crisp ~10x10 squares; 3M uses 13x13 squares; 9M/1Y scroll cleanly
        if self._range_key == "6M":
            cell = max(8.0, min(14.0, (view_w - pad_l - 2 - gap * (self._weeks - 1)) / self._weeks))
        elif self._range_key == "3M":
            cell = min(13.0, max(10.0, (view_w - pad_l - 2 - gap * (self._weeks - 1)) / self._weeks))
        else:
            cell = 11.0

        cell_x = cell
        cell_y = cell

        step_x = cell_x + gap
        step_y = cell_y + gap
        total_w = int(pad_l + self._weeks * step_x)
        total_h = int(pad_t + 7 * step_y + 2)
        c.config(height=total_h, scrollregion=(0, 0, max(view_w, total_w), total_h))

        if total_w > view_w + 2:
            if not self.hbar.winfo_ismapped():
                self.hbar.pack(fill="x", pady=(2, 0))
            if self._scroll_to_end_pending:
                c.xview_moveto(1.0)
                self._scroll_to_end_pending = False
        else:
            if self.hbar.winfo_ismapped():
                self.hbar.pack_forget()
            c.xview_moveto(0.0)
            self._scroll_to_end_pending = False

        for dow, label in ((0, "M"), (2, "W"), (4, "F")):
            cy = pad_t + dow * step_y + cell_y / 2.0
            c.create_text(pad_l - 4, cy, text=label, anchor="e", fill=p.text_dim, font=("Segoe UI", 6))

        last_month = -1
        for wk in range(self._weeks):
            col_date = start_monday + timedelta(weeks=wk)
            if col_date.month != last_month:
                last_month = col_date.month
                cx = pad_l + wk * step_x
                c.create_text(
                    cx,
                    6,
                    text=col_date.strftime("%b"),
                    anchor="w",
                    fill=p.text_muted,
                    font=("Segoe UI", 7),
                )

            for dow in range(7):
                d = start_monday + timedelta(weeks=wk, days=dow)
                if d > today:
                    continue
                v = daily.get(d.strftime("%Y-%m-%d"), 0)
                if v <= 0:
                    lvl = 0
                elif v <= q1:
                    lvl = 1
                elif v <= q2:
                    lvl = 2
                elif v <= q3:
                    lvl = 3
                else:
                    lvl = 4

                x0 = pad_l + wk * step_x
                y0 = pad_t + dow * step_y
                rect_id = c.create_rectangle(
                    x0, y0, x0 + cell_x, y0 + cell_y, fill=ramp[lvl], outline=""
                )
                self._tile_meta[rect_id] = (d.strftime("%b %d, %Y").replace(" 0", " "), v)

        lc = self.legend_canvas
        lc.delete("all")
        lc.create_text(2, 6, text="Less", anchor="w", fill=p.text_dim, font=("Segoe UI", 6))
        lx = 26
        for col in ramp:
            lc.create_rectangle(lx, 2, lx + 8, 10, fill=col, outline="")
            lx += 10
        lc.create_text(lx + 2, 6, text="More", anchor="w", fill=p.text_dim, font=("Segoe UI", 6))

        if not self._hover_text:
            self.info_lbl.config(
                text=f"{self._range_key} total: {format_tokens(self._total_range)}",
                fg=self._palette.text_muted,
            )
