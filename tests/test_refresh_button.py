"""Header refresh button result text (shared rule with rust/src/main.rs)."""

import unittest

from status_logic import (
    REFRESH_IDLE_TOOLTIP,
    REFRESH_MIN_SPIN_SECS,
    REFRESH_SPINNER_FRAMES,
    format_manual_refresh_result,
)


class ManualRefreshResultTests(unittest.TestCase):
    def test_reports_synced_provider(self) -> None:
        status, tip = format_manual_refresh_result(["gemini"], None, "12:34:56")
        self.assertEqual(status, "Updated 12:34:56")
        self.assertIn("live quota synced: Google AI", tip)
        self.assertIn("local logs re-read", tip)

    def test_reports_no_cli(self) -> None:
        status, tip = format_manual_refresh_result([], None, "01:02:03")
        self.assertEqual(status, "Updated 01:02:03")
        self.assertIn("no live CLI quota", tip)

    def test_none_synced_is_treated_as_empty(self) -> None:
        _status, tip = format_manual_refresh_result(None, None, "01:02:03")
        self.assertIn("no live CLI quota", tip)

    def test_reports_error(self) -> None:
        status, tip = format_manual_refresh_result(["gemini"], "timed out", "01:02:03")
        self.assertEqual(status, "Refresh failed")
        self.assertIn("timed out", tip)
        self.assertIn("Click to retry", tip)

    def test_names_are_deduplicated_and_sorted(self) -> None:
        _status, tip = format_manual_refresh_result(["gemini", "codex", "openai"], None, "x")
        self.assertIn("live quota synced: Google AI, OpenAI", tip)

    def test_constants_match_rust(self) -> None:
        self.assertEqual(REFRESH_SPINNER_FRAMES, ("◐", "◓", "◑", "◒"))
        self.assertAlmostEqual(REFRESH_MIN_SPIN_SECS, 0.6)
        self.assertTrue(REFRESH_IDLE_TOOLTIP.startswith("Refresh now"))


if __name__ == "__main__":
    unittest.main()
