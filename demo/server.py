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

Standard library only. Everything is in memory and is gone when the server stops.
"""
import argparse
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
        return sid

    def _add(self, user, title, body, updated=None):
        nid = str(self.next_id)
        self.next_id += 1
        self.notes[user][nid] = {"id": nid, "title": title, "body": body, "updated": updated or time.time()}
        return self.notes[user][nid]

    def add(self, user, title, body):
        with self.lock:
            return self._add(user, title, body)


STORE = Store()

PAGE = """<!doctype html><meta charset=utf-8><title>Demo Notes</title>
<style>body{{font:16px/1.5 system-ui;max-width:40rem;margin:3rem auto;padding:0 1rem}}li{{cursor:pointer}}</style>
<h1>Demo Notes</h1><p>Signed in as <b>{user}</b>.</p>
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
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        s = self.session()
        if url.path == "/":
            if s is None:
                user = STORE.remember.get(self.cookies().get("demo_remember", ""))
                if user is None:
                    return self.redirect("/login")
                sid = STORE.new_session(user)  # "remember this device": signed in again, no form
                return self.redirect("/", [self.session_cookie(sid)])
            return self.send(200, PAGE.format(user=html.escape(s["user"]), csrf=json.dumps(s["csrf"])), "text/html")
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
