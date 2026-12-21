"""Shared Python / Rust parity fixtures.

Each folder in tests/fixtures/parity/ holds a fake home folder (`home/`) and `case.json` with a
fixed clock (`now`), a timeframe and the expected per-provider results. The same cases run in
Rust (`cargo test parity_fixtures`), so both apps must produce the same numbers.
Only the fields listed in `case.json` are compared; providers must match exactly.

Run with:
    python -m unittest tests.test_parity_fixtures -v
"""

from __future__ import annotations

import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import collectors  # noqa: E402

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "parity"


def summarize(s: collectors.AgentSummary) -> dict:
    """Same field names as the Rust parity runner."""
    return {
        "total_tokens": s.total_tokens,
        "window_5h_tokens": s.window_5h_tokens,
        "window_7d_tokens": s.window_7d_tokens,
        "avail_5h_pct": s.avail_5h_pct,
        "avail_7d_pct": s.avail_7d_pct,
        "live_5h": s.limit_5h_is_live,
        "live_7d": s.limit_7d_is_live,
        "resets_5h_at": s.limit_5h_resets_at,
        "resets_7d_at": s.limit_7d_resets_at,
        "as_of_5h": int(s.limit_5h_as_of),
        "as_of_7d": int(s.limit_7d_as_of),
    }


def run_case(case_dir: pathlib.Path) -> tuple[dict, dict]:
    case = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    home = case_dir / "home"
    collector = collectors.UsageCollector(home=home, now_fn=lambda: float(case["now"]))
    orca = home / ".config" / "orca" / "orca-usage-readings.json"
    with mock.patch.object(collector, "_find_orca_readings_path", return_value=orca if orca.is_file() else None):
        got = {s.agent: summarize(s) for s in collector.collect_all(case["timeframe"])}
    return case, got


class TestParityFixtures(unittest.TestCase):
    def test_fixture_cases(self) -> None:
        cases = sorted(p for p in FIXTURES.iterdir() if (p / "case.json").is_file())
        self.assertGreater(len(cases), 0)
        for case_dir in cases:
            with self.subTest(case=case_dir.name):
                case, got = run_case(case_dir)
                self.assertEqual(sorted(got), sorted(case["agents"]))
                for agent, expected in case["agents"].items():
                    for field, want in expected.items():
                        have = got[agent][field]
                        msg = f"{case_dir.name}/{agent}.{field}: got {have!r}, want {want!r}"
                        if want is None or isinstance(want, bool):
                            self.assertEqual(have, want, msg)
                        elif field.startswith("resets_"):
                            self.assertIsNotNone(have, msg)
                            self.assertAlmostEqual(have, want, delta=1.0, msg=msg)
                        else:
                            self.assertIsNotNone(have, msg)
                            self.assertAlmostEqual(have, want, delta=0.01, msg=msg)


if __name__ == "__main__":
    unittest.main()
