"""End to end against the demo site with a real (headless) browser: login, silent refresh, daemon mode."""
import os
import subprocess
import sys
import time

import pytest
import server as demo_server

from myservice.core import state
from myservice.core.transport import AuthExpired, HttpTransport

pytestmark = pytest.mark.browser
PKG = state.__name__.split(".")[0]  # the package, whatever a rename made it


def test_login_saves_cookies_csrf_and_identity(signed_in):
    a = state.find_account("default")
    assert a["user"] == "tester" and a["name"] == "Tester"
    assert {"demo_session", "demo_remember"} <= {c["name"] for c in a["cookies"]}
    assert a["extra"]["csrf"]  # read from window.DEMO_CSRF by settings.HARVEST_JS
    assert state.profile_dir("default").is_dir()


def test_silent_refresh_renews_an_expired_session(signed_in, demo):
    demo_server.STORE.sessions.clear()  # the session ends; the identity provider still remembers the device
    t = HttpTransport(state.find_account("default"), refresh=True)
    assert t.request("GET", "/api/notes").ok().json()["notes"]
    assert state.find_account("default")["saved_at"] > signed_in["saved_at"]


def test_refresh_gives_up_when_someone_has_to_type(signed_in, demo):
    demo_server.STORE.sessions.clear()
    demo_server.STORE.remember.clear()  # the identity provider forgot the device: a password is needed
    t = HttpTransport(state.find_account("default"), refresh=True)
    with pytest.raises(AuthExpired, match="myservice login"):
        t.request("GET", "/api/notes")


def cli(*argv, env):
    return subprocess.run([sys.executable, "-m", PKG, *argv], env=env, capture_output=True, text=True,
                          timeout=120)


def test_daemon_mode(signed_in, home):
    env = {**os.environ, "MYSERVICE_MODE": "daemon"}
    daemon = subprocess.Popen([sys.executable, "-m", f"{PKG}.core.daemon"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        sock = state.socket_path()
        for _ in range(100):
            if sock.exists():
                break
            time.sleep(0.1)
        assert oct(sock.stat().st_mode & 0o777) == "0o600"

        r = cli("whoami", env=env)
        assert r.returncode == 0, r.stderr
        assert '"user": "tester"' in r.stdout

        demo_server.STORE.sessions.clear()  # the daemon's browser renews it through the "remember" cookie
        r = cli("whoami", env=env)
        assert r.returncode == 0 and '"mode": "daemon"' in r.stdout, r.stderr

        r = cli("daemon", "status", env=env)
        assert '"open": true' in r.stdout
    finally:
        daemon.terminate()
        daemon.wait(timeout=30)
    assert not state.socket_path().exists()


def test_daemon_down_is_a_clean_error(signed_in):
    r = cli("whoami", env={**os.environ, "MYSERVICE_MODE": "daemon"})
    assert r.returncode == 1 and "daemon is not running" in r.stderr
