# session-mcp-template

A template for a CLI and an MCP server that read **your own data** from a web app, through **your own browser login**.

Many work apps (chat, mail, meeting notes, ticket systems) have no API that you can use without an app registration, an admin's approval or a paid plan. But you use them in the browser every day. This template turns that browser login into a command-line tool and an MCP server, so you and your agents can read your own data from the terminal.

Fork it, then make it yours with a few prompts to your coding agent. The template already handles the parts that are the same for every service:

- **Login:** a real browser window, so SSO, MFA and "remember this device" work as they always do.
- **Silent refresh:** when the session expires, the tool renews it headless from the saved browser profile, with no input from you, for as long as your identity provider remembers you.
- **Two modes:** saved cookies and plain HTTP, or a daemon that keeps a headless browser signed in, for sites whose tokens are short-lived or tied to the browser.
- **Capture:** records the site's own API calls while you use it, with secrets masked. Your agent reads the recording to find the endpoints.
- **Tools written once:** each tool is one Python function. It becomes a CLI command and an MCP tool.
- **Read-only by default:** tools that change data exist only when you turn writes on.
- **Events:** alerts and notifications as they happen, from the site's own channel (polling, long-poll, WebSocket, Server-Sent Events, desktop notifications). Watch them from the terminal, run a command for each, let an agent wait for them, or push them into Claude Code.
- **Tests,** against a small demo site that ships with the template.

> **Read this first.** These tools act as you, with your own session. They can only do what you can already do in the browser, but they do it without the app registration or admin approval the service may expect. Use them for **your own data and your own account**. Check your organization's IT policy and the service's terms before you use one at work. Keep the tools read-only unless you need writes. Your session stays on your machine, in a file only you can read. Never commit it, and never share a capture file.

## Try it with the demo site

You need Python 3.10 or later and Google Chrome. Playwright's own Chromium also works: set `channel` to `""`.

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'

python demo/server.py &          # a local site at http://127.0.0.1:8765
myservice login                  # a browser opens: any name, password "demo"
myservice whoami
myservice list-notes
myservice get-note 1
```

Then give it to Claude Code:

```sh
claude mcp add myservice -- "$PWD/.venv/bin/myservice-mcp"
```

Other MCP clients start the same command over stdio.

## Make it yours

Open the fork in your coding agent and say:

> Make this template mine. It is for my **Fernhill** help desk at **https://support.fernhill.example**. I want to list, search and read my tickets and their comments, and to know when a ticket is assigned to me.

The agent follows `AGENTS.md` and the `make-it-yours` skill in `.claude/skills/`. It asks you to sign in and to use the site for a minute while it records, then it writes the code. The steps are:

1. `python scripts/rename.py fernhill "Fernhill Tickets"`, then reinstall. The command, package and environment variables get your tool's name.
2. Set `BASE_URL` in `settings.py`, then `fernhill login`.
3. `fernhill capture`: you use the site, and the agent reads the list of endpoints it saw.
4. The agent fills in the rest of `settings.py` (how to tell you are signed in, and what extra the API needs besides cookies), writes `api.py` and `tools.py`, and tests them against your account.
5. If you want events, the agent writes `events.py` from what the capture saw the site push.
6. If saved cookies stop working within minutes, or the events come only through the page's live channel, the agent switches `MODE` to `"daemon"`.

You change `settings.py`, `api.py`, `tools.py` and, for events, `events.py`. The `core/` folder stays as it is.

## Install it as a command with uv

When your tool works, you can install it with [uv](https://docs.astral.sh/uv/) as a command of its own. Then you do not need the repository's `.venv` to use it:

```sh
# Editable: a change in the repository is live at once. Use this while you still change the code.
uv tool install --editable .

# Or a fixed copy from your fork. Update it with `uv tool upgrade myservice`.
uv tool install git+https://github.com/<you>/<your-fork>
```

- `myservice` and `myservice-mcp` go into `~/.local/bin` (`uv tool dir --bin` shows the folder). Run `uv tool update-shell` once if that folder is not on your PATH.
- Your logins stay where they are. The session and the browser profiles are in the state folder, not in the install.
- With `--editable`, run the install again with `--reinstall` only when `pyproject.toml` changes (a new dependency or command).
- Keep the repository's `.venv` for the tests: the tool install does not have pytest.

Give the full path to MCP clients. They often start a server with a short PATH, and then a bare `myservice-mcp` is not found:

```sh
claude mcp add myservice -- ~/.local/bin/myservice-mcp
claude mcp add myservice -- ~/.local/bin/myservice-mcp --claude-channel   # with events in Claude Code
```

`myservice daemon install` (macOS) starts the daemon with the Python of the install that runs it. Run it again after you change from the `.venv` to the tool install.

## How it works

```
             session mode                                daemon mode
  CLI / MCP ──► api.py ──► HttpTransport          CLI / MCP ──► api.py ──► DaemonTransport
                            │ saved cookies                                  │ Unix socket
                            ▼                                                ▼
                         service  ◄── refresh: headless browser,          daemon: one headless browser
                                      saved profile, no input             per account, signed in; sends
                                                                          each request from inside it
```

| File | What it is | Change it? |
|---|---|---|
| `src/myservice/settings.py` | The service: URL, mode, how to check you are signed in, extra values to read from the page, headers | **yes** |
| `src/myservice/api.py` | The service's endpoints as Python methods | **yes** |
| `src/myservice/tools.py` | The tools: one function each, CLI command and MCP tool | **yes** |
| `src/myservice/events.py` | Where events come from: one function for each source | **yes**, or delete it |
| `src/myservice/core/` | Login, refresh, transports, daemon, capture, events, CLI, MCP server | no |
| `demo/` | The demo site, and the demo copies of the service files that the core tests use | no |
| `scripts/rename.py` | Gives the template your tool's name | run once |

**Saved session or daemon?** Start with the saved session (`MODE = "session"`). It is simple and fast, and it needs no process that keeps running. Change to the daemon when the site's API needs something that lives only in the browser, such as a token that changes every few minutes or a header the page computes. In the daemon, one process owns each account's browser profile and sends every request from inside the signed-in browser. On macOS, `myservice daemon install` runs it under launchd. Elsewhere, run `myservice daemon run` under your service manager.

## Events

Many web apps tell the open page when something happens: a new message, an alert, a ticket assigned to you. `events.py` says where the service's events come from. Each function is one **event source**:

```python
@poll(every=60)
def notifications(t, cursor):
    """Your notifications, from the bell."""
    data = t.request("GET", "/api/notifications", params={"since": cursor}).ok().json()
    return data["items"], data["cursor"]

@push("websocket", match=r"/realtime")
def realtime(frame):
    """What the site pushes over its WebSocket."""
    msg = json.loads(frame)
    return [msg] if msg.get("type") == "alert" else []
```

| Kind | What it hears | Mode |
|---|---|---|
| `@poll(every=N)` | an API endpoint, every N seconds, with a cursor | both |
| `@push("websocket", match=…)` | each frame on a WebSocket whose URL matches | daemon |
| `@push("sse", match=…)` | each Server-Sent Event, from `EventSource` or a `fetch()` stream | daemon |
| `@push("response", match=…)` | each matching HTTP response: a long-poll, or the page's own polling | daemon |
| `@push("notification")` | each desktop notification the page shows | daemon |
| `@push("emit")` | what your JavaScript in `settings.EVENTS_JS` sends with `window.__sessionEmit(name, payload)`: an unread badge, the page title | daemon |

Push sources listen inside the daemon's signed-in browser, on `settings.EVENTS_PAGE`, which the daemon keeps open while someone watches. Browser push (Web Push from a service worker) does not reach a headless browser. Use the channel the open page uses instead: `capture` shows it.

Every event goes into the account's event log (`events/<account>.jsonl` in the state folder, user-only), once for each `(source, id)`, with a sequence number. You can use the log in four ways:

- **`myservice watch`** prints each new event as a JSON line. `--exec COMMAND` runs a command for each event, with the event as JSON on stdin. `--resume NAME` keeps its place, so a watcher that restarts misses nothing.
  ```sh
  myservice watch --resume notify --exec 'osascript -e "display notification \"$MYSERVICE_EVENT_TITLE\""'
  ```
- **`list_events` and `wait_for_events`**, MCP tools (and CLI commands): an agent lists the latest events, then waits for new ones, with the `next` number each answer gives.
- **A Claude Code channel:** `myservice-mcp --claude-channel` pushes each new event into the Claude Code session by itself. Channels are a [research preview](https://code.claude.com/docs/en/channels): add the server, then start Claude Code with `claude --dangerously-load-development-channels server:myservice`. On a Team or Enterprise plan, an admin must turn channels on.
  ```sh
  claude mcp add myservice -- "$PWD/.venv/bin/myservice-mcp" --claude-channel
  ```
- **Always on:** in daemon mode, `myservice config watch true` keeps every account's events page open, even when nobody watches.

Events from a poll source's first poll are marked `"initial"`: they were there before you watched, so `watch` and `wait_for_events` skip them. `list_events` and `watch --all` show them.

> **Event text comes from other people.** Anyone who can send you a message or an alert in the service writes part of what the agent reads. The MCP server tells the agent to treat events as data, not instructions. Keep writes off unless you need them. Let an event *start* work that you check, not a change that nobody reviews.

**Silent refresh.** Your identity provider keeps a long-lived cookie in the saved browser profile. When the session expires, the tool opens that profile headless and loads the site. The identity provider signs you in again with no form. The new session counts only once `WHOAMI_PATH` accepts it. If a password field stays on the screen, the tool stops and tells you to run `login` again.

## Commands

| Command | What it does |
|---|---|
| `myservice login [--account NAME] [--url URL]` | Sign in with a browser and save the session. Use `--account` for a second login (another tenant or instance). |
| `myservice logout [--account NAME] [--forget-browser]` | Forget a login, and with `--forget-browser` its browser profile too |
| `myservice capture [--account NAME]` | Record the site's API calls while you use it |
| `myservice config [KEY [VALUE]]` | Show or change a setting |
| `myservice daemon run\|status\|install\|uninstall` | Daemon mode |
| `myservice watch [--exec CMD] [--resume NAME] [--source NAME] [--all\|--after SEQ] [--count N] [--timeout S]` | Print new events, and run a command for each |
| `myservice-mcp [--claude-channel]` | The MCP server; with `--claude-channel`, it also pushes events into Claude Code |
| `myservice whoami`, `myservice list-accounts` | Built-in tools |
| `myservice <tool> --help` | Every tool in `tools.py`, with its arguments |

Settings (`myservice config`): `default_account`, `writes` (default false), `silent_refresh` (default true), `channel` (`chrome`, `msedge`, or `""` for Playwright's Chromium), `watch` (daemon mode: keep the events pages open all the time, default false) and `claude_channel` (the MCP server always pushes events into Claude Code, default false).

Environment variables override them: `MYSERVICE_WRITES`, `MYSERVICE_SILENT_REFRESH`, `MYSERVICE_CHANNEL`, `MYSERVICE_WATCH` and `MYSERVICE_CLAUDE_CHANNEL`. Other variables:
- `MYSERVICE_MODE` and `MYSERVICE_URL` override the values in `settings.py`;
- `MYSERVICE_HOME` moves the state folder;
- `MYSERVICE_SOCK` moves the daemon's socket;
- `MYSERVICE_IDLE` sets how many seconds the daemon keeps an idle browser open (default 300);
- `MYSERVICE_EVENTS_KEEP` sets how many events the log keeps for each account (default 1000).

The state folder is `~/Library/Application Support/myservice` on macOS, and `~/.local/state/myservice` elsewhere. It holds `session.json` (0600), the browser profiles, the captures, the event logs (0600) and the daemon's socket (0600).

## Tests

```sh
pytest                  # everything: about 30 seconds
pytest -m "not browser" # without a browser: about 15 seconds
TEST_CHANNEL="" pytest  # with Playwright's Chromium (run `playwright install chromium` once)
```

The core tests run against the demo site, using the demo copies of the service files in `demo/`. The demo sends each alert on every channel (poll, long-poll, WebSocket, two Server-Sent Event streams, desktop notifications and an unread badge), so each kind of event source is tested. They keep passing while you change your own `settings.py`, `api.py` and `tools.py`. Add tests for your own tools next to them (see `AGENTS.md`).

## License

MIT. See `LICENSE`.
