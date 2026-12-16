#!/usr/bin/env bash
# Double-click in macOS Finder to launch Token Meter (no Terminal commands needed).
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
nohup python3 "$DIR/token_meter.py" >/dev/null 2>&1 &
osascript -e 'tell application "Terminal" to close front window' >/dev/null 2>&1 || true
