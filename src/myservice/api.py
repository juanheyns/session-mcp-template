"""The service's endpoints, as Python methods. A fork rewrites this file.

Each method sends one request through `self.t` (core/transport.py) and returns plain
data. It works the same in "session" and "daemon" mode. Keep formatting out of here:
tools.py turns the data into Markdown.

To find the endpoints of a real service, run `myservice capture`, use the site, and read
the list of endpoints it prints (see AGENTS.md).
"""
from .core.transport import ServiceError, transport_for


class Api:
    def __init__(self, t):
        self.t = t

    def list_notes(self, query: str | None = None, limit: int = 20) -> list:
        r = self.t.request("GET", "/api/notes", params={"q": query, "limit": limit}).ok()
        return r.json()["notes"]

    def get_note(self, note_id: str) -> dict:
        r = self.t.request("GET", f"/api/notes/{note_id}")
        if r.status == 404:
            raise ServiceError(f"No note {note_id!r}.", 404)
        return r.ok().json()

    def create_note(self, title: str, body: str) -> dict:
        return self.t.request("POST", "/api/notes", json_body={"title": title, "body": body}).ok().json()


def client(account: str | None = None) -> Api:
    return Api(transport_for(account))
