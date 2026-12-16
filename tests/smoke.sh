#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
export CHROME="${CHROME:-chromium}"
export TEST_DIR=$(mktemp -d)
echo "$TEST_DIR"
ffmpeg -v error -y -f lavfi -i testsrc2=duration=1:size=320x240:rate=30 -c:v libx264 "$TEST_DIR/ELI-test.mp4"
export ELI_HOME=$(mktemp -d)
python main.py --no-browser & pid=$!; trap 'kill "$pid" 2>/dev/null || true' EXIT; sleep .3; kill -0 "$pid"
python tests/browser.py http://127.0.0.1:8753/
kill "$pid"; trap - EXIT
find "$ELI_HOME" -name 'ELI-*.mp4' -exec ffprobe -v error -show_entries stream=codec_name,duration {} \;
