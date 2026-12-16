import asyncio
import json

import pytest

from myservice.core import cli, mcp_server
from myservice.core.registry import TOOLS, tool


def run_cli(capsys, *argv):
    code = 0
    try:
        cli.main(list(argv))
    except SystemExit as e:
        code = e.code
    out, err = capsys.readouterr()
    return code, out, err


def test_every_tool_is_a_command():
    names = set(cli.build_parser()._subparsers._group_actions[0].choices)
    assert {"login", "capture", "list-notes", "get-note", "create-note", "whoami", "list-accounts"} <= names


def test_tool_reads_as_markdown(account, capsys):
    code, out, _ = run_cli(capsys, "list-notes", "--query", "groc")
    assert code == 0 and "| Groceries |" in out and "Ideas" not in out


def test_whoami_is_live(account, capsys):
    code, out, _ = run_cli(capsys, "whoami")
    assert code == 0 and json.loads(out)["user"] == "tester"


def test_writes_are_refused_until_turned_on(account, capsys, monkeypatch):
    code, _, err = run_cli(capsys, "create-note", "Hello", "World")
    assert code == 1 and "writes are off" in err
    monkeypatch.setenv("MYSERVICE_WRITES", "1")
    code, out, _ = run_cli(capsys, "create-note", "Hello", "World")
    assert code == 0 and json.loads(out)["title"] == "Hello"


def test_missing_note_is_a_clean_error(account, capsys):
    code, _, err = run_cli(capsys, "get-note", "999999")
    assert code == 1 and "No note" in err


def test_not_signed_in_is_a_clean_error(home, capsys):
    code, _, err = run_cli(capsys, "list-notes")
    assert code == 1 and "myservice login" in err


def test_option_types_come_from_the_signature(capsys):
    @tool
    def sample(name: str, count: int = 2, loud: bool = False, ratio: float | None = None,
               account: str | None = None) -> dict:
        """A sample tool."""
        return {"name": name, "count": count, "loud": loud, "ratio": ratio}
    try:
        code, out, _ = run_cli(capsys, "sample", "x", "--count", "3", "--loud", "--ratio", "0.5")
        assert json.loads(out) == {"name": "x", "count": 3, "loud": True, "ratio": 0.5}
    finally:
        del TOOLS["sample"]


def test_a_tool_needs_a_docstring():
    with pytest.raises(ValueError, match="docstring"):
        tool(lambda: None)


def mcp_tools(server):
    return {t.name for t in asyncio.run(server.list_tools())}


def test_mcp_hides_write_tools_unless_writes_are_on(home, monkeypatch):
    assert "create_note" not in mcp_tools(mcp_server.build())
    assert {"list_notes", "get_note", "whoami", "list_accounts"} <= mcp_tools(mcp_server.build())
    monkeypatch.setenv("MYSERVICE_WRITES", "1")
    assert "create_note" in mcp_tools(mcp_server.build())


def test_mcp_call(account):
    result = asyncio.run(mcp_server.build().call_tool("list_notes", {"limit": 1}))
    text = json.dumps(result, default=lambda o: getattr(o, "text", str(o)))
    assert "Ideas" in text and "Groceries" not in text
