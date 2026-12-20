"""Deterministic unit tests for quota sync, expiry, fixed-block resets, and status messages.

Run with:
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import pathlib
import tempfile
import time
import unittest
from unittest import mock

import collectors
import themes
import token_meter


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
        self.assertTrue(s.limit_5h_is_live)
        self.assertIsNone(s.limit_5h_resets_at)
        self.assertEqual(s.avail_7d_pct, 54.0)
        self.assertTrue(s.limit_7d_is_live)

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
        self.assertTrue(s.limit_5h_is_live)
        self.assertAlmostEqual(s.avail_7d_pct or 0.0, 92.0, places=1)
        self.assertTrue(s.limit_7d_is_live)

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
        self.assertTrue(s.limit_7d_is_live)

    def test_quota_status_messages_and_version_comparison(self) -> None:
        self.assertEqual(
            token_meter.compute_quota_status_message([("Claude", 95.0), ("OpenAI", 92.0)]),
            ("Let's build", "high"),
        )
        self.assertEqual(
            token_meter.compute_quota_status_message([("Claude", 80.0), ("OpenAI", 95.0)]),
            ("build more", "good"),
        )
        self.assertEqual(
            token_meter.compute_quota_status_message([("Claude", 60.0), ("OpenAI", 95.0)]),
            ("We still got millage!", "mid"),
        )
        self.assertEqual(
            token_meter.compute_quota_status_message([("Claude", 35.0), ("OpenAI", 95.0)]),
            ("We can still get through this", "low"),
        )
        self.assertEqual(
            token_meter.compute_quota_status_message([("Claude", 12.0), ("OpenAI", 90.0)]),
            ("Claude tokens near depletion. Wrap things up!", "critical"),
        )
        self.assertEqual(
            token_meter.compute_quota_status_message([("Claude", 12.0), ("Google AI", 5.0), ("OpenAI", 90.0)]),
            ("Claude and Google AI tokens near depletion. Wrap things up!", "critical"),
        )
        self.assertEqual(
            token_meter.compute_quota_status_message([("Claude", 12.0), ("OpenAI", 5.0)]),
            ("All tokens near depletion. Wrap things up!", "critical"),
        )
        self.assertGreater(token_meter._parse_version_tuple("v0.1.8.0"), token_meter._parse_version_tuple("0.1.7.1"))
        self.assertEqual(token_meter._parse_version_tuple("v0.1.7.1"), token_meter._parse_version_tuple("0.1.7.1"))

    def test_refreshed_5h_detection_and_status_messaging(self) -> None:
        now = 1_800_000_000.0
        # Transition from 40% -> 100% triggers refreshed cue
        is_ref, ts = token_meter.is_recently_refreshed_5h(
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
        is_ref2, _ = token_meter.is_recently_refreshed_5h(
            avail_5h_pct=100.0,
            resets_5h_at=now + 17400.0,
            now_ts=now,
        )
        self.assertTrue(is_ref2)

        # Drops below 95% clears refreshed cue
        is_ref3, ts3 = token_meter.is_recently_refreshed_5h(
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
            token_meter.compute_quota_status_message([("Claude", 100.0), ("OpenAI", 65.0)], ["Claude"]),
            ("Claude has just refreshed to 100% — ready to use!", "refreshed"),
        )
        self.assertEqual(
            token_meter.compute_quota_status_message([("Claude", 10.0), ("OpenAI", 100.0)], ["OpenAI"]),
            ("Claude near depletion — OpenAI just refreshed, switch over!", "critical"),
        )
        self.assertEqual(
            token_meter.compute_quota_status_message([("Claude", 100.0), ("OpenAI", 100.0)], ["Claude", "OpenAI"]),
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
        eta = token_meter.compute_burn_eta_minutes(
            [(now - 1200.0, 80.0), (now, 60.0)],
            now,
        )
        self.assertIsNotNone(eta)
        self.assertAlmostEqual(eta or 0.0, 60.0, places=1)
        self.assertEqual(token_meter.format_eta_mins(42.0), "~42m")
        self.assertEqual(token_meter.format_eta_mins(75.0), "~1h15m")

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
        self.assertEqual(token_meter.select_best_provider([s_claude, s_codex]), "codex")
        self.assertIsNone(token_meter.select_best_provider([s_claude]))

        # Weekly budget pace guardrail (>20% of weekly cap burned in a single day)
        # s_claude: 70% left => 30% used = 210M => implied 7d cap = 700M; today 180M = 25.7% > 20%
        guard_claude = token_meter.compute_weekly_pace_guardrail(s_claude, "2026-12-19")
        self.assertIsNotNone(guard_claude)
        self.assertGreater(guard_claude or 0.0, 25.0)
        # s_codex: 85% left => 15% used = 50M => implied 7d cap = 333M; today 10M = 3% <= 20% -> None
        self.assertIsNone(token_meter.compute_weekly_pace_guardrail(s_codex, "2026-12-19"))

        # Micro-mascot eye mood transitions
        self.assertEqual(
            token_meter.compute_mascot_eye_mood([s_claude, s_codex], set(), now),
            "normal",
        )
        self.assertEqual(
            token_meter.compute_mascot_eye_mood([s_claude, s_codex], {"codex"}, now),
            "refreshed",
        )
        self.assertEqual(
            token_meter.compute_mascot_eye_mood([s_claude, s_codex], set(), now, fast_burn=True),
            "alert",
        )
        self.assertEqual(
            token_meter.compute_mascot_eye_mood([s_claude, s_codex], set(), now + 3600.0),
            "sleepy",
        )


if __name__ == "__main__":
    unittest.main()
