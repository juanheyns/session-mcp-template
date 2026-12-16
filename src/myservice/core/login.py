"""Sign in with a real browser, and renew the session later without you.

This module and the daemon are the only parts that need Playwright.

`harvest` opens a visible browser with the account's own profile. You sign in as you
always do (SSO, MFA, "remember this device"). It waits until settings.WHOAMI_PATH
answers, then saves the cookies and the values from settings.HARVEST_JS.

`refresh` does the same headless, from that profile, with no input. It works while the
identity provider still remembers the profile; after that, `login` again.
"""
import select
import sys
import time

from playwright.sync_api import sync_playwright

from . import settings
from . import state
from .transport import build_url, host_of, login_hint


class LoginRequired(RuntimeError):
    """Signing in needs the user (a password or MFA), or did not finish in time."""


LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled"]


def launch(p, profile, channel: str, headless: bool):
    """A persistent browser context on one account's profile."""
    profile.mkdir(parents=True, exist_ok=True)
    kwargs = dict(headless=headless, viewport={"width": 1280, "height": 900}, args=LAUNCH_ARGS)
    if channel:
        kwargs["channel"] = channel
    try:
        return p.chromium.launch_persistent_context(str(profile), **kwargs)
    except Exception as e:
        if "ProcessSingleton" in str(e) or "SingletonLock" in str(e) or "already in use" in str(e):
            raise LoginRequired(f"the browser profile {profile} is open in another window; close it and retry")
        raise


def unheadless(ctx, page):
    """Headless Chrome says "HeadlessChrome" in its user agent, and some identity
    providers refuse it. Present the normal user agent instead."""
    try:
        ua = page.evaluate("() => navigator.userAgent")
        if "Headless" in ua:
            ctx.new_cdp_session(page).send("Network.setUserAgentOverride",
                                           {"userAgent": ua.replace("HeadlessChrome", "Chrome")})
    except Exception:
        pass


def site_cookies(ctx, host: str) -> list:
    """The browser's cookies that the service's host would receive."""
    out = []
    for c in ctx.cookies():
        domain = (c.get("domain") or "").lower()
        if domain.startswith("."):
            if host == domain[1:] or host.endswith(domain):
                out.append(c)
        elif domain == host:
            out.append(c)
    return out


def probe(ctx, url: str, extra: dict) -> dict | None:
    """The signed-in identity, from WHOAMI_PATH through the browser's own cookies, or None."""
    try:
        r = ctx.request.get(build_url(url, settings.WHOAMI_PATH), headers=settings.auth_headers(extra),
                            max_redirects=0, timeout=10000)
    except Exception:
        return None
    if r.status != 200 or settings.signed_out(r.status, r.headers):
        return None
    try:
        who = settings.identity(r.json())
    except Exception:
        return None
    return who if who.get("user") else None


def harvest_extra(page) -> dict:
    try:
        extra = page.evaluate(settings.HARVEST_JS) if settings.HARVEST_JS else {}
        return extra if isinstance(extra, dict) else {}
    except Exception:
        return {}


def harvest(url: str | None = None, label: str = "default", channel: str | None = None,
            timeout: float = 600, headless: bool = False, on_page=None) -> dict:
    """Interactive sign-in for one account; saves and returns the account record.

    `on_page(page)` runs once the page is open; tests use it to fill the demo's form."""
    url = (url or settings.BASE_URL).rstrip("/")
    host = host_of(url)
    channel = state.channel() if channel is None else channel
    profile = state.profile_dir(label)
    _pause_daemon(label)
    try:
        with sync_playwright() as p:
            ctx = launch(p, profile, channel, headless=headless)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(url)
                if on_page:
                    on_page(page)
                else:
                    print(f"\nA browser window is open at {url} (account {label!r}).\n"
                          f"Sign in as you always do. This continues by itself once you are in,\n"
                          f"or press Enter here when the site has loaded.\n")
                who, deadline = None, time.monotonic() + timeout
                while who is None:
                    if time.monotonic() > deadline:
                        raise LoginRequired(f"not signed in after {int(timeout)}s")
                    if not ctx.pages:
                        raise LoginRequired("the browser window was closed before sign-in finished")
                    page = ctx.pages[-1]
                    try:
                        extra = harvest_extra(page) if host_of(page.url) == host else {}
                    except Exception:
                        extra = {}  # the page closed or is navigating
                    who = probe(ctx, url, extra)
                    if who is None and _enter_pressed():
                        # Before WHOAMI_PATH is right (a new fork), trust the user and save anyway.
                        print(f"Could not confirm the sign-in with {settings.WHOAMI_PATH}; saving the session anyway.")
                        who = {"user": None, "name": None}
                    if who is None:
                        time.sleep(1)
                if host_of(page.url) != host:
                    page.goto(url, wait_until="domcontentloaded")
                page.wait_for_load_state("domcontentloaded")
                extra = harvest_extra(page)
                cookies = site_cookies(ctx, host)
            finally:
                ctx.close()
    finally:
        _resume_daemon(label)

    account = {"label": label, "url": url, "host": host, "cookies": cookies, "extra": extra,
               "user": who.get("user"), "name": who.get("name"), "channel": channel,
               "saved_at": time.time()}
    state.save_account(account, make_default=(label == "default" or not state.accounts()))
    return account


def _enter_pressed() -> bool:
    try:
        if sys.stdin.isatty() and select.select([sys.stdin], [], [], 0)[0]:
            sys.stdin.readline()
            return True
    except (OSError, ValueError):
        pass  # no usable stdin (Windows console, a pipe): wait for WHOAMI_PATH only
    return False


# Visible fields that mean the sign-in page wants someone to type.
INPUT_FIELDS = "input[type=password], input[autocomplete=username], input[autocomplete=current-password]"


def refresh(account: dict, timeout: float = 30) -> dict:
    """Silent re-login from the saved profile: a fresh session with no input, saved and
    returned. Raises LoginRequired if the sign-in page wants a password or MFA."""
    label, url, host = account["label"], account["url"], account["host"]
    profile = state.profile_dir(label)
    if not profile.is_dir():
        raise LoginRequired(f"there is no saved browser profile for {label!r}")

    # One browser per profile: a second caller waits, then takes the first one's result.
    with state.file_lock(f"login-{label}", timeout=timeout + 30):
        saved = state.find_account(label)
        if saved and saved.get("saved_at") != account.get("saved_at"):
            return saved
        fresh = None
        with sync_playwright() as p:
            ctx = launch(p, profile, account.get("channel", state.channel()), headless=True)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                unheadless(ctx, page)
                page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
                deadline, asking = time.monotonic() + timeout, (None, 0)
                while time.monotonic() < deadline:
                    try:
                        if host_of(page.url) == host:
                            extra = harvest_extra(page)
                            who = probe(ctx, url, extra)
                            if who:
                                fresh = {**account, "cookies": site_cookies(ctx, host), "extra": extra,
                                         "user": who.get("user"), "name": who.get("name"),
                                         "saved_at": time.time()}
                                break
                        # A sign-in field that stays on the same page means someone has to type.
                        if page.locator(INPUT_FIELDS).first.is_visible():
                            asking = (page.url, asking[1] + 1 if asking[0] == page.url else 1)
                            if asking[1] >= 3:
                                raise LoginRequired(f"{host_of(page.url)} is asking you to sign in")
                        else:
                            asking = (None, 0)
                    except LoginRequired:
                        raise
                    except Exception:
                        pass  # the page is navigating; look again
                    page.wait_for_timeout(500)
            finally:
                ctx.close()
        if fresh is None:
            raise LoginRequired(f"sign-in did not finish within {int(timeout)}s")
        if state.save_account(fresh, expect_saved_at=account.get("saved_at")):
            return fresh
        return state.find_account(label) or fresh


def _pause_daemon(label):
    if settings.MODE != "daemon":
        return
    from .transport import ServiceError, daemon_call
    try:
        daemon_call("pause", timeout=30, account=label)
    except ServiceError:
        pass  # not running: nothing holds the profile


def _resume_daemon(label):
    if settings.MODE != "daemon":
        return
    from .transport import ServiceError, daemon_call
    try:
        daemon_call("resume", timeout=10, account=label)
    except ServiceError:
        pass


__all__ = ["harvest", "refresh", "LoginRequired", "launch", "login_hint"]
