#!/usr/bin/env python3
"""Drop-down Spotify panel (works with or without the waybar pill).

Shows the current track with its cover, a seek bar, transport buttons and,
if the Spotify Web API is set up, the next few songs in the queue and a
search (songs, albums, artists) to play them or add them to the queue.
With the Spicetify extension (spicetify/waybar-spotify.js) connected, songs
in Next up can be dragged to a new place or removed.

Runs as a background process. Commands reach it over a socket in
$XDG_RUNTIME_DIR (`waybar-spotify panel-show|panel-hide|panel-toggle|panel`,
which start it if needed). With --hover (how the pill's spotify-status.sh
starts it) it also polls the pointer through Hyprland's socket: resting on
the pill opens the panel, leaving both pill and panel closes it.

Queue and search setup (once):
  1. https://developer.spotify.com/dashboard -> Create app, Web API,
     redirect URI  http://127.0.0.1:8898/callback
  2. echo <client id> > ~/.config/spotify-popup/client_id
  3. waybar-spotify login   (or spotify-popup.py --login; opens the browser)

Settings (position, size, font, hover timings, limits):
~/.config/spotify-popup/config.ini, see DEFAULTS below and the README.
"""

import base64
import cairo
import hashlib
import json
import math
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PLAYER = "spotify"
SPINNER_H = 44       # space the queue takes while loading
EXPAND_MS = 260      # blank space growing/shrinking to fit the list
FADE_IN_MS = 220
FADE_OUT_MS = 140
QUEUE_RETRIES = 6       # API still on the previous song: ask again...
QUEUE_RETRY_MS = 700    # ...this often
SEARCH_DELAY_MS = 150   # typing pause before a search is sent (on top of
                        # the entry's own 150 ms)
REVEAL_MS = 180         # search section sliding open / shut
EDIT_SETTLE_MS = 1500   # after a reorder/remove: re-read the queue if the
                        # client hasn't said it changed by then

HOME = Path.home()
# Waybar's config dir: colors.css and style.css are read from here.
WAYBAR = Path(os.environ.get("WAYBAR_CONFIG_DIR", HOME / ".config/waybar"))
# The other scripts of this module sit next to this one.
SCRIPTS = Path(__file__).resolve().parent
CONF_DIR = HOME / ".config/spotify-popup"
STATE_DIR = HOME / ".local/state/spotify-popup"
CACHE_DIR = HOME / ".cache/spotify-popup"
TOKEN_FILE = STATE_DIR / "token.json"
CONFIG_FILE = Path(os.environ.get("SPOTIFY_POPUP_CONFIG", CONF_DIR / "config.ini"))
PID_FILE = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "spotify-popup.pid"

# --------------------------------------------------------------------------
# Settings: CONFIG_FILE, re-read when the panel opens and, for the hover
# timings, when the file changes (Daemon._watch_config)
# --------------------------------------------------------------------------

DEFAULTS = {
    "panel": {
        # Where: "top-left", "top-center", "top-right", "bottom-left", ...
        "anchor": "top-left",
        # Distance from the anchored edges, in px. The compositor measures
        # them from the free area, i.e. from the bar's edge, not the screen's.
        "offset_x": 7,
        "offset_y": 6,
        # Size
        "width": 380,          # panel width
        "cover_size": 112,     # album cover
        "thumb_size": 36,      # covers in Next up
        "queue_length": 5,     # songs in Next up (0 hides the section)
        "search_rows": 6,      # search results shown before the list scrolls
        # Text font (a Nerd Font: the icons come from it)
        "font": "CaskaydiaCove Nerd Font Propo",
    },
    "behaviour": {
        "hover_open_ms": 250,  # resting on the pill this long opens the panel
        "leave_close_ms": 500, # away from pill and panel this long closes it
        "search_limit": 10,    # search results of each kind
        "queue_add_max": 100,  # songs of an album or playlist added to the queue
    },
}
INT_LIMITS = {"offset_x": (-10000, 10000), "offset_y": (-10000, 10000),
              "width": (240, 2000), "cover_size": (32, 600),
              "thumb_size": (16, 200), "queue_length": (0, 20),
              "search_rows": (2, 20), "hover_open_ms": (0, 10000),
              "leave_close_ms": (0, 60000), "search_limit": (1, 50),
              "queue_add_max": (1, 1000)}
SECTION_OF = {k: sec for sec, keys in DEFAULTS.items() for k in keys}
VERTICAL = ("top", "bottom")
HORIZONTAL = ("left", "center", "right")
CFG = {k: v for keys in DEFAULTS.values() for k, v in keys.items()}


def _parse(key, value):
    """The setting's value, or None if it isn't a valid one."""
    value = value.strip()
    if key == "anchor":
        v, _, h = value.lower().partition("-")
        return f"{v}-{h}" if v in VERTICAL and h in HORIZONTAL else None
    if key == "font":
        # Goes into CSS between quotes: no characters that could escape them.
        value = value.strip("'\"")
        return value if value and not any(c in value for c in '"\\;{}\n') else None
    try:
        n = int(value)
    except ValueError:
        return None
    lo, hi = INT_LIMITS[key]
    return n if lo <= n <= hi else None


def load_settings():
    """Read CONFIG_FILE into CFG; bad or missing values keep the default."""
    import configparser
    cfg = {k: v for keys in DEFAULTS.values() for k, v in keys.items()}
    # Comments may also follow a value ("width = 400  # px"), as in the README.
    parser = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
    try:
        parser.read(CONFIG_FILE)
    except configparser.Error as e:
        print(f"spotify-popup: {CONFIG_FILE}: {e}", file=sys.stderr)
    for name in parser.sections():
        if name not in DEFAULTS:
            print(f"spotify-popup: unknown section [{name}]", file=sys.stderr)
            continue
        for key, value in parser[name].items():
            if key not in SECTION_OF:
                print(f"spotify-popup: unknown setting {key!r}", file=sys.stderr)
                continue
            if SECTION_OF[key] != name:
                print(f"spotify-popup: {key} belongs in [{SECTION_OF[key]}], "
                      f"not [{name}]", file=sys.stderr)
                continue
            parsed = _parse(key, value)
            if parsed is None:
                print(f"spotify-popup: bad value {key} = {value!r}, using "
                      f"{cfg[key]!r}", file=sys.stderr)
            else:
                cfg[key] = parsed
    CFG.clear()
    CFG.update(cfg)
    return cfg


REDIRECT = "http://127.0.0.1:8898/callback"
# Reading the queue, and adding to it from the search.
SCOPES = ("user-read-playback-state user-read-currently-playing "
          "user-modify-playback-state")


# --------------------------------------------------------------------------
# Spotify Web API (queue and search; MPRIS has neither)
# --------------------------------------------------------------------------

def client_id():
    try:
        return (CONF_DIR / "client_id").read_text().split()[0]
    except (OSError, IndexError):
        return None


def _post_token(data):
    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=urllib.parse.urlencode(data).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        tok = json.load(r)
    old = {}
    if TOKEN_FILE.exists():
        old = json.loads(TOKEN_FILE.read_text())
    tok.setdefault("refresh_token", old.get("refresh_token"))
    tok["expires_at"] = time.time() + tok.get("expires_in", 3600) - 60
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(tok))
    TOKEN_FILE.chmod(0o600)
    return tok


def login():
    cid = client_id()
    if not cid:
        sys.exit(f"Put your Spotify app's client ID in {CONF_DIR}/client_id first.")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "client_id": cid, "response_type": "code", "redirect_uri": REDIRECT,
        "code_challenge_method": "S256", "code_challenge": challenge,
        "scope": SCOPES, "state": state,
    })
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ok = q.get("state", [None])[0] == state and "code" in q
            if ok:
                result["code"] = q["code"][0]
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("Done, you can close this tab." if ok
                              else "Authorisation failed.").encode())

        def log_message(self, *a):
            pass

    port = urllib.parse.urlparse(REDIRECT).port
    srv = HTTPServer(("127.0.0.1", port), Handler)
    print("Opening the browser to authorise…\n" + url)
    webbrowser.open(url)
    while "code" not in result:
        srv.handle_request()
    _post_token({
        "grant_type": "authorization_code", "code": result["code"],
        "redirect_uri": REDIRECT, "client_id": cid, "code_verifier": verifier,
    })
    print(f"Logged in; token saved to {TOKEN_FILE}")


def access_token():
    cid = client_id()
    if not cid or not TOKEN_FILE.exists():
        return None
    tok = json.loads(TOKEN_FILE.read_text())
    if time.time() < tok.get("expires_at", 0):
        return tok["access_token"]
    if not tok.get("refresh_token"):
        return None
    return _post_token({"grant_type": "refresh_token",
                        "refresh_token": tok["refresh_token"],
                        "client_id": cid})["access_token"]


def track_key(uri_or_path):
    """Bare id from a Spotify URI (spotify:track:ID) or MPRIS trackid
    (/com/spotify/track/ID), so the two can be compared."""
    return (uri_or_path or "").replace(":", "/").rsplit("/", 1)[-1]


def fetch_queue():
    """{"current": id of the song Spotify's API says is playing,
    "items": [dicts: title, artist, duration, thumb]}, or None if not set up."""
    token = access_token()
    if not token:
        return None
    req = urllib.request.Request("https://api.spotify.com/v1/me/player/queue",
                                 headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.load(r) if r.status == 200 else {}
    out = []
    for item in (data.get("queue") or [])[:CFG["queue_length"]]:
        artists = item_artists(item)
        if item.get("type") == "episode":
            images = item.get("images") or []
        else:
            images = (item.get("album") or {}).get("images") or []
        out.append({
            "title": item.get("name", ""),
            "artist": ", ".join(n for n, _ in artists),
            "artists": artists,
            "album_uri": item_album_uri(item),
            "duration": item.get("duration_ms", 0) // 1000,
            "thumb": images[-1]["url"] if images else None,
        })
    playing = data.get("currently_playing") or {}
    return {"current": track_key(playing.get("uri")), "items": out,
            "artists": item_artists(playing),
            "album_uri": item_album_uri(playing)}


def item_album_uri(item):
    """The track's album; for a podcast episode, its show."""
    if item.get("type") == "episode":
        return (item.get("show") or {}).get("uri")
    return (item.get("album") or {}).get("uri")


def item_artists(item):
    """[(name, spotify uri)] for a track; a podcast episode gets its show."""
    if item.get("type") == "episode":
        show = item.get("show") or {}
        return [(show.get("name", ""), show.get("uri"))]
    return [(a.get("name", ""), a.get("uri")) for a in item.get("artists") or []]


def search_uri(name):
    return "spotify:search:" + urllib.parse.quote(name)


def artist_markup(artists):
    """Each artist a link; clicking opens it in Spotify (see Popup._open_uri)."""
    return ", ".join(
        f'<a href="{GLib.markup_escape_text(uri or search_uri(name))}">'
        f'<span underline="none">{GLib.markup_escape_text(name)}</span></a>'
        for name, uri in artists if name)


def cached_image(url):
    if not url:
        return None
    if url.startswith("file://"):
        return urllib.parse.unquote(url[7:])
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / hashlib.sha1(url.encode()).hexdigest()
    if not path.exists():
        tmp = path.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=10) as r:
            tmp.write_bytes(r.read())
        tmp.rename(path)
    return str(path)


class ApiError(Exception):
    """A Web API failure, worded for the panel."""


def api(method, path, params=None):
    """Call the Web API; the decoded JSON answer ({} when it has no body)."""
    token = access_token()
    if not token:
        raise ApiError("Search needs the Spotify Web API: see \"Queue and "
                       "search setup\" in the README, then run "
                       "waybar-spotify login.")
    url = "https://api.spotify.com/v1/" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, method=method,
                                 data=None if method == "GET" else b"",
                                 headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get("error") or {}
        except ValueError:
            err = {}
        reason = err.get("reason") if isinstance(err, dict) else None
        if reason == "PREMIUM_REQUIRED":
            raise ApiError("Adding to the queue needs Spotify Premium.") from e
        if reason == "NO_ACTIVE_DEVICE" or e.code == 404 and method != "GET":
            raise ApiError("No active Spotify device: start playing first.") from e
        if e.code == 429:
            raise ApiError("Spotify is rate limiting: try again in a moment.") from e
        msg = err.get("message") if isinstance(err, dict) else None
        raise ApiError(f"Spotify said: {msg or e.reason} ({e.code}).") from e
    except OSError as e:
        raise ApiError("Couldn't reach Spotify.") from e
    try:
        return json.loads(body) if body else {}
    except ValueError:
        return {}  # some write endpoints answer 200 with a non-JSON body


def smallest_image(images):
    return images[-1]["url"] if images else None  # Spotify lists them largest first


def fetch_search(query):
    """{"track": [...], "album": [...], "artist": [...]}, each item a dict:
    title, artists [(name, uri)], album (name, uri: songs), sub (plain text
    after the artists: albums, artists), uri,
    page (what the cover opens), duration (songs), thumb."""
    data = api("GET", "search", {"q": query, "type": "track,album,artist,playlist",
                                 "limit": CFG["search_limit"]})
    out = {"track": [], "album": [], "artist": [], "playlist": []}
    for it in (data.get("tracks") or {}).get("items") or []:
        if not it:
            continue
        album = it.get("album") or {}
        out["track"].append({
            "title": it.get("name", ""), "artists": item_artists(it),
            "album": (album.get("name", ""), album.get("uri")),
            "uri": it.get("uri"),
            "page": album.get("uri") or it.get("uri"),
            "duration": it.get("duration_ms", 0) // 1000,
            "thumb": smallest_image(album.get("images") or [])})
    for it in (data.get("albums") or {}).get("items") or []:
        if not it:
            continue
        year = (it.get("release_date") or "")[:4]
        kind = (it.get("album_type") or "album").capitalize()
        out["album"].append({
            "title": it.get("name", ""), "artists": item_artists(it),
            "sub": " \u00b7 ".join(x for x in (kind, year) if x),
            "uri": it.get("uri"), "page": it.get("uri"),
            "thumb": smallest_image(it.get("images") or [])})
    for it in (data.get("artists") or {}).get("items") or []:
        if not it:
            continue
        genres = ", ".join((it.get("genres") or [])[:2])
        out["artist"].append({
            "title": it.get("name", ""), "artists": [],
            "sub": genres or "Artist", "uri": it.get("uri"), "page": it.get("uri"),
            "thumb": smallest_image(it.get("images") or [])})
    for it in (data.get("playlists") or {}).get("items") or []:
        if not it:
            continue  # the API lists unavailable playlists as null
        owner = it.get("owner") or {}
        count = ((it.get("items") or it.get("tracks") or {}).get("total"))
        out["playlist"].append({
            "title": it.get("name", ""),
            # The owner links to their profile, as artists link to theirs.
            "artists": [(owner.get("display_name") or owner.get("id") or "", owner.get("uri"))],
            "sub": f"{count} songs" if count is not None else "Playlist",
            "uri": it.get("uri"), "page": it.get("uri"),
            "thumb": smallest_image(it.get("images") or [])})
    return out


def search_available():
    """Search needs the Web API set up: a client ID and a login. Without
    them the panel shows no search at all (button, section, room for it)."""
    return bool(client_id()) and TOKEN_FILE.exists()


def can_modify_playback():
    """Was the token granted the scope to add to the queue? Tokens from
    before the search existed were not."""
    try:
        scope = json.loads(TOKEN_FILE.read_text()).get("scope")
    except (OSError, ValueError):
        return True  # let the API answer
    return scope is None or "user-modify-playback-state" in scope.split()


def add_to_queue(uri, bridge=None):
    """Queue a song, or the songs of an album or playlist (the first
    queue_add_max), in order. Returns (songs added, songs it has)."""
    _, kind, ident = (uri.split(":") + ["", ""])[:3]  # spotify:album:ID
    if kind in ("album", "playlist"):
        # Playlist entries wrap the song ("item"; formerly "track").
        if kind == "album":
            path, pick = f"albums/{ident}/tracks", lambda e: e
        else:
            path, pick = f"playlists/{ident}/items", lambda e: e.get("item") or e.get("track")
        uris, total, params = [], 0, {"limit": 50}
        while path and len(uris) < CFG["queue_add_max"]:
            page = api("GET", path, params)
            total = page.get("total") or total
            for e in page.get("items") or []:
                t = pick(e) if e else None
                if t and t.get("uri") and not t.get("is_local") and not e.get("is_local"):
                    uris.append(t["uri"])
            nxt = page.get("next")
            path = nxt.split("/v1/", 1)[1] if nxt else None
            params = None  # the next link carries them
        uris = uris[:CFG["queue_add_max"]]
    else:
        uris, total = [uri], 1
    # The Spotify app takes them all in one go; the Web API one at a time.
    if bridge and bridge.connected:
        try:
            bridge.call("add", {"uris": uris})
            return len(uris), max(total, len(uris))
        except ApiError as e:  # an older extension, say: use the Web API
            print(f"spotify-popup: bridge add: {e}", file=sys.stderr)
    if not can_modify_playback():
        raise ApiError("Adding to the queue needs a new login: run "
                       "waybar-spotify login, then try again.")
    for u in uris:
        api("POST", "me/player/queue", {"uri": u})
    return len(uris), max(total, len(uris))


if len(sys.argv) > 1 and sys.argv[1] == "--login":
    login()
    sys.exit(0)

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
CONTROL_SOCK = RUNTIME / "spotify-popup.sock"
COMMANDS = ("show", "hide", "toggle", "click")


def send(cmd):
    """Hand cmd to the running panel process. False if none is running."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        try:
            s.sendto(cmd.encode(), str(CONTROL_SOCK))
            return True
        except (FileNotFoundError, ConnectionRefusedError):
            return False


if len(sys.argv) > 2 and sys.argv[1] == "--send":
    if sys.argv[2] not in COMMANDS:
        sys.exit(f"--send: one of {', '.join(COMMANDS)}")
    sys.exit(0 if send(sys.argv[2]) else 3)

if len(sys.argv) > 1 and sys.argv[1] == "--print-config":
    print(f"# {CONFIG_FILE}" + ("" if CONFIG_FILE.exists() else " (not there: defaults)"))
    cfg = load_settings()
    for name, keys in DEFAULTS.items():
        print(f"\n[{name}]")
        for k in keys:
            print(f"{k} = {cfg[k]}")
    sys.exit(0)


# --------------------------------------------------------------------------
# The popup
# --------------------------------------------------------------------------

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Playerctl", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell, Pango, Playerctl  # noqa: E402

CSS = b"""
* { font-size: 13px; }  /* the family comes from the font setting (apply_font) */
window { background: transparent; }
#panel {
  background-color: alpha(@base, 0.95);
  border: 1px solid alpha(@accent, 0.45);
  border-radius: 10px;
  padding: 14px;
  color: @text;
}
#title  { font-size: 15px; font-weight: bold; color: @text; }
#artist { color: @accent; }
/* Artist names are links (underline is turned off in artist_markup) */
label link, label link:visited { color: @accent; }
label link:hover { color: @text; }
.q-artist link, .q-artist link:visited { color: @subtext; }
.q-artist link:hover { color: @accent; }
.q-title link, .q-title link:visited { color: @text; }
.q-title link:hover { color: @accent; }
#album  { color: @subtext; font-style: italic; }
.time   { color: @overlay0; font-size: 11px; }
#controls button {
  background: transparent; border: none; box-shadow: none;
  color: @accent; font-size: 18px; padding: 2px 12px; border-radius: 8px;
}
#controls button:hover { background: alpha(@accent, 0.15); color: @text; }
#controls button label { font-size: 18px; }
#controls #playpause label { font-size: 22px; }
#open-app {
  background: transparent; border: none; box-shadow: none;
  color: @overlay0; font-size: 26px; padding: 4px 8px; border-radius: 8px;
}
#open-app label { font-size: 30px; }
#open-app:hover { color: @accent; }
#progress { margin-top: 6px; }
#progress scale { padding: 0; margin: 0; min-height: 10px; }
#progress .time { margin-top: -2px; }
scale trough { min-height: 4px; border-radius: 2px; background: @surface0; border: none; }
scale highlight { background: @accent; border-radius: 2px; border: none; }
scale slider { min-width: 10px; min-height: 10px; margin: -4px; border-radius: 5px;
               background: @accent; border: none; box-shadow: none; }
#heading { color: @subtext; font-size: 13px; font-weight: bold; }
#heading.hover { color: @accent; }
#heading-row { margin-top: 6px; }
#heading-row spinner { color: @accent; }
#sep { background: alpha(@accent, 0.2); min-height: 1px; margin: 4px 0; }
.q-title  { color: @text; }
.q-artist { color: @subtext; font-size: 11px; }
.q-num    { color: @overlay0; font-size: 11px; min-width: 14px; }
.q-row { border-radius: 6px; padding: 0 8px 0 0; }
.q-row.hover { background-color: alpha(@accent, 0.08); }
.q-play {
  background: transparent; border: none; box-shadow: none; outline: none;
  padding: 0 2px; min-height: 0; min-width: 0; color: @accent;
}
.q-play label { font-size: 13px; }
.q-play:hover { color: @text; }
#hint { color: @overlay0; font-size: 11px; }
#queue, #queue viewport { background: transparent; border: none; box-shadow: none; }
#queue spinner { color: @accent; }
/* Search: toggled by the button at the end of the transport row */
#controls #search-btn { color: @overlay0; padding: 2px 8px; }
#controls #search-btn label { font-size: 15px; }
#controls #search-btn:hover, #controls #search-btn.active { color: @accent; }
#controls #search-btn.active { background: alpha(@accent, 0.15); }
#search { margin-top: 8px; }
#search-entry {
  background: alpha(@surface0, 0.7); color: @text; caret-color: @accent;
  border: 1px solid alpha(@accent, 0.2); border-radius: 8px;
  box-shadow: none; padding: 2px 8px; min-height: 28px;
}
#search-entry:focus { border-color: alpha(@accent, 0.6); }
#search-entry image { color: @overlay0; }
#search-entry selection { background: alpha(@accent, 0.35); color: @text; }
.s-tab {
  background: transparent; border: none; box-shadow: none; outline: none;
  color: @subtext; padding: 1px 10px; min-height: 0; border-radius: 8px;
}
.s-tab label { font-size: 12px; }
.s-tab:hover { color: @accent; }
.s-tab.active { background: alpha(@accent, 0.15); color: @accent; }
#results, #results viewport { background: transparent; border: none; box-shadow: none; }
#results scrollbar { background: transparent; border: none; }
#results scrollbar slider { background: alpha(@accent, 0.35); min-width: 4px; border: none; }
.q-play.done { color: @accent; }
/* Next up with the Spicetify bridge: grip on the number, x on the time */
.q-grip   { color: @accent; font-size: 20px; min-width: 14px; }
.q-remove { color: @red; font-size: 12px; }
/* Solid, so the rows it passes over don't show through */
.q-row.dragging { background-color: mix(@base, @accent, 0.16);
                  box-shadow: 0 3px 10px alpha(black, 0.45); }
"""

FALLBACK_COLORS = b"""
@define-color accent #b4befe; @define-color base #1e1e2e; @define-color surface0 #313244;
@define-color overlay0 #6c7086; @define-color text #cdd6f4; @define-color subtext #a6adc8;
"""
# Optional names: defined here first, so a colors.css without them still
# works and one with them wins (a later definition replaces an earlier one).
OPTIONAL_COLORS = b"""
@define-color red #f38ba8;
"""


def fmt_time(sec):
    sec = max(0, int(sec))
    return f"{sec // 60}:{sec % 60:02d}"


def rounded_pixbuf_area(size, radius):
    """A widget that paints a pixbuf with rounded corners. A plain Box, not
    a DrawingArea: windowless widgets are painted in their container's
    order, which lets a dragged row in Next up pass over the others."""
    area = Gtk.Box()
    area.set_size_request(size, size)
    area.pixbuf = None

    def draw(widget, cr):
        r = radius
        cr.new_sub_path()
        cr.arc(size - r, r, r, -1.5708, 0)
        cr.arc(size - r, size - r, r, 0, 1.5708)
        cr.arc(r, size - r, r, 1.5708, 3.1416)
        cr.arc(r, r, r, 3.1416, 4.7124)
        cr.close_path()
        cr.clip()
        if widget.pixbuf:
            Gdk.cairo_set_source_pixbuf(cr, widget.pixbuf, 0, 0)
        else:
            cr.set_source_rgba(0.19, 0.2, 0.27, 1)
        cr.paint()
        if getattr(widget, "hover", False):
            cr.set_source_rgba(1, 1, 1, 0.12)  # clickable: light up a little
            cr.paint()

    area.connect("draw", draw)
    return area


def clickable(widget, on_click):
    """Wrap widget in an EventBox: hand cursor, widget.hover while the
    pointer is over it (drawn by rounded_pixbuf_area), on_click on release."""
    box = Gtk.EventBox()
    box.set_visible_window(False)  # input only: see rounded_pixbuf_area
    box.add(widget)

    def hover(_b, ev, inside):
        if not inside and ev.detail == Gdk.NotifyType.INFERIOR:
            return
        widget.hover = inside
        widget.queue_draw()
        set_cursor(box, "pointer" if inside else None)

    box.connect("enter-notify-event", hover, True)
    box.connect("leave-notify-event", hover, False)
    box.connect("button-release-event",
                lambda _b, ev: ev.button == 1 and on_click())
    return box


def set_cursor(widget, name):
    """Cursor over a windowless widget: its window is its parent's, so the
    cursor is set while the pointer is on it and taken back on leaving."""
    win = widget.get_window()
    if win:
        win.set_cursor(Gdk.Cursor.new_from_name(widget.get_display(), name)
                       if name else None)


class SlideList(Gtk.Fixed):
    """Rows stacked like a vertical Box, but placed by hand so that they
    glide: a dragged row follows the pointer, the others slide to their new
    places (also up into a removed row's). The dragged row is painted last,
    over the rest."""

    TAU_MS = 55  # how quickly rows close in on their place (time constant)

    def __init__(self, width, spacing):
        super().__init__()
        self.width, self.spacing = width, spacing
        self.rows = []  # in their order, which a drag changes
        self.pitch = 1
        self.dragged = None
        self.dragging = False
        self.last_frame = None

    def add_row(self, row):
        row.set_size_request(self.width, -1)
        row.show_all()
        h = row.get_preferred_height_for_width(self.width)[1]
        self.pitch = max(self.pitch, h + self.spacing)
        self.rows.append(row)
        row.cur_y = (len(self.rows) - 1) * self.pitch
        self.put(row, 0, row.cur_y)
        for i, r in enumerate(self.rows):  # a taller row spaces all out
            r.cur_y = i * self.pitch
            self.move(r, 0, r.cur_y)

    def index(self, row):
        return self.rows.index(row)

    def remove_row(self, row):
        self.rows.remove(row)
        if row is self.dragged:
            self.dragged = None
        row.destroy()
        self._animate()

    def drag_begin(self, row, y_root):
        self.dragged, self.dragging = row, True
        self.grab = (row.cur_y, y_root)

    def drag_motion(self, y_root):
        """Move the dragged row with the pointer; True if its place changed."""
        row = self.dragged
        y0, p0 = self.grab
        y = max(0, min((len(self.rows) - 1) * self.pitch, y0 + y_root - p0))
        row.cur_y = y
        self.move(row, 0, round(y))
        to = round(y / self.pitch)
        if to == self.rows.index(row):
            return False
        self.rows.remove(row)
        self.rows.insert(to, row)
        self._animate()
        return True

    def drag_end(self):
        self.dragging = False
        self._animate()  # the dragged row settles into its place too

    def _animate(self):
        if not getattr(self, "ticking", False):
            self.ticking = True
            self.last_frame = None
            self.add_tick_callback(self._tick)

    def _tick(self, _w, clock):
        now = clock.get_frame_time() / 1000
        dt = 16 if self.last_frame is None else max(1, now - self.last_frame)
        self.last_frame = now
        k = 1 - math.exp(-dt / self.TAU_MS)
        moving = False
        for i, row in enumerate(self.rows):
            if row is self.dragged and self.dragging:
                continue  # with the pointer
            target = i * self.pitch
            d = target - row.cur_y
            if abs(d) < 0.5:
                row.cur_y = target
            else:
                row.cur_y += d * k
                moving = True
            self.move(row, 0, round(row.cur_y))
        if not moving:
            self.ticking = False
            if not self.dragging:
                self.dragged = None
            return False
        return True

    def do_draw(self, cr):
        top = self.dragged
        for row in self.rows:
            if row is not top:
                self.propagate_draw(row, cr)
        if top is not None and top.get_parent() is self:
            self.propagate_draw(top, cr)
        return False


def load_scaled(path, size):
    pb = GdkPixbuf.Pixbuf.new_from_file(path)
    w, h = pb.get_width(), pb.get_height()
    s = size / min(w, h)
    pb = pb.scale_simple(max(size, round(w * s)), max(size, round(h * s)),
                         GdkPixbuf.InterpType.BILINEAR)
    return pb.new_subpixbuf((pb.get_width() - size) // 2,
                            (pb.get_height() - size) // 2, size, size)


def ease_out(t):
    return 1 - (1 - t) ** 3


def with_thumbs(items):
    """Download the queue's covers too, so the list appears complete."""
    for it in items or []:
        try:
            it["thumb_path"] = cached_image(it["thumb"])
        except Exception as e:
            print(f"spotify-popup: {e}", file=sys.stderr)
            it["thumb_path"] = None
    return items


def in_thread(fn, done):
    """Run fn() off the main loop, then done(result_or_None) on it."""
    def work():
        try:
            res = fn()
        except Exception as e:  # network, API, image decode...
            print(f"spotify-popup: {e}", file=sys.stderr)
            res = None
        GLib.idle_add(done, res)
    threading.Thread(target=work, daemon=True).start()


def api_thread(fn, done):
    """As in_thread, but done(result, error message or None)."""
    def wrapped():
        try:
            return fn(), None
        except ApiError as e:
            return None, str(e)
    in_thread(wrapped, lambda r: done(*(r or (None, "Something went wrong."))))


def available_height():
    """Height Hyprland leaves for layer surfaces on the focused monitor, in
    logical px, or None if it can't be asked."""
    try:
        mon = next(m for m in hypr("j/monitors") if m.get("focused"))
    except Exception:  # not Hyprland, socket hiccup...
        return None
    h = mon["height"] if mon.get("transform", 0) % 2 == 0 else mon["width"]
    reserved = mon.get("reserved") or [0, 0, 0, 0]  # left, top, right, bottom
    return int(h / (mon.get("scale") or 1)) - reserved[1] - reserved[3]


# --------------------------------------------------------------------------
# Bridge to the Spotify client (spicetify/waybar-spotify.js)
# --------------------------------------------------------------------------

BRIDGE_PORT = 8899
# Browsers always send their page's origin: only Spotify's own UI may connect,
# not a web page that happens to know the port.
BRIDGE_ORIGINS = ("https://xpui.app.spotify.com",)
BRIDGE_TIMEOUT_MS = 4000
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # RFC 6455


def fetch_queue_bridge(bridge):
    """As fetch_queue, from the Spotify client itself: up to date at once,
    and each item has the uid that removing or moving it needs."""
    data = bridge.call("queue", {"limit": CFG["queue_length"]})
    items = []
    for it in data.get("items") or []:
        artists = [tuple(a) for a in it.get("artists") or []]
        items.append({
            "title": it.get("title", ""), "artist": ", ".join(n for n, _ in artists),
            "artists": artists, "album_uri": it.get("album_uri"),
            "duration": it.get("duration", 0), "thumb": it.get("thumb"),
            "uri": it.get("uri"), "uid": it.get("uid")})
    cur = data.get("current") or {}
    return {"current": track_key(cur.get("uri")), "items": items,
            "artists": [tuple(a) for a in cur.get("artists") or []],
            "album_uri": cur.get("album_uri")}


class Bridge:
    """Minimal WebSocket server for the Spicetify extension, which can read
    the queue and remove or reorder songs in it (the Web API can't). One
    client at a time; requests are answered on the GTK main loop."""

    def __init__(self, on_event):
        self.on_event = on_event  # on_event(name), on the main loop
        self.conn = None
        self.lock = threading.Lock()
        self.pending = {}
        self.next_id = 0
        try:
            self.srv = socket.create_server(("127.0.0.1", BRIDGE_PORT))
        except OSError as e:
            print(f"spotify-popup: bridge port {BRIDGE_PORT}: {e}", file=sys.stderr)
            return
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def connected(self):
        return self.conn is not None

    def request(self, op, args, done):
        """done(data, error) on the main loop; error is a message or None."""
        conn = self.conn
        if conn is None:
            done(None, "The Spotify bridge isn't connected.")
            return
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            self.pending[rid] = done
        try:
            self._send(conn, json.dumps({"id": rid, "op": op, "args": args}))
        except OSError:
            self._finish(rid, None, "The Spotify bridge isn't connected.")
            return
        GLib.timeout_add(BRIDGE_TIMEOUT_MS, lambda: self._finish(
            rid, None, "Spotify didn't answer.") and False)

    def call(self, op, args):
        """request() for worker threads: blocks, returns the data or raises
        ApiError. Never call it on the main loop (the answer arrives there)."""
        got = threading.Event()
        box = {}

        def done(data, err):
            box["r"] = (data, err)
            got.set()
        GLib.idle_add(lambda: self.request(op, args, done) and False)
        if not got.wait(BRIDGE_TIMEOUT_MS / 1000 + 1):
            raise ApiError("Spotify didn't answer.")
        data, err = box["r"]
        if err:
            raise ApiError(err)
        return data

    def _finish(self, rid, data, err):
        with self.lock:
            done = self.pending.pop(rid, None)
        if done:
            done(data, err)
        return False

    # ---- socket side (threads) ---------------------------------------------

    def _accept(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            if not self._handshake(conn):
                conn.close()
                return
        except OSError:
            conn.close()
            return
        old, self.conn = self.conn, conn  # a reloaded client replaces the old
        if old:
            try:
                old.close()
            except OSError:
                pass
        try:
            while True:
                msg = self._read(conn)
                if msg is None:
                    break
                try:
                    msg = json.loads(msg)
                except ValueError:
                    continue
                if "id" in msg:
                    GLib.idle_add(self._finish, msg["id"], msg.get("data"), msg.get("error"))
                elif msg.get("event"):
                    GLib.idle_add(lambda e=msg["event"]: self.on_event(e) and False)
        except OSError:
            pass
        finally:
            if self.conn is conn:
                self.conn = None
                GLib.idle_add(lambda: self.on_event("disconnected") and False)
            conn.close()

    @staticmethod
    def _handshake(conn):
        conn.settimeout(5)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk or len(data) > 16384:
                return False
            data += chunk
        conn.settimeout(None)
        lines = data.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
        headers = {}
        for line in lines[1:]:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
        key = headers.get("sec-websocket-key")
        if (not lines[0].startswith("GET ") or not key
                or headers.get("origin") not in BRIDGE_ORIGINS):
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return False
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                      "Connection: Upgrade\r\nSec-WebSocket-Accept: "
                      f"{accept}\r\n\r\n").encode())
        return True

    @staticmethod
    def _recv_exact(conn, n):
        buf = b""
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise OSError("closed")
            buf += chunk
        return buf

    def _read(self, conn):
        """One text message (fragments joined); None when the client closes."""
        parts = []
        while True:
            b0, b1 = self._recv_exact(conn, 2)
            opcode, n = b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = int.from_bytes(self._recv_exact(conn, 2), "big")
            elif n == 127:
                n = int.from_bytes(self._recv_exact(conn, 8), "big")
            if n > 8 << 20:
                return None  # far beyond anything the extension sends
            mask = self._recv_exact(conn, 4) if b1 & 0x80 else b"\0\0\0\0"
            payload = bytes(c ^ mask[i % 4] for i, c in enumerate(self._recv_exact(conn, n)))
            if opcode == 0x8:  # close
                return None
            if opcode == 0x9:  # ping
                self._send(conn, payload, 0xA)
                continue
            if opcode in (0x0, 0x1):
                parts.append(payload)
                if b0 & 0x80:  # final fragment
                    return b"".join(parts).decode("utf-8", "replace")

    def _send(self, conn, data, opcode=0x1):
        payload = data.encode() if isinstance(data, str) else data
        n = len(payload)
        if n < 126:
            head = bytes((0x80 | opcode, n))
        elif n < 1 << 16:
            head = bytes((0x80 | opcode, 126)) + n.to_bytes(2, "big")
        else:
            head = bytes((0x80 | opcode, 127)) + n.to_bytes(8, "big")
        with self.lock:
            conn.sendall(head + payload)


class Popup(Gtk.Window):
    def __init__(self, player, on_close, queue_cache, search_state, bridge=None):
        super().__init__()
        self.player = player
        self.on_close = on_close
        # Owned by the daemon, so it outlives the panel:
        # {"track": mpris trackid, "items": [...]}
        self.queue_cache = queue_cache
        # Also the daemon's: the query, its results and the tab, kept until
        # the query is cleared (closing the section or the panel keeps them).
        self.search_state = search_state
        # Connection to the Spicetify extension: with it, Next up can be
        # reordered (drag the grip) and songs removed from it.
        self.bridge = bridge
        self.queue_items = []  # what Next up shows, in its order
        self.drag = None
        self.queue_dirty = False  # the queue changed during a drag
        self.alive = True
        self.track_id = None
        self.art_url = None
        self.length = 0
        self.seeking = False
        self.queue_gen = 0
        self.queue_timer = None
        self.skip_left = 0
        self.skip_timer = None
        self.queue_shown = None  # Next up is only shown (and fetched) while playing

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "spotify-popup")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        vert, horiz = CFG["anchor"].split("-")
        self.at_bottom = vert == "bottom"
        E = GtkLayerShell.Edge
        v_edge = E.BOTTOM if self.at_bottom else E.TOP
        GtkLayerShell.set_anchor(self, v_edge, True)
        GtkLayerShell.set_margin(self, v_edge, CFG["offset_y"])
        if horiz != "center":  # neither side anchored: centred
            h_edge = E.LEFT if horiz == "left" else E.RIGHT
            GtkLayerShell.set_anchor(self, h_edge, True)
            GtkLayerShell.set_margin(self, h_edge, CFG["offset_x"])
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)

        self.set_app_paintable(True)
        visual = self.get_screen().get_rgba_visual()
        if visual:
            self.set_visual(visual)

        self._build()

        self.connect("key-press-event", self._on_key)
        self.connect("destroy", self._on_destroy)

        self.handlers = [
            player.connect("metadata", lambda *_: self.refresh()),
            player.connect("playback-status", lambda *_: self.refresh_status()),
            player.connect("exit", lambda *_: self.destroy()),
        ]

        self.refresh()
        GLib.timeout_add(500, self.tick)

    def _on_destroy(self, *_):
        self.alive = False
        if self.search_timer:
            GLib.source_remove(self.search_timer)
        for h in self.handlers:
            self.player.disconnect(h)
        self.on_close()

    # ---- setup -----------------------------------------------------------

    def _label(self, name=None, cls=None, xalign=0, ellipsize=True, width=None):
        lbl = Gtk.Label(xalign=xalign)
        if name:
            lbl.set_name(name)
        if cls:
            lbl.get_style_context().add_class(cls)
        if ellipsize:
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
        if width:
            lbl.set_max_width_chars(width)
        return lbl

    def _build(self):
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        panel.set_name("panel")
        panel.set_size_request(CFG["width"], -1)
        # Against the anchored edge, so the window can be taller than the
        # panel while the queue animates (the rest is transparent).
        panel.set_valign(Gtk.Align.END if self.at_bottom else Gtk.Align.START)
        self.panel = panel
        self.add(panel)

        # Cover + text
        top = Gtk.Box(spacing=14)
        panel.pack_start(top, False, False, 0)
        self.cover = rounded_pixbuf_area(CFG["cover_size"], 8)
        self.album_uri = None
        top.pack_start(clickable(self.cover, lambda: self._open_uri(None, self.album_uri)),
                       False, False, 0)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        info.set_valign(Gtk.Align.CENTER)
        top.pack_start(info, True, True, 0)

        self.title = self._label("title", width=22)
        info.pack_start(self.title, False, False, 0)

        # Own column on the right, centred on the cover
        open_btn = Gtk.Button(label="\U000f04c7")
        open_btn.set_name("open-app")
        open_btn.set_tooltip_text("Open Spotify")
        open_btn.set_valign(Gtk.Align.CENTER)
        open_btn.connect("clicked", self._open_app)
        top.pack_end(open_btn, False, False, 0)

        self.artist = self._label("artist", width=28)
        self.artist.connect("activate-link", self._open_uri)
        self.album = self._label("album", width=28)
        info.pack_start(self.artist, False, False, 0)
        info.pack_start(self.album, False, False, 0)

        # Seek bar
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.scale.set_draw_value(False)
        self.scale.connect("button-press-event", self._seek_start)
        self.scale.connect("button-release-event", self._seek_end)
        # Bar and times in their own tight box, away from the panel's spacing
        progress = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        progress.set_name("progress")
        progress.pack_start(self.scale, False, False, 0)
        panel.pack_start(progress, False, False, 0)

        times = Gtk.Box()
        self.pos_lbl = self._label(cls="time", ellipsize=False)
        self.len_lbl = self._label(cls="time", ellipsize=False, xalign=1)
        times.pack_start(self.pos_lbl, False, False, 0)
        times.pack_end(self.len_lbl, False, False, 0)
        progress.pack_start(times, False, False, 0)

        # Transport, centred; the search toggle at the left end of the row.
        # The search section slides open right under it (own box: no panel
        # spacing while it is shut).
        controls_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        panel.pack_start(controls_area, False, False, 0)
        controls = Gtk.Box()
        controls.set_name("controls")
        transport = Gtk.Box(spacing=6)
        for glyph, name, cb in (("\uf048", "prev", lambda *_: self.player.previous()),
                                ("\uf04c", "playpause", lambda *_: self.player.play_pause()),
                                ("\uf051", "next", lambda *_: self.player.next())):
            b = Gtk.Button(label=glyph)
            b.set_name(name)
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.connect("clicked", cb)
            transport.pack_start(b, False, False, 0)
            if name == "playpause":
                self.playpause = b
        controls.set_center_widget(transport)
        self.search_btn = Gtk.Button(label="\uf002")
        self.search_btn.set_name("search-btn")
        self.search_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.search_btn.set_tooltip_text("Search songs, albums and artists")
        self.search_btn.connect("clicked", lambda *_: self.toggle_search())
        controls.pack_start(self.search_btn, False, False, 0)
        # Checked at each opening, so the search appears once set up.
        self.has_search = search_available()
        if not self.has_search:
            self.search_btn.set_no_show_all(True)
            self.search_btn.hide()
        controls_area.pack_start(controls, False, False, 0)
        self._build_search(controls_area)

        # Queue
        sep = Gtk.Box()
        sep.set_name("sep")
        panel.pack_start(sep, False, False, 0)
        # Clicking the heading reloads the queue (it is otherwise cached
        # until the track changes); a small spinner beside it while loading.
        heading_row = Gtk.Box(spacing=8)
        heading_row.set_name("heading-row")
        heading = self._label("heading", ellipsize=False)
        heading.set_text("NEXT UP")
        click = Gtk.EventBox()
        click.add(heading)
        click.connect("button-release-event", lambda *_: self.refresh_queue())
        click.connect("enter-notify-event",
                      lambda *_: heading.get_style_context().add_class("hover"))
        click.connect("leave-notify-event",
                      lambda *_: heading.get_style_context().remove_class("hover"))
        click.connect("realize", lambda w: w.get_window().set_cursor(
            Gdk.Cursor.new_from_name(w.get_display(), "pointer")))
        heading_row.pack_start(click, False, False, 0)
        self.heading_spinner = Gtk.Spinner()
        self.heading_spinner.set_size_request(12, 12)
        self.heading_spinner.set_no_show_all(True)
        heading_row.pack_start(self.heading_spinner, False, False, 0)
        panel.pack_start(heading_row, False, False, 0)
        # Fixed-height clip whose height is animated; content swaps inside.
        self.queue_scroll = Gtk.ScrolledWindow()
        self.queue_scroll.set_name("queue")
        self.queue_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.EXTERNAL)
        self.queue_scroll.set_shadow_type(Gtk.ShadowType.NONE)
        panel.pack_start(self.queue_scroll, False, False, 0)
        # Hidden while paused (see refresh_status): show_all must not reveal it.
        self.queue_section = (sep, heading_row, self.queue_scroll)
        for w in self.queue_section:
            w.set_no_show_all(True)
        self.queue_h = 0
        self.queue_content = None
        self.anim_gen = 0
        self._set_queue_height(SPINNER_H)
        self._put_queue(self._spinner())

        # The layer surface is never resized while open: Hyprland stretches
        # the old frame during a resize, which squashes the panel. So the
        # window is made tall enough for a full queue from the start; the
        # unused part is transparent and takes no input.
        inner_w = self.inner_w = CFG["width"] - 2 * 14 - 2
        dummy = self._queue_list([{"title": "x", "artist": "x", "duration": 0}]
                                 * CFG["queue_length"])
        dummy.show_all()
        max_queue_h = dummy.get_preferred_height_for_width(inner_w)[1]
        dummy.destroy()
        panel.show_all()
        self._set_queue_visible(CFG["queue_length"] > 0)  # measured with the queue in place
        # Room for the search section too, opened at its tallest; on a short
        # screen its result list gets fewer rows before it scrolls.
        search_h = self._measure_search(inner_w) if self.has_search else 0
        height = (panel.get_preferred_height()[1] + max(0, max_queue_h - SPINNER_H)
                  + search_h + 4)
        avail = available_height()
        if avail and self.has_search:
            over = height - (avail - CFG["offset_y"])
            cut = min(max(0, over), self.results_max_h - 2 * self.result_row_h)
            if cut > 0:
                self.results_max_h -= cut
                height -= cut
        if self.has_search:
            self.results_scroll.set_max_content_height(self.results_max_h)
        self.set_size_request(-1, height)
        if self.has_search:
            self._restore_search()
        panel.connect("size-allocate", self._update_input_region)

    # ---- state -----------------------------------------------------------

    def refresh(self):
        md = self.player.props.metadata
        get = lambda k: md.lookup_value(k, None).unpack() if md and md.lookup_value(k, None) else None  # noqa: E731
        names = get("xesam:artist") or []
        if not isinstance(names, list):
            names = [str(names)]
        self.title.set_text(get("xesam:title") or "Nothing playing")
        self.album.set_text(get("xesam:album") or "")
        self.length = (get("mpris:length") or 0) / 1e6
        self.scale.set_range(0, max(1, self.length))
        self.len_lbl.set_text(fmt_time(self.length))

        art = get("mpris:artUrl")
        if art != self.art_url:
            self.art_url = art
            in_thread(lambda: cached_image(art), self._set_cover(art))

        self._on_track(get("mpris:trackid"))
        # MPRIS has names only: link to a search until the Web API (queue
        # fetch) gives the real artist pages for this track.
        cached = self.queue_cache
        if cached.get("track") == self.track_id and cached.get("artists"):
            self._set_artists(cached["artists"])
            self.album_uri = cached.get("album_uri")
        else:
            self._set_artists([(n, None) for n in names])
            self.album_uri = None
        if not self.album_uri:
            # Only the album name from MPRIS: a search finds it meanwhile.
            album = get("xesam:album") or ""
            self.album_uri = search_uri(f"{album} {names[0] if names else ''}".strip())

        self.refresh_status()
        self.tick()

    def _set_artists(self, artists):
        self.artist.set_markup(artist_markup(artists))

    def _open_uri(self, _label, uri):
        """Open an artist (or show) page in Spotify and bring its window up."""
        subprocess.Popen(["spotify", f"--uri={uri}"], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.Popen([str(SCRIPTS / "spotify-toggle.sh"), "show"],
                         start_new_session=True)
        self.destroy()
        return True  # handled: don't let GTK try to open the URI itself

    def _on_track(self, tid):
        # Spotify sends an empty track id mid-change: not a new track, and
        # counting it would make play_from_queue skip one too many.
        if not tid or tid == self.track_id:
            return
        first = self.track_id is None
        self.track_id = tid
        if not first:
            self._skip_step()
        # Debounced: skipping through several tracks loads the queue once.
        if self.queue_timer:
            GLib.source_remove(self.queue_timer)
        self.queue_timer = GLib.timeout_add(0 if first else 900, self._queue_timer_fired)

    def _playing(self):
        return self.player.props.playback_status == Playerctl.PlaybackStatus.PLAYING

    def refresh_status(self):
        playing = self._playing()
        self.playpause.set_label("\uf04c" if playing else "\uf04b")
        playing = playing and CFG["queue_length"] > 0  # 0: no Next up at all
        if playing == self.queue_shown:
            return
        # Paused: nothing under the controls, and no queue requests.
        self.queue_shown = playing
        self._set_queue_visible(playing)
        if playing:
            if not self.queue_timer:  # a pending track change loads it anyway
                self._load_queue()
        else:
            self.queue_gen += 1  # a fetch in flight still fills the cache, not the view
            self.heading_spinner.stop()
            self.heading_spinner.hide()

    def _set_queue_visible(self, on):
        for w in self.queue_section:
            if on:
                # show_all() is a no-op on a no_show_all widget: lift the
                # flag for the call (the heading spinner keeps its own).
                w.set_no_show_all(False)
                w.show_all()
                w.set_no_show_all(True)
            else:
                w.hide()

    def tick(self):
        if not self.alive:
            return False
        if not self.seeking:
            try:
                pos = self.player.get_position() / 1e6
            except GLib.Error:
                pos = 0
            self.scale.set_value(pos)
            self.pos_lbl.set_text(fmt_time(pos))
        return True

    def _set_cover(self, url):
        def done(path):
            if not self.alive or url != self.art_url:
                return
            try:
                self.cover.pixbuf = load_scaled(path, CFG["cover_size"]) if path else None
            except GLib.Error:
                self.cover.pixbuf = None
            self.cover.queue_draw()
        return done

    # ---- queue -----------------------------------------------------------

    def _update_input_region(self, panel, alloc):
        rect = cairo.RectangleInt(alloc.x, alloc.y, alloc.width, alloc.height)
        self.input_shape_combine_region(cairo.Region(rect))

    def _spinner(self):
        box = Gtk.Box()
        box.is_spinner = True
        sp = Gtk.Spinner()
        sp.set_size_request(20, 20)
        sp.set_halign(Gtk.Align.CENTER)
        sp.set_valign(Gtk.Align.CENTER)
        sp.start()
        box.pack_start(sp, True, True, 0)
        return box

    def _set_queue_height(self, h):
        h = max(0, round(h))
        # Keep min <= max at every step or GTK complains.
        if h >= self.queue_h:
            self.queue_scroll.set_max_content_height(h)
            self.queue_scroll.set_min_content_height(h)
        else:
            self.queue_scroll.set_min_content_height(h)
            self.queue_scroll.set_max_content_height(h)
        self.queue_h = h

    def _put_queue(self, widget):
        old = self.queue_scroll.get_child()
        if old:
            self.queue_scroll.remove(old)
            old.destroy()
        self.queue_scroll.add(widget)
        viewport = self.queue_scroll.get_child()
        if isinstance(viewport, Gtk.Viewport):
            viewport.set_shadow_type(Gtk.ShadowType.NONE)
        self.queue_content = widget
        self.queue_scroll.get_child().show_all()  # the scroll itself: see _set_queue_visible

    def _animate(self, widget, ms, step, gen, then=None):
        """Drive step(eased 0..1) from the frame clock; stops if superseded."""
        start = None

        def tick(_w, clock):
            nonlocal start
            if not self.alive or gen != self.anim_gen:
                return False
            now = clock.get_frame_time() / 1000
            if start is None:
                start = now
            t = min(1.0, (now - start) / ms)
            step(ease_out(t))
            if t >= 1:
                if then:
                    then()
                return False
            return True
        widget.add_tick_callback(tick)

    def _transition(self, widget):
        """Old content out (spinner: at once; a list: fade), blank space
        grows or shrinks to fit the new content, then it fades in."""
        self.anim_gen += 1
        gen = self.anim_gen
        old = self.queue_content

        def swap():
            self._put_queue(widget)
            widget.set_opacity(0)
            width = self.queue_scroll.get_allocated_width()
            target = widget.get_preferred_height_for_width(width)[1]
            begin = self.queue_h

            def fade_in():
                self._animate(widget, FADE_IN_MS, widget.set_opacity, gen)

            if target == begin:
                fade_in()
                return
            self._animate(self.queue_scroll, EXPAND_MS,
                          lambda t: self._set_queue_height(begin + (target - begin) * t),
                          gen, then=fade_in)

        if old is None or getattr(old, "is_spinner", False):
            swap()
        else:
            self._animate(old, FADE_OUT_MS, lambda t: old.set_opacity(1 - t), gen, then=swap)

    def _message(self, text):
        lbl = self._label("hint", ellipsize=False)
        lbl.set_line_wrap(True)
        lbl.set_text(text)
        return lbl

    def _queue_widget(self, items):
        if items is None:
            if not client_id() or not TOKEN_FILE.exists():
                return self._message("Queue needs the Spotify Web API: see "
                                     "\"Queue and search setup\" in the README, "
                                     "then run waybar-spotify login.")
            return self._message("Couldn't load the queue.")
        if not items:
            return self._message("Queue is empty.")
        return self._queue_list(items)

    def _show_at_once(self, widget):
        """Cached queue: no spinner, no animation."""
        self.anim_gen += 1
        self._put_queue(widget)
        self._set_queue_height(widget.get_preferred_height_for_width(self.inner_w)[1])

    def _queue_timer_fired(self):
        self.queue_timer = None
        if self.skip_left:
            return False  # still skipping; the last track change reloads it
        return self._load_queue()

    def refresh_queue(self):
        if self.heading_spinner.get_visible():
            return  # already reloading
        self.queue_cache.clear()
        self._load_queue()

    def bridge_queue_changed(self):
        """The client says the queue changed (here or anywhere else)."""
        if self.drag:
            self.queue_dirty = True  # reloaded when the drop is done
            return
        if self.queue_shown and not self.skip_left and not self.queue_timer:
            self.queue_cache.clear()
            self._load_queue(quiet=True)

    def _load_queue(self, attempt=0, quiet=False):
        """quiet: a change the bridge reported; swap the list in place, no
        spinner, no fade."""
        if not self.alive or not self._playing() or not CFG["queue_length"]:
            return False  # paused: loaded when playback resumes (refresh_status)
        self.queue_gen += 1
        gen = self.queue_gen
        track = self.track_id
        cache = self.queue_cache

        # Same song as when it was last loaded: the queue hasn't moved on.
        if track and cache.get("track") == track:
            self.heading_spinner.stop()
            self.heading_spinner.hide()
            self._show_queue(cache["items"])
            return False

        # Reloading over a list that is already shown: keep it up and spin
        # beside the heading; the main spinner is only for the first load.
        if not quiet and not getattr(self.queue_content, "is_spinner", False):
            self.heading_spinner.show()
            self.heading_spinner.start()

        want = track_key(track)
        bridge = self.bridge

        def fetch():
            res = None
            if bridge and bridge.connected:
                try:
                    res = fetch_queue_bridge(bridge)
                except ApiError as e:
                    print(f"spotify-popup: bridge: {e}", file=sys.stderr)
            if res is None:
                res = fetch_queue()
            if res is not None and res["current"] == want:
                with_thumbs(res["items"])
            return res

        def done(res):
            items = res["items"] if res else None
            # Right after a track change (above all after skipping several),
            # the Web API can still answer with the previous song's queue.
            # It names the song it thinks is playing: retry until it agrees.
            stale = res is not None and want and res["current"] != want
            if stale and attempt < QUEUE_RETRIES and self.alive and gen == self.queue_gen:
                GLib.timeout_add(QUEUE_RETRY_MS, lambda: self._load_queue(attempt + 1))
                return
            if stale:
                with_thumbs(items)  # gave up waiting: show it, don't keep it
            if gen == self.queue_gen and self.alive:
                self.heading_spinner.stop()
                self.heading_spinner.hide()
            if items is not None and not stale:
                # Kept even if the panel closed meanwhile; a new track id
                # (song ended, skipped here or on another device) retires it.
                cache["track"], cache["items"] = track, items
                cache["artists"] = res.get("artists")
                cache["album_uri"] = res.get("album_uri")
                if self.alive and track == self.track_id and res.get("album_uri"):
                    self.album_uri = res["album_uri"]
                if self.alive and track == self.track_id and res.get("artists"):
                    self._set_artists(res["artists"])
            if not self.alive or gen != self.queue_gen:
                return
            if quiet:
                if items is not None:
                    self._show_queue(items)
                return
            self.queue_items = list(items or [])
            self._transition(self._queue_widget(items))
        in_thread(fetch, done)
        return False

    def _show_queue(self, items):
        """Put items up at once, unless they are what is shown already."""
        same = lambda a, b: [(i.get("uid"), i.get("uri"), i["title"]) for i in a] == \
            [(i.get("uid"), i.get("uri"), i["title"]) for i in b]  # noqa: E731
        if (self.queue_items and items and same(items, self.queue_items)
                and not getattr(self.queue_content, "is_spinner", False)):
            return
        self.queue_items = list(items or [])
        self._show_at_once(self._queue_widget(items))

    def _swap_cell(self, text, glyph, cls, cursor, on_press=None, on_click=None):
        """A label that shows glyph instead of text while the pointer is on
        it. Both are kept in one box sized for the larger, so nothing shifts
        (no Stack: it has its own window, see rounded_pixbuf_area)."""
        icon = self._label(cls=cls, ellipsize=False, xalign=0.5)
        icon.set_text(glyph)
        inner = Gtk.Box()
        inner.pack_start(text, True, True, 0)
        inner.pack_start(icon, True, True, 0)
        inner.show_all()
        w = max(text.get_preferred_width()[1], icon.get_preferred_width()[1])
        h = max(text.get_preferred_height()[1], icon.get_preferred_height()[1])
        inner.set_size_request(w, h)
        icon.hide()
        icon.set_no_show_all(True)
        box = Gtk.EventBox()
        box.set_visible_window(False)
        box.add(inner)
        box.add_events(Gdk.EventMask.BUTTON_MOTION_MASK)

        def show_icon(on):
            text.set_visible(not on)
            icon.set_visible(on)
        box.show_icon = show_icon

        def hover(_b, ev, inside):
            if not inside and ev.detail == Gdk.NotifyType.INFERIOR:
                return
            if self.drag:
                return  # the grip and its cursor stay while dragging by it
            show_icon(inside)
            set_cursor(box, cursor if inside else None)
        box.connect("enter-notify-event", hover, True)
        box.connect("leave-notify-event", hover, False)
        if on_press:
            box.connect("button-press-event", on_press)
        if on_click:
            box.connect("button-release-event",
                        lambda _b, ev: ev.button == 1 and on_click() or False)
        return box

    def _queue_list(self, items):
        # Only songs read from the Spotify client (through the bridge) carry
        # the uid that moving and removing them needs; their rows can glide.
        editable = bool(items) and all(it.get("uid") for it in items)
        if editable:
            box = SlideList(self.inner_w, 6)
        else:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for i, it in enumerate(items, 1):
            row = Gtk.Box(spacing=10)
            num = self._label(cls="q-num", ellipsize=False, xalign=1)
            num.set_text(str(i))
            hover = Gtk.EventBox()  # the whole row; created early for the cells
            hover.set_visible_window(False)  # see rounded_pixbuf_area
            hover.item = it
            hover.num = num
            if editable:
                num.set_xalign(0.5)  # same centre as the grip that replaces it
                cell = self._swap_cell(num, "\U000f01dd", "q-grip", "grab",
                                       on_press=lambda w, ev, h=hover: self._drag_start(w, ev, h, box))
                cell.connect("motion-notify-event", self._drag_motion)
                cell.connect("button-release-event", self._drag_end)
                row.pack_start(cell, False, False, 0)
            else:
                row.pack_start(num, False, False, 0)

            thumb = rounded_pixbuf_area(CFG["thumb_size"], 4)
            self._set_thumb(thumb, it.get("thumb_path"))
            album = it.get("album_uri") or search_uri(f'{it["title"]} {it["artist"]}')
            row.pack_start(clickable(thumb, lambda u=album: self._open_uri(None, u)),
                           False, False, 0)

            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            text.set_valign(Gtk.Align.CENTER)
            t = self._label(cls="q-title", width=34)
            t.set_text(it["title"])
            a = self._label(cls="q-artist", width=40)
            if it.get("artists"):
                a.set_markup(artist_markup(it["artists"]))
                a.connect("activate-link", self._open_uri)
            else:
                a.set_text(it["artist"])
            text.pack_start(t, False, False, 0)
            text.pack_start(a, False, False, 0)
            row.pack_start(text, True, True, 0)

            # Time at the far right, the play icon just before it; the icon
            # is there all along (so nothing shifts), but invisible and inert
            # until the row is hovered.
            d = self._label(cls="time", ellipsize=False)
            d.set_text(fmt_time(it["duration"]))
            if editable:
                x = self._swap_cell(d, "\uf00d", "q-remove", "pointer",
                                    on_click=lambda h=hover: self._remove_row(h, box))
                x.set_tooltip_text("Remove from the queue")
                row.pack_end(x, False, False, 0)
            else:
                row.pack_end(d, False, False, 0)

            play = Gtk.Button(label="\uf04b")
            play.set_relief(Gtk.ReliefStyle.NONE)
            play.set_valign(Gtk.Align.CENTER)
            play.get_style_context().add_class("q-play")
            play.set_opacity(0)
            # Position looked up on click: rows move.
            play.connect("clicked", lambda _b, h=hover: self.play_from_queue(
                (box.index(h) if editable else box.get_children().index(h)) + 1))
            row.pack_end(play, False, False, 0)

            row.get_style_context().add_class("q-row")
            hover.row = row
            hover.add(row)
            hover.connect("enter-notify-event", self._row_hover, row, (play,), True)
            hover.connect("leave-notify-event", self._row_hover, row, (play,), False)
            if editable:
                box.add_row(hover)
            else:
                box.pack_start(hover, False, False, 0)
        return box

    # ---- reorder and remove (bridge) -------------------------------------

    def _renumber(self, box):
        for n, h in enumerate(box.rows, 1):
            h.num.set_text(str(n))

    def _drag_start(self, w, ev, hover, box):
        if ev.button != 1 or self.skip_left:
            return False
        i = box.index(hover)
        self.drag = {"hover": hover, "box": box, "from": i,
                     "order": [r.item for r in box.rows]}
        box.drag_begin(hover, ev.y_root)
        hover.row.get_style_context().add_class("dragging")
        set_cursor(w, "grabbing")
        return True

    def _drag_motion(self, _w, ev):
        d = self.drag
        if d and d["box"].drag_motion(ev.y_root):
            self._renumber(d["box"])
        return bool(d)

    def _drag_end(self, w, ev):
        d, self.drag = self.drag, None
        if not d or ev.button != 1:
            return False
        box, hover = d["box"], d["hover"]
        box.drag_end()
        hover.row.get_style_context().remove_class("dragging")
        a = w.get_allocation()
        inside = 0 <= ev.x < a.width and 0 <= ev.y < a.height
        w.show_icon(inside)  # dropped away from the grip: back to the number
        set_cursor(w, "grab" if inside else None)
        src, dst, order = d["from"], box.index(hover), d["order"]
        if src != dst:
            it, anchor = order[src], order[dst]
            where = "after" if dst > src else "before"
            self.queue_items = [r.item for r in box.rows]
            self._keep_queue(self.queue_items)
            self.bridge.request("move", {"uid": it["uid"], "uri": it["uri"],
                                         where: {"uid": anchor["uid"], "uri": anchor["uri"]}},
                                self._edit_done)
        elif self.queue_dirty:
            self.bridge_queue_changed()
        self.queue_dirty = False
        return True

    def _remove_row(self, hover, box):
        if self.drag or self.skip_left:
            return
        it = hover.item
        set_cursor(hover, None)
        box.remove_row(hover)  # the rows below slide up
        self._renumber(box)
        self.queue_items = [x for x in self.queue_items if x is not it]
        self._keep_queue(self.queue_items)
        self._set_queue_height(max(0, len(box.rows) * box.pitch - box.spacing))
        self.bridge.request("remove", {"uid": it["uid"], "uri": it["uri"]}, self._edit_done)

    def _keep_queue(self, items):
        """The edited order is what the cache holds until the client's own
        answer replaces it."""
        if self.queue_cache.get("track") == self.track_id:
            self.queue_cache["items"] = list(items)

    def _edit_done(self, _data, err):
        """Show what the client really has: a failed edit is undone at once.
        A good one is followed by the client's "queue" event (a removed
        song's place filled from further down); asking right away could
        still get the old order, so only check later in case none comes."""
        if err:
            print(f"spotify-popup: queue edit: {err}", file=sys.stderr)
        if not self.alive:
            return

        def reload():
            if self.alive and not self.drag:
                self.queue_cache.clear()
                self._load_queue(quiet=True)
            return False
        if err:
            reload()
        else:
            GLib.timeout_add(EDIT_SETTLE_MS, reload)

    def _row_hover(self, _w, ev, row, buttons, inside):
        # Moving onto a button is a leave into a child: still inside.
        if not inside and ev.detail == Gdk.NotifyType.INFERIOR:
            return
        ctx = row.get_style_context()
        (ctx.add_class if inside else ctx.remove_class)("hover")
        for b in buttons:
            if not b.get_style_context().has_class("done"):
                b.set_opacity(1 if inside else 0)

    # ---- search ----------------------------------------------------------

    KINDS = (("track", "Songs"), ("album", "Albums"), ("artist", "Artists"),
             ("playlist", "Playlists"))

    def _build_search(self, parent):
        self.search_open = False
        self.search_gen = 0
        self.search_timer = None
        self.search_query = ""
        self.search_results = None  # fetch_search() answer for search_query
        self.search_error = None
        self.search_kind = "track"

        rev = Gtk.Revealer()
        rev.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        rev.set_transition_duration(REVEAL_MS)
        rev.set_no_show_all(True)  # shown when opened (toggle_search)
        rev.connect("notify::child-revealed", self._search_revealed)
        parent.pack_start(rev, False, False, 0)
        self.search_rev = rev

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_name("search")
        rev.add(box)
        self.search_box = box

        # Divider and heading as Next up has them; the spinner beside the
        # heading while a search is on its way.
        sep = Gtk.Box()
        sep.set_name("sep")
        box.pack_start(sep, False, False, 0)
        heading_row = Gtk.Box(spacing=8)
        heading_row.set_name("heading-row")
        heading = self._label("heading", ellipsize=False)
        heading.set_text("SEARCH")
        heading_row.pack_start(heading, False, False, 0)
        self.search_spinner = Gtk.Spinner()
        self.search_spinner.set_size_request(12, 12)
        heading_row.pack_start(self.search_spinner, False, False, 0)
        box.pack_start(heading_row, False, False, 0)

        entry = Gtk.SearchEntry()
        entry.set_name("search-entry")
        entry.set_placeholder_text("Search songs, albums or artists")
        entry.connect("search-changed", self._search_changed)
        # Tabs only with results to switch between (_show_results); an
        # emptied field hides them at once, not after the typing delay.
        entry.connect("changed", lambda e: e.get_text().strip()
                      or self.search_tabs_row.hide())
        entry.connect("activate", lambda *_: self._search_now())
        box.pack_start(entry, False, False, 0)
        self.search_entry = entry

        tabs = Gtk.Box(spacing=4)
        tabs.set_name("tabs")
        self.search_tabs = {}
        for kind, label in self.KINDS:
            b = Gtk.Button(label=label)
            b.get_style_context().add_class("s-tab")
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.set_can_focus(False)  # typing stays in the entry
            b.connect("clicked", lambda _b, k=kind: self._set_search_kind(k))
            tabs.pack_start(b, False, False, 0)
            self.search_tabs[kind] = b
        self.search_tabs["track"].get_style_context().add_class("active")
        box.pack_start(tabs, False, False, 0)
        self.search_tabs_row = tabs

        self.search_hint = self._label("hint", ellipsize=False)
        self.search_hint.set_line_wrap(True)
        box.pack_start(self.search_hint, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_name("results")
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_shadow_type(Gtk.ShadowType.NONE)
        scroll.set_propagate_natural_height(True)  # up to max_content_height
        box.pack_start(scroll, False, False, 0)
        self.results_scroll = scroll

        box.show_all()
        for w in (tabs, self.search_spinner, self.search_hint, scroll):
            w.set_no_show_all(True)
            w.hide()

    def _measure_search(self, inner_w):
        """Height of the open search section at its tallest (a full result
        list and a two-line message); sets results_max_h on the way."""
        row = {"title": "x", "artists": [("x", None)], "sub": "x", "uri": "",
               "page": "", "duration": 0}
        one = self._results_list([row], "track")
        full = self._results_list([row] * CFG["search_rows"], "track")
        one.show_all()
        full.show_all()
        self.result_row_h = one.get_preferred_height_for_width(inner_w)[1]
        self.results_max_h = full.get_preferred_height_for_width(inner_w)[1]
        one.destroy()
        full.destroy()
        # The result list's own share is added by hand: an empty scrolled
        # window doesn't measure as its content height.
        self.search_hint.set_text("x\nx")
        self.search_hint.show()
        self.search_tabs_row.show()
        h = self.search_box.get_preferred_height_for_width(inner_w)[1]
        self.search_tabs_row.hide()
        self.search_hint.hide()
        self.search_hint.set_text("")
        return h + self.search_box.get_spacing() + self.results_max_h

    def _restore_search(self):
        """Bring back the last query and its results, if not cleared since."""
        state = self.search_state
        if not state.get("query"):
            return
        self.search_kind = state.get("kind", "track")
        res = state.get("results")
        # With results, the entry's change finds nothing new to search for;
        # without (closed while loading), it searches again.
        self.search_query = state["query"] if res else ""
        self.search_results = res
        self.search_entry.set_text(state["query"])
        if res:
            self._show_results()
            self._fetch_thumbs(res, self.search_gen)

    def toggle_search(self):
        if not self.has_search and not self.search_open:
            return
        self.search_open = not self.search_open
        ctx = self.search_btn.get_style_context()
        if self.search_open:
            ctx.add_class("active")
            self.search_rev.show()
            self.search_rev.set_reveal_child(True)
            self.present()  # keyboard focus, also when it opened on hover
            self.search_entry.grab_focus()
        else:
            ctx.remove_class("active")
            self.search_rev.set_reveal_child(False)

    def _search_revealed(self, rev, _pspec):
        if not rev.get_child_revealed() and not self.search_open:
            rev.hide()  # shut: takes no room at all

    def _search_changed(self, _entry):
        if self.search_timer:
            GLib.source_remove(self.search_timer)
        self.search_timer = GLib.timeout_add(SEARCH_DELAY_MS, self._search_now)

    def _search_now(self):
        if self.search_timer:
            GLib.source_remove(self.search_timer)
            self.search_timer = None
        query = self.search_entry.get_text().strip()
        if query == self.search_query and (self.search_results or not query):
            return False  # nothing new (Enter on the same text)
        self.search_gen += 1
        gen = self.search_gen
        self.search_query = query
        self.search_results = None
        self.search_error = None
        if query:
            self.search_state.update(query=query, results=None, kind=self.search_kind)
        else:
            self.search_state.clear()  # cleared by the user: forget it
        if not query:
            self.search_spinner.stop()
            self.search_spinner.hide()
            self._show_results()
            return False
        self.search_spinner.show()
        self.search_spinner.start()

        def done(res, err):
            if not self.alive or gen != self.search_gen:
                return  # superseded by newer typing
            self.search_spinner.stop()
            self.search_spinner.hide()
            self.search_results, self.search_error = res, err
            if res:
                self.search_state["results"] = res
            self._show_results()
            if res:
                self._fetch_thumbs(res, gen)
        api_thread(lambda: fetch_search(query), done)
        return False

    def _set_search_kind(self, kind):
        self.search_kind = kind
        if self.search_state:
            self.search_state["kind"] = kind
        self._show_results()
        self.search_entry.grab_focus_without_selecting()

    def _search_message(self, text):
        self.search_hint.set_text(text or "")
        self.search_hint.set_visible(bool(text))

    def _show_results(self):
        for kind, b in self.search_tabs.items():
            ctx = b.get_style_context()
            (ctx.add_class if kind == self.search_kind else ctx.remove_class)("active")
        old = self.results_scroll.get_child()
        if old:
            self.results_scroll.remove(old)
            old.destroy()
        res = self.search_results
        items = res[self.search_kind] if res else []
        found = bool(res) and any(res[k] for k, _ in self.KINDS)
        self.search_tabs_row.set_visible(bool(self.search_query) and found)
        if self.search_error:
            self._search_message(self.search_error)
        elif res is not None and not found:
            self._search_message("Nothing found.")
        elif res is not None and not items:
            name = dict(self.KINDS)[self.search_kind].lower()
            self._search_message(f"No {name} found.")
        else:
            self._search_message(None)
        if not items:
            self.results_scroll.hide()
            return
        self.results_scroll.add(self._results_list(items, self.search_kind))
        viewport = self.results_scroll.get_child()
        viewport.set_shadow_type(Gtk.ShadowType.NONE)
        viewport.show_all()
        self.results_scroll.get_vadjustment().set_value(0)
        self.results_scroll.show()

    def _results_list(self, items, kind):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        size = CFG["thumb_size"]
        for it in items:
            row = Gtk.Box(spacing=10)
            row.get_style_context().add_class("q-row")
            # Artists get round pictures, as in Spotify.
            thumb = rounded_pixbuf_area(size, size // 2 if kind == "artist" else 4)
            it["_area"] = thumb  # where _thumb_ready puts the cover
            if it.get("thumb_path"):
                self._set_thumb(thumb, it["thumb_path"])
            row.pack_start(clickable(thumb, lambda u=it["page"]: self._open_uri(None, u)),
                           False, False, 0)

            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            text.set_valign(Gtk.Align.CENTER)
            t = self._label(cls="q-title", width=34)
            if kind == "playlist":
                # The name opens the playlist in Spotify, as the cover does.
                t.set_markup(artist_markup([(it["title"], it["page"])]))
                t.connect("activate-link", self._open_uri)
            else:
                t.set_text(it["title"])
            a = self._label(cls="q-artist", width=40)
            # Artists, and a song's album, are links as in Next up.
            if it.get("album"):
                sub = artist_markup([it["album"]])
            else:
                sub = GLib.markup_escape_text(it.get("sub") or "")
            links = artist_markup(it.get("artists") or [])
            a.set_markup(" \u00b7 ".join(x for x in (links, sub) if x))
            a.connect("activate-link", self._open_uri)
            text.pack_start(t, False, False, 0)
            text.pack_start(a, False, False, 0)
            row.pack_start(text, True, True, 0)

            if kind == "track":
                d = self._label(cls="time", ellipsize=False)
                d.set_text(fmt_time(it.get("duration", 0)))
                row.pack_end(d, False, False, 0)
            # Shown on hover, as in Next up: play, and (not for artists)
            # add to the queue.
            buttons = []
            # Add to queue: through the Spicetify extension, or the Web API
            # if the login allows changing the queue; else no button.
            if kind != "artist" and self._can_queue():
                q = Gtk.Button(label="\U000f0412")
                q.set_tooltip_text({"track": "Add to queue",
                                    "album": "Add the album to the queue",
                                    "playlist": "Add the playlist to the queue"}[kind])
                q.connect("clicked", lambda b, u=it["uri"]: self._queue_uri(u, b))
                buttons.append(q)
            p = Gtk.Button(label="\uf04b")
            p.set_tooltip_text("Play")
            p.connect("clicked", lambda _b, u=it["uri"]: self._play_uri(u))
            buttons.append(p)
            for b in buttons:
                b.set_relief(Gtk.ReliefStyle.NONE)
                b.set_valign(Gtk.Align.CENTER)
                b.set_can_focus(False)
                b.get_style_context().add_class("q-play")
                b.set_opacity(0)
                row.pack_end(b, False, False, 0)

            hover = Gtk.EventBox()
            hover.add(row)
            hover.connect("enter-notify-event", self._row_hover, row, buttons, True)
            hover.connect("leave-notify-event", self._row_hover, row, buttons, False)
            box.pack_start(hover, False, False, 0)
        return box

    def _can_queue(self):
        return bool(self.bridge and self.bridge.connected) or can_modify_playback()

    def _fetch_thumbs(self, res, gen):
        """Covers in the background, the shown kind first; each appears as
        it arrives."""
        order = [self.search_kind] + [k for k, _ in self.KINDS if k != self.search_kind]
        items = [it for k in order for it in res[k] if it.get("thumb")]

        def work():
            for it in items:
                if not self.alive or gen != self.search_gen:
                    return
                try:
                    path = cached_image(it["thumb"])
                except Exception as e:
                    print(f"spotify-popup: {e}", file=sys.stderr)
                    continue
                GLib.idle_add(self._thumb_ready, it, path)
        threading.Thread(target=work, daemon=True).start()

    def _thumb_ready(self, it, path):
        it["thumb_path"] = path
        if it.get("_area") is not None:
            self._set_thumb(it["_area"], path)
        return False

    def _play_uri(self, uri):
        """Play a song, album or artist: MPRIS OpenUri, which needs neither
        Premium nor the Web API."""
        try:
            self.player.open(uri)
        except GLib.Error as e:
            self._search_message(f"Couldn't play it: {e.message}")

    def _queue_uri(self, uri, button):
        button.set_sensitive(False)

        def done(res, err):
            if not self.alive:
                return
            button.set_sensitive(True)
            count, total = res or (0, 0)
            if not err and count < total:
                err = f"Added the first {count} of its {total} songs."
            self._search_message(err)
            if not res:
                return
            ctx = button.get_style_context()
            ctx.add_class("done")
            button.set_label("\uf00c")
            button.set_tooltip_text("Added" if count == 1 else f"Added {count} songs")
            button.set_opacity(1)

            def restore():
                ctx.remove_class("done")
                button.set_label("\U000f0412")
                return False
            GLib.timeout_add(2000, restore)
            # Show it in Next up (the API takes a moment to list it).
            GLib.timeout_add(500, self._reload_queue_after_add)
        bridge = self.bridge
        api_thread(lambda: add_to_queue(uri, bridge), done)

    def _reload_queue_after_add(self):
        if self.alive:
            self.queue_cache.clear()
            self.refresh_queue()
        return False

    # ---- play from the queue ---------------------------------------------

    def play_from_queue(self, n):
        """Skip forward n tracks, as Spotify does when you play a song from
        its queue (the songs before it are dropped, the context carries on).
        Done over MPRIS, one Next per track change, so it needs no Premium."""
        if self.skip_left or n < 1:
            return
        self.skip_left = n - 1
        self._arm_skip_timeout()
        # The list is about to change: say so right away.
        self.heading_spinner.show()
        self.heading_spinner.start()
        self.player.next()

    def _arm_skip_timeout(self):
        if self.skip_timer:
            GLib.source_remove(self.skip_timer)
        # A Next that never produced a track change: give up, don't stall.
        self.skip_timer = GLib.timeout_add(2000, self._skip_timed_out)

    def _skip_timed_out(self):
        self.skip_timer = None
        self.skip_left = 0
        self._load_queue()  # wherever it got to, show that track's queue
        return False

    def _skip_step(self):
        """Called on every track change while skipping."""
        if self.skip_left > 0:
            self.skip_left -= 1
            self._arm_skip_timeout()
            self.player.next()
        elif self.skip_timer:
            GLib.source_remove(self.skip_timer)
            self.skip_timer = None

    def _set_thumb(self, area, path):
        if not self.alive:
            return
        try:
            area.pixbuf = load_scaled(path, CFG["thumb_size"]) if path else None
        except GLib.Error:
            area.pixbuf = None
        area.queue_draw()

    # ---- input -----------------------------------------------------------

    def _seek_start(self, *_):
        self.seeking = True
        return False

    def _seek_end(self, *_):
        GLib.idle_add(self._do_seek)
        return False

    def _do_seek(self):
        try:
            self.player.set_position(int(self.scale.get_value() * 1e6))
        except GLib.Error:
            pass
        self.seeking = False
        return False

    def _open_app(self, *_):
        subprocess.Popen([str(SCRIPTS / "spotify-toggle.sh")],
                         start_new_session=True)
        self.destroy()

    def _on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            # Shuts the search first, then the panel.
            if self.search_open:
                self.toggle_search()
            else:
                self.destroy()
            return True
        return False


# --------------------------------------------------------------------------
# Hover daemon
# --------------------------------------------------------------------------

POLL_MS = 100
MODULE_STATE = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "spotify-module"


def load_css():
    css = Gtk.CssProvider()
    try:
        css.load_from_data(OPTIONAL_COLORS + (WAYBAR / "colors.css").read_bytes() + CSS)
    except (OSError, GLib.Error):
        css.load_from_data(OPTIONAL_COLORS + FALLBACK_COLORS + CSS)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


FONT_CSS = None


def apply_font():
    """The font setting, as CSS over the panel's own (re-applied when it
    changes)."""
    global FONT_CSS
    if FONT_CSS is None:
        FONT_CSS = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), FONT_CSS, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
    FONT_CSS.load_from_data(f'* {{ font-family: "{CFG["font"]}"; }}'.encode())


def hypr(cmd):
    path = (Path(os.environ["XDG_RUNTIME_DIR"]) / "hypr"
            / os.environ["HYPRLAND_INSTANCE_SIGNATURE"] / ".socket.sock")
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(str(path))
        s.sendall(cmd.encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return json.loads(data)


class PillMeasure:
    """Offscreen copy of waybar's spotify group, styled by waybar's own
    style.css, so its width matches the real pill whatever the text."""

    NAMES = ("custom-spotify-prev", "custom-spotify-playpause",
             "custom-spotify-next", "custom-spotify")

    def __init__(self):
        css = Gtk.CssProvider()
        try:
            css.load_from_path(str(WAYBAR / "style.css"))
        except GLib.Error as e:
            print(f"spotify-popup: {e}", file=sys.stderr)
        self.box = Gtk.Box()
        self.box.set_name("spotify")
        self.labels = []
        for name in self.NAMES:
            lbl = Gtk.Label()
            lbl.set_name(name)
            self.box.pack_start(lbl, False, False, 0)
            self.labels.append(lbl)
        for w in (self.box, *self.labels):
            w.get_style_context().add_provider(
                css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.win = Gtk.OffscreenWindow()
        self.win.add(self.box)
        self.win.show_all()

    def width(self, status, markup):
        glyphs = ("", "" if status == "playing" else "", "")
        for lbl, g in zip(self.labels, glyphs):
            lbl.set_text(g)
        self.labels[3].set_markup(markup)
        return self.box.get_preferred_width()[1]


class Daemon:
    """Owns the panel. Opened by commands (see handle) and, with hover, by
    resting the pointer on the waybar pill."""

    def __init__(self, hover):
        self.hover_mode = hover
        self.popup = None
        self.queue_cache = {}
        self.search_state = {}
        self.bridge = Bridge(self._bridge_event)
        self.measure = PillMeasure() if hover else None
        self.state_mtime = None
        self.status = "closed"
        self.pill_w = 0
        self.popup_rect = None
        self.bar = None
        self.bar_age = 0
        self.hover = 0
        self.away = 0
        # Opened by a command: stays open until the pointer has been on it
        # and left, or it is hidden / toggled / Escaped away.
        self.pinned = False
        self.config_mtime = None
        self.config_age = 0
        self._reload_settings()
        GLib.timeout_add(POLL_MS, self.poll)

    def _reload_settings(self):
        try:
            self.config_mtime = CONFIG_FILE.stat().st_mtime_ns
        except OSError:
            self.config_mtime = None
        font = CFG.get("font")
        load_settings()
        if FONT_CSS is None or CFG["font"] != font:
            apply_font()

    def _watch_config(self):
        """With hover on, the timings matter while the panel is shut: pick
        up a saved config within a second, not only at the next opening."""
        self.config_age -= 1
        if self.config_age > 0:
            return
        self.config_age = 1000 // POLL_MS
        try:
            mtime = CONFIG_FILE.stat().st_mtime_ns
        except OSError:
            mtime = None
        if mtime != self.config_mtime:
            self._reload_settings()

    def handle(self, cmd):
        if cmd == "show":
            if self.popup:
                self.pinned = True
            else:
                self.show(pinned=True)
        elif cmd == "hide":
            if self.popup:
                self.popup.destroy()
        elif cmd == "toggle":
            if self.popup:
                self.popup.destroy()
            else:
                self.show(pinned=True)
        elif cmd == "click":
            # As a click on the pill: with hover the pointer is on the pill,
            # so leaving closes it; without hover it stays like "show".
            self.show(pinned=not self.hover_mode)

    def show(self, pinned=False):
        if self.popup:
            return
        try:
            player = Playerctl.Player.new(PLAYER)
        except GLib.Error:
            return
        self.away = 0
        self.pinned = pinned
        self.popup_rect = None
        self._reload_settings()  # edits to the config apply from the next opening
        self.popup = Popup(player, self._closed, self.queue_cache, self.search_state,
                           self.bridge)
        self.popup.show_all()
        if pinned:
            self.popup.present()  # ask for keyboard focus, so Escape works

    def _bridge_event(self, event):
        # "hello" (the extension (re)connected), "queue" (it changed): an open
        # panel reloads Next up, now with the grips and remove buttons.
        if event in ("hello", "queue"):
            self.queue_cache.clear()
            if self.popup:
                self.popup.bridge_queue_changed()

    def _in_panel(self, cx, cy):
        """Pointer on the panel, wherever the config placed it (None while
        Hyprland doesn't list it yet). Its window
        (a layer surface; Hyprland knows where) is taller than the panel,
        which sits against the anchored edge (see Popup)."""
        if self.popup_rect is None:
            for mon in hypr("j/layers").values():
                for layers in mon["levels"].values():
                    for l in layers:
                        if l["namespace"] == "spotify-popup":
                            self.popup_rect = (l["x"], l["y"], l["w"], l["h"])
            if self.popup_rect is None:
                return None  # not mapped yet: no verdict
        x, y, w, h = self.popup_rect
        alloc = self.popup.panel.get_allocation()
        top = y + h - alloc.height if self.popup.at_bottom else y
        return x <= cx < x + alloc.width and top <= cy < top + alloc.height

    def _closed(self):
        self.popup = None
        self.popup_rect = None
        self.pinned = False
        self.hover = 0

    def read_state(self):
        try:
            mtime = MODULE_STATE.stat().st_mtime_ns
        except OSError:
            self.status = "closed"
            return
        if mtime == self.state_mtime:
            return
        self.state_mtime = mtime
        status, _, markup = MODULE_STATE.read_text().rstrip("\n").partition("\x1f")
        self.status = status
        self.pill_w = self.measure.width(status, markup)

    def bar_rect(self):
        # The bar barely ever moves: re-read its geometry every few seconds.
        self.bar_age -= 1
        if self.bar is None or self.bar_age <= 0:
            self.bar_age = 30
            self.bar = None
            for mon in hypr("j/layers").values():
                for layers in mon["levels"].values():
                    for l in layers:
                        if l["namespace"] == "waybar":
                            self.bar = (l["x"], l["y"], l["w"], l["h"])
        return self.bar

    def poll(self):
        try:
            self._poll()
        except Exception as e:  # Hyprland restarting, socket hiccup...
            print(f"spotify-popup: {e}", file=sys.stderr)
            self.bar = None
        return True

    def _poll(self):
        if not self.hover_mode and self.popup is None:
            return  # nothing to watch: no IPC at all
        on_pill = False
        if self.hover_mode:
            self._watch_config()
            self.read_state()
            bar = self.bar_rect()
            if bar:
                cur = hypr("j/cursorpos")
                bx, by, _bw, bh = bar
                on_pill = (bx <= cur["x"] < bx + self.pill_w
                           and by <= cur["y"] < by + bh)

        if self.popup is None:
            if on_pill and self.status in ("playing", "paused"):
                self.hover += 1
                if (self.hover * POLL_MS >= CFG["hover_open_ms"]
                        and not hypr("j/activeworkspace").get("hasfullscreen")):
                    self.show()
            else:
                self.hover = 0
            return

        # Panel open: the pill and the panel both count (crossing the gap
        # between them is covered by leave_close_ms).
        cur = hypr("j/cursorpos")
        in_panel = self._in_panel(cur["x"], cur["y"])
        if in_panel is None:
            return  # just opening: neither touched (unpins) nor left (closes)
        if self.popup.search_open:
            self.away = 0  # typing a search: stays open wherever the pointer is
        elif on_pill or in_panel:
            self.away = 0
            self.pinned = False  # touched: from now on it closes on leave
        elif not self.pinned:
            self.away += 1
            if self.away * POLL_MS >= CFG["leave_close_ms"]:
                self.popup.destroy()


def control_socket(daemon):
    """Datagram socket for `--send CMD` (see send)."""
    try:
        CONTROL_SOCK.unlink()
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    sock.bind(str(CONTROL_SOCK))
    CONTROL_SOCK.chmod(0o600)

    def readable(*_):
        cmd = sock.recv(64).decode(errors="replace").strip()
        if cmd in COMMANDS:
            daemon.handle(cmd)
        return True
    GLib.io_add_watch(sock.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN, readable)
    return sock


def main():
    """spotify-popup.py [--hover] [--do show|hide|toggle|click]"""
    try:
        old = int(PID_FILE.read_text())
        if old != os.getpid():
            os.kill(old, signal.SIGTERM)  # e.g. a waybar restart: take over
    except (OSError, ValueError):
        pass
    PID_FILE.write_text(str(os.getpid()))

    load_css()
    daemon = Daemon(hover="--hover" in sys.argv)
    sock = control_socket(daemon)
    # Older interface, still honoured: USR1 = click, USR2 = toggle.
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1,
                         lambda: daemon.handle("click") or True)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR2,
                         lambda: daemon.handle("toggle") or True)
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: Gtk.main_quit() or False)
    if "--do" in sys.argv:
        i = sys.argv.index("--do")
        cmd = sys.argv[i + 1] if i + 1 < len(sys.argv) else ""
        if cmd in COMMANDS:
            GLib.idle_add(lambda: daemon.handle(cmd) or False)
    try:
        Gtk.main()
    finally:
        mine = False
        try:
            mine = PID_FILE.read_text() == str(os.getpid())
            if mine:
                PID_FILE.unlink()
        except OSError:
            pass
        if mine:  # a successor binds its own socket; don't remove that one
            try:
                CONTROL_SOCK.unlink()
            except OSError:
                pass
        sock.close()


if __name__ == "__main__":
    main()
