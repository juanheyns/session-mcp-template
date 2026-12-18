# AGENTS.md

This repository is a template for a CLI and an MCP server that read the user's own data from a web app through the user's own browser login. Read `README.md` for what it does. This file says how to work in it.

## When the user asks you to make the template theirs

Follow the skill in `.claude/skills/make-it-yours/SKILL.md`. It covers the whole path: rename, login, capture, settings, API, tools, events, tests and mode. If your agent does not load skills, read that file and follow it as a checklist.

## What to change, and what not to

- Change `src/<package>/settings.py`, `api.py`, `tools.py` and `events.py`. That is where the service lives. Delete `events.py` if the user wants no events.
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

## Rules for events.py

- **One function = one event source.** `@poll(every=N)` asks an endpoint; `@push(kind, match=...)` listens in the daemon's browser. The kinds and what each function gets are in `core/events.py`. The docstring's first line says what the source reports.
- **Prefer a poll source** when the site has a list of notifications or a "since" query: it works in both modes and misses nothing between runs. Use `every` of 30 to 300 seconds; do not load the service.
- **Use a push source** when events come only through the page's live channel, or when they must arrive in seconds. It needs `MODE = "daemon"`. Set `EVENTS_PAGE` to a page that opens that channel.
- **Every event has a stable `id`** (the service's own id when it has one), so the same alert is logged once. Add `type`, `title`, `text` and `url` when you have them.
- **Return [] for messages that are not events** (heartbeats, typing, presence). A push function gets every frame on the channel.
- **The poll function gets the cursor it returned last time** (None the first time). Return `(events, cursor)`. Use the service's own cursor or the newest time you saw. The first poll's events are marked "initial"; do not try to skip them yourself.
- **No writes in a source.** Reading only. A response to an event is a write tool that the user turns on, or the user's own `watch --exec` command.
- **Do not hardcode the browser hooks.** If a source needs a hook in the page (an unread badge, the page title), put the JavaScript in `settings.EVENTS_JS` and send with `window.__sessionEmit("<source name>", payload)`.

## Finding endpoints with capture

`<name> capture` opens the user's signed-in browser and records every JSON response from the service's host while the user clicks around. At the end it prints a list such as `GET /api/notes/{id}` and the path of a JSON Lines file (one object per response: method, URL, status, masked headers, request body and response body, cut at 20 kB).

- Ask the user to open the pages that show what the tools should read, and to search for something.
- Read the printed list first, then the file. The file is in the state folder. Read the responses for the endpoints you need: grep by path, do not load the whole file.
- **The file holds the user's own data.** Do not paste it into commits, issues or chats. Do not copy it into the repository. Secrets are masked, but check before you quote any part of it.
- If what you need is missing (a header the API wants, a token), look for it in the masked request headers and in the page: a JavaScript global, `localStorage`, a meta tag. Then read it with `HARVEST_JS` and send it with `auth_headers`.
- **For events,** ask the user to keep the page open until something happens (or to make it happen: send themselves a message). The list then shows `WS <path>` (WebSocket frames), `SSE <path>` (Server-Sent Events), `NOTIFY <page>` (desktop notifications) and long-poll `GET`s. Records have a `kind`: `http`, `websocket`, `sse` or `notification`. Read a few frames of the channel to learn which messages are events.

## Tests

- `pytest` runs everything (about 30 s). `pytest -m "not browser"` runs in about 15 s.
- The core tests use the demo site with `demo/demo_settings.py`, `demo/demo_tools.py` and `demo/demo_events.py`. They must keep passing. Never change them to fit a service.
- Test your own tools without the network: give `Api` a fake transport that returns recorded responses, made from the capture and **with personal data replaced by made-up values**. Put them in `tests/test_<name>_tools.py`.
- Test event sources the same way: call each poll function with a fake transport, and each push function with recorded frames (made-up data). Put them in `tests/test_<name>_events.py`.
- Before you say a tool works, run it against the user's account (`<name> <tool>`) and show the user the output. For events, run `<name> watch --count 1` and ask the user to make an event happen.

## Git

- Never commit `session.json`, a browser profile, a capture file or an event log. `.gitignore` covers them. Check `git status` before each commit.
