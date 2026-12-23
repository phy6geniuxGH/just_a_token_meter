"""Pure status / quota helper logic shared by the widget (no tkinter, so tests need no GUI).

Moved out of token_meter.py; token_meter re-exports every name for compatibility.
"""

from __future__ import annotations

from collectors import AgentSummary


def _parse_version_tuple(tag: str) -> tuple[int, ...]:
    nums: list[int] = []
    for part in str(tag or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if digits:
            nums.append(int(digits))
    return tuple(nums)


def _join_names(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def compute_quota_status_message(
    provider_avails: list[tuple[str, float]],
    recently_refreshed: list[str] | None = None,
) -> tuple[str, str]:
    """Returns (coding_font_message, level) from [(display_name, avail_5h_pct), ...] of visible providers."""
    refreshed = [n for n in (recently_refreshed or []) if n]
    if not provider_avails:
        if refreshed:
            return (f"{_join_names(refreshed)} has just refreshed — ready to use!", "refreshed")
        return ("Let's build", "high")

    low_names = [name for name, pct in provider_avails if pct < 20.0]
    if low_names:
        if len(provider_avails) >= 2 and len(low_names) == len(provider_avails):
            who = "All"
        else:
            who = _join_names(low_names)
        alt_refreshed = [n for n in refreshed if n not in low_names]
        if alt_refreshed:
            return (
                f"{who} near depletion — {_join_names(alt_refreshed)} just refreshed, switch over!",
                "critical",
            )
        return (f"{who} tokens near depletion. Wrap things up!", "critical")

    if refreshed:
        if len(provider_avails) >= 2 and len(refreshed) >= len(provider_avails):
            return ("All quotas just refreshed to 100% — let's build!", "refreshed")
        if len(refreshed) == 1:
            return (f"{refreshed[0]} has just refreshed to 100% — ready to use!", "refreshed")
        return (f"{_join_names(refreshed)} just refreshed to 100% — ready to use!", "refreshed")

    min_avail_5h = min(pct for _, pct in provider_avails)
    if min_avail_5h > 90.0:
        return ("Let's build", "high")
    if min_avail_5h > 75.0:
        return ("build more", "good")
    if min_avail_5h > 50.0:
        return ("We still got millage!", "mid")
    return ("We can still get through this", "low")


def is_recently_refreshed_5h(
    avail_5h_pct: float | None,
    resets_5h_at: float | None,
    now_ts: float,
    prev_avail: float | None = None,
    prev_reset: float | None = None,
    last_refreshed_at: float | None = None,
) -> tuple[bool, float | None]:
    """Determines whether a provider's 5h quota recently refreshed to 100%.

    Returns (is_refreshed, updated_refreshed_timestamp).
    """
    if avail_5h_pct is None:
        return (False, None)
    avail = max(0.0, min(100.0, float(avail_5h_pct)))
    if avail < 95.0:
        return (False, None)

    refreshed_ts = last_refreshed_at
    if avail >= 99.5:
        jumped_up = prev_avail is not None and prev_avail < 95.0
        window_rolled = (
            prev_reset is not None
            and resets_5h_at is not None
            and (resets_5h_at - prev_reset) > 60.0
        )
        just_started_window = (
            resets_5h_at is not None
            and 16800.0 <= (resets_5h_at - now_ts) <= 18300.0
        )
        if jumped_up or window_rolled or (just_started_window and refreshed_ts is None):
            refreshed_ts = now_ts

    if refreshed_ts is not None and (now_ts - refreshed_ts) <= 900.0:
        return (True, refreshed_ts)
    if (
        avail >= 99.5
        and resets_5h_at is not None
        and 16800.0 <= (resets_5h_at - now_ts) <= 18300.0
    ):
        return (True, refreshed_ts or now_ts)
    return (False, None)


def format_eta_mins(mins: float) -> str:
    m = max(1, int(round(mins)))
    if m >= 60:
        return f"~{m // 60}h{m % 60:02d}m"
    return f"~{m}m"


def compute_burn_eta_minutes(
    samples: list[tuple[float, float]], now_ts: float
) -> float | None:
    """Computes minutes until 0% 5h quota from the last 15-30m of (ts, avail_pct) samples."""
    recent = [(t, p) for (t, p) in samples if (now_ts - t) <= 1800.0]
    if len(recent) < 2:
        return None
    t0, p0 = recent[0]
    t1, p1 = recent[-1]
    dt_min = (t1 - t0) / 60.0
    if dt_min < 1.0:
        return None
    drop = p0 - p1
    if drop <= 0.25 or p1 <= 0.0:
        return None
    rate_per_min = drop / dt_min
    if rate_per_min <= 0.02:
        return None
    eta = p1 / rate_per_min
    if eta > 600.0:
        return None
    return max(1.0, eta)


def select_best_provider(summaries: list[AgentSummary]) -> str | None:
    """Returns the agent key with the highest available 5h headroom among >= 2 visible providers."""
    candidates = [s for s in summaries if s.avail_5h_pct is not None and s.avail_5h_pct > 0.0]
    if len(candidates) < 2:
        return None
    best = max(
        candidates,
        key=lambda s: (
            round(float(s.avail_5h_pct or 0.0), 1),
            round(float(s.avail_7d_pct if s.avail_7d_pct is not None else -1.0), 1),
            -int(s.window_5h_tokens),
        ),
    )
    return best.agent


def compute_weekly_pace_guardrail(
    summary: AgentSummary, today_key: str, custom_7d_cap: int | None = None
) -> float | None:
    """Returns today's % of weekly quota if it exceeds 20% (>20%/day guardrail), else None."""
    today_tok = int(summary.daily_tokens.get(today_key, 0) or 0)
    if today_tok <= 0:
        return None
    cap_7d: float | None = None
    if summary.avail_7d_pct is not None and summary.avail_7d_pct < 98.0 and summary.window_7d_tokens > 0:
        used_frac = max(0.02, (100.0 - float(summary.avail_7d_pct)) / 100.0)
        cap_7d = summary.window_7d_tokens / used_frac
    elif custom_7d_cap and custom_7d_cap > 0:
        cap_7d = float(custom_7d_cap)
    if not cap_7d or cap_7d <= 0:
        return None
    pct = (today_tok / cap_7d) * 100.0
    return pct if pct > 20.0 else None


def compute_mascot_eye_mood(
    summaries: list[AgentSummary],
    refreshed_agents: set[str],
    now_ts: float,
    fast_burn: bool = False,
) -> str:
    """Computes micro-mascot eye mood: 'alert', 'refreshed', 'sleepy', or 'normal'."""
    if any(s.avail_5h_pct is not None and s.avail_5h_pct < 20.0 for s in summaries) or fast_burn:
        return "alert"
    if any(s.agent in refreshed_agents for s in summaries):
        return "refreshed"
    latest_act = max((s.last_activity for s in summaries if s.last_activity is not None), default=None)
    if latest_act is None or (now_ts - latest_act) > 1200.0:
        return "sleepy"
    return "normal"


# Header refresh button (shared rule, mirrored in rust/src/main.rs)
REFRESH_SPINNER_FRAMES: tuple[str, ...] = ("◐", "◓", "◑", "◒")
REFRESH_MIN_SPIN_SECS: float = 0.6
REFRESH_TIMEOUT_SECS: float = 30.0
REFRESH_IDLE_TOOLTIP = "Refresh now: re-read local logs + sync live CLI quota"
_SYNC_DISPLAY_NAMES = {"claude": "Claude", "codex": "OpenAI", "openai": "OpenAI", "gemini": "Google AI"}


def format_manual_refresh_result(
    synced_agents: list[str] | None, error: str | None, when_hms: str
) -> tuple[str, str]:
    """Returns (status_text, tooltip) after a header refresh click.

    `synced_agents` lists agents whose live CLI quota was synced; `error` is set when the
    refresh failed or timed out.
    """
    if error:
        return ("Refresh failed", f"Refresh failed at {when_hms}: {error[:60]}\nClick to retry")
    names = sorted({_SYNC_DISPLAY_NAMES.get(a, a) for a in (synced_agents or []) if a})
    if names:
        sync_part = "live quota synced: " + ", ".join(names)
    else:
        sync_part = "no live CLI quota (agy not found or no data)"
    return (
        f"Updated {when_hms}",
        f"Updated {when_hms} · local logs re-read · {sync_part}\nClick to refresh again",
    )


# Edge snap + auto-hide peek (shared rule, mirrored in rust/src/main.rs)
DOCK_SNAP_PX = 24
PEEK_STRIP_PX = 14
DOCK_EDGES = ("left", "right", "top", "bottom")


def dock_edge_for(
    x: int, y: int, w: int, h: int, work: tuple[int, int, int, int], threshold: int = DOCK_SNAP_PX
) -> str | None:
    """Monitor work-area edge (left/right/top/bottom) the window is within `threshold` px of.

    The nearest edge wins near a corner; ties prefer left/right (the original behaviour).
    `work` is (left, top, right, bottom) and already excludes the taskbar.
    """
    wl, wt, wr, wb = work
    dists = {
        "left": abs(x - wl),
        "right": abs((x + w) - wr),
        "top": abs(y - wt),
        "bottom": abs((y + h) - wb),
    }
    best = min(DOCK_EDGES, key=lambda e: (dists[e], DOCK_EDGES.index(e)))
    return best if dists[best] <= threshold else None


def docked_position(
    edge: str, x: int, y: int, w: int, h: int, work: tuple[int, int, int, int]
) -> tuple[int, int]:
    """Window position flush against `edge` (the other coordinate is kept)."""
    wl, wt, wr, wb = work
    if edge == "left":
        return wl, y
    if edge == "right":
        return wr - w, y
    if edge == "top":
        return x, wt
    if edge == "bottom":
        return x, wb - h
    return x, y


def peek_geometry(
    edge: str, x: int, y: int, w: int, h: int, work: tuple[int, int, int, int], strip: int = PEEK_STRIP_PX
) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the hidden peek strip for a window docked to `edge`.

    Left/right slide the window off-screen leaving `strip` px visible. Top/bottom collapse the
    window to a `strip`-px-high band on that edge, so the bottom strip sits just above the
    taskbar (the work area excludes it) and nothing spills onto a neighbouring monitor.
    """
    wl, wt, wr, wb = work
    if edge == "left":
        return wl - w + strip, y, w, h
    if edge == "right":
        return wr - strip, y, w, h
    if edge == "top":
        return x, wt, w, strip
    if edge == "bottom":
        return x, wb - strip, w, strip
    return x, y, w, h


def claude_poll_notice(issue: str, has_live_reading: bool) -> tuple[str, str] | None:
    """(badge text, tooltip) for a failing Claude usage poll, or None. Mirrors Rust `claude_poll_notice`.

    Nothing is shown while a bar is live: Claude Code itself may have refreshed the reading.
    """
    if has_live_reading:
        return None
    if issue == "signin":
        return (
            "⚠ Sign-in needed",
            "Claude usage check is on, but no Claude Code sign-in was found. "
            "Run claude in a terminal and sign in. Until then the bars are estimates.",
        )
    if issue == "expired":
        return (
            "⚠ Usage check paused",
            "Claude Code's short-lived access token has expired. "
            "Claude Code renews it when you next use it. Until then the bars are estimates.",
        )
    if issue == "failed":
        return (
            "⚠ Usage check failed",
            "The last Claude usage check failed. It retries automatically; "
            "until then the bars are estimates.",
        )
    return None
