"""The reusable part: login, refresh, transports, daemon, capture, CLI and MCP server.

A fork normally leaves this folder alone. It reads the service description from
`<package>.settings`, or from the module named in <PACKAGE>_SETTINGS (the tests use that to
run the core against the demo site, whatever the fork's own settings say).
"""
import importlib
import os

_PACKAGE = __name__.rsplit(".", 1)[0]
settings = importlib.import_module(os.environ.get(f"{_PACKAGE.upper()}_SETTINGS") or f"{_PACKAGE}.settings")
