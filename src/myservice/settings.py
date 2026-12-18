"""What this tool talks to. A fork changes this file, api.py and tools.py; core/ stays as it is.

Everything here describes the service: where it is, how to tell you are signed in,
and what extra the browser has to hand over besides its cookies. The template ships
pointed at the demo site in demo/server.py, so it works before you change anything.
"""
import os

# The command name, the MCP server name and the name of the state folder.
NAME = "myservice"
# How people call the service in messages and the README.
TITLE = "Demo Notes"

# Where the service is. `login --url` can add more accounts on other hosts (tenants, instances).
BASE_URL = os.environ.get("MYSERVICE_URL", "http://127.0.0.1:8765")

# How a request reaches the service:
#   "session": `login` saves the browser's cookies once, and every call is plain HTTP
#              with those cookies. Simple, fast, no process to keep running.
#   "daemon":  one long-running process keeps a headless browser signed in, and every
#              call goes through it. Use it when the site's tokens are short-lived or tied
#              to the browser, so saved cookies stop working within minutes.
MODE = os.environ.get("MYSERVICE_MODE", "session")

# A cheap GET that answers 200 with JSON only when you are signed in. `login` waits
# for it, `whoami` shows it, and a silent refresh only counts once it answers.
WHOAMI_PATH = "/api/me"


def identity(data) -> dict:
    """Turn the WHOAMI_PATH answer into {"user": ..., "name": ...}."""
    data = data if isinstance(data, dict) else {}
    return {"user": data.get("user"), "name": data.get("name")}


# JavaScript that runs on the signed-in page and returns a dict of extra values the API
# needs besides cookies: a CSRF token in a page global, a bearer token in localStorage.
# The result is saved with the account as "extra", and passed to auth_headers below.
HARVEST_JS = "() => ({ csrf: window.DEMO_CSRF || null })"


def auth_headers(extra: dict) -> dict:
    """Headers to send with every API request, built from the harvested extra values."""
    headers = {"Accept": "application/json"}
    if extra.get("csrf"):
        headers["X-CSRF-Token"] = extra["csrf"]
    return headers


def signed_out(status: int, headers: dict) -> bool:
    """True when an answer means the session is gone. Redirects are not followed:
    an API that redirects is nearly always sending you to a login page."""
    return status in (401, 403) or 300 <= status < 400


# Which responses `capture` records, by host. None means the host of the account's URL.
CAPTURE_HOSTS = None

# -- events (see events.py) ---------------------------------------------------------------
# The page the daemon keeps open for push sources, while someone watches: one that opens
# the site's live channel (WebSocket, Server-Sent Events, long-poll) or shows its
# notifications. A path on the account's host; None means the account's URL.
EVENTS_PAGE = "/live"

# JavaScript that runs on the events page before the site's own scripts, for an "emit"
# source: watch what you need (the unread badge, the title) and call
# window.__sessionEmit("<source name>", payload). None when you need no hook.
EVENTS_JS = """
addEventListener("DOMContentLoaded", () => {
  const badge = document.getElementById("unread");
  if (!badge) return;
  new MutationObserver(() => window.__sessionEmit("unread", {count: Number(badge.textContent)}))
    .observe(badge, {childList: true, characterData: true, subtree: true});
});
"""

# Reload the events page every this many seconds, for sites whose live channel stops
# without an error. None: only when the page closes, crashes or leaves the site.
EVENTS_RELOAD = None

# Shown to the MCP client: what the tools are for, and what they can and cannot do.
INSTRUCTIONS = (
    f"Read your own {TITLE} data live, through your own browser login. "
    "Call whoami first to check the session. list_notes and search_notes find note ids; "
    "get_note returns one note in full. list_events shows recent alerts, and wait_for_events waits "
    "for new ones. Tools are read-only unless writes are turned on. "
    "If a tool says the session expired, the user has to run `myservice login`."
)
