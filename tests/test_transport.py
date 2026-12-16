import pytest
import server as demo_server

from myservice.core import transport
from myservice.core.transport import AuthExpired, HttpTransport, build_url, cookie_header


def test_build_url_drops_empty_params():
    assert build_url("http://h:1/", "/api/x", {"q": None, "limit": 5}) == "http://h:1/api/x?limit=5"
    assert build_url("http://h:1", "api/x?a=1", {"b": 2}) == "http://h:1/api/x?a=1&b=2"


def test_cookies_go_only_where_the_browser_would_send_them():
    cookies = [{"name": "host_only", "value": "1", "domain": "app.example.com", "path": "/"},
               {"name": "parent", "value": "2", "domain": ".example.com", "path": "/"},
               {"name": "api_path", "value": "3", "domain": "app.example.com", "path": "/api"},
               {"name": "other", "value": "4", "domain": "evil.com", "path": "/"}]
    assert cookie_header(cookies, "https://app.example.com/api/x") == "host_only=1; parent=2; api_path=3"
    assert cookie_header(cookies, "https://app.example.com/home") == "host_only=1; parent=2"
    assert cookie_header(cookies, "https://notexample.com/") == ""


def test_reads_with_the_saved_session(account):
    t = HttpTransport(account, refresh=False)
    notes = t.request("GET", "/api/notes").ok().json()["notes"]
    assert [n["title"] for n in notes][:1] == ["Ideas"]


def test_expired_session_without_refresh_says_to_log_in(account, demo):
    demo_server.STORE.sessions.clear()
    with pytest.raises(AuthExpired, match="myservice login"):
        HttpTransport(account, refresh=False).request("GET", "/api/notes")


def test_a_redirect_counts_as_signed_out(account):
    # GET / without a session redirects to /login; the transport must not follow it
    demo_server.STORE.sessions.clear()
    with pytest.raises(AuthExpired):
        HttpTransport(account, refresh=False).request("GET", "/")


def test_unreachable_service(home):
    t = HttpTransport({"label": "x", "url": "http://127.0.0.1:9", "cookies": [], "extra": {}}, refresh=False)
    with pytest.raises(transport.ServiceError, match="Could not reach"):
        t.request("GET", "/api/me", timeout=2)
