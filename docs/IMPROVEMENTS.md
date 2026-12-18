# Just a Token Meter — Improvements & Brainstorming Log

> Living roadmap of shipped improvements (`v0.1.10.0`) and brainstormed ideas for future iterations.

---

## New Features

### Shipped in `v0.1.10.0`
- **Recently Refreshed 5h 100% Cue:** Detects when a provider's 5-hour quota jumps back to 100%, rolls over to a new reset window, or is within the first ~20 minutes of a fresh 5h window. Displays a softly pulsing emerald `✦ Refreshed` badge on the provider card header (and `✦` in compact mode) for 15 minutes or until usage drops below 95%.
- **`% Left` ↔ `% Used` Horizontal Bar Switch:** Toggleable view choice for horizontal bar dashboards via `OPT▾ → Bar Display`, right-click menu, or clicking any bar's percentage label directly. Persisted in `config.json` and mirrored in Compact mode.

### Upcoming Candidates
- **Burn-Rate & Time-to-Depletion ETA:** Compute live burn velocity from the last 15–30 minutes of local token deltas and display `~42m to 0%` on hover (or when pace is `↗` fast) so you know if you'll hit the 5h cap before the reset clock arrives.
- **Optional Local Desktop Toast / Chime on 100% Refresh:** 100% local, opt-in native notification when a previously low/depleted provider refreshes back to 100%.

---

## New Enhancements

### Shipped in `v0.1.10.0`
- **Modern "Limits" Dashboard Look:** Added the sleek horizontal bar layout as `Dashboard Look: Limits` (toggleable with `Classic` in `OPT▾` and context menu), featuring recessed window sub-cards, bold percentage + pace arrow, tall rounded bars with diagonal hatched unfilled tracks, a crisp white vertical time-pace marker, and an embedded `↻ 4h 24m` reset countdown pill.
- **Refreshed Provider Status Messaging:** Upgraded the coding-font status display banner to announce refreshed windows (e.g., `> Claude has just refreshed to 100% — ready to use!`) and provide actionable switch-over prompts when one provider is near depletion while another just refreshed (`> Claude near depletion — OpenAI just refreshed, switch over!`).
- **Reinforced Rounded Corner Borders:** Increased border thickness at the 4 rounded corners (`3.2px` curved corner arcs + Windows 11 `DWMWA_BORDER_COLOR` in Python; `2.8px` corner arcs vs `1.1px` side stroke in Rust) so rounded corners remain crisp and visibly stronger than straight side boundaries.

### Upcoming Candidates
- **Smart "Best Provider Right Now" Highlight:** Subtle green dot or star on whichever visible provider currently has the highest available 5h headroom when juggling multiple AI coding CLIs.
- **Weekly Budget Pace Guardrail:** Subtle cue when burning >20% of a weekly quota in a single day to help prevent end-of-week lockouts.
- **Quick-Snap Edge Docking / Auto-Hide Peek:** Snap the widget to a screen edge with an optional thin hover-to-expand strip for ultra-clean single-monitor setups.

---

## New Fixes

### Shipped in `v0.1.10.0`
- **WCAG 2.1 Contrast Check for Dark / Black Themes:** Implemented `relative_luminance`, `contrast_ratio`, `ensure_contrast`, and `pick_readable_fg` in both Python (`themes.py`) and Rust (`rust/src/main.rs`). Enforces ≥ 4.8:1 contrast for foreground accent text/icons (`MOD`, `VIZ`, `PIN`, status banner, gauge dial, eye iris, OPT inputs) and ≥ 2.4:1 for outer borders so pure black (`#000000`) or dark single-color themes stay crisp and fully readable.

---

## Inquiries

### 1. Brainstorming Ways to Improve Usefulness
- Focus on **actionable, zero-clutter signals** (burn rate ETA, best available provider highlight, weekly pace guardrail, opt-in refresh toast) that help developers decide *which* AI coding CLI to use right now without leaving their editor.
- Keep everything **100% local, privacy-first, and low-CPU**.

### 2. Adding an "Avatar" or "Pet" Feature — Bloat vs. Delight?
- **Assessment:** A full Tamagotchi/desktop pet with separate animations, feeding loops, or roaming sprites would bloat a lightweight utility widget and become a visual distraction during deep coding sessions.
- **Recommended Alternative:** Evolve the **existing animated `O` eye in `T👁KEN METER`** into an ultra-minimal, zero-bloat micro-mascot with subtle mood states:
  - **Refreshed / 100%:** Brief sparkle or happy squint (`^ ^`) for a few seconds.
  - **Heavy burn / <20% left:** Narrowed/alert amber or red iris.
  - **Idle / no recent tokens:** Sleepy half-closed lid (`- -`) that wakes up as soon as tokens flow.
- **Optional Scenic Route:** If a tiny pixel companion is ever desired later, package it as an opt-in **Backgrounds** scene (e.g., `Pixel Cat` or `Cyber Bot` inside the existing scenic banner) so the default widget stays minimal.

---

## Your Suggestions

> Add your own ideas, feature requests, UI sketches, or priority votes below!

- [ ] _(Add your next idea here)_
