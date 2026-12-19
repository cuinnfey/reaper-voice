#!/bin/sh
# Started by the REAPER toggle (reaper.ExecProcess, no wait). Runs the voice loop; its output goes to ~/.reaper_voice/logs/voice.log.
# The loop writes voice.pid and voice.alive itself. When it ends, this script removes them and, on a failure,
# leaves <spool>/voice.exit so the toggle can say so. Spool dir: REAPER_VOICE_SPOOL_DIR, else REAPER's default.
cd "$(dirname "$0")/.." || exit 1
HOME_DIR="${REAPER_VOICE_HOME:-$HOME/.reaper_voice}"
mkdir -p "$HOME_DIR/logs"
export PYTHONUNBUFFERED=1         # voice.log gets lines as they happen, not at exit
export PYTHONDONTWRITEBYTECODE=1   # inside the signed Mac app a new .pyc would break the seal
SPOOL="${REAPER_VOICE_SPOOL_DIR:-${REAPER_RESOURCE_PATH:-$HOME/Library/Application Support/REAPER}/Scripts/reaper_voice_spool}"
# keep voice.log small: over 5 MB it becomes voice.log.1 (the loop also trims the other logs when it starts)
[ "$(wc -c < "$HOME_DIR/logs/voice.log" 2>/dev/null || echo 0)" -gt 5242880 ] && mv -f "$HOME_DIR/logs/voice.log" "$HOME_DIR/logs/voice.log.1"
nohup .venv/bin/python -m reaper_voice.main --voice --ptt spool --hud >> "$HOME_DIR/logs/voice.log" 2>&1 < /dev/null
code=$?
rm -f "$SPOOL/voice.alive" "$SPOOL/voice.pid"
[ "$code" -eq 0 ] || echo "$code" > "$SPOOL/voice.exit"
