-- Add to your Hyprland Lua config (e.g. ~/.config/hypr/hyprland.lua).

-- Spotify always opens hidden on its own scratchpad (special workspace);
-- `waybar-spotify app` shows and hides it.
hl.window_rule({
    name  = "spotify-scratchpad",
    match = { class = "^(Spotify)$" },

    workspace = "special:spotify silent",
})

-- Key bindings: none are set by this module. Bind the commands you want
-- (`waybar-spotify help` lists them) to keys of your choosing, e.g.:
--
-- local spotify = os.getenv("HOME") .. "/.local/bin/waybar-spotify"
-- hl.bind("<mods> + <key>", hl.dsp.exec_cmd(spotify .. " app"))
-- hl.bind("<mods> + <key>", hl.dsp.exec_cmd(spotify .. " panel-toggle"))
-- hl.bind("<mods> + <key>", hl.dsp.exec_cmd(spotify .. " play-pause"))
-- hl.bind("<mods> + <key>", hl.dsp.exec_cmd(spotify .. " next"))
-- hl.bind("<mods> + <key>", hl.dsp.exec_cmd(spotify .. " previous"))

-- Optional: have Spotify already running (hidden) after login
-- hl.on("hyprland.start", function() hl.exec_cmd("spotify") end)
