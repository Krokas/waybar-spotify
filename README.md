# waybar-spotify

A Spotify module for [Waybar](https://github.com/Alexays/Waybar) on
[Hyprland](https://hyprland.org): a now-playing pill in the bar with
previous / play-pause / next buttons, and a drop-down panel that opens when
you rest the pointer on the pill.

The panel shows:

- the album cover, title, artists and album (artists and cover open their pages in Spotify),
- a seek bar with the elapsed and total time,
- transport buttons and a button that brings up the Spotify window,
- **Next up**: the next five songs in the queue, each playable with one click
  (needs the Spotify Web API, see [Queue setup](#queue-setup-optional)).

The Spotify desktop app itself lives on a Hyprland *scratchpad* (special
workspace): a right click on the pill shows and hides it.

The module sets **no keyboard shortcuts**. Every action is a
[`waybar-spotify` command](#commands-and-key-bindings) you can bind to keys of
your choosing.

## Where it is used

It is a module of a Waybar bar on a Hyprland desktop, placed at the left end
of a bar at the top of the screen:

```
┌──────────────────────────────────────────────────────────────────────┐
│ (  ⏸  ⏭   Artist - Song title)        workspaces            clock │
└──────────────────────────────────────────────────────────────────────┘
  ┌───────────────────────────────┐
  │ [cover]  Song title         │  ← opens on hover
  │          Artist             │
  │          Album                │
  │ ━━━━━━━━━━━━━━●─────────────  │
  │ 1:12                     3:45 │
  │          ⏮    ⏸    ⏭          │
  │ NEXT UP                       │
  │ 1 [▪] Next song        3:01   │
  │ ...                           │
  └───────────────────────────────┘
```

It controls the Spotify **desktop app** running on the same machine (over
MPRIS, through `playerctl`). Spotify playing on another device (phone,
Connect speaker) is not shown.

## How it works

| File | Role |
|---|---|
| `scripts/spotify-status.sh` | Waybar `custom/spotify` module. Follows `playerctl -F` and prints one JSON line per change (text, class `playing` / `paused` / `closed`). Starts `spotify-popup.py` in the background and stops it when Waybar exits. After each update it sends Waybar `SIGRTMIN+5` so the buttons refresh. |
| `scripts/spotify-button.sh` | The three transport buttons (`prev`, `playpause`, `next`). Print nothing when no player exists, which hides them. |
| `scripts/spotify-popup.py` | Background process (GTK 3, layer-shell). Polls the pointer through Hyprland's IPC socket ten times a second (about 0.4 % CPU); resting 250 ms on the pill opens the panel, leaving pill and panel for 500 ms closes it. Measures the pill with an offscreen copy styled by Waybar's own `style.css`, so the hover area matches whatever text is shown. Does not open over fullscreen windows. `SIGUSR1` opens the panel; `SIGUSR2` opens it pinned or closes it; Escape closes it. |
| `scripts/waybar-spotify` | The command-line entry point: every action of the module (see [Commands](#commands-and-key-bindings)). The Waybar mouse actions call it too. |
| `scripts/spotify-toggle.sh` | Shows / hides the Spotify window on `special:spotify`, launching it first if needed; pulls it back if it was dragged to a normal workspace. Takes `toggle`, `show` or `hide`. |

Default mouse actions on the pill (set in the Waybar config, change them
freely): hover or left click = panel, right click = Spotify window,
middle click = restart the song, scroll = next / previous.

## Commands and key bindings

`install.sh` links `waybar-spotify` into `~/.local/bin`:

| Command | Does |
|---|---|
| `waybar-spotify panel` | Opens the panel, as a click on the pill does; it closes once the pointer leaves it. Launches Spotify instead if it isn't running. |
| `waybar-spotify panel-toggle` | Opens the panel *pinned*: it stays open without the pointer until you run the command again, press Escape, or move the pointer onto it and away. Closes it if it is open. Meant for a key binding. |
| `waybar-spotify app` | Shows / hides the Spotify window, launching Spotify if needed. |
| `waybar-spotify app-show`, `app-hide` | Only shows / only hides it. |
| `waybar-spotify play-pause`, `next`, `previous` | Playback. |
| `waybar-spotify restart` | Back to the start of the song. |
| `waybar-spotify login` | One-time Spotify Web API login for the queue. |
| `waybar-spotify help` | Lists the commands. |

Bind them in Hyprland's Lua config with keys of your choosing, for example:

```lua
local spotify = os.getenv("HOME") .. "/.local/bin/waybar-spotify"
hl.bind("<mods> + <key>", hl.dsp.exec_cmd(spotify .. " app"))
hl.bind("<mods> + <key>", hl.dsp.exec_cmd(spotify .. " panel-toggle"))
```

Any other launcher, hotkey daemon or terminal can run them the same way.

Runtime files:

| Path | Contents |
|---|---|
| `$XDG_RUNTIME_DIR/spotify-popup.pid` | PID of the background process |
| `$XDG_RUNTIME_DIR/spotify-module` | Last state and text of the pill (written by `spotify-status.sh`, read by the popup to measure it) |
| `~/.config/spotify-popup/client_id` | Your Spotify app's client ID (queue only) |
| `~/.local/state/spotify-popup/token.json` | OAuth tokens, mode 600 (queue only) |
| `~/.cache/spotify-popup/` | Downloaded cover images |

## Requirements

**Desktop**

- Hyprland with the **Lua config** (`hyprland.lua`; tested with 0.57).
  `spotify-toggle.sh` dispatches `hl.dsp.*` calls, and the popup reads
  `HYPRLAND_INSTANCE_SIGNATURE` to talk to Hyprland's socket. Other
  compositors are not supported.
- Waybar (tested with 0.16), with the bar at the **top** and the
  `group/spotify` module **first** in `modules-left`.
- The Spotify desktop client (any packaging that puts a `spotify` command on
  `PATH` and opens a window with class `Spotify`).

**Packages** (Arch names)

| Package | Used for |
|---|---|
| `waybar` | the bar |
| `playerctl` | MPRIS control, and its GObject introspection data (`Playerctl-2.0`) for the popup |
| `jq` | JSON output of the module, parsing `hyprctl` output |
| `python` (3.8+), `python-gobject`, `python-cairo` | the popup |
| `gtk3`, `gtk-layer-shell` | the popup window (`GtkLayerShell-0.1` typelib) |
| `ttf-cascadia-code-nerd` | the icons; the CSS uses *CaskaydiaCove Nerd Font Propo* (any Nerd Font works if you change the `font-family` in `style.css` and at the top of `CSS` in `spotify-popup.py`) |
| `xdg-utils` (or any browser) | opening the browser once for the queue login |

Debian/Ubuntu: `playerctl gir1.2-playerctl-2.0 jq python3-gi python3-gi-cairo
gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1`.

**Theme**

The bar CSS and the popup use these GTK colour names: `@accent`, `@base`,
`@surface0`, `@overlay0`, `@text`, `@subtext`. Define them in
`~/.config/waybar/colors.css` (see [examples/colors.css](examples/colors.css)),
by hand or generated from your wallpaper. If the file is missing, the popup
falls back to Catppuccin Mocha.

**Queue (optional)**

- A Spotify account and a (free) Spotify developer app; Premium is not
  needed (playing a queued song is done by skipping over MPRIS).
- Port `8898` free on `127.0.0.1` during the one-time login.

## Install

```sh
git clone <this repo> ~/code/waybar-spotify
cd ~/code/waybar-spotify
./install.sh            # symlinks scripts/* into ~/.config/waybar/scripts
                        # and waybar-spotify into ~/.local/bin
```

`install.sh` takes another Waybar config directory as an argument, puts the
command elsewhere with `BIN_DIR=...`, and skips existing files that are not
symlinks.

Then merge the snippets by hand:

1. [examples/waybar-config.jsonc](examples/waybar-config.jsonc) into your Waybar `config`.
2. [examples/style.css](examples/style.css) into your Waybar `style.css`, and
   [examples/colors.css](examples/colors.css) next to it if you have no colours yet.
3. [examples/hyprland.lua](examples/hyprland.lua) into your Hyprland config
   (window rule for the scratchpad), plus any
   [key bindings](#commands-and-key-bindings) you want.
4. Restart Waybar (`pkill waybar; waybar &`). The popup starts with it.

If Waybar's config is not in `~/.config/waybar`, set `WAYBAR_CONFIG_DIR` for
Waybar so the popup finds `colors.css` and `style.css`, and adjust the paths
in the Waybar config.

### Queue setup (optional)

MPRIS has no queue, so *Next up* reads it from the Spotify Web API:

1. Go to <https://developer.spotify.com/dashboard>, create an app, choose
   *Web API*, and add the redirect URI `http://127.0.0.1:8898/callback`.
2. Save its client ID (not secret: the login uses PKCE, there is no client secret):
   ```sh
   mkdir -p ~/.config/spotify-popup
   echo YOUR_CLIENT_ID > ~/.config/spotify-popup/client_id
   ```
3. Log in once; the browser opens to authorise read access to your playback
   state (`user-read-playback-state`, `user-read-currently-playing`):
   ```sh
   waybar-spotify login
   ```

The token refreshes itself afterwards. Until this is done the panel works
without the queue and says how to set it up.

## Customising

Constants at the top of the files:

- `spotify-status.sh`: `MAX_LEN` (pill text length, default 35), `SIGNAL` (5;
  must match `"signal"` of the buttons).
- `spotify-popup.py`: `QUEUE_LEN`, `COVER`, `THUMB` sizes, `HOVER_OPEN_MS`,
  `LEAVE_CLOSE_MS`, `POLL_MS`; the panel's position (`set_margin`, 6 px below
  the bar, 7 px from the left edge, matching the bar's `margin-left`) and its
  CSS in `CSS`.
- `spotify-toggle.sh`: `WS` (special workspace name) and `CLASS` (window class).

## Troubleshooting

- **Panel never opens**: check that `group/spotify` is first in
  `modules-left`, that the layer namespace is `waybar` (`hyprctl layers`), and
  run `~/.config/waybar/scripts/spotify-popup.py --show` in a terminal to see errors.
- **Hover area too wide or too narrow**: the popup measures the pill with
  Waybar's `style.css`; it has to contain the `#spotify` / `#custom-spotify*`
  rules shown in the example.
- **"Couldn't load the queue."**: run `--login` again (the token was revoked or
  the app's redirect URI doesn't match).
- **Nerd Font glyphs show as boxes**: the font isn't installed, or the
  `font-family` names a font without the icons.

## License

[MIT](LICENSE): use, copy, modify and distribute it for any purpose, including
commercially. The software comes without any warranty, and the author is not
liable for any damage arising from its use.
