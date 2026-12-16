# AGENTS.md

This repository is a template for a CLI and an MCP server that read the user's own data from a web app through the user's own browser login. Read `README.md` for what it does. This file says how to work in it.

## When the user asks you to make the template theirs

Follow the skill in `.claude/skills/make-it-yours/SKILL.md`. It covers the whole path: rename, login, capture, settings, API, tools, tests and mode. If your agent does not load skills, read that file and follow it as a checklist.

## What to change, and what not to

- Change `src/<package>/settings.py`, `api.py` and `tools.py`. That is where the service lives.
- Leave `src/<package>/core/` as it is. If the core cannot do what a service needs, add a hook to `settings.py` and use it from the core. Do not put one service's details in the core.
- Leave `demo/` as it is: the core tests use it.

## Rules for tools

- **One function = one tool.** Decorate it with `@tool` from `core/registry.py`. Its name becomes the MCP tool and the CLI command (`list_notes` -> `list-notes`).
- **The docstring is the description agents read.** Its first line says what the tool does and when to use it. Name the ids it returns and the tool that takes them ("by the id that list_notes shows").
- **Every tool takes `account: str | None = None` as its last parameter.**
- **Types:** `str`, `int`, `float`, `bool`, and `X | None`. A parameter without a default is required.
- **Return Markdown** (use `core/markdown.py`) for lists and records people read, and **JSON data** for things code uses.
- **Read-only by default.** A tool that creates, changes, sends or deletes anything is `@tool(write=True)`. It is left out of the MCP server and refused by the CLI until the user turns writes on. Prefer the safest write: save a draft rather than send it.
- **Keep the tools few and useful:** a list or search that returns ids, and a get that returns one item in full. Do not mirror every endpoint.
- **Errors:** raise `ServiceError` with a sentence that says what went wrong and what to do. The transports already turn a signed-out answer into "run `<name> login`".

## Rules for api.py

- One method per endpoint. Send it with `self.t.request(method, path, params=..., json_body=..., headers=...)`, and return plain data (`.ok().json()`).
- Use only paths on the account's host. The daemon refuses other hosts.
- Handle paging inside the method, with a limit.
- No formatting here: that goes in `tools.py`.

## Finding endpoints with capture

`<name> capture` opens the user's signed-in browser and records every JSON response from the service's host while the user clicks around. At the end it prints a list such as `GET /api/notes/{id}` and the path of a JSON Lines file (one object per response: method, URL, status, masked headers, request body and response body, cut at 20 kB).

- Ask the user to open the pages that show what the tools should read, and to search for something.
- Read the printed list first, then the file. The file is in the state folder. Read the responses for the endpoints you need: grep by path, do not load the whole file.
- **The file holds the user's own data.** Do not paste it into commits, issues or chats. Do not copy it into the repository. Secrets are masked, but check before you quote any part of it.
- If what you need is missing (a header the API wants, a token), look for it in the masked request headers and in the page: a JavaScript global, `localStorage`, a meta tag. Then read it with `HARVEST_JS` and send it with `auth_headers`.

## Tests

- `pytest` runs everything (about 10 s). `pytest -m "not browser"` runs in under a second.
- The core tests use the demo site with `demo/demo_settings.py` and `demo/demo_tools.py`. They must keep passing. Never change them to fit a service.
- Test your own tools without the network: give `Api` a fake transport that returns recorded responses, made from the capture and **with personal data replaced by made-up values**. Put them in `tests/test_<name>_tools.py`.
- Before you say a tool works, run it against the user's account (`<name> <tool>`) and show the user the output.

## Git

- Never commit `session.json`, a browser profile or a capture file. `.gitignore` covers them. Check `git status` before each commit.
