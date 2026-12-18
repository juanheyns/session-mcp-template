"""The script the daemon (and capture) put into a page, to hear what Playwright cannot.

Playwright reports WebSocket frames and finished responses by itself. It does not report
Server-Sent Events while the stream is open, or the desktop notifications a page shows.
This script hands them to Python through one exposed function, BINDING:

    BINDING(kind, name, payload)
      "sse",          None,   {"url", "event", "data", "id"}    EventSource, and fetch() streams of text/event-stream
      "notification", None,   {"title", "body", "tag", "data", "icon", "url"}
      "emit",         <name>, <payload>                         window.__sessionEmit(name, payload), for settings.EVENTS_JS

The notification part replaces window.Notification and showNotification, and says that
permission is granted, so the page shows them to us and not on the screen.
"""
import json

BINDING = "__sessionBridge"

_JS = r"""
(() => {
  if (window.__sessionBridgeInstalled) return;
  window.__sessionBridgeInstalled = true;
  const CFG = __CFG__, B = __BINDING__, queue = [];
  const plain = (v) => { try { return JSON.parse(JSON.stringify(v === undefined ? null : v)); } catch (e) { return String(v); } };
  const send = (kind, name, payload) => {
    const args = [kind, name, plain(payload)];
    if (typeof window[B] === "function") window[B](...args).catch(() => {});
    else queue.push(args);
  };
  const flush = setInterval(() => {
    if (typeof window[B] !== "function") return;
    while (queue.length) window[B](...queue.shift()).catch(() => {});
    clearInterval(flush);
  }, 100);
  Object.defineProperty(window, "__sessionEmit", {value: (name, payload) => send("emit", String(name), payload)});

  if (CFG.notification) {
    const note = (title, o) => {
      o = o || {};
      send("notification", null, {title: String(title), body: o.body ?? null, tag: o.tag ?? null,
                                  data: o.data ?? null, icon: o.icon ?? null, url: location.href});
    };
    class SessionNotification extends EventTarget {
      constructor(title, options) {
        super();
        Object.assign(this, options || {}, {title});
        this.onclick = this.onclose = this.onerror = this.onshow = null;
        note(title, options);
      }
      close() {}
      static get permission() { return "granted"; }
      static requestPermission(cb) { if (cb) cb("granted"); return Promise.resolve("granted"); }
      static get maxActions() { return 2; }
    }
    window.Notification = SessionNotification;
    if (window.ServiceWorkerRegistration) {
      ServiceWorkerRegistration.prototype.showNotification = function (title, options) { note(title, options); return Promise.resolve(); };
      ServiceWorkerRegistration.prototype.getNotifications = function () { return Promise.resolve([]); };
    }
    if (navigator.permissions && navigator.permissions.query) {
      const query = navigator.permissions.query.bind(navigator.permissions);
      navigator.permissions.query = (d) => d && d.name === "notifications"
        ? Promise.resolve({name: "notifications", state: "granted", status: "granted", onchange: null,
                           addEventListener() {}, removeEventListener() {}})
        : query(d);
    }
  }

  if (CFG.sse) {
    const ES = window.EventSource;
    if (ES) {
      window.EventSource = class extends ES {
        constructor(url, init) {
          super(url, init);
          const abs = new URL(url, location.href).href, hooked = new Set();
          const hook = (type) => {
            if (hooked.has(type)) return;
            hooked.add(type);
            ES.prototype.addEventListener.call(this, type, (e) =>
              send("sse", null, {url: abs, event: type, data: e.data, id: e.lastEventId || null}));
          };
          hook("message");
          this.addEventListener = (type, listener, options) => { hook(type); return ES.prototype.addEventListener.call(this, type, listener, options); };
        }
      };
    }
    const readStream = async (stream, url) => {
      const reader = stream.pipeThrough(new TextDecoderStream()).getReader();
      let buf = "";
      for (;;) {
        const {value, done} = await reader.read();
        if (done) return;
        buf += value.replace(/\r\n?/g, "\n");
        let i;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          const block = buf.slice(0, i); buf = buf.slice(i + 2);
          let event = "message", id = null; const data = [];
          for (const line of block.split("\n")) {
            if (!line || line.startsWith(":")) continue;
            const c = line.indexOf(":"), field = c < 0 ? line : line.slice(0, c);
            const v = c < 0 ? "" : line.slice(c + 1).replace(/^ /, "");
            if (field === "data") data.push(v); else if (field === "event") event = v; else if (field === "id") id = v;
          }
          if (data.length) send("sse", null, {url, event, data: data.join("\n"), id});
        }
      }
    };
    const origFetch = window.fetch;
    window.fetch = async function (...args) {
      const r = await origFetch.apply(this, args);
      try {
        if (r.body && (r.headers.get("content-type") || "").includes("text/event-stream")) {
          const [mine, theirs] = r.body.tee();
          readStream(mine, r.url).catch(() => {});
          const copy = new Response(theirs, {status: r.status, statusText: r.statusText, headers: r.headers});
          Object.defineProperty(copy, "url", {value: r.url});
          return copy;
        }
      } catch (e) {}
      return r;
    };
  }
})();
"""


def script(notification: bool, sse: bool) -> str:
    return (_JS.replace("__CFG__", json.dumps({"notification": notification, "sse": sse}))
               .replace("__BINDING__", json.dumps(BINDING)))
