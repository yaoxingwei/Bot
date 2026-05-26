#!/usr/bin/env bash
# Build openclaw/wacli from third_party source
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WACLI_DIR="$SCRIPT_DIR/third_party/wacli"
DIST_DIR="$WACLI_DIR/dist"

export PATH="/usr/local/go/bin:$PATH"

echo "Building wacli from $WACLI_DIR..."
mkdir -p "$DIST_DIR"

cd "$WACLI_DIR"
CGO_CFLAGS="-Wno-error=missing-braces" \
  go build -tags sqlite_fts5 -o "$DIST_DIR/wacli" ./cmd/wacli

echo "Built: $DIST_DIR/wacli"
"$DIST_DIR/wacli" version
