"""The app version must agree everywhere it is written (Python, Rust, Cargo.toml)."""

from __future__ import annotations

import os
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def python_version() -> str:
    text = (ROOT / "token_meter.py").read_text(encoding="utf-8")
    return re.search(r'^APP_VERSION = "([^"]+)"', text, re.M).group(1)


def rust_version() -> str:
    text = (ROOT / "rust" / "src" / "main.rs").read_text(encoding="utf-8")
    return re.search(r'const APP_VERSION: &str = "([^"]+)";', text).group(1)


def cargo_version() -> str:
    text = (ROOT / "rust" / "Cargo.toml").read_text(encoding="utf-8")
    return re.search(r'^version = "([^"]+)"', text, re.M).group(1)


class TestVersionConsistency(unittest.TestCase):
    def test_python_rust_and_cargo_agree(self) -> None:
        py, rs = python_version(), rust_version()
        self.assertEqual(py, rs, "APP_VERSION differs between token_meter.py and rust/src/main.rs")
        # Cargo needs 3-part semver: it carries the first three parts of the 4-part app version.
        self.assertEqual(cargo_version(), ".".join(py.split(".")[:3]))

    def test_release_tag_matches_version(self) -> None:
        # Set by release.yml (RELEASE_TAG); skipped in normal test runs.
        tag = os.environ.get("RELEASE_TAG", "")
        if not tag:
            self.skipTest("RELEASE_TAG not set")
        self.assertEqual(tag, f"v{python_version()}")


if __name__ == "__main__":
    unittest.main()
