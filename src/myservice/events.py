"""Where events come from: the alerts and changes the service reports. A fork rewrites this file.

Each function is one event source (see core/events.py for every kind):
- @poll(every=N) asks the API every N seconds. It works in both modes.
- @push(kind, match=...) listens inside the daemon's signed-in browser, on
  settings.EVENTS_PAGE. It needs daemon mode.
The docstring says what the source reports. A source returns a list of events (dicts),
each with an "id" that stays the same for the same alert.

The demo site sends each alert on every channel a real site might use, so there is one
source of each kind here. A real service needs one or two: a poll source if the site has
a list of notifications, and a push source for the channel its page really uses. Find
both with `myservice capture`. Delete this file if the service has no events.
"""
import json

from .core.events import poll, push


@poll(every=2)
def notifications(t, cursor):
    """Your alerts, from the bell's list (GET /api/notifications). Works in both modes."""
    data = t.request("GET", "/api/notifications", params={"since": cursor}).ok().json()
    return data["notifications"], data["cursor"]


@push("websocket", match=r"/api/live\b")
def live(frame):
    """Alerts the site pushes over its WebSocket."""
    return [json.loads(frame)] if isinstance(frame, str) else []


@push("sse", match=r"/api/stream\b")
def stream(message):
    """Alerts from the site's Server-Sent Events stream (EventSource)."""
    return [json.loads(message["data"])] if message["event"] == "alert" else []


@push("sse", match=r"/api/feed\b")
def feed(message):
    """Alerts from the stream the page reads with fetch()."""
    return [json.loads(message["data"])]


@push("response", match=r"/api/longpoll\b")
def longpoll(body):
    """Alerts from the page's long-poll."""
    return body.get("events", []) if isinstance(body, dict) else []


@push("notification")
def desktop(note):
    """The desktop notifications the page shows."""
    return [{"id": note.get("tag"), "type": "notification", "title": note["title"], "text": note.get("body")}]


@push("emit")
def unread(payload):
    """The count of new alerts on the page, from settings.EVENTS_JS."""
    return [{"id": f"unread-{payload['count']}", "type": "unread", "count": payload["count"],
             "title": f"{payload['count']} new alerts"}]
