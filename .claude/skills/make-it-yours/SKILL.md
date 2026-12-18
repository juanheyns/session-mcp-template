---
name: make-it-yours
description: Turn this template into a CLI and MCP server for one real web app, read through the user's own browser login. Use when the user asks to make the template theirs, adapt it to a service (Slack, Outlook, Zoom, ServiceNow, Jira, ...), add a service, or "make it work for X".
---

# Make the template yours

You turn the demo into a tool for one real service. The user's part is small: they answer a few questions, sign in, and use the site for a minute while you record. You do the rest. Tell the user what you are on at each step, in one line.

## 1. Ask, in one message

- **The service and its URL**, as the user opens it in the browser (for example `https://acme.service-now.com`, `https://outlook.office.com/mail/`).
- **What the tools should read:** two to five things, for example "my incidents and their comments", "search my mail, read one message".
- **A name** for the command, lowercase with hyphens (suggest one, such as `servicenow` or `outlook-mail`).
- **Whether anything should be watched:** events such as "a ticket assigned to me", "a new direct message", "an alert on my service". The default is none.
- **Whether anything must write.** The default is no. If yes, name the one write and its safest form (a draft, not a send).

## 2. Rename and install

```sh
python scripts/rename.py <name> "<Title>"
pip uninstall -y myservice; pip install -e '.[test]'
pytest -q
```

The tests must pass before you go on. From here on, `<name>` is the command and `<package>` the folder under `src/`.

## 3. Point it at the service and sign in

- In `src/<package>/settings.py`, set `BASE_URL` to the service's URL, and `TITLE`.
- Ask the user to run `<name> login`. A browser opens, and they sign in as they always do. `login` finishes by itself once `WHOAMI_PATH` answers. Until you set the right path after the capture (step 4), it does not answer, so tell the user to **press Enter in the terminal once the site has loaded**. Then `login` saves the session anyway.

## 4. Record and read the API

Ask the user to run `<name> capture` and, in the browser that opens, to open the pages that show what the tools should read, to search once, and to open one item. Then they close the window. Read the endpoint list it prints, then grep the JSON Lines file for the endpoints you need (see AGENTS.md, "Finding endpoints with capture"). Treat the file as the user's private data.

Find:
- **A cheap "who am I" endpoint** for `WHOAMI_PATH`. Make `identity()` return `{"user": ..., "name": ...}` from it, with `user` set to None when the answer means "not signed in" (some services answer 200 for a guest).
- **What the API needs besides cookies:** look at the masked request headers on the calls you need. A CSRF or canary header, or a bearer token, usually comes from the page: a JavaScript global, `localStorage`, `sessionStorage`, a meta tag or a cookie. Write `HARVEST_JS` to return it, and `auth_headers()` to send it.
- **What "signed out" looks like:** usually 401, 403 or a redirect. Adjust `signed_out()` if the service does something else, such as a 200 with a login page.
- **The endpoints for each tool,** with their parameters and paging.
- **For events, where they come from** (AGENTS.md, "Rules for events.py"). Ask the user to leave the page open and make an event happen while the capture runs. In the list, look for a notifications endpoint with a cursor or "since" (a poll source), then for `WS`, `SSE`, `NOTIFY` lines and long-poll `GET`s (push sources).

## 5. Write the code

- `api.py`: one method per endpoint (AGENTS.md, "Rules for api.py").
- `tools.py`: replace the demo tools (AGENTS.md, "Rules for tools"). Keep `whoami` and `list_accounts`: they come from the core.
- `events.py`: replace the demo sources with one or two real ones (AGENTS.md, "Rules for events.py"), or delete the file if the user wants no events. For a push source, set `MODE = "daemon"` and `EVENTS_PAGE`, and `EVENTS_JS` only for an `emit` source. `list_events`, `wait_for_events` and `watch` come from the core.
- `settings.INSTRUCTIONS`: two or three sentences for the MCP client. What the tools are for, which one to call first, which ids flow from one tool to the next, and that writes are off unless turned on.
- Update the README: the title, what the tool reads, and the commands. Keep the "Read this first" note.

## 6. Check it against the real account

Run each tool with the user's account and show the user the output. Then expire the session to check the refresh: ask the user to sign out of the site in their normal browser, or wait until the session times out, and run a tool again.

- **If saved cookies stop working within minutes even though the refresh succeeds,** or the API needs a value that changes on every page load, set `MODE = "daemon"`, run `<name> daemon run` in another terminal (or `<name> daemon install` on macOS), and check again.
- **If the refresh always asks for a password,** that is the identity provider's policy, and `login` is needed each time the session ends. Tell the user. Do not try to automate typing the password.

## 7. Tests and finish

- Add `tests/test_<name>_tools.py`: the tools against a fake transport, with responses made from the capture and **personal data replaced by made-up values**. Keep every existing test passing.
- If there are events, add `tests/test_<name>_events.py` in the same way, and run `<name> watch --count 1` while the user makes an event happen.
- If the user wants events pushed into Claude Code, show them `claude mcp add <name> -- "$PWD/.venv/bin/<name>-mcp" --claude-channel` and `claude --dangerously-load-development-channels server:<name>`. Tell them that channels are a research preview, and that event text comes from other people.
- Run `pytest -q`.
- Show the user how to add the MCP server: `claude mcp add <name> -- "$PWD/.venv/bin/<name>-mcp"`.
- If the user has uv, offer to install the tool as a command (README, "Install it as a command with uv"): `uv tool install --editable .`, then `claude mcp add <name> -- ~/.local/bin/<name>-mcp`. Give MCP clients the full path, not a bare command name.
- Before any commit, check `git status`: no `session.json`, no profile, no capture.
