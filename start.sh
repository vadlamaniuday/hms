#!/usr/bin/env bash
# Start the hotel agent fully detached from this shell.
#
# A detached process survives the terminal/agent that started it, so a long
# final day (~60 real minutes) cannot be killed by a tool timeout.
#
#   ./start.sh practice     # fresh state, then run
#   ./start.sh final        # fresh state, then run
#   ./start.sh resume       # keep existing state and keep running
#
# Follow it with:  tail -f hotel.log
# Stop it with:    python3 manual.py stop
set -euo pipefail
cd "$(dirname "$0")"

MODE="${1:-resume}"
PIDFILE="agent.pid"
OUT="agent.out"

if [[ -f "$PIDFILE" ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "Agent already running with PID $(cat "$PIDFILE"). Stop it first:"
  echo "  python3 manual.py stop   # or: kill $(cat "$PIDFILE")"
  exit 1
fi

ARGS=()
case "$MODE" in
  practice|final) ARGS+=(--reset) ;;
  resume) ;;
  *) echo "usage: $0 [practice|final|resume]"; exit 2 ;;
esac

setsid nohup python3 -u main.py "${ARGS[@]}" >>"$OUT" 2>&1 < /dev/null &
sleep 1
PID=$(pgrep -f "python3 -u main.py" -n || true)
if [[ -z "$PID" ]]; then
  echo "Agent failed to start. Last output:" >&2
  tail -20 "$OUT" >&2 || true
  exit 1
fi
echo "$PID" > "$PIDFILE"
echo "Agent started detached (PID $PID, mode: $MODE)."
echo "  follow log:  tail -f hotel.log"
echo "  raw output:  tail -f $OUT"
echo "  stop:        python3 manual.py stop"
