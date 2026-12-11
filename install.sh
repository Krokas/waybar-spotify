#!/usr/bin/env bash
# Link this module's scripts into waybar's scripts folder, and the
# waybar-spotify command into ~/.local/bin (for key bindings).
# Usage: ./install.sh [waybar config dir]   (default ~/.config/waybar)
#        BIN_DIR=... ./install.sh           (other place for the command)
# Symlinks, so a `git pull` here updates the installed module.
# The waybar/Hyprland snippets in examples/ are merged by hand.
set -euo pipefail

src=$(cd "$(dirname "$0")/scripts" && pwd)
dest=${1:-${WAYBAR_CONFIG_DIR:-$HOME/.config/waybar}}/scripts
mkdir -p "$dest"

bin=${BIN_DIR:-$HOME/.local/bin}
mkdir -p "$bin"

link() {  # FILE TARGET
  if [[ -e $2 && ! -L $2 ]]; then
    echo "skip: $2 exists and is not a symlink (move it aside first)" >&2
    return
  fi
  ln -sfn "$1" "$2"
  echo "linked $2"
}

for f in "$src"/*; do
  link "$f" "$dest/${f##*/}"
done
link "$src/waybar-spotify" "$bin/waybar-spotify"

# Optional Spicetify extension (remove and reorder songs in Next up): linked
# when Spicetify is set up; enabling it is left to you (it restarts Spotify).
spice=${SPICETIFY_CONFIG:-$HOME/.config/spicetify}/Extensions
if [[ -d $spice ]]; then
  link "$(cd "$(dirname "$0")/spicetify" && pwd)/waybar-spotify.js" "$spice/waybar-spotify.js"
  echo "to enable it: spicetify config extensions waybar-spotify.js && spicetify apply"
fi

case :$PATH: in
  *:"$bin":*) ;;
  *) echo "note: $bin is not on your PATH; use the full path in key bindings" >&2 ;;
esac
