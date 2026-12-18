# Just a Token Meter — Improvements & Brainstorming Log

> Living roadmap of shipped improvements (`v0.1.10.0` – `v0.1.11.0`) and brainstormed ideas for future iterations.

---

## New Features

### Shipped in `v0.1.11.0`
- **Burn-Rate & Time-to-Depletion ETA:** Uses the last 15–30 minutes of local 5h quota deltas to compute `~Xm to 0%` on bar hover tooltips and inline (`⚡~42m→0%`) whenever burn pace will hit 0% before the reset timer arrives.
- **Smart "Best Provider Right Now" Highlight:** Subtle emerald star (`★`) on whichever visible provider currently has the highest available 5-hour headroom (card header & compact mode).
- **Optional Local Desktop Toast / Sound Chime on 100% Refresh:** 100% local, opt-in toggle in `OPT▾` (`Notify on 100% Refresh`) firing native Windows (`Shell_NotifyIconW` + chime), macOS (`osascript`), and Linux (`notify-send`) notifications on genuine in-session refreshes.
- **Weekly Budget Pace Guardrail:** Subtle amber `⚠ X%/d` cue and tooltip on the Weekly bar when today's usage exceeds 20% of the weekly quota (verified with deterministic unit tests).
- **Quick-Snap Edge Docking / Auto-Hide Peek:** Opt-in `OPT▾` toggle (`Edge Auto-Hide Peek`) snapping the widget to left/right monitor edges and smoothly tucking it to a thin `14px` hover-to-expand peek strip.

### Shipped in `v0.1.10.0`
- **Recently Refreshed 5h 100% Cue:** Detects when a provider's 5-hour quota jumps back to 100%, rolls over to a new reset window, or is within the first ~20 minutes of a fresh 5h window. Displays a softly pulsing emerald `✦ Refreshed` badge on the provider card header (and `✦` in compact mode) for 15 minutes or until usage drops below 95%.
- **`% Left` ↔ `% Used` Horizontal Bar Switch:** Toggleable view choice for horizontal bar dashboards via `OPT▾ → Bar Display`, right-click menu, or clicking any bar's percentage label directly. Persisted in `config.json` and mirrored in Compact mode.

---

## New Enhancements

### Shipped in `v0.1.11.0`
- **Micro-Mascot Eye Moods:** Evolved the animated `O` eye in `T👁KEN METER` (Python & Rust) with zero-bloat mood states: `refreshed` (happy squint + emerald sparkle), `alert` (narrowed brow + warning iris), `sleepy` (relaxed half-closed lid after 20m idle), and `normal` pointer-tracking.

### Shipped in `v0.1.10.0`
- **Modern "Limits" Dashboard Look:** Sleek horizontal bar layout as `Dashboard Look: Limits` (toggleable with `Classic` in `OPT▾` and context menu), featuring recessed window sub-cards, bold percentage + pace arrow, tall rounded bars with diagonal hatched unfilled tracks, a crisp white vertical time-pace marker, and an embedded `↻ 4h 24m` reset countdown pill.
- **Refreshed Provider Status Messaging:** Coding-font status banner announces refreshed windows (e.g., `> Claude has just refreshed to 100% — ready to use!`) and gives switch-over prompts when one provider is near depletion while another just refreshed.
- **Reinforced Rounded Corner Borders:** Thicker curved border arcs at the 4 rounded corners (`3.2px` + Win11 `DWMWA_BORDER_COLOR` in Python; `2.8px` corner arcs vs `1.1px` side stroke in Rust).

---

## New Fixes

### Shipped in `v0.1.10.0`
- **WCAG 2.1 Contrast Check for Dark / Black Themes:** Implemented `relative_luminance`, `contrast_ratio`, `ensure_contrast`, and `pick_readable_fg` in both Python (`themes.py`) and Rust (`rust/src/main.rs`), ensuring ≥ 4.8:1 foreground accent contrast and ≥ 2.4:1 border contrast even on pure black (`#000000`) single-color themes.

---

## Inquiries

### 1. Brainstorming Ways to Improve Usefulness
- Focus on **actionable, zero-clutter signals** (burn rate ETA, best available provider highlight, weekly pace guardrail, opt-in refresh toast, edge peek) that help developers decide *which* AI coding CLI to use right now without leaving their editor.
- Keep everything **100% local, privacy-first, and low-CPU**.

### 2. Adding an "Avatar" or "Pet" Feature — Bloat vs. Delight?
- **Assessment:** A full Tamagotchi/desktop pet with separate animations or roaming sprites would bloat a lightweight utility widget and distract during coding.
- **Shipped Solution (`v0.1.11.0`):** Evolved the **existing animated `O` eye in `T👁KEN METER`** into a zero-bloat micro-mascot with `refreshed`, `alert`, `sleepy`, and `normal` mood expressions.
- **Optional Future Scenic Route:** If a tiny pixel companion is ever desired later, package it as an opt-in **Backgrounds** scene (e.g., `Pixel Cat` or `Cyber Bot`) inside the existing scenic banner.

---

## Your Suggestions

> Add your own ideas, feature requests, UI sketches, or priority votes below!

- [ ] _(Add your next idea here)_
