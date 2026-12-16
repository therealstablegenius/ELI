#!/bin/sh
set -eu
cd "$(dirname "$0")"
node build.mjs
npm ci
npm test
npm run setup
