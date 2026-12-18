"""Files on disk: the state folder, the config, and the saved session.

Standard library only, so the CLI and the MCP server import it without Playwright.

The session file holds one record per account (a login: one person on one host):
    {
      "accounts": [
        {"label": "default", "url": "https://…", "host": "…",
         "cookies": [{"name", "value", "domain", "path", …}],   # as Playwright gives them
         "extra": {…},                                           # from settings.HARVEST_JS
         "user": "…", "name": "…", "channel": "chrome", "saved_at": 1700000000},
        …
      ],
      "default": "default"
    }
It holds credentials, so it is written user-only (0600) and replaced atomically.
"""
import contextlib
import json
import os
import pathlib
import re
import sys
import time

try:
    import fcntl
except ImportError:  # Windows: no cross-process lock, everything else works
    fcntl = None

from . import settings

ENV = settings.NAME.upper().replace("-", "_")


def env(key, default=None):
    return os.environ.get(f"{ENV}_{key}", default)


def state_dir() -> pathlib.Path:
    if env("HOME"):
        return pathlib.Path(env("HOME")).expanduser()
    if sys.platform == "darwin":
        return pathlib.Path.home() / "Library" / "Application Support" / settings.NAME
    base = os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local" / "state"
    return pathlib.Path(base) / settings.NAME


def ensure_dir() -> pathlib.Path:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass
    return d


def session_file() -> pathlib.Path:
    return state_dir() / "session.json"


def config_file() -> pathlib.Path:
    return state_dir() / "config.json"


def socket_path() -> pathlib.Path:
    return pathlib.Path(env("SOCK") or state_dir() / "daemon.sock")


def captures_dir() -> pathlib.Path:
    return state_dir() / "captures"


_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def valid_label(label: str) -> bool:
    return bool(_LABEL.match(label or ""))


def profile_dir(label: str) -> pathlib.Path:
    """The browser profile of one account. It keeps the identity provider's long-lived
    cookies ("remember this device"), which is what makes a silent refresh possible."""
    if not valid_label(label):
        raise ValueError(f"not a valid account label: {label!r}")
    return state_dir() / "profiles" / label


# -- config -------------------------------------------------------------------------
DEFAULTS = {
    "default_account": None,   # the account used when a call names none
    "writes": False,           # tools marked write=True exist only when this is true
    "silent_refresh": True,    # renew an expired session headless from the saved profile
    "channel": "chrome",       # the browser: "chrome" (installed Chrome), "msedge", or "" for Playwright's Chromium
    "watch": False,            # daemon mode: keep every account's events page open, even when nobody watches
    "claude_channel": False,   # the MCP server pushes new events into Claude Code as a channel (research preview)
}


def load_config() -> dict:
    try:
        cfg = json.loads(config_file().read_text())
        cfg = cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        cfg = {}
    return {**DEFAULTS, **cfg}


def save_config(cfg: dict):
    ensure_dir()
    _atomic_write(config_file(), {k: v for k, v in cfg.items() if k in DEFAULTS})


def _flag(name: str) -> bool:
    raw = env(name.upper())
    if raw is not None:
        return raw.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(load_config().get(name))


def writes_enabled() -> bool:
    return _flag("writes")


def silent_refresh_enabled() -> bool:
    return _flag("silent_refresh")


def watch_always() -> bool:
    return _flag("watch")


def claude_channel_enabled() -> bool:
    return _flag("claude_channel")


def channel() -> str:
    raw = env("CHANNEL")
    return raw if raw is not None else (load_config().get("channel") or "")


# -- locking and atomic writes --------------------------------------------------------
@contextlib.contextmanager
def file_lock(name: str, timeout: float | None = None):
    """Exclusive cross-process lock on <state>/<name>.lock. Blocks, or raises
    TimeoutError after `timeout` seconds."""
    ensure_dir()
    with open(state_dir() / f"{name}.lock", "a") as fh:
        if fcntl is not None:
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | (fcntl.LOCK_NB if deadline else 0))
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"{name} is locked by another process")
                    time.sleep(0.25)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _atomic_write(path: pathlib.Path, data):
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def _atomic_lines(path: pathlib.Path, rows: list):
    """Replace a JSON Lines file, user-only."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("".join(json.dumps(r, default=str) + "\n" for r in rows))
    os.replace(tmp, path)


# -- the session ----------------------------------------------------------------------
def load_session() -> dict:
    try:
        s = json.loads(session_file().read_text())
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def accounts() -> list:
    return list(load_session().get("accounts") or [])


def find_account(label: str) -> dict | None:
    return next((a for a in accounts() if a.get("label") == label), None)


def save_account(account: dict, expect_saved_at=None, make_default=False) -> bool:
    """Write one account into the session file by label, keeping the others.

    With `expect_saved_at`, skip the write if the saved copy is newer than the session
    this caller started from: a login that finished meanwhile must not be replaced by
    an older refresh. Returns True if written."""
    ensure_dir()
    with file_lock("session"):
        session = load_session()
        rest = [a for a in session.get("accounts") or [] if a.get("label") != account["label"]]
        saved = next((a for a in session.get("accounts") or [] if a.get("label") == account["label"]), None)
        if expect_saved_at is not None and saved and saved.get("saved_at") != expect_saved_at:
            return False
        session["accounts"] = rest + [account]
        if make_default or not session.get("default"):
            session["default"] = account["label"]
        _atomic_write(session_file(), session)
        return True


def remove_account(label: str) -> bool:
    with file_lock("session"):
        session = load_session()
        before = session.get("accounts") or []
        session["accounts"] = [a for a in before if a.get("label") != label]
        if session.get("default") == label:
            session["default"] = session["accounts"][0]["label"] if session["accounts"] else None
        if len(session["accounts"]) == len(before):
            return False
        _atomic_write(session_file(), session)
        return True


class NoAccount(RuntimeError):
    """No saved login matches."""


def resolve_account(selector: str | None = None) -> dict:
    """The account a call means: by label, host or URL, else the configured default,
    else the session's default, else the only one."""
    saved = accounts()
    if not saved:
        raise NoAccount(f"Not signed in. Run `{settings.NAME} login` first.")
    sel = selector or load_config().get("default_account") or load_session().get("default")
    if not sel:
        return saved[0]
    for key in ("label", "host", "url"):
        for a in saved:
            if (a.get(key) or "").rstrip("/") == sel.rstrip("/"):
                return a
    names = ", ".join(a["label"] for a in saved)
    raise NoAccount(f"No account {sel!r}. Saved accounts: {names}.")


def account_summary(a: dict) -> dict:
    return {"label": a.get("label"), "url": a.get("url"), "user": a.get("user"),
            "name": a.get("name"), "saved_at": a.get("saved_at")}
