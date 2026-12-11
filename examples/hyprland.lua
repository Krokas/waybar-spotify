-- Add to your Hyprland Lua config (e.g. ~/.config/hypr/hyprland.lua).

-- Spotify always opens hidden on its own scratchpad (special workspace);
-- spotify-toggle.sh shows and hides it.
hl.window_rule({
    name  = "spotify-scratchpad",
    match = { class = "^(Spotify)$" },

    workspace = "special:spotify silent",
})

-- Same toggle as a right click on the waybar module
local waybarScripts = os.getenv("HOME") .. "/.config/waybar/scripts"
hl.bind("SUPER + D", hl.dsp.exec_cmd(waybarScripts .. "/spotify-toggle.sh"))

-- Optional: have Spotify already running (hidden) after login
-- hl.on("hyprland.start", function() hl.exec_cmd("spotify") end)
