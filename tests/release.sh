#!/usr/bin/env bash
# Pre-release gate: fast gate plus real-browser and FFmpeg smoke tests.
# Needs: FFmpeg with libx264, Python Playwright, CHROME=<Chromium executable>, hosted requirements, free ports 8753/8754.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
: "${CHROME:?Set CHROME to your Chromium executable}"
export CHROME
bash tests/fast.sh
echo "== Desktop smoke (beat, vocals, video render)"
PATH="$(dirname "$(command -v "$PY")"):$PATH" bash tests/smoke.sh
echo "== 64-track upgrade, kits, MIDI (desktop server)"
ELI_HOME="$(mktemp -d)"; export ELI_HOME
"$PY" main.py --no-browser & pid=$!; trap 'kill "$pid" 2>/dev/null || true' EXIT
for _ in $(seq 50); do curl -fs http://127.0.0.1:8753/ >/dev/null 2>&1 && break; sleep .2; done
"$PY" tests/upgrade.py
kill "$pid"; wait "$pid" 2>/dev/null || true; trap - EXIT
echo "== Team server smoke"
PYTHONPATH=. "$PY" tests/team_smoke.py
for t in tests/billing_ui.py tests/plugins_ui.py tests/cloud_ui.py tests/sound_quality.py; do [ -e "$t" ] && { echo "== $t"; PYTHONPATH=. "$PY" "$t"; }; done
echo "== Touch layouts and hosted release with local R2"
"$PY" tests/ui_touch.py
"$PY" tests/launch_cloud.py
echo "RELEASE GATE PASSED"
