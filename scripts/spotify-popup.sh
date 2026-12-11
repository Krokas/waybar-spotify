#!/usr/bin/env bash
# Left click on the waybar spotify module. Hovering already opens the panel
# (spotify-popup.py runs in the background); a click opens it too.
# Cold start (Spotify not running): launch Spotify the usual way instead.

DIR=${0%/*}
PID_FILE=${XDG_RUNTIME_DIR:-/tmp}/spotify-popup.pid

if ! playerctl -p spotify status >/dev/null 2>&1; then
  exec "$DIR/spotify-toggle.sh"
fi

if [[ -f $PID_FILE ]] && kill -USR1 "$(<"$PID_FILE")" 2>/dev/null; then
  exit 0
fi

# Background process not running (shouldn't happen): start it, showing the panel.
setsid python3 "$DIR/spotify-popup.py" --show >/dev/null 2>&1 &
