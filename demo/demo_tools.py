"""The demo site's tools: a copy of what src/myservice/api.py and tools.py start as.

tests/conftest.py imports this so the core tests have tools to call, whatever a fork's own
tools.py holds. Leave this file as it is.
"""
from myservice.core import markdown as md
from myservice.core.registry import tool
from myservice.core.transport import ServiceError, transport_for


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


@tool
def list_notes(query: str | None = None, limit: int = 20, account: str | None = None) -> str:
    """List your notes, newest first. `query` keeps only notes whose title or text contains it."""
    notes = client(account).list_notes(query=query, limit=limit)
    rows = [{**n, "updated": md.when(n.get("updated"))} for n in notes]
    return md.table(rows, [("id", "Id"), ("title", "Title"), ("updated", "Updated")], heading="Notes",
                    empty="No notes found.")


@tool
def get_note(note_id: str, account: str | None = None) -> str:
    """Get one note in full, by the id that list_notes shows."""
    n = client(account).get_note(note_id)
    return md.record({**n, "updated": md.when(n.get("updated"))},
                     [("id", "Id"), ("updated", "Updated")], heading=n.get("title"), body_key="body")


@tool(write=True)
def create_note(title: str, body: str, account: str | None = None) -> dict:
    """Create a note. Only when writes are turned on."""
    n = client(account).create_note(title, body)
    return {"id": n.get("id"), "title": n.get("title")}
