"""The daemon ("daemon" mode): the one process that drives each account's browser.

The CLI and the MCP server send it requests over a Unix socket (see
transport.daemon_call). It sends each one from inside a headless browser that is
signed in, so cookies, short-lived tokens and anything else the browser keeps stay
where the site expects them. Only one process ever opens a profile, so there are no
profile-lock problems.

Ops (one JSON line each way):
  ping                                         -> "pong"
  status                                       -> {accounts: {label: {open, paused}}}
  request {account, method, url, json_body?, headers?, request_timeout?}
                                               -> {status, headers, body_b64}
  pause   {account}   close that browser and keep it closed (for an interactive login)
  resume  {account}
  watch   {account, seconds?}                  keep the account's events page open for the push
                                               sources (core/events.py) -> {push, page, until}
  unwatch {account}

A browser opens on first use and closes after <NAME>_IDLE seconds idle (default 300).
While someone watches (or `config watch true`), the browser stays open with one more page,
settings.EVENTS_PAGE: the push sources listen to it, and their events go into the event log.
Run it with `myservice daemon run`, or under launchd with `myservice daemon install`.
"""
import asyncio
import base64
import json
import os
import signal
import sys
import time

from playwright.async_api import async_playwright

from . import bridge
from . import events
from . import settings
from . import state
from .login import LAUNCH_ARGS
from .transport import build_url, host_of, login_hint

IDLE_SECONDS = float(state.env("IDLE", "300"))
WATCH_TICK = 5.0     # how often the watch loop looks at the events pages
WATCH_RETRY = 30.0   # how long to wait after an events page failed to open


def log(msg):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", file=sys.stderr, flush=True)


class Paused(Exception):
    pass


class SessionExpired(Exception):
    pass


def strip_locks(profile):
    """Remove a crashed browser's lock files. Safe here: only the daemon opens this profile."""
    for lock in list(profile.glob("Singleton*")):
        try:
            lock.unlink()
        except OSError:
            pass


class Browser:
    """One account's headless browser, and the values HARVEST_JS read from it."""

    def __init__(self, label):
        self.label = label
        self.ctx = None
        self.extra = {}
        self.paused = False
        self.lock = asyncio.Lock()
        self.last = 0.0
        self.lease = 0.0  # loop time until which someone wants the events page open
        self.watcher = Watcher(self)

    def account(self) -> dict:
        a = state.find_account(self.label)
        if not a:
            raise SessionExpired(f"No saved account {self.label!r}. {login_hint({'label': self.label})}")
        return a

    async def open(self, pw):
        if self.paused:
            raise Paused(f"account {self.label!r} is paused for a login; retry shortly")
        if self.ctx is None:
            account = self.account()
            profile = state.profile_dir(self.label)
            profile.mkdir(parents=True, exist_ok=True)
            strip_locks(profile)
            kwargs = dict(headless=True, viewport={"width": 1280, "height": 900}, args=LAUNCH_ARGS)
            channel = account.get("channel", state.channel())
            if channel:
                kwargs["channel"] = channel
            self.ctx = await pw.chromium.launch_persistent_context(str(profile), **kwargs)
            await self.sign_in(account)

    async def sign_in(self, account):
        """Load the site so the identity provider can renew the session, then read the extra values."""
        page = self.ctx.pages[0] if self.ctx.pages else await self.ctx.new_page()
        await page.goto(account["url"], wait_until="domcontentloaded", timeout=30000)
        for _ in range(20):  # an SSO round trip takes a few redirects
            if host_of(page.url) == account["host"]:
                break
            await page.wait_for_timeout(500)
        try:
            extra = await page.evaluate(settings.HARVEST_JS) if settings.HARVEST_JS else {}
        except Exception:
            extra = {}
        self.extra = extra if isinstance(extra, dict) else {}

    async def close(self):
        await self.watcher.stop()
        if self.ctx is not None:
            try:
                await self.ctx.close()
            except Exception:
                pass
        self.ctx, self.extra = None, {}

    async def fetch(self, method, url, json_body, headers, timeout):
        h = {**settings.auth_headers(self.extra), **(headers or {})}
        kwargs = dict(method=method, headers=h, max_redirects=0, timeout=timeout * 1000)
        if json_body is not None:
            kwargs["data"] = json.dumps(json_body)
            h["Content-Type"] = "application/json"
        r = await self.ctx.request.fetch(url, **kwargs)
        return r.status, dict(r.headers), await r.body()


class Watcher:
    """One account's events page, where the push sources listen. Start and stop it under
    the browser's lock."""

    def __init__(self, browser: Browser):
        self.b = browser
        self.page = None
        self.queue = None
        self.tasks = set()
        self.crashed = False
        self.opened_at = 0.0
        self.retry_at = 0.0
        self.error = None

    def running(self) -> bool:
        return self.page is not None and not self.page.is_closed() and not self.crashed

    def url(self, account) -> str:
        path = getattr(settings, "EVENTS_PAGE", None)
        return build_url(account["url"], path) if path else account["url"]

    async def start(self, pw):
        await self.stop()
        account = self.b.account()
        await self.b.open(pw)
        sources = events.push_sources()
        kinds = {s.kind for s in sources}
        self.queue = asyncio.Queue()
        self._spawn(self.consume())
        page = self.page = await self.b.ctx.new_page()
        self.crashed = False
        page.on("crash", lambda *_: setattr(self, "crashed", True))
        page.on("websocket", self.on_websocket)
        page.on("response", self.on_response)
        await page.expose_binding(bridge.BINDING, self.on_bridge)
        await page.add_init_script(script=bridge.script("notification" in kinds, "sse" in kinds))
        if getattr(settings, "EVENTS_JS", None):
            await page.add_init_script(script=settings.EVENTS_JS)
        url = self.url(account)
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        if host_of(page.url) != account["host"]:
            await self.b.sign_in(account)  # the session ended: renew it, then open the page again
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            if host_of(page.url) != account["host"]:
                await self.stop()
                raise SessionExpired(f"The events page {url} went to {host_of(page.url)}: signed out, and the "
                                     f"browser could not renew the session. {login_hint(account)}")
        self.opened_at = asyncio.get_running_loop().time()
        self.error = None
        log(f"{self.b.label}: listening on {url} for {', '.join(s.name for s in sources)}")

    async def stop(self):
        for t in list(self.tasks):
            t.cancel()
        self.tasks.clear()
        page, self.page = self.page, None
        if page is not None and not page.is_closed():
            try:
                await page.close()
            except Exception:
                pass

    def left_the_site(self) -> bool:
        try:
            return host_of(self.page.url) != self.b.account()["host"]
        except Exception:
            return True

    def _spawn(self, coro):
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _put(self, source, payload):
        if self.queue is not None:
            self.queue.put_nowait((source, payload))

    # What the page hears. Each handler only queues; consume() parses in order.
    def on_bridge(self, caller, kind, name, payload):
        try:  # only frames on the service's host: not an ad or another site's iframe
            if host_of(caller["frame"].url) != self.b.account()["host"]:
                return
        except Exception:
            return
        url = payload.get("url", "") if isinstance(payload, dict) else ""
        for s in events.push_sources():
            if s.kind == kind and (kind != "emit" or s.name == name) and (kind != "sse" or s.matches(url)):
                self._put(s, payload)

    def on_websocket(self, ws):
        for s in events.push_sources():
            if s.kind == "websocket" and s.matches(ws.url):
                ws.on("framereceived", lambda payload, s=s: self._put(s, payload))

    def on_response(self, response):
        sources = [s for s in events.push_sources() if s.kind == "response" and s.matches(response.url)]
        if sources and "event-stream" not in (response.headers.get("content-type") or ""):
            self._spawn(self.read_response(sources, response))

    async def read_response(self, sources, response):
        try:
            text = await response.text()
        except Exception:
            return  # the page went away
        try:
            body = json.loads(text)
        except ValueError:
            body = text
        for s in sources:
            self._put(s, body)

    async def consume(self):
        while True:
            source, payload = await self.queue.get()
            try:
                found = source.fn(payload)
                if found:
                    await asyncio.to_thread(events.append, self.b.label, source.name, found)
            except Exception as e:  # noqa: BLE001 - one bad message must not stop the page
                log(f"{self.b.label}: event source {source.name} failed: {type(e).__name__}: {e}")


class Daemon:
    def __init__(self):
        self.pw = None
        self.browsers = {}

    def browser(self, label) -> Browser:
        if not state.valid_label(label or ""):
            raise ValueError(f"not a valid account label: {label!r}")
        return self.browsers.setdefault(label, Browser(label))

    async def op_ping(self):
        return "pong"

    async def op_status(self):
        now = asyncio.get_running_loop().time()
        return {"accounts": {k: {"open": b.ctx is not None, "paused": b.paused, "watching": b.watcher.running(),
                                 "watch_seconds_left": max(0, round(b.lease - now)), "watch_error": b.watcher.error}
                             for k, b in self.browsers.items()},
                "idle_seconds": IDLE_SECONDS, "watch_always": state.watch_always(),
                "push_sources": [s.name for s in events.push_sources()]}

    async def op_request(self, account, method="GET", url="", json_body=None, headers=None, request_timeout=30):
        b = self.browser(account)
        saved = b.account()
        if host_of(url) != saved["host"]:
            raise ValueError(f"{url} is not on {saved['host']}; the daemon only sends requests to the account's host")
        async with b.lock:
            b.last = asyncio.get_running_loop().time()
            await b.open(self.pw)
            status, rh, body = await b.fetch(method, url, json_body, headers, request_timeout)
            if settings.signed_out(status, rh):
                await b.sign_in(saved)  # one renewal through the identity provider
                status, rh, body = await b.fetch(method, url, json_body, headers, request_timeout)
                if settings.signed_out(status, rh):
                    raise SessionExpired(f"HTTP {status}: signed out, and the browser could not renew the session. "
                                         f"{login_hint(saved)}")
            b.last = asyncio.get_running_loop().time()
        return {"status": status, "headers": rh, "body_b64": base64.b64encode(body).decode()}

    async def op_pause(self, account):
        b = self.browser(account)
        async with b.lock:
            b.paused = True
            await b.close()
        return "paused"

    async def op_watch(self, account, seconds=events.LEASE_SECONDS):
        b = self.browser(account)
        saved = b.account()
        sources = events.push_sources()
        if not sources:
            return {"push": [], "page": None, "until": None}
        loop = asyncio.get_running_loop()
        b.lease = max(b.lease, loop.time() + min(float(seconds), 3600.0))
        async with b.lock:
            if not b.watcher.running():
                await b.watcher.start(self.pw)
            b.last = loop.time()
        return {"push": [s.name for s in sources], "page": b.watcher.url(saved),
                "until": time.time() + (b.lease - loop.time())}

    async def op_unwatch(self, account):
        b = self.browser(account)
        b.lease = 0.0
        if not state.watch_always():
            async with b.lock:
                await b.watcher.stop()
        return "unwatched"

    async def watch_loop(self):
        """Keep each wanted events page open: start it, restart it when it closed, crashed
        or left the site, reload it every EVENTS_RELOAD seconds; stop it when nobody wants it."""
        while True:
            await asyncio.sleep(WATCH_TICK)
            if not events.push_sources():
                continue
            loop = asyncio.get_running_loop()
            now = loop.time()
            wanted = {a["label"] for a in state.accounts()} if state.watch_always() else set()
            wanted |= {label for label, b in self.browsers.items() if b.lease > now}
            for label in wanted | set(self.browsers):
                b = self.browser(label)
                w = b.watcher
                if b.paused or b.lock.locked():
                    continue
                try:
                    if label not in wanted:
                        if w.page is not None:
                            async with b.lock:
                                await w.stop()
                                b.last = now
                        continue
                    reload = getattr(settings, "EVENTS_RELOAD", None)
                    stale = w.running() and (w.left_the_site() or (reload and now - w.opened_at > reload))
                    if (not w.running() or stale) and now >= w.retry_at:
                        async with b.lock:
                            await w.start(self.pw)
                            b.last = loop.time()
                    elif w.running():
                        b.last = now  # an open events page keeps the browser from going idle
                except Exception as e:  # noqa: BLE001 - try again later
                    w.error, w.retry_at = f"{type(e).__name__}: {e}", now + WATCH_RETRY
                    log(f"{label}: events page failed, retry in {int(WATCH_RETRY)}s: {w.error}")

    async def op_resume(self, account):
        self.browser(account).paused = False
        return "resumed"

    async def idle_loop(self):
        while True:
            await asyncio.sleep(min(30.0, IDLE_SECONDS))
            now = asyncio.get_running_loop().time()
            for b in list(self.browsers.values()):
                if b.watcher.running():
                    continue
                if b.ctx is not None and not b.lock.locked() and now - b.last > IDLE_SECONDS:
                    async with b.lock:
                        await b.close()

    async def handle(self, reader, writer):
        try:
            line = await reader.readline()
            if not line:
                return
            req = json.loads(line)
            handler = getattr(self, f"op_{req.get('op', '')}", None)
            if handler is None:
                raise ValueError(f"unknown op {req.get('op')!r}")
            resp = {"ok": True, "data": await handler(**(req.get("args") or {}))}
        except Paused as e:
            resp = {"ok": False, "error": "paused", "message": str(e)}
        except SessionExpired as e:
            resp = {"ok": False, "error": "session_expired", "message": str(e)}
        except Exception as e:  # noqa: BLE001 - every failure goes back to the caller
            resp = {"ok": False, "error": "error", "message": f"{type(e).__name__}: {e}"}
        try:
            writer.write((json.dumps(resp) + "\n").encode())
            await writer.drain()
        finally:
            writer.close()

    async def shutdown(self):
        for b in self.browsers.values():
            await b.close()
        if self.pw is not None:
            await self.pw.stop()


async def serve():
    daemon = Daemon()
    events.load_sources()
    daemon.pw = await async_playwright().start()
    path = state.socket_path()
    state.ensure_dir()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()  # a stale socket from an earlier run
    old_umask = os.umask(0o177)  # the socket is user-only: it can act as you on the service
    try:
        server = await asyncio.start_unix_server(daemon.handle, path=str(path))
    finally:
        os.umask(old_umask)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    idle = asyncio.create_task(daemon.idle_loop())
    watch = asyncio.create_task(daemon.watch_loop())
    print(f"{settings.NAME} daemon listening on {path}", flush=True)
    async with server:
        await stop.wait()
    idle.cancel()
    watch.cancel()
    await daemon.shutdown()
    try:
        path.unlink()
    except OSError:
        pass


def main():
    asyncio.run(serve())


if __name__ == "__main__":
    main()
