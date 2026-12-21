# Just a Token Meter — Codebase Documentation

Comprehensive architecture, module reference, data pipeline, and UI documentation for **Just a Token Meter** (Python `tkinter` + native Rust `eframe`/`egui`).

---

## 1. Project Overview

**Just a Token Meter** is a lightweight, cross-platform (Windows, macOS, Linux), always-on-top desktop widget that tracks real-time local CLI token usage and quota availability across installed AI coding agents (**Claude**, **OpenAI / Codex**, **Google AI / Gemini / Antigravity**, plus auto-detected CLIs like OpenCode, GitHub Copilot, Cursor, and Aider).

### Core Design Principles
- **100% Local & Offline by Default:** Reads only local CLI session logs and non-secret quota caches. Makes zero network calls unless the user explicitly opts in via **Live CLI Sync**, **Claude usage poll** or **Check Updates** in Settings.
- **Zero Secrets Touched:** Never reads, logs, or transmits API keys, OAuth tokens, prompt contents, or personal messages.
- **Cross-Platform Parity:** Both the zero-dependency Python implementation (`token_meter.py`) and the native Rust implementation (`rust/src/main.rs`) share the same collectors, quota logic, visualizations, themes, and UX controls.

---

## 2. Repository Structure

```text
just_a_token_meter/
├── token_meter.py               # Main Python tkinter desktop widget
├── collectors.py                # Local CLI log parsers, 3-tier quota engine, fixed-block windows
├── charts.py                    # Daily Usage (stacked bar / faded area) & Activity Heatmap cards
├── themes.py                    # 6-mode Theme Engine + Colorblind-Safe (Okabe-Ito & Cividis)
├── backgrounds.py               # 5 animated scenic canvas backdrops (galactic, jellyfish, sky, bubbles, day_night)
├── icons.py                     # Scalable vector logos (Claude, OpenAI, Google AI, generic)
├── launch_widget.vbs            # Silent Windows launcher (no console window)
├── launch.sh                    # Background Linux / macOS launcher
├── TokenMeter.command           # Double-click macOS Finder launcher
├── TokenMeter.desktop           # Linux desktop entry
├── create_desktop_shortcut.ps1  # Windows Desktop / Startup shortcut generator
├── rust/
│   ├── Cargo.toml               # Native Rust manifest (eframe 0.31, rusqlite 0.32, chrono, walkdir, dirs)
│   └── src/
│       ├── main.rs              # Native Rust egui widget (full feature parity)
│       └── collectors.rs        # Native Rust log parsers, SQLite reader, Orca cache & CLI sync
├── docs/
│   └── DOCUMENTATION.md         # This file
├── assets/
│   └── demo.gif                 # README demo animation
├── .github/workflows/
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
   - **Opt-in Live CLI Sync (OFF by default):** When enabled or triggered via `CAP▾ → Sync Now`, runs `agy --no-server usage --json` in a background thread (`CREATE_NO_WINDOW` on Windows) to fetch exact Google AI `gemini-5h` and `gemini-weekly` remaining fractions and reset timestamps. `--no-server` keeps agy from relaunching itself to start a shared server, which opened a visible console window. Auto sync runs at most every 5 minutes and only when Gemini was used since the last sync, otherwise every 15 minutes (`should_auto_sync_cli`). A call that exceeds 15 seconds is stopped together with any child processes.
   - **Opt-in Claude usage poll (OFF by default, online):** Claude quota is shared with claude.ai, the desktop app and cloud sessions, which leave no local logs, and `~/.claude.json` only refreshes while Claude Code runs. When enabled, the meter asks `https://api.anthropic.com/api/oauth/usage` (header `anthropic-beta: oauth-2025-04-20`, the endpoint Claude Code itself uses, undocumented) with Claude Code's sign-in token from `~/.claude/.credentials.json` (`claudeAiOauth.accessToken`). It polls at most every 5 minutes and only when the newest Claude reading is over 9 minutes old (`should_poll_claude_usage`); the header refresh button can poll once a minute. The token is read-only: never stored, logged or refreshed, and sent only to api.anthropic.com (Rust passes it to `curl` on stdin, not the command line). An expired token or a failed call backs off 15 minutes and the bars fall back to the local cache.
   - **Local Orca Quota Cache (100% offline, automatic when installed):** Reads only `[recorded_ts, used_pct, resets_at]` from `orca-usage-readings.json` (`%APPDATA%/orca` on Windows, `~/Library/Application Support/orca` on macOS, `~/.config/orca` on Linux). Expired windows (`resets_at <= now`) are skipped; recently expired Claude 5h boundaries anchor post-reset block counting.
2. **Tier 2 — Claude Local Metadata Cache (`~/.claude.json`):**
   - Reads only `cachedUsageUtilization.utilization.{five_hour, seven_day}` (`utilization`, `resets_at`) for exact server reset clocks and cache-anchored utilization.
3. **Tier 3 — Fixed-Anchor Local Block Fallback (`~` prefix):**
   - `_compute_fixed_window()` / `compute_fixed_window()` walks recent events chronologically to reconstruct fixed-anchor 5h and 7d blocks (hour-snapped for Claude, exact-timestamp for Google AI). Once a block's end passes, usage resets to `0` (`100% left`) until a new request opens the next block.
   - Calibrated default token caps: **Claude** `110M / 700M`, **Google AI** `75M / 350M` (customizable or one-click auto-calibrated via `CAP▾` using official `% left`).

**Freshness rule:** a server reading is shown as live (no `~`) only while it is under 10 minutes old (`LIVE_MAX_AGE_SECS`). Quotas are shared with surfaces that leave no local logs (claude.ai, the desktop app, cloud sessions), so an older reading keeps its value but shows `~` and `as of HH:MM` (the time the reading was taken) until the provider is polled again. Inferred `100% left` bars with no server reading are never live.

---

## 4. Python UI Modules

### 4.1 `token_meter.py`
Main frameless, always-on-top `tk.Tk` desktop widget (`TokenMeterApp`):
- **Header:** Responsive speedometer gauge icon (needle eases toward live peak 5h usage), animated moving & blinking eye replacing `'O'` in `TOKEN METER`, live refresh interval pill (`2s / 3s / 5s / 10s`), and anchored controls (`AI▾`, `THM▾`, `CAP▾`, `MOD`, `VIZ`, `↻`, `◐`, `PIN`, `▾/▸`, `×`).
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

### 4.2 `charts.py`
- **`DailyStackedBarCard`:** Daily token distribution across providers with `3D | 5D | 7D | 2W | 1M | 3M` ranges, `Bar | Area` toggle (5-band faded area fill + dashed provider lines), clickable day selector (`▲`), and cached non-flickering clickable provider icon filter pills (default `All`).
- **`ActivityHeatmapCard`:** GitHub-style contribution heatmap with `3M | 6M | 9M | 1Y` views (`6M` default renders strictly square tiles edge-to-edge; `9M`/`1Y` scroll horizontally), provider icon filter buttons, hover date/token readout, and `Less … More` legend.

### 4.3 `themes.py`, `backgrounds.py`, & `icons.py`
- **`themes.py`:** 6 theme modes (`Single`, `Gradient` with 5 directional patterns, `Seasons`, `Animated`, `Interactive`, `Backgrounds`) + **Colorblind-Safe Palette** (Okabe-Ito high-contrast provider colors + Cividis heatmap ramp).
- **`backgrounds.py`:** `ScenicBackdropCanvas` animated header scenes (`galactic`, `jellyfish`, `sky`, `bubbles`, `day_night`).
- **`icons.py`:** Crisp, pixel-aligned vector logos (`draw_provider_logo`) for Claude, OpenAI, Google AI, and generic providers.

---

## 5. Native Rust Implementation (`rust/`)

Built with `eframe 0.31` / `egui`, `rusqlite 0.32` (bundled SQLite), `chrono`, `walkdir`, `dirs`, and `serde_json`.
- **`rust/src/collectors.rs`:** Mirrors all Python log parsers, fixed-anchor 5h/7d block reconstruction, Claude `~/.claude.json` cache, local Orca cache reader, and opt-in `agy usage --json` sync.
- **`rust/src/main.rs`:** Mirrors the frameless always-on-top UI, 5h/Wk bars with 20%/50% vertical ticks and `<20%` flashing red, horizontal 3-panel compact view, Daily Usage (`Bar`/`Area`), Activity Heatmap (`3M`–`1Y`), Theme Studio + Colorblind-Safe palette, `CAP▾` calibration & CLI Sync, coding-font status banner, and opt-in update checker.

---

## 6. Configuration (`config.json`)

Stored locally next to `token_meter.py` (excluded from Git via `.gitignore`):

| Key | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `x`, `y`, `window_width` | `int` | `None`, `None`, `392` | Last window position (multi-monitor aware) and width |
| `timeframe` | `str` | `"5h"` | Active tab (`5h`, `today`, `7d`, `30d`, `all`) |
| `refresh_ms` | `int` | `3000` | Background polling interval (`2000`, `3000`, `5000`, `10000`) |
| `compact`, `always_on_top`, `show_models`, `show_charts` | `bool` | `False`, `True`, `True`, `True` | View & window mode toggles |
| `custom_limits` | `dict` | Claude `110M/700M`, Gemini `75M/350M` | 5h and 7d token budgets for fallback estimation |
| `live_cli_sync` | `bool` | `False` | Opt-in 5-minute background `agy usage --json` sync |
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
