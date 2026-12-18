#!/usr/bin/env python3
"""Demo Notes: a small local site that behaves like the services this template is for.

    python demo/server.py            # http://127.0.0.1:8765, sign in with any name and the password "demo"

What it imitates:
- A login form. Signing in sets a session cookie (gone when the browser closes) and a
  "remember me" cookie (30 days), like an identity provider's "remember this device".
- Opening the site with only the remember cookie signs you in again with no form. That
  is what lets `refresh` renew a session headless.
- The page keeps a CSRF token in a JavaScript global (window.DEMO_CSRF) and sends it as
  X-CSRF-Token. Writes need it. settings.HARVEST_JS reads it.
- A JSON API that answers 401 when the session is gone and never renews it by itself.
- POST /_demo/expire ends every session, to try the silent refresh.
- Alerts, on every channel a real site uses, so the event sources can be tested:
    GET  /api/notifications?since=ID   the bell: a list to poll, with a cursor
    GET  /api/longpoll?since=ID        a long-poll: answers when there is an alert (or after 20 s)
    GET  /api/stream?since=ID          Server-Sent Events ("event: alert"), read with EventSource
    GET  /api/feed?since=ID            the same stream, read with fetch() by the page
    GET  /api/live?since=ID            a WebSocket: one JSON text frame per alert
    GET  /live                         a page that uses all of them, shows a desktop
                                       notification per alert and counts them in #unread
    POST /_demo/alert {"title", "text", "user"?}   makes an alert (for every user, or one)
  Creating a note makes an alert too, and every new user starts with a "welcome" alert.

Standard library only. Everything is in memory and is gone when the server stops.
"""
import argparse
import base64
import hashlib
import html
import json
import secrets
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PASSWORD = "demo"


class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}   # sid -> {"user", "csrf"}
        self.remember = {}   # token -> user
        self.notes = {}      # user -> {id: note}
        self.next_id = 1
        self.alerts = {}     # user -> [alert], oldest first
        self.next_alert = 1
        self.changed = threading.Condition(self.lock)

    def new_session(self, user):
        sid, csrf = secrets.token_urlsafe(24), secrets.token_urlsafe(16)
        with self.lock:
            self.sessions[sid] = {"user": user, "csrf": csrf}
            if user not in self.notes:
                now = time.time()
                self.notes[user] = {}
                for i, (title, body) in enumerate([
                    ("Welcome", "This note comes from the demo site, through your saved session."),
                    ("Groceries", "Coffee, bread, lemons."),
                    ("Ideas", "Write a tool that reads my own data, through my own login."),
                ]):
                    self._add(user, title, body, now - 3600 * (3 - i))
                self._alert(user, "welcome", "Welcome to Demo Notes", "Your notes are ready.")
        return sid

    def _add(self, user, title, body, updated=None):
        nid = str(self.next_id)
        self.next_id += 1
        self.notes[user][nid] = {"id": nid, "title": title, "body": body, "updated": updated or time.time()}
        return self.notes[user][nid]

    def add(self, user, title, body):
        with self.lock:
            note = self._add(user, title, body)
            self._alert(user, "note.created", f"New note: {title}", body[:100])
            return note

    def _alert(self, user, kind, title, text=""):
        alert = {"id": str(self.next_alert), "type": kind, "title": title, "text": text, "time": time.time()}
        self.next_alert += 1
        self.alerts.setdefault(user, []).append(alert)
        self.changed.notify_all()
        return alert

    def alert(self, title, text="", user=None, kind="alert"):
        """An alert for one user, or for every user the demo knows."""
        with self.lock:
            return [self._alert(u, kind, title, text) for u in ([user] if user else list(self.notes))]

    def alerts_after(self, user, since) -> list:
        return [a for a in self.alerts.get(user, []) if int(a["id"]) > since]

    def last_alert(self, user) -> int:
        with self.lock:
            items = self.alerts.get(user, [])
            return int(items[-1]["id"]) if items else 0

    def wait_alerts(self, user, since, timeout) -> list:
        with self.changed:
            self.changed.wait_for(lambda: self.alerts_after(user, since), timeout)
            return self.alerts_after(user, since)


STORE = Store()

PAGE = """<!doctype html><meta charset=utf-8><title>Demo Notes</title>
<style>body{{font:16px/1.5 system-ui;max-width:40rem;margin:3rem auto;padding:0 1rem}}li{{cursor:pointer}}</style>
<h1>Demo Notes</h1><p>Signed in as <b>{user}</b>.</p>
<p><a href=/live>Alerts</a></p>
<ul id=notes></ul><pre id=note></pre>
<script>
window.DEMO_CSRF = {csrf};
const api = (path) => fetch(path, {{headers: {{"X-CSRF-Token": window.DEMO_CSRF}}}}).then(r => r.json());
api("/api/notes").then(d => {{
  for (const n of d.notes) {{
    const li = document.createElement("li"); li.textContent = n.title;
    li.onclick = () => api("/api/notes/" + n.id).then(x => note.textContent = x.body);
    notes.append(li);
  }}
}});
</script>"""

LIVE = r"""<!doctype html><meta charset=utf-8><title>Demo Notes</title>
<style>body{{font:16px/1.5 system-ui;max-width:40rem;margin:3rem auto;padding:0 1rem}}</style>
<h1>Alerts <small>(<span id=unread>0</span> new)</small></h1><p>Signed in as <b>{user}</b>. <a href=/>Notes</a></p>
<ul id=alerts></ul>
<script>
// A real site uses one of these channels. The demo uses all of them, so every kind of
// event source has something to listen to. Each alert is shown once.
const since = {since}, seen = new Set();
let unread = 0;
const show = (a) => {{
  if (seen.has(a.id)) return;
  seen.add(a.id);
  const li = document.createElement("li"); li.textContent = a.title; alerts.prepend(li);
  unread += 1; document.getElementById("unread").textContent = String(unread);
  document.title = `(${{unread}}) Demo Notes`;
  if (window.Notification && Notification.permission === "granted")
    new Notification(a.title, {{body: a.text, tag: "demo-" + a.id}});
}};
if (window.Notification && Notification.permission === "default") Notification.requestPermission();

const ws = () => {{
  const s = new WebSocket(`${{location.protocol === "https:" ? "wss" : "ws"}}://${{location.host}}/api/live?since=${{since}}`);
  s.onmessage = (e) => show(JSON.parse(e.data));
  s.onclose = () => setTimeout(ws, 2000);
}};
ws();

new EventSource(`/api/stream?since=${{since}}`).addEventListener("alert", (e) => show(JSON.parse(e.data)));

(async () => {{
  const r = await fetch(`/api/feed?since=${{since}}`);
  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {{
    const {{value, done}} = await reader.read();
    if (done) break;
    buf += value;
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {{
      const block = buf.slice(0, i); buf = buf.slice(i + 2);
      const data = block.split("\n").filter(l => l.startsWith("data:")).map(l => l.slice(5).trim()).join("\n");
      if (data) show(JSON.parse(data));
    }}
  }}
}})();

(async () => {{
  let cursor = since;
  for (;;) {{
    try {{
      const d = await (await fetch(`/api/longpoll?since=${{cursor}}`)).json();
      d.events.forEach(show); cursor = d.cursor;
    }} catch (e) {{ await new Promise(r => setTimeout(r, 2000)); }}
  }}
}})();
</script>"""

LOGIN = """<!doctype html><meta charset=utf-8><title>Sign in · Demo Notes</title>
<style>body{{font:16px/1.5 system-ui;max-width:24rem;margin:4rem auto}}input{{display:block;margin:.3rem 0 1rem;width:100%}}</style>
<h1>Sign in</h1>{error}
<form method=post action=/login>
<label>Name <input name=username autocomplete=username required></label>
<label>Password <input name=password type=password autocomplete=current-password required></label>
<button>Sign in</button></form><p>Any name; the password is <code>demo</code>.</p>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "DemoNotes/1.0"

    def log_message(self, *args):
        pass

    # -- helpers --
    def cookies(self):
        c = SimpleCookie()
        c.load(self.headers.get("Cookie", ""))
        return {k: m.value for k, m in c.items()}

    def session(self):
        return STORE.sessions.get(self.cookies().get("demo_session", ""))

    def send(self, status, body=b"", ctype="application/json", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, where, headers=()):
        self.send(302, b"", "text/plain", [("Location", where), *headers])

    def session_cookie(self, sid):
        return ("Set-Cookie", f"demo_session={sid}; Path=/; HttpOnly; SameSite=Lax")

    # -- routes --
    def since(self, q, s):
        """Where a stream starts: ?since=, else Last-Event-ID, else now."""
        raw = q.get("since") or self.headers.get("Last-Event-ID")
        return int(raw) if raw and raw.isdigit() else STORE.last_alert(s["user"])

    def stream_alerts(self, s, since, write_alert, write_keepalive):
        """Write each new alert until the client goes away."""
        try:
            while True:
                items = STORE.wait_alerts(s["user"], since, 10)
                for a in items:
                    write_alert(a)
                    since = int(a["id"])
                if not items:
                    write_keepalive()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        self.close_connection = True

    def sse(self, s, since):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.close_connection = True

        def alert(a):
            self.wfile.write(f"id: {a['id']}\nevent: alert\ndata: {json.dumps(a)}\n\n".encode())
            self.wfile.flush()

        def keepalive():
            self.wfile.write(b": ping\n\n")
            self.wfile.flush()
        self.stream_alerts(s, since, alert, keepalive)

    def websocket(self, s, since):
        key = self.headers.get("Sec-WebSocket-Key")
        if (self.headers.get("Upgrade") or "").lower() != "websocket" or not key:
            return self.send(400, {"error": "this is a WebSocket"})
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        self.close_connection = True

        def frame(opcode, payload=b""):
            n = len(payload)
            head = bytes([0x80 | opcode])
            if n < 126:
                head += bytes([n])
            elif n < 65536:
                head += bytes([126]) + n.to_bytes(2, "big")
            else:
                head += bytes([127]) + n.to_bytes(8, "big")
            self.wfile.write(head + payload)
            self.wfile.flush()
        self.stream_alerts(s, since, lambda a: frame(0x1, json.dumps(a).encode()), lambda: frame(0x9))

    def page_session(self, path):
        """The session for a page, or a redirect: signs in again from the remember cookie."""
        s = self.session()
        if s is None:
            user = STORE.remember.get(self.cookies().get("demo_remember", ""))
            if user is None:
                self.redirect("/login")
                return None
            sid = STORE.new_session(user)  # "remember this device": signed in again, no form
            self.redirect(path, [self.session_cookie(sid)])
            return None
        return s

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        s = self.session()
        if url.path == "/":
            s = self.page_session("/")
            if s is not None:
                self.send(200, PAGE.format(user=html.escape(s["user"]), csrf=json.dumps(s["csrf"])), "text/html")
            return
        if url.path == "/live":
            s = self.page_session("/live")
            if s is not None:
                self.send(200, LIVE.format(user=html.escape(s["user"]), since=STORE.last_alert(s["user"])),
                          "text/html")
            return
        if url.path == "/login":
            return self.send(200, LOGIN.format(error=""), "text/html")
        if url.path.startswith("/api/"):
            if s is None:
                return self.send(401, {"error": "not signed in"})
            notes = STORE.notes.get(s["user"], {})
            if url.path == "/api/me":
                return self.send(200, {"user": s["user"].lower(), "name": s["user"]})
            if url.path == "/api/notes":
                items = sorted(notes.values(), key=lambda n: n["updated"], reverse=True)
                if q.get("q"):
                    needle = q["q"].lower()
                    items = [n for n in items if needle in n["title"].lower() or needle in n["body"].lower()]
                limit = max(1, min(int(q.get("limit") or 20), 100))
                return self.send(200, {"notes": [{k: n[k] for k in ("id", "title", "updated")} for n in items[:limit]]})
            if url.path.startswith("/api/notes/"):
                n = notes.get(url.path.rsplit("/", 1)[1])
                return self.send(200, n) if n else self.send(404, {"error": "no such note"})
            if url.path == "/api/notifications":
                since = int(q.get("since") or 0)
                with STORE.lock:
                    items = STORE.alerts_after(s["user"], since)[:50]
                return self.send(200, {"notifications": items, "cursor": items[-1]["id"] if items else str(since)})
            if url.path == "/api/longpoll":
                since = self.since(q, s)
                items = STORE.wait_alerts(s["user"], since, min(float(q.get("wait") or 20), 25))
                return self.send(200, {"events": items, "cursor": items[-1]["id"] if items else str(since)})
            if url.path in ("/api/stream", "/api/feed"):
                return self.sse(s, self.since(q, s))
            if url.path == "/api/live":
                return self.websocket(s, self.since(q, s))
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if url.path == "/login":
            form = dict(urllib.parse.parse_qsl(raw.decode()))
            user = (form.get("username") or "").strip()
            if not user or form.get("password") != PASSWORD:
                return self.send(200, LOGIN.format(error="<p style=color:#b00>Wrong password.</p>"), "text/html")
            sid, token = STORE.new_session(user), secrets.token_urlsafe(24)
            STORE.remember[token] = user
            return self.redirect("/", [self.session_cookie(sid),
                                       ("Set-Cookie", f"demo_remember={token}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax")])
        if url.path == "/_demo/expire":
            STORE.sessions.clear()
            return self.send(200, {"expired": True})
        if url.path == "/_demo/alert":
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self.send(400, {"error": "body is not JSON"})
            return self.send(200, {"alerts": STORE.alert(body.get("title") or "Alert", body.get("text") or "",
                                                         body.get("user"))})
        if url.path == "/_demo/forget":  # the identity provider forgets this device too
            STORE.sessions.clear()
            STORE.remember.clear()
            return self.send(200, {"forgotten": True})
        if url.path == "/api/notes":
            s = self.session()
            if s is None:
                return self.send(401, {"error": "not signed in"})
            if self.headers.get("X-CSRF-Token") != s["csrf"]:
                return self.send(400, {"error": "missing or wrong X-CSRF-Token"})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self.send(400, {"error": "body is not JSON"})
            if not body.get("title"):
                return self.send(400, {"error": "title is required"})
            return self.send(201, STORE.add(s["user"], body["title"], body.get("body", "")))
        return self.send(404, {"error": "not found"})


def make_server(port=8765, host="127.0.0.1"):
    return ThreadingHTTPServer((host, port), Handler)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    srv = make_server(args.port)
    print(f"Demo Notes on http://127.0.0.1:{args.port}  (any name, password: {PASSWORD})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
