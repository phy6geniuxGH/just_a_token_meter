#!/usr/bin/env bash
# Cross-platform launcher for Token Meter on Linux and macOS.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if command -v python3 >/dev/null 2>&1; then
    PY=python3
elif command -v python >/dev/null 2>&1; then
    PY=python
else
    echo "Error: Python 3 is required to run the Python version of Token Meter." >&2
    exit 1
fi

nohup "$PY" "$SCRIPT_DIR/token_meter.py" >/dev/null 2>&1 &
disown || true
echo "Token Meter launched in the background."
