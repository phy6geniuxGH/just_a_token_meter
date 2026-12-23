"""Deterministic unit tests for quota sync, expiry, fixed-block resets, and status messages.

Run with:
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import time
import unittest
from unittest import mock

import collectors
import themes
import status_logic


class TestQuotaSyncRegression(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_json(self, rel: str, obj: dict) -> pathlib.Path:
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj), encoding="utf-8")
        return p

    def _write_jsonl(self, rel: str, rows: list[dict]) -> pathlib.Path:
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        return p

    def test_fixed_block_resets_cleanly_after_5h_expiry(self) -> None:
        now = 1_800_000_000.0
        # Old block [now - 6h -> now - 1h] with 50M tokens; new block [now - 10m -> now + 4h50m] with 1M
        events = [
            collectors.TokenEvent(timestamp=now - 6 * 3600, total_tokens=25_000_000),
            collectors.TokenEvent(timestamp=now - 3 * 3600, total_tokens=25_000_000),
            collectors.TokenEvent(timestamp=now - 600, total_tokens=1_000_000),
        ]
        tok, b_start, b_end = collectors._compute_fixed_window(events, 5 * 3600, now, snap_hour=False)
        self.assertEqual(tok, 1_000_000)
        self.assertAlmostEqual(b_start, now - 600, places=1)
        self.assertAlmostEqual(b_end, now - 600 + 5 * 3600, places=1)

    def test_fixed_block_returns_zero_when_all_blocks_expired(self) -> None:
        now = 1_800_000_000.0
        events = [collectors.TokenEvent(timestamp=now - 6 * 3600, total_tokens=40_000_000)]
        tok, b_start, b_end = collectors._compute_fixed_window(events, 5 * 3600, now, snap_hour=False)
        self.assertEqual(tok, 0)
        self.assertIsNone(b_start)
        self.assertIsNone(b_end)

    def test_openai_expired_5h_rollout_resets_to_100_and_prefers_fresher_orca_weekly(self) -> None:
        now = time.time()
        # Rollout from 4h ago with 6.5M tokens, primary expired 3m ago, secondary 44% used (56% left)
        rollout_ts = now - 4 * 3600
        rollout = self._write_jsonl(
            ".codex/sessions/rollout-11111111-2222-3333-4444-555555555555.jsonl",
            [
                {
                    "type": "turn_context",
                    "timestamp": rollout_ts,
                    "payload": {"model": "sol-1"},
                },
                {
                    "type": "event_msg",
                    "timestamp": rollout_ts,
                    "payload": {
                        "type": "token_count",
                        "rate_limits": {
                            "plan_type": "plus",
                            "primary": {"used_percent": 45.0, "resets_at": now - 180},
                            "secondary": {"used_percent": 44.0, "resets_at": now + 5 * 86400},
                        },
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 6_000_000,
                                "cached_input_tokens": 5_500_000,
                                "output_tokens": 500_000,
                                "total_tokens": 6_500_000,
                            }
                        },
                    },
                },
            ],
        )
        # Set rollout mtime to 4h ago
        import os

        os.utime(rollout, (rollout_ts, rollout_ts))

        # Orca recorded a fresher weekly reading 1h ago (46% used = 54% left) and expired 5h
        orca_path = self._write_json(
            "orca/orca-usage-readings.json",
            {
                "version": 1,
                "series": {
                    "local|codex|default|session": {
                        "windowMinutes": 300,
                        "points": [[now - 3600, 36.0, now - 180]],
                    },
                    "local|codex|default|weekly": {
                        "windowMinutes": 10080,
                        "points": [[now - 3600, 46.0, now + 5 * 86400]],
                    },
                },
            },
        )

        collector = collectors.UsageCollector(home=self.home)
        with mock.patch.object(collector, "_find_orca_readings_path", return_value=orca_path):
            s = collector.collect_codex(now - 5 * 3600, now - 5 * 3600, now - 7 * 86400, now - 30 * 86400)

        self.assertEqual(s.window_5h_tokens, 0)
        self.assertEqual(s.avail_5h_pct, 100.0)
        # Inferred from the reset time, not a fresh server value -> shown as an estimate.
        self.assertFalse(s.limit_5h_is_live)
        self.assertIsNone(s.limit_5h_resets_at)
        self.assertEqual(s.avail_7d_pct, 54.0)
        self.assertFalse(s.limit_7d_is_live)  # reading older than LIVE_MAX_AGE_SECS

    def test_claude_expired_orca_5h_anchors_post_reset_tokens(self) -> None:
        now = time.time()
        # One event before 5h reset (30M), one event after 5h reset (2M)
        self._write_jsonl(
            ".claude/projects/demo/session.jsonl",
            [
                {
                    "timestamp": now - 1800,
                    "message": {
                        "id": "m1",
                        "model": "claude-opus-4",
                        "usage": {"input_tokens": 1000, "cache_read_input_tokens": 30_000_000, "output_tokens": 1000},
                    },
                },
                {
                    "timestamp": now - 60,
                    "message": {
                        "id": "m2",
                        "model": "claude-opus-4",
                        "usage": {"input_tokens": 1000, "cache_read_input_tokens": 2_000_000, "output_tokens": 1000},
                    },
                },
            ],
        )
        orca_path = self._write_json(
            "orca/orca-usage-readings.json",
            {
                "version": 1,
                "series": {
                    "local|claude|abc|session": {
                        "windowMinutes": 300,
                        "points": [[now - 900, 60.0, now - 300]],
                    },
                },
            },
        )
        collector = collectors.UsageCollector(home=self.home)
        with mock.patch.object(collector, "_find_orca_readings_path", return_value=orca_path):
            s = collector.collect_claude(now - 5 * 3600, now - 5 * 3600, now - 7 * 86400, now - 30 * 86400)

        # Only post-reset m2 (~2M) should count toward 5h, not pre-reset m1 (30M)
        self.assertLess(s.window_5h_tokens, 3_000_000)
        self.assertGreater(s.avail_5h_pct or 0.0, 95.0)

    def _claude_event(self, ts: float, msg_id: str, cache_read: int) -> dict:
        return {
            "timestamp": ts,
            "message": {
                "id": msg_id,
                "model": "claude-opus-4",
                "usage": {"input_tokens": 0, "cache_read_input_tokens": cache_read, "output_tokens": 0},
            },
        }

    def _write_claude_json(self, fetched_ts: float, five: tuple | None, seven: tuple | None) -> None:
        util: dict = {}
        if five is not None:
            util["five_hour"] = {"utilization": five[0], "resets_at": five[1]}
        if seven is not None:
            util["seven_day"] = {"utilization": seven[0], "resets_at": seven[1]}
        self._write_json(
            ".claude.json",
            {"cachedUsageUtilization": {"fetchedAtMs": int(fetched_ts * 1000), "utilization": util}},
        )

    def test_claude_weekly_rolls_forward_with_calibrated_cap_after_server_reset(self) -> None:
        # Screenshot bug: ~/.claude.json still holds LAST week's reading (reset already passed),
        # so the widget fell back to tokens / 700M default cap (557.72M -> ~20% left) while the
        # real dashboard said 8% used. Expect a calibrated rollover estimate instead.
        now = time.time()
        r_old = now - 2 * 86400
        fetched = r_old - 3600
        self._write_jsonl(
            ".claude/projects/demo/session.jsonl",
            [
                self._claude_event(r_old - 3 * 86400, "a", 600_000_000),  # old week: 600M == 60%
                self._claude_event(now - 86400, "b", 80_000_000),  # new week so far
            ],
        )
        self._write_claude_json(fetched, None, (60.0, r_old))
        collector = collectors.UsageCollector(home=self.home)
        with mock.patch.object(collector, "_find_orca_readings_path", return_value=None):
            s = collector.collect_claude(now - 5 * 3600, now - 5 * 3600, now - 7 * 86400, now - 30 * 86400)
        # cap calibrated = 600M / 0.60 = 1000M -> 80M = 8% used -> 92% left
        self.assertAlmostEqual(s.avail_7d_pct or 0.0, 92.0, places=1)
        self.assertFalse(s.limit_7d_is_live)
        self.assertAlmostEqual(s.limit_7d_resets_at or 0.0, r_old + 7 * 86400, places=0)
        self.assertEqual(s.window_7d_tokens, 80_000_000)

    def test_claude_stale_reading_uses_calibrated_delta_not_default_cap(self) -> None:
        now = time.time()
        r7 = now + 5 * 86400
        fetched = now - 3600
        self._write_jsonl(
            ".claude/projects/demo/session.jsonl",
            [
                self._claude_event(now - 86400, "a", 100_000_000),  # before fetch, 10% used
                self._claude_event(now - 600, "b", 50_000_000),  # after fetch
            ],
        )
        self._write_claude_json(fetched, None, (10.0, r7))
        collector = collectors.UsageCollector(home=self.home)
        with mock.patch.object(collector, "_find_orca_readings_path", return_value=None):
            s = collector.collect_claude(now - 5 * 3600, now - 5 * 3600, now - 7 * 86400, now - 30 * 86400)
        # cap = 100M / 0.10 = 1000M -> 10% + 5% = 15% used -> 85% left
        self.assertAlmostEqual(s.avail_7d_pct or 0.0, 85.0, places=1)
        self.assertFalse(s.limit_7d_is_live)

    def test_claude_expired_5h_with_no_new_tokens_shows_full(self) -> None:
        now = time.time()
        self._write_jsonl(
            ".claude/projects/demo/session.jsonl",
            [self._claude_event(now - 4 * 3600, "a", 20_000_000)],
        )
        self._write_claude_json(now - 3 * 3600, (40.0, now - 600), (8.0, now + 5 * 86400))
        collector = collectors.UsageCollector(home=self.home)
        with mock.patch.object(collector, "_find_orca_readings_path", return_value=None):
            s = collector.collect_claude(now - 5 * 3600, now - 5 * 3600, now - 7 * 86400, now - 30 * 86400)
        self.assertEqual(s.avail_5h_pct, 100.0)
        # Inferred from the reset time, not a fresh server value -> shown as an estimate.
        self.assertFalse(s.limit_5h_is_live)
        self.assertAlmostEqual(s.avail_7d_pct or 0.0, 92.0, places=1)
        self.assertFalse(s.limit_7d_is_live)  # reading older than LIVE_MAX_AGE_SECS

    def test_older_orca_reading_does_not_override_fresher_claude_json(self) -> None:
        now = time.time()
        self._write_jsonl(
            ".claude/projects/demo/session.jsonl",
            [self._claude_event(now - 86400, "a", 80_000_000)],
        )
        self._write_claude_json(now - 300, None, (8.0, now + 5 * 86400))
        orca_path = self._write_json(
            "orca/orca-usage-readings.json",
            {
                "version": 1,
                "series": {
                    "local|claude|abc|weekly": {
                        "windowMinutes": 10080,
                        "points": [[now - 4 * 3600, 80.0, now + 5 * 86400]],
                    },
                },
            },
        )
        collector = collectors.UsageCollector(home=self.home)
        with mock.patch.object(collector, "_find_orca_readings_path", return_value=orca_path):
            s = collector.collect_claude(now - 5 * 3600, now - 5 * 3600, now - 7 * 86400, now - 30 * 86400)
        self.assertAlmostEqual(s.avail_7d_pct or 0.0, 92.0, places=1)

    def test_codex_resets_in_seconds_expires_old_reading(self) -> None:
        now = time.time()
        rl_ts = now - 6 * 3600
        self._write_jsonl(
            ".codex/sessions/rollout-11111111-2222-3333-4444-666666666666.jsonl",
            [
                {
                    "type": "event_msg",
                    "timestamp": rl_ts,
                    "payload": {
                        "type": "token_count",
                        "rate_limits": {
                            "primary": {"used_percent": 70.0, "window_minutes": 300, "resets_in_seconds": 3600},
                            "secondary": {"used_percent": 20.0, "window_minutes": 10080, "resets_in_seconds": 4 * 86400},
                        },
                        "info": {"total_token_usage": {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100}},
                    },
                }
            ],
        )
        collector = collectors.UsageCollector(home=self.home)
        with mock.patch.object(collector, "_find_orca_readings_path", return_value=None):
            s = collector.collect_codex(now - 5 * 3600, now - 5 * 3600, now - 7 * 86400, now - 30 * 86400)
        # 5h reset happened 5h ago with no use since -> 100% left; weekly still current -> 80% left
        self.assertEqual(s.avail_5h_pct, 100.0)
        self.assertAlmostEqual(s.avail_7d_pct or 0.0, 80.0, places=1)
        self.assertFalse(s.limit_7d_is_live)  # reading older than LIVE_MAX_AGE_SECS

    def test_quota_status_messages_and_version_comparison(self) -> None:
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 95.0), ("OpenAI", 92.0)]),
            ("Let's build", "high"),
        )
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 80.0), ("OpenAI", 95.0)]),
            ("build more", "good"),
        )
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 60.0), ("OpenAI", 95.0)]),
            ("We still got millage!", "mid"),
        )
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 35.0), ("OpenAI", 95.0)]),
            ("We can still get through this", "low"),
        )
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 12.0), ("OpenAI", 90.0)]),
            ("Claude tokens near depletion. Wrap things up!", "critical"),
        )
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 12.0), ("Google AI", 5.0), ("OpenAI", 90.0)]),
            ("Claude and Google AI tokens near depletion. Wrap things up!", "critical"),
        )
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 12.0), ("OpenAI", 5.0)]),
            ("All tokens near depletion. Wrap things up!", "critical"),
        )
        self.assertGreater(status_logic._parse_version_tuple("v0.1.8.0"), status_logic._parse_version_tuple("0.1.7.1"))
        self.assertEqual(status_logic._parse_version_tuple("v0.1.7.1"), status_logic._parse_version_tuple("0.1.7.1"))

    def test_refreshed_5h_detection_and_status_messaging(self) -> None:
        now = 1_800_000_000.0
        # Transition from 40% -> 100% triggers refreshed cue
        is_ref, ts = status_logic.is_recently_refreshed_5h(
            avail_5h_pct=100.0,
            resets_5h_at=now + 17800.0,
            now_ts=now,
            prev_avail=40.0,
            prev_reset=now - 10.0,
            last_refreshed_at=None,
        )
        self.assertTrue(is_ref)
        self.assertIsNotNone(ts)

        # Fresh launch within first 15m of a 5h block (4h50m remaining) triggers refreshed cue
        is_ref2, _ = status_logic.is_recently_refreshed_5h(
            avail_5h_pct=100.0,
            resets_5h_at=now + 17400.0,
            now_ts=now,
        )
        self.assertTrue(is_ref2)

        # Drops below 95% clears refreshed cue
        is_ref3, ts3 = status_logic.is_recently_refreshed_5h(
            avail_5h_pct=92.0,
            resets_5h_at=now + 17400.0,
            now_ts=now + 60.0,
            prev_avail=100.0,
            last_refreshed_at=now,
        )
        self.assertFalse(is_ref3)
        self.assertIsNone(ts3)

        # Status display messages with recently refreshed providers
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 100.0), ("OpenAI", 65.0)], ["Claude"]),
            ("Claude has just refreshed to 100% — ready to use!", "refreshed"),
        )
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 10.0), ("OpenAI", 100.0)], ["OpenAI"]),
            ("Claude near depletion — OpenAI just refreshed, switch over!", "critical"),
        )
        self.assertEqual(
            status_logic.compute_quota_status_message([("Claude", 100.0), ("OpenAI", 100.0)], ["Claude", "OpenAI"]),
            ("All quotas just refreshed to 100% — let's build!", "refreshed"),
        )

    def test_wcag_contrast_enforced_for_black_and_dark_themes(self) -> None:
        for dark_hex in ("#000000", "#0A0A0A", "#111827", "#1E1B4B"):
            pal = themes.resolve_palette({"mode": "single", "single_color": dark_hex})
            self.assertGreaterEqual(themes.contrast_ratio(pal.accent_fg, pal.bg_root), 4.5)
            self.assertGreaterEqual(themes.contrast_ratio(pal.border, pal.bg_root), 2.2)
            self.assertGreaterEqual(themes.contrast_ratio(pal.text_primary, pal.bg_card), 7.0)
            self.assertGreaterEqual(themes.contrast_ratio(pal.text_secondary, pal.bg_card), 4.5)
        self.assertEqual(themes.pick_readable_fg("#000000"), "#F8FAFC")
        self.assertEqual(themes.pick_readable_fg("#FFFFFF"), "#0B1018")

    def test_burn_eta_best_provider_weekly_guardrail_and_eye_mood(self) -> None:
        now = 1_800_000_000.0
        # Burn rate: 80% -> 60% over 20 minutes = 1%/min -> 60m to 0%
        eta = status_logic.compute_burn_eta_minutes(
            [(now - 1200.0, 80.0), (now, 60.0)],
            now,
        )
        self.assertIsNotNone(eta)
        self.assertAlmostEqual(eta or 0.0, 60.0, places=1)
        self.assertEqual(status_logic.format_eta_mins(42.0), "~42m")
        self.assertEqual(status_logic.format_eta_mins(75.0), "~1h15m")

        # Best provider selection among visible providers
        s_claude = collectors.AgentSummary(
            agent="claude",
            display_name="Claude",
            accent_color="#E07A5F",
            avail_5h_pct=45.0,
            avail_7d_pct=70.0,
            window_7d_tokens=210_000_000,
            daily_tokens={"2026-12-19": 180_000_000},
            last_activity=now - 60.0,
        )
        s_codex = collectors.AgentSummary(
            agent="codex",
            display_name="OpenAI",
            accent_color="#10A37F",
            avail_5h_pct=92.0,
            avail_7d_pct=85.0,
            window_7d_tokens=50_000_000,
            daily_tokens={"2026-12-19": 10_000_000},
            last_activity=now - 300.0,
        )
        self.assertEqual(status_logic.select_best_provider([s_claude, s_codex]), "codex")
        self.assertIsNone(status_logic.select_best_provider([s_claude]))

        # Weekly budget pace guardrail (>20% of weekly cap burned in a single day)
        # s_claude: 70% left => 30% used = 210M => implied 7d cap = 700M; today 180M = 25.7% > 20%
        guard_claude = status_logic.compute_weekly_pace_guardrail(s_claude, "2026-12-19")
        self.assertIsNotNone(guard_claude)
        self.assertGreater(guard_claude or 0.0, 25.0)
        # s_codex: 85% left => 15% used = 50M => implied 7d cap = 333M; today 10M = 3% <= 20% -> None
        self.assertIsNone(status_logic.compute_weekly_pace_guardrail(s_codex, "2026-12-19"))

        # Micro-mascot eye mood transitions
        self.assertEqual(
            status_logic.compute_mascot_eye_mood([s_claude, s_codex], set(), now),
            "normal",
        )
        self.assertEqual(
            status_logic.compute_mascot_eye_mood([s_claude, s_codex], {"codex"}, now),
            "refreshed",
        )
        self.assertEqual(
            status_logic.compute_mascot_eye_mood([s_claude, s_codex], set(), now, fast_burn=True),
            "alert",
        )
        self.assertEqual(
            status_logic.compute_mascot_eye_mood([s_claude, s_codex], set(), now + 3600.0),
            "sleepy",
        )


class TestCalibrationGuards(unittest.TestCase):
    """Calibration fix (v0.1.13.2): off-machine usage, low percentages, missing fetch times."""

    H = 3600
    D = 86400

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str, text: str) -> pathlib.Path:
        p = self.home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def _claude_session(self, events: list[tuple[float, str, int]]) -> None:
        rows = [
            {
                "timestamp": ts,
                "message": {
                    "id": mid,
                    "model": "claude-opus-4",
                    "usage": {"input_tokens": 0, "cache_read_input_tokens": tok, "output_tokens": 0},
                },
            }
            for ts, mid, tok in events
        ]
        self._write(".claude/projects/demo/session.jsonl", "\n".join(json.dumps(r) for r in rows) + "\n")

    def _claude_json(self, fetched_ts: float | None, seven: tuple[float, float]) -> None:
        cuu: dict = {"utilization": {"seven_day": {"utilization": seven[0], "resets_at": seven[1]}}}
        if fetched_ts is not None:
            cuu["fetchedAtMs"] = int(fetched_ts * 1000)
        self._write(".claude.json", json.dumps({"cachedUsageUtilization": cuu}))

    def _collect_claude(self, collector: collectors.UsageCollector, now: float) -> collectors.AgentSummary:
        with mock.patch.object(collector, "_find_orca_readings_path", return_value=None):
            return collector.collect_claude(now - 5 * self.H, now - 5 * self.H, now - 7 * self.D, now - 30 * self.D)

    # --- pure functions -------------------------------------------------------------------

    def test_calibrate_cap_rules(self) -> None:
        ev = [(1000.0, 2_000_000)]
        # Reliable (10% used, 2M tokens) -> 20M, but a larger stored lower bound wins.
        self.assertEqual(collectors._calibrate_cap(ev, 5000, 2000.0, 10.0, 3000.0, prev_cap=0.0), (20e6, 20e6))
        self.assertEqual(collectors._calibrate_cap(ev, 5000, 2000.0, 10.0, 3000.0, prev_cap=50e6), (50e6, 20e6))
        # Below 5%: not reliable -> stored value if any, else rough measurement.
        self.assertEqual(collectors._calibrate_cap(ev, 5000, 2000.0, 2.0, 3000.0, prev_cap=50e6), (50e6, 0.0))
        self.assertEqual(collectors._calibrate_cap(ev, 5000, 2000.0, 2.0, 3000.0), (100e6, 0.0))
        # Below 1%: stored value, else default; floor = 25% of the default cap.
        self.assertEqual(collectors._calibrate_cap(ev, 5000, 2000.0, 0.5, 3000.0, default_cap=700e6), (700e6, 0.0))
        self.assertEqual(
            collectors._calibrate_cap(ev, 5000, 2000.0, 40.0, 3000.0, default_cap=700e6), (175e6, 5e6)
        )

    def test_projection_rise_is_limited_to_25_points(self) -> None:
        now = 1_800_000_000.0
        ev = [(now - self.H, 1_000_000), (now - 60, 500_000_000)]
        used, _, live, _ = collectors._project_quota_reading(
            ev, 7 * self.D, now, now - 1800, 10.0, now + self.D, cap=10e6
        )
        self.assertAlmostEqual(used, 35.0)
        self.assertFalse(live)

    def test_reading_without_time_is_never_live(self) -> None:
        now = 1_800_000_000.0
        used, _, live, _ = collectors._project_quota_reading([], 5 * self.H, now, 0.0, 30.0, now + self.H)
        self.assertEqual(used, 30.0)
        self.assertFalse(live)

    def test_old_reading_is_not_live_even_without_local_tokens(self) -> None:
        # Usage on claude.ai or cloud sessions leaves no local logs, so an old reading with no
        # local delta keeps its value but must not claim to be live.
        now = 1_800_000_000.0
        fresh = collectors._project_quota_reading([], 5 * self.H, now, now - 300, 2.0, now + self.H)
        self.assertTrue(fresh[2])
        old = collectors._project_quota_reading([], 5 * self.H, now, now - 5400, 2.0, now + self.H)
        self.assertEqual(old[0], 2.0)
        self.assertFalse(old[2])

    # --- collector behavior ---------------------------------------------------------------

    def test_off_machine_usage_does_not_collapse_weekly_bar(self) -> None:
        # Server says 40% used but only 1M tokens were logged here (the rest came from the web or
        # another PC). 2M local tokens since must NOT push the bar to 0% left.
        now = time.time()
        self._claude_session([(now - 2 * self.D, "a", 1_000_000), (now - 600, "b", 2_000_000)])
        self._claude_json(now - self.H, (40.0, now + 3 * self.D))
        s = self._collect_claude(collectors.UsageCollector(home=self.home), now)
        # cap floored at 25% of 700M = 175M -> 40% + 2M/175M = ~41.1% used
        self.assertAlmostEqual(s.avail_7d_pct or 0.0, 100.0 - 40.0 - 2 / 1.75, places=2)
        self.assertFalse(s.limit_7d_is_live)

    def test_low_percentage_reuses_last_good_calibration(self) -> None:
        now = time.time()
        r_old = now - 2 * self.D
        collector = collectors.UsageCollector(home=self.home)
        # 1) Last week: 600M local tokens at 60% -> calibrated 1000M, stored.
        self._claude_session([(r_old - 3 * self.D, "a", 600_000_000)])
        self._claude_json(r_old - self.H, (60.0, r_old))
        self._collect_claude(collector, now)
        # 2) Fresh week reading at 0.5% (too coarse to calibrate), then 50M local tokens.
        self._claude_session(
            [(r_old - 3 * self.D, "a", 600_000_000), (now - 2 * self.H, "c", 1_000), (now - 600, "b", 50_000_000)]
        )
        self._claude_json(now - self.H, (0.5, r_old + 7 * self.D))
        s = self._collect_claude(collector, now)
        # 0.5% + 50M / 1000M = 5.5% used (the old fixed 700M cap would give ~7.6%)
        self.assertAlmostEqual(s.avail_7d_pct or 0.0, 94.5, places=2)

    def test_calibration_persists_to_state_file(self) -> None:
        now = time.time()
        state = self.home / "quota_state.json"
        self._claude_session([(now - self.D, "a", 100_000_000)])
        self._claude_json(now - self.H, (10.0, now + 3 * self.D))
        self._collect_claude(collectors.UsageCollector(home=self.home, state_path=state), now)
        saved = json.loads(state.read_text(encoding="utf-8"))["calibrated_caps"]
        self.assertAlmostEqual(saved["claude:7d"]["cap"], 1e9, delta=1.0)
        reloaded = collectors.UsageCollector(home=self.home, state_path=state)
        self.assertIn("claude:7d", reloaded._cap_store)

    def test_missing_fetched_at_is_an_estimate_not_live(self) -> None:
        now = time.time()
        self._claude_session([(now - self.D, "a", 100_000_000), (now - 600, "b", 300_000_000)])
        self._claude_json(None, (10.0, now + 3 * self.D))
        import os

        os.utime(self.home / ".claude.json", (now - self.H, now - self.H))
        s = self._collect_claude(collectors.UsageCollector(home=self.home), now)
        self.assertFalse(s.limit_7d_is_live)
        # File time used as the reading time -> the 300M since then is projected (capped +25 pts).
        self.assertLess(s.avail_7d_pct or 100.0, 90.0)

    def test_codex_weekly_reported_as_primary_goes_to_weekly_bar(self) -> None:
        now = time.time()
        row = {
            "type": "event_msg",
            "timestamp": now - 60,
            "payload": {
                "type": "token_count",
                "rate_limits": {"primary": {"used_percent": 30.0, "window_minutes": 10080, "resets_in_seconds": 3 * self.D}},
                "info": {"total_token_usage": {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100}},
            },
        }
        self._write(".codex/sessions/rollout-11111111-2222-3333-4444-777777777777.jsonl", json.dumps(row) + "\n")
        collector = collectors.UsageCollector(home=self.home)
        with mock.patch.object(collector, "_find_orca_readings_path", return_value=None):
            s = collector.collect_codex(now - 5 * self.H, now - 5 * self.H, now - 7 * self.D, now - 30 * self.D)
        self.assertAlmostEqual(s.avail_7d_pct or 0.0, 70.0, places=1)
        self.assertNotEqual(s.avail_5h_pct, 70.0)


class TestCliSyncRule(unittest.TestCase):
    """Same table as Rust `auto_cli_sync_rule`."""

    def test_rule_table(self) -> None:
        now = 1_800_000_000.0
        f = collectors.should_auto_sync_cli
        self.assertTrue(f(now, 0.0, None))  # never synced
        self.assertFalse(f(now, now - 200, now - 10))  # under 5 min
        self.assertTrue(f(now, now - 400, now - 10))  # Gemini used since
        self.assertFalse(f(now, now - 400, now - 500))  # idle since
        self.assertFalse(f(now, now - 400, None))
        self.assertTrue(f(now, now - 900, None))  # 15 min cap

    def test_agy_runs_without_shared_server(self) -> None:
        out = json.dumps(
            {"command": {"data": {"groups": [{"buckets": [
                {"id": "gemini-weekly", "remaining_fraction": 0.25, "reset_time": "2027-01-20T08:00:00Z"}
            ]}]}}}
        )
        done = collectors.subprocess.CompletedProcess([], 0, out, None)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            collectors.shutil, "which", return_value="agy"
        ), mock.patch.object(collectors, "_run_hidden", return_value=done) as run:
            c = collectors.UsageCollector(home=pathlib.Path(tmp))
            self.assertEqual(c.sync_live_cli_quotas(), {"gemini": True})
        self.assertEqual(run.call_args.args[0], ["agy", "--no-server", "usage", "--json"])
        self.assertAlmostEqual(c._live_cli_quotas["gemini"]["7d"][1], 75.0)

    def test_timeout_returns_none(self) -> None:
        import sys

        r = collectors._run_hidden([sys.executable, "-c", "import time; time.sleep(5)"], 0.3)
        self.assertIsNone(r)
        r = collectors._run_hidden([sys.executable, "-c", "print('hi')"], 5)
        self.assertEqual(r.stdout.strip(), "hi")


class TestClaudeUsagePoll(unittest.TestCase):
    """Opt-in Claude usage poll. Rule table matches Rust `claude_poll_rule`."""

    H = 3600.0
    NOW = 1_800_000_000.0

    def test_rule_table(self) -> None:
        now, f = self.NOW, collectors.should_poll_claude_usage
        self.assertTrue(f(now, 0, 0, 0, False))  # never polled, no reading
        self.assertFalse(f(now, 0, now - 100, 0, False))  # reading still fresh
        self.assertTrue(f(now, 0, now - 540, 0, False))  # reading 9 min old
        self.assertFalse(f(now, now - 200, now - 3600, 0, False))  # polled 200 s ago
        self.assertFalse(f(now, now - 400, now - 3600, now + 10, False))  # backing off
        self.assertTrue(f(now, now - 400, now - 3600, now + 10, True))  # manual refresh
        self.assertFalse(f(now, now - 30, now - 3600, 0, True))  # manual, 30 s ago

    def _home(self, tmp: str, expires_in: float = 3600.0) -> pathlib.Path:
        home = pathlib.Path(tmp)
        (home / ".claude" / "projects").mkdir(parents=True, exist_ok=True)
        cred = {"claudeAiOauth": {"accessToken": "secret-tok", "expiresAt": int((self.NOW + expires_in) * 1000)}}
        (home / ".claude" / ".credentials.json").write_text(json.dumps(cred), encoding="utf-8")
        # Claude Code last refreshed its cache 16 h ago (the screenshot case).
        cuu = {
            "fetchedAtMs": int((self.NOW - 16 * self.H) * 1000),
            "utilization": {
                "five_hour": {"utilization": 0.0, "resets_at": "2027-01-14T21:00:00Z"},
                "seven_day": {"utilization": 10.0, "resets_at": "2027-01-20T08:00:00Z"},
            },
        }
        (home / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": cuu}), encoding="utf-8")
        return home

    def test_token_reader(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = self._home(tmp)
            self.assertEqual(collectors.read_claude_oauth_token(home, self.NOW), "secret-tok")
            self._home(tmp, expires_in=30)
            self.assertIsNone(collectors.read_claude_oauth_token(home, self.NOW))
            self.assertIsNone(collectors.read_claude_oauth_token(pathlib.Path(tmp) / "none", self.NOW))

    def test_poll_feeds_the_bars_with_live_values(self) -> None:
        resp = {
            "five_hour": {"utilization": 61.0, "resets_at": "2027-01-15T10:00:00Z"},
            "seven_day": {"utilization": 19.0, "resets_at": "2027-01-20T08:00:00Z"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            home = self._home(tmp)
            c = collectors.UsageCollector(home=home, now_fn=lambda: self.NOW)
            get = mock.Mock(return_value=resp)
            c._http_get = get
            self.assertTrue(c.poll_claude_usage())
            url, headers, _timeout = get.call_args.args
            self.assertEqual(url, "https://api.anthropic.com/api/oauth/usage")
            self.assertEqual(headers["Authorization"], "Bearer secret-tok")
            self.assertEqual(headers["anthropic-beta"], "oauth-2025-04-20")
            self.assertFalse(c.poll_claude_usage())  # fresh now: no second call
            self.assertEqual(get.call_count, 1)
            with mock.patch.object(c, "_find_orca_readings_path", return_value=None):
                s = c.collect_claude(self.NOW - 5 * self.H, self.NOW - 5 * self.H, self.NOW - 7 * 86400, self.NOW - 30 * 86400)
        self.assertAlmostEqual(s.avail_5h_pct, 39.0)
        self.assertAlmostEqual(s.avail_7d_pct, 81.0)
        self.assertTrue(s.limit_5h_is_live)
        self.assertTrue(s.limit_7d_is_live)
        self.assertEqual(s.limit_5h_as_of, self.NOW)

    def test_failure_backs_off_and_never_logs_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = self._home(tmp)
            c = collectors.UsageCollector(home=home, now_fn=lambda: self.NOW)
            c._http_get = mock.Mock(side_effect=OSError("boom secret-tok"))
            with self.assertLogs("token_meter.collectors", level="WARNING") as logs:
                self.assertFalse(c.poll_claude_usage())
            self.assertNotIn("secret-tok", "\n".join(logs.output))
            self.assertGreater(c._claude_poll_backoff_until, self.NOW)
            self.assertNotIn("claude", c._live_cli_quotas)
            # Expired token: no network call at all.
            self._home(tmp, expires_in=30)
            c2 = collectors.UsageCollector(home=home, now_fn=lambda: self.NOW)
            c2._http_get = mock.Mock()
            self.assertFalse(c2.poll_claude_usage())
            c2._http_get.assert_not_called()


class TestClaudeIdleWindow(unittest.TestCase):
    """No 5h window running: the bar says so instead of showing nothing. Matches Rust
    `claude_idle_window_label_and_poll_notice`."""

    NOW = 1_800_000_000.0

    def _collect(self, tmp: str, five: dict, poll: dict | None = None) -> collectors.AgentSummary:
        home = pathlib.Path(tmp)
        (home / ".claude" / "projects").mkdir(parents=True, exist_ok=True)
        cuu = {"fetchedAtMs": int((self.NOW - 3 * 3600) * 1000), "utilization": {"five_hour": five}}
        (home / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": cuu}), encoding="utf-8")
        c = collectors.UsageCollector(home=home, now_fn=lambda: self.NOW)
        if poll is not None:
            c._live_cli_quotas["claude"] = collectors.parse_claude_usage_response(poll, self.NOW)
        with mock.patch.object(c, "_find_orca_readings_path", return_value=None):
            return c.collect_claude(self.NOW - 18000, self.NOW - 18000, self.NOW - 7 * 86400, self.NOW - 30 * 86400)

    def test_expired_window_is_idle(self) -> None:
        # Screenshot case: last reading 3 h old, its window has ended, nothing used since.
        with tempfile.TemporaryDirectory() as tmp:
            s = self._collect(tmp, {"utilization": 12.0, "resets_at": self.NOW - 3600})
        self.assertIsNone(s.limit_5h_resets_at)
        self.assertTrue(collectors.is_5h_idle(s))

    def test_live_reading_without_reset_time_is_idle(self) -> None:
        poll = {"five_hour": {"utilization": 0.0, "resets_at": None}}
        with tempfile.TemporaryDirectory() as tmp:
            s = self._collect(tmp, {"utilization": 12.0, "resets_at": self.NOW - 3600}, poll)
        self.assertTrue(s.limit_5h_is_live)
        self.assertTrue(collectors.is_5h_idle(s))

    def test_running_or_unknown_windows_are_not_idle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._collect(tmp, {"utilization": 0.0, "resets_at": self.NOW + 3600})
        self.assertFalse(collectors.is_5h_idle(s))  # window running: countdown
        s.limit_5h_resets_at = None
        s.avail_5h_pct = 80.0
        self.assertFalse(collectors.is_5h_idle(s))  # used elsewhere, reset time unknown
        s.avail_5h_pct = None
        self.assertFalse(collectors.is_5h_idle(s))  # no reading at all
        s.avail_5h_pct = 100.0
        s.agent = "codex"
        self.assertFalse(collectors.is_5h_idle(s))

    def test_poll_notice(self) -> None:
        notice = status_logic.claude_poll_notice
        self.assertIsNone(notice("", False))
        self.assertIsNone(notice("signin", True))  # Claude Code refreshed the reading itself
        self.assertEqual((notice("signin", False) or ("",))[0], "\u26a0 Sign-in needed")
        self.assertEqual((notice("failed", False) or ("",))[0], "\u26a0 Usage check failed")

    def test_poll_issue_is_set_logged_once_and_cleared(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            clock = [self.NOW]
            c = collectors.UsageCollector(home=home, now_fn=lambda: clock[0])
            with self.assertLogs("token_meter.collectors", level="WARNING") as logs:
                c.poll_claude_usage()
                clock[0] += 3600
                c.poll_claude_usage()
            self.assertEqual(len(logs.output), 1)
            self.assertEqual(c.claude_poll_issue, "signin")
            (home / ".claude").mkdir()
            cred = {"claudeAiOauth": {"accessToken": "tok", "expiresAt": int((self.NOW + 90000) * 1000)}}
            (home / ".claude" / ".credentials.json").write_text(json.dumps(cred), encoding="utf-8")
            clock[0] += 3600
            c._http_get = mock.Mock(side_effect=OSError("down"))
            with self.assertLogs("token_meter.collectors", level="WARNING"):
                c.poll_claude_usage()
            self.assertEqual(c.claude_poll_issue, "failed")
            clock[0] += 3600
            c._http_get = mock.Mock(return_value={"five_hour": {"utilization": 1.0, "resets_at": None}})
            self.assertTrue(c.poll_claude_usage())
            self.assertEqual(c.claude_poll_issue, "")

    def _write_cred(self, home: pathlib.Path, expires_at: float, **extra: str) -> None:
        (home / ".claude").mkdir(exist_ok=True)
        cred = {"claudeAiOauth": {"accessToken": "tok", "expiresAt": int(expires_at * 1000), **extra}}
        (home / ".claude" / ".credentials.json").write_text(json.dumps(cred), encoding="utf-8")

    def test_signin_is_noticed_on_the_next_refresh(self) -> None:
        # Bug: after signing in again, the notice stayed for up to 15 minutes.
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            clock = [self.NOW]
            c = collectors.UsageCollector(home=home, now_fn=lambda: clock[0])
            c._http_get = mock.Mock(return_value={"five_hour": {"utilization": 1.0, "resets_at": None}})
            c.poll_claude_usage()
            self.assertEqual(c.claude_poll_issue, "signin")
            self._write_cred(home, self.NOW - 10, refreshToken="r")
            clock[0] += 2
            c.poll_claude_usage()
            self.assertEqual(c.claude_poll_issue, "expired")  # signed in, token needs renewing
            c._http_get.assert_not_called()
            self._write_cred(home, self.NOW + 28800, refreshToken="r")
            clock[0] += 2
            self.assertTrue(c.poll_claude_usage())
            self.assertEqual(c.claude_poll_issue, "")

    def test_signin_change_skips_the_wait_after_a_failed_poll(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            self._write_cred(home, self.NOW + 28800, refreshToken="r")
            cred = home / ".claude" / ".credentials.json"
            os.utime(cred, (1000, 1000))
            clock = [self.NOW]
            c = collectors.UsageCollector(home=home, now_fn=lambda: clock[0])
            c._http_get = mock.Mock(side_effect=OSError("401"))
            c.poll_claude_usage()
            clock[0] += 2
            c.poll_claude_usage()
            self.assertEqual(c._http_get.call_count, 1)  # same sign-in: keep waiting
            os.utime(cred, (2000, 2000))
            c.poll_claude_usage()
            self.assertEqual(c._http_get.call_count, 2)
            clock[0] += 2
            c.poll_claude_usage()
            self.assertEqual(c._http_get.call_count, 2)  # still failing: wait again

    def test_signin_without_refresh_token_cannot_be_renewed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            self._write_cred(home, self.NOW - 10)
            self.assertEqual(collectors.claude_signin_issue(home), "signin")
        self.assertEqual((status_logic.claude_poll_notice("expired", False) or ("",))[0], "\u26a0 Usage check paused")


class TestOpenAIUsagePoll(unittest.TestCase):
    """Opt-in OpenAI (Codex) usage poll. Parsing cases match Rust `openai_usage_response_and_token`."""

    NOW = 1_800_000_000.0

    @staticmethod
    def _jwt(exp: float) -> str:
        import base64

        payload = base64.urlsafe_b64encode(json.dumps({"exp": int(exp)}).encode()).decode().rstrip("=")
        return f"h.{payload}.s"

    def _home(self, tmp: str, exp_in: float = 3600.0, auth: dict | None = None) -> pathlib.Path:
        home = pathlib.Path(tmp)
        (home / ".codex").mkdir(parents=True, exist_ok=True)
        if auth is None:
            auth = {"tokens": {"access_token": self._jwt(self.NOW + exp_in), "account_id": "acct"}}
        (home / ".codex" / "auth.json").write_text(json.dumps(auth), encoding="utf-8")
        return home

    def test_parse_maps_by_window_length(self) -> None:
        p = collectors.parse_openai_usage_response
        weekly_primary = {"rate_limit": {"primary_window": {"used_percent": 42.0, "limit_window_seconds": 604800, "reset_at": 1800100000}, "secondary_window": None}}
        out = p(weekly_primary, self.NOW)
        self.assertNotIn("5h", out)
        self.assertEqual(out["7d"], (self.NOW, 42.0, 1800100000.0))
        both = {"rate_limit": {"primary_window": {"used_percent": 7.5, "limit_window_seconds": 18000, "reset_after_seconds": 600}, "secondary_window": {"used_percent": 30, "limit_window_seconds": 604800}}}
        out = p(both, self.NOW)
        self.assertEqual(out["5h"][2], self.NOW + 600)
        self.assertEqual(out["7d"][1], 30.0)
        self.assertEqual(p({"unexpected": 1}, self.NOW), {})

    def test_token_reader(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = self._home(tmp)
            self.assertEqual(collectors.read_codex_oauth_token(home, self.NOW), (self._jwt(self.NOW + 3600), "acct"))
            self._home(tmp, exp_in=30)
            self.assertIsNone(collectors.read_codex_oauth_token(home, self.NOW))  # expires within a minute
            self._home(tmp, auth={"OPENAI_API_KEY": "sk-x", "tokens": None})
            self.assertIsNone(collectors.read_codex_oauth_token(home, self.NOW))  # API-key sign-in

    def test_poll_stores_reading_with_headers(self) -> None:
        resp = {"rate_limit": {"primary_window": {"used_percent": 12.0, "limit_window_seconds": 18000, "reset_at": 1800010000}, "secondary_window": {"used_percent": 33.0, "limit_window_seconds": 604800, "reset_at": 1800300000}}}
        with tempfile.TemporaryDirectory() as tmp:
            home = self._home(tmp)
            c = collectors.UsageCollector(home=home, now_fn=lambda: self.NOW)
            get = mock.Mock(return_value=resp)
            c._http_get = get
            self.assertTrue(c.poll_openai_usage())
            url, headers, _t = get.call_args.args
            self.assertEqual(url, "https://chatgpt.com/backend-api/wham/usage")
            self.assertEqual(headers["Authorization"], "Bearer " + self._jwt(self.NOW + 3600))
            self.assertEqual(headers["ChatGPT-Account-Id"], "acct")
            self.assertFalse(c.poll_openai_usage())  # fresh: no second call
            self.assertEqual(c._live_cli_quotas["codex"]["5h"], (self.NOW, 12.0, 1800010000.0))
            self.assertEqual(c._live_cli_quotas["codex"]["7d"][1], 33.0)

    def test_failure_backs_off_and_never_logs_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = self._home(tmp)
            tok = self._jwt(self.NOW + 3600)
            c = collectors.UsageCollector(home=home, now_fn=lambda: self.NOW)
            c._http_get = mock.Mock(side_effect=OSError("boom " + tok))
            with self.assertLogs("token_meter.collectors", level="WARNING") as logs:
                self.assertFalse(c.poll_openai_usage())
            self.assertNotIn(tok, "\n".join(logs.output))
            self.assertGreater(c._openai_poll_backoff_until, self.NOW)
            self.assertNotIn("codex", c._live_cli_quotas)


if __name__ == "__main__":
    unittest.main()
