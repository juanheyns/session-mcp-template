"""Record the site's own API calls while you use it, to find the endpoints a tool needs.

`myservice capture` opens the account's browser, already signed in. Use the site for a
minute: open the pages that show what you want your tools to read. Every JSON response
from the service's host goes into a JSON Lines file, and the command ends with a list of
the endpoints it saw, with ids replaced by {id}. An agent reads that list and the file to
write api.py.

Secrets are masked before anything is written: cookies, authorization and token
headers, and JSON fields whose names look like secrets. The response bodies are kept
(cut at 20 kB each), and they are your own data: the file stays in the state folder,
user-only, and is never committed (see .gitignore).
"""
import json
import os
import re
import time
import urllib.parse

from playwright.sync_api import sync_playwright

from . import settings
from . import state
from .login import launch
from .transport import host_of

SECRET = re.compile(r"cookie|authori[sz]ation|token|csrf|xsrf|secret|password|passwd|session|api[-_]?key|bearer|canary",
                    re.I)
BODY_LIMIT = 20_000
ID_SEGMENT = re.compile(r"^(\d+|[0-9a-f]{8,}|[0-9a-f-]{32,36}|[A-Za-z0-9_-]{20,})$", re.I)


def mask_headers(headers: dict) -> dict:
    return {k: ("***" if SECRET.search(k) else v) for k, v in (headers or {}).items()}


def mask_json(value):
    """Mask the values of keys that look like secrets, anywhere in a JSON value."""
    if isinstance(value, dict):
        return {k: ("***" if SECRET.search(str(k)) and not isinstance(v, (dict, list)) else mask_json(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [mask_json(v) for v in value]
    return value


def mask_body(text: str):
    try:
        return mask_json(json.loads(text))
    except (ValueError, TypeError):
        return text


def mask_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    masked = urllib.parse.urlencode([(k, "***" if SECRET.search(k) else v) for k, v in query])
    return urllib.parse.urlunsplit(parts._replace(query=masked))


def endpoint_of(method: str, url: str) -> str:
    """GET https://h/api/notes/123?x=1 -> GET /api/notes/{id}"""
    path = urllib.parse.urlsplit(url).path
    segs = ["{id}" if ID_SEGMENT.match(s) else s for s in path.split("/")]
    return f"{method} {'/'.join(segs) or '/'}"


def is_jsonish(content_type: str) -> bool:
    ct = (content_type or "").lower()
    return "json" in ct or "javascript" not in ct and ct.startswith("text/plain")


def summarize(records: list) -> list:
    seen = {}
    for r in records:
        key = endpoint_of(r["method"], r["url"])
        s = seen.setdefault(key, {"endpoint": key, "count": 0, "statuses": set(), "example": r["url"]})
        s["count"] += 1
        s["statuses"].add(r["status"])
    return [{**s, "statuses": sorted(s["statuses"])} for s in seen.values()]


def run(account: dict, minutes: float = 10, headless: bool = False, on_page=None) -> tuple:
    """Record until the browser window closes, Enter is pressed, or `minutes` pass.
    Returns (path of the JSON Lines file, summary)."""
    hosts = set(settings.CAPTURE_HOSTS or [account["host"]])
    records = []

    def on_response(resp):
        try:
            if host_of(resp.url) not in hosts or not is_jsonish(resp.headers.get("content-type", "")):
                return
            req = resp.request
            try:
                body = resp.text()[:BODY_LIMIT]
            except Exception:
                body = None
            records.append({
                "time": time.time(), "method": req.method, "url": mask_url(resp.url), "status": resp.status,
                "request_headers": mask_headers(req.headers),
                "request_body": mask_body(req.post_data[:BODY_LIMIT]) if req.post_data else None,
                "response_headers": mask_headers(resp.headers),
                "response_body": mask_body(body) if body is not None else None,
            })
        except Exception:
            pass  # never let one odd response stop the recording

    state.ensure_dir()
    out_dir = state.captures_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{account['label']}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"

    with sync_playwright() as p:
        ctx = launch(p, state.profile_dir(account["label"]), account.get("channel", state.channel()), headless)
        try:
            ctx.on("response", on_response)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(account["url"])
            if on_page:
                on_page(page)
            else:
                print(f"\nRecording {', '.join(sorted(hosts))}. Use the site: open the pages your tools should read.\n"
                      "Close the browser window when you are done.\n")
                deadline = time.monotonic() + minutes * 60
                while time.monotonic() < deadline:
                    pages = ctx.pages
                    if not pages:
                        break  # the window was closed: done
                    try:
                        pages[0].wait_for_timeout(500)  # a Playwright call, so response events keep arriving
                    except KeyboardInterrupt:
                        break  # Ctrl-C ends the recording too; what was seen is still saved
                    except Exception:
                        pass  # that page closed; look at the others
        finally:
            try:
                ctx.close()
            except Exception:
                pass

    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")
    return out, summarize(records)
