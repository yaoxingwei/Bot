#!/usr/bin/env bash
# Stop the sales bot
set -euo pipefail

BOT_DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$BOT_DIR/logs/bot.pid"

if [ ! -f "$PID_FILE" ]; then
    echo "Bot not running (no PID file)."
    exit 0
fi

pid=$(cat "$PID_FILE")
if ! kill -0 "$pid" 2>/dev/null; then
    echo "Bot not running (stale PID file)."
    rm -f "$PID_FILE"
    exit 0
fi

echo "Stopping bot (PID $pid)..."
kill "$pid"
sleep 2
if kill -0 "$pid" 2>/dev/null; then
    echo "Force killing..."
    kill -9 "$pid"
fi
rm -f "$PID_FILE"
echo "Stopped."
