# Just a Token Meter

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A lightweight, local-only, always-on-top desktop widget that tracks real-time CLI token usage across your installed AI coding agents — available as a **one-click standalone app** (Rust) or **zero-dependency Python widget** for **Windows, macOS, and Linux**.

<p align="center">
  <img src="assets/demo.gif" alt="Token Meter live demo" width="320" />
</p>

> **Important Prerequisite:** Before running Token Meter, make sure you have **installed and used at least one supported AI provider CLI** (such as Claude Code, OpenAI Codex CLI, Gemini CLI / Antigravity, OpenCode, GitHub Copilot CLI, Cursor, or Aider). Token Meter reads local CLI session logs—if no AI CLI has been installed or used yet, the dashboard will appear empty.

---

## Easiest Way to Run (Download → Click → Done)

No terminal, PowerShell, or scripts needed:

1. **Standalone App (Recommended — zero setup):**
   - Download the latest binary for your OS from the **GitHub Releases** page (`TokenMeter-Windows.exe`, `TokenMeter-macOS`, or `TokenMeter-Linux`) and **double-click** it.
2. **Python One-Click Launchers** (if you cloned/downloaded the repo):
   - **Windows:** Double-click `launch_widget.vbs`
   - **macOS:** Double-click `TokenMeter.command`
   - **Linux:** Double-click `TokenMeter.desktop` (or `launch.sh`)

---

## Features

- **Auto-detects installed AI CLI providers & tiers** — adapts automatically to whichever providers exist on your machine:
  - **Claude** (`~/.claude/projects/**/*.jsonl`) with auto-detected tier badge (`Pro`, `Max`, etc.) & Claude starburst logo
  - **OpenAI** (`~/.codex/sessions/**/*.jsonl` + `state_*.sqlite`) with auto-detected tier badge (`Plus`, `Pro`, `API`), OpenAI blossom logo, and live server `5h` / `Weekly` quota `%` & reset countdowns
  - **Google AI** (`~/.gemini/tmp/*/chats/` + `~/.gemini/antigravity*/brain/*/transcript.jsonl`) with auto-detected tier badge (`Pro`, `Ultra`, `Workspace`, `API`), 4-point Gemini sparkle logo, tracking Gemini models (`Neon`, `Carbon`, `Hydrogen`, `Pro`, `Flash`) as well as Claude `Opus` and `Sonnet`
  - **Additional CLIs** (`OpenCode`, `GitHub Copilot`, `Cursor`, `Aider`) automatically appear when active local usage logs are detected
- **Provider visibility dropdown (`AI▾`)** — checkbox dropdown to show/hide individual provider dashboards
- **Separate 5-hour & Weekly (`Wk`) available-token fuel gauges** — shows `% left`, turns amber at `≤25%` left and bold red with a **`!`** cue at `≤10%` left, with reset clock time and countdown below each card
- **Proportional per-model highlight (`MOD`)** — active model chips scale their highlight intensity proportionally to usage within each provider's accent color
- **Daily Usage Chart & GitHub-Style Activity Heatmap (`VIZ`)**:
  - **Daily Usage:** `3D | 5D | 7D | 2W | 1M | 3M` ranges, **`Bar | Area`** plot toggle, clickable day selection, and clickable icon provider filter pills
  - **Activity Heatmap:** `3M | 6M | 9M | 1Y` views (`6M` default square tiles filling full width, horizontal scrolling for `9M`/`1Y`), icon provider toggles (`All` / Claude / OpenAI / Google AI), and hover date/token readout
- **6 Theme Modes + Colorblind-Safe Palette (`THM▾` anchored dropdown)**:
  1. **Single Color** (swatches + OS color picker)
  2. **Gradient** (`→ Horiz`, `↓ Vert`, `↘ Diag`, `↗ Diag`, `◉ Radial`, presets & custom colors)
  3. **Seasons** (*Spring*, *Summer*, *Fall*, *Winter*)
  4. **Animated (Looped)** (*Aurora Wave*, *Neon Pulse*, *Sunset Flow*)
  5. **Interactive** (hover glow + click pulse)
  6. **Backgrounds** — 5 animated scenic backdrops (*Galactic*, *Jellyfish*, *Blue Sky*, *Bubbles*, *Day-to-Night*)
  - Plus **Colorblind-Safe Palette** (Okabe-Ito high-contrast colors)
- **Live animated header:** Responsive usage gauge dial (tracks peak 5h load) and a moving, blinking eye for the `O` in `TOKEN METER`
- **Rounded dashboard panels:** provider cards, Limits sub-cards, Daily Usage and Activity share one rounded, anti-aliased panel style with aligned borders (no offset on hover, no dotted edges in Classic view)
- **Header refresh (`↻`):** re-reads local logs and runs a live CLI sync, with a spinner while it works and an "Updated HH:MM:SS" tooltip (also in the right-click menu and the tray as **Refresh Now**)
- **Edge snap & auto-hide on all four edges:** with **Edge Auto-Hide Peek** on (in **Settings (⚙)**), drag the widget to any screen edge. Left and right slide out of view; top and bottom collapse to a thin strip, and the bottom strip sits just above the taskbar. Hover the strip to bring it back
- **Opt-in Claude usage poll (off by default, online):** keeps the Claude 5h and weekly bars in line with claude.ai while Claude Code is idle, by asking Anthropic's usage endpoint at most every 5 minutes with Claude Code's own sign-in (**Settings (⚙)**)
- **Token Meter app icon** for the desktop shortcut, window, taskbar and tray (Python and Rust), embedded in the Windows `.exe` itself
- **All-sides & all-corners dynamic resizing**, scrollable viewport (never overlaps taskbar), hover tooltips, compact 1-row pill mode (`Esc`), opacity cycle (`◐`), always-on-top (`PIN`), and **Settings (⚙)** for token caps, bar display, dashboard look, live CLI sync and update checks

---

## Quick Start

### Option 1: Python (Zero Dependencies)

Requires **Python 3.10+** with `tkinter`.

#### Windows
```powershell
# Run from terminal
python token_meter.py

# Or launch silently (no console window)
wscript.exe launch_widget.vbs

# Optional: create a Desktop shortcut with the Token Meter icon (add -Startup to auto-start on login).
# Re-run it after updating to pick up the new icon.
powershell -ExecutionPolicy Bypass -File create_desktop_shortcut.ps1
```

#### macOS
```bash
# Ensure Python 3 + Tk are installed (Homebrew: brew install python-tk)
chmod +x launch.sh
./launch.sh
# Or run directly:
python3 token_meter.py
```

#### Linux (Ubuntu / Debian / Fedora / Arch)
```bash
# Install tkinter if not already present:
#   Ubuntu/Debian: sudo apt install python3-tk
#   Fedora:        sudo dnf install python3-tkinter
#   Arch:          sudo pacman -S tk
chmod +x launch.sh
./launch.sh
# Or run directly:
python3 token_meter.py
```

---

### Option 2: Rust (Native Binary — Windows, macOS & Linux)

Requires the [Rust toolchain](https://rustup.rs/) (`cargo`).

#### Build & Run (all platforms)
```bash
cd rust
cargo run --release
```

> **Linux build prerequisites** (for `eframe` / `egui` windowing):
> - Ubuntu/Debian: `sudo apt install libxcb-render0-dev libxcb-shape0-dev libxcb-xfixes0-dev libxkbcommon-dev libssl-dev libgtk-3-dev`
> - Fedora: `sudo dnf install libxcb-devel libxkbcommon-devel gtk3-devel`

The standalone native binary is output to `rust/target/release/token-meter` (`token-meter.exe` on Windows).

---

## Project Structure

```text
token_meter/
├── token_meter.py              # Cross-platform Python desktop widget UI
├── collectors.py               # Auto-detecting local CLI log collectors
├── status_logic.py             # Pure UI decisions (status text, edge snap, refresh text), testable without Tk
├── charts.py                   # Daily Bar/Area chart & GitHub-style heatmap
├── panels.py                   # Anti-aliased rounded panel backgrounds
├── tray.py                     # Windows system tray icon
├── icons.py                    # Shared vector provider logos
├── themes.py                   # 6-mode theme engine + Okabe-Ito colorblind palette
├── backgrounds.py              # Animated scenic backdrops
├── assets/                     # token_meter.ico / token_meter.png app icon, demo.gif
├── tools/make_icon.py          # Regenerates the app icon (standard library only)
├── tests/                      # Python tests + Python/Rust parity fixtures
├── launch_widget.vbs           # Silent Windows launcher
├── launch.sh                   # Background Linux / macOS launcher
├── create_desktop_shortcut.ps1 # Windows Desktop / Startup shortcut creator
├── rust/
│   ├── Cargo.toml              # Native Rust widget manifest (eframe/egui)
│   └── src/
│       ├── main.rs             # Native Rust egui widget (full feature parity)
│       └── collectors.rs       # Rust local CLI log & SQLite collectors
└── README.md
```

---

## Privacy & Safety Guarantee (100% Local, Zero Data Extraction)

- **100% local & offline by default:** Token Meter does **not** extract personal information and does **not** send any data, telemetry, analytics, or logs anywhere. By default it makes zero network calls — reading only local CLI session logs and non-secret quota caches (Codex, Claude, and Orca if installed). An optional, **opt-in** *Live CLI Sync* toggle in **Settings (⚙)** (OFF by default) lets you run your own locally installed `agy --no-server usage --json` CLI when you want live quota sync on machines without Orca. Clicking the header `↻` button runs that same local CLI once, as an explicit action. The opt-in **Claude usage poll** (also OFF by default) is the only feature that goes online with a credential: it reads Claude Code's sign-in token and sends it only to `api.anthropic.com`.
- **No secrets touched:** API keys, OAuth tokens, prompt contents, and personal messages are never read, stored, or transmitted. The one opt-in exception is the Claude usage poll above, which reads Claude Code's OAuth token in memory to call Anthropic's own usage endpoint and never stores or logs it. Only non-secret token counters, timestamps, model names, and optional subscription tier labels (`Pro` / `Plus`) are read locally in read-only mode.
- **Clean & transparent:** The entire Python and Rust source code is open and readable so you can verify everything yourself. Local preferences (window position, width, hidden providers, theme, custom token budgets) are stored only on your own machine in `config.json` (excluded from Git).

---

## License

This project is licensed under the [MIT License](LICENSE).
