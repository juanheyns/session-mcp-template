"""Events: the alerts, notifications and changes the service reports, as they happen.

A fork says where its events come from in `events.py`, with two decorators. A source's
name is its function's name; its docstring says what it reports.

    @poll(every=60)
    def notifications(t, cursor):
        '''Your notifications, from the bell.'''
        data = Api(t).notifications(since=cursor)
        return data["items"], data["cursor"]

    @push("websocket", match=r"/realtime")
    def realtime(frame):
        '''What the site pushes over its WebSocket.'''
        msg = json.loads(frame)
        return [msg] if msg.get("type") == "alert" else []

**Poll** sources ask the API every `every` seconds. They work in both modes. The function
gets the transport and the cursor it returned last time (None the first time), and
returns `(events, new_cursor)`, or only a list of events to keep the cursor.

**Push** sources listen inside the daemon's signed-in browser, on a page it keeps open
(settings.EVENTS_PAGE) while someone watches. They need daemon mode. The kinds, and what
the function gets:

  websocket     each frame received on a WebSocket whose URL matches `match`    -> str or bytes
  sse           each Server-Sent Event from a matching URL, whether the page    -> {"url", "event", "data", "id"}
                uses EventSource or reads a fetch() stream
  response      each HTTP response from a matching URL: a long-poll, or the     -> the JSON body (or text)
                page's own polling
  notification  each desktop notification the page shows (new Notification,     -> {"title", "body", "tag", "data", "url"}
                showNotification). No `match`.
  emit          what settings.EVENTS_JS sends with                              -> the payload
                window.__sessionEmit("<source name>", payload). No `match`.

`match` is a regular expression, searched in the URL. A push function returns a list
of events; [] skips the message.

An event is a dict. Give it an "id" that stays the same for the same alert: the log
keeps each (source, id) once. Without one, the core uses a hash of the event. Good keys:
id, type, title, text, url, time. The core adds source, account, seq, and time if missing.

Every event goes into the account's event log, <state>/events/<label>.jsonl (user-only,
the last EVENTS_KEEP events), with a sequence number `seq`. `watch`, list_events and
wait_for_events read it. Events from a poll source's first poll are marked
"initial": they were there before anyone watched, so `watch` and wait_for_events skip them.

Standard library only, like transport.py.
"""
import hashlib
import importlib
import inspect
import json
import os
import re
import time

from . import settings
from . import state

KINDS = ("websocket", "sse", "response", "notification", "emit")
NEEDS_MATCH = ("websocket", "sse", "response")
KEEP = int(state.env("EVENTS_KEEP", "1000"))
LEASE_SECONDS = 600  # how long one watch request keeps the daemon's events page open


class Source:
    def __init__(self, fn, kind: str, every: float | None = None, match: str | None = None):
        self.fn, self.kind, self.every, self.match = fn, kind, every, match
        self.name = fn.__name__
        self.pattern = re.compile(match) if match else None

    @property
    def push(self) -> bool:
        return self.kind != "poll"

    def matches(self, url: str) -> bool:
        return self.pattern is None or bool(self.pattern.search(url or ""))

    def describe(self) -> dict:
        about = inspect.getdoc(self.fn).splitlines()[0]
        out = {"name": self.name, "kind": self.kind, "about": about}
        if self.every:
            out["every"] = self.every
        if self.match:
            out["match"] = self.match
        return out


SOURCES: dict = {}


def _register(fn, source: Source):
    if not (fn.__doc__ or "").strip():
        raise ValueError(f"event source {fn.__name__} needs a docstring: it says what the source reports")
    SOURCES[fn.__name__] = source
    return fn


def poll(fn=None, *, every: float = 60):
    """A source that asks the API every `every` seconds: fn(t, cursor) -> (events, cursor)."""
    if every <= 0:
        raise ValueError("every must be more than 0 seconds")

    def register(f):
        return _register(f, Source(f, "poll", every=every))
    return register(fn) if fn is not None else register


def push(kind: str, *, match: str | None = None):
    """A source that listens in the daemon's browser: fn(message) -> events. See the module docstring."""
    if kind not in KINDS:
        raise ValueError(f"push kind must be one of {', '.join(KINDS)}, not {kind!r}")
    if kind in NEEDS_MATCH and not match:
        raise ValueError(f"a {kind} source needs `match`: a regular expression for its URL")
    if kind not in NEEDS_MATCH and match:
        raise ValueError(f"a {kind} source takes no `match`")

    def register(f):
        return _register(f, Source(f, kind, match=match))
    return register


_loaded = False


def load_sources() -> dict:
    """Import the service's event sources once: `<package>.events`, or the module named in
    <NAME>_EVENTS (the tests use that to run against the demo's sources)."""
    global _loaded
    if not _loaded:
        _loaded = True
        name = state.env("EVENTS") or f"{__name__.split('.')[0]}.events"
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name != name:
                raise  # the module is there, but something it imports is not
    return SOURCES


def poll_sources(only=None) -> list:
    return [s for s in load_sources().values() if not s.push and (not only or s.name in only)]


def push_sources(only=None) -> list:
    return [s for s in load_sources().values() if s.push and (not only or s.name in only)]


# -- the event log ----------------------------------------------------------------------
def events_dir():
    return state.state_dir() / "events"


def log_path(label: str):
    state.profile_dir(label)  # checks the label
    return events_dir() / f"{label}.jsonl"


def _ensure_dir():
    state.ensure_dir()
    d = events_dir()
    d.mkdir(exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass


def _read(label: str) -> list:
    try:
        lines = log_path(label).read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass  # a line being written right now; the next read has it
    return out


def normalize(source: str, label: str, raw) -> dict:
    ev = dict(raw) if isinstance(raw, dict) else {"data": raw}
    if ev.get("id") in (None, ""):
        digest = hashlib.sha1(json.dumps(ev, sort_keys=True, default=str).encode()).hexdigest()
        ev["id"] = digest[:16]
    ev["id"] = str(ev["id"])
    if ev.get("time") in (None, ""):
        ev["time"] = time.time()
    ev["source"], ev["account"] = source, label
    return ev


def append(label: str, source: str, raws, initial: bool = False) -> list:
    """Add events to the account's log, each (source, id) once. Returns the new ones, with their seq."""
    raws = list(raws or [])
    if not raws:
        return []
    _ensure_dir()
    path = log_path(label)
    with state.file_lock(f"events-{label}"):
        existing = _read(label)
        seen = {(e.get("source"), e.get("id")) for e in existing}
        seq = existing[-1].get("seq", 0) if existing else 0
        new = []
        for raw in raws:
            ev = normalize(source, label, raw)
            if (source, ev["id"]) in seen:
                continue
            seen.add((source, ev["id"]))
            seq += 1
            ev["seq"] = seq
            if initial:
                ev["initial"] = True
            new.append(ev)
        if not new:
            return []
        if len(existing) + len(new) > KEEP + max(KEEP // 5, 1):
            state._atomic_lines(path, (existing + new)[-KEEP:])
        else:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as fh:
                fh.write("".join(json.dumps(e, default=str) + "\n" for e in new))
    return new


def last_seq(label: str) -> int:
    existing = _read(label)
    return existing[-1].get("seq", 0) if existing else 0


def read(label: str, after: int | None = None, sources=None, initial: bool = True, limit: int | None = None) -> list:
    """Events with seq > after (all when after is None), oldest first."""
    events = _read(label)
    top = events[-1].get("seq", 0) if events else 0
    if after is not None and after > top:
        after = 0  # the log was deleted and started again
    out = [e for e in events
           if (after is None or e.get("seq", 0) > after)
           and (not sources or e.get("source") in sources)
           and (initial or not e.get("initial"))]
    return out[-limit:] if limit else out


# -- polling ----------------------------------------------------------------------------
def _state_name(label: str) -> str:
    return f"events-state-{label}"


def poll_state(label: str) -> dict:
    try:
        data = json.loads((events_dir() / f"{label}.state.json").read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_poll_state(label: str, name: str, entry: dict):
    _ensure_dir()
    with state.file_lock(_state_name(label)):
        data = poll_state(label)
        data[name] = entry
        state._atomic_write(events_dir() / f"{label}.state.json", data)


def seconds_to_next_poll(label: str, only=None) -> float | None:
    sources = poll_sources(only)
    if not sources:
        return None
    saved, now = poll_state(label), time.time()
    return max(0.0, min((saved.get(s.name) or {}).get("last", 0) + s.every - now for s in sources))


def poll_due(t, only=None, force: bool = False) -> tuple:
    """Run every poll source that is due, for the transport's account.
    Returns (new events, errors). Another process that polls the same source at the same
    time wins: this one skips it. AuthExpired is raised: the user has to sign in."""
    from .transport import AuthExpired
    label = t.account["label"]
    new, errors = [], []
    for src in poll_sources(only):
        entry = poll_state(label).get(src.name)
        if not force and entry and time.time() < entry.get("last", 0) + src.every:
            continue
        try:
            with state.file_lock(f"poll-{label}-{src.name}", timeout=0):
                entry = poll_state(label).get(src.name)  # another process may have just polled
                if not force and entry and time.time() < entry.get("last", 0) + src.every:
                    continue
                cursor = (entry or {}).get("cursor")
                try:
                    result = src.fn(t, cursor)
                except AuthExpired:
                    raise
                except Exception as e:  # noqa: BLE001 - one source failing must not stop the others
                    errors.append(f"{src.name}: {e}")
                    _save_poll_state(label, src.name, {**(entry or {}), "last": time.time(), "error": str(e)})
                    continue
                if isinstance(result, tuple) and len(result) == 2:
                    raws, cursor = result
                else:
                    raws = result
                new += append(label, src.name, raws, initial=entry is None)
                _save_poll_state(label, src.name, {"cursor": cursor, "last": time.time(), "error": None})
        except TimeoutError:
            continue  # another process is polling this source now
    return new, errors


# -- push, through the daemon ----------------------------------------------------------
def keep_push_open(label: str, seconds: float = LEASE_SECONDS):
    """Ask the daemon to keep the account's events page open for `seconds`. Returns its
    answer, or None when there is nothing to push or the mode is "session"."""
    if not push_sources() or settings.MODE != "daemon":
        return None
    from .transport import daemon_call
    return daemon_call("watch", timeout=90, account=label, seconds=seconds)


def push_note() -> str | None:
    """Why push sources are not running, or None."""
    if push_sources() and settings.MODE != "daemon":
        names = ", ".join(s.name for s in push_sources())
        return (f"The push sources ({names}) need daemon mode (settings.MODE = \"daemon\"); "
                f"only the poll sources run now.")
    return None


def wait(t, after: int, timeout: float, sources=None, stop=None, on_error=None) -> list:
    """Wait up to `timeout` seconds for events with seq > after. Meanwhile it runs the
    poll sources that are due and keeps the daemon's events page open. `stop()` ends it early."""
    label = t.account["label"]
    deadline = time.monotonic() + max(0.0, timeout)
    lease_at = 0.0
    while True:
        found = read(label, after, sources, initial=False)
        if found:
            return found
        now = time.monotonic()
        if now >= deadline or (stop and stop()):
            return []
        if push_sources(sources) and settings.MODE == "daemon" and now - lease_at > LEASE_SECONDS / 3:
            keep_push_open(label)
            lease_at = now
        _, errors = poll_due(t, sources)
        for e in errors:
            if on_error:
                on_error(e)
        found = read(label, after, sources, initial=False)
        if found:
            return found
        nxt = seconds_to_next_poll(label, sources)
        time.sleep(max(0.05, min(0.5, deadline - time.monotonic(), nxt if nxt is not None else 0.5)))


# -- readers that keep their place -------------------------------------------------------
def reader_position(label: str, name: str) -> int | None:
    try:
        data = json.loads((events_dir() / f"{label}.readers.json").read_text())
        return (data if isinstance(data, dict) else {}).get(name)
    except (OSError, ValueError):
        return None


def save_reader_position(label: str, name: str, seq: int):
    _ensure_dir()
    path = events_dir() / f"{label}.readers.json"
    with state.file_lock(f"events-readers-{label}"):
        try:
            data = json.loads(path.read_text())
            data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            data = {}
        data[name] = seq
        state._atomic_write(path, data)
