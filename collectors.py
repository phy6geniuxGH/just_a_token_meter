"""Local CLI token usage collectors for Claude Code, Codex CLI, and Gemini/Antigravity CLI.

Supports:
- 5h rolling window, Today, 7d (Weekly), 30d, and All-time views
- Separate 5h and Weekly (7d) usage & rate-limit tracking (with reset countdowns for Codex)
- Per-model family breakdowns (Claude: Opus/Sonnet/Haiku; OpenAI: Astra/Sol/Terra/Luna;
  Google AI Pro / Gemini: Neon/Carbon/Hydrogen/Pro/Flash)
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


# Errors that used to be swallowed silently are logged here; the app writes WARNING+ to
# token_meter.log next to config.json (see token_meter.setup_logging).
log = logging.getLogger("token_meter.collectors")

TIMEFRAMES = ("5h", "today", "7d", "30d", "all")
TIMEFRAME_LABELS = {
    "5h": "5h",
    "today": "Today",
    "7d": "7d",
    "30d": "30d",
    "all": "All",
}

CANONICAL_MODELS: dict[str, tuple[str, ...]] = {
    "claude": ("Opus", "Sonnet", "Haiku"),
    "codex": ("Astra", "Sol", "Terra", "Luna"),
    "gemini": ("Neon", "Carbon", "Hydrogen", "Pro", "Flash", "Opus", "Sonnet"),
    "opencode": ("Default",),
    "copilot": ("Default",),
    "cursor": ("Default",),
    "aider": ("Default",),
}

DEFAULT_CUSTOM_LIMITS: dict[str, dict[str, int]] = {
    "claude": {"5h_tokens": 110_000_000, "7d_tokens": 700_000_000},
    "gemini": {"5h_tokens": 75_000_000, "7d_tokens": 350_000_000},
}


def detect_claude_tier(home: pathlib.Path) -> str:
    """Safely reads only non-secret subscription tier metadata from Claude credentials."""
    cred = home / ".claude" / ".credentials.json"
    if cred.exists():
        try:
            data = json.loads(cred.read_text(encoding="utf-8", errors="ignore"))
            oa = data.get("claudeAiOauth") if isinstance(data, dict) else None
            if isinstance(oa, dict):
                sub = str(oa.get("subscriptionType") or "").strip().lower()
                if sub:
                    return sub.capitalize()
        except Exception:
            pass
    return "Pro"


def detect_openai_tier(home: pathlib.Path, latest_rl: dict[str, Any] | None = None) -> str:
    """Safely detects OpenAI / Codex subscription tier (Plus, Pro, Team, API)."""
    if isinstance(latest_rl, dict):
        plan = str(latest_rl.get("plan_type") or "").strip().lower()
        if plan:
            return plan.capitalize()
    auth = home / ".codex" / "auth.json"
    if auth.exists():
        try:
            data = json.loads(auth.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                plan = str(data.get("plan_type") or data.get("plan") or "").strip().lower()
                if plan:
                    return plan.capitalize()
                mode = str(data.get("auth_mode") or "").strip().lower()
                if mode == "chatgpt":
                    return "Plus"
                if mode == "api_key" or data.get("OPENAI_API_KEY"):
                    return "API"
        except Exception:
            pass
    return "Plus"


def detect_google_tier(home: pathlib.Path) -> str:
    """Safely detects Google AI tier (Pro, Ultra, Workspace, API) from non-secret local metadata."""
    g = home / ".gemini"
    for p in (g / "settings.json", g / "antigravity" / "settings.json"):
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(data, dict):
                    for k in ("tier", "plan", "subscription", "subscriptionTier"):
                        v = str(data.get(k) or "").strip().lower()
                        if v:
                            return v.capitalize()
            except Exception:
                pass
    acct = g / "google_accounts.json"
    if acct.exists():
        try:
            data = json.loads(acct.read_text(encoding="utf-8", errors="ignore"))
            active = str(data.get("active") or "").strip().lower() if isinstance(data, dict) else ""
            if active and "@" in active and not active.endswith("@gmail.com"):
                return "Workspace"
            if active:
                return "Pro"
        except Exception:
            pass
    if (g / "oauth_creds.json").exists():
        return "Pro"
    return "API"


def detect_installed_providers(home: pathlib.Path) -> list[str]:
    """Auto-detects AI CLI providers present on the user's machine."""
    detected: list[str] = []
    if (home / ".claude").exists():
        detected.append("claude")
    if (home / ".codex").exists():
        detected.append("codex")
    if (home / ".gemini").exists():
        detected.append("gemini")
    if (home / ".local" / "share" / "opencode").exists() or (home / ".opencode").exists():
        detected.append("opencode")
    if (home / ".copilot").exists() or (home / ".config" / "github-copilot").exists():
        detected.append("copilot")
    if (home / ".cursor" / "chats").exists() or (home / ".cursor" / "projects").exists():
        detected.append("cursor")
    if (home / ".aider.chat.history.md").exists() or (home / ".aider").exists():
        detected.append("aider")
    return detected


def normalize_model_family(agent: str, raw_model: str) -> str:
    """Maps a raw model identifier into a clean subscription model family name."""
    m = (raw_model or "").strip().lower()
    if not m or m == "<synthetic>":
        return "Other"

    if agent == "claude":
        if "opus" in m:
            return "Opus"
        if "sonnet" in m:
            return "Sonnet"
        if "haiku" in m:
            return "Haiku"
        return "Other"

    if agent == "codex":
        if "astra" in m:
            return "Astra"
        if "sol" in m:
            return "Sol"
        if "terra" in m:
            return "Terra"
        if "luna" in m:
            return "Luna"
        return "Other"

    if agent == "gemini":
        if "opus" in m:
            return "Opus"
        if "sonnet" in m:
            return "Sonnet"
        if "neon" in m:
            return "Neon"
        if "carbon" in m:
            return "Carbon"
        if "hydrogen" in m:
            return "Hydrogen"
        if "flash" in m:
            return "Flash"
        if "pro" in m:
            return "Pro"
        return "Other"

    return "Other"


@dataclass
class TokenEvent:
    timestamp: float  # Unix epoch seconds (UTC)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_tokens: int = 0
    total_tokens: int = 0
    model: str = ""


@dataclass
class AgentSummary:
    agent: str
    display_name: str
    accent_color: str
    tier: str = ""
    logo_kind: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_tokens: int = 0
    total_tokens: int = 0
    sessions_count: int = 0
    last_activity: float | None = None
    top_model: str = ""
    # Separate 5h and Weekly (7d) tracking
    window_5h_tokens: int = 0
    window_7d_tokens: int = 0
    limit_5h_pct: float | None = None
    avail_5h_pct: float | None = None
    limit_5h_is_live: bool = False
    limit_5h_resets_at: float | None = None
    # When the server reading behind a bar was taken (0 = unknown); shown when the bar is not live.
    limit_5h_as_of: float = 0.0
    limit_7d_pct: float | None = None
    avail_7d_pct: float | None = None
    limit_7d_is_live: bool = False
    limit_7d_resets_at: float | None = None
    limit_7d_as_of: float = 0.0
    # Ordered model family -> tokens in selected timeframe
    model_usage: dict[str, int] = field(default_factory=dict)
    # Local date ("YYYY-MM-DD") -> total tokens (for stacked bar chart & 3-month heatmap)
    daily_tokens: dict[str, int] = field(default_factory=dict)
    source_note: str = ""


def _parse_iso_timestamp(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        return ts
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _to_int(value: Any) -> int:
    """Lenient int(): numbers and numeric strings convert, anything else is 0 (never raises)."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == value and abs(value) != float("inf") else 0
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except ValueError:
            return 0
    return 0


def _timeframe_cutoff(timeframe: str, now_local: datetime | None = None) -> float | None:
    if timeframe == "all":
        return None
    now_local = now_local or datetime.now().astimezone()
    if timeframe == "5h":
        return (now_local - timedelta(hours=5)).timestamp()
    if timeframe == "today":
        start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        return start.timestamp()
    if timeframe == "7d":
        return (now_local - timedelta(days=7)).timestamp()
    if timeframe == "30d":
        return (now_local - timedelta(days=30)).timestamp()
    return None


def format_tokens(count: int) -> str:
    n = int(count or 0)
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def format_relative_time(ts: float | None) -> str:
    if not ts:
        return "No activity"
    diff = max(0, int(time.time() - ts))
    if diff < 60:
        return "just now"
    if diff < 3600:
        return f"{diff // 60}m ago"
    if diff < 86400:
        return f"{diff // 3600}h ago"
    return f"{diff // 86400}d ago"


def format_reset_countdown(resets_at: float | None) -> str:
    if not resets_at:
        return ""
    diff = int(resets_at - time.time())
    if diff <= 0:
        return "now"
    days = diff // 86400
    hours = (diff % 86400) // 3600
    mins = (diff % 3600) // 60
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{max(1, mins)}m"


def format_reset_time_and_eta(resets_at: float | None, include_date: bool = False) -> str:
    """Formats a reset timestamp as local clock time + minutes/duration remaining."""
    if not resets_at:
        return "—"
    dt = datetime.fromtimestamp(resets_at).astimezone()
    eta = format_reset_countdown(resets_at)
    clock = dt.strftime("%b %d %H:%M") if include_date else dt.strftime("%H:%M")
    return f"{clock} ({eta})"


# Shown instead of a countdown while no 5h window is running (Python & Rust `RESET_IDLE_TEXT`).
RESET_IDLE_TEXT = "on next use"


def is_5h_idle(summary: AgentSummary) -> bool:
    """True when Claude has no 5h window running, so there is no reset time to count down to.

    Claude's 5h window starts with the first message after the previous window ends. Mirrors Rust.
    """
    return (
        summary.agent == "claude"
        and summary.limit_5h_resets_at is None
        and summary.window_5h_tokens == 0
        and summary.avail_5h_pct is not None
        and summary.avail_5h_pct >= 99.5
    )


def _day_key(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d")


def _compute_fixed_window(
    events: list[TokenEvent],
    window_secs: int,
    now_ts: float,
    snap_hour: bool = False,
) -> tuple[int, float | None, float | None]:
    """Computes the active fixed-anchor quota block (tokens, block_start, block_end).

    Claude and Google AI use fixed-anchor 5h / 7d blocks (starting on the first request
    after the previous block expires) rather than continuous rolling windows. Once a
    block's end timestamp passes, usage resets to 0 until a new request starts the next block.
    """
    if not events:
        return 0, None, None
    # Walk recent 30 days of events chronologically to reconstruct block boundaries
    min_ts = now_ts - max(30 * 86400, window_secs * 3)
    recent = [e for e in events if e.timestamp >= min_ts]
    if not recent:
        return 0, None, None
    recent.sort(key=lambda e: e.timestamp)

    block_start: float | None = None
    block_end: float | None = None
    block_tokens = 0
    for ev in recent:
        if block_end is None or ev.timestamp >= block_end:
            block_start = float((int(ev.timestamp) // 3600) * 3600) if snap_hour else ev.timestamp
            block_end = block_start + window_secs
            block_tokens = ev.total_tokens
        else:
            block_tokens += ev.total_tokens

    if block_end is None or now_ts >= block_end:
        return 0, None, None
    return block_tokens, block_start, block_end


# Calibration guards for server quota readings (see _calibrate_cap / _project_quota_reading).
CALIB_MIN_USED_PCT = 5.0  # below this, integer-rounded server percentages are too coarse to calibrate
CALIB_MIN_TOKENS = 1_000_000  # minimum local tokens inside the window at the reading
CAP_FLOOR_FRACTION = 0.25  # calibrated capacity never drops below 25% of the default cap
CALIB_MAX_AGE_SECS = 7 * 86400  # a stored calibration is reused for at most one week
MAX_PROJECTED_RISE_PCT = 25.0  # without a fresh reading, estimates rise at most 25 points
# A server reading counts as live only while it is this fresh. Quotas are shared with surfaces that
# leave no local logs (claude.ai, desktop and cloud sessions), so "no local tokens since" does not
# mean "nothing changed".
LIVE_MAX_AGE_SECS = 600

# Opt-in CLI sync (agy). Auto sync runs at most every CLI_SYNC_MIN_SECS, and only when Gemini was
# used since the last sync, or once CLI_SYNC_MAX_SECS have passed (Orca covers the gap).
CLI_SYNC_MIN_SECS = 300
CLI_SYNC_MAX_SECS = 900
CLI_TIMEOUT_SECS = 15

# Opt-in Claude usage poll (online). Claude quota is shared with claude.ai, the desktop app and cloud
# sessions, which leave no local logs; ~/.claude.json only refreshes while Claude Code runs. This asks
# the same usage endpoint Claude Code uses, with Claude Code's own sign-in token (read-only: the token
# is never stored, logged or refreshed here, and is sent only to api.anthropic.com).
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_USAGE_BETA = "oauth-2025-04-20"
CLAUDE_POLL_MIN_SECS = 300  # never poll more often than this (auto)
CLAUDE_POLL_FORCE_MIN_SECS = 60  # manual refresh still waits this long between polls
CLAUDE_POLL_STALE_SECS = 540  # poll only when the newest reading is older (stays under LIVE_MAX_AGE_SECS)
CLAUDE_POLL_BACKOFF_SECS = 900  # after a failed poll or a missing / expired token
CLAUDE_POLL_TIMEOUT_SECS = 6


def should_poll_usage(
    now_ts: float, last_attempt_ts: float, newest_reading_ts: float, backoff_until: float = 0.0, force: bool = False
) -> bool:
    """Shared rule (Python & Rust `should_poll_usage`) for the opt-in Claude and OpenAI usage polls."""
    if last_attempt_ts > 0:
        min_gap = CLAUDE_POLL_FORCE_MIN_SECS if force else CLAUDE_POLL_MIN_SECS
        if now_ts - last_attempt_ts < min_gap:
            return False
    if force:
        return True
    if now_ts < backoff_until:
        return False
    return newest_reading_ts <= 0 or now_ts - newest_reading_ts >= CLAUDE_POLL_STALE_SECS


should_poll_claude_usage = should_poll_usage  # name used by v0.1.15.1


def parse_claude_usage_response(data: Any, now_ts: float) -> dict[str, tuple[float, float, float | None]]:
    """Maps the usage response ({five_hour|seven_day: {utilization: 0-100, resets_at}}) to live readings."""
    out: dict[str, tuple[float, float, float | None]] = {}
    if not isinstance(data, dict):
        return out
    for key, win in (("five_hour", "5h"), ("seven_day", "7d")):
        w = data.get(key)
        if not isinstance(w, dict):
            continue
        try:
            pct = float(w.get("utilization"))
        except (TypeError, ValueError):
            continue
        out[win] = (now_ts, max(0.0, min(100.0, pct)), _parse_iso_timestamp(w.get("resets_at")))
    return out


def read_claude_oauth_token(home: pathlib.Path, now_ts: float) -> str | None:
    """Claude Code's access token from ~/.claude/.credentials.json, or None if missing or expired."""
    cred = home / ".claude" / ".credentials.json"
    try:
        data = json.loads(cred.read_text(encoding="utf-8", errors="ignore"))
    except Exception:  # noqa: BLE001 - missing or unreadable: no poll
        return None
    oa = data.get("claudeAiOauth") if isinstance(data, dict) else None
    if not isinstance(oa, dict):
        return None
    token = oa.get("accessToken")
    if not isinstance(token, str) or not token:
        return None
    exp = oa.get("expiresAt")
    if isinstance(exp, (int, float)) and exp / 1000.0 <= now_ts + 60:
        return None  # expired: Claude Code renews it on its next run; never refreshed here
    return token


def claude_signin_issue(home: pathlib.Path) -> str:
    """Why `read_claude_oauth_token` found no usable token: "expired" or "signin".

    "expired": a sign-in is saved, only its short-lived access token ran out, and Claude Code renews
    it on its next use. "signin": no renewable sign-in was found. Mirrors Rust.
    """
    try:
        data = json.loads((home / ".claude" / ".credentials.json").read_text(encoding="utf-8", errors="ignore"))
    except Exception:  # noqa: BLE001 - missing or unreadable
        return "signin"
    oa = data.get("claudeAiOauth") if isinstance(data, dict) else None
    if isinstance(oa, dict) and oa.get("accessToken") and oa.get("refreshToken"):
        return "expired"
    return "signin"


def claude_credentials_mtime(home: pathlib.Path) -> float:
    """Modified time of Claude Code's credentials file (0 = missing)."""
    try:
        return (home / ".claude" / ".credentials.json").stat().st_mtime
    except OSError:
        return 0.0


# Opt-in OpenAI (Codex) usage poll (online). Same reason and rules as the Claude poll: ChatGPT and
# Codex cloud use leave no local logs, and rollout rate_limits only refresh while the Codex CLI runs.
# Asks the endpoint the Codex CLI uses, with its sign-in token from ~/.codex/auth.json (read-only:
# never stored, logged or refreshed; sent only to chatgpt.com).
OPENAI_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"


def _jwt_exp(token: str) -> float | None:
    """The `exp` claim of a JWT (payload only, signature not checked), or None."""
    import base64

    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload.encode("ascii"))).get("exp")
        return float(exp) if isinstance(exp, (int, float)) else None
    except Exception:  # noqa: BLE001 - not a JWT
        return None


def read_codex_oauth_token(home: pathlib.Path, now_ts: float) -> tuple[str, str | None] | None:
    """(access_token, account_id) from ~/.codex/auth.json, or None if missing, API-key only or expired."""
    try:
        data = json.loads((home / ".codex" / "auth.json").read_text(encoding="utf-8", errors="ignore"))
    except Exception:  # noqa: BLE001 - missing or unreadable: no poll
        return None
    tokens = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(tokens, dict):
        return None  # API-key sign-in has no plan quota to show
    token = tokens.get("access_token")
    if not isinstance(token, str) or not token.strip():
        return None
    exp = _jwt_exp(token.strip())
    if exp is not None and exp <= now_ts + 60:
        return None  # expired: the Codex CLI renews it on its next run; never refreshed here
    acct = tokens.get("account_id")
    return token.strip(), (acct.strip() if isinstance(acct, str) and acct.strip() else None)


def parse_openai_usage_response(data: Any, now_ts: float) -> dict[str, tuple[float, float, float | None]]:
    """Maps {rate_limit: {primary_window|secondary_window: {used_percent, limit_window_seconds, reset_at}}}.

    Windows are mapped by length (< 1 day = 5h bar), like rollout rate_limits, since some plans report
    the weekly window as primary.
    """
    out: dict[str, tuple[float, float, float | None]] = {}
    if not isinstance(data, dict):
        return out
    rl = data.get("rate_limit") or data.get("rateLimit") or data.get("rate_limits") or data.get("rateLimits")
    if not isinstance(rl, dict):
        return out
    for keys, default_secs in ((("primary_window", "primaryWindow", "primary"), 5 * 3600), (("secondary_window", "secondaryWindow", "secondary"), 7 * 86400)):
        w = next((rl[k] for k in keys if isinstance(rl.get(k), dict)), None)
        if w is None:
            continue
        try:
            pct = float(w.get("used_percent", w.get("usedPercent")))
        except (TypeError, ValueError):
            continue
        try:
            win_secs = int(float(w.get("limit_window_seconds") or w.get("limitWindowSeconds") or 0)) or default_secs
        except (TypeError, ValueError):
            win_secs = default_secs
        reset = _parse_iso_timestamp(w.get("reset_at", w.get("resetAt", w.get("resets_at"))))
        if reset is None and w.get("reset_after_seconds") is not None:
            try:
                reset = now_ts + float(w["reset_after_seconds"])
            except (TypeError, ValueError):
                reset = None
        out["5h" if win_secs < 86400 else "7d"] = (now_ts, max(0.0, min(100.0, pct)), reset)
    return out


def _http_get_json(url: str, headers: dict[str, str], timeout: float) -> Any:
    import urllib.request

    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def should_auto_sync_cli(now_ts: float, last_sync_ts: float, gemini_last_activity: float | None) -> bool:
    """Shared rule (Python & Rust `should_auto_sync_cli`) for the automatic agy sync."""
    if last_sync_ts <= 0:
        return True
    age = now_ts - last_sync_ts
    if age >= CLI_SYNC_MAX_SECS:
        return True
    return age >= CLI_SYNC_MIN_SECS and gemini_last_activity is not None and gemini_last_activity > last_sync_ts


def _run_hidden(args: list[str], timeout: float) -> subprocess.CompletedProcess[str] | None:
    """Runs a CLI without a console window; on timeout ends it and every process it started."""
    kwargs: dict[str, Any] = {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL, "text": True}
    if sys.platform == "win32":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = si
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    proc = subprocess.Popen(args, **kwargs)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc.pid)
        proc.kill()
        proc.communicate()
        log.warning("%s did not finish within %ss and was stopped", os.path.basename(args[0]), timeout)
        return None
    return subprocess.CompletedProcess(args, proc.returncode, out, None)


def _kill_tree(pid: int) -> None:
    """Ends a process and its children (Windows: taskkill /T, itself started without a window)."""
    if sys.platform != "win32":
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            timeout=5,
            check=False,
        )
    except Exception:  # noqa: BLE001 - best effort
        pass


def _calibrate_cap(
    events: list[tuple[float, int]],
    window_secs: int,
    rec_ts: float,
    used_pct: float | None,
    resets_at: float | None,
    default_cap: float = 0.0,
    prev_cap: float = 0.0,
) -> tuple[float, float]:
    """Estimates the token capacity of a quota window. Returns (cap, reliable_measurement).

    Local logs only see this machine, while the server percentage also counts claude.ai web,
    the desktop app, other PCs and cloud tasks. So `tokens_at_reading / used_fraction` is a
    LOWER bound of the true capacity, and the largest recent reliable measurement is the best
    estimate:
    - reliable measurement (used >= 5% and >= 1M local tokens): cap = max(measured, prev_cap)
    - otherwise: prev_cap if known, else a rough measurement (used >= 1%), else default_cap
    - never below CAP_FLOOR_FRACTION * default_cap
    `reliable_measurement` is the raw measured cap when reliable (to be stored), else 0.0.
    """
    measured = 0.0
    reliable = 0.0
    if used_pct is not None and rec_ts > 0.0 and used_pct >= 1.0:
        start = (resets_at - window_secs) if resets_at is not None else rec_ts - window_secs
        tok = sum(t for ts, t in events if start <= ts <= rec_ts)
        if tok > 0:
            measured = tok / (used_pct / 100.0)
            if used_pct >= CALIB_MIN_USED_PCT and tok >= CALIB_MIN_TOKENS:
                reliable = measured
    if reliable > 0.0:
        cap = max(reliable, prev_cap)
    elif prev_cap > 0.0:
        cap = prev_cap
    elif measured > 0.0:
        cap = measured
    else:
        cap = float(default_cap)
    cap = max(cap, CAP_FLOOR_FRACTION * float(default_cap))
    return cap, reliable


def _bounded_estimate(value: float, base_pct: float) -> float:
    """Caps an estimate at 100% and at MAX_PROJECTED_RISE_PCT above the last server value."""
    return min(100.0, base_pct + MAX_PROJECTED_RISE_PCT, value)


def _project_quota_reading(
    events: list[tuple[float, int]],
    window_secs: int,
    now_ts: float,
    rec_ts: float,
    used_pct: float | None,
    resets_at: float | None,
    cap: float = 0.0,
    recurring: bool = False,
    snap_hour: bool = False,
) -> tuple[float, float | None, bool, int] | None:
    """Projects a server quota reading (taken at `rec_ts`) onto `now_ts`.

    Returns (used_pct, resets_at, is_live, window_tokens), or None when nothing reliable can be said.
    `cap` is the window's token capacity from `_calibrate_cap` (0 = unknown).

    - Reading still current, no local tokens since it was taken -> exact server value (live).
    - Reading still current, local tokens since -> server value + delta / cap (estimate).
    - Reading's window already reset (provider not re-polled yet) -> roll into the next window and
      estimate from tokens used since the reset (0 tokens -> 0% used, still an estimate).
    - A reading with an unknown time (`rec_ts <= 0`) is never shown as live.
    - A reading older than LIVE_MAX_AGE_SECS is never shown as live (value kept, marked estimate).
    - Estimates rise at most MAX_PROJECTED_RISE_PCT above the server value (0 after a reset).
    """
    if used_pct is None:
        return None
    used_pct = max(0.0, min(100.0, float(used_pct)))
    exact_time = rec_ts > 0.0
    fresh = exact_time and now_ts - rec_ts < LIVE_MAX_AGE_SECS

    if resets_at is None:
        # No reset boundary known: trust the reading for at most one window length.
        if not exact_time or now_ts - rec_ts >= window_secs:
            return None
        delta = sum(t for ts, t in events if ts > rec_ts)
        win_tok = sum(t for ts, t in events if ts >= rec_ts - window_secs)
        if delta == 0 or now_ts - rec_ts < 120:
            return used_pct, None, fresh, win_tok
        if cap > 0.0:
            return _bounded_estimate(used_pct + delta / cap * 100.0, used_pct), None, False, win_tok
        return used_pct, None, False, win_tok

    old_start = resets_at - window_secs
    if resets_at > now_ts:
        win_tok = sum(t for ts, t in events if ts >= old_start)
        delta = sum(t for ts, t in events if ts >= old_start and exact_time and ts > rec_ts)
        if delta == 0 or (exact_time and now_ts - rec_ts < 120):
            return used_pct, resets_at, fresh, win_tok
        if cap <= 0.0:
            return used_pct, resets_at, False, win_tok
        return _bounded_estimate(used_pct + delta / cap * 100.0, used_pct), resets_at, False, win_tok

    # Window already reset but the provider has not been re-polled yet (an inference, not live).
    if recurring:
        k = int((now_ts - resets_at) // window_secs) + 1
        new_reset = resets_at + k * window_secs
        new_start = new_reset - window_secs
    else:
        after = sorted(ts for ts, t in events if ts >= resets_at and t > 0)
        new_start = None
        for ts in after:
            if new_start is None or ts >= new_start + window_secs:
                new_start = float((int(ts) // 3600) * 3600) if snap_hour else ts
        if new_start is None or new_start + window_secs <= now_ts:
            return 0.0, None, False, 0
        new_reset = new_start + window_secs
    count_from = max(new_start, resets_at)
    win_tok = sum(t for ts, t in events if ts >= count_from)
    if win_tok == 0:
        return 0.0, new_reset, False, 0
    if cap <= 0.0:
        return None
    return _bounded_estimate(win_tok / cap * 100.0, 0.0), new_reset, False, win_tok


def _init_model_usage(agent: str) -> dict[str, int]:
    return {name: 0 for name in CANONICAL_MODELS.get(agent, ())}


class _FileCache:
    """Caches parsed results keyed by (path, mtime_ns, size)."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[int, int, Any]] = {}

    def get(self, path: pathlib.Path) -> tuple[bool, Any]:
        try:
            st = path.stat()
        except OSError:
            return False, None
        key = str(path)
        entry = self._store.get(key)
        if entry and entry[0] == st.st_mtime_ns and entry[1] == st.st_size:
            return True, entry[2]
        return False, None

    def put(self, path: pathlib.Path, value: Any) -> None:
        try:
            st = path.stat()
            self._store[str(path)] = (st.st_mtime_ns, st.st_size, value)
        except OSError:
            pass

    def prune(self, valid_keys: set[str]) -> None:
        stale = [k for k in self._store if k not in valid_keys]
        for k in stale:
            del self._store[k]


class UsageCollector:
    """Collects and aggregates token usage across Claude, Codex, and Gemini CLIs."""

    def __init__(
        self,
        home: pathlib.Path | None = None,
        custom_limits: dict[str, dict[str, int]] | None = None,
        state_path: pathlib.Path | None = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.home = home or pathlib.Path.home()
        # Clock for all collector math; tests and shared fixtures inject a fixed time.
        self._now: Callable[[], float] = now_fn or time.time
        self.custom_limits = custom_limits or {}
        # Last good capacity calibration per "agent:window" -> {"cap": tokens, "ts": reading time}.
        # Persisted to `state_path` when given (the app passes quota_state.json); memory-only otherwise.
        self.state_path = state_path
        self._cap_store: dict[str, dict[str, float]] = self._load_cap_store()
        self._claude_cache = _FileCache()
        self._claude_meta_cache = _FileCache()
        self._orca_cache = _FileCache()
        self._codex_cache = _FileCache()
        self._gemini_cache = _FileCache()
        self._generic_cache = _FileCache()
        # Opt-in live CLI sync results: agent -> {"5h": (ts, used_pct, resets_at), "7d": ...}
        self._live_cli_quotas: dict[str, dict[str, tuple[float, float, float | None]]] = {}
        # Opt-in Claude usage poll state (see poll_claude_usage).
        self._claude_poll_attempt_ts = 0.0
        self._claude_poll_ok_ts = 0.0
        self._claude_poll_backoff_until = 0.0
        # Why the last poll gave no reading: "" (fine), "signin", "expired" or "failed".
        self.claude_poll_issue = ""
        self._claude_poll_cred_mtime = 0.0  # credentials file time at the last online attempt
        self._http_get = _http_get_json  # injectable for tests
        self._openai_poll_attempt_ts = 0.0
        self._openai_poll_ok_ts = 0.0
        self._openai_poll_backoff_until = 0.0
        self._codex_reading_ts = 0.0  # newest exact rollout rate_limits time (set by collect_codex)

    def _find_orca_readings_path(self) -> pathlib.Path | None:
        """Locates Orca's local non-secret usage readings cache if installed (100% offline)."""
        candidates: list[pathlib.Path] = []
        if sys.platform == "win32":
            appdata = os.environ.get("APPDATA")
            if appdata:
                candidates.append(pathlib.Path(appdata) / "orca" / "orca-usage-readings.json")
            candidates.append(self.home / "AppData" / "Roaming" / "orca" / "orca-usage-readings.json")
        elif sys.platform == "darwin":
            candidates.append(
                self.home / "Library" / "Application Support" / "orca" / "orca-usage-readings.json"
            )
        else:
            xdg = os.environ.get("XDG_CONFIG_HOME")
            if xdg:
                candidates.append(pathlib.Path(xdg) / "orca" / "orca-usage-readings.json")
            candidates.append(self.home / ".config" / "orca" / "orca-usage-readings.json")
        for p in candidates:
            if p.exists() and p.is_file():
                return p
        return None

    def _read_orca_quota_cache(self) -> dict[str, dict[str, tuple[float, float, float | None]]]:
        """Safely reads only [recorded_ts, used_pct, resets_at] from local orca-usage-readings.json."""
        path = self._find_orca_readings_path()
        if path is None:
            return {}
        hit, cached = self._orca_cache.get(path)
        if hit:
            return cached

        out: dict[str, dict[str, tuple[float, float, float | None]]] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError) as exc:
            log.warning("could not read Orca readings %s: %s", path, exc)
            data = None
        series = data.get("series") if isinstance(data, dict) else None
        if isinstance(series, dict):
            for key, entry in series.items():
                # One malformed series is skipped on its own; it must not wipe the others.
                try:
                    if not isinstance(entry, dict):
                        continue
                    pts = entry.get("points")
                    if not isinstance(pts, list) or not pts:
                        continue
                    last = pts[-1]
                    if not isinstance(last, list) or len(last) < 2 or last[1] is None:
                        continue
                    parts = str(key).split("|")
                    if len(parts) < 4:
                        continue
                    prov = parts[1].strip().lower()
                    bucket = parts[3].strip().lower()
                    if prov == "claude":
                        agent = "claude"
                        win = "5h" if bucket == "session" else ("7d" if bucket == "weekly" else "")
                    elif prov == "antigravity":
                        agent = "gemini"
                        win = "5h" if bucket == "gemini-5h" else ("7d" if bucket == "gemini-weekly" else "")
                    elif prov == "codex":
                        agent = "codex"
                        win = "5h" if bucket == "session" else ("7d" if bucket == "weekly" else "")
                    else:
                        continue
                    if not win:
                        continue
                    rec_ts = _parse_iso_timestamp(last[0]) or 0.0
                    used_pct = max(0.0, min(100.0, float(last[1])))
                    resets_at = _parse_iso_timestamp(last[2]) if len(last) >= 3 and last[2] else None
                except (TypeError, ValueError) as exc:
                    log.warning("skipped malformed Orca series %r: %s", key, exc)
                    continue
                prev = out.get(agent, {}).get(win)
                if prev is None or rec_ts >= prev[0]:
                    out.setdefault(agent, {})[win] = (rec_ts, used_pct, resets_at)
        self._orca_cache.put(path, out)
        return out

    def sync_live_cli_quotas(self) -> dict[str, bool]:
        """Opt-in live quota sync via user's installed CLIs (only called when explicitly enabled)."""
        synced: dict[str, bool] = {}
        agy_bin = shutil.which("agy")
        if agy_bin:
            try:
                # --no-server: use an embedded language server. Without it agy relaunches itself to
                # start a shared server, and that child opens a visible console window on Windows.
                proc = _run_hidden([agy_bin, "--no-server", "usage", "--json"], CLI_TIMEOUT_SECS)
                if proc is None:
                    return synced
                if proc.returncode == 0 and proc.stdout.strip():
                    data = json.loads(proc.stdout)
                    groups = (
                        data.get("command", {}).get("data", {}).get("groups", [])
                        if isinstance(data, dict)
                        else []
                    )
                    now_ts = time.time()
                    gem_map: dict[str, tuple[float, float, float | None]] = {}
                    for g in groups:
                        if not isinstance(g, dict):
                            continue
                        for b in g.get("buckets") or []:
                            if not isinstance(b, dict):
                                continue
                            bid = str(b.get("id") or "").lower()
                            rem = b.get("remaining_fraction")
                            if rem is None:
                                continue
                            used_pct = max(0.0, min(100.0, (1.0 - float(rem)) * 100.0))
                            rst = _parse_iso_timestamp(b.get("reset_time"))
                            if bid == "gemini-5h":
                                gem_map["5h"] = (now_ts, used_pct, rst)
                            elif bid == "gemini-weekly":
                                gem_map["7d"] = (now_ts, used_pct, rst)
                    if gem_map:
                        self._live_cli_quotas["gemini"] = gem_map
                        synced["gemini"] = True
            except Exception as exc:  # noqa: BLE001 - optional CLI, never fatal
                log.warning("agy usage sync failed: %s", exc)
        return synced

    def poll_claude_usage(self, force: bool = False) -> bool:
        """Opt-in: fetches Claude 5h / weekly usage from the server when local readings are stale.

        Returns True when a fresh reading was stored. Never raises; the token is never logged.
        """
        now = self._now()
        cached = self._read_claude_cached_utilization()
        cache_ts = cached.get("fetched_ts", 0.0) if cached and cached.get("fetched_exact") else 0.0
        newest = max(float(cache_ts or 0.0), self._claude_poll_ok_ts)
        cred_mtime = claude_credentials_mtime(self.home)
        if self.claude_poll_issue == "failed" and cred_mtime != self._claude_poll_cred_mtime:
            # New sign-in or renewed token since the failure: try again without waiting.
            self._claude_poll_attempt_ts = 0.0
            self._claude_poll_backoff_until = 0.0
        if not should_poll_usage(
            now, self._claude_poll_attempt_ts, newest, self._claude_poll_backoff_until, force=force
        ):
            return False
        token = read_claude_oauth_token(self.home, now)
        if token is None:
            # Only a local file was read, so no backoff: a new sign-in is noticed on the next refresh.
            issue = claude_signin_issue(self.home)
            if self.claude_poll_issue != issue:  # log once, not on every refresh
                log.warning(
                    "Claude usage poll skipped: %s",
                    "access token expired (Claude Code renews it on its next use)"
                    if issue == "expired"
                    else "no Claude Code sign-in found",
                )
            self.claude_poll_issue = issue
            return False
        self._claude_poll_attempt_ts = now
        self._claude_poll_cred_mtime = cred_mtime
        headers = {
            "Authorization": f"Bearer {token}",
            "anthropic-beta": CLAUDE_USAGE_BETA,
            "Accept": "application/json",
            "User-Agent": "just-a-token-meter",
        }
        try:
            data = self._http_get(CLAUDE_USAGE_URL, headers, CLAUDE_POLL_TIMEOUT_SECS)
        except Exception as exc:  # noqa: BLE001 - network / HTTP errors (messages carry no token)
            self._claude_poll_backoff_until = now + CLAUDE_POLL_BACKOFF_SECS
            self.claude_poll_issue = "failed"
            log.warning("Claude usage poll failed: %s", getattr(exc, "code", None) or type(exc).__name__)
            return False
        parsed = parse_claude_usage_response(data, now)
        if not parsed:
            self._claude_poll_backoff_until = now + CLAUDE_POLL_BACKOFF_SECS
            self.claude_poll_issue = "failed"
            log.warning("Claude usage poll: unexpected response shape")
            return False
        self._live_cli_quotas["claude"] = parsed
        self._claude_poll_ok_ts = now
        self.claude_poll_issue = ""
        self._claude_poll_backoff_until = 0.0
        return True

    def poll_openai_usage(self, force: bool = False) -> bool:
        """Opt-in: fetches Codex 5h / weekly usage from the server when local readings are stale."""
        now = self._now()
        newest = max(self._codex_reading_ts, self._openai_poll_ok_ts)
        if not should_poll_usage(now, self._openai_poll_attempt_ts, newest, self._openai_poll_backoff_until, force=force):
            return False
        self._openai_poll_attempt_ts = now
        creds = read_codex_oauth_token(self.home, now)
        if creds is None:
            self._openai_poll_backoff_until = now + CLAUDE_POLL_BACKOFF_SECS
            log.info("OpenAI usage poll skipped: no valid Codex sign-in (run the Codex CLI to renew it)")
            return False
        token, account_id = creds
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "just-a-token-meter"}
        if account_id:
            headers["ChatGPT-Account-Id"] = account_id
        try:
            data = self._http_get(OPENAI_USAGE_URL, headers, CLAUDE_POLL_TIMEOUT_SECS)
        except Exception as exc:  # noqa: BLE001 - network / HTTP errors (messages carry no token)
            self._openai_poll_backoff_until = now + CLAUDE_POLL_BACKOFF_SECS
            log.warning("OpenAI usage poll failed: %s", getattr(exc, "code", None) or type(exc).__name__)
            return False
        parsed = parse_openai_usage_response(data, now)
        if not parsed:
            self._openai_poll_backoff_until = now + CLAUDE_POLL_BACKOFF_SECS
            log.warning("OpenAI usage poll: unexpected response shape")
            return False
        self._live_cli_quotas["codex"] = parsed
        self._openai_poll_ok_ts = now
        self._openai_poll_backoff_until = 0.0
        return True

    def clear_openai_usage_poll(self) -> None:
        """Drops the last polled reading (used when the poll is switched off)."""
        self._live_cli_quotas.pop("codex", None)
        self._openai_poll_ok_ts = 0.0

    def clear_claude_usage_poll(self) -> None:
        """Drops the last polled reading (used when the poll is switched off)."""
        self._live_cli_quotas.pop("claude", None)
        self._claude_poll_ok_ts = 0.0
        self.claude_poll_issue = ""

    def _apply_live_cache_overrides(
        self,
        summary: AgentSummary,
        now_ts: float,
        existing_5h_ts: float = 0.0,
        existing_7d_ts: float = 0.0,
        events: list[tuple[float, int]] | None = None,
        recurring_7d: bool = False,
        snap_hour: bool = False,
    ) -> None:
        """Applies the freshest live quota reading (opt-in CLI sync or local Orca cache).

        A reading only wins when it is newer than the reading the summary is already based on
        (`existing_*_ts`). Stale or already-reset readings are projected onto `now` from local
        token logs instead of being dropped or shown verbatim.
        """
        orca = self._read_orca_quota_cache().get(summary.agent, {})
        cli = self._live_cli_quotas.get(summary.agent, {})
        evs = events or []
        cap_5h, cap_7d = self._get_caps(summary.agent)

        for win in ("5h", "7d"):
            candidates = [src[win] for src in (orca, cli) if src.get(win)]
            if not candidates:
                continue
            rec_ts, used_pct, resets_at = max(candidates, key=lambda t: t[0])
            # Shared rule (Python & Rust): a live reading replaces the base reading only when newer.
            # existing_ts is 0 when the summary has no server-based value yet.
            existing_ts = existing_5h_ts if win == "5h" else existing_7d_ts
            if existing_ts > 0.0 and rec_ts <= existing_ts:
                continue
            win_secs = 5 * 3600 if win == "5h" else 7 * 86400
            cap = self._calibrated_cap(
                summary.agent,
                win,
                evs,
                win_secs,
                now_ts,
                rec_ts,
                used_pct,
                resets_at,
                cap_5h if win == "5h" else cap_7d,
            )
            proj = _project_quota_reading(
                evs,
                win_secs,
                now_ts,
                rec_ts,
                used_pct,
                resets_at,
                cap=cap,
                recurring=recurring_7d and win == "7d",
                snap_hour=snap_hour,
            )
            if proj is None:
                continue
            used, r_at, live, win_tok = proj
            if win == "5h":
                summary.limit_5h_pct = used
                summary.avail_5h_pct = max(0.0, 100.0 - used)
                summary.limit_5h_is_live = live
                summary.limit_5h_as_of = rec_ts
                summary.limit_5h_resets_at = r_at
                if evs:
                    summary.window_5h_tokens = win_tok
            else:
                summary.limit_7d_pct = used
                summary.avail_7d_pct = max(0.0, 100.0 - used)
                summary.limit_7d_is_live = live
                summary.limit_7d_as_of = rec_ts
                summary.limit_7d_resets_at = r_at
                if evs:
                    summary.window_7d_tokens = win_tok

    def _load_cap_store(self) -> dict[str, dict[str, float]]:
        if self.state_path is None:
            return {}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            caps = data.get("calibrated_caps") if isinstance(data, dict) else None
            out: dict[str, dict[str, float]] = {}
            if isinstance(caps, dict):
                for key, entry in caps.items():
                    if isinstance(entry, dict):
                        cap = float(entry.get("cap") or 0.0)
                        ts = float(entry.get("ts") or 0.0)
                        if cap > 0.0 and ts > 0.0:
                            out[str(key)] = {"cap": cap, "ts": ts}
            return out
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError) as exc:
            log.warning("could not read %s: %s", self.state_path, exc)
            return {}

    def _save_cap_store(self) -> None:
        if self.state_path is None:
            return
        try:
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            tmp.write_text(json.dumps({"calibrated_caps": self._cap_store}, indent=2), encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError as exc:
            log.warning("could not save %s: %s", self.state_path, exc)

    def _calibrated_cap(
        self,
        agent: str,
        win: str,
        events: list[tuple[float, int]],
        window_secs: int,
        now_ts: float,
        rec_ts: float,
        used_pct: float | None,
        resets_at: float | None,
        default_cap: float,
    ) -> float:
        """Capacity for one window, reusing and updating the stored last good calibration."""
        key = f"{agent}:{win}"
        entry = self._cap_store.get(key)
        prev_cap = 0.0
        if entry and now_ts - entry["ts"] < CALIB_MAX_AGE_SECS:
            prev_cap = entry["cap"]
        cap, measured = _calibrate_cap(
            events, window_secs, rec_ts, used_pct, resets_at, default_cap=default_cap, prev_cap=prev_cap
        )
        # Store a reliable measurement only when it is the new best (largest) lower bound, so an
        # older larger value keeps winning until it ages out after CALIB_MAX_AGE_SECS.
        if measured > 0.0 and measured >= prev_cap:
            new_entry = {"cap": measured, "ts": rec_ts}
            if entry != new_entry:
                self._cap_store[key] = new_entry
                self._save_cap_store()
        return cap

    def _get_caps(self, agent: str) -> tuple[int, int]:
        cfg = self.custom_limits.get(agent)
        if not isinstance(cfg, dict):
            cfg = DEFAULT_CUSTOM_LIMITS.get(agent, {})
        return int(cfg.get("5h_tokens") or 0), int(cfg.get("7d_tokens") or 0)

    def _read_claude_cached_utilization(self) -> dict[str, Any] | None:
        """Safely reads only non-secret quota utilization & reset times from ~/.claude.json."""
        path = self.home / ".claude.json"
        if not path.exists():
            return None
        hit, cached = self._claude_meta_cache.get(path)
        if hit:
            return cached
        result: dict[str, Any] | None = None
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
            cuu = data.get("cachedUsageUtilization") if isinstance(data, dict) else None
            util = cuu.get("utilization") if isinstance(cuu, dict) else None
            if isinstance(util, dict):
                fetched_ts = _parse_iso_timestamp(cuu.get("fetchedAtMs")) or 0.0
                fetched_exact = fetched_ts > 0.0
                if not fetched_exact:
                    # No fetch time: use the file's modified time, an upper bound of the fetch time.
                    # The reading is then never shown as live (see collect_claude).
                    fetched_ts = path.stat().st_mtime
                out: dict[str, Any] = {"fetched_ts": fetched_ts, "fetched_exact": fetched_exact}
                for key in ("five_hour", "seven_day"):
                    w = util.get(key)
                    if isinstance(w, dict):
                        pct = w.get("utilization_precise")
                        if pct is None:
                            pct = w.get("utilization")
                        out[key] = {
                            "pct": float(pct) if pct is not None else None,
                            "resets_at": _parse_iso_timestamp(w.get("resets_at")),
                        }
                result = out
        except Exception as exc:  # noqa: BLE001 - file may be mid-write by Claude Code
            log.warning("could not read ~/.claude.json usage cache: %s", exc)
            result = None
        self._claude_meta_cache.put(path, result)
        return result

    def _apply_custom_limits(self, summary: AgentSummary) -> None:
        cfg = self.custom_limits.get(summary.agent)
        if not isinstance(cfg, dict):
            cfg = DEFAULT_CUSTOM_LIMITS.get(summary.agent, {})
        cap_5h = int(cfg.get("5h_tokens") or 0)
        cap_7d = int(cfg.get("7d_tokens") or 0)
        if summary.limit_5h_pct is None and cap_5h > 0:
            used = min(100.0, (summary.window_5h_tokens / cap_5h) * 100.0)
            summary.limit_5h_pct = used
            summary.avail_5h_pct = max(0.0, 100.0 - used)
            summary.limit_5h_is_live = False
        if summary.limit_7d_pct is None and cap_7d > 0:
            used = min(100.0, (summary.window_7d_tokens / cap_7d) * 100.0)
            summary.limit_7d_pct = used
            summary.avail_7d_pct = max(0.0, 100.0 - used)
            summary.limit_7d_is_live = False

    def _add_model_tokens(self, usage_map: dict[str, int], agent: str, raw_model: str, tokens: int) -> None:
        if tokens <= 0:
            return
        fam = normalize_model_family(agent, raw_model)
        if fam in usage_map:
            usage_map[fam] += tokens
        else:
            usage_map[fam] = usage_map.get(fam, 0) + tokens

    # ------------------------------------------------------------------
    # Claude Code (~/.claude/projects/**/*.jsonl)
    # ------------------------------------------------------------------
    def _parse_claude_file(self, path: pathlib.Path) -> dict[str, TokenEvent]:
        """Parses one Claude Code session log into {dedup_key: event} (largest usage per message)."""
        hit, cached = self._claude_cache.get(path)
        if hit:
            return cached

        by_msg: dict[str, TokenEvent] = {}
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for idx, line in enumerate(f):
                    if '"usage"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    usage = msg.get("usage")
                    if not isinstance(usage, dict):
                        continue

                    ts = _parse_iso_timestamp(obj.get("timestamp"))
                    if ts is None:
                        ts = path.stat().st_mtime

                    inp = _to_int(usage.get("input_tokens"))
                    cache_create = _to_int(usage.get("cache_creation_input_tokens"))
                    cache_read = _to_int(usage.get("cache_read_input_tokens"))
                    out = _to_int(usage.get("output_tokens"))
                    cache_total = cache_create + cache_read
                    total = inp + cache_total + out
                    if total <= 0:
                        continue

                    model = str(msg.get("model") or "")
                    # Message id (+ request id) is global: resumed / forked sessions copy earlier
                    # messages into new files, so collect_claude dedups across files with it.
                    msg_id = str(msg.get("id") or "")
                    req_id = str(obj.get("requestId") or "")
                    if msg_id or req_id:
                        dedup_key = f"{msg_id}:{req_id}"
                    else:
                        dedup_key = f"{path}:{idx}"

                    prev = by_msg.get(dedup_key)
                    if prev is None or total >= prev.total_tokens:
                        by_msg[dedup_key] = TokenEvent(
                            timestamp=ts,
                            input_tokens=inp,
                            output_tokens=out,
                            cache_tokens=cache_total,
                            total_tokens=total,
                            model=model,
                        )
        except OSError:
            pass

        self._claude_cache.put(path, by_msg)
        return by_msg

    def collect_claude(
        self, cutoff: float | None, cutoff_5h: float, cutoff_7d: float, cutoff_hist: float
    ) -> AgentSummary:
        summary = AgentSummary(
            agent="claude",
            display_name="Claude",
            accent_color="#E07A5F",
            tier=detect_claude_tier(self.home),
            logo_kind="claude",
            model_usage=_init_model_usage("claude"),
            source_note="~/.claude/projects",
        )
        root = self.home / ".claude" / "projects"
        if not root.exists():
            return summary

        valid_keys: set[str] = set()
        raw_model_totals: dict[str, int] = {}
        active_sessions = 0
        now_ts = self._now()
        cached_util = self._read_claude_cached_utilization()
        fetched_ts = float(cached_util.get("fetched_ts") or 0.0) if cached_util else 0.0
        fetched_exact = bool(cached_util.get("fetched_exact", True)) if cached_util else False
        # Dedup across files: keep the largest usage per message key, remember its file.
        merged: dict[str, tuple[TokenEvent, str]] = {}
        for path in root.rglob("*.jsonl"):
            valid_keys.add(str(path))
            for key, ev in self._parse_claude_file(path).items():
                prev = merged.get(key)
                if prev is None or ev.total_tokens > prev[0].total_tokens:
                    merged[key] = (ev, str(path))
        all_events: list[TokenEvent] = [ev for ev, _ in merged.values()]
        by_file: dict[str, list[TokenEvent]] = {}
        for ev, fpath in merged.values():
            by_file.setdefault(fpath, []).append(ev)

        for events in by_file.values():
            file_matched = False
            for ev in events:
                if ev.timestamp >= cutoff_hist:
                    dk = _day_key(ev.timestamp)
                    summary.daily_tokens[dk] = summary.daily_tokens.get(dk, 0) + ev.total_tokens
                if summary.last_activity is None or ev.timestamp > summary.last_activity:
                    summary.last_activity = ev.timestamp

                if cutoff is not None and ev.timestamp < cutoff:
                    continue
                file_matched = True
                summary.input_tokens += ev.input_tokens
                summary.output_tokens += ev.output_tokens
                summary.cache_tokens += ev.cache_tokens
                summary.total_tokens += ev.total_tokens
                self._add_model_tokens(summary.model_usage, "claude", ev.model, ev.total_tokens)
                if ev.model:
                    raw_model_totals[ev.model] = raw_model_totals.get(ev.model, 0) + ev.total_tokens
            if file_matched:
                active_sessions += 1

        self._claude_cache.prune(valid_keys)
        summary.sessions_count = active_sessions

        # Fixed-anchor 5h (hour-snapped) and 7d quota blocks
        # If local Orca cache recorded a recent 5h reset boundary that just passed, anchor after it
        orca_c5 = self._read_orca_quota_cache().get("claude", {}).get("5h")
        events_for_5h = all_events
        if orca_c5 and orca_c5[2] is not None and (now_ts - 5 * 3600) < orca_c5[2] <= now_ts:
            events_for_5h = [e for e in all_events if e.timestamp >= orca_c5[2]]
        w5_tok, b5_start, b5_end = _compute_fixed_window(events_for_5h, 5 * 3600, now_ts, snap_hour=True)
        w7_tok, b7_start, b7_end = _compute_fixed_window(all_events, 7 * 86400, now_ts, snap_hour=True)
        summary.window_5h_tokens = w5_tok
        summary.window_7d_tokens = w7_tok
        summary.limit_5h_resets_at = b5_end
        summary.limit_7d_resets_at = b7_end

        # Merge cached server utilization & exact reset timestamps from ~/.claude.json.
        # Claude Code only refreshes this cache when it runs, so the reading is projected onto
        # `now`: still-current windows get a calibrated delta, already-reset windows roll forward.
        cap_5h, cap_7d = self._get_caps("claude")
        evs = [(e.timestamp, e.total_tokens) for e in all_events]
        base_5h_ts = 0.0
        base_7d_ts = 0.0
        if cached_util:
            for key, win, win_secs, default_cap, recurring in (
                ("five_hour", "5h", 5 * 3600, cap_5h, False),
                ("seven_day", "7d", 7 * 86400, cap_7d, True),
            ):
                w = cached_util.get(key)
                if not isinstance(w, dict) or not w.get("resets_at"):
                    continue
                cap = self._calibrated_cap(
                    "claude", win, evs, win_secs, now_ts, fetched_ts, w.get("pct"), w.get("resets_at"), default_cap
                )
                proj = _project_quota_reading(
                    evs,
                    win_secs,
                    now_ts,
                    fetched_ts,
                    w.get("pct"),
                    w.get("resets_at"),
                    cap=cap,
                    recurring=recurring,
                    snap_hour=True,
                )
                if proj is None:
                    continue
                used, r_at, live, win_tok = proj
                live = live and fetched_exact
                if key == "five_hour":
                    summary.limit_5h_pct = used
                    summary.avail_5h_pct = max(0.0, 100.0 - used)
                    summary.limit_5h_is_live = live
                    summary.limit_5h_as_of = fetched_ts if fetched_exact else 0.0
                    summary.limit_5h_resets_at = r_at
                    summary.window_5h_tokens = win_tok
                    base_5h_ts = fetched_ts
                else:
                    summary.limit_7d_pct = used
                    summary.avail_7d_pct = max(0.0, 100.0 - used)
                    summary.limit_7d_is_live = live
                    summary.limit_7d_as_of = fetched_ts if fetched_exact else 0.0
                    summary.limit_7d_resets_at = r_at
                    summary.window_7d_tokens = win_tok
                    base_7d_ts = fetched_ts

        if raw_model_totals:
            summary.top_model = max(raw_model_totals.items(), key=lambda kv: kv[1])[0]
        self._apply_live_cache_overrides(
            summary,
            now_ts,
            existing_5h_ts=base_5h_ts,
            existing_7d_ts=base_7d_ts,
            events=evs,
            recurring_7d=True,
            snap_hour=True,
        )
        self._apply_custom_limits(summary)
        return summary

    # ------------------------------------------------------------------
    # Codex CLI (~/.codex/sessions/**/*.jsonl + ~/.codex/state_5.sqlite)
    # ------------------------------------------------------------------
    _UUID_RE = re.compile(
        r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    )

    def _extract_thread_id(self, path: pathlib.Path) -> str | None:
        m = self._UUID_RE.findall(path.name)
        return m[-1].lower() if m else None

    def _parse_codex_rollout(
        self, path: pathlib.Path
    ) -> tuple[list[TokenEvent], dict[str, Any] | None]:
        hit, cached = self._codex_cache.get(path)
        if hit:
            return cached

        events: list[TokenEvent] = []
        latest_rate_limits: dict[str, Any] | None = None
        prev_totals: tuple[int, int, int, int] = (0, 0, 0, 0)
        current_model = ""

        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if (
                        '"token_count"' not in line
                        and '"turn_context"' not in line
                        and '"token_usage_record"' not in line
                    ):
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    top_type = obj.get("type")
                    payload = obj.get("payload")
                    if not isinstance(payload, dict):
                        continue

                    if top_type in ("turn_context", "token_usage_record") and payload.get("model"):
                        current_model = str(payload.get("model"))
                        if top_type == "turn_context":
                            continue

                    ptype = payload.get("type")
                    if ptype == "turn_context" and payload.get("model"):
                        current_model = str(payload.get("model"))
                        continue

                    if ptype != "token_count":
                        continue

                    rl = payload.get("rate_limits")
                    if isinstance(rl, dict) and (rl.get("primary") or rl.get("secondary")):
                        # Remember when this reading was taken (needed for resets_in_seconds
                        # and for projecting the reading onto `now`).
                        rl_ts = _parse_iso_timestamp(obj.get("timestamp"))
                        latest_rate_limits = dict(rl)
                        latest_rate_limits["_ts"] = rl_ts if rl_ts is not None else 0.0

                    info = payload.get("info")
                    if not isinstance(info, dict):
                        continue
                    tot = info.get("total_token_usage")
                    if not isinstance(tot, dict):
                        continue

                    cur_in = _to_int(tot.get("input_tokens"))
                    cur_cache = _to_int(tot.get("cached_input_tokens"))
                    cur_out = _to_int(tot.get("output_tokens"))
                    cur_total = _to_int(tot.get("total_tokens")) or (cur_in + cur_out)

                    cur_tuple = (cur_in, cur_cache, cur_out, cur_total)
                    if cur_tuple == prev_totals:
                        continue

                    d_in = max(0, cur_in - prev_totals[0])
                    d_cache = max(0, cur_cache - prev_totals[1])
                    d_out = max(0, cur_out - prev_totals[2])
                    d_total = max(0, cur_total - prev_totals[3])
                    prev_totals = cur_tuple

                    if d_total <= 0:
                        continue

                    ts = _parse_iso_timestamp(obj.get("timestamp"))
                    if ts is None:
                        ts = path.stat().st_mtime

                    non_cached_in = max(0, d_in - d_cache)
                    events.append(
                        TokenEvent(
                            timestamp=ts,
                            input_tokens=non_cached_in,
                            output_tokens=d_out,
                            cache_tokens=d_cache,
                            total_tokens=d_total,
                            model=current_model,
                        )
                    )
        except OSError:
            pass

        result = (events, latest_rate_limits)
        self._codex_cache.put(path, result)
        return result

    def collect_codex(
        self, cutoff: float | None, cutoff_5h: float, cutoff_7d: float, cutoff_hist: float
    ) -> AgentSummary:
        summary = AgentSummary(
            agent="codex",
            display_name="OpenAI",
            accent_color="#10A37F",
            tier=detect_openai_tier(self.home),
            logo_kind="openai",
            model_usage=_init_model_usage("codex"),
            source_note="~/.codex",
        )
        codex_dir = self.home / ".codex"
        if not codex_dir.exists():
            return summary

        rollout_files: list[pathlib.Path] = []
        for sub in ("sessions", "archived_sessions"):
            d = codex_dir / sub
            if d.exists():
                rollout_files.extend(d.rglob("*.jsonl"))

        seen_thread_ids: set[str] = set()
        valid_keys: set[str] = set()
        raw_model_totals: dict[str, int] = {}
        active_sessions = 0
        latest_rl: tuple[float, dict[str, Any]] | None = None
        rl_exact = False  # False when the reading time fell back to the file's modified time
        all_events: list[tuple[float, int]] = []

        for path in rollout_files:
            valid_keys.add(str(path))
            tid = self._extract_thread_id(path)
            if tid:
                seen_thread_ids.add(tid)
            events, rl = self._parse_codex_rollout(path)
            if rl is not None:
                rl_read_ts = float(rl.get("_ts") or 0.0)
                if rl_read_ts <= 0.0:
                    try:
                        rl_read_ts = path.stat().st_mtime
                    except OSError:
                        rl_read_ts = 0.0
                if latest_rl is None or rl_read_ts > latest_rl[0]:
                    latest_rl = (rl_read_ts, rl)
                    rl_exact = float(rl.get("_ts") or 0.0) > 0.0

            file_matched = False
            for ev in events:
                all_events.append((ev.timestamp, ev.total_tokens))
                if ev.timestamp >= cutoff_5h:
                    summary.window_5h_tokens += ev.total_tokens
                if ev.timestamp >= cutoff_7d:
                    summary.window_7d_tokens += ev.total_tokens
                if ev.timestamp >= cutoff_hist:
                    dk = _day_key(ev.timestamp)
                    summary.daily_tokens[dk] = summary.daily_tokens.get(dk, 0) + ev.total_tokens
                if summary.last_activity is None or ev.timestamp > summary.last_activity:
                    summary.last_activity = ev.timestamp

                if cutoff is not None and ev.timestamp < cutoff:
                    continue
                file_matched = True
                summary.input_tokens += ev.input_tokens
                summary.output_tokens += ev.output_tokens
                summary.cache_tokens += ev.cache_tokens
                summary.total_tokens += ev.total_tokens
                self._add_model_tokens(summary.model_usage, "codex", ev.model, ev.total_tokens)
                if ev.model:
                    raw_model_totals[ev.model] = raw_model_totals.get(ev.model, 0) + ev.total_tokens
            if file_matched:
                active_sessions += 1

        self._codex_cache.prune(valid_keys)

        # Merge historical threads from state_*.sqlite whose rollout JSONL is not on disk
        sqlite_files = sorted(codex_dir.glob("state_*.sqlite"), reverse=True)
        if sqlite_files:
            db_path = sqlite_files[0]
            try:
                con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
                try:
                    rows = con.execute(
                        "SELECT id, updated_at, tokens_used, model FROM threads WHERE tokens_used > 0"
                    ).fetchall()
                finally:
                    con.close()
                for tid, updated_at, tokens_used, model in rows:
                    if tid and str(tid).lower() in seen_thread_ids:
                        continue
                    ts = _parse_iso_timestamp(updated_at) or 0.0
                    tok = _to_int(tokens_used)
                    if tok <= 0:
                        continue
                    # Part of the projection too (its whole total is dated at its last update).
                    all_events.append((ts, tok))
                    if ts >= cutoff_5h:
                        summary.window_5h_tokens += tok
                    if ts >= cutoff_7d:
                        summary.window_7d_tokens += tok
                    if ts >= cutoff_hist:
                        dk = _day_key(ts)
                        summary.daily_tokens[dk] = summary.daily_tokens.get(dk, 0) + tok
                    if summary.last_activity is None or ts > summary.last_activity:
                        summary.last_activity = ts

                    if cutoff is not None and ts < cutoff:
                        continue
                    summary.total_tokens += tok
                    # Split unknown for SQLite-only threads: counted as input so the parts add up.
                    summary.input_tokens += tok
                    active_sessions += 1
                    m_str = str(model or "")
                    self._add_model_tokens(summary.model_usage, "codex", m_str, tok)
                    if m_str:
                        raw_model_totals[m_str] = raw_model_totals.get(m_str, 0) + tok
            except (sqlite3.Error, OSError) as exc:
                log.warning("could not read Codex state database %s: %s", db_path.name, exc)

        summary.sessions_count = active_sessions
        if raw_model_totals:
            summary.top_model = max(raw_model_totals.items(), key=lambda kv: kv[1])[0]

        now_ts = self._now()
        rl_ts = latest_rl[0] if latest_rl is not None else 0.0
        self._codex_reading_ts = rl_ts if rl_exact else 0.0  # gate for the opt-in OpenAI poll
        base_5h_ts = 0.0
        base_7d_ts = 0.0

        def _rl_reset(win: dict[str, Any]) -> float | None:
            r_at = _parse_iso_timestamp(win.get("resets_at"))
            if r_at is None and win.get("resets_in_seconds") is not None and rl_ts > 0.0:
                try:
                    r_at = rl_ts + float(win["resets_in_seconds"])
                except (TypeError, ValueError):
                    r_at = None
            return r_at

        if latest_rl is not None:
            rl_data = latest_rl[1]
            summary.tier = detect_openai_tier(self.home, rl_data)
            for key, default_secs in (("primary", 5 * 3600), ("secondary", 7 * 86400)):
                win = rl_data.get(key)
                if not isinstance(win, dict) or win.get("used_percent") is None:
                    continue
                try:
                    used_raw = float(win["used_percent"])
                    win_secs = int(float(win.get("window_minutes") or 0) * 60) or default_secs
                except (TypeError, ValueError):
                    continue
                # Map by window length, not key name: some plans report the weekly window as
                # "primary" (window_minutes = 10080), which must not land in the 5h bar.
                is_5h = win_secs < 86400
                tag = "5h" if is_5h else "7d"
                r_at = _rl_reset(win)
                cap = self._calibrated_cap(
                    "codex", tag, all_events, win_secs, now_ts, rl_ts, used_raw, r_at, 0.0
                )
                proj = _project_quota_reading(all_events, win_secs, now_ts, rl_ts, used_raw, r_at, cap=cap)
                if proj is None:
                    continue
                used, r_at, live, win_tok = proj
                live = live and rl_exact
                if is_5h:
                    summary.limit_5h_pct = used
                    summary.avail_5h_pct = max(0.0, 100.0 - used)
                    summary.limit_5h_is_live = live
                    summary.limit_5h_as_of = rl_ts if rl_exact else 0.0
                    summary.limit_5h_resets_at = r_at
                    summary.window_5h_tokens = win_tok
                    base_5h_ts = rl_ts
                else:
                    summary.limit_7d_pct = used
                    summary.avail_7d_pct = max(0.0, 100.0 - used)
                    summary.limit_7d_is_live = live
                    summary.limit_7d_as_of = rl_ts if rl_exact else 0.0
                    summary.limit_7d_resets_at = r_at
                    summary.window_7d_tokens = win_tok
                    base_7d_ts = rl_ts

        self._apply_live_cache_overrides(
            summary,
            now_ts,
            existing_5h_ts=base_5h_ts,
            existing_7d_ts=base_7d_ts,
            events=all_events,
        )
        # If 5h/7d window already reset and no tokens were used since, show 100% left cleanly
        if summary.avail_5h_pct is None and summary.window_5h_tokens == 0:
            summary.limit_5h_pct = 0.0
            summary.avail_5h_pct = 100.0
            summary.limit_5h_is_live = False  # no server reading: an inference, not live
            summary.limit_5h_resets_at = None
        if summary.avail_7d_pct is None and summary.window_7d_tokens == 0:
            summary.limit_7d_pct = 0.0
            summary.avail_7d_pct = 100.0
            summary.limit_7d_is_live = False
            summary.limit_7d_resets_at = None

        self._apply_custom_limits(summary)
        return summary

    # ------------------------------------------------------------------
    # Gemini CLI (~/.gemini/tmp/*/chats/session-*.{json,jsonl})
    # + Antigravity / agy (~/.gemini/antigravity*/brain/*/transcript.jsonl)
    # ------------------------------------------------------------------
    def _parse_gemini_chat_file(self, path: pathlib.Path) -> list[TokenEvent]:
        hit, cached = self._gemini_cache.get(path)
        if hit:
            return cached

        by_msg: dict[str, TokenEvent] = {}

        def _ingest_message(m: dict[str, Any], fallback_key: str) -> None:
            tokens = m.get("tokens")
            if not isinstance(tokens, dict):
                return
            inp = _to_int(tokens.get("input"))
            out = _to_int(tokens.get("output"))
            cached_tok = _to_int(tokens.get("cached"))
            thoughts = _to_int(tokens.get("thoughts"))
            tool_tok = _to_int(tokens.get("tool"))
            # Gemini's cached tokens are a subset of input, so they are not added again.
            total = _to_int(tokens.get("total")) or (inp + out + thoughts + tool_tok)
            if total <= 0:
                return
            ts = _parse_iso_timestamp(m.get("timestamp")) or path.stat().st_mtime
            key = str(m.get("id") or fallback_key)
            prev = by_msg.get(key)
            if prev is None or total >= prev.total_tokens:
                by_msg[key] = TokenEvent(
                    timestamp=ts,
                    input_tokens=inp,
                    output_tokens=out + thoughts + tool_tok,
                    cache_tokens=cached_tok,
                    total_tokens=total,
                    model=str(m.get("model") or ""),
                )

        try:
            if path.suffix == ".json":
                data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(data, dict) and isinstance(data.get("messages"), list):
                    for idx, m in enumerate(data["messages"]):
                        if isinstance(m, dict):
                            _ingest_message(m, f"{path.name}:{idx}")
            else:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    for idx, line in enumerate(f):
                        if '"tokens"' not in line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(obj, dict):
                            if "tokens" in obj:
                                _ingest_message(obj, f"{path.name}:{idx}")
                            elif isinstance(obj.get("$set"), dict) and isinstance(
                                obj["$set"].get("messages"), list
                            ):
                                for j, m in enumerate(obj["$set"]["messages"]):
                                    if isinstance(m, dict):
                                        _ingest_message(m, f"{path.name}:{idx}:{j}")
        except (OSError, json.JSONDecodeError):
            pass

        events = list(by_msg.values())
        self._gemini_cache.put(path, events)
        return events

    def _parse_antigravity_transcript(self, path: pathlib.Path) -> list[TokenEvent]:
        hit, cached = self._gemini_cache.get(path)
        if hit:
            return cached

        by_step: dict[str, TokenEvent] = {}
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for idx, line in enumerate(f):
                    if '"input_tokens"' not in line and '"output_tokens"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if "input_tokens" not in obj and "output_tokens" not in obj:
                        continue
                    inp = _to_int(obj.get("input_tokens"))
                    cache_read = _to_int(obj.get("cache_read_tokens"))
                    out = _to_int(obj.get("output_tokens"))
                    total = inp + cache_read + out
                    if total <= 0:
                        continue
                    ts = _parse_iso_timestamp(obj.get("created_at")) or path.stat().st_mtime
                    step_key = str(obj.get("step_index") if obj.get("step_index") is not None else idx)
                    prev = by_step.get(step_key)
                    if prev is None or total >= prev.total_tokens:
                        by_step[step_key] = TokenEvent(
                            timestamp=ts,
                            input_tokens=inp,
                            output_tokens=out,
                            cache_tokens=cache_read,
                            total_tokens=total,
                            model=str(obj.get("model") or ""),
                        )
        except OSError:
            pass

        events = list(by_step.values())
        self._gemini_cache.put(path, events)
        return events

    def collect_gemini(
        self, cutoff: float | None, cutoff_5h: float, cutoff_7d: float, cutoff_hist: float
    ) -> AgentSummary:
        summary = AgentSummary(
            agent="gemini",
            display_name="Google AI",
            accent_color="#4C8BF5",
            tier=detect_google_tier(self.home),
            logo_kind="google",
            model_usage=_init_model_usage("gemini"),
            source_note="~/.gemini",
        )
        gemini_root = self.home / ".gemini"
        if not gemini_root.exists():
            return summary

        valid_keys: set[str] = set()
        raw_model_totals: dict[str, int] = {}
        active_sessions = 0
        now_ts = self._now()
        all_events: list[TokenEvent] = []

        def _ingest_events(events: list[TokenEvent]) -> bool:
            all_events.extend(events)
            matched = False
            for ev in events:
                if ev.timestamp >= cutoff_hist:
                    dk = _day_key(ev.timestamp)
                    summary.daily_tokens[dk] = summary.daily_tokens.get(dk, 0) + ev.total_tokens
                if summary.last_activity is None or ev.timestamp > summary.last_activity:
                    summary.last_activity = ev.timestamp

                if cutoff is not None and ev.timestamp < cutoff:
                    continue
                matched = True
                summary.input_tokens += ev.input_tokens
                summary.output_tokens += ev.output_tokens
                summary.cache_tokens += ev.cache_tokens
                summary.total_tokens += ev.total_tokens
                self._add_model_tokens(summary.model_usage, "gemini", ev.model, ev.total_tokens)
                if ev.model:
                    raw_model_totals[ev.model] = raw_model_totals.get(ev.model, 0) + ev.total_tokens
            return matched

        # 1) Gemini CLI chat sessions (~/.gemini/tmp/*/chats/session-*.{json,jsonl})
        tmp_dir = gemini_root / "tmp"
        if tmp_dir.exists():
            for path in tmp_dir.rglob("session-*"):
                if path.suffix not in (".json", ".jsonl") or not path.is_file():
                    continue
                valid_keys.add(str(path))
                if _ingest_events(self._parse_gemini_chat_file(path)):
                    active_sessions += 1

        # 2) Antigravity / agy CLI transcripts (~/.gemini/antigravity*/brain/*/transcript.jsonl)
        for sub in ("antigravity-cli", "antigravity"):
            brain_dir = gemini_root / sub / "brain"
            if not brain_dir.exists():
                continue
            for path in brain_dir.rglob("transcript.jsonl"):
                if not path.is_file():
                    continue
                valid_keys.add(str(path))
                if _ingest_events(self._parse_antigravity_transcript(path)):
                    active_sessions += 1

        self._gemini_cache.prune(valid_keys)
        summary.sessions_count = active_sessions
        w5_tok, _b5_start, b5_end = _compute_fixed_window(all_events, 5 * 3600, now_ts, snap_hour=False)
        w7_tok, _b7_start, b7_end = _compute_fixed_window(all_events, 7 * 86400, now_ts, snap_hour=False)
        summary.window_5h_tokens = w5_tok
        summary.window_7d_tokens = w7_tok
        summary.limit_5h_resets_at = b5_end
        summary.limit_7d_resets_at = b7_end
        if raw_model_totals:
            summary.top_model = max(raw_model_totals.items(), key=lambda kv: kv[1])[0]
        self._apply_live_cache_overrides(
            summary, now_ts, events=[(e.timestamp, e.total_tokens) for e in all_events]
        )
        self._apply_custom_limits(summary)
        return summary

    _AIDER_SESSION_RE = re.compile(r"^#\s*aider chat started at\s+(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})")
    _AIDER_TOKENS_RE = re.compile(r"Tokens:\s*(.+?)\.\s*(?:Cost:|$)", re.IGNORECASE)
    _AIDER_PART_RE = re.compile(r"([\d.]+)\s*([kKmM]?)\s+(sent|received|cache write|cache hit)", re.IGNORECASE)

    @staticmethod
    def _aider_number(num: str, suffix: str) -> int:
        try:
            val = float(num)
        except ValueError:
            return 0
        scale = {"k": 1_000, "m": 1_000_000}.get(suffix.lower(), 1)
        return int(round(val * scale))

    def _parse_aider_history(self, path: pathlib.Path) -> list[TokenEvent]:
        """Parses Aider's `.aider.chat.history.md`.

        Aider logs a usage line after each reply, e.g.
        `> Tokens: 4.4k sent, 2.1k cache write, 3.3k cache hit, 154 received. Cost: ...`.
        Lines carry no time, so each event is dated at its `# aider chat started at` header
        (local time), or at the file's modified time before the first header.
        """
        events: list[TokenEvent] = []
        try:
            mtime = path.stat().st_mtime
            session_ts = mtime
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    m = self._AIDER_SESSION_RE.match(line.strip())
                    if m:
                        try:
                            dt = datetime.fromisoformat(m.group(1).replace(" ", "T")).astimezone()
                            session_ts = dt.timestamp()
                        except ValueError:
                            session_ts = mtime
                        continue
                    if "Tokens:" not in line:
                        continue
                    tm = self._AIDER_TOKENS_RE.search(line)
                    if not tm:
                        continue
                    sent = received = cache_tok = 0
                    for num, suffix, kind in self._AIDER_PART_RE.findall(tm.group(1)):
                        n = self._aider_number(num, suffix)
                        kind = kind.lower()
                        if kind == "sent":
                            sent += n
                        elif kind == "received":
                            received += n
                        else:
                            cache_tok += n
                    total = sent + received
                    if total <= 0:
                        continue
                    events.append(
                        TokenEvent(
                            timestamp=session_ts,
                            input_tokens=sent,
                            output_tokens=received,
                            cache_tokens=cache_tok,
                            total_tokens=total,
                        )
                    )
        except OSError:
            return []
        return events

    def _parse_generic_file(self, path: pathlib.Path) -> list[TokenEvent]:
        """Best-effort JSON / JSONL usage records, or Aider markdown history. Cached by mtime + size."""
        hit, cached = self._generic_cache.get(path)
        if hit:
            return cached
        if path.suffix == ".md":
            events = self._parse_aider_history(path)
            self._generic_cache.put(path, events)
            return events
        events = []
        try:
            mtime = path.stat().st_mtime
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return []
        lower = text.lower()
        if "token" in lower or "usage" in lower:
            for line in text.splitlines():
                if "token" not in line.lower():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else obj
                inp = _to_int(usage.get("input_tokens")) or _to_int(usage.get("prompt_tokens"))
                out = _to_int(usage.get("output_tokens")) or _to_int(usage.get("completion_tokens"))
                tot = _to_int(usage.get("total_tokens")) or (inp + out)
                if tot <= 0:
                    continue
                ts = _parse_iso_timestamp(obj.get("timestamp") or obj.get("created_at")) or mtime
                events.append(
                    TokenEvent(
                        timestamp=ts,
                        input_tokens=inp,
                        output_tokens=out,
                        total_tokens=tot,
                        model=str(obj.get("model") or "Default"),
                    )
                )
        self._generic_cache.put(path, events)
        return events

    def _collect_generic_json_provider(
        self,
        agent: str,
        display_name: str,
        accent_color: str,
        roots: list[pathlib.Path],
        cutoff: float | None,
        cutoff_5h: float,
        cutoff_7d: float,
        cutoff_hist: float | None = None,
    ) -> AgentSummary:
        """Generic best-effort collector for additional CLI providers (OpenCode, Copilot, Cursor, Aider)."""
        summary = AgentSummary(
            agent=agent,
            display_name=display_name,
            accent_color=accent_color,
            tier="CLI",
            logo_kind=agent,
            model_usage={},
            source_note=str(roots[0]) if roots else "",
        )
        files: list[pathlib.Path] = []
        for root in roots:
            if not root.exists():
                continue
            if root.is_file():
                files.append(root)
            else:
                files.extend(p for p in root.rglob("*.json*") if p.suffix in (".json", ".jsonl"))

        def _mtime(p: pathlib.Path) -> float:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0

        # Newest 200 files (previously the first 200 in directory order, which could skip recent ones).
        files.sort(key=_mtime, reverse=True)
        oldest_5h: float | None = None
        oldest_7d: float | None = None
        for path in files[:200]:
            if not path.is_file():
                continue
            for ev in self._parse_generic_file(path):
                ts, tot = ev.timestamp, ev.total_tokens
                if ts >= cutoff_5h:
                    summary.window_5h_tokens += tot
                    if oldest_5h is None or ts < oldest_5h:
                        oldest_5h = ts
                if ts >= cutoff_7d:
                    summary.window_7d_tokens += tot
                    if oldest_7d is None or ts < oldest_7d:
                        oldest_7d = ts
                if cutoff_hist is not None and ts >= cutoff_hist:
                    dk = _day_key(ts)
                    summary.daily_tokens[dk] = summary.daily_tokens.get(dk, 0) + tot
                if summary.last_activity is None or ts > summary.last_activity:
                    summary.last_activity = ts
                if cutoff is not None and ts < cutoff:
                    continue
                summary.input_tokens += ev.input_tokens
                summary.output_tokens += ev.output_tokens
                summary.cache_tokens += ev.cache_tokens
                summary.total_tokens += tot
                model_name = ev.model or "Default"
                summary.model_usage[model_name] = summary.model_usage.get(model_name, 0) + tot
        if oldest_5h is not None:
            summary.limit_5h_resets_at = oldest_5h + 5 * 3600
        if oldest_7d is not None:
            summary.limit_7d_resets_at = oldest_7d + 7 * 86400
        self._apply_custom_limits(summary)
        return summary

    # Additional best-effort providers: agent -> (display name, accent, roots relative to home)
    _GENERIC_PROVIDERS: dict[str, tuple[str, str, tuple[tuple[str, ...], ...]]] = {
        "opencode": ("OpenCode", "#8B5CF6", ((".local", "share", "opencode"), (".opencode",))),
        "copilot": ("GitHub Copilot", "#6E40C9", ((".copilot",), (".config", "github-copilot"))),
        "cursor": ("Cursor", "#06B6D4", ((".cursor", "chats"), (".cursor", "projects"))),
        "aider": ("Aider", "#22C55E", ((".aider.chat.history.md",), (".aider",))),
    }

    def collect_all(self, timeframe: str = "5h") -> list[AgentSummary]:
        now_local = datetime.fromtimestamp(self._now()).astimezone()
        cutoff = _timeframe_cutoff(timeframe, now_local)
        cutoff_5h = (now_local - timedelta(hours=5)).timestamp()
        cutoff_7d = (now_local - timedelta(days=7)).timestamp()
        cutoff_hist = (now_local - timedelta(days=375)).timestamp()

        detected = detect_installed_providers(self.home)
        results: list[AgentSummary] = []
        for provider in detected:
            # Each provider is isolated: one unreadable or malformed source must not hide the others.
            try:
                if provider == "claude":
                    results.append(self.collect_claude(cutoff, cutoff_5h, cutoff_7d, cutoff_hist))
                elif provider == "codex":
                    results.append(self.collect_codex(cutoff, cutoff_5h, cutoff_7d, cutoff_hist))
                elif provider == "gemini":
                    results.append(self.collect_gemini(cutoff, cutoff_5h, cutoff_7d, cutoff_hist))
                elif provider in self._GENERIC_PROVIDERS:
                    name, color, rels = self._GENERIC_PROVIDERS[provider]
                    roots = [self.home.joinpath(*rel) for rel in rels]
                    s = self._collect_generic_json_provider(
                        provider, name, color, roots, cutoff, cutoff_5h, cutoff_7d, cutoff_hist
                    )
                    if s.window_7d_tokens > 0 or s.total_tokens > 0:
                        results.append(s)
            except Exception:  # noqa: BLE001 - isolation boundary per provider
                log.exception("collecting %s failed; other providers are unaffected", provider)
                continue
        return results

    def build_sync_diagnostics(self) -> str:
        """Builds a compact, 100% redacted (no emails/paths/secrets) sync diagnostics snapshot."""
        now_ts = time.time()
        now_str = datetime.fromtimestamp(now_ts).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        lines = [f"TokenMeter Sync Diagnostics ({now_str})"]
        orca = self._read_orca_quota_cache()
        summaries = self.collect_all("5h")
        for s in summaries:
            a5 = f"{s.avail_5h_pct:.1f}%" if s.avail_5h_pct is not None else "None"
            a7 = f"{s.avail_7d_pct:.1f}%" if s.avail_7d_pct is not None else "None"
            r5 = format_reset_time_and_eta(s.limit_5h_resets_at)
            r7 = format_reset_time_and_eta(s.limit_7d_resets_at, include_date=True)
            lines.append(
                f"  {s.agent:7s} | 5h={a5} (live={s.limit_5h_is_live}, tok={format_tokens(s.window_5h_tokens)}, rst={r5})"
                f" | Wk={a7} (live={s.limit_7d_is_live}, tok={format_tokens(s.window_7d_tokens)}, rst={r7})"
            )
            o_agent = orca.get(s.agent, {})
            if o_agent:
                parts = []
                for wk in ("5h", "7d"):
                    if wk in o_agent:
                        ts, pct, rst = o_agent[wk]
                        age = max(0, int(now_ts - ts))
                        exp = "EXP" if (rst and rst <= now_ts) else "ACT"
                        parts.append(f"{wk}:avail={100 - pct:.0f}%/age={age}s/{exp}")
                lines.append(f"    orca_cache: {', '.join(parts)}")
        return "\n".join(lines)


if __name__ == "__main__":
    if "--diag" in sys.argv:
        print(UsageCollector().build_sync_diagnostics())
