#!/usr/bin/env bash
# Start the sales bot in background
set -euo pipefail

BOT_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG_FILE="$BOT_DIR/logs/bot.log"
PID_FILE="$BOT_DIR/logs/bot.pid"

mkdir -p "$BOT_DIR/logs"

if [ -f "$PID_FILE" ]; then
    pid=$(cat "$PID_FILE")
    if kill -0 "$pid" 2>/dev/null; then
        echo "Bot already running (PID $pid). Use stop.sh first."
        exit 1
    fi
    rm -f "$PID_FILE"
fi

echo "Starting bot..."
cd "$BOT_DIR"
nohup python3.11 main.py --config config.json >> "$LOG_FILE" 2>&1 &
echo $! > "$PID_FILE"
echo "Bot started (PID $!). Logs: $LOG_FILE"
echo "  tail -f $LOG_FILE   # watch logs"
echo "  bash stop.sh         # stop bot"
