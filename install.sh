#!/usr/bin/env bash
# Link this module's scripts into waybar's scripts folder.
# Usage: ./install.sh [waybar config dir]   (default ~/.config/waybar)
# Symlinks, so a `git pull` here updates the installed module.
# The waybar/Hyprland snippets in examples/ are merged by hand.
set -euo pipefail

src=$(cd "$(dirname "$0")/scripts" && pwd)
dest=${1:-${WAYBAR_CONFIG_DIR:-$HOME/.config/waybar}}/scripts
mkdir -p "$dest"

for f in "$src"/*; do
  target=$dest/${f##*/}
  if [[ -e $target && ! -L $target ]]; then
    echo "skip: $target exists and is not a symlink (move it aside first)" >&2
    continue
  fi
  ln -sfn "$f" "$target"
  echo "linked $target"
done
