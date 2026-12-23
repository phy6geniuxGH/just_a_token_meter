"""Lightweight always-on-top desktop Token Meter widget for Claude, Codex, and Google AI Pro CLIs.

Features:
- Near-real-time 3-second polling (configurable: 2s / 3s / 5s / 10s)
- Separate 5-hour and Weekly (7d) available-token fuel gauges with reset clock & countdown
- Per-model subscription breakdown (Opus/Sonnet/Haiku, Astra/Sol/Terra/Luna,
  Neon/Carbon/Hydrogen/Pro/Flash/Opus/Sonnet)
- 5 Theme Modes: Single Color, Gradient (directional), 4-Season Set, Animated (looped),
  and Interactive (hover glow + click pulse)
- Compact 1-row pill mode, drag-to-move, opacity toggle, always-on-top pin, hover tooltips
"""

from __future__ import annotations

import ctypes
import json
import logging
import logging.handlers
import math
import os
import pathlib
import queue
import sys
import threading
import time
import tkinter as tk
import urllib.request
import webbrowser
from datetime import datetime
from tkinter import colorchooser
from typing import Any

from backgrounds import ScenicBackdropCanvas
from charts import ActivityHeatmapCard, DailyStackedBarCard
from collectors import (
    DEFAULT_CUSTOM_LIMITS,
    RESET_IDLE_TEXT,
    TIMEFRAME_LABELS,
    TIMEFRAMES,
    AgentSummary,
    UsageCollector,
    format_relative_time,
    format_reset_countdown,
    format_reset_time_and_eta,
    format_tokens,
    is_5h_idle,
    should_auto_sync_cli,
)
from icons import draw_provider_logo
from panels import (
    PANEL_BORDER_W,
    PANEL_RADIUS,
    SUB_PANEL_BORDER_W,
    SUB_PANEL_RADIUS,
    RoundedPanelBg,
)
from status_logic import (  # noqa: F401 - re-exported for compatibility
    _join_names,
    _parse_version_tuple,
    claude_poll_notice,
    compute_burn_eta_minutes,
    compute_mascot_eye_mood,
    compute_quota_status_message,
    compute_weekly_pace_guardrail,
    dock_edge_for,
    docked_position,
    peek_geometry,
    REFRESH_IDLE_TOOLTIP,
    REFRESH_MIN_SPIN_SECS,
    REFRESH_SPINNER_FRAMES,
    REFRESH_TIMEOUT_SECS,
    format_eta_mins,
    format_manual_refresh_result,
    is_recently_refreshed_5h,
    select_best_provider,
)
from tray import SystemTrayIcon
from themes import (
    ANIMATION_STYLE_LABELS,
    ANIMATION_STYLES,
    BACKGROUND_SCENE_LABELS,
    BACKGROUND_SCENES,
    COLORBLIND_WARN_AMBER,
    COLORBLIND_WARN_RED,
    GRADIENT_DIR_LABELS,
    GRADIENT_DIRECTIONS,
    GRADIENT_PRESETS,
    SEASON_PALETTES,
    SINGLE_SWATCHES,
    THEME_MODE_LABELS,
    THEME_MODES,
    ThemePalette,
    blend_hex,
    default_theme_config,
    ensure_contrast,
    hex_to_rgb,
    pick_readable_fg,
    provider_color,
    resolve_palette,
    sample_directional_t,
)

# Enable crisp HiDPI rendering on Windows
if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


APP_DIR = pathlib.Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
APP_VERSION = "0.1.15.5"
RELEASES_API_URL = "https://api.github.com/repos/phy6geniuxGH/just_a_token_meter/releases/latest"
RELEASES_PAGE_URL = "https://github.com/phy6geniuxGH/just_a_token_meter/releases/latest"
ISSUES_CHOOSE_URL = "https://github.com/phy6geniuxGH/just_a_token_meter/issues/new/choose"


def check_latest_release() -> tuple[str | None, str | None]:
    """Opt-in read-only check against GitHub public Releases API. Returns (tag, html_url)."""
    try:
        req = urllib.request.Request(
            RELEASES_API_URL,
            headers={"Accept": "application/vnd.github+json", "User-Agent": f"JustATokenMeter/{APP_VERSION}"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if isinstance(data, dict):
            tag = str(data.get("tag_name") or "").strip()
            url = str(data.get("html_url") or RELEASES_PAGE_URL).strip()
            if tag:
                return tag, url
    except Exception:
        pass
    return None, None

LIVE_DOT_ON = "#22C55E"
WARN_AMBER = "#F59E0B"
WARN_RED = "#EF4444"
WARN_RED_DIM = "#7F1D1D"
COLORBLIND_WARN_RED_DIM = "#6E2C00"


OPACITY_STEPS = (0.96, 0.88, 0.76)
REFRESH_OPTIONS_MS = (2000, 3000, 5000, 10000)
ANIM_TICK_MS = 85


def apply_window_rounding(
    win: tk.Tk | tk.Toplevel, small: bool = False, border_hex: str | None = None
) -> None:
    """Applies smooth hardware-antialiased rounded corners and native border tint on Windows 11."""
    if sys.platform != "win32":
        return
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33; DWMWCP_ROUND = 2 (~8px), DWMWCP_ROUNDSMALL = 3 (~4px)
        pref = ctypes.c_int(3 if small else 2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(33),
            ctypes.byref(pref),
            ctypes.sizeof(pref),
        )
        if border_hex:
            r, g, b = hex_to_rgb(border_hex)
            colorref = ctypes.c_uint((b << 16) | (g << 8) | r)
            # DWMWA_BORDER_COLOR = 34
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(34),
                ctypes.byref(colorref),
                ctypes.sizeof(colorref),
            )
    except Exception:
        pass


def apply_concentric_round_rgn(widget: tk.Widget, radius: int = 5) -> None:
    """Applies a concentric rounded corner clip region (Win32) to inner cards/panels (cached by size)."""
    if sys.platform != "win32":
        return
    try:
        w = widget.winfo_width()
        h = widget.winfo_height()
        if w < radius * 2 + 2 or h < radius * 2 + 2:
            return
        key = (w, h, radius)
        if getattr(widget, "_last_round_rgn", None) == key:
            return
        hwnd = widget.winfo_id()
        d = radius * 2
        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, d, d)
        if rgn:
            ctypes.windll.user32.SetWindowRgn(ctypes.c_void_p(hwnd), ctypes.c_void_p(rgn), True)
            setattr(widget, "_last_round_rgn", key)
    except Exception:
        pass


def load_config() -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "x": None,
        "y": None,
        "window_width": 392,
        "timeframe": "5h",
        "always_on_top": True,
        "compact": False,
        "show_models": True,
        "show_charts": True,
        "bar_mode": "left",
        "dashboard_style": "limits",
        "notify_on_refresh": False,
        "edge_peek": False,
        "opacity_idx": 0,
        "refresh_ms": 3000,
        "custom_limits": {
            "claude": dict(DEFAULT_CUSTOM_LIMITS["claude"]),
            "gemini": dict(DEFAULT_CUSTOM_LIMITS["gemini"]),
        },
        "limits_initialized": True,
        "limits_version": 2,
        "live_cli_sync": False,
        "claude_usage_poll": False,
        "openai_usage_poll": False,
        "check_updates": False,
        "hidden_providers": [],
        "theme": default_theme_config(),
    }
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if not data.get("limits_initialized"):
                    cl = data.get("custom_limits")
                    if isinstance(cl, dict):
                        all_zero = all(
                            int((v or {}).get("5h_tokens") or 0) == 0
                            and int((v or {}).get("7d_tokens") or 0) == 0
                            for v in cl.values()
                            if isinstance(v, dict)
                        )
                        if all_zero:
                            data.pop("custom_limits", None)
                    data["limits_initialized"] = True
                if int(data.get("limits_version") or 1) < 2:
                    cl = data.get("custom_limits")
                    if isinstance(cl, dict):
                        for k in ("claude", "gemini"):
                            cur = cl.get(k)
                            if (
                                isinstance(cur, dict)
                                and int(cur.get("5h_tokens") or 0) == 50_000_000
                                and int(cur.get("7d_tokens") or 0) == 500_000_000
                            ):
                                cl[k] = dict(DEFAULT_CUSTOM_LIMITS[k])
                    data["limits_version"] = 2
                if isinstance(data.get("theme"), dict):
                    merged_theme = default_theme_config()
                    merged_theme.update(data["theme"])
                    data["theme"] = merged_theme
                defaults.update(data)
    except Exception as exc:  # noqa: BLE001 - a broken config falls back to defaults
        log.warning("could not read %s, using defaults: %s", CONFIG_PATH, exc)
    if defaults["timeframe"] not in TIMEFRAMES:
        defaults["timeframe"] = "5h"
    if not isinstance(defaults["opacity_idx"], int) or not (
        0 <= defaults["opacity_idx"] < len(OPACITY_STEPS)
    ):
        defaults["opacity_idx"] = 0
    if defaults["refresh_ms"] not in REFRESH_OPTIONS_MS:
        defaults["refresh_ms"] = 3000
    return defaults


def platform_cursor(kind: str) -> str:
    """Returns a valid Tk cursor name across Windows, macOS, and Linux X11."""
    if sys.platform == "win32":
        return {
            "n": "size_ns",
            "s": "size_ns",
            "e": "size_we",
            "w": "size_we",
            "nw": "size_nw_se",
            "se": "size_nw_se",
            "ne": "size_ne_sw",
            "sw": "size_ne_sw",
        }.get(kind, "arrow")
    return {
        "n": "sb_v_double_arrow",
        "s": "sb_v_double_arrow",
        "e": "sb_h_double_arrow",
        "w": "sb_h_double_arrow",
        "nw": "top_left_corner",
        "ne": "top_right_corner",
        "sw": "bottom_left_corner",
        "se": "bottom_right_corner",
    }.get(kind, "arrow")


def get_work_area(
    root: tk.Tk | tk.Toplevel, point: tuple[int, int] | None = None
) -> tuple[int, int, int, int]:
    """Returns usable work area (left, top, right, bottom) of the monitor containing `point` or `root`."""
    if point is not None:
        px, py = int(point[0]), int(point[1])
    else:
        try:
            px = int(root.winfo_x() + max(1, root.winfo_width()) // 2)
            py = int(root.winfo_y() + max(1, root.winfo_height()) // 2)
        except Exception:
            px, py = 0, 0

    if sys.platform == "win32":
        try:
            from ctypes import wintypes

            class POINT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            class RECT(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            class MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", RECT),
                    ("rcWork", RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            user32 = ctypes.windll.user32
            user32.MonitorFromPoint.argtypes = [POINT, wintypes.DWORD]
            user32.MonitorFromPoint.restype = wintypes.HMONITOR
            user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
            user32.GetMonitorInfoW.restype = wintypes.BOOL

            # MONITOR_DEFAULTTONEAREST = 2
            hmon = user32.MonitorFromPoint(POINT(px, py), 2)
            if hmon:
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    return (
                        int(mi.rcWork.left),
                        int(mi.rcWork.top),
                        int(mi.rcWork.right),
                        int(mi.rcWork.bottom),
                    )
        except Exception:
            pass

    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    # On macOS/Linux multi-monitor setups, avoid snapping coordinates outside primary monitor
    if px < 0 or px >= sw or py < 0 or py >= sh:
        vx = (px // max(1, sw)) * sw
        vy = (py // max(1, sh)) * sh
        return (vx, vy, vx + sw, vy + sh - 48)
    return (0, 0, sw, sh - 48)


LOG_PATH = APP_DIR / "token_meter.log"
log = logging.getLogger("token_meter")


def setup_logging() -> None:
    """Writes warnings and errors (previously swallowed) to token_meter.log (max ~512 KB)."""
    try:
        handler = logging.handlers.RotatingFileHandler(
            LOG_PATH, maxBytes=256 * 1024, backupCount=1, encoding="utf-8"
        )
    except OSError:
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("token_meter")
    root.addHandler(handler)
    root.setLevel(logging.WARNING)


def save_config(cfg: dict[str, Any]) -> None:
    """Saves config atomically: a crash mid-write can no longer leave a truncated config.json."""
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    try:
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
    except Exception as exc:  # noqa: BLE001 - settings save must never crash the widget
        log.warning("could not save %s: %s", CONFIG_PATH, exc)


class HoverTooltip:
    """Lightweight dark tooltip that appears on hover above/below a widget."""

    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = 280) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None

        widget.bind("<Enter>", self._on_enter, add="+")
        widget.bind("<Leave>", self._on_leave, add="+")
        widget.bind("<ButtonPress>", self._on_leave, add="+")

    def _on_enter(self, _event: tk.Event[Any]) -> None:
        self._cancel()
        self._after_id = self.widget.after(self.delay_ms, self._show)

    def _on_leave(self, _event: tk.Event[Any]) -> None:
        self._cancel()
        self._hide()

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self) -> None:
        if self._tip_win is not None or not self.text:
            return
        try:
            x = self.widget.winfo_rootx()
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            tw = tk.Toplevel(self.widget)
            tw.wm_overrideredirect(True)
            tw.attributes("-topmost", True)
            tw.configure(bg="#334155")

            lbl = tk.Label(
                tw,
                text=self.text,
                bg="#1E2534",
                fg="#F1F5F9",
                font=("Segoe UI", 8),
                padx=8,
                pady=4,
                justify="left",
            )
            lbl.pack(padx=1, pady=1)

            tw.update_idletasks()
            wl, wt, wr, wb = get_work_area(tw, point=(x, self.widget.winfo_rooty()))
            tw_w = tw.winfo_reqwidth()
            tw_h = tw.winfo_reqheight()
            if x + tw_w > wr - 8:
                x = max(wl + 8, wr - tw_w - 8)
            elif x < wl + 8:
                x = wl + 8
            if y + tw_h > wb - 8:
                y = max(wt + 8, self.widget.winfo_rooty() - tw_h - 6)
            elif y < wt + 8:
                y = wt + 8
            tw.geometry(f"+{x}+{y}")
            self._tip_win = tw
        except Exception:
            self._hide()

    def _hide(self) -> None:
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except Exception:
                pass
            self._tip_win = None


APP_ICON_ICO = APP_DIR / "assets" / "token_meter.ico"
APP_ICON_PNG = APP_DIR / "assets" / "token_meter.png"


def apply_app_icon(root: tk.Tk) -> None:
    """Sets the Token Meter icon for the window, taskbar and every later dialog (best effort)."""
    try:
        if sys.platform.startswith("win") and APP_ICON_ICO.exists():
            root.iconbitmap(default=str(APP_ICON_ICO))
        elif APP_ICON_PNG.exists():
            img = tk.PhotoImage(file=str(APP_ICON_PNG))
            root.iconphoto(True, img)
            root._token_meter_icon = img  # type: ignore[attr-defined]  # keep a reference
    except Exception:
        log.debug("app icon not applied", exc_info=True)


def attach_tooltip(widget: tk.Widget, text: str) -> HoverTooltip:
    return HoverTooltip(widget, text)


class WindowBarRow(tk.Frame):
    """Single horizontal limit/usage meter row supporting Classic & modern Limits dashboard styles."""

    def __init__(
        self,
        master: tk.Widget,
        label: str,
        accent: str,
        palette: ThemePalette,
        window_secs: float = 18000.0,
        bar_mode: str = "left",
        dashboard_style: str = "limits",
        on_toggle_bar_mode: Any = None,
    ) -> None:
        super().__init__(master, bg=palette.bg_card)
        self.label_short = label
        self.label_long = "5-hour" if label == "5h" else ("Weekly" if label == "Wk" else label)
        self.window_secs = max(60.0, float(window_secs))
        self.accent = accent
        self._palette = palette
        self._bar_mode = bar_mode if bar_mode in ("left", "used") else "left"
        self._dashboard_style = dashboard_style if dashboard_style in ("classic", "limits") else "limits"
        self._on_toggle_bar_mode = on_toggle_bar_mode

        self._ratio = 0.0
        self._avail_pct: float | None = None
        self._tokens: int = 0
        self._share_denom: int = 0
        self._is_live: bool = False
        self._resets_at: float | None = None
        self._reset_idle = False
        self._burn_eta_mins: float | None = None
        self._weekly_guard_pct: float | None = None
        self._warn_color: str | None = None
        self._is_critical: bool = False
        self._flash_color: str | None = None
        self._row_bg = palette.bg_card
        self._sub_bg = blend_hex(palette.bg_root, palette.bg_card, 0.45)
        self._grad_y = 0.5

        # --- Classic compact 1-line row ---
        self.classic_frame = tk.Frame(self, bg=palette.bg_card)
        self.classic_frame.grid_columnconfigure(1, weight=1)

        self.tag_lbl = tk.Label(
            self.classic_frame,
            text=label,
            width=3,
            anchor="w",
            bg=palette.bg_card,
            fg=palette.text_muted,
            font=("Segoe UI Semibold", 8),
        )
        self.tag_lbl.grid(row=0, column=0, sticky="w")

        self.canvas = tk.Canvas(
            self.classic_frame,
            width=60,
            height=6,
            bg=palette.bg_bar_track,
            highlightthickness=0,
        )
        self.canvas.grid(row=0, column=1, sticky="ew", padx=(4, 8), pady=3)
        self.canvas.bind("<Configure>", self._redraw)

        self.val_lbl = tk.Label(
            self.classic_frame,
            text="0",
            anchor="e",
            bg=palette.bg_card,
            fg=palette.text_secondary,
            font=("Consolas", 8),
            cursor="hand2",
        )
        self.val_lbl.grid(row=0, column=2, sticky="e")
        self.val_lbl.bind("<Button-1>", self._handle_mode_click)
        attach_tooltip(self.val_lbl, "Click to switch between % left and % used")

        # --- Modern Limits dashboard sub-card ---
        self.limits_frame = tk.Frame(
            self,
            bg=self._sub_bg,
            highlightthickness=0,
            padx=8,
            pady=5,
        )
        self.limits_frame.grid_columnconfigure(1, weight=1)
        # Rounded sub-card (fill + border drawn behind the children, including the padding)
        self._lim_panel = RoundedPanelBg(
            self.limits_frame,
            self._sub_bg,
            palette.card_border,
            self._row_bg,
            SUB_PANEL_RADIUS,
            SUB_PANEL_BORDER_W,
        )

        self.lim_left = tk.Frame(self.limits_frame, bg=self._sub_bg, width=96, height=38)
        self.lim_left.grid(row=0, column=0, sticky="nsw", padx=(0, 8))
        self.lim_left.pack_propagate(False)

        self.lim_title_lbl = tk.Label(
            self.lim_left,
            text=self.label_long,
            anchor="w",
            bg=self._sub_bg,
            fg=palette.text_secondary,
            font=("Segoe UI", 8),
        )
        self.lim_title_lbl.pack(anchor="w")

        self.lim_pct_row = tk.Frame(self.lim_left, bg=self._sub_bg, cursor="hand2")
        self.lim_pct_row.pack(anchor="w", fill="x")
        self.lim_pct_lbl = tk.Label(
            self.lim_pct_row,
            text="—",
            anchor="w",
            bg=self._sub_bg,
            fg=palette.text_primary,
            font=("Segoe UI", 12, "bold"),
            cursor="hand2",
        )
        self.lim_pct_lbl.pack(side="left")
        self.lim_mode_lbl = tk.Label(
            self.lim_pct_row,
            text=" left",
            anchor="sw",
            bg=self._sub_bg,
            fg=palette.text_muted,
            font=("Segoe UI", 8),
            cursor="hand2",
        )
        self.lim_mode_lbl.pack(side="left", pady=(3, 0))
        for w in (self.lim_pct_row, self.lim_pct_lbl, self.lim_mode_lbl):
            w.bind("<Button-1>", self._handle_mode_click)
            attach_tooltip(w, "Click to switch between % left and % used")

        self.lim_canvas = tk.Canvas(
            self.limits_frame,
            width=120,
            height=22,
            bg=self._sub_bg,
            highlightthickness=0,
        )
        self.lim_canvas.grid(row=0, column=1, sticky="ew", pady=(4, 0))
        self.lim_canvas.bind("<Configure>", self._redraw)
        self._bar_tip = attach_tooltip(self.lim_canvas, f"{self.label_long} quota meter")
        self._classic_tip = attach_tooltip(self.canvas, f"{self.label_long} quota meter")

        self._apply_style_layout()

    def _handle_mode_click(self, _event: tk.Event[Any]) -> None:
        if self._on_toggle_bar_mode:
            self._on_toggle_bar_mode()

    def _apply_style_layout(self) -> None:
        if self._dashboard_style == "limits":
            self.classic_frame.pack_forget()
            if not self.limits_frame.winfo_ismapped():
                self.limits_frame.pack(fill="x", pady=1)
        else:
            self.limits_frame.pack_forget()
            if not self.classic_frame.winfo_ismapped():
                self.classic_frame.pack(fill="x")

    def set_display_options(self, bar_mode: str, dashboard_style: str) -> None:
        self._bar_mode = bar_mode if bar_mode in ("left", "used") else "left"
        self._dashboard_style = dashboard_style if dashboard_style in ("classic", "limits") else "limits"
        self._apply_style_layout()
        self.update_bar(
            tokens=self._tokens,
            share_denominator=self._share_denom,
            avail_pct=self._avail_pct,
            is_live=self._is_live,
            resets_at=self._resets_at,
            reset_idle=self._reset_idle,
        )

    def apply_theme(
        self, palette: ThemePalette, row_bg: str, grad_y: float = 0.5, accent_override: str | None = None
    ) -> None:
        self._palette = palette
        if accent_override:
            self.accent = accent_override
        self._row_bg = row_bg
        self._sub_bg = blend_hex(palette.bg_root, row_bg, 0.35)
        self._grad_y = grad_y
        self.config(bg=row_bg)
        self.classic_frame.config(bg=row_bg)
        self.tag_lbl.config(bg=row_bg, fg=palette.text_muted)
        self.canvas.config(bg=palette.bg_bar_track)
        if self._warn_color:
            self.val_lbl.config(bg=row_bg, fg=self._warn_color)
        else:
            self.val_lbl.config(bg=row_bg, fg=palette.text_primary)

        self._lim_panel.set_colors(fill=self._sub_bg, border=palette.card_border, outer=row_bg)
        self.lim_left.config(bg=self._sub_bg)
        self.lim_title_lbl.config(bg=self._sub_bg, fg=palette.text_secondary)
        self.lim_pct_row.config(bg=self._sub_bg)
        self.lim_pct_lbl.config(
            bg=self._sub_bg,
            fg=self._warn_color if self._warn_color else palette.text_primary,
        )
        self.lim_mode_lbl.config(bg=self._sub_bg, fg=palette.text_muted)
        self.lim_canvas.config(bg=self._sub_bg)
        self._redraw()

    def set_interactive_tint(self, row_bg: str, border_col: str) -> None:
        """Lightweight border/bg tint for Interactive hover/pulse (zero canvas teardown or re-layout)."""
        if row_bg != self._row_bg:
            self._row_bg = row_bg
            self.config(bg=row_bg)
            self.classic_frame.config(bg=row_bg)
            self.tag_lbl.config(bg=row_bg)
            self.val_lbl.config(bg=row_bg)
        self._lim_panel.set_colors(border=border_col, outer=row_bg)

    def set_flash_color(self, color: str) -> None:
        if not self._is_critical:
            return
        self._flash_color = color
        self.val_lbl.config(fg=color)
        self.lim_pct_lbl.config(fg=color)
        self._redraw()

    def _compute_pace_fraction(self) -> float | None:
        if self._resets_at is None:
            return None
        rem = self._resets_at - time.time()
        if rem < 0 or rem > self.window_secs * 1.15:
            return None
        left_frac = max(0.0, min(1.0, rem / self.window_secs))
        return left_frac if self._bar_mode == "left" else (1.0 - left_frac)

    def _draw_rounded_rect(
        self, c: tk.Canvas, x0: float, y0: float, x1: float, y1: float, r: float, fill: str, outline: str = ""
    ) -> None:
        if x1 - x0 <= 1 or y1 - y0 <= 1:
            return
        r = max(0.0, min(r, (x1 - x0) * 0.5, (y1 - y0) * 0.5))
        if r < 1.0:
            c.create_rectangle(x0, y0, x1, y1, fill=fill, outline=outline)
            return
        pts = [
            x0 + r, y0,
            x1 - r, y0,
            x1, y0,
            x1, y0 + r,
            x1, y1 - r,
            x1, y1,
            x1 - r, y1,
            x0 + r, y1,
            x0, y1,
            x0, y1 - r,
            x0, y0 + r,
            x0, y0,
        ]
        c.create_polygon(pts, smooth=True, fill=fill, outline=outline)

    def _redraw(self, _event: tk.Event[Any] | None = None) -> None:
        if self._dashboard_style == "limits":
            self._redraw_limits()
        else:
            self._redraw_classic()

    def _redraw_classic(self) -> None:
        w = max(1, self.canvas.winfo_width())
        fill_w = int(w * self._ratio)
        if self._ratio > 0 and fill_w < 3:
            fill_w = 3
        self.canvas.delete("all")

        if fill_w > 0:
            active_warn = (self._flash_color or self._warn_color) if self._is_critical else self._warn_color
            if active_warn:
                self.canvas.create_rectangle(0, 0, fill_w, 6, fill=active_warn, outline="")
            elif self._palette.use_gradient:
                steps = min(20, max(4, fill_w // 8))
                seg_w = fill_w / steps
                for i in range(steps):
                    x0 = int(i * seg_w)
                    x1 = int((i + 1) * seg_w) + 1
                    nx = (i + 0.5) / steps
                    t = sample_directional_t(self._palette.gradient_dir, nx, self._grad_y)
                    c = blend_hex(self._palette.accent, self._palette.accent2, t)
                    self.canvas.create_rectangle(x0, 0, min(fill_w, x1), 6, fill=c, outline="")
            else:
                self.canvas.create_rectangle(0, 0, fill_w, 6, fill=self.accent, outline="")

        if w >= 20:
            tick_col = blend_hex(self._palette.bg_bar_track, "#FFFFFF", 0.45)
            ticks = (0.20, 0.50) if self._bar_mode == "left" else (0.50, 0.80)
            for frac in ticks:
                tx = max(1, min(w - 2, int(round(w * frac))))
                self.canvas.create_line(tx, 0, tx, 6, fill=tick_col, width=1)

    def _redraw_limits(self) -> None:
        c = self.lim_canvas
        w = max(24, c.winfo_width())
        h = 22
        y0, y1 = 2, h - 2
        c.delete("all")

        track_bg = blend_hex(self._palette.bg_root, self._palette.bg_bar_track, 0.55)
        hatch_col = blend_hex(track_bg, "#FFFFFF", 0.11)
        self._draw_rounded_rect(c, 0, y0, w, y1, 4, fill=track_bg)

        # Diagonal hatched stripes across unfilled track (signature Limits look)
        step = 6
        bar_h = y1 - y0
        for sx in range(-bar_h, w + bar_h, step):
            x_a = max(2, sx)
            x_b = min(w - 2, sx + bar_h)
            if x_b > x_a:
                ya = y1 - (x_a - sx)
                yb = y1 - (x_b - sx)
                c.create_line(x_a, ya, x_b, yb, fill=hatch_col, width=1)

        # Solid fill bar
        fill_w = int(round(w * max(0.0, min(1.0, self._ratio))))
        if self._ratio > 0 and fill_w < 5:
            fill_w = 5
        if fill_w > 0:
            active_warn = (self._flash_color or self._warn_color) if self._is_critical else self._warn_color
            if active_warn:
                fill_col = active_warn
            elif self._palette.use_gradient:
                t = sample_directional_t(self._palette.gradient_dir, 0.5, self._grad_y)
                fill_col = blend_hex(self._palette.accent, self._palette.accent2, t)
            else:
                # Subtle muted-rich tone matching the sleek Limits dashboard look
                fill_col = blend_hex(self.accent, self._palette.bg_card, 0.18)
            self._draw_rounded_rect(c, 0, y0, fill_w, y1, 4, fill=fill_col)

        # Crisp 20% and 50% (left) / 50% and 80% (used) vertical visual-cue marks
        if w >= 36:
            tick_col = "#E2E8F0"
            ticks = (0.20, 0.50) if self._bar_mode == "left" else (0.50, 0.80)
            for frac in ticks:
                tx = max(3, min(w - 3, int(round(w * frac))))
                c.create_line(tx, y0 + 1, tx, y1 - 1, fill=tick_col, width=1.5)

        # Reset countdown pill embedded on right end of the bar
        eta = RESET_IDLE_TEXT if self._reset_idle else format_reset_countdown(self._resets_at)
        if eta and w >= (110 if self._reset_idle else 72):
            pill_txt = f"↻ {eta}"
            pill_w = min(w - 10, max(44, len(pill_txt) * 6 + 10))
            px0 = w - pill_w - 3
            px1 = w - 3
            pill_bg = blend_hex(self._palette.bg_root, "#000000", 0.35)
            self._draw_rounded_rect(c, px0, y0 + 2, px1, y1 - 2, 3, fill=pill_bg, outline=self._palette.card_border)
            c.create_text(
                (px0 + px1) * 0.5,
                (y0 + y1) * 0.5,
                text=pill_txt,
                fill=self._palette.text_secondary,
                font=("Consolas", 7),
            )

    def update_bar(
        self,
        tokens: int,
        share_denominator: int,
        avail_pct: float | None,
        is_live: bool,
        resets_at: float | None = None,
        burn_eta_mins: float | None = None,
        weekly_guard_pct: float | None = None,
        as_of: float = 0.0,
        reset_idle: bool = False,
    ) -> None:
        self._reset_idle = reset_idle
        self._tokens = tokens
        self._share_denom = share_denominator
        self._avail_pct = avail_pct
        self._is_live = is_live
        self._resets_at = resets_at
        self._burn_eta_mins = burn_eta_mins
        self._weekly_guard_pct = weekly_guard_pct

        tok_str = format_tokens(tokens)
        warn_red = COLORBLIND_WARN_RED if self._palette.colorblind else WARN_RED
        warn_amber = COLORBLIND_WARN_AMBER if self._palette.colorblind else WARN_AMBER

        if avail_pct is not None:
            avail = max(0.0, min(100.0, float(avail_pct)))
            used = max(0.0, min(100.0, 100.0 - avail))
            display_pct = avail if self._bar_mode == "left" else used
            mode_word = "left" if self._bar_mode == "left" else "used"
            self._ratio = display_pct / 100.0

            if avail < 20.0:
                self._is_critical = True
                self._warn_color = warn_red
                alert_prefix = "! "
            elif avail <= 25.0:
                self._is_critical = False
                self._flash_color = None
                self._warn_color = warn_amber
                alert_prefix = ""
            else:
                self._is_critical = False
                self._flash_color = None
                self._warn_color = None
                alert_prefix = ""

            prefix = "" if is_live else "~"
            # A reading that is no longer live says when the server value was taken.
            as_of_txt = f" as of {time.strftime('%H:%M', time.localtime(as_of))}" if (not is_live and as_of > 0) else ""
            disp_col = (
                (self._flash_color or self._warn_color)
                if self._is_critical
                else (self._warn_color if self._warn_color else self._palette.text_primary)
            )
            self.val_lbl.config(
                text=f"{alert_prefix}{prefix}{display_pct:.0f}% {mode_word} ({tok_str}){as_of_txt}",
                fg=disp_col,
                font=("Consolas", 8, "bold") if avail < 20.0 else ("Consolas", 8),
            )

            # Pace arrow cue for Limits dashboard
            pace_frac = self._compute_pace_fraction()
            pace_arrow = ""
            if pace_frac is not None:
                diff = (self._ratio - pace_frac) if self._bar_mode == "left" else (pace_frac - self._ratio)
                if diff > 0.08:
                    pace_arrow = " ↘"
                elif diff < -0.08:
                    pace_arrow = " ↗"
                else:
                    pace_arrow = " →"

            # Burn-rate ETA & weekly pace guardrail inline cues + rich hover tooltip
            tip_parts = [f"{self.label_long}: {display_pct:.0f}% {mode_word} ({tok_str})"]
            title_extra = tok_str
            title_fg = self._palette.text_secondary
            if self._burn_eta_mins is not None:
                eta_str = format_eta_mins(self._burn_eta_mins)
                tip_parts.append(f"Burn ETA: {eta_str} to 0%")
                rem_mins = ((resets_at - time.time()) / 60.0) if resets_at is not None else None
                will_hit_wall = rem_mins is not None and self._burn_eta_mins < rem_mins
                if pace_arrow.strip() == "↗" or will_hit_wall:
                    title_extra = f"⚡{eta_str}→0%"
                    title_fg = warn_amber
            if self._weekly_guard_pct is not None and self._weekly_guard_pct > 20.0:
                tip_parts.append(f"Weekly guardrail: {self._weekly_guard_pct:.0f}% of weekly quota burned today (>20%/d)")
                title_extra = f"⚠ {self._weekly_guard_pct:.0f}%/d"
                title_fg = warn_amber

            tip_txt = " · ".join(tip_parts)
            self._bar_tip.text = tip_txt
            self._classic_tip.text = tip_txt
            self.lim_title_lbl.config(text=f"{self.label_long} · {title_extra}", fg=title_fg)
            self.lim_pct_lbl.config(text=f"{alert_prefix}{prefix}{display_pct:.0f}%", fg=disp_col)
            self.lim_mode_lbl.config(text=f" {mode_word}{pace_arrow}")
        else:
            self._ratio = (tokens / share_denominator) if share_denominator > 0 else 0.0
            self._ratio = max(0.0, min(1.0, self._ratio))
            self._is_critical = False
            self._flash_color = None
            self._warn_color = None
            self.val_lbl.config(text=tok_str, fg=self._palette.text_secondary, font=("Consolas", 8))
            self.lim_title_lbl.config(text=self.label_long)
            self.lim_pct_lbl.config(text=tok_str, fg=self._palette.text_primary)
            self.lim_mode_lbl.config(text=" used")

        self._redraw()


def draw_bug_icon(canvas: tk.Canvas, fg: str, bg: str) -> None:
    """Draws a bold, unmistakable 16x16 vector bug icon for the top-bar Report Bug / Feedback button."""
    canvas.config(bg=bg)
    canvas.delete("all")
    # Head & curved antennae
    canvas.create_oval(5.5, 2.5, 10.5, 6.2, fill=fg, outline="")
    canvas.create_line(6.2, 2.8, 4.2, 1.0, fill=fg, width=1.4, capstyle="round")
    canvas.create_line(9.8, 2.8, 11.8, 1.0, fill=fg, width=1.4, capstyle="round")
    # Solid filled body shell with contrasting center wing split
    canvas.create_oval(4.0, 5.2, 12.0, 14.0, fill=fg, outline=fg, width=1.0)
    canvas.create_line(8.0, 5.6, 8.0, 13.6, fill=bg, width=1.4)
    # 6 bold legs (3 per side)
    canvas.create_line(1.5, 6.4, 4.2, 7.2, fill=fg, width=1.4, capstyle="round")
    canvas.create_line(1.2, 9.5, 4.0, 9.5, fill=fg, width=1.4, capstyle="round")
    canvas.create_line(1.8, 12.6, 4.4, 11.8, fill=fg, width=1.4, capstyle="round")
    canvas.create_line(14.5, 6.4, 11.8, 7.2, fill=fg, width=1.4, capstyle="round")
    canvas.create_line(14.8, 9.5, 12.0, 9.5, fill=fg, width=1.4, capstyle="round")
    canvas.create_line(14.2, 12.6, 11.6, 11.8, fill=fg, width=1.4, capstyle="round")


class AgentCard(tk.Frame):
    """Displays one agent's logo, tier, selected-window total, 5h/Wk bars, model chips, and reset footer."""

    def __init__(
        self,
        master: tk.Widget,
        display_name: str,
        accent: str,
        palette: ThemePalette,
        card_index: int = 0,
        tier: str = "",
        logo_kind: str = "",
        agent_key: str = "",
        on_interact: Any = None,
        bar_mode: str = "left",
        dashboard_style: str = "limits",
        on_toggle_bar_mode: Any = None,
    ) -> None:
        super().__init__(
            master,
            bg=palette.bg_root,
            highlightthickness=0,
            padx=9,
            pady=6,
        )
        self.agent_key = agent_key
        self.base_accent = accent
        self.accent = provider_color(agent_key, accent, palette.colorblind)
        self.logo_kind = logo_kind
        self.card_index = card_index
        self._palette = palette
        self._on_interact = on_interact
        self._hovered = False
        self._hover_leave_job: str | None = None
        self._pulse_level = 0.0
        self._pulse_job: str | None = None
        self._last_surface_colors: tuple[str, str] | None = None
        self._cur_bg: str = palette.bg_card
        self._cur_border: str = palette.card_border
        self._last_model_usage: dict[str, int] = {}
        self._model_chips: dict[str, tuple[tk.Frame, tk.Label, tk.Label]] = {}
        self._is_refreshed: bool = False

        # Continuous rounded card background & border behind all children (covers the padding too)
        self._panel = RoundedPanelBg(
            self, palette.bg_card, palette.card_border, palette.bg_root, PANEL_RADIUS, PANEL_BORDER_W
        )
        self._bg_canvas = self._panel.canvas

        # Row 1: vector logo + provider name + tier pill + last activity | selected timeframe total
        self.top_row = tk.Frame(self, bg=palette.bg_card)
        self.top_row.pack(fill="x")

        self.logo_canvas = tk.Canvas(
            self.top_row, width=16, height=16, bg=palette.bg_card, highlightthickness=0
        )
        draw_provider_logo(self.logo_canvas, logo_kind, accent, palette.bg_card)
        self.logo_canvas.pack(side="left", padx=(0, 6), pady=1)

        self.name_lbl = tk.Label(
            self.top_row,
            text=display_name,
            bg=palette.bg_card,
            fg=palette.text_primary,
            font=("Segoe UI Semibold", 10),
        )
        self.name_lbl.pack(side="left")

        self.tier_lbl = tk.Label(
            self.top_row,
            text=tier,
            bg=palette.bg_pill,
            fg=accent,
            font=("Segoe UI Semibold", 7),
            padx=5,
            pady=1,
        )
        if tier:
            self.tier_lbl.pack(side="left", padx=(5, 0))

        self.refreshed_badge = tk.Label(
            self.top_row,
            text="✦ Refreshed",
            bg="#14532D",
            fg="#86EFAC",
            font=("Segoe UI Semibold", 7),
            padx=5,
            pady=1,
        )
        attach_tooltip(
            self.refreshed_badge,
            "5-hour token quota recently refreshed to 100% — fresh window ready!",
        )

        self.best_badge = tk.Label(
            self.top_row,
            text="★",
            bg=palette.bg_card,
            fg="#4ADE80",
            font=("Segoe UI", 9, "bold"),
            padx=2,
            pady=0,
        )
        attach_tooltip(
            self.best_badge,
            "Best provider right now — highest available 5-hour headroom",
        )

        self.activity_lbl = tk.Label(
            self.top_row,
            text="",
            bg=palette.bg_card,
            fg=palette.text_muted,
            font=("Segoe UI", 8),
        )
        self.activity_lbl.pack(side="left", padx=(6, 0))

        # Shown only while the opt-in Claude usage poll is failing (see claude_poll_notice).
        self.notice_lbl = tk.Label(
            self.top_row,
            text="",
            bg=palette.bg_card,
            fg=COLORBLIND_WARN_AMBER if palette.colorblind else WARN_AMBER,
            font=("Segoe UI Semibold", 7),
        )
        self._notice_tip = attach_tooltip(self.notice_lbl, "")

        self.total_lbl = tk.Label(
            self.top_row,
            text="0",
            bg=palette.bg_card,
            fg=palette.text_primary,
            font=("Consolas", 11, "bold"),
        )
        self.total_lbl.pack(side="right")

        # Row 2 & 3: Separate 5h and Weekly (7d) bars
        self.bar_5h = WindowBarRow(
            self,
            "5h",
            accent,
            palette,
            window_secs=18000.0,
            bar_mode=bar_mode,
            dashboard_style=dashboard_style,
            on_toggle_bar_mode=on_toggle_bar_mode,
        )
        self.bar_5h.pack(fill="x", pady=(2, 1))

        self.bar_7d = WindowBarRow(
            self,
            "Wk",
            accent,
            palette,
            window_secs=604800.0,
            bar_mode=bar_mode,
            dashboard_style=dashboard_style,
            on_toggle_bar_mode=on_toggle_bar_mode,
        )
        self.bar_7d.pack(fill="x", pady=(1, 2))

        # Row 4: Per-model subscription breakdown chips
        self.models_frame = tk.Frame(self, bg=palette.bg_card)
        self.models_frame.pack(fill="x", pady=(1, 0))

        # Row 5: Reset time & countdown footer below the model dashboard
        self.reset_row = tk.Frame(self, bg=palette.bg_card)
        self.reset_row.pack(fill="x", pady=(2, 0))

        self.reset_5h_lbl = tk.Label(
            self.reset_row,
            text="5h ↻ —",
            bg=palette.bg_card,
            fg=palette.text_muted,
            font=("Segoe UI", 7),
        )
        self.reset_5h_lbl.pack(side="left")
        attach_tooltip(
            self.reset_5h_lbl,
            "Next 5-hour window reset time and remaining duration. \"on next use\": no window is running; "
            "the next message starts one",
        )

        self.reset_7d_lbl = tk.Label(
            self.reset_row,
            text="Wk ↻ —",
            bg=palette.bg_card,
            fg=palette.text_muted,
            font=("Segoe UI", 7),
        )
        self.reset_7d_lbl.pack(side="right")
        attach_tooltip(self.reset_7d_lbl, "Next weekly (7-day) window reset time and remaining duration")

        self._bind_interactive_tree(self)

    def _redraw_card_frame(self, bg: str, border: str) -> None:
        self._cur_bg = bg
        self._cur_border = border
        self._panel.set_colors(fill=bg, border=border, outer=self._palette.bg_root)

    def _bind_interactive_tree(self, widget: tk.Widget) -> None:
        widget.bind("<Enter>", self._on_hover_enter, add="+")
        widget.bind("<Leave>", self._on_hover_leave, add="+")
        widget.bind("<Button-1>", self._on_click, add="+")
        for child in widget.winfo_children():
            self._bind_interactive_tree(child)

    def _cancel_hover_leave(self) -> None:
        if self._hover_leave_job is not None:
            try:
                self.after_cancel(self._hover_leave_job)
            except Exception:
                pass
            self._hover_leave_job = None

    def _on_hover_enter(self, _event: tk.Event[Any]) -> None:
        if not self._palette.interactive:
            return
        self._cancel_hover_leave()
        if not self._hovered:
            self._hovered = True
            self._apply_interactive_glow()
            if self._on_interact:
                self._on_interact(self.accent)

    def _on_hover_leave(self, _event: tk.Event[Any]) -> None:
        if not self._palette.interactive or not self._hovered:
            return
        self._cancel_hover_leave()
        self._hover_leave_job = self.after(45, self._commit_hover_leave)

    def _commit_hover_leave(self) -> None:
        self._hover_leave_job = None
        if not self._palette.interactive or not self._hovered:
            return
        try:
            px, py = self.winfo_pointerxy()
            rx, ry = self.winfo_rootx(), self.winfo_rooty()
            if rx <= px <= rx + self.winfo_width() and ry <= py <= ry + self.winfo_height():
                return
        except Exception:
            pass
        self._hovered = False
        self._apply_interactive_glow()

    def _on_click(self, _event: tk.Event[Any]) -> None:
        if not self._palette.interactive:
            return
        self._pulse_level = 1.0
        self._apply_interactive_glow()
        if self._on_interact:
            self._on_interact(self.accent)
        self._step_pulse()

    def _step_pulse(self) -> None:
        if self._pulse_job is not None:
            try:
                self.after_cancel(self._pulse_job)
            except Exception:
                pass
            self._pulse_job = None
        if self._pulse_level <= 0.02:
            self._pulse_level = 0.0
            self._apply_interactive_glow()
            return
        self._pulse_level *= 0.72
        self._apply_interactive_glow()
        self._pulse_job = self.after(45, self._step_pulse)

    def _apply_interactive_glow(self) -> None:
        """Flicker-free hover/pulse highlight: updates borders & tint only, never tears down canvases."""
        bg, border = self._compute_card_colors()
        if self._last_surface_colors == (bg, border):
            return
        self._last_surface_colors = (bg, border)
        self.config(bg=self._palette.bg_root)
        self._redraw_card_frame(bg, border)
        self.top_row.config(bg=bg)
        self.logo_canvas.config(bg=bg)
        self.name_lbl.config(bg=bg)
        self.best_badge.config(bg=bg)
        self.activity_lbl.config(bg=bg)
        self.notice_lbl.config(bg=bg)
        self.total_lbl.config(bg=bg)
        self.models_frame.config(bg=bg)
        self.reset_row.config(bg=bg)
        self.reset_5h_lbl.config(bg=bg)
        self.reset_7d_lbl.config(bg=bg)
        sub_border = blend_hex(self._palette.card_border, border, 0.55)
        self.bar_5h.set_interactive_tint(bg, sub_border)
        self.bar_7d.set_interactive_tint(bg, sub_border)

    def _compute_card_colors(self) -> tuple[str, str]:
        p = self._palette
        ny = (self.card_index + 0.5) / 3.0
        if p.use_gradient:
            t = sample_directional_t(p.gradient_dir, 0.5, ny)
            tint = blend_hex(p.accent, p.accent2, t)
            base_bg = blend_hex("#121721", tint, 0.14)
            base_border = blend_hex("#222A3B", tint, 0.48)
        else:
            base_bg = p.bg_card
            base_border = p.card_border

        if p.interactive:
            glow_color = self.accent
            if self._pulse_level > 0:
                bg = blend_hex(base_bg, glow_color, 0.22 * self._pulse_level + (0.08 if self._hovered else 0.0))
                border = blend_hex(base_border, glow_color, min(1.0, 0.55 + 0.45 * self._pulse_level))
                return bg, border
            if self._hovered:
                return blend_hex(base_bg, glow_color, 0.11), glow_color
        return base_bg, base_border

    def _refresh_surface(self) -> None:
        p = self._palette
        bg, border = self._compute_card_colors()
        self._last_surface_colors = (bg, border)
        ny = (self.card_index + 0.5) / 3.0

        self.config(bg=p.bg_root)
        self._redraw_card_frame(bg, border)
        self.top_row.config(bg=bg)
        draw_provider_logo(self.logo_canvas, self.logo_kind, self.accent, bg)
        self.name_lbl.config(bg=bg, fg=p.text_primary)
        self.tier_lbl.config(bg=p.bg_pill, fg=self.accent)
        self.best_badge.config(bg=bg, fg="#009E73" if p.colorblind else "#4ADE80")
        self.activity_lbl.config(bg=bg, fg=p.text_muted)
        self.notice_lbl.config(bg=bg, fg=COLORBLIND_WARN_AMBER if p.colorblind else WARN_AMBER)
        self.total_lbl.config(bg=bg, fg=p.text_primary)
        self.models_frame.config(bg=bg)
        self.reset_row.config(bg=bg)
        self.reset_5h_lbl.config(bg=bg, fg=p.text_muted)
        self.reset_7d_lbl.config(bg=bg, fg=p.text_muted)

        self.bar_5h.apply_theme(p, bg, grad_y=max(0.0, ny - 0.08), accent_override=self.accent)
        self.bar_7d.apply_theme(p, bg, grad_y=min(1.0, ny + 0.08), accent_override=self.accent)
        self._style_model_chips()

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.accent = provider_color(self.agent_key, self.base_accent, palette.colorblind)
        if not palette.interactive:
            self._hovered = False
            self._pulse_level = 0.0
        self._refresh_surface()

    def set_display_options(self, bar_mode: str, dashboard_style: str) -> None:
        self.bar_5h.set_display_options(bar_mode, dashboard_style)
        self.bar_7d.set_display_options(bar_mode, dashboard_style)

    def set_models_visible(self, visible: bool) -> None:
        if visible:
            if not self.models_frame.winfo_ismapped():
                self.models_frame.pack(fill="x", pady=(2, 0), before=self.reset_row)
        else:
            if self.models_frame.winfo_ismapped():
                self.models_frame.pack_forget()

    def _style_model_chips(self) -> None:
        p = self._palette
        max_tok = max(self._last_model_usage.values(), default=0)
        for model_name, (chip, mlbl, vlbl) in self._model_chips.items():
            tok = self._last_model_usage.get(model_name, 0)
            active = tok > 0 and max_tok > 0
            if active:
                ratio = tok / float(max_tok)
                alpha = 0.14 + 0.30 * ratio
                if p.interactive and self._hovered:
                    alpha = min(0.54, alpha + 0.10)
                bg = blend_hex(p.bg_card, self.accent, alpha)
                border = blend_hex(p.bg_card, self.accent, 0.35 + 0.55 * ratio)
                chip.config(bg=bg, highlightthickness=1, highlightbackground=border)
                mlbl.config(
                    bg=bg,
                    fg=p.text_primary if ratio >= 0.5 else p.text_secondary,
                    font=("Segoe UI Semibold", 8) if ratio >= 0.99 else ("Segoe UI", 8),
                )
                vlbl.config(
                    text=format_tokens(tok),
                    bg=bg,
                    fg=p.text_primary,
                )
            else:
                bg = p.bg_chip_dim
                chip.config(bg=bg, highlightthickness=0)
                mlbl.config(bg=bg, fg=p.text_dim, font=("Segoe UI", 8))
                vlbl.config(text=format_tokens(tok), bg=bg, fg=p.text_dim)

    def _render_model_chips(self, model_usage: dict[str, int]) -> None:
        self._last_model_usage = dict(model_usage)
        keys = tuple(k for k, v in model_usage.items() if k != "Other" or v > 0)
        if tuple(self._model_chips.keys()) != keys:
            for child in self.models_frame.winfo_children():
                child.destroy()
            self._model_chips.clear()

            cols = 4 if len(keys) >= 4 else 3
            for c in range(4):
                self.models_frame.grid_columnconfigure(c, weight=1 if c < cols else 0, uniform="mchip" if c < cols else "")

            for idx, model_name in enumerate(keys):
                r, c = divmod(idx, cols)
                chip = tk.Frame(
                    self.models_frame,
                    bg=self._palette.bg_chip_dim,
                    padx=4,
                    pady=1,
                )
                chip.grid(row=r, column=c, sticky="ew", padx=1, pady=1)
                mlbl = tk.Label(
                    chip,
                    text=model_name,
                    bg=self._palette.bg_chip_dim,
                    fg=self._palette.text_dim,
                    font=("Segoe UI", 8),
                )
                mlbl.pack(side="left")
                vlbl = tk.Label(
                    chip,
                    text="0",
                    bg=self._palette.bg_chip_dim,
                    fg=self._palette.text_dim,
                    font=("Consolas", 8, "bold"),
                )
                vlbl.pack(side="right")
                self._bind_interactive_tree(chip)
                self._model_chips[model_name] = (chip, mlbl, vlbl)

        self._style_model_chips()

    def update_data(
        self,
        summary: AgentSummary,
        total_5h_all: int,
        total_7d_all: int,
        is_refreshed: bool = False,
        is_best: bool = False,
        burn_eta_mins: float | None = None,
        weekly_guard_pct: float | None = None,
        poll_notice: tuple[str, str] | None = None,
    ) -> None:
        self._is_refreshed = is_refreshed
        self.name_lbl.config(text=summary.display_name)
        if summary.tier:
            self.tier_lbl.config(text=summary.tier)
            if not self.tier_lbl.winfo_ismapped():
                self.tier_lbl.pack(side="left", padx=(5, 0), after=self.name_lbl)
        else:
            if self.tier_lbl.winfo_ismapped():
                self.tier_lbl.pack_forget()

        anchor = self.tier_lbl if self.tier_lbl.winfo_ismapped() else self.name_lbl
        if is_best:
            if not self.best_badge.winfo_ismapped():
                self.best_badge.pack(side="left", padx=(3, 0), after=anchor)
            anchor = self.best_badge
        else:
            if self.best_badge.winfo_ismapped():
                self.best_badge.pack_forget()

        if is_refreshed:
            if not self.refreshed_badge.winfo_ismapped():
                self.refreshed_badge.pack(side="left", padx=(4, 0), after=anchor)
        else:
            if self.refreshed_badge.winfo_ismapped():
                self.refreshed_badge.pack_forget()

        self.total_lbl.config(text=format_tokens(summary.total_tokens))
        self.activity_lbl.config(text=format_relative_time(summary.last_activity))

        if poll_notice:
            self.notice_lbl.config(text=poll_notice[0])
            self._notice_tip.text = poll_notice[1]
            if not self.notice_lbl.winfo_ismapped():
                # Packed last, so a narrow card clips the notice and not the total.
                self.notice_lbl.pack(side="left", padx=(6, 0))
        elif self.notice_lbl.winfo_ismapped():
            self.notice_lbl.pack_forget()

        idle_5h = is_5h_idle(summary)
        self.bar_5h.update_bar(
            tokens=summary.window_5h_tokens,
            share_denominator=total_5h_all,
            avail_pct=summary.avail_5h_pct,
            is_live=summary.limit_5h_is_live,
            resets_at=summary.limit_5h_resets_at,
            burn_eta_mins=burn_eta_mins,
            as_of=summary.limit_5h_as_of,
            reset_idle=idle_5h,
        )
        self.bar_7d.update_bar(
            tokens=summary.window_7d_tokens,
            share_denominator=total_7d_all,
            avail_pct=summary.avail_7d_pct,
            is_live=summary.limit_7d_is_live,
            resets_at=summary.limit_7d_resets_at,
            weekly_guard_pct=weekly_guard_pct,
            as_of=summary.limit_7d_as_of,
        )
        self._render_model_chips(summary.model_usage)

        r5 = RESET_IDLE_TEXT if idle_5h else format_reset_time_and_eta(summary.limit_5h_resets_at, include_date=False)
        r7 = format_reset_time_and_eta(summary.limit_7d_resets_at, include_date=True)
        self.reset_5h_lbl.config(text=f"5h ↻ {r5}")
        self.reset_7d_lbl.config(text=f"Wk ↻ {r7}")


class TokenMeterApp:
    """Frameless floating desktop widget for CLI token usage."""

    def __init__(self) -> None:
        self.cfg = load_config()
        self.theme_cfg: dict[str, Any] = self.cfg.get("theme") or default_theme_config()
        self._anim_phase = 0.0
        self._anim_job: str | None = None
        self._bg_time = 0.0
        self._bg_job: str | None = None
        self._gauge_target_load = 0.25
        self._gauge_display_load = 0.25
        self._eye_dx = 0.0
        self._eye_dy = 0.0
        self._eye_blink = 0.0  # 0.0=open, 1.0=closed
        self._eye_blink_dir = 0
        self._eye_tick_count = 0
        self._eye_mood: str = "normal"
        self._banner_level: str = "high"
        self._theme_win: tk.Toplevel | None = None
        self._budgets_win: tk.Toplevel | None = None
        self._picking_color: bool = False
        self.palette = resolve_palette(self.theme_cfg, self._anim_phase)

        self.collector = UsageCollector(
            custom_limits=self.cfg.get("custom_limits"), state_path=APP_DIR / "quota_state.json"
        )
        self.timeframe: str = self.cfg["timeframe"]
        self.always_on_top: bool = bool(self.cfg["always_on_top"])
        self.compact: bool = bool(self.cfg["compact"])
        self.show_models: bool = bool(self.cfg["show_models"])
        self.show_charts: bool = bool(self.cfg.get("show_charts", True))
        self.bar_mode: str = str(self.cfg.get("bar_mode") or "left")
        if self.bar_mode not in ("left", "used"):
            self.bar_mode = "left"
        self.dashboard_style: str = str(self.cfg.get("dashboard_style") or "limits")
        if self.dashboard_style not in ("classic", "limits"):
            self.dashboard_style = "limits"
        self._prev_5h_state: dict[str, tuple[float | None, float | None]] = {}
        self._refreshed_at: dict[str, float] = {}
        self._refreshed_agents: set[str] = set()
        self._burn_history: dict[str, list[tuple[float, float]]] = {}
        self._burn_etas: dict[str, float | None] = {}
        self._best_provider: str | None = None
        self.notify_on_refresh: bool = bool(self.cfg.get("notify_on_refresh", False))
        self.edge_peek: bool = bool(self.cfg.get("edge_peek", False))
        self._docked_edge: str | None = None
        self._dock_full_x: int | None = None
        # Full (x, y, w, h) to restore when a peek-hidden window is shown again
        self._dock_full_geom: tuple[int, int, int, int] | None = None
        self._is_peeking_hidden: bool = False
        self._peek_hide_job: str | None = None
        self.live_cli_sync: bool = bool(self.cfg.get("live_cli_sync", False))
        self.check_updates_enabled: bool = bool(self.cfg.get("check_updates", False))
        # Opt-in online poll of Claude usage (reads Claude Code's sign-in token; see collectors).
        self.claude_usage_poll: bool = bool(self.cfg.get("claude_usage_poll", False))
        self.openai_usage_poll: bool = bool(self.cfg.get("openai_usage_poll", False))
        self._cli_sync_running: bool = False
        self._last_cli_sync_ts: float = 0.0
        self._cli_sync_job: str | None = None
        # Header refresh button: "" (idle) -> "sync" -> "fetch" -> idle
        self._manual_stage: str = ""
        self._manual_started: float = 0.0
        self._manual_synced: list[str] = []
        self._manual_refetch_queued: bool = False
        self._refresh_spin_job: str | None = None
        self._refresh_spin_idx: int = 0
        self._update_checking: bool = False
        self._available_update_tag: str | None = None
        self._available_update_url: str = RELEASES_PAGE_URL
        self.opacity_idx: int = int(self.cfg["opacity_idx"])
        self.refresh_ms: int = int(self.cfg["refresh_ms"])
        self.hidden_providers: set[str] = set(self.cfg.get("hidden_providers") or [])
        self._provider_vars: dict[str, tk.BooleanVar] = {}
        self.window_width: int = max(340, min(760, int(self.cfg.get("window_width") or 396)))
        self._custom_height: int | None = None
        self._resize_dir: str = ""
        self._resize_start_x = 0
        self._resize_start_y = 0
        self._resize_start_win_x = 0
        self._resize_start_win_y = 0
        self._resize_start_w = self.window_width
        self._resize_start_h = 0

        self._summaries: list[AgentSummary] = []
        self._is_fetching = False
        self._refresh_job: str | None = None
        self._result_queue: queue.Queue[
            tuple[str, list[AgentSummary] | None, str | None]
        ] = queue.Queue()
        self._drag_x = 0
        self._drag_y = 0

        self.root = tk.Tk()
        self.root.title("Token Meter")
        apply_app_icon(self.root)
        self.root.overrideredirect(True)
        self.root.configure(bg=self.palette.border)
        try:
            self.root.attributes("-topmost", self.always_on_top)
        except tk.TclError:
            pass
        try:
            self.root.attributes("-alpha", OPACITY_STEPS[self.opacity_idx])
        except tk.TclError:
            pass

        # Outer 1px border frame
        self.outer = tk.Frame(self.root, bg=self.palette.bg_root)
        self.outer.pack(fill="both", expand=True, padx=1, pady=1)

        # Top 3px accent / directional gradient ribbon
        self.top_strip = tk.Canvas(
            self.outer,
            height=3,
            bg=self.palette.bg_root,
            highlightthickness=0,
        )
        self.top_strip.pack(fill="x")
        self.top_strip.bind("<Configure>", lambda _e: self._draw_top_strip())

        # Scenic animated backdrop banner (shown when Theme Mode == "backgrounds")
        self.scenic_banner = ScenicBackdropCanvas(self.outer, height=42)
        self._bind_drag(self.scenic_banner)

        self.container = tk.Frame(self.outer, bg=self.palette.bg_root, padx=11, pady=8)
        self.container.pack(fill="both", expand=True)

        self._build_header()
        self._build_compact_bar()
        self._build_expanded_body()
        self._build_context_menu()
        self._build_edge_resizers()

        self._apply_theme(self.palette)
        self._apply_mode()
        self._position_window()
        apply_window_rounding(self.root, small=False, border_hex=self.palette.border)

        self.root.bind("<Button-3>", self._show_context_menu)
        if sys.platform == "darwin":
            self.root.bind("<Button-2>", self._show_context_menu)
        self.root.bind("<Button-1>", self._on_root_click_dismiss_dropdowns, add="+")
        self.root.bind("<Escape>", lambda _e: self._toggle_compact())
        self.root.bind("<Enter>", self._on_root_enter, add="+")
        self.root.bind("<Leave>", self._on_root_leave, add="+")
        self.root.bind_all("<MouseWheel>", self._on_global_mousewheel)
        # Linux X11 scroll wheel events
        self.root.bind_all("<Button-4>", lambda e: self._scroll_vertical(-2, e))
        self.root.bind_all("<Button-5>", lambda e: self._scroll_vertical(2, e))

        self.trigger_refresh()
        self.root.after(100, self._poll_queue)
        self._arm_refresh_timer()
        if self.live_cli_sync:
            self._trigger_live_cli_sync()
            self._arm_cli_sync_timer()
        if self.check_updates_enabled:
            self._trigger_update_check(silent=True)
        self._sync_animation_loop()
        self.root.after(70, self._tick_eye_and_gauge)

        # Windows hidden notification-area tray icon for instant bring-to-front
        self._tray = SystemTrayIcon(
            tooltip=f"Just a Token Meter v{APP_VERSION} — Click to show",
            on_show=lambda: self._result_queue.put(("__tray_show__", None, None)),
            on_toggle_compact=lambda: self._result_queue.put(("__tray_compact__", None, None)),
            on_refresh=lambda: self._result_queue.put(("__tray_refresh__", None, None)),
            on_quit=lambda: self._result_queue.put(("__tray_quit__", None, None)),
        )
        self._tray.start()

    def _bind_drag(self, widget: tk.Widget) -> None:
        widget.bind("<Button-1>", self._start_drag)
        widget.bind("<B1-Motion>", self._on_drag)
        widget.bind("<ButtonRelease-1>", self._end_drag)

    def _start_drag(self, event: tk.Event[Any]) -> None:
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _on_drag(self, event: tk.Event[Any]) -> None:
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _end_drag(self, _event: tk.Event[Any]) -> None:
        x = self.root.winfo_x()
        y = self.root.winfo_y()
        w = max(340, self.root.winfo_width() or self.window_width)
        h = max(1, self.root.winfo_height())
        self._is_peeking_hidden = False
        self._docked_edge = None
        self._dock_full_geom = None
        if self.edge_peek:
            work = get_work_area(self.root, point=(x + w // 2, y + min(40, h // 2)))
            edge = dock_edge_for(x, y, w, h, work)
            if edge:
                x, y = docked_position(edge, x, y, w, h, work)
                self._docked_edge = edge
                self._dock_full_x = x
                self._dock_full_geom = (x, y, w, h)
                self.root.geometry(f"+{x}+{y}")
        self.cfg["x"] = x
        self.cfg["y"] = y
        save_config(self.cfg)

    def _cancel_peek_timer(self) -> None:
        if self._peek_hide_job is not None:
            try:
                self.root.after_cancel(self._peek_hide_job)
            except Exception:
                pass
            self._peek_hide_job = None

    def _on_root_enter(self, _event: tk.Event[Any]) -> None:
        self._cancel_peek_timer()
        if self._is_peeking_hidden:
            self._dock_show_full()

    def _on_root_leave(self, _event: tk.Event[Any]) -> None:
        if not self.edge_peek or not self._docked_edge or self._is_peeking_hidden:
            return
        if self._theme_win is not None or self._budgets_win is not None or self._resize_dir:
            return
        self._cancel_peek_timer()
        self._peek_hide_job = self.root.after(650, self._dock_hide_peek)

    def _dock_hide_peek(self) -> None:
        self._peek_hide_job = None
        if not self.edge_peek or not self._docked_edge or self._is_peeking_hidden:
            return
        if self._theme_win is not None or self._budgets_win is not None or self._resize_dir:
            return
        try:
            px, py = self.root.winfo_pointerxy()
            rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
            rw, rh = self.root.winfo_width(), self.root.winfo_height()
            if rx <= px <= rx + rw and ry <= py <= ry + rh:
                return
            work = get_work_area(self.root, point=(rx + rw // 2, ry + min(40, rh // 2)))
            self._dock_full_x = rx
            self._dock_full_geom = (rx, ry, rw, rh)
            nx, ny, nw, nh = peek_geometry(self._docked_edge, rx, ry, rw, rh, work)
            self._is_peeking_hidden = True
            self.root.geometry(f"{nw}x{nh}+{nx}+{ny}")
        except Exception:
            pass

    def _dock_show_full(self) -> None:
        self._cancel_peek_timer()
        if not self._is_peeking_hidden:
            return
        try:
            self._is_peeking_hidden = False
            if self._dock_full_geom is not None:
                fx, fy, fw, fh = self._dock_full_geom
                self.root.geometry(f"{fw}x{fh}+{fx}+{fy}")
            else:
                rw = max(340, self.root.winfo_width() or self.window_width)
                rh = max(1, self.root.winfo_height())
                rx, ry = self.root.winfo_x(), self.root.winfo_y()
                work = get_work_area(self.root)
                nx, ny = docked_position(self._docked_edge or "", rx, ry, rw, rh, work)
                self.root.geometry(f"+{nx}+{ny}")
        except Exception:
            self._is_peeking_hidden = False

    def _position_window(self) -> None:
        self.root.update_idletasks()
        w = max(340, self.root.winfo_width() or self.window_width)
        h = max(200, self.root.winfo_height() or self.root.winfo_reqheight())

        x = self.cfg.get("x")
        y = self.cfg.get("y")
        if x is None or y is None:
            wl, wt, wr, wb = get_work_area(self.root, point=(0, 0))
            x = max(wl + 16, wr - w - 20)
            y = max(wt + 16, wb - h - 16)
        else:
            ix, iy = int(x), int(y)
            wl, wt, wr, wb = get_work_area(self.root, point=(ix + w // 2, iy + h // 2))
            x = max(wl - w + 60, min(ix, wr - 60))
            y = max(wt, min(iy, wb - h - 8))
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _make_icon_btn(
        self,
        parent: tk.Widget,
        text: str,
        command: Any,
        hover_fg: str | None = None,
        tooltip: str = "",
        small: bool = False,
    ) -> tk.Label:
        lbl = tk.Label(
            parent,
            text=text,
            bg=self.palette.bg_root,
            fg=self.palette.text_secondary,
            font=("Segoe UI Semibold", 7) if small else ("Segoe UI", 9, "bold"),
            padx=2 if small else 3,
            pady=1,
            cursor="hand2",
        )
        lbl.bind("<Button-1>", lambda _e: command())
        lbl.bind(
            "<Enter>",
            lambda _e: lbl.config(
                bg=self.palette.bg_pill,
                fg=hover_fg or self.palette.text_primary,
            ),
            add="+",
        )
        lbl.bind(
            "<Leave>",
            lambda _e: lbl.config(bg=self.palette.bg_root, fg=self.palette.text_secondary),
            add="+",
        )
        if tooltip:
            attach_tooltip(lbl, tooltip)
        return lbl

    def _draw_gauge_icon(self) -> None:
        """Draws a responsive speedometer/fuel-gauge dial whose needle reflects live peak 5h usage."""
        p = self.palette
        load = max(0.0, min(1.0, self._gauge_display_load))
        self.gauge_icon.config(bg=p.bg_root)
        self.gauge_icon.delete("all")

        # Dial track (180° semicircle)
        self.gauge_icon.create_arc(
            2, 2, 16, 16, start=0, extent=180, style="arc", outline=p.bg_bar_track, width=2
        )
        # Active filled arc from left (180°) clockwise by load*180°
        if load >= 0.90:
            arc_col = COLORBLIND_WARN_RED if p.colorblind else WARN_RED
        elif load >= 0.75:
            arc_col = COLORBLIND_WARN_AMBER if p.colorblind else WARN_AMBER
        else:
            arc_col = p.accent_fg

        sweep = max(4.0, load * 180.0)
        start_deg = 180.0 - sweep
        self.gauge_icon.create_arc(
            2, 2, 16, 16, start=start_deg, extent=sweep, style="arc", outline=arc_col, width=2
        )

        # Needle angle: 180° (left = 0% used) -> 0° (right = 100% used)
        ang_rad = math.radians(180.0 - load * 180.0)
        cx, cy = 9.0, 11.0
        nx = cx + math.cos(ang_rad) * 6.2
        ny = cy - math.sin(ang_rad) * 6.2
        self.gauge_icon.create_line(cx, cy, nx, ny, fill=p.text_primary, width=1.6, capstyle="round")
        self.gauge_icon.create_oval(7.6, 9.6, 10.4, 12.4, fill=arc_col, outline="")

    def _draw_eye_o(self) -> None:
        """Draws the micro-mascot eye replacing the 'O' in TOKEN METER with subtle mood states."""
        p = self.palette
        c = self.eye_canvas
        c.config(bg=p.bg_root)
        c.delete("all")

        cx, cy = 6.5, 6.5
        mood = self._eye_mood

        # Happy squint (^ ^) + emerald sparkle when a provider recently refreshed to 100%
        if mood == "refreshed" and self._eye_blink < 0.5:
            col = "#009E73" if p.colorblind else "#4ADE80"
            c.create_arc(cx - 5.0, cy - 2.0, cx + 5.0, cy + 5.5, start=15, extent=150, style="arc", outline=col, width=1.8)
            c.create_oval(cx + 3.0, cy - 4.8, cx + 5.2, cy - 2.6, fill="#FEF08A", outline="")
            return

        # Sleepy relaxed eyelid when idle (>20m since last token activity)
        if mood == "sleepy":
            ry = max(0.7, 2.0 * (1.0 - self._eye_blink))
            if self._eye_blink >= 0.75:
                c.create_line(cx - 5.0, cy + 0.5, cx + 5.0, cy + 0.5, fill=p.text_muted, width=1.3, capstyle="round")
                return
            c.create_oval(cx - 5.0, cy - ry + 0.5, cx + 5.0, cy + ry + 0.5, fill="#CBD5E1", outline=p.text_muted, width=0.8)
            c.create_oval(cx - 1.4, cy - 0.8, cx + 1.4, cy + 1.8, fill=p.text_muted, outline="")
            c.create_line(cx - 5.2, cy - 0.8, cx + 5.2, cy - 0.8, fill=p.bg_root, width=2.2)
            c.create_line(cx - 5.0, cy - 0.2, cx + 5.0, cy - 0.2, fill=p.text_secondary, width=1.1)
            return

        rx, ry = 5.4, max(0.7, (3.6 if mood == "alert" else 4.4) * (1.0 - self._eye_blink))

        if self._eye_blink >= 0.88:
            c.create_line(cx - rx, cy, cx + rx, cy, fill=p.text_secondary, width=1.4, capstyle="round")
            return

        iris_col = (COLORBLIND_WARN_RED if p.colorblind else WARN_RED) if mood == "alert" else p.accent_fg
        c.create_oval(cx - rx, cy - ry, cx + rx, cy + ry, fill="#E2E8F0", outline=p.text_muted, width=0.8)
        ix = cx + self._eye_dx * 2.1
        iy = cy + self._eye_dy * min(1.5, ry * 0.45)
        ir = min(2.4, ry * 0.85)
        pr = min(1.2, ir * 0.55)
        c.create_oval(ix - ir, iy - ir, ix + ir, iy + ir, fill=iris_col, outline="")
        c.create_oval(ix - pr, iy - pr, ix + pr, iy + pr, fill="#0B1018", outline="")
        if ry > 2.2:
            c.create_oval(ix - 1.1, iy - 1.2, ix - 0.1, iy - 0.2, fill="#FFFFFF", outline="")
        if mood == "alert":
            c.create_line(cx - 4.8, cy - 4.4, cx + 4.8, cy - 2.8, fill=iris_col, width=1.3, capstyle="round")

    def _tick_eye_and_gauge(self) -> None:
        """Lightweight 70ms tick for smooth eye movement/blinking and responsive gauge easing."""
        self._eye_tick_count += 1
        dirty_eye = False

        # Smoothly ease gauge needle toward live usage target
        diff = self._gauge_target_load - self._gauge_display_load
        if abs(diff) > 0.004:
            self._gauge_display_load += diff * 0.18
            self._draw_gauge_icon()

        # Pointer tracking for the eye
        try:
            px, py = self.root.winfo_pointerxy()
            ex = self.eye_canvas.winfo_rootx() + 6.5
            ey = self.eye_canvas.winfo_rooty() + 6.5
            dx = px - ex
            dy = py - ey
            dist = math.hypot(dx, dy)
            if dist < 420.0 and dist > 2.0:
                tx = max(-1.0, min(1.0, dx / 120.0))
                ty = max(-1.0, min(1.0, dy / 120.0))
            else:
                # Gentle idle glance
                tx = math.sin(self._eye_tick_count * 0.05) * 0.7
                ty = math.cos(self._eye_tick_count * 0.03) * 0.35
            if abs(tx - self._eye_dx) > 0.03 or abs(ty - self._eye_dy) > 0.03:
                self._eye_dx += (tx - self._eye_dx) * 0.25
                self._eye_dy += (ty - self._eye_dy) * 0.25
                dirty_eye = True
        except Exception:
            pass

        # Natural periodic blink (~every 4.2s)
        if self._eye_blink_dir == 0 and self._eye_tick_count % 60 == 0:
            self._eye_blink_dir = 1
        if self._eye_blink_dir == 1:
            self._eye_blink = min(1.0, self._eye_blink + 0.45)
            dirty_eye = True
            if self._eye_blink >= 1.0:
                self._eye_blink_dir = -1
        elif self._eye_blink_dir == -1:
            self._eye_blink = max(0.0, self._eye_blink - 0.35)
            dirty_eye = True
            if self._eye_blink <= 0.0:
                self._eye_blink_dir = 0

        if dirty_eye:
            self._draw_eye_o()

        # Smooth flashing red pulse for any bar or status banner below 20% available
        flash_t = 0.5 + 0.5 * math.sin(self._eye_tick_count * 0.42)
        if self.palette.colorblind:
            flash_col = blend_hex(COLORBLIND_WARN_RED_DIM, COLORBLIND_WARN_RED, flash_t)
        else:
            flash_col = blend_hex(WARN_RED_DIM, WARN_RED, flash_t)
        for card in self.cards.values():
            if card.bar_5h._is_critical:
                card.bar_5h.set_flash_color(flash_col)
            if card.bar_7d._is_critical:
                card.bar_7d.set_flash_color(flash_col)
        for cp in self.compact_pills.values():
            if cp.get("is_critical"):
                cp["bar_color"] = flash_col
                cp["pct_lbl"].config(fg=flash_col)
                self._redraw_compact_bar(cp, self.palette)
        if self._banner_level == "critical":
            self.status_banner_lbl.config(fg=flash_col)

        # Gentle emerald shimmer for recently refreshed 5h quota badges
        if self._refreshed_agents:
            ref_t = 0.5 + 0.5 * math.sin(self._eye_tick_count * 0.20)
            ref_bg = blend_hex("#14532D", "#166534", ref_t)
            ref_fg = blend_hex("#86EFAC", "#ECFDF5", ref_t)
            for agent_k in self._refreshed_agents:
                card = self.cards.get(agent_k)
                if card and card.refreshed_badge.winfo_ismapped():
                    card.refreshed_badge.config(bg=ref_bg, fg=ref_fg)

        # Gentle pulsing visual cue for opt-in new release notifications (header + footer)
        if self._available_update_tag:
            upd_t = 0.5 + 0.5 * math.sin(self._eye_tick_count * 0.22)
            upd_bg = blend_hex("#14532D", "#15803D", upd_t)
            upd_fg = blend_hex("#86EFAC", "#F0FDF4", upd_t)
            if self.header_update_pill.winfo_ismapped():
                self.header_update_pill.config(bg=upd_bg, fg=upd_fg)
            if self.update_badge.winfo_ismapped():
                self.update_badge.config(bg=upd_bg, fg=upd_fg)

        self.root.after(70, self._tick_eye_and_gauge)

    def _draw_top_strip(self, override_color: str | None = None) -> None:
        w = max(1, self.top_strip.winfo_width())
        self.top_strip.delete("all")
        p = self.palette
        if override_color:
            self.top_strip.create_rectangle(0, 0, w, 3, fill=override_color, outline="")
            return
        if p.use_gradient:
            steps = min(36, max(8, w // 10))
            seg_w = w / steps
            for i in range(steps):
                x0 = int(i * seg_w)
                x1 = int((i + 1) * seg_w) + 1
                nx = (i + 0.5) / steps
                t = sample_directional_t(p.gradient_dir, nx, 0.0)
                c = blend_hex(p.accent, p.accent2, t)
                self.top_strip.create_rectangle(x0, 0, x1, 3, fill=c, outline="")
        else:
            self.top_strip.create_rectangle(0, 0, w, 3, fill=p.accent, outline="")

    def _build_header(self) -> None:
        self.header = tk.Frame(self.container, bg=self.palette.bg_root)
        self.header.pack(fill="x")
        self._bind_drag(self.header)

        self.gauge_icon = tk.Canvas(
            self.header,
            width=18,
            height=15,
            bg=self.palette.bg_root,
            highlightthickness=0,
            cursor="fleur",
        )
        self.gauge_icon.pack(side="left", padx=(0, 5), pady=(1, 0))
        self._bind_drag(self.gauge_icon)
        self._gauge_tip = attach_tooltip(self.gauge_icon, "Live usage meter · Drag to move")

        # Title with animated blinking & moving eye as the 'O' in TOKEN METER
        self.title_wrap = tk.Frame(self.header, bg=self.palette.bg_root, cursor="fleur")
        self.title_wrap.pack(side="left")
        self._bind_drag(self.title_wrap)

        self.title_t_lbl = tk.Label(
            self.title_wrap,
            text="T",
            bg=self.palette.bg_root,
            fg=self.palette.text_primary,
            font=("Segoe UI Semibold", 9),
            padx=0,
            cursor="fleur",
        )
        self.title_t_lbl.pack(side="left")
        self._bind_drag(self.title_t_lbl)

        self.eye_canvas = tk.Canvas(
            self.title_wrap,
            width=13,
            height=13,
            bg=self.palette.bg_root,
            highlightthickness=0,
            cursor="fleur",
        )
        self.eye_canvas.pack(side="left", padx=(0, 0), pady=(1, 0))
        self._bind_drag(self.eye_canvas)

        self.title_lbl = tk.Label(
            self.title_wrap,
            text="KEN METER",
            bg=self.palette.bg_root,
            fg=self.palette.text_primary,
            font=("Segoe UI Semibold", 9),
            padx=0,
            cursor="fleur",
        )
        self.title_lbl.pack(side="left")
        self._bind_drag(self.title_lbl)
        attach_tooltip(self.title_lbl, "Drag to reposition widget · Right-click for menu")

        self.live_lbl = tk.Label(
            self.header,
            text=f"● {self.refresh_ms // 1000}s",
            bg=self.palette.bg_root,
            fg=LIVE_DOT_ON,
            font=("Segoe UI Semibold", 7),
            padx=3,
            cursor="hand2",
        )
        self.live_lbl.bind("<Button-1>", lambda _e: self._cycle_refresh_rate())
        self.live_lbl.pack(side="left")
        attach_tooltip(self.live_lbl, "Auto-refresh interval (click to cycle: 2s / 3s / 5s / 10s)")

        # Opt-in new release visual cue pill in header (visible in both Full and Compact modes!)
        self.header_update_pill = tk.Label(
            self.header,
            text="⬆ NEW",
            bg="#14532D",
            fg="#86EFAC",
            font=("Segoe UI Semibold", 7),
            padx=4,
            pady=0,
            cursor="hand2",
        )
        self.header_update_pill.bind(
            "<Button-1>", lambda _e: webbrowser.open(self._available_update_url or RELEASES_PAGE_URL)
        )
        self._header_update_tip = attach_tooltip(
            self.header_update_pill, "New version available! Click to open GitHub Releases"
        )

        self.ctrl_frame = tk.Frame(self.header, bg=self.palette.bg_root)
        self.ctrl_frame.pack(side="right")

        self.filter_btn = self._make_icon_btn(
            self.ctrl_frame,
            "AI▾",
            self._show_provider_filter_menu,
            tooltip="Show / hide individual AI provider dashboards",
            small=True,
        )
        self.filter_btn.pack(side="left")

        self.theme_btn = self._make_icon_btn(
            self.ctrl_frame,
            "THM▾",
            self._open_theme_dialog,
            tooltip="Themes dropdown (Single, Gradient, Seasons, Animated, Interactive)",
            small=True,
        )
        self.theme_btn.pack(side="left")

        self.cap_btn = self._make_icon_btn(
            self.ctrl_frame,
            "⚙",
            self._open_budgets_dialog,
            tooltip="Settings: token caps, bar display, dashboard look, sync & updates",
            small=False,
        )
        self.cap_btn.pack(side="left")

        # Bold top-bar Report Bug / Send Feedback icon button
        self.bug_btn = tk.Canvas(
            self.ctrl_frame,
            width=16,
            height=16,
            bg=self.palette.bg_root,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self.bug_btn.pack(side="left", padx=(2, 2))
        self.bug_btn.bind("<Button-1>", lambda _e: webbrowser.open(ISSUES_CHOOSE_URL))
        self.bug_btn.bind(
            "<Enter>",
            lambda _e: draw_bug_icon(self.bug_btn, "#F87171", self.palette.bg_pill),
        )
        self.bug_btn.bind(
            "<Leave>",
            lambda _e: draw_bug_icon(self.bug_btn, self.palette.text_secondary, self.palette.bg_root),
        )
        attach_tooltip(self.bug_btn, "Report a bug or send feedback (GitHub Issues)")

        self.models_btn = tk.Label(
            self.ctrl_frame,
            text="MOD",
            bg=self.palette.bg_root,
            fg=self.palette.accent_fg if self.show_models else self.palette.text_muted,
            font=("Segoe UI Semibold", 7),
            padx=2,
            pady=1,
            cursor="hand2",
        )
        self.models_btn.bind("<Button-1>", lambda _e: self._toggle_models())
        self.models_btn.pack(side="left")
        attach_tooltip(self.models_btn, "Show or hide per-model breakdown")

        self.viz_btn = tk.Label(
            self.ctrl_frame,
            text="VIZ",
            bg=self.palette.bg_root,
            fg=self.palette.accent_fg if self.show_charts else self.palette.text_muted,
            font=("Segoe UI Semibold", 7),
            padx=2,
            pady=1,
            cursor="hand2",
        )
        self.viz_btn.bind("<Button-1>", lambda _e: self._toggle_charts())
        self.viz_btn.pack(side="left")
        attach_tooltip(self.viz_btn, "Show or hide daily stacked bar chart & 3-month heatmap")

        self.refresh_btn = self._make_icon_btn(self.ctrl_frame, "↻", self.manual_refresh)
        self._refresh_tip = attach_tooltip(self.refresh_btn, REFRESH_IDLE_TOOLTIP)
        self.refresh_btn.pack(side="left")

        self.opacity_btn = self._make_icon_btn(
            self.ctrl_frame, "◐", self._cycle_opacity, tooltip="Cycle window opacity (96% / 88% / 76%)"
        )
        self.opacity_btn.pack(side="left")

        self.pin_btn = tk.Label(
            self.ctrl_frame,
            text="PIN",
            bg=self.palette.bg_root,
            fg=self.palette.accent_fg if self.always_on_top else self.palette.text_muted,
            font=("Segoe UI Semibold", 7),
            padx=2,
            pady=1,
            cursor="hand2",
        )
        self.pin_btn.bind("<Button-1>", lambda _e: self._toggle_pin())
        self.pin_btn.pack(side="left")
        attach_tooltip(self.pin_btn, "Toggle always-on-top pinning")

        self.compact_btn = self._make_icon_btn(
            self.ctrl_frame,
            "▸" if self.compact else "▾",
            self._toggle_compact,
            tooltip="Toggle compact horizontal 5h view (Esc)",
        )
        self.compact_btn.pack(side="left")

        self.close_btn = self._make_icon_btn(
            self.ctrl_frame,
            "×",
            self._quit,
            hover_fg="#F87171",
            tooltip="Close Token Meter",
        )
        self.close_btn.pack(side="left")

    def _build_compact_bar(self) -> None:
        self.compact_frame = tk.Frame(self.container, bg=self.palette.bg_root, pady=4)
        self._bind_drag(self.compact_frame)

        self.compact_pills_container = tk.Frame(self.compact_frame, bg=self.palette.bg_root)
        self.compact_pills_container.pack(fill="x", expand=True)
        self._bind_drag(self.compact_pills_container)

        # agent -> dict of compact panel widgets & metadata
        self.compact_pills: dict[str, dict[str, Any]] = {}
        self.compact_labels: dict[str, tk.Label] = {}
        self.compact_tf_lbl = tk.Label(self.compact_frame, text="5h")  # hidden compatibility ref

    def _build_expanded_body(self) -> None:
        self.expanded_frame = tk.Frame(self.container, bg=self.palette.bg_root)

        self.tf_row = tk.Frame(self.expanded_frame, bg=self.palette.bg_root)
        self.tf_row.pack(fill="x", pady=(4, 4))

        tf_tips = {
            "5h": "Rolling last 5 hours token usage",
            "today": "Token usage since local midnight today",
            "7d": "Rolling last 7 days (weekly) token usage",
            "30d": "Rolling last 30 days token usage",
            "all": "All-time recorded local CLI token usage",
        }
        self.tf_buttons: dict[str, tk.Label] = {}
        last_idx = len(TIMEFRAMES) - 1
        for idx, tf in enumerate(TIMEFRAMES):
            self.tf_row.grid_columnconfigure(idx, weight=1, uniform="tf")
            pad_x = (0, 2) if idx == 0 else ((2, 0) if idx == last_idx else 2)
            btn = tk.Label(
                self.tf_row,
                text=TIMEFRAME_LABELS[tf],
                bg=self.palette.bg_pill_active if tf == self.timeframe else self.palette.bg_pill,
                fg=self.palette.text_primary if tf == self.timeframe else self.palette.text_secondary,
                font=("Segoe UI Semibold", 8),
                padx=6,
                pady=3,
                cursor="hand2",
            )
            btn.bind("<Button-1>", lambda _e, t=tf: self._set_timeframe(t))
            btn.grid(row=0, column=idx, sticky="ew", padx=pad_x)
            attach_tooltip(btn, tf_tips[tf])
            self.tf_buttons[tf] = btn

        # Scrollable middle viewport (cards + charts) so header & footer never clip
        self.scroll_canvas = tk.Canvas(
            self.expanded_frame,
            bg=self.palette.bg_root,
            highlightthickness=0,
            bd=0,
        )
        self.scroll_canvas.pack(fill="both", expand=True)

        self.scroll_inner = tk.Frame(self.scroll_canvas, bg=self.palette.bg_root)
        self._scroll_win_id = self.scroll_canvas.create_window(
            (0, 0), window=self.scroll_inner, anchor="nw"
        )
        self.scroll_inner.bind("<Configure>", self._on_scroll_inner_configure)
        self.scroll_canvas.bind("<Configure>", self._on_scroll_canvas_configure)

        self.cards_container = tk.Frame(self.scroll_inner, bg=self.palette.bg_root)
        self.cards_container.pack(fill="x")
        self.cards: dict[str, AgentCard] = {}

        self.empty_lbl = tk.Label(
            self.cards_container,
            text="No providers visible · Click AI▾ to enable",
            bg=self.palette.bg_card,
            fg=self.palette.text_muted,
            font=("Segoe UI", 8),
            pady=14,
        )

        # Analytics section: Daily stacked bar / area chart + GitHub-style activity heatmap
        self.charts_container = tk.Frame(self.scroll_inner, bg=self.palette.bg_root)
        self.daily_chart = DailyStackedBarCard(self.charts_container, self.palette)
        self.daily_chart.pack(fill="x", pady=(0, 4))
        self.daily_chart.bind("<Configure>", lambda _e: apply_concentric_round_rgn(self.daily_chart, radius=5), add="+")
        self.heatmap_card = ActivityHeatmapCard(self.charts_container, self.palette)
        self.heatmap_card.pack(fill="x", pady=(0, 3))
        self.heatmap_card.bind("<Configure>", lambda _e: apply_concentric_round_rgn(self.heatmap_card, radius=5), add="+")
        if self.show_charts:
            self.charts_container.pack(fill="x")

        self.footer = tk.Frame(self.expanded_frame, bg=self.palette.bg_root)
        self.footer.pack(fill="x", pady=(4, 0))
        self._bind_drag(self.footer)

        # Coding-font quota status display above Total / Updated
        self.status_banner_row = tk.Frame(self.footer, bg=self.palette.bg_card, padx=8, pady=2)
        self.status_banner_row.pack(fill="x", pady=(0, 3))
        self.status_banner_row.bind("<Configure>", lambda _e: apply_concentric_round_rgn(self.status_banner_row, radius=4), add="+")
        self._bind_drag(self.status_banner_row)
        self.status_banner_lbl = tk.Label(
            self.status_banner_row,
            text="> Let's build",
            bg=self.palette.bg_card,
            fg=self.palette.accent_fg,
            font=("Consolas", 9, "bold"),
            anchor="w",
        )
        self.status_banner_lbl.pack(side="left", fill="x", expand=True)
        self._bind_drag(self.status_banner_lbl)

        self.footer_bottom = tk.Frame(self.footer, bg=self.palette.bg_root)
        self.footer_bottom.pack(fill="x")
        self._bind_drag(self.footer_bottom)

        self.grand_total_lbl = tk.Label(
            self.footer_bottom,
            text="Total: 0",
            bg=self.palette.bg_root,
            fg=self.palette.text_primary,
            font=("Segoe UI Semibold", 9),
        )
        self.grand_total_lbl.pack(side="left")

        self.update_badge = tk.Label(
            self.footer_bottom,
            text="",
            bg="#14532D",
            fg="#86EFAC",
            font=("Segoe UI Semibold", 7),
            padx=5,
            pady=1,
            cursor="hand2",
        )
        self.update_badge.bind(
            "<Button-1>", lambda _e: webbrowser.open(self._available_update_url or RELEASES_PAGE_URL)
        )
        self._update_badge_tip = attach_tooltip(
            self.update_badge, "New version available! Click to open GitHub Releases"
        )

        # Bottom-right dynamic resize grip (always visible in pinned footer!)
        self.resize_grip = tk.Canvas(
            self.footer_bottom,
            width=12,
            height=12,
            bg=self.palette.bg_root,
            highlightthickness=0,
            cursor=platform_cursor("se"),
        )
        self.resize_grip.pack(side="right")
        self.resize_grip.bind("<Button-1>", lambda e: self._start_edge_resize(e, "se"))
        self.resize_grip.bind("<B1-Motion>", self._on_edge_resize)
        self.resize_grip.bind("<ButtonRelease-1>", self._end_edge_resize)
        self.resize_grip.bind("<Double-Button-1>", self._reset_size)
        attach_tooltip(self.resize_grip, "Drag any edge/corner to resize · Double-click to auto-fit")

        self.status_lbl = tk.Label(
            self.footer_bottom,
            text="Loading…",
            bg=self.palette.bg_root,
            fg=self.palette.text_muted,
            font=("Segoe UI", 8),
        )
        self.status_lbl.pack(side="right", padx=(0, 6))

        self.footer_center = tk.Frame(self.footer_bottom, bg=self.palette.bg_root)
        self.footer_center.pack(side="left", expand=True)
        self._bind_drag(self.footer_center)

        self.version_lbl = tk.Label(
            self.footer_center,
            text=f"v{APP_VERSION}",
            bg=self.palette.bg_root,
            fg=self.palette.text_dim,
            font=("Consolas", 7),
        )
        self.version_lbl.pack(side="left")
        self._bind_drag(self.version_lbl)
        attach_tooltip(self.version_lbl, f"Just a Token Meter v{APP_VERSION}")

    def _build_context_menu(self) -> None:
        self.menu = tk.Menu(
            self.root,
            tearoff=0,
            bg="#171C26",
            fg="#F1F5F9",
            activebackground="#2C364A",
            activeforeground="#F1F5F9",
            bd=0,
        )
        for tf in TIMEFRAMES:
            self.menu.add_command(
                label=f"Window: {TIMEFRAME_LABELS[tf]}",
                command=lambda t=tf: self._set_timeframe(t),
            )
        self.menu.add_separator()
        for ms in REFRESH_OPTIONS_MS:
            self.menu.add_command(
                label=f"Refresh every {ms // 1000}s",
                command=lambda m=ms: self._set_refresh_rate(m),
            )
        self.menu.add_separator()
        self.menu.add_command(label="Themes…", command=self._open_theme_dialog)
        self.menu.add_command(
            label="Toggle Colorblind-Safe Palette",
            command=lambda: self._update_theme_cfg(
                colorblind=not bool(self.theme_cfg.get("colorblind", False))
            ),
        )
        self.menu.add_command(label="Set Token Budgets…", command=self._open_budgets_dialog)
        self.menu.add_command(label="Toggle Model Breakdown", command=self._toggle_models)
        self.menu.add_command(label="Toggle Daily Chart & Heatmap", command=self._toggle_charts)
        self.menu.add_command(label="Switch Bar Mode (% Left / % Used)", command=self._toggle_bar_mode)
        self.menu.add_command(label="Switch Dashboard Look (Limits / Classic)", command=self._toggle_dashboard_style)
        self.menu.add_command(label="Toggle Compact Mode", command=self._toggle_compact)
        self.menu.add_command(label="Toggle Always on Top", command=self._toggle_pin)
        self.menu.add_command(label="Cycle Opacity", command=self._cycle_opacity)
        self.menu.add_command(label="Refresh Now", command=self.manual_refresh)
        self.menu.add_command(
            label=f"Check for Updates (v{APP_VERSION})…",
            command=lambda: self._trigger_update_check(silent=False),
        )
        self.menu.add_command(
            label="Copy Sync Diagnostics (Redacted)",
            command=self._copy_sync_diagnostics,
        )
        self.menu.add_command(
            label="Report Bug / Send Feedback…",
            command=lambda: webbrowser.open(ISSUES_CHOOSE_URL),
        )
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self._quit)

    def _on_card_interact(self, accent_color: str) -> None:
        if self.palette.interactive:
            self.root.configure(bg=accent_color)
            self._draw_corner_borders(override_color=accent_color)
            self._draw_top_strip(override_color=accent_color)

    def _on_scroll_inner_configure(self, _event: tk.Event[Any] | None = None) -> None:
        self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all"))

    def _on_scroll_canvas_configure(self, event: tk.Event[Any]) -> None:
        self.scroll_canvas.itemconfig(self._scroll_win_id, width=event.width)

    def _scroll_vertical(self, units: int, event: tk.Event[Any]) -> None:
        if self.compact:
            return
        if (event.state & 0x1) and event.widget is self.heatmap_card.canvas:
            if self.heatmap_card.hbar.winfo_ismapped():
                self.heatmap_card.canvas.xview_scroll(units, "units")
            return
        bbox = self.scroll_canvas.bbox("all")
        if not bbox:
            return
        if (bbox[3] - bbox[1]) > self.scroll_canvas.winfo_height() + 2:
            self.scroll_canvas.yview_scroll(units, "units")

    def _on_global_mousewheel(self, event: tk.Event[Any]) -> None:
        delta = -1 if event.delta > 0 else 1
        self._scroll_vertical(delta * 2, event)

    def _build_edge_resizers(self) -> None:
        """Creates sleek side resize handles (1-2px) and reinforced curved corner border handles (3px arcs)."""
        self._edge_handles: list[tk.Frame] = []
        self._corner_canvases: list[tuple[str, tk.Canvas]] = []
        side_specs = [
            ("n", platform_cursor("n"), {"relx": 0.0, "rely": 0.0, "relwidth": 1.0, "height": 2}),
            ("s", platform_cursor("s"), {"relx": 0.0, "rely": 1.0, "anchor": "sw", "relwidth": 1.0, "height": 2}),
            ("w", platform_cursor("w"), {"relx": 0.0, "rely": 0.0, "relheight": 1.0, "width": 2}),
            ("e", platform_cursor("e"), {"relx": 1.0, "rely": 0.0, "anchor": "ne", "relheight": 1.0, "width": 2}),
        ]
        for direction, cursor, place_kw in side_specs:
            h = tk.Frame(self.root, bg=self.palette.border, cursor=cursor)
            h.place(**place_kw)
            h.bind("<Button-1>", lambda e, d=direction: self._start_edge_resize(e, d))
            h.bind("<B1-Motion>", self._on_edge_resize)
            h.bind("<ButtonRelease-1>", self._end_edge_resize)
            h.bind("<Double-Button-1>", self._reset_size)
            self._edge_handles.append(h)

        corner_specs = [
            ("nw", platform_cursor("nw"), {"relx": 0.0, "rely": 0.0, "width": 12, "height": 12}),
            ("ne", platform_cursor("ne"), {"relx": 1.0, "rely": 0.0, "anchor": "ne", "width": 12, "height": 12}),
            ("sw", platform_cursor("sw"), {"relx": 0.0, "rely": 1.0, "anchor": "sw", "width": 12, "height": 12}),
            ("se", platform_cursor("se"), {"relx": 1.0, "rely": 1.0, "anchor": "se", "width": 12, "height": 12}),
        ]
        for direction, cursor, place_kw in corner_specs:
            c = tk.Canvas(
                self.root,
                width=12,
                height=12,
                bg=self.palette.bg_root,
                highlightthickness=0,
                bd=0,
                cursor=cursor,
            )
            c.place(**place_kw)
            c.bind("<Button-1>", lambda e, d=direction: self._start_edge_resize(e, d))
            c.bind("<B1-Motion>", self._on_edge_resize)
            c.bind("<ButtonRelease-1>", self._end_edge_resize)
            c.bind("<Double-Button-1>", self._reset_size)
            self._corner_canvases.append((direction, c))
        self._draw_corner_borders()

    def _draw_corner_borders(self, override_color: str | None = None) -> None:
        """Draws reinforced 3px rounded corner arcs (thicker than the 1-2px side borders)."""
        col = override_color or self.palette.border
        bg = self.palette.bg_root
        for direction, c in self._corner_canvases:
            c.config(bg=bg)
            c.delete("all")
            if direction == "nw":
                c.create_arc(1, 1, 20, 20, start=90, extent=90, style="arc", outline=col, width=3.2)
            elif direction == "ne":
                c.create_arc(-8, 1, 11, 20, start=0, extent=90, style="arc", outline=col, width=3.2)
            elif direction == "sw":
                c.create_arc(1, -8, 20, 11, start=180, extent=90, style="arc", outline=col, width=3.2)
            elif direction == "se":
                c.create_arc(-8, -8, 11, 11, start=270, extent=90, style="arc", outline=col, width=3.2)

    def _draw_resize_grip(self) -> None:
        p = self.palette
        self.resize_grip.config(bg=p.bg_root)
        self.resize_grip.delete("all")
        self.resize_grip.create_line(3, 11, 11, 3, fill=p.text_dim, width=1)
        self.resize_grip.create_line(7, 11, 11, 7, fill=p.text_muted, width=1)
        self.resize_grip.create_line(10, 11, 11, 10, fill=p.accent_fg, width=1)

    def _start_edge_resize(self, event: tk.Event[Any], direction: str) -> None:
        self._resize_dir = direction
        self._resize_start_x = event.x_root
        self._resize_start_y = event.y_root
        self._resize_start_win_x = self.root.winfo_x()
        self._resize_start_win_y = self.root.winfo_y()
        self._resize_start_w = max(340, self.root.winfo_width())
        self._resize_start_h = max(200, self.root.winfo_height())

    def _on_edge_resize(self, event: tk.Event[Any]) -> None:
        d = self._resize_dir
        if not d:
            return
        dx = event.x_root - self._resize_start_x
        dy = event.y_root - self._resize_start_y
        wl, wt, wr, wb = get_work_area(self.root)
        max_h = max(300, wb - wt - 12)

        x = self._resize_start_win_x
        y = self._resize_start_win_y
        w = self._resize_start_w
        h = self._resize_start_h

        if "e" in d:
            w = max(340, min(780, self._resize_start_w + dx))
        if "w" in d:
            new_w = max(340, min(780, self._resize_start_w - dx))
            x = self._resize_start_win_x + (self._resize_start_w - new_w)
            w = new_w
        if "s" in d:
            h = max(240, min(max_h, self._resize_start_h + dy))
        if "n" in d:
            new_h = max(240, min(max_h, self._resize_start_h - dy))
            y = max(wt, self._resize_start_win_y + (self._resize_start_h - new_h))
            h = new_h

        self.window_width = w
        self._custom_height = h
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _end_edge_resize(self, _event: tk.Event[Any]) -> None:
        self._resize_dir = ""
        self.cfg["x"] = self.root.winfo_x()
        self.cfg["y"] = self.root.winfo_y()
        self.cfg["window_width"] = self.window_width
        save_config(self.cfg)

    def _reset_size(self, _event: tk.Event[Any] | None = None) -> None:
        self._custom_height = None
        self.window_width = 396
        self.cfg["window_width"] = self.window_width
        save_config(self.cfg)
        self._fit_window()

    def _apply_theme(self, palette: ThemePalette) -> None:
        self.palette = palette
        self.root.configure(bg=palette.border)
        self.outer.config(bg=palette.bg_root)
        self.top_strip.config(bg=palette.bg_root)
        self.container.config(bg=palette.bg_root)
        self.header.config(bg=palette.bg_root)
        self.title_wrap.config(bg=palette.bg_root)
        self.title_t_lbl.config(bg=palette.bg_root, fg=palette.text_primary)
        self.title_lbl.config(bg=palette.bg_root, fg=palette.text_primary)
        self.live_lbl.config(bg=palette.bg_root)
        self.ctrl_frame.config(bg=palette.bg_root)

        for btn in (
            self.filter_btn,
            self.theme_btn,
            self.cap_btn,
            self.refresh_btn,
            self.opacity_btn,
            self.compact_btn,
            self.close_btn,
        ):
            btn.config(bg=palette.bg_root, fg=palette.text_secondary)

        self.models_btn.config(
            bg=palette.bg_root,
            fg=palette.accent_fg if self.show_models else palette.text_muted,
        )
        self.viz_btn.config(
            bg=palette.bg_root,
            fg=palette.accent_fg if self.show_charts else palette.text_muted,
        )
        self.pin_btn.config(
            bg=palette.bg_root,
            fg=palette.accent_fg if self.always_on_top else palette.text_muted,
        )

        self.compact_frame.config(bg=palette.bg_root)
        self.compact_pills_container.config(bg=palette.bg_root)
        for agent_k, cp in self.compact_pills.items():
            pcol = provider_color(agent_k, cp["base_col"], palette.colorblind)
            cp["border"].config(bg=palette.border)
            cp["panel"].config(bg=palette.bg_card)
            cp["top"].config(bg=palette.bg_card)
            cp["bot"].config(bg=palette.bg_card)
            cp["logo"].config(bg=palette.bg_card)
            cp["logo"].delete("all")
            draw_provider_logo(cp["logo"], cp["logo_kind"], pcol, palette.bg_card, size=16)
            cp["pct_lbl"].config(bg=palette.bg_card)
            cp["tok_lbl"].config(bg=palette.bg_card, fg=palette.text_secondary)
            cp["eta_lbl"].config(bg=palette.bg_card, fg=palette.text_muted)
            cp["bar"].config(bg=palette.bg_card)
            self._redraw_compact_bar(cp, palette)

        self.expanded_frame.config(bg=palette.bg_root)
        self.scroll_canvas.config(bg=palette.bg_root)
        self.scroll_inner.config(bg=palette.bg_root)
        self.cards_container.config(bg=palette.bg_root)
        self.empty_lbl.config(bg=palette.bg_card, fg=palette.text_muted)
        for h in self._edge_handles:
            h.config(bg=palette.border)
        self._draw_corner_borders()
        apply_window_rounding(self.root, small=False, border_hex=palette.border)
        self.tf_row.config(bg=palette.bg_root)
        for key, btn in self.tf_buttons.items():
            active = key == self.timeframe
            btn.config(
                bg=palette.bg_pill_active if active else palette.bg_pill,
                fg=palette.text_primary if active else palette.text_secondary,
            )

        for card in self.cards.values():
            card.apply_theme(palette)

        self.charts_container.config(bg=palette.bg_root)
        self.daily_chart.apply_theme(palette)
        self.heatmap_card.apply_theme(palette)

        self.footer.config(bg=palette.bg_root)
        self.footer_bottom.config(bg=palette.bg_root)
        self.footer_center.config(bg=palette.bg_root)
        self.status_banner_row.config(bg=palette.bg_card)
        self.status_banner_lbl.config(bg=palette.bg_card)
        self.grand_total_lbl.config(bg=palette.bg_root, fg=palette.text_primary)
        self.version_lbl.config(bg=palette.bg_root, fg=palette.text_dim)
        draw_bug_icon(self.bug_btn, palette.text_secondary, palette.bg_root)
        self.status_lbl.config(bg=palette.bg_root, fg=palette.text_muted)

        self._draw_gauge_icon()
        self._draw_eye_o()
        self._draw_top_strip()
        self._draw_resize_grip()

        # Show/hide scenic backdrop banner for Backgrounds mode
        if palette.mode == "backgrounds":
            self.scenic_banner.set_scene(palette.bg_scene or "galactic")
            if not self.scenic_banner.winfo_ismapped():
                self.scenic_banner.pack(fill="x", before=self.container)
                self._fit_window()
        else:
            if self.scenic_banner.winfo_ismapped():
                self.scenic_banner.pack_forget()
                self._fit_window()

    def _update_theme_cfg(self, **updates: Any) -> None:
        self.theme_cfg.update(updates)
        self.cfg["theme"] = self.theme_cfg
        save_config(self.cfg)
        self._apply_theme(resolve_palette(self.theme_cfg, self._anim_phase))
        self._sync_animation_loop()

    def _sync_animation_loop(self) -> None:
        if self._anim_job is not None:
            try:
                self.root.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None
        if self._bg_job is not None:
            try:
                self.root.after_cancel(self._bg_job)
            except Exception:
                pass
            self._bg_job = None
        mode = self.theme_cfg.get("mode")
        if mode == "animated":
            self._anim_job = self.root.after(ANIM_TICK_MS, self._tick_animation)
        elif mode == "backgrounds":
            self._bg_job = self.root.after(65, self._tick_background_scene)

    def _apply_accent_frame(self, palette: ThemePalette) -> None:
        """Lightweight flicker-free accent update for Animated & Day-to-Night ticks (no chart/heatmap rebuild)."""
        self.palette = palette
        self.root.configure(bg=palette.border)
        for h in self._edge_handles:
            h.config(bg=palette.border)
        self._draw_corner_borders()
        self.models_btn.config(fg=palette.accent_fg if self.show_models else palette.text_muted)
        self.viz_btn.config(fg=palette.accent_fg if self.show_charts else palette.text_muted)
        self.pin_btn.config(fg=palette.accent_fg if self.always_on_top else palette.text_muted)
        self._draw_top_strip()
        self._draw_gauge_icon()
        for card in self.cards.values():
            card._palette = palette
            card.bar_5h._palette = palette
            card.bar_7d._palette = palette
            card.bar_5h._redraw()
            card.bar_7d._redraw()

    def _tick_background_scene(self) -> None:
        self._bg_job = None
        if self.theme_cfg.get("mode") != "backgrounds":
            return
        self._bg_time += 0.065
        self.scenic_banner.render(self._bg_time)
        if self.theme_cfg.get("bg_scene") == "day_night" and int(self._bg_time * 10) % 5 == 0:
            self._anim_phase = (self._bg_time * 0.045) % 1.0
            self._apply_accent_frame(resolve_palette(self.theme_cfg, self._anim_phase))
        self._bg_job = self.root.after(65, self._tick_background_scene)

    def _tick_animation(self) -> None:
        self._anim_job = None
        if self.theme_cfg.get("mode") != "animated":
            return
        self._anim_phase = (self._anim_phase + 0.010) % 1.0
        self._apply_accent_frame(resolve_palette(self.theme_cfg, self._anim_phase))
        self._anim_job = self.root.after(ANIM_TICK_MS, self._tick_animation)

    def _is_focus_in_window(self, win: tk.Toplevel) -> bool:
        try:
            focused = win.focus_get()
            if focused is None:
                return False
            return focused.winfo_toplevel() is win
        except Exception:
            return False

    def _on_root_click_dismiss_dropdowns(self, event: tk.Event[Any]) -> None:
        if self._picking_color:
            return
        if self._theme_win is None and self._budgets_win is None:
            return
        w = getattr(event, "widget", None)
        if w in (self.theme_btn, self.cap_btn):
            return
        try:
            top = w.winfo_toplevel() if w is not None else None
            if top is self._theme_win or top is self._budgets_win:
                return
        except Exception:
            pass
        self._close_dropdowns()

    def _close_dropdowns(self) -> None:
        for attr in ("_theme_win", "_budgets_win"):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    if w.winfo_exists():
                        w.destroy()
                except Exception:
                    pass
                setattr(self, attr, None)

    def _anchor_dropdown(self, win: tk.Toplevel, anchor_widget: tk.Widget) -> None:
        """Positions a frameless dropdown cleanly right below `anchor_widget`, clamped inside work area."""
        win.update_idletasks()
        wl, wt, wr, wb = get_work_area(
            self.root, point=(anchor_widget.winfo_rootx(), anchor_widget.winfo_rooty())
        )
        dw = win.winfo_reqwidth()
        dh = win.winfo_reqheight()
        # Align right edge of dropdown with right edge of main widget for clean flush look
        win_right = self.root.winfo_rootx() + self.root.winfo_width()
        x = min(wr - dw - 4, max(wl + 4, win_right - dw))
        y = anchor_widget.winfo_rooty() + anchor_widget.winfo_height() + 6
        if y + dh > wb - 4:
            y = max(wt + 4, anchor_widget.winfo_rooty() - dh - 6)
        win.geometry(f"+{x}+{y}")
        apply_window_rounding(win, small=True, border_hex=self.palette.border)

    def _open_theme_dialog(self) -> None:
        if self._theme_win is not None and self._theme_win.winfo_exists():
            self._close_dropdowns()
            return
        self._close_dropdowns()

        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.configure(bg=self.palette.border)
        win.attributes("-topmost", True)
        self._theme_win = win

        body = tk.Frame(win, bg="#11151E")
        body.pack(fill="both", expand=True, padx=1, pady=1)

        hdr = tk.Frame(body, bg="#11151E")
        hdr.pack(fill="x", padx=12, pady=(8, 4))
        tk.Label(
            hdr,
            text="THEME STUDIO",
            bg="#11151E",
            fg="#F1F5F9",
            font=("Segoe UI Semibold", 9),
        ).pack(side="left")
        close_x = tk.Label(
            hdr,
            text="×",
            bg="#11151E",
            fg="#94A3B8",
            font=("Segoe UI", 10, "bold"),
            padx=4,
            cursor="hand2",
        )
        close_x.bind("<Button-1>", lambda _e: self._close_dropdowns())
        close_x.pack(side="right")

        # 5 Mode selector row
        mode_row = tk.Frame(body, bg="#11151E")
        mode_row.pack(fill="x", padx=12, pady=(0, 6))

        options_container = tk.Frame(body, bg="#161C28", padx=10, pady=8)
        options_container.pack(fill="both", expand=True, padx=12, pady=(0, 8))

        mode_btns: dict[str, tk.Button] = {}

        def _render_mode_options() -> None:
            cur_mode = self.theme_cfg.get("mode", "single")
            for m, b in mode_btns.items():
                active = m == cur_mode
                b.config(
                    bg="#2C3850" if active else "#1B2230",
                    fg="#F8FAFC" if active else "#94A3B8",
                )

            for child in options_container.winfo_children():
                child.destroy()

            if cur_mode == "single":
                tk.Label(
                    options_container,
                    text="Pick a single accent color:",
                    bg="#161C28",
                    fg="#94A3B8",
                    font=("Segoe UI", 8),
                ).pack(anchor="w", pady=(0, 6))
                sw_row = tk.Frame(options_container, bg="#161C28")
                sw_row.pack(fill="x", pady=(0, 8))
                for name, hex_c in SINGLE_SWATCHES:
                    tk.Button(
                        sw_row,
                        text=name,
                        bg=hex_c,
                        fg=pick_readable_fg(hex_c),
                        font=("Segoe UI Semibold", 8),
                        relief="flat",
                        padx=6,
                        pady=3,
                        cursor="hand2",
                        command=lambda c=hex_c: self._update_theme_cfg(mode="single", single_color=c),
                    ).pack(side="left", padx=2)

                def _pick_single() -> None:
                    self._picking_color = True
                    try:
                        _, hx = colorchooser.askcolor(
                            color=self.theme_cfg.get("single_color", "#38BDF8"),
                            parent=win,
                            title="Choose Single Theme Color",
                        )
                    finally:
                        self._picking_color = False
                    if hx:
                        self._update_theme_cfg(mode="single", single_color=hx)

                tk.Button(
                    options_container,
                    text="Pick Custom Color…",
                    bg="#253046",
                    fg="#F1F5F9",
                    relief="flat",
                    padx=10,
                    pady=4,
                    cursor="hand2",
                    command=_pick_single,
                ).pack(anchor="w")

            elif cur_mode == "gradient":
                tk.Label(
                    options_container,
                    text="Direction pattern:",
                    bg="#161C28",
                    fg="#94A3B8",
                    font=("Segoe UI", 8),
                ).pack(anchor="w", pady=(0, 4))
                dir_row = tk.Frame(options_container, bg="#161C28")
                dir_row.pack(fill="x", pady=(0, 8))
                cur_dir = self.theme_cfg.get("gradient_dir", "horizontal")
                for d in GRADIENT_DIRECTIONS:
                    tk.Button(
                        dir_row,
                        text=GRADIENT_DIR_LABELS[d],
                        bg="#2C3850" if d == cur_dir else "#1F2737",
                        fg="#F8FAFC" if d == cur_dir else "#94A3B8",
                        font=("Segoe UI", 8),
                        relief="flat",
                        padx=5,
                        pady=3,
                        cursor="hand2",
                        command=lambda gd=d: (
                            self._update_theme_cfg(mode="gradient", gradient_dir=gd),
                            _render_mode_options(),
                        ),
                    ).pack(side="left", padx=2)

                tk.Label(
                    options_container,
                    text="Presets or custom start / end colors:",
                    bg="#161C28",
                    fg="#94A3B8",
                    font=("Segoe UI", 8),
                ).pack(anchor="w", pady=(0, 4))
                pr_row = tk.Frame(options_container, bg="#161C28")
                pr_row.pack(fill="x", pady=(0, 6))
                for pname, (c1, c2) in GRADIENT_PRESETS.items():
                    tk.Button(
                        pr_row,
                        text=pname,
                        bg=c1,
                        fg="#0B1018",
                        font=("Segoe UI Semibold", 8),
                        relief="flat",
                        padx=8,
                        pady=3,
                        cursor="hand2",
                        command=lambda a=c1, b=c2: self._update_theme_cfg(
                            mode="gradient", gradient_start=a, gradient_end=b
                        ),
                    ).pack(side="left", padx=2)

                pick_row = tk.Frame(options_container, bg="#161C28")
                pick_row.pack(fill="x")

                def _pick_grad(key: str) -> None:
                    self._picking_color = True
                    try:
                        _, hx = colorchooser.askcolor(
                            color=self.theme_cfg.get(key, "#38BDF8"),
                            parent=win,
                            title="Choose Gradient Color",
                        )
                    finally:
                        self._picking_color = False
                    if hx:
                        self._update_theme_cfg(mode="gradient", **{key: hx})

                tk.Button(
                    pick_row,
                    text="Start Color…",
                    bg="#253046",
                    fg="#F1F5F9",
                    relief="flat",
                    padx=8,
                    pady=3,
                    cursor="hand2",
                    command=lambda: _pick_grad("gradient_start"),
                ).pack(side="left", padx=(0, 6))
                tk.Button(
                    pick_row,
                    text="End Color…",
                    bg="#253046",
                    fg="#F1F5F9",
                    relief="flat",
                    padx=8,
                    pady=3,
                    cursor="hand2",
                    command=lambda: _pick_grad("gradient_end"),
                ).pack(side="left")

            elif cur_mode == "seasons":
                tk.Label(
                    options_container,
                    text="4-Season default theme set:",
                    bg="#161C28",
                    fg="#94A3B8",
                    font=("Segoe UI", 8),
                ).pack(anchor="w", pady=(0, 6))
                s_row = tk.Frame(options_container, bg="#161C28")
                s_row.pack(fill="x")
                cur_s = self.theme_cfg.get("season", "spring")
                for skey in ("spring", "summer", "fall", "winter"):
                    sp = SEASON_PALETTES[skey]
                    tk.Button(
                        s_row,
                        text=sp["label"],
                        bg=sp["accent"] if skey == cur_s else sp["bg_pill"],
                        fg="#0B1018" if skey == cur_s else sp["text_primary"],
                        font=("Segoe UI Semibold", 8),
                        relief="flat",
                        padx=10,
                        pady=5,
                        cursor="hand2",
                        command=lambda s=skey: (
                            self._update_theme_cfg(mode="seasons", season=s),
                            _render_mode_options(),
                        ),
                    ).pack(side="left", padx=3)

            elif cur_mode == "animated":
                tk.Label(
                    options_container,
                    text="Looped animated theme style:",
                    bg="#161C28",
                    fg="#94A3B8",
                    font=("Segoe UI", 8),
                ).pack(anchor="w", pady=(0, 6))
                a_row = tk.Frame(options_container, bg="#161C28")
                a_row.pack(fill="x")
                cur_a = self.theme_cfg.get("anim_style", "aurora")
                for akey in ANIMATION_STYLES:
                    tk.Button(
                        a_row,
                        text=ANIMATION_STYLE_LABELS[akey],
                        bg="#2C3850" if akey == cur_a else "#1F2737",
                        fg="#F8FAFC" if akey == cur_a else "#94A3B8",
                        font=("Segoe UI Semibold", 8),
                        relief="flat",
                        padx=8,
                        pady=5,
                        cursor="hand2",
                        command=lambda a=akey: (
                            self._update_theme_cfg(mode="animated", anim_style=a),
                            _render_mode_options(),
                        ),
                    ).pack(side="left", padx=3)

            elif cur_mode == "interactive":
                tk.Label(
                    options_container,
                    text="Hover over any card to illuminate · Click to pulse.",
                    bg="#161C28",
                    fg="#CBD5E1",
                    font=("Segoe UI", 8),
                ).pack(anchor="w", pady=(0, 6))
                sw_row = tk.Frame(options_container, bg="#161C28")
                sw_row.pack(fill="x")
                for name, hex_c in SINGLE_SWATCHES:
                    tk.Button(
                        sw_row,
                        text=name,
                        bg=hex_c,
                        fg=pick_readable_fg(hex_c),
                        font=("Segoe UI Semibold", 8),
                        relief="flat",
                        padx=6,
                        pady=3,
                        cursor="hand2",
                        command=lambda c=hex_c: self._update_theme_cfg(
                            mode="interactive", interactive_accent=c
                        ),
                    ).pack(side="left", padx=2)

            elif cur_mode == "backgrounds":
                tk.Label(
                    options_container,
                    text="Animated scenic background:",
                    bg="#161C28",
                    fg="#94A3B8",
                    font=("Segoe UI", 8),
                ).pack(anchor="w", pady=(0, 6))
                bg_row = tk.Frame(options_container, bg="#161C28")
                bg_row.pack(fill="x")
                cur_bg = self.theme_cfg.get("bg_scene", "galactic")
                for skey in BACKGROUND_SCENES:
                    tk.Button(
                        bg_row,
                        text=BACKGROUND_SCENE_LABELS[skey],
                        bg="#2C3850" if skey == cur_bg else "#1F2737",
                        fg="#F8FAFC" if skey == cur_bg else "#94A3B8",
                        font=("Segoe UI Semibold", 8),
                        relief="flat",
                        padx=7,
                        pady=4,
                        cursor="hand2",
                        command=lambda sc=skey: (
                            self._update_theme_cfg(mode="backgrounds", bg_scene=sc),
                            _render_mode_options(),
                        ),
                    ).pack(side="left", padx=2)

            self._anchor_dropdown(win, self.theme_btn)

        for m in THEME_MODES:
            b = tk.Button(
                mode_row,
                text=THEME_MODE_LABELS[m],
                font=("Segoe UI Semibold", 8),
                relief="flat",
                padx=7,
                pady=3,
                cursor="hand2",
                command=lambda mode_key=m: (
                    self._update_theme_cfg(mode=mode_key),
                    _render_mode_options(),
                ),
            )
            b.pack(side="left", padx=2)
            mode_btns[m] = b

        cb_bar = tk.Frame(body, bg="#161C28", padx=10, pady=6)
        cb_bar.pack(fill="x", padx=12, pady=(0, 10))
        cb_var = tk.BooleanVar(value=bool(self.theme_cfg.get("colorblind", False)))

        def _toggle_cb() -> None:
            self._update_theme_cfg(colorblind=bool(cb_var.get()))

        tk.Checkbutton(
            cb_bar,
            text="Colorblind-Safe Palette (Okabe-Ito)",
            variable=cb_var,
            command=_toggle_cb,
            bg="#161C28",
            fg="#E2E8F0",
            selectcolor="#11151E",
            activebackground="#161C28",
            activeforeground="#F8FAFC",
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(anchor="w")

        _render_mode_options()
        win.bind("<Escape>", lambda _e: self._close_dropdowns())
        win.bind(
            "<FocusOut>",
            lambda _e: win.after(
                140,
                lambda: self._close_dropdowns()
                if (not self._picking_color and self._theme_win is win and not self._is_focus_in_window(win))
                else None,
            ),
        )
        win.focus_force()

    def _show_context_menu(self, event: tk.Event[Any]) -> None:
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _fit_window(self) -> None:
        self.scroll_inner.update_idletasks()
        self.root.update_idletasks()
        wl, wt, wr, wb = get_work_area(self.root)
        work_h = max(320, wb - wt - 16)
        if self.compact:
            w = max(360, self.window_width)
            h = self.root.winfo_reqheight()
        else:
            w = self.window_width
            # Measure actual header + tf_row + scroll_inner + footer height
            chrome_h = (
                self.top_strip.winfo_reqheight()
                + self.header.winfo_reqheight()
                + self.tf_row.winfo_reqheight()
                + self.footer.winfo_reqheight()
                + (self.scenic_banner.winfo_reqheight() + 4 if self.scenic_banner.winfo_ismapped() else 0)
                + 38
            )
            inner_h = self.scroll_inner.winfo_reqheight()
            natural_h = chrome_h + inner_h
            if self._custom_height is not None:
                h = min(work_h, self._custom_height)
            else:
                h = min(work_h, natural_h)

        if self._is_peeking_hidden and self._dock_full_geom is not None:
            # Hidden peek strip: remember the new full size, leave the strip where it is
            fx, fy, _fw, _fh = self._dock_full_geom
            if self._docked_edge == "bottom":
                fy = wb - h
            self._dock_full_geom = (fx, fy, w, h)
            self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all"))
            return
        x = self.root.winfo_x()
        y = self.root.winfo_y()
        if self.edge_peek and self._docked_edge in ("top", "bottom"):
            # Stay flush with the docked edge (the bottom edge already sits above the taskbar)
            y = wt if self._docked_edge == "top" else wb - h
            self._dock_full_geom = (x, y, w, h)
        # Keep widget strictly within its current monitor's usable work area
        elif y + h > wb - 8:
            y = max(wt + 4, wb - h - 8)
        elif y < wt:
            y = wt + 4
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all"))
        if not self.compact and natural_h <= h + 4:
            self.scroll_canvas.yview_moveto(0.0)

    def _apply_mode(self) -> None:
        if self.compact:
            self.expanded_frame.pack_forget()
            self.compact_frame.pack(fill="x")
            self.compact_btn.config(text="▸")
        else:
            self.compact_frame.pack_forget()
            self.expanded_frame.pack(fill="both", expand=True)
            self.compact_btn.config(text="▾")
            for card in self.cards.values():
                card.set_models_visible(self.show_models)
        self._fit_window()

    def _set_timeframe(self, tf: str) -> None:
        if tf not in TIMEFRAMES:
            return
        self.timeframe = tf
        self.cfg["timeframe"] = tf
        save_config(self.cfg)
        for key, btn in self.tf_buttons.items():
            active = key == tf
            btn.config(
                bg=self.palette.bg_pill_active if active else self.palette.bg_pill,
                fg=self.palette.text_primary if active else self.palette.text_secondary,
            )
        self.compact_tf_lbl.config(text=TIMEFRAME_LABELS[tf])
        self.trigger_refresh()

    def _cycle_timeframe(self) -> None:
        idx = (TIMEFRAMES.index(self.timeframe) + 1) % len(TIMEFRAMES)
        self._set_timeframe(TIMEFRAMES[idx])

    def _set_refresh_rate(self, ms: int) -> None:
        self.refresh_ms = ms
        self.cfg["refresh_ms"] = ms
        save_config(self.cfg)
        self.live_lbl.config(text=f"● {ms // 1000}s")
        self._arm_refresh_timer()

    def _cycle_refresh_rate(self) -> None:
        idx = (REFRESH_OPTIONS_MS.index(self.refresh_ms) + 1) % len(REFRESH_OPTIONS_MS)
        self._set_refresh_rate(REFRESH_OPTIONS_MS[idx])

    def _toggle_models(self) -> None:
        self.show_models = not self.show_models
        self.cfg["show_models"] = self.show_models
        save_config(self.cfg)
        self.models_btn.config(
            fg=self.palette.accent_fg if self.show_models else self.palette.text_muted
        )
        if not self.compact:
            self._custom_height = None
            for card in self.cards.values():
                card.set_models_visible(self.show_models)
            self.scroll_canvas.yview_moveto(0.0)
            self._fit_window()

    def _toggle_charts(self) -> None:
        self.show_charts = not self.show_charts
        self.cfg["show_charts"] = self.show_charts
        save_config(self.cfg)
        self.viz_btn.config(
            fg=self.palette.accent_fg if self.show_charts else self.palette.text_muted
        )
        if not self.compact:
            self._custom_height = None
            if self.show_charts:
                if not self.charts_container.winfo_ismapped():
                    self.charts_container.pack(fill="x")
            else:
                if self.charts_container.winfo_ismapped():
                    self.charts_container.pack_forget()
            self.scroll_canvas.yview_moveto(0.0)
            self._fit_window()

    def _set_bar_mode(self, mode: str) -> None:
        if mode not in ("left", "used") or mode == self.bar_mode:
            return
        self.bar_mode = mode
        self.cfg["bar_mode"] = mode
        save_config(self.cfg)
        for card in self.cards.values():
            card.set_display_options(self.bar_mode, self.dashboard_style)
        self._refresh_compact_pills()

    def _refresh_compact_pills(self) -> None:
        if not self._summaries:
            return
        total_5h_all = sum(s.window_5h_tokens for s in self._summaries)
        warn_amber = COLORBLIND_WARN_AMBER if self.palette.colorblind else WARN_AMBER
        warn_red = COLORBLIND_WARN_RED if self.palette.colorblind else WARN_RED
        for s in self._summaries:
            cp = self.compact_pills.get(s.agent)
            if not cp:
                continue
            pcol = provider_color(s.agent, s.accent_color, self.palette.colorblind)
            is_ref = s.agent in self._refreshed_agents
            is_best = self._best_provider == s.agent
            if s.avail_5h_pct is not None:
                avail = max(0.0, min(100.0, float(s.avail_5h_pct)))
                disp_pct = avail if self.bar_mode == "left" else max(0.0, min(100.0, 100.0 - avail))
                prefix = "" if s.limit_5h_is_live else "~"
                ref_cue = "✦ " if is_ref else ("★ " if is_best else "")
                if avail < 20.0:
                    txt_col, bar_col, pct_txt = warn_red, warn_red, f"! {prefix}{disp_pct:.0f}%"
                    cp["is_critical"] = True
                elif avail <= 25.0:
                    txt_col, bar_col, pct_txt = warn_amber, warn_amber, f"{prefix}{disp_pct:.0f}%"
                    cp["is_critical"] = False
                else:
                    txt_col = "#4ADE80" if is_ref else self.palette.text_primary
                    bar_col = pcol
                    pct_txt = f"{ref_cue}{prefix}{disp_pct:.0f}%"
                    cp["is_critical"] = False
                cp["pct_lbl"].config(text=pct_txt, fg=txt_col)
                cp["ratio"] = disp_pct / 100.0
                cp["bar_color"] = bar_col
            else:
                cp["pct_lbl"].config(text="5h", fg=self.palette.text_muted)
                cp["ratio"] = (s.window_5h_tokens / total_5h_all) if total_5h_all > 0 else 0.0
                cp["bar_color"] = pcol
                cp["is_critical"] = False
            self._redraw_compact_bar(cp, self.palette)

    def _toggle_bar_mode(self) -> None:
        self._set_bar_mode("used" if self.bar_mode == "left" else "left")

    def _set_dashboard_style(self, style: str) -> None:
        if style not in ("classic", "limits") or style == self.dashboard_style:
            return
        self.dashboard_style = style
        self.cfg["dashboard_style"] = style
        save_config(self.cfg)
        self._custom_height = None
        for card in self.cards.values():
            card.set_display_options(self.bar_mode, self.dashboard_style)
        self._fit_window()

    def _toggle_dashboard_style(self) -> None:
        self._set_dashboard_style("classic" if self.dashboard_style == "limits" else "limits")

    def _open_budgets_dialog(self) -> None:
        if self._budgets_win is not None and self._budgets_win.winfo_exists():
            self._close_dropdowns()
            return
        self._close_dropdowns()

        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.configure(bg=self.palette.border)
        win.attributes("-topmost", True)
        self._budgets_win = win

        body = tk.Frame(win, bg=self.palette.bg_root)
        body.pack(fill="both", expand=True, padx=1, pady=1)

        tk.Label(
            body,
            text="5h & Weekly Caps (Millions · 0 = hide %)",
            bg=self.palette.bg_root,
            fg=self.palette.text_primary,
            font=("Segoe UI Semibold", 8),
            padx=12,
        ).grid(row=0, column=0, columnspan=5, sticky="w", pady=(8, 2))

        tk.Label(
            body,
            text="Reads local Codex/Orca/Claude caches automatically (offline).\nFor manual calibration, enter official % left or use CLI Sync below.",
            bg=self.palette.bg_root,
            fg=self.palette.text_muted,
            font=("Segoe UI", 7),
            justify="left",
            padx=12,
        ).grid(row=1, column=0, columnspan=5, sticky="w", pady=(0, 6))

        tk.Label(
            body, text="Provider", bg=self.palette.bg_root, fg=self.palette.text_muted, font=("Segoe UI Semibold", 8)
        ).grid(row=2, column=0, padx=(12, 6), pady=2, sticky="w")
        tk.Label(
            body, text="5h (M)", bg=self.palette.bg_root, fg=self.palette.text_muted, font=("Segoe UI Semibold", 8)
        ).grid(row=2, column=1, padx=4, pady=2)
        tk.Label(
            body, text="Wk (M)", bg=self.palette.bg_root, fg=self.palette.text_muted, font=("Segoe UI Semibold", 8)
        ).grid(row=2, column=2, padx=4, pady=2)
        tk.Label(
            body, text="5h %left", bg=self.palette.bg_root, fg=self.palette.text_muted, font=("Segoe UI Semibold", 8)
        ).grid(row=2, column=3, padx=4, pady=2)
        tk.Label(
            body, text="Wk %left", bg=self.palette.bg_root, fg=self.palette.text_muted, font=("Segoe UI Semibold", 8)
        ).grid(row=2, column=4, padx=(4, 12), pady=2)

        limits = self.cfg.get("custom_limits") or {}
        summaries_by_agent = {s.agent: s for s in self._summaries}
        entries: dict[str, tuple[tk.Entry, tk.Entry, tk.Entry, tk.Entry]] = {}
        for row_idx, (key, label) in enumerate((("claude", "Claude"), ("gemini", "Google AI")), start=3):
            cur = limits.get(key) or DEFAULT_CUSTOM_LIMITS[key]
            tk.Label(
                body, text=label, bg=self.palette.bg_root, fg=self.palette.text_primary, font=("Segoe UI", 9)
            ).grid(row=row_idx, column=0, padx=(12, 6), pady=4, sticky="w")
            e5 = tk.Entry(
                body, width=7, bg=self.palette.bg_card, fg=self.palette.text_primary, insertbackground=self.palette.text_primary, relief="flat"
            )
            e5.insert(0, str(round(int(cur.get("5h_tokens") or 0) / 1_000_000, 1)))
            e5.grid(row=row_idx, column=1, padx=4, pady=4)
            e7 = tk.Entry(
                body, width=7, bg=self.palette.bg_card, fg=self.palette.text_primary, insertbackground=self.palette.text_primary, relief="flat"
            )
            e7.insert(0, str(round(int(cur.get("7d_tokens") or 0) / 1_000_000, 1)))
            e7.grid(row=row_idx, column=2, padx=4, pady=4)
            p5 = tk.Entry(
                body, width=6, bg=self.palette.bg_card, fg=self.palette.accent_fg, insertbackground=self.palette.text_primary, relief="flat"
            )
            p5.grid(row=row_idx, column=3, padx=4, pady=4)
            p7 = tk.Entry(
                body, width=6, bg=self.palette.bg_card, fg=self.palette.accent_fg, insertbackground=self.palette.text_primary, relief="flat"
            )
            p7.grid(row=row_idx, column=4, padx=(4, 12), pady=4)
            entries[key] = (e5, e7, p5, p7)

        def _save() -> None:
            new_limits: dict[str, dict[str, int]] = {}
            for key, (e5, e7, p5, p7) in entries.items():
                summ = summaries_by_agent.get(key)
                try:
                    v5 = max(0, int(float(e5.get().strip() or "0") * 1_000_000))
                except ValueError:
                    v5 = DEFAULT_CUSTOM_LIMITS[key]["5h_tokens"]
                try:
                    v7 = max(0, int(float(e7.get().strip() or "0") * 1_000_000))
                except ValueError:
                    v7 = DEFAULT_CUSTOM_LIMITS[key]["7d_tokens"]

                # If user entered an official "% left", auto-calibrate cap from current window tokens
                p5_txt = p5.get().strip().rstrip("%")
                if p5_txt and summ and summ.window_5h_tokens > 0:
                    try:
                        avail5 = max(0.5, min(99.5, float(p5_txt)))
                        used_frac = (100.0 - avail5) / 100.0
                        v5 = max(1_000_000, int(summ.window_5h_tokens / used_frac))
                    except ValueError:
                        pass
                p7_txt = p7.get().strip().rstrip("%")
                if p7_txt and summ and summ.window_7d_tokens > 0:
                    try:
                        avail7 = max(0.5, min(99.5, float(p7_txt)))
                        used_frac = (100.0 - avail7) / 100.0
                        v7 = max(1_000_000, int(summ.window_7d_tokens / used_frac))
                    except ValueError:
                        pass

                new_limits[key] = {"5h_tokens": v5, "7d_tokens": v7}
            self.cfg["custom_limits"] = new_limits
            self.cfg["limits_version"] = 2
            self.collector.custom_limits = new_limits
            save_config(self.cfg)
            self._close_dropdowns()
            self.trigger_refresh()

        def _reset_defaults() -> None:
            for key, (e5, e7, p5, p7) in entries.items():
                d = DEFAULT_CUSTOM_LIMITS[key]
                e5.delete(0, "end")
                e5.insert(0, str(round(d["5h_tokens"] / 1_000_000, 1)))
                e7.delete(0, "end")
                e7.insert(0, str(round(d["7d_tokens"] / 1_000_000, 1)))
                p5.delete(0, "end")
                p7.delete(0, "end")

        btn_row = tk.Frame(body, bg=self.palette.bg_root)
        btn_row.grid(row=5, column=0, columnspan=5, pady=(8, 6))
        tk.Button(
            btn_row,
            text="Save / Calibrate",
            command=_save,
            bg=self.palette.bg_pill_active,
            fg=self.palette.text_primary,
            relief="flat",
            padx=12,
            pady=3,
            cursor="hand2",
        ).pack(side="left", padx=4)
        tk.Button(
            btn_row,
            text="Defaults",
            command=_reset_defaults,
            bg=self.palette.bg_pill,
            fg=self.palette.text_secondary,
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
        ).pack(side="left", padx=4)
        tk.Button(
            btn_row,
            text="Cancel",
            command=self._close_dropdowns,
            bg=self.palette.bg_pill,
            fg=self.palette.text_secondary,
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
        ).pack(side="left", padx=4)

        sync_row = tk.Frame(body, bg=self.palette.bg_card, padx=8, pady=6)
        sync_row.grid(row=6, column=0, columnspan=5, sticky="ew", padx=10, pady=(2, 4))
        sync_var = tk.BooleanVar(value=self.live_cli_sync)

        def _toggle_cli_sync() -> None:
            self.live_cli_sync = bool(sync_var.get())
            self.cfg["live_cli_sync"] = self.live_cli_sync
            save_config(self.cfg)
            if self.live_cli_sync:
                self._trigger_live_cli_sync()
                self._arm_cli_sync_timer()
            elif self._cli_sync_job is not None:
                try:
                    self.root.after_cancel(self._cli_sync_job)
                except Exception:
                    pass
                self._cli_sync_job = None

        tk.Checkbutton(
            sync_row,
            text="Auto Live CLI Sync (5-15m, opt-in)",
            variable=sync_var,
            command=_toggle_cli_sync,
            bg=self.palette.bg_card,
            fg=self.palette.text_primary,
            selectcolor=self.palette.bg_root,
            activebackground=self.palette.bg_card,
            activeforeground=self.palette.text_primary,
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            sync_row,
            text="Sync Now",
            command=lambda: (self._trigger_live_cli_sync(), self._close_dropdowns()),
            bg=self.palette.bg_pill_active,
            fg=self.palette.text_primary,
            relief="flat",
            font=("Segoe UI", 8),
            padx=8,
            pady=2,
            cursor="hand2",
        ).pack(side="right")

        upd_row = tk.Frame(body, bg=self.palette.bg_card, padx=8, pady=6)
        claude_row = tk.Frame(body, bg=self.palette.bg_card, padx=8, pady=6)
        claude_row.grid(row=7, column=0, columnspan=5, sticky="ew", padx=10, pady=(0, 4))
        claude_var = tk.BooleanVar(value=self.claude_usage_poll)

        def _toggle_claude_poll() -> None:
            self.claude_usage_poll = bool(claude_var.get())
            self.cfg["claude_usage_poll"] = self.claude_usage_poll
            save_config(self.cfg)
            if not self.claude_usage_poll:
                self.collector.clear_claude_usage_poll()
            self.trigger_refresh()

        tk.Checkbutton(
            claude_row,
            text="Claude usage poll (online, uses Claude Code sign-in)",
            variable=claude_var,
            command=_toggle_claude_poll,
            bg=self.palette.bg_card,
            fg=self.palette.text_primary,
            selectcolor=self.palette.bg_root,
            activebackground=self.palette.bg_card,
            activeforeground=self.palette.text_primary,
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(side="left")
        openai_row = tk.Frame(body, bg=self.palette.bg_card, padx=8, pady=6)
        openai_row.grid(row=8, column=0, columnspan=5, sticky="ew", padx=10, pady=(0, 4))
        openai_var = tk.BooleanVar(value=self.openai_usage_poll)

        def _toggle_openai_poll() -> None:
            self.openai_usage_poll = bool(openai_var.get())
            self.cfg["openai_usage_poll"] = self.openai_usage_poll
            save_config(self.cfg)
            if not self.openai_usage_poll:
                self.collector.clear_openai_usage_poll()
            self.trigger_refresh()

        tk.Checkbutton(
            openai_row,
            text="OpenAI usage poll (online, uses Codex sign-in)",
            variable=openai_var,
            command=_toggle_openai_poll,
            bg=self.palette.bg_card,
            fg=self.palette.text_primary,
            selectcolor=self.palette.bg_root,
            activebackground=self.palette.bg_card,
            activeforeground=self.palette.text_primary,
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(side="left")

        upd_row.grid(row=9, column=0, columnspan=5, sticky="ew", padx=10, pady=(0, 4))
        upd_var = tk.BooleanVar(value=self.check_updates_enabled)

        def _toggle_upd() -> None:
            self.check_updates_enabled = bool(upd_var.get())
            self.cfg["check_updates"] = self.check_updates_enabled
            save_config(self.cfg)
            if self.check_updates_enabled:
                self._trigger_update_check(silent=True)

        tk.Checkbutton(
            upd_row,
            text=f"Auto Check Updates (v{APP_VERSION})",
            variable=upd_var,
            command=_toggle_upd,
            bg=self.palette.bg_card,
            fg=self.palette.text_primary,
            selectcolor=self.palette.bg_root,
            activebackground=self.palette.bg_card,
            activeforeground=self.palette.text_primary,
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            upd_row,
            text="Check Now",
            command=lambda: (self._trigger_update_check(silent=False), self._close_dropdowns()),
            bg=self.palette.bg_pill,
            fg=self.palette.text_secondary,
            relief="flat",
            font=("Segoe UI", 8),
            padx=8,
            pady=2,
            cursor="hand2",
        ).pack(side="right")

        # Display view choices: Bar Mode (% Left vs % Used) & Dashboard Look (Limits vs Classic)
        disp_row = tk.Frame(body, bg=self.palette.bg_card, padx=8, pady=6)
        disp_row.grid(row=10, column=0, columnspan=5, sticky="ew", padx=10, pady=(0, 10))

        bar_sub = tk.Frame(disp_row, bg=self.palette.bg_card)
        bar_sub.pack(fill="x", pady=(0, 4))
        tk.Label(
            bar_sub,
            text="Bar Display:",
            bg=self.palette.bg_card,
            fg=self.palette.text_secondary,
            font=("Segoe UI", 8),
        ).pack(side="left")

        bar_btns: dict[str, tk.Button] = {}
        style_btns: dict[str, tk.Button] = {}

        def _sync_disp_btns() -> None:
            for mk, mb in bar_btns.items():
                act = self.bar_mode == mk
                mb.config(
                    bg=self.palette.bg_pill_active if act else self.palette.bg_pill,
                    fg=self.palette.text_primary if act else self.palette.text_secondary,
                )
            for sk, sb in style_btns.items():
                act = self.dashboard_style == sk
                sb.config(
                    bg=self.palette.bg_pill_active if act else self.palette.bg_pill,
                    fg=self.palette.text_primary if act else self.palette.text_secondary,
                )

        for mk, mlbl in (("used", "% Used"), ("left", "% Left")):
            b = tk.Button(
                bar_sub,
                text=mlbl,
                relief="flat",
                font=("Segoe UI Semibold", 8),
                padx=8,
                pady=2,
                cursor="hand2",
                command=lambda m=mk: (self._set_bar_mode(m), _sync_disp_btns()),
            )
            b.pack(side="right", padx=(4, 0))
            bar_btns[mk] = b

        style_sub = tk.Frame(disp_row, bg=self.palette.bg_card)
        style_sub.pack(fill="x", pady=(0, 4))
        tk.Label(
            style_sub,
            text="Dashboard Look:",
            bg=self.palette.bg_card,
            fg=self.palette.text_secondary,
            font=("Segoe UI", 8),
        ).pack(side="left")
        for sk, slbl in (("classic", "Classic"), ("limits", "Limits")):
            b = tk.Button(
                style_sub,
                text=slbl,
                relief="flat",
                font=("Segoe UI Semibold", 8),
                padx=8,
                pady=2,
                cursor="hand2",
                command=lambda s=sk: (self._set_dashboard_style(s), _sync_disp_btns()),
            )
            b.pack(side="right", padx=(4, 0))
            style_btns[sk] = b
        _sync_disp_btns()

        # Opt-in Local Refresh Toast + Quick-Snap Edge Auto-Hide Peek toggles
        extra_row = tk.Frame(disp_row, bg=self.palette.bg_card)
        extra_row.pack(fill="x", pady=(2, 0))
        notif_var = tk.BooleanVar(value=self.notify_on_refresh)
        peek_var = tk.BooleanVar(value=self.edge_peek)

        def _toggle_notify() -> None:
            self.notify_on_refresh = bool(notif_var.get())
            self.cfg["notify_on_refresh"] = self.notify_on_refresh
            save_config(self.cfg)

        def _toggle_peek() -> None:
            self.edge_peek = bool(peek_var.get())
            self.cfg["edge_peek"] = self.edge_peek
            save_config(self.cfg)
            if not self.edge_peek:
                self._dock_show_full()
                self._docked_edge = None

        tk.Checkbutton(
            extra_row,
            text="Notify on 100% Refresh",
            variable=notif_var,
            command=_toggle_notify,
            bg=self.palette.bg_card,
            fg=self.palette.text_primary,
            selectcolor=self.palette.bg_root,
            activebackground=self.palette.bg_card,
            activeforeground=self.palette.text_primary,
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(side="left")

        tk.Checkbutton(
            extra_row,
            text="Edge Auto-Hide Peek",
            variable=peek_var,
            command=_toggle_peek,
            bg=self.palette.bg_card,
            fg=self.palette.text_primary,
            selectcolor=self.palette.bg_root,
            activebackground=self.palette.bg_card,
            activeforeground=self.palette.text_primary,
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(side="right")

        self._anchor_dropdown(win, self.cap_btn)
        win.bind("<Escape>", lambda _e: self._close_dropdowns())
        win.bind(
            "<FocusOut>",
            lambda _e: win.after(
                140,
                lambda: self._close_dropdowns()
                if (self._budgets_win is win and not self._is_focus_in_window(win))
                else None,
            ),
        )
        win.focus_force()

    def _toggle_compact(self) -> None:
        self.compact = not self.compact
        self.cfg["compact"] = self.compact
        save_config(self.cfg)
        self._apply_mode()

    def _toggle_pin(self) -> None:
        self.always_on_top = not self.always_on_top
        self.cfg["always_on_top"] = self.always_on_top
        save_config(self.cfg)
        self.root.attributes("-topmost", self.always_on_top)
        self.pin_btn.config(
            fg=self.palette.accent_fg if self.always_on_top else self.palette.text_muted
        )

    def _cycle_opacity(self) -> None:
        self.opacity_idx = (self.opacity_idx + 1) % len(OPACITY_STEPS)
        self.cfg["opacity_idx"] = self.opacity_idx
        save_config(self.cfg)
        self.root.attributes("-alpha", OPACITY_STEPS[self.opacity_idx])

    def _bring_to_front(self) -> None:
        """Raises the widget above all other windows (even when PIN is off)."""
        try:
            self._dock_show_full()
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.root.lift()
            self.root.focus_force()
            if not self.always_on_top:
                self.root.after(250, lambda: self.root.attributes("-topmost", False))
        except Exception:
            pass

    def _quit(self) -> None:
        self.cfg["x"] = self.root.winfo_x()
        self.cfg["y"] = self.root.winfo_y()
        save_config(self.cfg)
        try:
            self._tray.stop()
        except Exception:
            pass
        self.root.destroy()

    def _arm_refresh_timer(self) -> None:
        if self._refresh_job is not None:
            try:
                self.root.after_cancel(self._refresh_job)
            except Exception:
                pass
        self._refresh_job = self.root.after(self.refresh_ms, self._schedule_refresh)

    def _schedule_refresh(self) -> None:
        self._refresh_job = None
        self.trigger_refresh()
        self._arm_refresh_timer()

    def trigger_refresh(self) -> None:
        if self._is_fetching:
            return
        self._is_fetching = True
        tf = self.timeframe

        def _worker() -> None:
            try:
                if self.claude_usage_poll:
                    self.collector.poll_claude_usage(force=self._manual_stage == "fetch")
                if self.openai_usage_poll:
                    self.collector.poll_openai_usage(force=self._manual_stage == "fetch")
                summaries = self.collector.collect_all(tf)
                self._result_queue.put((tf, summaries, None))
            except Exception as exc:
                log.exception("refresh failed")
                self._result_queue.put((tf, None, str(exc)))

        threading.Thread(target=_worker, daemon=True).start()

    def manual_refresh(self) -> None:
        """Header ↻ / menu / tray refresh: sync live CLI quota, then re-read local logs."""
        if self._manual_stage:
            return
        self._manual_stage = "sync"
        self._manual_started = time.time()
        self._manual_synced = []
        self._manual_refetch_queued = False
        self._refresh_spin_idx = 0
        self._refresh_spin_tick()
        # A sync already in flight will report through _on_cli_sync_done as well.
        self._trigger_live_cli_sync()

    def _on_cli_sync_done(self, synced: Any) -> None:
        if self._manual_stage == "sync":
            self._manual_synced = [k for k, ok in dict(synced or {}).items() if ok]
            self._manual_stage = "fetch"
            if self._is_fetching:
                # The fetch in flight started before the sync finished; fetch once more after it.
                self._manual_refetch_queued = True
                return
        self.trigger_refresh()

    def _manual_after_data(self, error: str | None) -> None:
        """Called after every data result; completes a pending header refresh."""
        if self._manual_stage != "fetch" or self._is_fetching:
            return
        if self._manual_refetch_queued and error is None:
            self._manual_refetch_queued = False
            self.trigger_refresh()
            return
        self._manual_stage = "done"
        delay_ms = int(max(0.0, REFRESH_MIN_SPIN_SECS - (time.time() - self._manual_started)) * 1000)
        self.root.after(delay_ms, lambda: self._finish_manual_refresh(error))

    def _refresh_spin_tick(self) -> None:
        self._refresh_spin_job = None
        if not self._manual_stage:
            return
        if time.time() - self._manual_started > REFRESH_TIMEOUT_SECS:
            self._finish_manual_refresh("timed out")
            return
        frame = REFRESH_SPINNER_FRAMES[self._refresh_spin_idx % len(REFRESH_SPINNER_FRAMES)]
        self._refresh_spin_idx += 1
        self.refresh_btn.config(text=frame, fg=self.palette.accent_fg)
        self._refresh_spin_job = self.root.after(120, self._refresh_spin_tick)

    def _finish_manual_refresh(self, error: str | None) -> None:
        if not self._manual_stage:
            return
        self._manual_stage = ""
        self._manual_refetch_queued = False
        if self._refresh_spin_job is not None:
            try:
                self.root.after_cancel(self._refresh_spin_job)
            except Exception:
                pass
            self._refresh_spin_job = None
        status, tip = format_manual_refresh_result(
            self._manual_synced, error, time.strftime("%H:%M:%S")
        )
        self.refresh_btn.config(text="↻", fg=self.palette.text_secondary)
        self._refresh_tip.text = tip
        self.status_lbl.config(text=status)

    def _arm_cli_sync_timer(self) -> None:
        if self._cli_sync_job is not None:
            try:
                self.root.after_cancel(self._cli_sync_job)
            except Exception:
                pass
            self._cli_sync_job = None
        if self.live_cli_sync:
            self._cli_sync_job = self.root.after(300_000, self._cli_sync_tick)

    def _cli_sync_tick(self) -> None:
        self._cli_sync_job = None
        if self.live_cli_sync:
            gem_last = max(
                (s.last_activity for s in self._summaries if s.agent == "gemini" and s.last_activity),
                default=None,
            )
            if should_auto_sync_cli(time.time(), self._last_cli_sync_ts, gem_last):
                self._trigger_live_cli_sync()
            self._arm_cli_sync_timer()
        if self.check_updates_enabled:
            self._trigger_update_check(silent=True)

    def _trigger_live_cli_sync(self) -> None:
        if self._cli_sync_running:
            return
        self._cli_sync_running = True
        self._last_cli_sync_ts = time.time()
        self.status_lbl.config(text="Syncing CLI quota…")

        def _worker() -> None:
            synced: dict[str, bool] = {}
            try:
                synced = self.collector.sync_live_cli_quotas()
            except Exception:
                log.exception("live CLI sync failed")
            finally:
                self._cli_sync_running = False
                self._result_queue.put(("__cli_sync_done__", synced, None))  # type: ignore[arg-type]

        threading.Thread(target=_worker, daemon=True).start()

    def _trigger_update_check(self, silent: bool = False) -> None:
        if self._update_checking:
            return
        self._update_checking = True
        if not silent:
            self.status_lbl.config(text="Checking updates…")

        def _worker() -> None:
            try:
                tag, url = check_latest_release()
                self._result_queue.put(("__update_done__", (tag, url, silent), None))
            finally:
                self._update_checking = False

        threading.Thread(target=_worker, daemon=True).start()

    def _copy_sync_diagnostics(self) -> None:
        try:
            report = self.collector.build_sync_diagnostics()
            self.root.clipboard_clear()
            self.root.clipboard_append(report)
            self.status_lbl.config(text="Diagnostics copied")
        except Exception:
            self.status_lbl.config(text="Copy failed")

    def _on_update_result(self, payload: Any) -> None:
        tag, url, silent = payload
        if tag and _parse_version_tuple(tag) > _parse_version_tuple(APP_VERSION):
            self._available_update_tag = tag
            self._available_update_url = url or RELEASES_PAGE_URL
            tip = f"New version {tag} available (current v{APP_VERSION}) · Click to download"
            self.update_badge.config(text=f"⬆ {tag}")
            self._update_badge_tip.text = tip
            self.header_update_pill.config(text="⬆ NEW")
            self._header_update_tip.text = tip
            if not self.header_update_pill.winfo_ismapped():
                self.header_update_pill.pack(side="left", padx=(2, 0))
            if not self.update_badge.winfo_ismapped():
                self.update_badge.pack(side="left", padx=(6, 0))
            if not silent:
                self.status_lbl.config(text=f"Update {tag} ready")
        else:
            self._available_update_tag = None
            if self.header_update_pill.winfo_ismapped():
                self.header_update_pill.pack_forget()
            if self.update_badge.winfo_ismapped():
                self.update_badge.pack_forget()
            if not silent:
                self.status_lbl.config(
                    text=f"Up to date (v{APP_VERSION})" if tag else "Update check offline"
                )

    def _poll_queue(self) -> None:
        try:
            while True:
                tf, summaries, err = self._result_queue.get_nowait()
                if tf == "__cli_sync_done__":
                    self._on_cli_sync_done(summaries)
                elif tf == "__update_done__":
                    self._on_update_result(summaries)
                elif tf == "__tray_show__":
                    self._bring_to_front()
                elif tf == "__tray_compact__":
                    self._toggle_compact()
                    self._bring_to_front()
                elif tf == "__tray_refresh__":
                    self.manual_refresh()
                elif tf == "__tray_quit__":
                    self._quit()
                    return
                elif err is not None:
                    self._on_data_error(err)
                    self._manual_after_data(err)
                elif summaries is not None:
                    self._on_data_ready(tf, summaries)
                    self._manual_after_data(None)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _show_provider_filter_menu(self) -> None:
        menu = tk.Menu(
            self.root,
            tearoff=0,
            bg="#171C26",
            fg="#F1F5F9",
            selectcolor=self.palette.accent_fg,
            activebackground="#2C364A",
            activeforeground="#F1F5F9",
            bd=0,
        )
        for s in self._summaries:
            var = self._provider_vars.get(s.agent)
            if var is None:
                var = tk.BooleanVar(value=s.agent not in self.hidden_providers)
                self._provider_vars[s.agent] = var
            else:
                var.set(s.agent not in self.hidden_providers)
            label = f"{s.display_name} ({s.tier})" if s.tier else s.display_name
            menu.add_checkbutton(
                label=label,
                variable=var,
                command=lambda a=s.agent, v=var: self._set_provider_visible(a, bool(v.get())),
            )
        if self._summaries:
            menu.add_separator()
            menu.add_command(label="Show All Providers", command=self._show_all_providers)
        x = self.filter_btn.winfo_rootx()
        y = self.filter_btn.winfo_rooty() + self.filter_btn.winfo_height() + 2
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _set_provider_visible(self, agent: str, visible: bool) -> None:
        if visible:
            self.hidden_providers.discard(agent)
        else:
            self.hidden_providers.add(agent)
        self.cfg["hidden_providers"] = sorted(self.hidden_providers)
        save_config(self.cfg)
        self._sync_provider_visibility()

    def _show_all_providers(self) -> None:
        self.hidden_providers.clear()
        self.cfg["hidden_providers"] = []
        save_config(self.cfg)
        for var in self._provider_vars.values():
            var.set(True)
        self._sync_provider_visibility()

    def _redraw_compact_bar(self, cp: dict[str, Any], palette: ThemePalette) -> None:
        bar: tk.Canvas = cp["bar"]
        bar.delete("all")
        w = max(24, bar.winfo_width() if bar.winfo_width() > 2 else 96)
        h = 4
        bar.create_rectangle(0, 0, w, h, fill=palette.bg_bar_track, outline="")
        ratio = float(cp.get("ratio") or 0.0)
        if ratio > 0.0:
            fw = max(2, int(w * max(0.0, min(1.0, ratio))))
            bar.create_rectangle(0, 0, fw, h, fill=cp.get("bar_color") or palette.accent, outline="")
        # Unlabeled 20%/50% (left) or 50%/80% (used) vertical reference ticks
        if w >= 20:
            tick_col = blend_hex(palette.bg_bar_track, "#FFFFFF", 0.45)
            ticks = (0.20, 0.50) if self.bar_mode == "left" else (0.50, 0.80)
            for frac in ticks:
                tx = max(1, min(w - 2, int(round(w * frac))))
                bar.create_line(tx, 0, tx, h, fill=tick_col, width=1)

    def _ensure_provider_widgets(self, summaries: list[AgentSummary]) -> None:
        for idx, s in enumerate(summaries):
            if s.agent not in self.cards:
                card = AgentCard(
                    self.cards_container,
                    s.display_name,
                    s.accent_color,
                    self.palette,
                    card_index=idx,
                    tier=s.tier,
                    logo_kind=s.logo_kind,
                    agent_key=s.agent,
                    on_interact=self._on_card_interact,
                    bar_mode=self.bar_mode,
                    dashboard_style=self.dashboard_style,
                    on_toggle_bar_mode=self._toggle_bar_mode,
                )
                card.set_models_visible(self.show_models)
                self.cards[s.agent] = card
            if s.agent not in self.compact_pills:
                border = tk.Frame(self.compact_pills_container, bg=self.palette.border, padx=1, pady=1)
                panel = tk.Frame(border, bg=self.palette.bg_card, padx=6, pady=4)
                panel.pack(fill="both", expand=True)

                top = tk.Frame(panel, bg=self.palette.bg_card)
                top.pack(fill="x")
                pcol = provider_color(s.agent, s.accent_color, self.palette.colorblind)
                logo = tk.Canvas(
                    top, width=16, height=16, bg=self.palette.bg_card, highlightthickness=0
                )
                logo.pack(side="left", padx=(0, 4))
                draw_provider_logo(logo, s.logo_kind, pcol, self.palette.bg_card, size=16)

                pct_lbl = tk.Label(
                    top,
                    text="—",
                    bg=self.palette.bg_card,
                    fg=self.palette.text_primary,
                    font=("Consolas", 9, "bold"),
                )
                pct_lbl.pack(side="right")

                bar = tk.Canvas(
                    panel, width=40, height=4, bg=self.palette.bg_card, highlightthickness=0
                )
                bar.pack(fill="x", pady=(4, 3))

                bot = tk.Frame(panel, bg=self.palette.bg_card)
                bot.pack(fill="x")
                tok_lbl = tk.Label(
                    bot,
                    text="0",
                    bg=self.palette.bg_card,
                    fg=self.palette.text_secondary,
                    font=("Consolas", 7),
                )
                tok_lbl.pack(side="left")
                eta_lbl = tk.Label(
                    bot,
                    text="",
                    bg=self.palette.bg_card,
                    fg=self.palette.text_muted,
                    font=("Consolas", 7),
                )
                eta_lbl.pack(side="right")

                cp: dict[str, Any] = {
                    "border": border,
                    "panel": panel,
                    "top": top,
                    "bot": bot,
                    "logo": logo,
                    "logo_kind": s.logo_kind,
                    "base_col": s.accent_color,
                    "pct_lbl": pct_lbl,
                    "bar": bar,
                    "tok_lbl": tok_lbl,
                    "eta_lbl": eta_lbl,
                    "ratio": 0.0,
                    "bar_color": pcol,
                }
                bar.bind("<Configure>", lambda _e, ref=cp: self._redraw_compact_bar(ref, self.palette))
                for w in (border, panel, top, bot, logo, pct_lbl, bar, tok_lbl, eta_lbl):
                    self._bind_drag(w)
                self.compact_pills[s.agent] = cp
                self.compact_labels[s.agent] = tok_lbl

    def _sync_provider_visibility(self) -> None:
        for card in self.cards.values():
            card.pack_forget()
        for cp in self.compact_pills.values():
            cp["border"].pack_forget()
        self.empty_lbl.pack_forget()

        visible_summaries = [s for s in self._summaries if s.agent not in self.hidden_providers]
        last_v = len(visible_summaries) - 1
        for idx, s in enumerate(visible_summaries):
            card = self.cards.get(s.agent)
            if card:
                card.card_index = idx
                card.pack(fill="x", pady=(0, 4))
            cp = self.compact_pills.get(s.agent)
            if cp:
                cp["border"].pack(
                    side="left",
                    fill="both",
                    expand=True,
                    padx=(0, 0 if idx == last_v else 5),
                )

        if not visible_summaries:
            self.empty_lbl.pack(fill="x", pady=(0, 6))

        self.daily_chart.update_data(visible_summaries)
        self.heatmap_card.update_data(self._summaries)

        grand_total = sum(s.total_tokens for s in visible_summaries)
        self.grand_total_lbl.config(
            text=f"Total ({TIMEFRAME_LABELS[self.timeframe]}): {format_tokens(grand_total)}"
        )

        # Update coding-font quota status banner from visible providers' 5h available % & refreshed status
        provider_avails = [
            (s.display_name, float(s.avail_5h_pct))
            for s in visible_summaries
            if s.avail_5h_pct is not None
        ]
        recently_refreshed = [
            s.display_name
            for s in visible_summaries
            if s.agent in self._refreshed_agents
        ]
        msg, level = compute_quota_status_message(provider_avails, recently_refreshed)
        self._banner_level = level
        warn_amber = COLORBLIND_WARN_AMBER if self.palette.colorblind else WARN_AMBER
        warn_red = COLORBLIND_WARN_RED if self.palette.colorblind else WARN_RED
        lvl_colors = {
            "refreshed": "#4ADE80" if not self.palette.colorblind else "#009E73",
            "high": LIVE_DOT_ON if not self.palette.colorblind else "#009E73",
            "good": self.palette.accent_fg,
            "mid": self.palette.text_primary,
            "low": warn_amber,
            "critical": warn_red,
        }
        self.status_banner_lbl.config(text=f"> {msg}", fg=lvl_colors.get(level, self.palette.text_primary))

        # Update micro-mascot eye mood
        fast_burn = any(
            self._burn_etas.get(s.agent) is not None
            and s.limit_5h_resets_at is not None
            and float(self._burn_etas[s.agent] or 9999.0) < max(1.0, (s.limit_5h_resets_at - time.time()) / 60.0)
            for s in visible_summaries
        )
        new_mood = compute_mascot_eye_mood(visible_summaries, self._refreshed_agents, time.time(), fast_burn=fast_burn)
        if new_mood != self._eye_mood:
            self._eye_mood = new_mood
            self._draw_eye_o()

        self._fit_window()

    def _on_data_ready(self, tf: str, summaries: list[AgentSummary]) -> None:
        self._is_fetching = False
        if tf != self.timeframe:
            self.trigger_refresh()
            return

        self._summaries = summaries
        self._ensure_provider_widgets(summaries)

        total_5h_all = sum(s.window_5h_tokens for s in summaries)
        total_7d_all = sum(s.window_7d_tokens for s in summaries)

        warn_amber = COLORBLIND_WARN_AMBER if self.palette.colorblind else WARN_AMBER
        warn_red = COLORBLIND_WARN_RED if self.palette.colorblind else WARN_RED
        now_ts = time.time()
        today_key = datetime.now().strftime("%Y-%m-%d")
        visible_summaries = [s for s in summaries if s.agent not in self.hidden_providers]
        self._best_provider = select_best_provider(visible_summaries)
        refreshed_now: set[str] = set()
        custom_limits = self.cfg.get("custom_limits") or {}

        for s in summaries:
            prev_avail, prev_reset = self._prev_5h_state.get(s.agent, (None, None))
            is_ref, new_ref_ts = is_recently_refreshed_5h(
                avail_5h_pct=s.avail_5h_pct,
                resets_5h_at=s.limit_5h_resets_at,
                now_ts=now_ts,
                prev_avail=prev_avail,
                prev_reset=prev_reset,
                last_refreshed_at=self._refreshed_at.get(s.agent),
            )
            if new_ref_ts is not None:
                self._refreshed_at[s.agent] = new_ref_ts
            else:
                self._refreshed_at.pop(s.agent, None)
            if is_ref:
                refreshed_now.add(s.agent)

            # Opt-in local desktop toast / chime ONLY on genuine in-session refresh (<95% -> >=99.5%)
            if (
                self.notify_on_refresh
                and s.avail_5h_pct is not None
                and float(s.avail_5h_pct) >= 99.5
                and prev_avail is not None
                and prev_avail < 95.0
            ):
                self._tray.notify(
                    "Quota Refreshed to 100%",
                    f"{s.display_name} 5-hour quota just refreshed — ready to build!",
                    chime=True,
                )

            # Record burn-rate history (last 30 minutes of 5h avail_pct samples)
            hist = self._burn_history.setdefault(s.agent, [])
            if s.avail_5h_pct is not None:
                avail_f = float(s.avail_5h_pct)
                if not hist or (now_ts - hist[-1][0]) >= 15.0 or abs(hist[-1][1] - avail_f) >= 0.1:
                    hist.append((now_ts, avail_f))
                hist[:] = [(t, p) for (t, p) in hist if (now_ts - t) <= 1800.0]
            burn_eta = compute_burn_eta_minutes(hist, now_ts)
            self._burn_etas[s.agent] = burn_eta

            # Weekly budget pace guardrail (>20% of weekly quota burned today)
            c7 = int((custom_limits.get(s.agent) or {}).get("7d_tokens") or 0) or None
            wk_guard = compute_weekly_pace_guardrail(s, today_key, custom_7d_cap=c7)

            self._prev_5h_state[s.agent] = (s.avail_5h_pct, s.limit_5h_resets_at)

            is_best = self._best_provider == s.agent
            card = self.cards.get(s.agent)
            if card:
                card.update_data(
                    s,
                    total_5h_all,
                    total_7d_all,
                    is_refreshed=is_ref,
                    is_best=is_best,
                    burn_eta_mins=burn_eta,
                    weekly_guard_pct=wk_guard,
                    poll_notice=(
                        claude_poll_notice(
                            self.collector.claude_poll_issue, s.limit_5h_is_live or s.limit_7d_is_live
                        )
                        if s.agent == "claude" and self.claude_usage_poll
                        else None
                    ),
                )
            cp = self.compact_pills.get(s.agent)
            if cp:
                pcol = provider_color(s.agent, s.accent_color, self.palette.colorblind)
                if s.avail_5h_pct is not None:
                    avail = max(0.0, min(100.0, float(s.avail_5h_pct)))
                    disp_pct = avail if self.bar_mode == "left" else max(0.0, min(100.0, 100.0 - avail))
                    prefix = "" if s.limit_5h_is_live else "~"
                    ref_cue = "✦ " if is_ref else ("★ " if is_best else "")
                    if avail < 20.0:
                        txt_col = warn_red
                        bar_col = warn_red
                        pct_txt = f"! {prefix}{disp_pct:.0f}%"
                        cp["is_critical"] = True
                    elif avail <= 25.0:
                        txt_col = warn_amber
                        bar_col = warn_amber
                        pct_txt = f"{prefix}{disp_pct:.0f}%"
                        cp["is_critical"] = False
                    else:
                        txt_col = "#4ADE80" if is_ref else self.palette.text_primary
                        bar_col = pcol
                        pct_txt = f"{ref_cue}{prefix}{disp_pct:.0f}%"
                        cp["is_critical"] = False
                    cp["pct_lbl"].config(text=pct_txt, fg=txt_col)
                    cp["ratio"] = disp_pct / 100.0
                    cp["bar_color"] = bar_col
                else:
                    cp["pct_lbl"].config(text="5h", fg=self.palette.text_muted)
                    cp["ratio"] = (s.window_5h_tokens / total_5h_all) if total_5h_all > 0 else 0.0
                    cp["bar_color"] = pcol
                    cp["is_critical"] = False
                cp["tok_lbl"].config(text=format_tokens(s.window_5h_tokens))
                eta = format_reset_countdown(s.limit_5h_resets_at)
                cp["eta_lbl"].config(text=f"↺{eta}" if eta else "")
                self._redraw_compact_bar(cp, self.palette)

        self._refreshed_agents = refreshed_now
        self._sync_provider_visibility()
        self.status_lbl.config(text=f"Updated {datetime.now().strftime('%H:%M:%S')}")

        # Update responsive gauge target from peak 5h usage across visible providers
        used_ratios = []
        for s in summaries:
            if s.agent in self.hidden_providers:
                continue
            if s.avail_5h_pct is not None:
                used_ratios.append(max(0.0, min(1.0, (100.0 - s.avail_5h_pct) / 100.0)))
        if used_ratios:
            peak = max(used_ratios)
            self._gauge_target_load = peak
            self._gauge_tip.text = f"Peak 5h load: {peak * 100:.0f}% used · Drag to move"

    def _on_data_error(self, message: str) -> None:
        self._is_fetching = False
        self.status_lbl.config(text=f"Error: {message[:28]}")

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    setup_logging()
    app = TokenMeterApp()
    app.run()


if __name__ == "__main__":
    main()
