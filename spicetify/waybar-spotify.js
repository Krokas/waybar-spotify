// waybar-spotify bridge: a Spicetify extension that lets the waybar-spotify
// panel read the queue and remove or reorder songs in it, which Spotify's Web
// API cannot do. It connects to the panel's process over a WebSocket on
// 127.0.0.1 (BRIDGE_PORT in spotify-popup.py) and does nothing else: while the
// panel's process isn't running it just retries now and then.
//
// Install: see "Remove and reorder (optional)" in the README.

(function waybarSpotify() {
  const PORT = 8899;
  const RETRY_MAX_MS = 15000;

  // Spicetify fills these in after the extension starts; the bridge
  // connects regardless, and says in its hello whether they are there.
  const ready = () => !!(window.Spicetify?.Platform?.PlayerAPI && window.Spicetify?.Queue);
  const player = () => Spicetify.Platform.PlayerAPI;

  let ws = null;
  let delay = 1000;
  let revision = null;

  // spotify:image:ID -> https URL the panel can download
  const imageUrl = (uri) =>
    uri && uri.startsWith("spotify:image:")
      ? "https://i.scdn.co/image/" + uri.slice("spotify:image:".length)
      : uri || null;

  const artistsOf = (m) => {
    const out = [];
    for (let i = 0; ; i++) {
      const sfx = i ? ":" + i : "";
      const name = m["artist_name" + sfx];
      if (!name) break;
      out.push([name, m["artist_uri" + sfx] || null]);
    }
    return out;
  };

  const describe = (t) => {
    const ct = t.contextTrack || t;
    const m = ct.metadata || {};
    return {
      uri: ct.uri,
      uid: ct.uid || null,
      provider: t.provider || null,
      title: m.title || "",
      artists: artistsOf(m),
      album_uri: m.album_uri || null,
      duration: Math.round((Number(m.duration) || 0) / 1000),
      thumb: imageUrl(m.image_small_url || m.image_url),
    };
  };

  // What Spotify will play next, as its own queue view lists it.
  const upcoming = () =>
    (Spicetify.Queue.nextTracks || []).filter((t) => {
      const uri = t?.contextTrack?.uri;
      return (
        uri &&
        !uri.startsWith("spotify:delimiter") &&
        !(t.removed && t.removed.length) &&
        !(t.blocked && t.blocked.length)
      );
    });

  const find = (uid, uri) => {
    const list = upcoming();
    return (
      list.find((t) => uid && t.contextTrack.uid === uid) ||
      list.find((t) => t.contextTrack.uri === uri)
    );
  };
  const ref = (t) => ({ uri: t.contextTrack.uri, uid: t.contextTrack.uid || null });

  const ops = {
    async queue({ limit = 20 } = {}) {
      return {
        revision: String(Spicetify.Queue.queueRevision ?? ""),
        current: Spicetify.Queue.track ? describe(Spicetify.Queue.track) : null,
        items: upcoming().slice(0, limit).map(describe),
      };
    },
    async remove({ uid, uri }) {
      const t = find(uid, uri);
      if (!t) throw new Error("not in the queue any more");
      await player().removeFromQueue([ref(t)]);
      return true;
    },
    // Add songs to the end of the queue, in order, in one go.
    async add({ uris }) {
      await player().addToQueue(uris.map((uri) => ({ uri })));
      return uris.length;
    },
    // Move one song before or after another (both by uid, uri as fallback).
    async move({ uid, uri, before, after }) {
      const t = find(uid, uri);
      const anchor = before ? find(before.uid, before.uri) : find(after.uid, after.uri);
      if (!t || !anchor) throw new Error("not in the queue any more");
      await player().reorderQueue([ref(t)], before ? { before: ref(anchor) } : { after: ref(anchor) });
      return true;
    },
    // Developer aid: what this Spotify version offers (works before ready).
    async probe() {
      const S = window.Spicetify || {};
      const p = S.Platform?.PlayerAPI;
      return {
        ready: ready(),
        spicetify: Object.keys(S),
        platform: S.Platform ? Object.keys(S.Platform) : null,
        playerApi: p ? Object.getOwnPropertyNames(Object.getPrototypeOf(p)) : null,
        queueKeys: S.Queue ? Object.keys(S.Queue) : null,
        sample: JSON.parse(JSON.stringify(S.Queue?.nextTracks?.slice(0, 3) ?? null,
          (_k, v) => (typeof v === "bigint" ? String(v) : v))),
      };
    },
  };

  const send = (msg) => {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg));
  };

  function connect() {
    ws = new WebSocket(`ws://127.0.0.1:${PORT}/`);
    ws.onopen = () => {
      delay = 1000;
      send({ event: "hello", version: 1, ready: ready() });
    };
    ws.onmessage = async (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      const op = ops[msg.op];
      if (!ready() && msg.op !== "probe") {
        send({ id: msg.id, error: "Spicetify isn't ready in Spotify" });
        return;
      }
      if (!op) {
        send({ id: msg.id, error: "unknown op " + msg.op });
        return;
      }
      try {
        send({ id: msg.id, data: await op(msg.args || {}) });
      } catch (e) {
        send({ id: msg.id, error: String(e?.message || e) });
      }
    };
    ws.onclose = () => {
      ws = null;
      setTimeout(connect, delay);
      delay = Math.min(delay * 2, RETRY_MAX_MS);
    };
    ws.onerror = () => {}; // onclose follows
  }

  // Tell the panel when the queue changes, wherever it was changed.
  setInterval(() => {
    const rev = window.Spicetify?.Queue?.queueRevision;
    if (rev !== revision) {
      revision = rev;
      send({ event: "queue" });
    }
  }, 1000);

  connect();
})();
