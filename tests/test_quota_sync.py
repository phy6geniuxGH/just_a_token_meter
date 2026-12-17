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


if __name__ == "__main__":
    unittest.main()
