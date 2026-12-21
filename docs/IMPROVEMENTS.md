# Just a Token Meter — Improvements & Brainstorming Log

> Living roadmap of shipped improvements (`v0.1.10.0` – `v0.1.11.0`) and brainstormed ideas for future iterations.

---

## New Features

### Shipped in `v0.1.11.0`
- **Burn-Rate & Time-to-Depletion ETA:** Uses the last 15–30 minutes of local 5h quota deltas to compute `~Xm to 0%` on bar hover tooltips and inline (`⚡~42m→0%`) whenever burn pace will hit 0% before the reset timer arrives.
- **Smart "Best Provider Right Now" Highlight:** Subtle emerald star (`★`) on whichever visible provider currently has the highest available 5-hour headroom (card header & compact mode).
- **Optional Local Desktop Toast / Sound Chime on 100% Refresh:** 100% local, opt-in toggle in `Settings (⚙)` (`Notify on 100% Refresh`) firing native Windows (`Shell_NotifyIconW` + chime), macOS (`osascript`), and Linux (`notify-send`) notifications on genuine in-session refreshes.
- **Weekly Budget Pace Guardrail:** Subtle amber `⚠ X%/d` cue and tooltip on the Weekly bar when today's usage exceeds 20% of the weekly quota (verified with deterministic unit tests).
- **Quick-Snap Edge Docking / Auto-Hide Peek:** Opt-in `Settings (⚙)` toggle (`Edge Auto-Hide Peek`) snapping the widget to left/right monitor edges and smoothly tucking it to a thin `14px` hover-to-expand peek strip.

### Shipped in `v0.1.10.0`
- **Recently Refreshed 5h 100% Cue:** Detects when a provider's 5-hour quota jumps back to 100%, rolls over to a new reset window, or is within the first ~20 minutes of a fresh 5h window. Displays a softly pulsing emerald `✦ Refreshed` badge on the provider card header (and `✦` in compact mode) for 15 minutes or until usage drops below 95%.
- **`% Left` ↔ `% Used` Horizontal Bar Switch:** Toggleable view choice for horizontal bar dashboards via `Settings (⚙) → Bar Display`, right-click menu, or clicking any bar's percentage label directly. Persisted in `config.json` and mirrored in Compact mode.

---

## New Enhancements

### Shipped in `v0.1.11.0`
- **Micro-Mascot Eye Moods:** Evolved the animated `O` eye in `T👁KEN METER` (Python & Rust) with zero-bloat mood states: `refreshed` (happy squint + emerald sparkle), `alert` (narrowed brow + warning iris), `sleepy` (relaxed half-closed lid after 20m idle), and `normal` pointer-tracking.

### Shipped in `v0.1.10.0`
- **Modern "Limits" Dashboard Look:** Sleek horizontal bar layout as `Dashboard Look: Limits` (toggleable with `Classic` in `Settings (⚙)` and context menu), featuring recessed window sub-cards, bold percentage + pace arrow, tall rounded bars with diagonal hatched unfilled tracks, a crisp white vertical time-pace marker, and an embedded `↻ 4h 24m` reset countdown pill.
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

## Batch 2026-12-21 (shipped in `v0.1.15.0`)

> Requested 2026-12-21. Implemented one item at a time after developer approval. Status: `planned` / `in progress` / `shipped vX`. All items done; app changes shipped in `v0.1.15.0`.

### Changes
- [x] **Token Meter app icon** (`shipped v0.1.15.0`): Replace the generic Windows shortcut icon with a Token Meter icon based on the header speedometer + eye. Final design: round tile, eye with a gray iris, tapered blue-to-red gauge and a red needle at 45 degrees, generated by `tools/make_icon.py` into `assets/token_meter.ico`/`.png` and wired into the desktop shortcut, window/taskbar, tray, Rust window and Linux launcher. `v0.1.15.3`: the icon is also embedded in the Windows `.exe` (`rust/build.rs`).

### Enhancements
- [x] **Aligned dashboard panel borders** (`shipped v0.1.15.0`): Limits sub-card border sits outside the card background on hover; Classic view shows dotted "cut" borders where 1px edges meet. Align all panel edges.
- [x] **Rounded corners on provider dashboards** (`shipped v0.1.15.0`): Provider cards and Limits sub-cards get the same rounded corners as the rest of the widget.
- [x] **Visible rounded border corners** (`shipped v0.1.15.0`): Daily Usage and Activity get a drawn rounded 2px border. Tk canvas has no anti-aliasing on Windows, so `panels.py` draws supersampled corner images (standard library only, no Pillow needed).

### Features
- [x] **Edge snap + auto-hide on top and bottom edges** (`shipped v0.1.15.0`): Extend Edge Auto-Hide Peek from left/right to all four monitor edges. Top and bottom collapse to a 14 px strip; the bottom strip sits just above the taskbar.

### Inquiries
- [x] **Header refresh button** (`shipped v0.1.15.0`, decision D-001): The button only re-read local logs, which the auto timer already does, so it looked inactive. It will re-read logs + run Sync Now, show a spinner, and report the update time.

### Updates
- [x] **Documentation refresh** (`done`): README and DOCUMENTATION cover the new icon, panels, 4-edge snap, refresh behaviour, and name the gear button "Settings (⚙)" instead of the old `CAP▾`/`OPT▾` labels.

### Requests (developer tooling, local only)
- [x] **graphify code map** (`done`, local only): `graphifyy` (`graphify extract . --code-only`, offline tree-sitter) for a queryable function map in `graphify-out/` (gitignored).
- [x] **Learning folder** (`done`, local only): `learning/CURRICULUM.md` + `learning/INTERACTIVE_LEARNING.html` (gitignored).
- [x] **Agent session log** (`done`): `agents/agent_sessions/YYMMDD_SESSIONS.md`, one file per day; "start the session" / "end the session" briefings.
- [x] **Decisions log** (`done`): `docs/DECISIONS.md` (gitignored) logs every developer decision and agent inquiry.
- [x] **Agent reviews folder** (`done`): `docs/reviews/<agent_name>_YYMMDD_<review-or-request-title>.md` (gitignored).
- [x] **Untracked developer folders** (`done`): `docs/reviews/`, `docs/DECISIONS.md`, `learning/`, `graphify-out/`, `.graphifyignore` added to `.gitignore`.

---

## Your Suggestions

> Add your own ideas, feature requests, UI sketches, or priority votes below!

- [ ] _(Add your next idea here)_
