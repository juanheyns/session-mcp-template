"""The tools: each one is a CLI command and an MCP tool (see core/registry.py). A fork rewrites this file.

Rules that keep the tools good for agents:
- The docstring's first line says what the tool does and when to use it.
- Every tool takes `account: str | None = None` last, so a user with two logins can pick one.
- Return Markdown for things people read (lists, records), JSON data for things code uses.
- Read-only by default. A tool that changes anything gets @tool(write=True).
"""
from .api import client
from .core import markdown as md
from .core.registry import tool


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
