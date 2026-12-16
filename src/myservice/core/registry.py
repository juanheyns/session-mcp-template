"""Write a tool once; the CLI and the MCP server are both made from it.

    from .core.registry import tool

    @tool
    def list_notes(query: str | None = None, limit: int = 20, account: str | None = None) -> str:
        '''List your notes, newest first. `query` filters by title.'''
        ...

The function's name is the MCP tool name and the CLI command (list_notes -> list-notes).
Its docstring is the description. Each parameter becomes an argument: one without a
default is positional on the CLI, one with a default is an --option. Use the types str,
int, float, bool, and `X | None`. Return a str (Markdown, printed as is) or JSON data.

@tool(write=True) marks a tool that changes something. Write tools are left out of the
MCP server, and refused by the CLI, unless writes are turned on (`config writes true`).
"""
import inspect

TOOLS: dict = {}


def tool(fn=None, *, write: bool = False):
    def register(f):
        if not (f.__doc__ or "").strip():
            raise ValueError(f"tool {f.__name__} needs a docstring: it is the description agents read")
        f.write = write
        TOOLS[f.__name__] = f
        return f
    return register(fn) if fn is not None else register


def first_line(fn) -> str:
    return inspect.getdoc(fn).splitlines()[0]
