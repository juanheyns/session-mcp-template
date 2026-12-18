"""Events: the sources, the log, polling, `watch`, the MCP tools, the Claude Code channel,
and (with a browser) capture and the daemon's push sources, against the demo site."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest
import server as demo_server

from myservice.core import builtin, cli, events, mcp_server, state
from myservice.core.transport import HttpTransport, daemon_call

PKG = state.__name__.split(".")[0]
PUSH = {"live", "stream", "feed", "longpoll", "desktop", "unread"}


def transport(account):
    return HttpTransport(state.find_account(account["label"]), refresh=False)


def alert_later(title, delay=0.3, user="Tester"):
    timer = threading.Timer(delay, lambda: demo_server.STORE.alert(title, "from the test", user=user))
    timer.start()
    return timer


def run_cli(capsys, *argv):
    code = 0
    try:
        cli.main(list(argv))
    except SystemExit as e:
        code = e.code
    out, err = capsys.readouterr()
    return code, out, err


# -- sources -----------------------------------------------------------------------------
def test_the_demo_has_one_source_of_each_kind():
    kinds = {s.kind for s in events.load_sources().values()}
    assert kinds == {"poll", *events.KINDS}
    assert {s.name for s in events.push_sources()} == PUSH


@pytest.mark.parametrize("make,message", [
    (lambda: events.push("carrier-pigeon"), "push kind"),
    (lambda: events.push("websocket"), "needs `match`"),
    (lambda: events.push("emit", match="x"), "takes no `match`"),
    (lambda: events.poll(every=0), "more than 0"),
    (lambda: events.poll(lambda t, c: ([], c)), "docstring"),
])
def test_bad_sources_are_refused(make, message):
    with pytest.raises(ValueError, match=message):
        make()


# -- the log -----------------------------------------------------------------------------
def test_the_log_keeps_each_event_once_in_order(home):
    first = events.append("default", "s", [{"id": 1, "title": "a"}, {"id": 2, "title": "b"}])
    again = events.append("default", "s", [{"id": 2, "title": "b"}, {"id": 3, "title": "c"}])
    other = events.append("default", "t", [{"id": 1, "title": "same id, other source"}])
    assert [e["seq"] for e in first + again + other] == [1, 2, 3, 4]
    assert [e["id"] for e in events.read("default", 1)] == ["2", "3", "1"]
    assert oct(events.log_path("default").stat().st_mode & 0o777) == "0o600"


def test_an_event_without_an_id_gets_one_from_its_content(home):
    a = events.append("default", "s", [{"title": "x"}])
    assert a and not events.append("default", "s", [{"title": "x"}])
    assert events.append("default", "s", ["plain text"])[0]["data"] == "plain text"


def test_the_log_keeps_the_last_events_only(home, monkeypatch):
    monkeypatch.setattr(events, "KEEP", 5)
    for i in range(20):
        events.append("default", "s", [{"id": i}])
    kept = events.read("default")
    assert len(kept) <= 6 and kept[-1]["seq"] == 20


def test_a_reader_past_a_new_log_starts_again(home):
    events.append("default", "s", [{"id": 1}])
    assert [e["seq"] for e in events.read("default", after=500)] == [1]


# -- polling -----------------------------------------------------------------------------
def test_the_first_poll_is_marked_initial_and_the_cursor_is_kept(account):
    t = transport(account)
    first, errors = events.poll_due(t)
    assert not errors and [e["type"] for e in first] == ["welcome"] and first[0]["initial"]
    assert events.poll_due(t)[0] == []  # not due yet
    demo_server.STORE.alert("Server is down")
    new, _ = events.poll_due(t, force=True)
    assert [e["title"] for e in new] == ["Server is down"] and "initial" not in new[0]
    assert events.poll_state("default")["notifications"]["cursor"] == new[0]["id"]


def test_a_failing_source_is_reported_and_the_others_go_on(account, monkeypatch):
    def broken(t, cursor):
        """Always fails."""
        raise RuntimeError("boom")
    monkeypatch.setitem(events.SOURCES, "broken", events.Source(broken, "poll", every=60))
    new, errors = events.poll_due(transport(account))
    assert errors == ["broken: boom"] and [e["source"] for e in new] == ["notifications"]


def test_wait_returns_new_events_and_skips_initial_ones(account):
    t = transport(account)
    events.poll_due(t)
    timer = alert_later("Disk is full")
    try:
        found = events.wait(t, 0, timeout=15)
    finally:
        timer.cancel()
    assert [e["title"] for e in found] == ["Disk is full"]


# -- watch -------------------------------------------------------------------------------
def test_watch_prints_new_events_as_json_lines(account, capsys):
    events.poll_due(transport(account))
    timer = alert_later("Build failed")
    try:
        code, out, err = run_cli(capsys, "watch", "--count", "1", "--timeout", "20")
    finally:
        timer.cancel()
    assert code is None or code == 0, err
    assert json.loads(out.splitlines()[0])["title"] == "Build failed"


def test_watch_runs_a_command_for_each_event(account, capsys, home):
    events.poll_due(transport(account))
    seen = home / "seen.txt"
    timer = alert_later("Deploy done")
    try:
        code, _, err = run_cli(capsys, "watch", "--count", "1", "--timeout", "20", "--exec",
                               f'printf "%s " "$MYSERVICE_EVENT_SOURCE" "$MYSERVICE_EVENT_TITLE" > {seen}; cat >> {seen}')
    finally:
        timer.cancel()
    assert not code, err
    head, body = seen.read_text().split(" ", 1)
    assert head == "notifications" and body.startswith("Deploy done ")
    assert json.loads(body[len("Deploy done "):])["title"] == "Deploy done"


def test_watch_all_and_resume(account, capsys):
    events.poll_due(transport(account))
    code, out, _ = run_cli(capsys, "watch", "--all", "--count", "1", "--timeout", "1")
    assert json.loads(out.splitlines()[0])["type"] == "welcome"  # --all includes the initial events

    code, out, _ = run_cli(capsys, "watch", "--resume", "r1", "--timeout", "0.1")
    assert out == ""  # a new reader starts from now
    demo_server.STORE.alert("One")
    demo_server.STORE.alert("Two")
    events.poll_due(transport(account), force=True)
    code, out, _ = run_cli(capsys, "watch", "--resume", "r1", "--count", "1", "--timeout", "1")
    assert json.loads(out)["title"] == "One"
    code, out, _ = run_cli(capsys, "watch", "--resume", "r1", "--count", "1", "--timeout", "1")
    assert json.loads(out)["title"] == "Two"  # it went on where the last run stopped


def test_watch_refuses_an_unknown_source(account, capsys):
    code, _, err = run_cli(capsys, "watch", "--source", "nope")
    assert code == 1 and "No event source 'nope'" in err


def test_watch_in_session_mode_says_push_needs_the_daemon(account, capsys):
    _, _, err = run_cli(capsys, "watch", "--timeout", "0.1")
    assert "need daemon mode" in err


# -- MCP ---------------------------------------------------------------------------------
def test_the_event_tools_are_offered(home):
    import asyncio
    names = {t.name for t in asyncio.run(mcp_server.build().list_tools())}
    assert {"list_events", "wait_for_events"} <= names


def test_list_events_then_wait_for_events(account):
    listed = builtin.list_events()
    assert [e["type"] for e in listed["events"]] == ["welcome"]
    assert {s["name"] for s in listed["sources"]} == PUSH | {"notifications"}
    assert "need daemon mode" in listed["note"]
    timer = alert_later("Ticket assigned to you")
    try:
        got = builtin.wait_for_events(after=listed["next"], timeout=15)
    finally:
        timer.cancel()
    assert [e["title"] for e in got["events"]] == ["Ticket assigned to you"]
    assert got["next"] == got["events"][-1]["seq"]
    assert builtin.wait_for_events(after=got["next"], timeout=0) == {"events": [], "next": got["next"]}


def test_channel_messages_use_identifier_meta_keys():
    msg = mcp_server.channel_message({"id": "7", "seq": 3, "source": "notifications", "account": "default",
                                      "type": "alert", "title": "Hi", "text": "there"})
    assert msg["content"].startswith("Demo Notes event from notifications (account default): Hi\nthere")
    assert all(k.replace("_", "").isalnum() for k in msg["meta"]) and msg["meta"]["seq"] == "3"


def test_the_mcp_server_pushes_events_as_a_claude_channel(account):
    events.poll_due(transport(account))
    proc = subprocess.Popen([sys.executable, "-m", f"{PKG}.core.mcp_server", "--claude-channel"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    lines = []
    reader = threading.Thread(target=lambda: lines.extend(iter(proc.stdout.readline, "")), daemon=True)
    reader.start()

    def send(msg):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        proc.stdin.flush()

    def wait_for(test, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for line in list(lines):
                msg = json.loads(line)
                if test(msg):
                    return msg
            time.sleep(0.1)
        raise AssertionError(f"not seen; got {lines}")
    try:
        send({"id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})
        init = wait_for(lambda m: m.get("id") == 1)
        assert "claude/channel" in init["result"]["capabilities"]["experimental"]
        assert "<channel" in init["result"]["instructions"]
        send({"method": "notifications/initialized"})
        send({"id": 2, "method": "tools/list"})
        wait_for(lambda m: m.get("id") == 2)
        demo_server.STORE.alert("Pushed to Claude")
        note = wait_for(lambda m: m.get("method") == "notifications/claude/channel")
        assert "Pushed to Claude" in note["params"]["content"]
        assert note["params"]["meta"]["event_source"] == "notifications"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


# -- in a real browser -------------------------------------------------------------------
@pytest.mark.browser
def test_capture_records_websocket_sse_and_notifications(signed_in, demo):
    from myservice.core import capture

    def use_the_alerts_page(page):
        page.goto(f"{demo}/live")
        page.wait_for_timeout(1500)  # the page connects its channels
        demo_server.STORE.alert("Captured alert")
        page.wait_for_function("document.getElementById('unread').textContent === '1'")
        page.wait_for_timeout(500)

    path, summary = capture.run(signed_in, headless=True, on_page=use_the_alerts_page)
    endpoints = {s["endpoint"] for s in summary}
    assert {"WS /api/live", "SSE /api/stream", "SSE /api/feed", "NOTIFY /live", "GET /api/longpoll"} <= endpoints
    records = [json.loads(x) for x in path.read_text().splitlines()]
    ws = next(r for r in records if r["kind"] == "websocket" and r["direction"] == "received"
              and isinstance(r["frame"], dict))
    assert ws["frame"]["title"] == "Captured alert"
    note = next(r for r in records if r["kind"] == "notification")
    assert note["notification"]["title"] == "Captured alert"


@pytest.mark.browser
def test_the_daemon_hears_every_kind_of_push(signed_in, home):
    env = {**os.environ, "MYSERVICE_MODE": "daemon"}
    daemon = subprocess.Popen([sys.executable, "-m", f"{PKG}.core.daemon"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(100):
            if state.socket_path().exists():
                break
            time.sleep(0.1)
        watching = daemon_call("watch", account="default", seconds=120)
        assert set(watching["push"]) == PUSH and watching["page"].endswith("/live")
        time.sleep(1.5)  # the page connects its channels
        demo_server.STORE.alert("Pushed alert", "it works")

        deadline, heard = time.monotonic() + 30, set()
        while time.monotonic() < deadline and heard != PUSH:
            heard = {e["source"] for e in events.read("default") if e.get("title") == "Pushed alert"
                     or e["source"] == "unread"}
            time.sleep(0.2)
        assert heard == PUSH, f"heard only {heard}"
        unread = next(e for e in events.read("default") if e["source"] == "unread")
        assert unread["count"] == 1

        status = daemon_call("status")["accounts"]["default"]
        assert status["watching"] and status["watch_seconds_left"] > 0

        assert daemon_call("unwatch", account="default") == "unwatched"
        assert not daemon_call("status")["accounts"]["default"]["watching"]
    finally:
        daemon.terminate()
        out, _ = daemon.communicate(timeout=30)
    assert "listening on" in out
