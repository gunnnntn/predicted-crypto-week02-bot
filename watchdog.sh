#!/bin/sh
# Watchdog for Calm Bitcoin Desk: keeps bot.py alive, restarts it after a
# crash or a VM reboot (run this script from cron @reboot or by hand).
# Usage: sh watchdog.sh [start|stop|status]
set -u
REPO="$(cd "$(dirname "$0")" && pwd)"
CFG="$HOME/.config/predicted"
LOG="$CFG/bot-predicted-crypto-week-02.log"
PIDFILE="$CFG/bot-predicted-crypto-week-02.pid"
mkdir -p "$CFG"

alive() {
  [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null
}

case "${1:-start}" in
  stop)
    if alive; then
      pkill -P "$(cat "$PIDFILE")" 2>/dev/null
      kill "$(cat "$PIDFILE")" 2>/dev/null
      echo "stopped"
    else echo "not running"; fi
    ;;
  status)
    if alive; then echo "running pid $(cat "$PIDFILE")"; else echo "not running"; fi
    tail -n 5 "$LOG" 2>/dev/null || true
    ;;
  start)
    if alive; then echo "already running pid $(cat "$PIDFILE")"; exit 0; fi
    nohup sh -c '
      while true; do
        python3 "'"$REPO"'/bot.py" >> "'"$LOG"'" 2>&1
        echo "[watchdog] bot exited, restarting in 30s" >> "'"$LOG"'"
        sleep 30
      done
    ' >/dev/null 2>&1 &
    echo $! > "$PIDFILE"
    echo "started watchdog pid $! log $LOG"
    ;;
  *)
    echo "usage: sh watchdog.sh [start|stop|status]" >&2; exit 2 ;;
esac
