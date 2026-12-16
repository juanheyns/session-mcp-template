"""How a request reaches the service. api.py calls `t.request(...)` and never needs to
know which mode is on.

  HttpTransport    "session" mode: plain HTTP (urllib) with the saved cookies. On a
                   signed-out answer it renews the session once, headless (login.refresh).
  DaemonTransport  "daemon" mode: hands the request to the daemon, which sends it from
                   inside its signed-in browser. Protocol: one JSON line each way over a
                   Unix socket.

Standard library only; Playwright is imported only when a refresh is needed.
"""
import base64
import http.cookies
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from . import settings
from . import state


class ServiceError(RuntimeError):
    """The service answered with an error, or could not be reached."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class AuthExpired(ServiceError):
    """The session is gone and could not be renewed without the user."""


def login_hint(account=None) -> str:
    label = (account or {}).get("label")
    flag = f" --account {label}" if label and label != "default" else ""
    return f"Run `{settings.NAME} login{flag}` to sign in again."


class Response:
    def __init__(self, status: int, headers: dict, body: bytes, url: str = ""):
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.body = body or b""
        self.url = url

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.body) if self.body else None

    def ok(self) -> "Response":
        """Return self, or raise ServiceError for a 4xx/5xx answer."""
        if self.status >= 400:
            raise ServiceError(f"HTTP {self.status} from {self.url}: {self.text[:300]}", self.status)
        return self


def build_url(base: str, path: str, params: dict | None = None) -> str:
    url = path if path.startswith(("http://", "https://")) else urllib.parse.urljoin(base.rstrip("/") + "/", path.lstrip("/"))
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    if clean:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean, doseq=True)
    return url


def host_of(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or ""


def _cookie_matches(cookie: dict, host: str, path: str) -> bool:
    domain = (cookie.get("domain") or "").lower()
    host = host.lower()
    if domain.startswith("."):
        ok_host = host == domain[1:] or host.endswith(domain)
    else:
        ok_host = host == domain
    return ok_host and path.startswith(cookie.get("path") or "/")


def cookie_header(cookies: list, url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies
                     if _cookie_matches(c, parts.hostname or "", parts.path or "/"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a 3xx comes back as an answer; settings.signed_out decides what it means


_opener = urllib.request.build_opener(_NoRedirect)


class HttpTransport:
    mode = "session"

    def __init__(self, account: dict, refresh: bool | None = None):
        self.account = account
        self.refresh = state.silent_refresh_enabled() if refresh is None else refresh

    def request(self, method: str, path: str, *, params=None, json_body=None, headers=None,
                timeout: float = 30) -> Response:
        try:
            return self._send(method, path, params, json_body, headers, timeout)
        except AuthExpired:
            if not self.refresh:
                raise
        from . import login  # Playwright only now, never on the happy path
        try:
            self.account = login.refresh(self.account)
        except login.LoginRequired as e:
            raise AuthExpired(f"The session expired and could not be renewed ({e}). {login_hint(self.account)}")
        return self._send(method, path, params, json_body, headers, timeout)

    def _send(self, method, path, params, json_body, headers, timeout) -> Response:
        url = build_url(self.account["url"], path, params)
        h = {"User-Agent": f"{settings.NAME}/0.1", **settings.auth_headers(self.account.get("extra") or {})}
        cookie = cookie_header(self.account.get("cookies") or [], url)
        if cookie:
            h["Cookie"] = cookie
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        req = urllib.request.Request(url, data=data, method=method.upper(), headers=h)
        try:
            with _opener.open(req, timeout=timeout) as r:
                resp = Response(r.status, dict(r.headers), r.read(), url)
                raw_cookies = r.headers.get_all("Set-Cookie") or []
        except urllib.error.HTTPError as e:
            resp = Response(e.code, dict(e.headers or {}), e.read() if e.fp else b"", url)
            raw_cookies = (e.headers.get_all("Set-Cookie") if e.headers else None) or []
        except (urllib.error.URLError, OSError) as e:
            raise ServiceError(f"Could not reach {url}: {e}")
        self._take_cookies(raw_cookies, url)
        if settings.signed_out(resp.status, resp.headers):
            raise AuthExpired(f"HTTP {resp.status}: signed out. {login_hint(self.account)}", resp.status)
        return resp

    def _take_cookies(self, raw: list, url: str):
        """Keep cookies the service rotates during this process's life (not saved to disk:
        a later process that finds them stale renews the session instead)."""
        host = host_of(url)
        for line in raw:
            jar = http.cookies.SimpleCookie()
            try:
                jar.load(line)
            except http.cookies.CookieError:
                continue
            for name, morsel in jar.items():
                for c in self.account.get("cookies") or []:
                    if c.get("name") == name and _cookie_matches(c, host, morsel["path"] or "/"):
                        c["value"] = morsel.value


# -- daemon mode -----------------------------------------------------------------------
class DaemonDown(ServiceError):
    """The daemon is not running."""


def daemon_call(op: str, timeout: float = 120.0, **args):
    """Send one op to the daemon and return its data, or raise."""
    path = state.socket_path()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(path))
    except OSError:
        s.close()
        raise DaemonDown(f"The {settings.NAME} daemon is not running (no answer at {path}). "
                         f"Start it with `{settings.NAME} daemon run`, or `{settings.NAME} daemon install` on macOS.")
    try:
        s.sendall((json.dumps({"op": op, "args": args}) + "\n").encode())
        buf = bytearray()
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
    except socket.timeout:
        raise ServiceError(f"The daemon took longer than {timeout}s on {op!r}.")
    finally:
        s.close()
    line = bytes(buf).split(b"\n", 1)[0]
    if not line:
        raise ServiceError("Empty answer from the daemon.")
    resp = json.loads(line)
    if resp.get("ok"):
        return resp.get("data")
    if resp.get("error") == "session_expired":
        raise AuthExpired(resp.get("message") or "signed out")
    raise ServiceError(resp.get("message") or resp.get("error") or "daemon error")


class DaemonTransport:
    mode = "daemon"

    def __init__(self, account: dict):
        self.account = account

    def request(self, method: str, path: str, *, params=None, json_body=None, headers=None,
                timeout: float = 30) -> Response:
        url = build_url(self.account["url"], path, params)
        data = daemon_call("request", timeout=timeout + 60, account=self.account["label"],
                           method=method.upper(), url=url, json_body=json_body, headers=headers or {},
                           request_timeout=timeout)
        return Response(data["status"], data.get("headers") or {}, base64.b64decode(data.get("body_b64") or ""), url)


def transport_for(selector: str | None = None):
    """The transport for the account a call names (or the default account)."""
    account = state.resolve_account(selector)
    if settings.MODE == "daemon":
        return DaemonTransport(account)
    if settings.MODE != "session":
        raise ServiceError(f"settings.MODE must be 'session' or 'daemon', not {settings.MODE!r}")
    return HttpTransport(account)
