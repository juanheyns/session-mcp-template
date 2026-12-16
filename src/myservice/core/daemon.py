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

A browser opens on first use and closes after <NAME>_IDLE seconds idle (default 300).
Run it with `myservice daemon run`, or under launchd with `myservice daemon install`.
"""
import asyncio
import base64
import json
import os
import signal

from playwright.async_api import async_playwright

from . import settings
from . import state
from .login import LAUNCH_ARGS
from .transport import host_of, login_hint

IDLE_SECONDS = float(state.env("IDLE", "300"))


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
        return {"accounts": {k: {"open": b.ctx is not None, "paused": b.paused} for k, b in self.browsers.items()},
                "idle_seconds": IDLE_SECONDS}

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

    async def op_resume(self, account):
        self.browser(account).paused = False
        return "resumed"

    async def idle_loop(self):
        while True:
            await asyncio.sleep(min(30.0, IDLE_SECONDS))
            now = asyncio.get_running_loop().time()
            for b in list(self.browsers.values()):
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
    print(f"{settings.NAME} daemon listening on {path}", flush=True)
    async with server:
        await stop.wait()
    idle.cancel()
    await daemon.shutdown()
    try:
        path.unlink()
    except OSError:
        pass


def main():
    asyncio.run(serve())


if __name__ == "__main__":
    main()
