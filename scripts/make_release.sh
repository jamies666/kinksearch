#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="$ROOT_DIR/dist"
OUT_NAME="kinksearch-bot.zip"
OUT_PATH="$DIST_DIR/$OUT_NAME"

mkdir -p "$DIST_DIR"

cd "$ROOT_DIR"

# Archive tracked files from current HEAD for clean reproducible downloads.
git archive --format=zip --output "$OUT_PATH" HEAD

echo "Release archive gemaakt: $OUT_PATH"
