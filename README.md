# waybar-spotify

A Spotify module for [Waybar](https://github.com/Alexays/Waybar) on
[Hyprland](https://hyprland.org): a now-playing pill in the bar with
previous / play-pause / next buttons, and a drop-down panel that opens when
you rest the pointer on the pill, or with a command. The panel shows what is
playing and what plays next, searches Spotify, and edits the queue.

The two parts are independent: use the pill, the panel, both, or neither
(only the [commands](#commands-and-key-bindings)); see
[Ways to use it](#ways-to-use-it).

![The module at the top left of the bar, with its panel open below it](screenshots/2026-12-11_16-59.png)

The panel shows:

- the album cover, title, artists and album (artists and cover open their
  pages in Spotify),
- a seek bar with the elapsed and total time,
- transport buttons, a search button at their left and a button that brings
  up the Spotify window at the right,
- **Search** (opened by the magnifier): songs, albums, artists and playlists,
  to play or add to the queue. **Hidden until the Spotify Web API is set up**
  (see [below](#search-and-next-up)),
- **Next up**: the next songs in the queue (five by default), to play,
  and with the optional Spicetify extension to reorder by dragging or remove.

See [Search and Next up](#search-and-next-up) for what each part does. Both
need the Spotify Web API ([setup](#queue-and-search-setup-optional)); the
rest of the panel works without it.

Its position (any corner, or centred at the top or bottom), size, font, hover
timings and a few limits are [settings](#settings).

The Spotify desktop app itself lives on a Hyprland *scratchpad* (special
workspace): `waybar-spotify app`, or a right click on the pill, shows and
hides it.

The module sets **no keyboard shortcuts**. Every action is a
[`waybar-spotify` command](#commands-and-key-bindings) you can bind to keys of
your choosing.

## Search and Next up

![The panel with the search open: "Ram" typed in the search field, the Songs tab of results below it, and Next up underneath](screenshots/2026-12-11_20-18.png)

**Search.** The magnifier at the left of the transport buttons opens the
search under them; it slides shut again with the magnifier or Escape.

> **The search is hidden unless its requirements are met.** Without them the
> panel has no magnifier and no search section at all. It needs:
>
> 1. a Spotify developer app's client ID in `~/.config/spotify-popup/client_id`,
> 2. a login: `waybar-spotify login` (saves `~/.local/state/spotify-popup/token.json`).
>
> Both are described in [Queue and search setup](#queue-and-search-setup-optional).
> The panel checks each time it opens, so the magnifier appears the next time
> after setting up; no restart needed.
>
> Inside the search, the **add to queue** button is likewise shown only when
> the songs can be added: with the [Spicetify extension](#remove-and-reorder-optional)
> connected, or with a login that granted `user-modify-playback-state`
> (logins from before the search didn't: run `waybar-spotify login` again).
> Adding through the Web API also needs Spotify Premium; without it the panel
> says so when you try. Playing a result needs neither.

- Type in the field at the top; results appear as you type, under tabs for
  *Songs*, *Albums*, *Artists* and *Playlists* (the tabs show once there are
  results). Up to 10 of each kind (`search_limit` in the [settings](#settings)).
- Hovering a result shows **play** (▶) and, except for artists, **add to
  queue**. An album or playlist adds its songs in order, the first 100 at most
  (`queue_add_max`); the panel says so when there were more.
- The cover opens the song's album, the album, artist or playlist in Spotify;
  the names under the title (artists, album, playlist owner) and a playlist's
  own name are links too.
- The query and its results stay until you clear the query: shutting the
  search, or the whole panel, only hides them.
- While the search is open the panel doesn't close when the pointer leaves it.

**Next up.** The songs Spotify plays next, including those it adds on its own
(autoplay). It is shown only while playing: when paused the panel ends at the
controls and the queue is not requested.

- Hovering a song shows **play** (▶): it skips ahead to that song, as playing
  from the queue does in Spotify.
- The cover opens the song's album; artist names open the artist.
- Click the *NEXT UP* heading to reload the list.
- With the [Spicetify extension](#remove-and-reorder-optional): hover a song's
  number for a **grip** and drag the song up or down (the others slide out of
  its way), or hover its time for a red **✕** to remove it; a removed song's
  place is filled from further down the queue. The list then comes from the
  Spotify app itself and follows changes to the queue made anywhere.

## Where it is used

On a Hyprland desktop. The pill is a module of a Waybar bar, placed at the
left end of the bar, as in the screenshot above. By default the panel drops
down under it from a bar at the top of the screen; with the bar at the bottom,
set the panel's `anchor` to a `bottom-*` position. Without the pill the panel
is a standalone pop-up you open with a key or any launcher.

It controls the Spotify **desktop app** running on the same machine (over
MPRIS, through `playerctl`). Spotify playing on another device (phone,
Connect speaker) is not shown.

## Ways to use it

| Setup | Waybar `exec` of `custom/spotify` | Panel opens by |
|---|---|---|
| Pill + panel on hover (default) | `spotify-status.sh` | resting on the pill, a click, or a command |
| Pill + panel on click | `spotify-status.sh --panel click` | a click (`waybar-spotify panel`) or a command |
| Pill only | `spotify-status.sh --panel none`, and a left click that doesn't run `panel` (e.g. `waybar-spotify app`) | nothing (commands can still open it) |
| Panel only, no pill | leave the module out | a command, e.g. a key bound to `waybar-spotify panel-toggle` |
| Neither | leave the module out | not used: bind `app`, `play-pause`, `next`... |

Without the pill, the panel's process starts with the first `panel-*`
command; to have it ready at login, autostart `waybar-spotify panel-daemon`.
It only listens on its socket then: no polling while the panel is closed.

## How it works

| File | Role |
|---|---|
| `scripts/spotify-status.sh` | Waybar `custom/spotify` module. Follows `playerctl -F` and prints one JSON line per change (text, class `playing` / `paused` / `closed`). Starts `spotify-popup.py` in the background (`--panel hover`, the default, with hover; `click` without; `none` not at all) and stops it when Waybar exits. After each update it sends Waybar `SIGRTMIN+5` so the buttons refresh. |
| `scripts/spotify-button.sh` | The three transport buttons (`prev`, `playpause`, `next`). Print nothing when no player exists, which hides them. |
| `scripts/spotify-popup.py` | The panel's process (GTK 3, layer-shell); also the Web API client for the queue and the search. Takes `show` / `hide` / `toggle` / `click` on a socket (`--send CMD`; the `panel-*` commands use it). With `--hover` it also polls the pointer through Hyprland's IPC socket ten times a second (about 0.4 % CPU): resting 250 ms on the pill opens the panel, leaving pill and panel for 500 ms closes it (both [settings](#settings); not while the search is open); it measures the pill with an offscreen copy styled by Waybar's own `style.css`, so the hover area matches whatever text is shown, and does not open over fullscreen windows. Without `--hover` it polls only while the panel is open. Reads the [settings](#settings) each time the panel opens, and with hover also when the file changes. Escape closes the search, then the panel. |
| `scripts/waybar-spotify` | The command-line entry point: every action of the module (see [Commands](#commands-and-key-bindings)). The Waybar mouse actions call it too. |
| `scripts/spotify-toggle.sh` | Shows / hides the Spotify window on `special:spotify`, launching it first if needed; pulls it back if it was dragged to a normal workspace. Takes `toggle`, `show` or `hide`. |
| `spicetify/waybar-spotify.js` | Optional [Spicetify](https://spicetify.app) extension: a bridge that lets the panel read the queue from the Spotify app, remove or move songs in it (the Web API can't) and add many at once. It connects to the panel's process over a WebSocket on `127.0.0.1:8899` and retries quietly while that isn't running; the panel accepts only Spotify's own origin. |

Default mouse actions on the pill (set in the Waybar config, change them
freely): hover or left click = panel, right click = Spotify window,
middle click = restart the song, scroll = next / previous.

Runtime files:

| Path | Contents |
|---|---|
| `$XDG_RUNTIME_DIR/spotify-popup.pid` | PID of the panel's process (a new one replaces the old) |
| `$XDG_RUNTIME_DIR/spotify-popup.sock` | Its command socket, mode 600 |
| `$XDG_RUNTIME_DIR/spotify-module` | Last state and text of the pill (written by `spotify-status.sh`; read in hover mode to measure the pill) |
| `~/.config/spotify-popup/config.ini` | Settings (optional, see [Settings](#settings)) |
| `~/.config/spotify-popup/client_id` | Your Spotify app's client ID (queue and search only) |
| `~/.local/state/spotify-popup/token.json` | OAuth tokens, mode 600 (queue and search only) |
| `~/.cache/spotify-popup/` | Downloaded cover images |
| `127.0.0.1:8899` (TCP) | The panel's process listens here for the Spicetify extension (`BRIDGE_PORT`) |
| `127.0.0.1:8898` (TCP) | Only during `waybar-spotify login`: receives the browser's redirect |

## Commands and key bindings

`install.sh` links `waybar-spotify` into `~/.local/bin`:

| Command | Does |
|---|---|
| `waybar-spotify panel-show` | Opens the panel. It stays open until `panel-hide`, `panel-toggle`, Escape, or the pointer has been on it and left. |
| `waybar-spotify panel-hide` | Closes the panel. |
| `waybar-spotify panel-toggle` | Opens (as `panel-show`) or closes the panel. Meant for a key binding. |
| `waybar-spotify panel` | As a click on the pill: with hover on, the panel closes once the pointer leaves pill and panel; without hover it acts as `panel-show`. |
| `waybar-spotify panel-daemon [--hover]` | Runs the panel's process in the foreground: to autostart it without the pill, or to see its errors. The other `panel-*` commands start it in the background when it isn't running. |
| `waybar-spotify app` | Shows / hides the Spotify window, launching Spotify if needed. |
| `waybar-spotify app-show`, `app-hide` | Only shows / only hides it. |
| `waybar-spotify play-pause`, `next`, `previous` | Playback. |
| `waybar-spotify restart` | Back to the start of the song. |
| `waybar-spotify config` | Shows the [settings](#settings) in use and the file they come from. |
| `waybar-spotify login` | One-time Spotify Web API login for the queue and the search. |
| `waybar-spotify help` | Lists the commands. |

When Spotify isn't running, `panel`, `panel-show` and `panel-toggle` open the
Spotify window instead (the panel has nothing to show yet).

Bind them in Hyprland's Lua config with keys of your choosing, for example:

```lua
local spotify = os.getenv("HOME") .. "/.local/bin/waybar-spotify"
hl.bind("<mods> + <key>", hl.dsp.exec_cmd(spotify .. " app"))
hl.bind("<mods> + <key>", hl.dsp.exec_cmd(spotify .. " panel-toggle"))

-- Panel without the pill, ready at login (optional; it also starts on demand)
hl.on("hyprland.start", function() hl.exec_cmd(spotify .. " panel-daemon") end)
```

Any other launcher, hotkey daemon or terminal can run them the same way.

## Requirements

**Desktop**

- Hyprland with the **Lua config** (`hyprland.lua`; tested with 0.57).
  `spotify-toggle.sh` dispatches `hl.dsp.*` calls, and the panel reads
  `HYPRLAND_INSTANCE_SIGNATURE` to talk to Hyprland's socket. Other
  compositors are not supported.
- For the pill: Waybar (tested with 0.16), with the `group/spotify` module
  **first** in `modules-left` (the hover area is measured from the bar's left
  end). The bar can be at the top (default panel position) or the bottom (set
  `anchor`). The panel and the commands work without Waybar.
- The Spotify desktop client (any packaging that puts a `spotify` command on
  `PATH` and opens a window with class `Spotify`).

**Packages** (Arch names)

| Package | Used for |
|---|---|
| `waybar` | the pill (not needed for the panel or the commands) |
| `playerctl` | MPRIS control, and its GObject introspection data (`Playerctl-2.0`) for the panel |
| `jq` | JSON output of the pill, parsing `hyprctl` output |
| `python` (3.8+), `python-gobject`, `python-cairo` | the panel, `waybar-spotify config` / `login` |
| `gtk3`, `gtk-layer-shell` | the panel window (`GtkLayerShell-0.1` typelib) |
| `ttf-cascadia-code-nerd` | the icons; *CaskaydiaCove Nerd Font Propo* by default (any Nerd Font works: set `font` in the [settings](#settings) for the panel, and the `font-family` in `style.css` for the pill) |
| `xdg-utils` (or any browser) | opening the browser once for the queue login |

Debian/Ubuntu: `playerctl gir1.2-playerctl-2.0 jq python3-gi python3-gi-cairo
gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1`.

**Theme**

The bar CSS and the panel use these GTK colour names: `@accent`, `@base`,
`@surface0`, `@overlay0`, `@text`, `@subtext`. Define them in
`~/.config/waybar/colors.css` (see [examples/colors.css](examples/colors.css)),
by hand or generated from your wallpaper; the panel reads it there even
without Waybar (or from `$WAYBAR_CONFIG_DIR`). If the file is missing, the
panel falls back to Catppuccin Mocha. Optionally `@red` (the remove button in
Next up; Catppuccin's red when not defined).

**Search and Next up (optional)**

- A Spotify account and a (free) Spotify developer app. Premium is needed
  only to *add* songs to the queue through the Web API (a Web API rule);
  showing the queue, playing a song from it (done by skipping over MPRIS),
  searching and playing a search result (MPRIS `OpenUri`) work without it.
- Port `8898` free on `127.0.0.1` during the one-time login.
- For reordering and removing: [Spicetify](https://spicetify.app) (tested
  with 2.46.7 on Spotify 1.3.4), and port `8899` free on `127.0.0.1`.

## Install

```sh
git clone https://github.com/Krokas/waybar-spotify.git ~/code/waybar-spotify
cd ~/code/waybar-spotify
./install.sh            # symlinks scripts/* into ~/.config/waybar/scripts
                        # and waybar-spotify into ~/.local/bin
```

The same layout is used without Waybar; only `waybar-spotify` needs to be on
your `PATH` (or bound by its full path).

`install.sh` takes another Waybar config directory as an argument, puts the
command elsewhere with `BIN_DIR=...`, and skips existing files that are not
symlinks.

Then merge the snippets by hand (without the pill, skip 1 and 2):

1. [examples/waybar-config.jsonc](examples/waybar-config.jsonc) into your Waybar
   `config`; pick the panel mode there ([Ways to use it](#ways-to-use-it)).
2. [examples/style.css](examples/style.css) into your Waybar `style.css`, and
   [examples/colors.css](examples/colors.css) next to it if you have no colours yet.
3. [examples/hyprland.lua](examples/hyprland.lua) into your Hyprland config
   (window rule for the scratchpad), plus any
   [key bindings](#commands-and-key-bindings) you want.
4. Optional: copy [examples/config.ini](examples/config.ini) to
   `~/.config/spotify-popup/config.ini` to move or resize the panel, change
   its font or hover timings ([details](#settings)).
5. With the pill: restart Waybar (`pkill waybar; waybar &`); the panel's
   process starts with it. Without: nothing to restart, the first `panel-*`
   command starts it.

If Waybar's config is not in `~/.config/waybar`, set `WAYBAR_CONFIG_DIR` in the
panel's environment (Waybar's, with the pill; your session's, without) so it
finds `colors.css` and `style.css`, and adjust the paths in the Waybar config.

### Queue and search setup (optional)

MPRIS has no queue or search, so *Next up* and the search use the Spotify
Web API:

1. Go to <https://developer.spotify.com/dashboard>, create an app, choose
   *Web API*, and add the redirect URI `http://127.0.0.1:8898/callback`.
2. Save its client ID (not secret: the login uses PKCE, there is no client secret):
   ```sh
   mkdir -p ~/.config/spotify-popup
   echo YOUR_CLIENT_ID > ~/.config/spotify-popup/client_id
   ```
3. Log in once; the browser opens to authorise read access to your playback
   state (`user-read-playback-state`, `user-read-currently-playing`) and
   adding songs to your queue (`user-modify-playback-state`):
   ```sh
   waybar-spotify login
   ```

The token refreshes itself afterwards. Until this is done the panel works
without them: Next up says how to set it up, and the search is hidden
(no magnifier).

Logged in before the search existed? Searching works with the old login, but
the *add to queue* button stays hidden (unless the Spicetify extension is
connected) until you run `waybar-spotify login` once more, to grant the new
permission.

### Remove and reorder (optional)

Spotify's Web API can add songs to the queue but not remove or move them;
the Spotify app itself can. The extension in `spicetify/` reaches that from
inside the app, through [Spicetify](https://spicetify.app):

1. Install Spicetify and apply it once (`spicetify backup apply`). It must
   support your Spotify version: after a Spotify update, run
   `spicetify update`, then `spicetify restore backup apply`.
2. `install.sh` links the extension into `~/.config/spicetify/Extensions`
   when that folder exists (or link `spicetify/waybar-spotify.js` there by
   hand). Enable it; Spotify restarts:
   ```sh
   spicetify config extensions waybar-spotify.js
   spicetify apply
   ```

With it, Next up comes from the app (no Web API delay, and it follows queue
changes made anywhere) and gets the grips and ✕ (see
[Search and Next up](#search-and-next-up)). *Add to queue* goes through the
app as well, in one step for a whole album or playlist instead of one Web API
request per song. Without the extension (or while Spotify isn't running) the
panel reads the queue from the Web API, without grips and ✕.

The extension is loaded when Spotify starts: after updating this module,
run `spicetify refresh -e` and restart Spotify to load the new version.

## Settings

Set in `~/.config/spotify-popup/config.ini` (another path: set
`SPOTIFY_POPUP_CONFIG` in the panel's environment, see above). Every key is
optional; copy [examples/config.ini](examples/config.ini) to start:

```ini
[panel]
anchor = top-left      # top-left, top-center, top-right, bottom-left, bottom-center, bottom-right
offset_x = 7           # px from the anchored side (ignored for *-center)
offset_y = 6           # px from the anchored top/bottom
width = 380            # panel width
cover_size = 112       # album cover
thumb_size = 36        # covers in Next up
queue_length = 5       # songs in Next up; 0 removes the section and its requests
search_rows = 6        # search results shown before the list scrolls
font = CaskaydiaCove Nerd Font Propo   # the panel's font; a Nerd Font (icons)

[behaviour]
hover_open_ms = 250    # resting on the pill this long opens the panel (hover)
leave_close_ms = 500   # away from pill and panel this long closes it (hover)
search_limit = 10      # search results of each kind (1 to 50)
queue_add_max = 100    # songs of an album or playlist added to the queue (1 to 1000)
```

- The file is read each time the panel opens, so a saved change shows the
  next time it opens (by hover, click or command): no restart needed. With
  hover on, the panel's process also notices a saved file within a second,
  so new hover timings apply while the panel is shut.
- Offsets are measured from the free area of the screen, as Hyprland lays out
  layer surfaces: with a bar at the top, `offset_y = 6` puts the panel 6 px
  under the bar, not 6 px from the screen edge.
- `waybar-spotify config` prints the settings in use and the file they came
  from. A bad or unknown value is reported on stderr and its default is used.
- The panel opens on the focused monitor.
- The window is sized up front for the open search and a full queue (Hyprland
  squashes a panel that resizes while open); on a short screen the search
  list gets fewer rows instead.
- With hover, opening still starts from the pill. A panel placed away from it
  stays open while the pointer travels over, for `leave_close_ms` (0.5 s).

## Customising

Most choices are [settings](#settings). Beyond those:

- Colours: `colors.css` (see [Theme](#requirements)); the pill's look and
  font: Waybar's `style.css`; the panel's CSS: `CSS` in `spotify-popup.py`.
- The pill's text length: `spotify-status.sh --max-len N` in the Waybar
  `exec` (default 35 characters; longer text is cut with "…"). Its
  `--panel` option is in [Ways to use it](#ways-to-use-it).
- Constants at the top of the files, rarely worth changing:
  `spotify-status.sh`: `SIGNAL` (5; must match `"signal"` of the buttons).
  `spotify-popup.py`: `POLL_MS`, `SEARCH_DELAY_MS`, the animation timings,
  `BRIDGE_PORT` (also `PORT` in `spicetify/waybar-spotify.js`).
  `spotify-toggle.sh`: `WS` (special workspace name) and `CLASS` (window class).

## Troubleshooting

- **Panel never opens on hover**: check that the pill runs in hover mode
  (`spotify-status.sh` without `--panel`), that `group/spotify` is first in
  `modules-left`, and that the layer namespace is `waybar` (`hyprctl layers`).
- **Panel never opens at all**: run `waybar-spotify panel-daemon` in a
  terminal (it replaces the running process) and `waybar-spotify panel-show`
  from another, to see its errors. Spotify itself has to be running. With the
  pill, restart Waybar afterwards to get its hover back.
- **Pill set to `--panel none`, but a click still opens a panel**: the
  module's `on-click` still runs `waybar-spotify panel`; point it at something
  else, such as `waybar-spotify app`.
- **Hover area too wide or too narrow**: the panel measures the pill with
  Waybar's `style.css`; it has to contain the `#spotify` / `#custom-spotify*`
  rules shown in the example.
- **"Couldn't load the queue."**: run `waybar-spotify login` again (the token
  was revoked or the app's redirect URI doesn't match).
- **No magnifier (search button)**: the search is hidden until the Web API
  is set up: `~/.config/spotify-popup/client_id` must exist and
  `waybar-spotify login` must have been run (see
  [Queue and search setup](#queue-and-search-setup-optional)). Close and open
  the panel after setting up.
- **Search results have no *add to queue* button**: the login predates the
  search (run `waybar-spotify login` once more), and the Spicetify extension
  isn't connected.
- **"Adding to the queue needs Spotify Premium"**: the Web API only lets
  Premium accounts change the queue; *play* still works.
- **Panel stays open after the pointer left**: the search is open; Escape or
  the magnifier shuts it.
- **No grips or ✕ in Next up**: the Spicetify extension isn't connected.
  Check that `spicetify config extensions` lists `waybar-spotify.js`, that
  Spicetify supports your Spotify version (`spicetify apply` reports a
  "version mismatch" otherwise: run `spicetify update`, then
  `spicetify restore backup apply`), and that port 8899 is the panel's
  (`ss -ltnp | grep 8899` should show its python). After a Spotify update
  Spicetify has to be applied again.
- **A dragged song jumps back**: Spotify refused the move (the panel then
  shows the queue as Spotify has it); running `waybar-spotify panel-daemon`
  in a terminal shows the reason.
- **No Next up**: it is hidden while paused, and when `queue_length = 0`
  (check with `waybar-spotify config`).
- **Panel closes right after a key opens it**: bind `panel-toggle` or
  `panel-show`, not `panel`; with hover on, `panel` behaves like a click and
  closes once the pointer is away from the pill and panel.
- **Settings ignored**: `waybar-spotify config` shows the file it reads and the
  values in use; warnings about bad values go to stderr, visible when running
  `waybar-spotify panel-daemon` in a terminal.
- **Nerd Font glyphs show as boxes**: the font isn't installed, or `font` in
  the [settings](#settings) (panel) or the `font-family` in `style.css` (pill)
  names a font without the icons.

## License

[MIT](LICENSE): use, copy, modify and distribute it for any purpose, including
commercially. The software comes without any warranty, and the author is not
liable for any damage arising from its use.
