# AGENTS.md — Just a Token Meter

## Project Overview
Lightweight, 100% local, cross-platform desktop widget (Python `tkinter` + native Rust `eframe`/`egui`) displaying real-time CLI token usage across installed AI coding agents (Claude, OpenAI, Google AI, plus auto-detected CLIs).

## Hard Rules
1. **Privacy & Safety First:** Never make network calls, never log or transmit credentials/API keys/emails/prompts, and never commit `config.json`, personal paths, or secrets.
2. **Git Routine (`main`, `develop`, `feature/fsdc-XXXX-title`):**
   - Develop on `feature/fsdc-XXXX-title`, merge to `develop` for `v0.XX.0.0`, merge to `main` for milestones (`v0.0.1.0`, `v0.1.0.0`, `v1.0.0.0`).
   - Commit format: `just_a_token_meter/fsdc-YYMMDD-HHMM: <message>, app vXX.XX.XX.XX`
   - Do not push or modify remote branches without explicit developer permission.
3. **Versioning (`vXX.XX.XX.XX`):** `[Major].[Intermediate].[Feature].[Patch]`. `v0.1.0.0` is Phase 0 MVP.
4. **Session & Tracker Logging:** Log development sessions in `agents/agent_sessions/YYMMDD_SESSIONS.md` (UTC+8 Manila time) and maintain `agents/PROJECT_MEMORY.md` and `agents/DEVELOPMENT_TRACKER.md` using the `H/P/F/S/M/E/X/T` taxonomy.
5. **Cross-Platform Parity:** Keep Python (`token_meter.py`, `collectors.py`, `charts.py`, `themes.py`, `backgrounds.py`, `icons.py`) and Rust (`rust/src/`) working cleanly on Windows, macOS, and Linux.
