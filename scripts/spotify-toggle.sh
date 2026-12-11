#!/usr/bin/env bash
# Show/hide Spotify on Hyprland's special:spotify workspace, launching it first
# if it isn't running yet. Bound to a right click on the waybar module.
# With "show" it never hides it, only reveals it.

WS=spotify
CLASS=Spotify

client() {
  hyprctl clients -j | jq -c --arg c "$CLASS" 'map(select(.class == $c)) | first'
}

special_visible() {
  hyprctl monitors -j |
    jq -e --arg w "special:$WS" 'any(.[]; .specialWorkspace.name == $w)' >/dev/null
}

show() { special_visible || hyprctl dispatch "hl.dsp.workspace.toggle_special(\"$WS\")"; }

win=$(client)

if [[ $win == null ]]; then
  # A windowrule parks it on special:spotify silently, so just wait for it.
  setsid spotify >/dev/null 2>&1 &
  for _ in {1..60}; do
    sleep 0.5
    [[ $(client) != null ]] && break
  done
  sleep 0.3
  show
  exit 0
fi

if [[ $(jq -r '.workspace.name' <<<"$win") == "special:$WS" ]]; then
  # "show": only ever reveal it (e.g. after opening a page in it).
  if [[ $1 == show ]]; then show; else hyprctl dispatch "hl.dsp.workspace.toggle_special(\"$WS\")"; fi
else
  # User dragged it out to a normal workspace: pull it back in, then reveal.
  hyprctl dispatch "hl.dsp.window.move({ workspace = \"special:$WS\", window = \"class:^($CLASS)$\", follow = false })"
  show
fi
