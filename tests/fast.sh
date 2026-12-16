#!/usr/bin/env bash
# Fast gate: deterministic checks only. No browser, FFmpeg, network or credentials. Run on every change.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
echo "== Python syntax";            "$PY" -m compileall -q -x '(node_modules|\.venv|dist)/' .
echo "== Python unit tests";        PYTHONPATH=. "$PY" -m unittest discover -s tests -p 'test_*.py'
echo "== Node tests"
for t in tests/*.cjs tests/*.test.mjs; do [ -e "$t" ] && { echo "-- $t"; node "$t"; }; done
echo "== Cloudflare Worker"
( cd cloudflare && { [ -d node_modules ] || npm ci --no-audit --no-fund; } && npm test && npm run check )
echo "FAST GATE PASSED"
