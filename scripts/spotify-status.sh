#!/usr/bin/env bash
# Waybar custom/spotify: streams now-playing state as one JSON object per line.
# playerctl -F blocks until a player appears, so this keeps running across
# Spotify restarts and never needs a polling interval.
#
# After every update it pokes waybar with SIGRTMIN+5 so the transport buttons
# (spotify-button.sh) re-evaluate at the same moment.

PLAYER=spotify
MAX_LEN=35
SIGNAL=5

SEP=$'\x1f'
FMT="{{status}}${SEP}{{artist}}${SEP}{{title}}${SEP}{{album}}"

# Waybar does not reap this script when it exits, which would leave a stray
# playerctl behind on every waybar restart. Take ourselves down with it.
me=$$
parent=$PPID

cleanup() { pkill -P "$me" 2>/dev/null; }
trap 'cleanup; exit 0' TERM INT
trap cleanup EXIT

(
  while kill -0 "$parent" 2>/dev/null; do sleep 5; done
  kill -TERM "$me" 2>/dev/null
) &

# Waybar renders module text as pango markup, so & < > have to be escaped.
pango() {
  local s=${1//&/&amp;}
  s=${s//</&lt;}
  s=${s//>/&gt;}
  printf '%s' "$s"
}

nudge_buttons() { pkill -RTMIN+$SIGNAL -x waybar 2>/dev/null; }

# spotify-popup.py reads this to know how wide the pill is (hover area).
MODULE_STATE=${XDG_RUNTIME_DIR:-/tmp}/spotify-module
remember() { printf '%s\x1f%s\n' "$1" "$2" >"$MODULE_STATE"; }

emit() {
  local status=$1 artist=$2 title=$3 album=$4

  if [[ -z $status || $status == Stopped || -z $title ]]; then
    # Idle: keep a bare logo around so there is still something to click.
    remember closed ""
    jq -cn --arg text "" \
      '{text: $text, tooltip: "Spotify", class: "closed", alt: "closed"}'
    nudge_buttons
    return
  fi

  local label="$artist - $title"
  [[ -z $artist ]] && label=$title
  (( ${#label} > MAX_LEN )) && label="${label:0:MAX_LEN-1}…"

  local tooltip
  printf -v tooltip '<b>%s</b>\n%s\n<i>%s</i>' \
    "$(pango "$title")" "$(pango "$artist")" "$(pango "$album")"

  local text="  $(pango "$label")"
  remember "${status,,}" "$text"
  jq -cn \
    --arg text "$text" \
    --arg tooltip "$tooltip" \
    --arg class "${status,,}" \
    '{text: $text, tooltip: $tooltip, class: $class, alt: $class}'
  nudge_buttons
}

# The hover panel lives as long as this script (killed by cleanup above).
python3 "${0%/*}/spotify-popup.py" >/dev/null &

# playerctl -F stays silent while no player exists, so paint the idle state once.
[[ -z $(playerctl -p "$PLAYER" status 2>/dev/null) ]] && emit "" "" "" ""

while true; do
  # Backgrounded so that `wait` stays interruptible by the TERM trap; a
  # foreground pipeline would defer the trap until playerctl exits.
  playerctl -p "$PLAYER" -F metadata --format "$FMT" 2>/dev/null |
    while IFS=$SEP read -r status artist title album; do
      emit "$status" "$artist" "$title" "$album"
    done &
  wait $!

  # Only reached if playerctl died outright; clear the module and retry.
  emit "" "" "" ""
  sleep 2
done
