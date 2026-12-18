import os
import pathlib
import socket
import sys
import tempfile
import threading
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo"
sys.path.insert(0, str(DEMO))
# Run the core against the demo site's settings, here and in every subprocess the tests start,
# so the tests keep passing after you change src/myservice/settings.py, api.py and tools.py.
os.environ["MYSERVICE_SETTINGS"] = "demo_settings"
os.environ["MYSERVICE_EVENTS"] = "demo_events"
os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [str(DEMO), os.environ.get("PYTHONPATH")]))
import server as demo_server  # noqa: E402
import demo_tools  # noqa: E402,F401 - registers list_notes, get_note, create_note
from myservice.core import events as _events  # noqa: E402

_events.load_sources()  # the demo's event sources, from MYSERVICE_EVENTS

# The browser for the browser tests: installed Chrome by default; TEST_CHANNEL="" uses Playwright's Chromium.
CHANNEL = os.environ.get("TEST_CHANNEL", "chrome")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def demo():
    port = free_port()
    srv = demo_server.make_server(port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()


@pytest.fixture
def home(monkeypatch):
    """A fresh state folder for each test, and a short socket path (macOS allows ~104 characters)."""
    d = tempfile.mkdtemp(prefix="ms")
    monkeypatch.setenv("MYSERVICE_HOME", d)
    monkeypatch.setenv("MYSERVICE_SOCK", os.path.join(d, "d.sock"))
    monkeypatch.setenv("MYSERVICE_CHANNEL", CHANNEL)
    for key in ("MYSERVICE_WRITES", "MYSERVICE_SILENT_REFRESH", "MYSERVICE_MODE", "MYSERVICE_WATCH",
                "MYSERVICE_CLAUDE_CHANNEL"):
        monkeypatch.delenv(key, raising=False)
    demo_server.STORE.__init__()  # each test starts with the demo's three notes and no sessions
    return pathlib.Path(d)


@pytest.fixture
def account(home, demo):
    """A saved account whose session was made directly in the demo server: no browser."""
    from myservice.core import state
    sid = demo_server.STORE.new_session("Tester")
    a = {"label": "default", "url": demo, "host": "127.0.0.1", "channel": CHANNEL, "saved_at": time.time(),
         "cookies": [{"name": "demo_session", "value": sid, "domain": "127.0.0.1", "path": "/"}],
         "extra": {"csrf": demo_server.STORE.sessions[sid]["csrf"]}, "user": "tester", "name": "Tester"}
    state.save_account(a, make_default=True)
    return a


def fill_login(name="Tester"):
    def on_page(page):
        page.fill("input[name=username]", name)
        page.fill("input[name=password]", demo_server.PASSWORD)
        page.click("button")
    return on_page


@pytest.fixture
def signed_in(home, demo):
    """A real login through the demo's form, headless."""
    from myservice.core import login
    return login.harvest(url=demo, label="default", headless=True, timeout=60, on_page=fill_login())
