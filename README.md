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

> Make this template mine. It is for my **Fernhill** help desk at **https://support.fernhill.example**. I want to list, search and read my tickets and their comments.

The agent follows `AGENTS.md` and the `make-it-yours` skill in `.claude/skills/`. It asks you to sign in and to use the site for a minute while it records, then it writes the code. The steps are:

1. `python scripts/rename.py fernhill "Fernhill Tickets"`, then reinstall. The command, package and environment variables get your tool's name.
2. Set `BASE_URL` in `settings.py`, then `fernhill login`.
3. `fernhill capture`: you use the site, and the agent reads the list of endpoints it saw.
4. The agent fills in the rest of `settings.py` (how to tell you are signed in, and what extra the API needs besides cookies), writes `api.py` and `tools.py`, and tests them against your account.
5. If saved cookies stop working within minutes, the agent switches `MODE` to `"daemon"`.

You change three files: `settings.py`, `api.py` and `tools.py`. The `core/` folder stays as it is.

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
| `src/myservice/core/` | Login, refresh, transports, daemon, capture, CLI, MCP server | no |
| `demo/` | The demo site, and the demo copies of the three files that the core tests use | no |
| `scripts/rename.py` | Gives the template your tool's name | run once |

**Saved session or daemon?** Start with the saved session (`MODE = "session"`). It is simple and fast, and it needs no process that keeps running. Change to the daemon when the site's API needs something that lives only in the browser, such as a token that changes every few minutes or a header the page computes. In the daemon, one process owns each account's browser profile and sends every request from inside the signed-in browser. On macOS, `myservice daemon install` runs it under launchd. Elsewhere, run `myservice daemon run` under your service manager.

**Silent refresh.** Your identity provider keeps a long-lived cookie in the saved browser profile. When the session expires, the tool opens that profile headless and loads the site. The identity provider signs you in again with no form. The new session counts only once `WHOAMI_PATH` accepts it. If a password field stays on the screen, the tool stops and tells you to run `login` again.

## Commands

| Command | What it does |
|---|---|
| `myservice login [--account NAME] [--url URL]` | Sign in with a browser and save the session. Use `--account` for a second login (another tenant or instance). |
| `myservice logout [--account NAME] [--forget-browser]` | Forget a login, and with `--forget-browser` its browser profile too |
| `myservice capture [--account NAME]` | Record the site's API calls while you use it |
| `myservice config [KEY [VALUE]]` | Show or change a setting |
| `myservice daemon run\|status\|install\|uninstall` | Daemon mode |
| `myservice whoami`, `myservice list-accounts` | Built-in tools |
| `myservice <tool> --help` | Every tool in `tools.py`, with its arguments |

Settings (`myservice config`): `default_account`, `writes` (default false), `silent_refresh` (default true), and `channel` (`chrome`, `msedge`, or `""` for Playwright's Chromium).

Environment variables override them: `MYSERVICE_WRITES`, `MYSERVICE_SILENT_REFRESH` and `MYSERVICE_CHANNEL`. Other variables:
- `MYSERVICE_MODE` and `MYSERVICE_URL` override the values in `settings.py`;
- `MYSERVICE_HOME` moves the state folder;
- `MYSERVICE_SOCK` moves the daemon's socket;
- `MYSERVICE_IDLE` sets how many seconds the daemon keeps an idle browser open (default 300).

The state folder is `~/Library/Application Support/myservice` on macOS, and `~/.local/state/myservice` elsewhere. It holds `session.json` (0600), the browser profiles, the captures and the daemon's socket (0600).

## Tests

```sh
pytest                  # everything: about 10 seconds
pytest -m "not browser" # without a browser: under a second
TEST_CHANNEL="" pytest  # with Playwright's Chromium (run `playwright install chromium` once)
```

The core tests run against the demo site, using the demo copies of the service files in `demo/`. They keep passing while you change your own `settings.py`, `api.py` and `tools.py`. Add tests for your own tools next to them (see `AGENTS.md`).

## License

MIT. See `LICENSE`.
