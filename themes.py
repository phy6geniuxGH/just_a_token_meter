"""Theme engine supporting 5 theme modes for Token Meter:
1. Single Color (user-selectable color)
2. Gradient (with directional patterns: horizontal, vertical, diag_se, diag_ne, radial)
3. Seasons (4-theme set: Spring, Summer, Fall, Winter)
4. Animated (smooth looped aurora/pulse/flow)
5. Interactive (hover glow + click pulse feedback)
"""

from __future__ import annotations

import colorsys
import math
from dataclasses import dataclass
from typing import Any


THEME_MODES = ("single", "gradient", "seasons", "animated", "interactive", "backgrounds")
THEME_MODE_LABELS = {
    "single": "Single",
    "gradient": "Gradient",
    "seasons": "Seasons",
    "animated": "Animated",
    "interactive": "Interactive",
    "backgrounds": "Backgrounds",
}

BACKGROUND_SCENES = ("galactic", "jellyfish", "sky", "bubbles", "day_night")
BACKGROUND_SCENE_LABELS = {
    "galactic": "Galactic",
    "jellyfish": "Jellyfish",
    "sky": "Blue Sky",
    "bubbles": "Bubbles",
    "day_night": "Day-to-Night",
}

GRADIENT_DIRECTIONS = ("horizontal", "vertical", "diag_se", "diag_ne", "radial")
GRADIENT_DIR_LABELS = {
    "horizontal": "→ Horiz",
    "vertical": "↓ Vert",
    "diag_se": "↘ Diag",
    "diag_ne": "↗ Diag",
    "radial": "◉ Radial",
}

SINGLE_SWATCHES = (
    ("Sky", "#38BDF8"),
    ("Emerald", "#10B981"),
    ("Coral", "#F97316"),
    ("Violet", "#A855F7"),
    ("Rose", "#F43F5E"),
    ("Amber", "#F59E0B"),
)

GRADIENT_PRESETS: dict[str, tuple[str, str]] = {
    "Cyber": ("#38BDF8", "#A855F7"),
    "Sunset": ("#F97316", "#EC4899"),
    "Aurora": ("#10B981", "#3B82F6"),
    "Solar": ("#F59E0B", "#EF4444"),
}

ANIMATION_STYLES = ("aurora", "pulse", "sunset")
ANIMATION_STYLE_LABELS = {
    "aurora": "Aurora Wave",
    "pulse": "Neon Pulse",
    "sunset": "Sunset Flow",
}

SEASON_PALETTES: dict[str, dict[str, str]] = {
    "spring": {
        "label": "Spring",
        "bg_root": "#101715",
        "bg_card": "#16211E",
        "bg_chip": "#1E2E29",
        "bg_chip_dim": "#131C19",
        "bg_pill": "#1B2925",
        "bg_pill_active": "#2A443C",
        "bg_bar_track": "#22342E",
        "border": "#34D399",
        "card_border": "#243B34",
        "accent": "#F472B6",
        "accent2": "#34D399",
        "text_primary": "#F0FDF4",
        "text_secondary": "#A7F3D0",
        "text_muted": "#6EE7B7",
        "text_dim": "#4A6B60",
    },
    "summer": {
        "label": "Summer",
        "bg_root": "#0D1520",
        "bg_card": "#132030",
        "bg_chip": "#1B2D44",
        "bg_chip_dim": "#101A28",
        "bg_pill": "#17273B",
        "bg_pill_active": "#224163",
        "bg_bar_track": "#1E334D",
        "border": "#FBBF24",
        "card_border": "#213A56",
        "accent": "#FBBF24",
        "accent2": "#06B6D4",
        "text_primary": "#F8FAFC",
        "text_secondary": "#BAE6FD",
        "text_muted": "#7DD3FC",
        "text_dim": "#4B6884",
    },
    "fall": {
        "label": "Fall",
        "bg_root": "#171210",
        "bg_card": "#221A16",
        "bg_chip": "#30241E",
        "bg_chip_dim": "#1C1512",
        "bg_pill": "#2A1F1A",
        "bg_pill_active": "#473024",
        "bg_bar_track": "#36261E",
        "border": "#F97316",
        "card_border": "#3D2B22",
        "accent": "#F97316",
        "accent2": "#EAB308",
        "text_primary": "#FFF7ED",
        "text_secondary": "#FDBA74",
        "text_muted": "#D97757",
        "text_dim": "#6E5245",
    },
    "winter": {
        "label": "Winter",
        "bg_root": "#0C121E",
        "bg_card": "#131C2E",
        "bg_chip": "#1B2842",
        "bg_chip_dim": "#101726",
        "bg_pill": "#172338",
        "bg_pill_active": "#24395C",
        "bg_bar_track": "#1F2E4A",
        "border": "#7DD3FC",
        "card_border": "#243757",
        "accent": "#7DD3FC",
        "accent2": "#C4B5FD",
        "text_primary": "#F0F9FF",
        "text_secondary": "#BAE6FD",
        "text_muted": "#93C5FD",
        "text_dim": "#4E6385",
    },
}


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = (hex_color or "#38BDF8").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return (56, 189, 248)
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return (56, 189, 248)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(v))) for v in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def blend_hex(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, float(t)))
    r1, g1, b1 = hex_to_rgb(c1)
    r2, g2, b2 = hex_to_rgb(c2)
    return rgb_to_hex(
        (
            round(r1 + (r2 - r1) * t),
            round(g1 + (g2 - g1) * t),
            round(b1 + (b2 - b1) * t),
        )
    )


def hsv_hex(h: float, s: float = 0.78, v: float = 0.94) -> str:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return rgb_to_hex((round(r * 255), round(g * 255), round(b * 255)))


def relative_luminance(hex_color: str) -> float:
    """Computes WCAG 2.1 relative luminance in [0.0, 1.0] for an sRGB hex color."""
    r, g, b = hex_to_rgb(hex_color)
    channels = []
    for c in (r / 255.0, g / 255.0, b / 255.0):
        channels.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(c1: str, c2: str) -> float:
    """Returns WCAG 2.1 contrast ratio in [1.0, 21.0] between two hex colors."""
    l1 = relative_luminance(c1)
    l2 = relative_luminance(c2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def ensure_contrast(fg: str, bg: str, min_ratio: float = 4.5) -> str:
    """Adjusts `fg` lightness toward light or dark until WCAG contrast against `bg` >= `min_ratio`."""
    if contrast_ratio(fg, bg) >= min_ratio:
        return fg
    target = "#F1F5F9" if relative_luminance(bg) < 0.35 else "#0F172A"
    if contrast_ratio(target, bg) < min_ratio:
        target = "#FFFFFF" if relative_luminance(bg) < 0.35 else "#000000"
    lo, hi = 0.0, 1.0
    best = target
    for _ in range(14):
        mid = (lo + hi) * 0.5
        cand = blend_hex(fg, target, mid)
        if contrast_ratio(cand, bg) >= min_ratio:
            best = cand
            hi = mid
        else:
            lo = mid
    return best


def pick_readable_fg(bg: str) -> str:
    """Picks high-contrast dark or light foreground text for a given background swatch."""
    return "#0B1018" if contrast_ratio("#0B1018", bg) >= contrast_ratio("#F8FAFC", bg) else "#F8FAFC"


def sample_directional_t(direction: str, nx: float, ny: float) -> float:
    """Computes normalized gradient position t in [0, 1] for (nx, ny) in [0, 1]^2."""
    if direction == "vertical":
        return ny
    if direction == "diag_se":
        return (nx + ny) * 0.5
    if direction == "diag_ne":
        return (nx + (1.0 - ny)) * 0.5
    if direction == "radial":
        dx = (nx - 0.5) * 2.0
        dy = (ny - 0.5) * 2.0
        return min(1.0, math.hypot(dx, dy))
    return nx  # horizontal


COLORBLIND_PROVIDER_COLORS: dict[str, str] = {
    "claude": "#E69F00",  # Okabe-Ito Orange
    "codex": "#56B4E9",   # Okabe-Ito Sky Blue
    "gemini": "#CC79A7",  # Okabe-Ito Reddish Purple
    "opencode": "#009E73",
    "copilot": "#F0E442",
    "cursor": "#0072B2",
    "aider": "#D55E00",
}

COLORBLIND_WARN_AMBER = "#F0E442"
COLORBLIND_WARN_RED = "#D55E00"


def provider_color(agent: str, default_color: str, colorblind: bool) -> str:
    if colorblind:
        return COLORBLIND_PROVIDER_COLORS.get(agent, "#56B4E9")
    return default_color


@dataclass
class ThemePalette:
    mode: str
    bg_root: str
    bg_card: str
    bg_chip: str
    bg_chip_dim: str
    bg_pill: str
    bg_pill_active: str
    bg_bar_track: str
    border: str
    card_border: str
    accent: str
    accent2: str
    accent_fg: str = "#38BDF8"
    text_primary: str = "#F1F5F9"
    text_secondary: str = "#94A3B8"
    text_muted: str = "#64748B"
    text_dim: str = "#475569"
    gradient_dir: str = "horizontal"
    use_gradient: bool = False
    interactive: bool = False
    colorblind: bool = False
    bg_scene: str = ""


def default_theme_config() -> dict[str, Any]:
    return {
        "mode": "single",
        "single_color": "#38BDF8",
        "gradient_start": "#38BDF8",
        "gradient_end": "#A855F7",
        "gradient_dir": "horizontal",
        "season": "spring",
        "anim_style": "aurora",
        "interactive_accent": "#38BDF8",
        "bg_scene": "galactic",
        "colorblind": False,
    }


def _finalize_palette(p: ThemePalette) -> ThemePalette:
    """Guarantees WCAG-safe readability for foreground accents, text, and borders on any theme color."""
    p.accent_fg = ensure_contrast(p.accent, p.bg_root, min_ratio=4.8)
    p.border = ensure_contrast(p.border, p.bg_root, min_ratio=2.4)
    p.card_border = ensure_contrast(p.card_border, p.bg_card, min_ratio=1.55)
    p.text_primary = ensure_contrast(p.text_primary, p.bg_card, min_ratio=7.0)
    p.text_secondary = ensure_contrast(p.text_secondary, p.bg_card, min_ratio=4.5)
    p.text_muted = ensure_contrast(p.text_muted, p.bg_card, min_ratio=3.2)
    return p


def resolve_palette(theme_cfg: dict[str, Any], phase: float = 0.0) -> ThemePalette:
    return _finalize_palette(_resolve_palette_raw(theme_cfg, phase))


def _resolve_palette_raw(theme_cfg: dict[str, Any], phase: float = 0.0) -> ThemePalette:
    """Resolves the active ThemePalette from config (and animation phase in [0, 1))."""
    cfg = default_theme_config()
    if isinstance(theme_cfg, dict):
        cfg.update(theme_cfg)

    mode = str(cfg.get("mode") or "single")
    if mode not in THEME_MODES:
        mode = "single"
    cb = bool(cfg.get("colorblind", False))

    if mode == "seasons":
        season = str(cfg.get("season") or "spring")
        sp = SEASON_PALETTES.get(season, SEASON_PALETTES["spring"])
        return ThemePalette(
            mode="seasons",
            bg_root=sp["bg_root"],
            bg_card=sp["bg_card"],
            bg_chip=sp["bg_chip"],
            bg_chip_dim=sp["bg_chip_dim"],
            bg_pill=sp["bg_pill"],
            bg_pill_active=sp["bg_pill_active"],
            bg_bar_track=sp["bg_bar_track"],
            border=sp["border"],
            card_border=sp["card_border"],
            accent=sp["accent"],
            accent2=sp["accent2"],
            text_primary=sp["text_primary"],
            text_secondary=sp["text_secondary"],
            text_muted=sp["text_muted"],
            text_dim=sp["text_dim"],
            use_gradient=False,
            colorblind=cb,
        )

    if mode == "gradient":
        c1 = str(cfg.get("gradient_start") or "#38BDF8")
        c2 = str(cfg.get("gradient_end") or "#A855F7")
        gdir = str(cfg.get("gradient_dir") or "horizontal")
        if gdir not in GRADIENT_DIRECTIONS:
            gdir = "horizontal"
        mid = blend_hex(c1, c2, 0.5)
        return ThemePalette(
            mode="gradient",
            bg_root=blend_hex("#0D1017", mid, 0.08),
            bg_card=blend_hex("#141923", mid, 0.11),
            bg_chip=blend_hex("#1B2230", mid, 0.14),
            bg_chip_dim=blend_hex("#111620", mid, 0.08),
            bg_pill=blend_hex("#19202D", c1, 0.10),
            bg_pill_active=blend_hex("#222C3E", mid, 0.32),
            bg_bar_track=blend_hex("#202736", mid, 0.14),
            border=c1,
            card_border=blend_hex("#222A3B", mid, 0.35),
            accent=c1,
            accent2=c2,
            gradient_dir=gdir,
            use_gradient=True,
            colorblind=cb,
        )

    if mode == "animated":
        style = str(cfg.get("anim_style") or "aurora")
        if style == "pulse":
            wave = 0.5 + 0.5 * math.sin(phase * 2.0 * math.pi)
            c1 = blend_hex("#06B6D4", "#A855F7", wave)
            c2 = blend_hex("#A855F7", "#EC4899", wave)
        elif style == "sunset":
            wave = 0.5 + 0.5 * math.sin(phase * 2.0 * math.pi)
            c1 = blend_hex("#F97316", "#EC4899", wave)
            c2 = blend_hex("#FACC15", "#F43F5E", 1.0 - wave)
        else:  # aurora
            c1 = hsv_hex(phase, 0.72, 0.92)
            c2 = hsv_hex((phase + 0.28) % 1.0, 0.72, 0.92)
        mid = blend_hex(c1, c2, 0.5)
        return ThemePalette(
            mode="animated",
            bg_root=blend_hex("#0E1118", mid, 0.08),
            bg_card=blend_hex("#151A24", mid, 0.10),
            bg_chip=blend_hex("#1C2331", mid, 0.13),
            bg_chip_dim=blend_hex("#121620", mid, 0.07),
            bg_pill=blend_hex("#1A212E", c1, 0.10),
            bg_pill_active=blend_hex("#232E42", mid, 0.35),
            bg_bar_track=blend_hex("#212838", mid, 0.13),
            border=c1,
            card_border=blend_hex("#242D40", c1, 0.38),
            accent=c1,
            accent2=c2,
            gradient_dir="horizontal",
            use_gradient=True,
            colorblind=cb,
        )

    if mode == "backgrounds":
        scene = str(cfg.get("bg_scene") or "galactic")
        if scene not in BACKGROUND_SCENES:
            scene = "galactic"
        if scene == "jellyfish":
            c1, c2, base = "#22D3EE", "#C084FC", "#071422"
        elif scene == "sky":
            c1, c2, base = "#60A5FA", "#FDE047", "#0D1B2E"
        elif scene == "bubbles":
            c1, c2, base = "#38BDF8", "#2DD4BF", "#091A28"
        elif scene == "day_night":
            # Smoothly shift tint between warm day and cool night
            day_amt = 0.5 + 0.5 * math.sin(phase * 2.0 * math.pi)
            c1 = blend_hex("#818CF8", "#38BDF8", day_amt)
            c2 = blend_hex("#C084FC", "#FBBF24", day_amt)
            base = blend_hex("#080B18", "#0E1C30", day_amt)
        else:  # galactic
            c1, c2, base = "#A855F7", "#38BDF8", "#080A16"
        return ThemePalette(
            mode="backgrounds",
            bg_root=base,
            bg_card=blend_hex(base, c1, 0.09),
            bg_chip=blend_hex(base, c1, 0.16),
            bg_chip_dim=blend_hex(base, "#000000", 0.25),
            bg_pill=blend_hex(base, c1, 0.14),
            bg_pill_active=blend_hex(base, c1, 0.34),
            bg_bar_track=blend_hex(base, c1, 0.20),
            border=blend_hex(base, c1, 0.55),
            card_border=blend_hex(base, c1, 0.30),
            accent=c1,
            accent2=c2,
            colorblind=cb,
            bg_scene=scene,
        )

    if mode == "interactive":
        acc = str(cfg.get("interactive_accent") or "#38BDF8")
        return ThemePalette(
            mode="interactive",
            bg_root=blend_hex("#0E1118", acc, 0.05),
            bg_card=blend_hex("#151B25", acc, 0.07),
            bg_chip=blend_hex("#1C2433", acc, 0.10),
            bg_chip_dim=blend_hex("#121620", acc, 0.04),
            bg_pill=blend_hex("#19212E", acc, 0.08),
            bg_pill_active=blend_hex("#233046", acc, 0.34),
            bg_bar_track=blend_hex("#222A3A", acc, 0.10),
            border=blend_hex("#273248", acc, 0.45),
            card_border=blend_hex("#21293A", acc, 0.22),
            accent=acc,
            accent2=blend_hex(acc, "#FFFFFF", 0.35),
            interactive=True,
            colorblind=cb,
        )

    # Default: single color mode
    acc = str(cfg.get("single_color") or "#38BDF8")
    return ThemePalette(
        mode="single",
        bg_root=blend_hex("#0E1118", acc, 0.06),
        bg_card=blend_hex("#151A24", acc, 0.09),
        bg_chip=blend_hex("#1C2332", acc, 0.12),
        bg_chip_dim=blend_hex("#121620", acc, 0.05),
        bg_pill=blend_hex("#1A202D", acc, 0.09),
        bg_pill_active=blend_hex("#232F44", acc, 0.34),
        bg_bar_track=blend_hex("#212838", acc, 0.11),
        border=blend_hex("#262E40", acc, 0.55),
        card_border=blend_hex("#202738", acc, 0.28),
        accent=acc,
        accent2=blend_hex(acc, "#FFFFFF", 0.25),
        colorblind=cb,
    )
