# Project Memory — Just a Token Meter

- **Remote:** `https://github.com/phy6geniuxGH/just_a_token_meter.git`
- **Current Version:** `v0.1.0.0` (Phase 0 MVP)
- **Implementations:**
  - Python (zero external dependencies, stdlib `tkinter`, `sqlite3`, `json`)
  - Rust (`rust/` native `eframe` / `egui` + `rusqlite` bundled)
- **Key Architectural Decisions:**
  - Read-only local log scanning with file `(mtime_ns, size)` caching for low-CPU 3s polling.
  - Claude deduplication by `message.id` / `requestId`; OpenAI rollout deltas + `state_*.sqlite` historical merge; Google AI Antigravity transcripts + Gemini CLI chats.
  - Zero network calls; `config.json` git-ignored.
  - Cross-platform release binaries built via GitHub Actions (`.github/workflows/release.yml`) on `v*` tags.
