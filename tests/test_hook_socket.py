"""The permission hook reaches the bridge over a Unix socket only the owner can open (ADR-CV-113).

The hook sends the bridge's token with each prompt and takes the answer it gets back, an allow
included. Over 127.0.0.1, whoever held the bridge's port while the bridge wasn't on it, in a
restart or after a crash, would have read the token and could allow every prompt (the review
of 2026-12-18). A socket in a folder only the owner can open leaves no one else that chance.
"""

import contextlib
import http.client
import json
import os
import socket
import stat
import sys
import threading
import time

import pytest

from claude_voice import api, phone_hook, server

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")


async def hello(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            kind = (await receive())["type"]
            await send({"type": f"{kind}.complete"})
            if kind == "lifespan.shutdown":
                return
    body = json.dumps({"client": scope.get("client"), "caller": api.caller_address(scope)}).encode()
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(path, url):
    class Over(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.connect(str(path))

    conn = Over("localhost", timeout=5)
    try:
        conn.request("GET", url)
        return json.loads(conn.getresponse().read())
    finally:
        conn.close()


@contextlib.contextmanager
def serving(hook, app=hello):
    """A bridge serving `app`, with the hook's socket at `hook`, once it has started."""
    web = server.web_server(app, "127.0.0.1", free_port(), None, hook_socket=hook)  # as served: no local port
    worker = threading.Thread(target=web.run, daemon=True)
    worker.start()
    try:
        for _ in range(100):
            if web.started:
                break
            time.sleep(0.05)
        yield web
    finally:
        web.should_exit = True
        worker.join(10)


def left_by_a_stopped_bridge(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as gone:
        gone.bind(str(path))


def test_the_bridge_serves_the_hook_on_a_socket_only_the_owner_can_open(tmp_path):
    hook = tmp_path / "state" / "hook" / "bridge.sock"
    hook.parent.mkdir(parents=True)
    os.chmod(hook.parent, 0o755)  # a folder left open to others is narrowed
    left_by_a_stopped_bridge(hook)
    with serving(hook):
        assert stat.S_IMODE(hook.parent.stat().st_mode) == 0o700
        assert stat.S_ISSOCK(hook.stat().st_mode) and stat.S_IMODE(hook.stat().st_mode) == 0o600
        assert get(hook, "/")["caller"] == "127.0.0.1"


def test_a_bridge_leaves_a_hook_socket_another_bridge_serves_alone(tmp_path):
    # A second bridge, a test run or a dev one, would take every hook from the live bridge, and
    # leave them a dead socket once stopped (the review of 2026-12-18).
    hook = tmp_path / "hook" / "bridge.sock"
    with serving(hook) as live:
        first = hook.stat().st_ino
        with serving(hook) as second:
            assert live.started and second.started
            assert hook.stat().st_ino == first


def test_the_bridge_starts_even_when_the_hook_s_socket_can_t_be_set_up(tmp_path):
    # Without the socket the hook can't reach the bridge, and Claude Code shows its own box.
    hook = tmp_path / "hook" / "bridge.sock"
    hook.parent.mkdir()
    hook.write_text("not a socket", encoding="utf-8", newline="")
    with serving(hook) as web:
        assert web.started
    assert hook.read_text(encoding="utf-8") == "not a socket"


def test_a_request_over_a_unix_socket_comes_from_this_computer():
    over_socket = {"type": "http", "client": None, "server": ("/run/bridge.sock", None), "headers": []}
    assert api.caller_address(over_socket) == "127.0.0.1"
    assert api.caller_address({**over_socket, "client": None, "server": ("10.0.0.5", 8811)}) == ""


def test_the_hook_reaches_the_bridge_only_over_its_owner_only_socket(monkeypatch, capsys):
    # The fork's stand-in for upstream's test of the hook on its port: the bridge's answer, such
    # as a background session's refusal (ADR-CV-115), reaches Claude Code only as the hook's output.
    made = []
    answer = {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "deny"}}}

    class Recorder:
        def __init__(self, base, token, socket_path=None):
            made.append(socket_path)

    monkeypatch.setattr(phone_hook, "HttpBridge", Recorder)
    monkeypatch.setattr(phone_hook, "handle", lambda hook_input, bridge, spoken_to="", missed=None: answer)
    monkeypatch.setenv("CLAUDE_VOICE_TOKEN", "t" * 40)
    monkeypatch.setattr(sys, "argv", ["phone_hook.py"])
    monkeypatch.setattr(sys, "stdin", type("In", (), {"read": lambda self: "{}"})())
    assert phone_hook.main() == 0
    assert made == [phone_hook.PROMPTS_SOCKET.expanduser()]
    assert json.loads(capsys.readouterr().out) == answer


def test_the_hook_talks_to_the_bridge_over_its_socket(tmp_path):
    hook = tmp_path / "hook" / "bridge.sock"
    with serving(hook):
        bridge = phone_hook.HttpBridge("http://localhost", "t" * 40, socket_path=hook)
        status, body = bridge._call("GET", "/", None, 5)
    assert status == 200 and body["caller"] == "127.0.0.1"


async def test_the_hook_s_socket_reaches_only_the_hook_s_routes():
    # A request over it counts as this computer's, so it opens no more than the hook needs (the
    # review of 2026-12-18).
    reached = []

    async def bridge(scope, receive, send):
        reached.append((scope["method"], scope["path"]))
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def ask(method, path, over_socket=True):
        where = (
            {"client": None, "server": ("/run/bridge.sock", None)}
            if over_socket
            else {"client": ("100.64.0.9", 5), "server": ("10.0.0.5", 8811)}
        )
        scope = {"type": "http", "method": method, "path": path, "headers": [], **where}
        sent = []

        async def send(message):
            sent.append(message)

        async def receive():
            return {"type": "http.request", "body": b""}

        await api.TailnetOnly(bridge)(scope, receive, send)
        return sent[0]["status"]

    hook = [("POST", "/api/v1/prompts"), ("GET", "/api/v1/prompts/ab12/wait"), ("POST", "/api/v1/prompts/ab12/close")]
    assert [await ask(m, p) for m, p in hook] == [204, 204, 204]
    others = [
        ("GET", "/api/v1/prompts"),
        ("POST", "/api/v1/prompts/ab12"),
        ("POST", "/mcp"),
        ("GET", "/ui"),
        ("GET", "/confirm/x"),
    ]
    assert [await ask(m, p) for m, p in others] == [404] * len(others)
    assert await ask("POST", "/mcp", over_socket=False) == 204
    assert reached == [*hook, ("POST", "/mcp")]
