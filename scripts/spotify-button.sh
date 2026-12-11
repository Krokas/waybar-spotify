#!/usr/bin/env bash
# Transport buttons for the waybar spotify group. Prints nothing when there is
# no player, which makes waybar hide the button. Re-run by spotify-status.sh
# via SIGRTMIN+5, so the play/pause glyph tracks the real state.

PLAYER=spotify

status=$(playerctl -p "$PLAYER" status 2>/dev/null)
[[ -z $status || $status == Stopped ]] && exit 0

case $1 in
  prev) printf '%s\n' "" ;;
  next) printf '%s\n' "" ;;
  playpause)
    if [[ $status == Playing ]]; then
      printf '%s\n' ""
    else
      printf '%s\n' ""
    fi
    ;;
  *)
    echo "usage: ${0##*/} prev|playpause|next" >&2
    exit 1
    ;;
esac
