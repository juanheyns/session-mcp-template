"""The command line: login, logout, capture, config, daemon, watch, and one command per tool."""
import argparse
import inspect
import json
import os
import pathlib
import subprocess
import sys
import time
import types
import typing
from xml.sax.saxutils import escape

from . import settings
from . import builtin as _builtin  # noqa: F401 - registers whoami and list_accounts (first, so they list first)
from .. import tools as _service_tools  # noqa: F401 - registers the service's tools
from . import state
from . import events
from .registry import TOOLS, first_line
from .transport import AuthExpired, ServiceError, transport_for

PACKAGE = __name__.split(".")[0]


class UsageError(RuntimeError):
    pass


# -- tools as commands ---------------------------------------------------------------
def _base_type(hint):
    """str | None -> str; anything unusual -> str."""
    origin = typing.get_origin(hint)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(hint) if a is not type(None)]
        hint = args[0] if len(args) == 1 else str
    return hint if hint in (str, int, float, bool) else str


def add_tool_command(sub, name, fn):
    doc = inspect.getdoc(fn)
    p = sub.add_parser(name.replace("_", "-"), help=first_line(fn) + (" [write]" if fn.write else ""),
                       description=doc)
    hints = typing.get_type_hints(fn)
    for pname, param in inspect.signature(fn).parameters.items():
        kind = _base_type(hints.get(pname, str))
        flag = "--" + pname.replace("_", "-")
        if param.default is inspect.Parameter.empty:
            p.add_argument(pname, type=kind if kind is not bool else str, metavar=pname.upper())
        elif kind is bool:
            p.add_argument(flag, dest=pname, action=argparse.BooleanOptionalAction, default=param.default)
        else:
            p.add_argument(flag, dest=pname, type=kind, default=param.default,
                           help=f"default: {param.default}" if param.default is not None else None)
    p.set_defaults(tool=fn)


def run_tool(fn, args):
    if fn.write and not state.writes_enabled():
        raise UsageError(f"{fn.__name__.replace('_', '-')} changes data, and writes are off. "
                         f"Turn them on with `{settings.NAME} config writes true`.")
    kwargs = {k: getattr(args, k) for k in inspect.signature(fn).parameters}
    out = fn(**kwargs)
    print(out if isinstance(out, str) else json.dumps(out, indent=2, default=str))


# -- built-in commands ---------------------------------------------------------------
def cmd_login(args):
    from . import login
    label = args.account or "default"
    if not state.valid_label(label):
        raise UsageError(f"Account labels are letters, digits, '.', '_' and '-': {label!r}")
    a = login.harvest(url=args.url, label=label, channel=args.channel, timeout=args.timeout)
    who = a.get("name") or a.get("user")
    print(f"Saved the session for {a['url']}" + (f" as {who}" if who else "") + f" (account {a['label']!r}).")


def cmd_logout(args):
    a = state.resolve_account(args.account)
    state.remove_account(a["label"])
    msg = f"Removed account {a['label']!r}."
    if args.forget_browser:
        import shutil
        shutil.rmtree(state.profile_dir(a["label"]), ignore_errors=True)
        msg += " Its browser profile is deleted too."
    print(msg)


def cmd_capture(args):
    from . import capture
    a = state.resolve_account(args.account)
    path, summary = capture.run(a, minutes=args.minutes)
    print(f"\nSaved {sum(s['count'] for s in summary)} responses to {path}\n")
    for s in sorted(summary, key=lambda s: s["endpoint"]):
        status = f"(HTTP {', '.join(map(str, s['statuses']))})" if any(s["statuses"]) else ""
        print(f"{s['count']:>4}  {s['endpoint']}   {status}".rstrip())


def _run_hook(command: str, ev: dict):
    """Run the user's command for one event: the event as JSON on stdin, its main fields in the environment."""
    env = {**os.environ}
    for key in ("seq", "source", "id", "type", "title", "account"):
        if ev.get(key) is not None:
            env[f"{state.ENV}_EVENT_{key.upper()}"] = str(ev[key])
    r = subprocess.run(command, shell=True, input=json.dumps(ev, default=str), text=True, env=env)
    if r.returncode != 0:
        print(f"warning: --exec exited {r.returncode} for event {ev.get('seq')}", file=sys.stderr)


def cmd_watch(args):
    sources = events.load_sources()
    if not sources:
        raise UsageError("This tool has no event sources. Add them to events.py (see core/events.py).")
    for name in args.source or []:
        if name not in sources:
            raise UsageError(f"No event source {name!r}. Sources: {', '.join(sources)}.")
    only = args.source or None
    t = transport_for(args.account)
    label = t.account["label"]
    if events.push_note():
        print(f"note: {events.push_note()}", file=sys.stderr)

    def handle(ev):
        print(json.dumps(ev, default=str), flush=True)
        if args.exec:
            _run_hook(args.exec, ev)
        if args.resume:
            events.save_reader_position(label, args.resume, ev["seq"])

    if args.resume and events.reader_position(label, args.resume) is not None:
        after = events.reader_position(label, args.resume)
    elif args.after is not None:
        after = args.after
    elif args.all:
        after = 0
    else:
        after = events.last_seq(label)
    if args.resume and events.reader_position(label, args.resume) is None:
        events.save_reader_position(label, args.resume, after)  # a new reader: its place starts here

    count = 0
    if args.all or args.after is not None or args.resume:
        for ev in events.read(label, after, only):  # what is in the log already, initial events too
            handle(ev)
            after, count = ev["seq"], count + 1
            if args.count and count >= args.count:
                return
    names = ", ".join(s.name for s in sources.values() if not only or s.name in only)
    print(f"Watching {label} ({names}). Ctrl-C ends it.", file=sys.stderr)
    deadline = time.monotonic() + args.timeout if args.timeout else None
    while deadline is None or time.monotonic() < deadline:
        wait = 60.0 if deadline is None else min(60.0, deadline - time.monotonic())
        try:
            found = events.wait(t, after, wait, only, on_error=lambda e: print(f"warning: {e}", file=sys.stderr))
        except AuthExpired:
            raise
        except ServiceError as e:  # the daemon restarts, the network drops: try again
            print(f"warning: {e} Trying again in 10 s.", file=sys.stderr)
            time.sleep(10)
            continue
        for ev in found:
            handle(ev)
            after, count = ev["seq"], count + 1
            if args.count and count >= args.count:
                return


def _parse_value(raw: str):
    low = raw.strip().lower()
    if low in ("true", "yes", "on", "1"):
        return True
    if low in ("false", "no", "off", "0"):
        return False
    if low in ("null", "none", ""):
        return None
    return raw


def cmd_config(args):
    cfg = state.load_config()
    if args.key is None:
        print(json.dumps({**cfg, "mode": settings.MODE, "state_dir": str(state.state_dir())}, indent=2))
        return
    if args.key not in state.DEFAULTS:
        raise UsageError(f"Unknown setting {args.key!r}. Settings: {', '.join(state.DEFAULTS)}.")
    if args.value is None:
        print(json.dumps(cfg.get(args.key)))
        return
    cfg[args.key] = _parse_value(args.value)
    state.save_config(cfg)
    print(f"{args.key} = {json.dumps(cfg[args.key])}")


LAUNCHD_LABEL = f"local.{settings.NAME}.daemon"


def _plist_path() -> pathlib.Path:
    return pathlib.Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _plist() -> str:
    log = state.state_dir() / "daemon.log"
    env = {k: v for k, v in os.environ.items() if k.startswith(state.ENV + "_")}
    env_xml = "".join(f"<key>{escape(k)}</key><string>{escape(v)}</string>" for k, v in env.items())
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key><array><string>{escape(sys.executable)}</string><string>-m</string><string>{PACKAGE}.core.daemon</string></array>
  <key>EnvironmentVariables</key><dict>{env_xml}</dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{escape(str(log))}</string>
  <key>StandardErrorPath</key><string>{escape(str(log))}</string>
</dict></plist>
"""


def cmd_daemon(args):
    if args.action == "run":
        from . import daemon
        daemon.main()
    elif args.action == "status":
        from .transport import daemon_call
        print(json.dumps(daemon_call("status", timeout=10), indent=2))
    elif args.action in ("install", "uninstall"):
        if sys.platform != "darwin":
            raise UsageError("install uses launchd (macOS). Elsewhere run `daemon run` under your service manager.")
        target, plist = f"gui/{os.getuid()}", _plist_path()
        subprocess.run(["launchctl", "bootout", f"{target}/{LAUNCHD_LABEL}"], capture_output=True)
        if args.action == "uninstall":
            plist.unlink(missing_ok=True)
            print(f"Stopped and removed {plist}.")
            return
        state.ensure_dir()
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_text(_plist())
        subprocess.run(["launchctl", "bootstrap", target, str(plist)], check=True)
        print(f"Installed {plist}; the daemon runs now and at every login.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=settings.NAME,
                                description=f"Read your own {settings.TITLE} data through your own browser login "
                                            f"(mode: {settings.MODE}).")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    s = sub.add_parser("login", help="sign in with a browser and save the session")
    s.add_argument("--account", help="a label for this login (default: 'default')")
    s.add_argument("--url", help=f"the service's URL (default: {settings.BASE_URL})")
    s.add_argument("--channel", help="browser: chrome, msedge, or '' for Playwright's Chromium")
    s.add_argument("--timeout", type=float, default=600, help="seconds to wait for sign-in")
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("logout", help="forget a saved login")
    s.add_argument("--account")
    s.add_argument("--forget-browser", action="store_true", help="also delete its browser profile")
    s.set_defaults(func=cmd_logout)

    s = sub.add_parser("capture", help="record the site's API calls while you use it")
    s.add_argument("--account")
    s.add_argument("--minutes", type=float, default=10, help="stop after this long (default 10)")
    s.set_defaults(func=cmd_capture)

    s = sub.add_parser("config", help=f"show or change a setting: {', '.join(state.DEFAULTS)}")
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="?")
    s.set_defaults(func=cmd_config)

    s = sub.add_parser("daemon", help="daemon mode: run, status, install, uninstall")
    s.add_argument("action", choices=["run", "status", "install", "uninstall"])
    s.set_defaults(func=cmd_daemon)

    if events.load_sources():
        s = sub.add_parser("watch", help="print new events as JSON lines, and run a command for each",
                           description="Print each new event (alert, notification, change) as one JSON line. "
                                       "Poll sources run in this process; push sources run in the daemon.")
        s.add_argument("--account")
        s.add_argument("--source", action="append", help="only this source (repeat for more)")
        s.add_argument("--exec", metavar="COMMAND",
                       help=f"run COMMAND for each event, with the event as JSON on stdin and "
                            f"{state.ENV}_EVENT_SEQ, _SOURCE, _ID, _TYPE, _TITLE, _ACCOUNT set")
        start = s.add_mutually_exclusive_group()
        start.add_argument("--all", action="store_true", help="start with every event in the log")
        start.add_argument("--after", type=int, metavar="SEQ", help="start after this event's seq")
        start.add_argument("--resume", metavar="NAME",
                           help="keep this reader's place: start where the last run with this NAME stopped")
        s.add_argument("--count", type=int, help="stop after this many events")
        s.add_argument("--timeout", type=float, help="stop after this many seconds")
        s.set_defaults(func=cmd_watch)

    for name, fn in TOOLS.items():
        if getattr(fn, "events", False) and not events.load_sources():
            continue
        add_tool_command(sub, name, fn)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if getattr(args, "tool", None):
            run_tool(args.tool, args)
        else:
            args.func(args)
    except (ServiceError, state.NoAccount, UsageError) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        if type(e).__name__ == "LoginRequired":
            print(f"error: {e}", file=sys.stderr)
            sys.exit(1)
        raise


if __name__ == "__main__":
    main()
