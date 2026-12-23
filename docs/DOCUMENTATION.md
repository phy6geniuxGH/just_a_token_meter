# Just a Token Meter — Codebase Documentation

Comprehensive architecture, module reference, data pipeline, and UI documentation for **Just a Token Meter** (Python `tkinter` + native Rust `eframe`/`egui`).

---

## 1. Project Overview

**Just a Token Meter** is a lightweight, cross-platform (Windows, macOS, Linux), always-on-top desktop widget that tracks real-time local CLI token usage and quota availability across installed AI coding agents (**Claude**, **OpenAI / Codex**, **Google AI / Gemini / Antigravity**, plus auto-detected CLIs like OpenCode, GitHub Copilot, Cursor, and Aider).

### Core Design Principles
- **100% Local & Offline by Default:** Reads only local CLI session logs and non-secret quota caches. Makes zero network calls unless the user explicitly opts in via **Live CLI Sync**, **Claude usage poll**, **OpenAI usage poll** or **Check Updates** in **Settings (⚙)**.
- **Zero Secrets Touched by Default:** Never reads, logs, or transmits API keys, prompt contents, or personal messages. The only exception is the opt-in Claude and OpenAI usage polls, which read the CLI's own sign-in token (never logged, stored or refreshed) and send it only to that provider's usage endpoint.
- **Cross-Platform Parity:** Both the zero-dependency Python implementation (`token_meter.py`) and the native Rust implementation (`rust/src/main.rs`) share the same collectors, quota logic, visualizations, themes, and UX controls.

---

## 2. Repository Structure

```text
just_a_token_meter/
├── token_meter.py               # Main Python tkinter desktop widget
├── collectors.py                # Local CLI log parsers, 3-tier quota engine, fixed-block windows
├── status_logic.py              # Pure UI decisions (status text, burn ETA, edge snap, refresh text); no tkinter import
├── charts.py                    # Daily Usage (stacked bar / faded area) & Activity Heatmap cards
├── panels.py                    # Anti-aliased rounded panel backgrounds (supersampled corner images)
├── tray.py                      # Windows system tray icon (Win32 via ctypes)
├── themes.py                    # 6-mode Theme Engine + Colorblind-Safe (Okabe-Ito & Cividis)
├── backgrounds.py               # 5 animated scenic canvas backdrops (galactic, jellyfish, sky, bubbles, day_night)
├── icons.py                     # Scalable vector logos (Claude, OpenAI, Google AI, generic)
├── launch_widget.vbs            # Silent Windows launcher (no console window)
├── launch.sh                    # Background Linux / macOS launcher
├── TokenMeter.command           # Double-click macOS Finder launcher
├── TokenMeter.desktop           # Linux desktop entry
├── create_desktop_shortcut.ps1  # Windows Desktop / Startup shortcut generator
├── rust/
│   ├── build.rs                 # Embeds assets/token_meter.ico into the Windows .exe
│   ├── Cargo.toml               # Native Rust manifest (eframe 0.31, rusqlite 0.32, chrono, walkdir, dirs)
│   └── src/
│       ├── main.rs              # Native Rust egui widget (full feature parity)
│       └── collectors.rs        # Native Rust log parsers, SQLite reader, Orca cache & CLI sync
├── docs/
│   └── DOCUMENTATION.md         # This file
├── assets/
│   ├── token_meter.ico          # App icon (16 to 256 px): shortcut, window, taskbar, tray
│   ├── token_meter.png          # App icon (256 px): Linux launcher, Rust window icon
│   └── demo.gif                 # README demo animation
├── tools/
│   └── make_icon.py             # Regenerates the icon files (standard library only; a test checks the PNG matches)
├── tests/                       # Python unit tests + tests/fixtures/parity shared with Rust
├── .github/workflows/
│   ├── ci.yml                   # Python tests + cargo test on every push and pull request
│   └── release.yml              # Multi-OS Rust release builder (Windows, macOS, Linux) with rust-cache
├── LICENSE                      # MIT License
└── README.md                    # User-facing quickstart & feature overview
```

---

## 3. Data Collection & Quota Architecture

Implemented identically in `collectors.py` (Python) and `rust/src/collectors.rs` (Rust).

### 3.1 Supported Local Data Sources

| Provider | Local Paths Read (Read-Only) | Deduplication & Token Formula | Tier Detection |
| :--- | :--- | :--- | :--- |
| **Claude** | `~/.claude/projects/**/*.jsonl` | Deduplicated by `message.id` / `requestId` keeping max total (`input + cache_creation + cache_read + output`) | Non-secret `subscriptionType` in `~/.claude/.credentials.json` |
| **OpenAI / Codex** | `~/.codex/sessions/**/*.jsonl`, `~/.codex/archived_sessions/**/*.jsonl`, `~/.codex/state_*.sqlite` | Delta of cumulative `total_token_usage` per rollout + SQLite `threads.tokens_used` deduplicated by UUID | `rate_limits.plan_type` or `auth_mode` in `~/.codex/auth.json` |
| **Google AI / Gemini** | `~/.gemini/tmp/*/chats/session-*.{json,jsonl}` & `~/.gemini/antigravity*/brain/*/transcript.jsonl` | Deduplicated by `message.id` / `step_index` (`input_tokens + cache_read_tokens + output_tokens`) | Non-secret settings or account domain (`Pro` / `Workspace` / `API`) |
| **Auto-Detected CLIs** | OpenCode (`~/.local/share/opencode`), Copilot (`~/.copilot`), Cursor (`~/.cursor`), Aider (`~/.aider`) | Generic JSON/JSONL token scanner when present | Generic |

All file parsers use an `(mtime_ns, size)` cache (`_FileCache` in Python) so 3-second polling incurs near-zero CPU and disk overhead.

### 3.2 Three-Tier Quota Resolution (`5h` & `Wk` Bars)

To keep `% left` and reset clocks accurate without compromising offline privacy, quota bars resolve in strict priority order:

1. **Tier 1 — Live Server Quota (No `~` prefix):**
   - **Codex rollouts:** `rate_limits.primary` (5h) and `secondary` (7d) from session `.jsonl` (automatically ignored once `resets_at <= now`).
   - **Opt-in Live CLI Sync (OFF by default):** When enabled or triggered via **Settings (⚙) → Sync Now** or the header **`↻`** button, runs `agy --no-server usage --json` in a background thread (`CREATE_NO_WINDOW` on Windows) to fetch exact Google AI `gemini-5h` and `gemini-weekly` remaining fractions and reset timestamps. `--no-server` keeps agy from relaunching itself to start a shared server, which opened a visible console window. Auto sync runs at most every 5 minutes and only when Gemini was used since the last sync, otherwise every 15 minutes (`should_auto_sync_cli`). A call that exceeds 15 seconds is stopped together with any child processes.
   - **Opt-in Claude usage poll (OFF by default, online):** Claude quota is shared with claude.ai, the desktop app and cloud sessions, which leave no local logs, and `~/.claude.json` only refreshes while Claude Code runs. When enabled, the meter asks `https://api.anthropic.com/api/oauth/usage` (header `anthropic-beta: oauth-2025-04-20`, the endpoint Claude Code itself uses, undocumented) with Claude Code's sign-in token from `~/.claude/.credentials.json` (`claudeAiOauth.accessToken`). It polls at most every 5 minutes and only when the newest Claude reading is over 9 minutes old (`should_poll_usage`, shared with the OpenAI poll); the header refresh button can poll once a minute. The token is read-only: never stored, logged or refreshed, and sent only to api.anthropic.com (Rust passes it to `curl` on stdin, not the command line). A failed call backs off 15 minutes, or until the credentials file changes; a missing or expired token is re-checked on every refresh (local file only). Meanwhile the bars fall back to the local cache and the Claude card shows **⚠ Sign-in needed** (no sign-in found), **⚠ Usage check paused** (access token expired; Claude Code renews it on its next use) or **⚠ Usage check failed** (hidden while a bar is live).
   - **Claude 5h label with no window running:** Claude's 5h window starts with the first message after the previous one ends, so between windows there is no reset time. The bar and footer then read `↻ on next use` instead of a countdown (`is_5h_idle`).
   - **Opt-in OpenAI usage poll (OFF by default, online):** same reason and rules as the Claude poll, for Codex (ChatGPT and Codex cloud use leave no local logs). Asks `https://chatgpt.com/backend-api/wham/usage` (the endpoint the Codex CLI uses, undocumented) with the Codex CLI's sign-in token from `~/.codex/auth.json` (`tokens.access_token`, plus `tokens.account_id` as `ChatGPT-Account-Id`). Windows are mapped by `limit_window_seconds` (< 1 day = 5h bar). An expired token (JWT `exp`) or API-key sign-in skips the poll; the token is never stored, logged or refreshed and is sent only to chatgpt.com.
   - **Local Orca Quota Cache (100% offline, automatic when installed):** Reads only `[recorded_ts, used_pct, resets_at]` from `orca-usage-readings.json` (`%APPDATA%/orca` on Windows, `~/Library/Application Support/orca` on macOS, `~/.config/orca` on Linux). Expired windows (`resets_at <= now`) are skipped; recently expired Claude 5h boundaries anchor post-reset block counting.
2. **Tier 2 — Claude Local Metadata Cache (`~/.claude.json`):**
   - Reads only `cachedUsageUtilization.utilization.{five_hour, seven_day}` (`utilization`, `resets_at`) for exact server reset clocks and cache-anchored utilization.
3. **Tier 3 — Fixed-Anchor Local Block Fallback (`~` prefix):**
   - `_compute_fixed_window()` / `compute_fixed_window()` walks recent events chronologically to reconstruct fixed-anchor 5h and 7d blocks (hour-snapped for Claude, exact-timestamp for Google AI). Once a block's end passes, usage resets to `0` (`100% left`) until a new request opens the next block.
   - Calibrated default token caps: **Claude** `110M / 700M`, **Google AI** `75M / 350M` (customizable or one-click auto-calibrated via **Settings (⚙) → Save / Calibrate** using official `% left`).

**Freshness rule:** a server reading is shown as live (no `~`) only while it is under 10 minutes old (`LIVE_MAX_AGE_SECS`). Quotas are shared with surfaces that leave no local logs (claude.ai, the desktop app, cloud sessions), so an older reading keeps its value but shows `~` and `as of HH:MM` (the time the reading was taken) until the provider is polled again. Inferred `100% left` bars with no server reading are never live.

---

## 4. Python UI Modules

### 4.1 `token_meter.py`
Main frameless, always-on-top `tk.Tk` desktop widget (`TokenMeterApp`):
- **Header:** Responsive speedometer gauge icon (needle eases toward live peak 5h usage), animated moving & blinking eye replacing `'O'` in `TOKEN METER`, live refresh interval pill (`2s / 3s / 5s / 10s`), and anchored controls (`AI▾`, `THM▾`, **Settings (⚙)**, `MOD`, `VIZ`, `↻`, `◐`, `PIN`, `▾/▸`, `×`).
- **Provider Cards (`AgentCard` & `WindowBarRow`):**
  - Separate `5h` and `Wk` fuel-gauge bars with **20% and 50% vertical reference ticks** (unlabeled visual cues).
  - **Flashing red alert (`<20%` left):** Smoothly pulses red when available quota drops below 20% (amber at `20%–25%`, `!` prefix below 20%).
  - Proportional per-model usage chips scaled in each provider's accent color (`Opus/Sonnet/Haiku`, `Astra/Sol/Terra/Luna`, `Neon/Carbon/Hydrogen/Pro/Flash/Opus/Sonnet`).
  - Reset clock & countdown footer below each card (`5h ↻ HH:MM (eta)` / `Wk ↻ Mon DD HH:MM (eta)`).
- **Compact Mode (`▾/▸` or `Esc`):** Collapses to a slim horizontal strip showing side-by-side panels (1 per visible provider) with crisp vector logo, 5h `% left`, mini 5h fuel-gauge bar (with 20%/50% ticks and `<20%` flashing red), 5h token count, and reset countdown (`↺`).
- **Footer & Coding-Font Status Banner:**
  - Monospace status prompt above the footer totals reflecting the lowest available 5h quota across visible providers:
    - `> 90%`: `"Let's build"`
    - `75% < % ≤ 90%`: `"build more"`
    - `50% < % ≤ 75%`: `"We still got millage!"`
    - `20% ≤ % ≤ 50%`: `"We can still get through this"`
    - `< 20%`: `"Token % near depletion. Wrap things up!"` (flashing red)
  - Pinned footer retains `Total (<timeframe>)`, clickable `⬆ vX.X.X.X` update badge (when opt-in update check detects a newer GitHub release), `Updated HH:MM:SS`, and bottom-right resize grip.
- **Multi-Monitor & Dynamic Resizing:**
  - Uses Win32 `MonitorFromPoint` + `GetMonitorInfoW` (plus macOS/Linux virtual-bounds fallback) so the widget, dropdowns, and tooltips stay on any secondary/lower/left/right monitor without snapping back to the primary display.
  - Scrollable middle viewport (never overlaps taskbar) and 8 invisible edge/corner resize handles (`N, S, E, W, NW, NE, SW, SE`).
- **Thread Safety:** Background polling uses `queue.Queue` polled every `100ms` on the Tk main thread (required for Python 3.13+ Tkinter).
- **Header Refresh (`↻`, `manual_refresh`):** One click re-reads local logs and runs the live CLI sync (`agy`), even when Auto Live CLI Sync is off. Stages: idle, `sync`, `fetch`, `done`. The button spins (`◐ ◓ ◑ ◒`, at least 0.6 s) and gives up after 30 s; its tooltip then shows `Updated HH:MM:SS` and which providers synced (`format_manual_refresh_result`). The right-click menu and the tray **Refresh Now** do the same.
- **Rounded Panels (`panels.py`):** Provider cards, Limits sub-cards, Daily Usage and Activity use `RoundedPanelBg` (radius 8 px, 2 px border; sub-panels 6 px, 1 px). Tk canvas has no anti-aliasing on Windows, so corners are cached images with 4x supersampled coverage and straight edges are crisp rectangles. The panel canvas covers the frame padding, so borders line up and hover tints recolor fill and border together.
- **Edge Snap & Auto-Hide (Settings (⚙) → Edge Auto-Hide Peek, off by default):** When a drag ends within 24 px of a work-area edge (the monitor minus the taskbar), the widget docks to the nearest edge (`dock_edge_for`; ties prefer left/right). After the pointer leaves for 650 ms it hides: left and right docks slide off screen, top and bottom docks collapse to a 14 px strip (`peek_geometry`), so the bottom strip sits just above the taskbar. Hovering the strip restores the full window.
- **App Icon:** `apply_app_icon` sets `assets/token_meter.ico` (Windows) or `.png` (other systems) on the window and taskbar; `tray.py` loads the same `.ico`; `create_desktop_shortcut.ps1` uses it for the shortcut (re-run the script after updating). The Rust build embeds the same `.ico` into `TokenMeter-Windows.exe` as its resource icon (`rust/build.rs` with the `winresource` build dependency), so Explorer and pinned shortcuts show it too.

### 4.2 `charts.py`
- **`DailyStackedBarCard`:** Daily token distribution across providers with `3D | 5D | 7D | 2W | 1M | 3M` ranges, `Bar | Area` toggle (5-band faded area fill + dashed provider lines), clickable day selector (`▲`), and cached non-flickering clickable provider icon filter pills (default `All`).
- **`ActivityHeatmapCard`:** GitHub-style contribution heatmap with `3M | 6M | 9M | 1Y` views (`6M` default renders strictly square tiles edge-to-edge; `9M`/`1Y` scroll horizontally), provider icon filter buttons, hover date/token readout, and `Less … More` legend.

### 4.3 `themes.py`, `backgrounds.py`, & `icons.py`
- **`themes.py`:** 6 theme modes (`Single`, `Gradient` with 5 directional patterns, `Seasons`, `Animated`, `Interactive`, `Backgrounds`) + **Colorblind-Safe Palette** (Okabe-Ito high-contrast provider colors + Cividis heatmap ramp).
- **`backgrounds.py`:** `ScenicBackdropCanvas` animated header scenes (`galactic`, `jellyfish`, `sky`, `bubbles`, `day_night`).
- **`icons.py`:** Crisp, pixel-aligned vector logos (`draw_provider_logo`) for Claude, OpenAI, Google AI, and generic providers.

### 4.4 `status_logic.py`, `panels.py`, & `tray.py`
- **`status_logic.py`:** Pure functions with no GUI import (status banner text, burn ETA, best provider, weekly pace, eye mood, refresh result text, `dock_edge_for`, `docked_position`, `peek_geometry`). Each has a Rust twin of the same name in `rust/src/main.rs` and is unit-tested in both.
- **`panels.py`:** Corner coverage maths (testable without Tk) plus `RoundedPanelBg`, the shared rounded panel background.
- **`tray.py`:** Win32 system tray icon and menu; actions are posted to the app queue so Tk is only touched on the main thread.

---

## 5. Native Rust Implementation (`rust/`)

Built with `eframe 0.31` / `egui`, `rusqlite 0.32` (bundled SQLite), `chrono`, `walkdir`, `dirs`, and `serde_json`.
- **`rust/src/collectors.rs`:** Mirrors all Python log parsers, fixed-anchor 5h/7d block reconstruction, Claude `~/.claude.json` cache, local Orca cache reader, and opt-in `agy usage --json` sync.
- **`rust/src/main.rs`:** Mirrors the frameless always-on-top UI, 5h/Wk bars with 20%/50% vertical ticks and `<20%` flashing red, horizontal 3-panel compact view, Daily Usage (`Bar`/`Area`), Activity Heatmap (`3M`–`1Y`), Theme Studio + Colorblind-Safe palette, Settings (⚙) calibration & CLI Sync, header `↻` refresh, four-edge snap & auto-hide, rounded panels, embedded app icon, coding-font status banner, and opt-in update checker.

---

## 6. Configuration (`config.json`)

Stored locally next to `token_meter.py` (excluded from Git via `.gitignore`):

| Key | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `x`, `y`, `window_width` | `int` | `None`, `None`, `392` | Last window position (multi-monitor aware) and width |
| `timeframe` | `str` | `"5h"` | Active tab (`5h`, `today`, `7d`, `30d`, `all`) |
| `refresh_ms` | `int` | `3000` | Background polling interval (`2000`, `3000`, `5000`, `10000`) |
| `compact`, `always_on_top`, `show_models`, `show_charts` | `bool` | `False`, `True`, `True`, `True` | View & window mode toggles |
| `dashboard_style` | `str` | `"limits"` | Card layout: `limits` (sub-cards) or `classic` (one line per window) |
| `bar_mode` | `str` | `"left"` | Bars show `% left` or `% used` |
| `edge_peek` | `bool` | `False` | Edge snap & auto-hide on all four screen edges |
| `notify_on_refresh` | `bool` | `False` | Local toast when a quota window refreshes to 100% |
| `opacity_idx` | `int` | `0` | Window opacity step (`◐` cycles 96% / 88% / 76%) |
| `custom_limits` | `dict` | Claude `110M/700M`, Gemini `75M/350M` | 5h and 7d token budgets for fallback estimation |
| `live_cli_sync` | `bool` | `False` | Opt-in background `agy --no-server usage --json` sync (5 to 15 minutes, see 3.2) |
| `claude_usage_poll` | `bool` | `False` | Opt-in online Claude usage poll (see 3.2) |
| `check_updates` | `bool` | `False` | Opt-in GitHub Releases version check |
| `hidden_providers` | `list[str]` | `[]` | Providers unchecked in `AI▾` |
| `theme` | `dict` | `default_theme_config()` | Active theme mode, colors, scene, and `colorblind` flag |

---

## 7. Build & Release Pipeline

`.github/workflows/release.yml` builds native Rust binaries when a GitHub Release is **published** (the normal path: `gh release create vX.Y.Z.W` creates the tag through the API, which does not fire a tag `push` event), when a `v*` tag is pushed with `git push origin vX.Y.Z.W`, or manually (`gh workflow run release.yml --ref vX.Y.Z.W`):
- **Test gate:** the `test` job reuses `.github/workflows/ci.yml` (Python suite and `cargo test`); binaries build only if it passes. `ci.yml` also runs on every push and pull request.
- **Version check:** on a release, `tests/test_version_consistency.py` checks that the tag equals `APP_VERSION` in `token_meter.py` and `rust/src/main.rs`, and that `rust/Cargo.toml` carries its first three parts. Each binary ships with a `.sha256` checksum file.
- **Logs:** warnings and errors that used to be ignored go to `token_meter.log` next to `config.json` (Python) or `<config folder>/token_meter/token_meter.log` (Rust), capped at about 256 KB.
- **Parity fixtures:** `tests/fixtures/parity/<case>/` holds a fake home folder and `case.json` (fixed clock, expected results). `tests/test_parity_fixtures.py` and the Rust `parity_fixtures` test run the same cases, so a Python vs Rust difference fails CI. Add a case whenever a collector changes.
- **Matrix:** `windows-latest` (`TokenMeter-Windows.exe`), `macos-latest` (`TokenMeter-macOS`), `ubuntu-latest` (`TokenMeter-Linux`).
- **Optimizations:** `Swatinem/rust-cache@v2` (`workspaces: rust`), `fail-fast: false`, and immediate per-OS binary upload via `softprops/action-gh-release@v2` so Windows and Linux attach as soon as they finish without waiting on macOS runner queues.
- **Version bumps:** app changes bump `APP_VERSION` in both `token_meter.py` and `rust/src/main.rs` (format `vMajor.Intermediate.Feature.Patch`); documentation-only changes do not.

---

## 8. Developer Workflow & Local-Only Material

Rules live in `AGENTS.md` (privacy, git flow `feature/fsdc-XXXX-title` -> `develop` -> `main`, Python/Rust parity, versioning, commit format). These paths are gitignored and stay on the developer's machine:

| Path | Purpose |
| :--- | :--- |
| `agents/agent_sessions/YYMMDD_SESSIONS.md` | One session log per day (UTC+8). "start the session" briefs the open decisions; "end the session" lists what to decide next. |
| `docs/DECISIONS.md` | Every developer decision and agent inquiry (`D-NNN`, status `open` / `decided`). |
| `docs/reviews/` | Agent reviews on request: `<agent_name>_YYMMDD_<review-or-request-title>.md`. |
| `docs/release_notes/` | Release notes passed to `gh release create --notes-file`. |
| `learning/` | `CURRICULUM.md` and `INTERACTIVE_LEARNING.html` for learning the codebase. |
| `graphify-out/`, `.graphifyignore` | Offline code map from [graphify](https://pypi.org/project/graphifyy/). |

**Code map:** install once with `uv tool install graphifyy` (or `pipx install graphifyy`), build with `graphify extract . --code-only`, refresh after changes with `graphify update .`. Start from `graphify-out/GRAPH_REPORT.md`, then use `graphify explain "<name>"`, `graphify path "A" "B"` or `graphify query "<question>"` instead of reading whole files. Code-only mode parses locally and sends nothing over the network.
