"""The channel: a small MCP server each bridge-started session runs, carrying the relay's messages in.

Claude Code starts it as a subprocess and talks MCP over its stdin and stdout. It posts each
message the bridge hands it into its own session's cross-session inbox, where Claude Code
takes it as another session's request, busy or idle (ADR-CV-110). No model sits in between,
unlike the courier.
"""

import asyncio
import contextlib
import json
import os
import socket
import sys
import threading
import time
from multiprocessing import connection

import pytest

from claude_voice import channel
from claude_voice.channel_hub import ChannelHub


def request(method, mid=1, **params):
    return {"jsonrpc": "2.0", "id": mid, "method": method, "params": params}


def test_the_channel_declares_itself_a_channel_and_speaks_the_clients_protocol():
    out = channel.answer(request("initialize", protocolVersion="2025-11-25"))
    result = out["result"]
    assert out["id"] == 1
    assert result["protocolVersion"] == "2025-11-25"
    assert result["capabilities"]["experimental"]["claude/channel"] == {}
    assert result["serverInfo"]["name"] == "claude-voice"


def test_the_channel_gives_no_instructions_of_its_own():
    # What a session needs about a relayed message is in the note the bridge puts under each one,
    # which reaches every session, channel or not; said here too, it drifted (owner, 2026-11-15).
    result = channel.answer(request("initialize", protocolVersion="2025-11-25"))["result"]
    assert "instructions" not in result


def test_the_channel_refuses_the_newer_protocols_discovery_so_the_client_falls_back():
    # Claude Code registers no channel that negotiates MCP's 2026-07-28 revision, so its
    # discovery probe gets "no such method" and the client falls back to initialize.
    out = channel.answer(request("server/discover", mid="probe"))
    assert out["id"] == "probe" and out["error"]["code"] == -32601


def test_the_channel_answers_pings_and_offers_no_tools():
    assert channel.answer(request("ping"))["result"] == {}
    assert channel.answer(request("tools/list"))["result"] == {"tools": []}
    assert channel.answer({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


INBOX = {"CLAUDE_CODE_MESSAGING_SOCKET": "the-inbox", "CLAUDE_CODE_MESSAGING_TOKEN": "tok"}


def test_a_relayed_message_is_posted_into_the_sessions_inbox_with_its_text_unchanged():
    sent = []
    channel.post("Hello\n\nsecond line", INBOX, send=lambda where, lines: sent.append((where, lines)))
    [(where, lines)] = sent
    assert where == "the-inbox"
    assert [json.loads(line) for line in lines] == [
        {"type": "auth", "token": "tok"},
        {"type": "user", "message": {"role": "user", "content": "Hello\n\nsecond line"}},
    ]
    assert all(line.endswith(b"\n") and line.count(b"\n") == 1 for line in lines)


def test_a_channel_without_its_session_s_inbox_refuses_every_message():
    # Claude Code gives a channel its session's inbox without promising to; without it, every
    # message fails at once and says why, with no other path (ADR-CV-110).
    sent = []
    for environ in ({}, {"CLAUDE_CODE_MESSAGING_SOCKET": "the-inbox"}, {"CLAUDE_CODE_MESSAGING_TOKEN": "tok"}):
        with pytest.raises(channel.NoInbox, match="CLAUDE_CODE_MESSAGING_SOCKET"):
            channel.post("hello", environ, send=lambda where, lines: sent.append(lines))
    assert sent == []


def test_a_post_reaches_the_inbox_over_the_platforms_own_transport(tmp_path):
    # A named pipe on Windows, a Unix socket elsewhere, as Claude Code's inbox is.
    got: list[bytes] = []
    if sys.platform == "win32":
        where = rf"\\.\pipe\claude-voice-test-{tmp_path.name}"
        listener = connection.Listener(where, family="AF_PIPE")

        def serve():
            with listener.accept() as conn:
                got.extend([conn.recv_bytes(), conn.recv_bytes()])

        close = listener.close
    else:
        where = str(tmp_path / "inbox.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(where)
        server.listen(1)

        def serve():
            conn, _ = server.accept()
            with conn, conn.makefile("rb") as stream:
                got.extend(stream)

        close = server.close

    worker = threading.Thread(target=serve, daemon=True)  # a failed post leaves it waiting
    worker.start()
    try:
        channel.post("hi", {"CLAUDE_CODE_MESSAGING_SOCKET": where, "CLAUDE_CODE_MESSAGING_TOKEN": "tok"})
        worker.join(5)
    finally:
        close()
    assert [json.loads(line)["type"] for line in got] == ["auth", "user"]


def test_each_message_is_acknowledged_only_after_it_is_posted():
    order = []
    lines = [json.dumps({"id": 1, "content": "one"}).encode() + b"\n", b"\n", b"not json\n"]
    channel.carry(
        lines,
        post=lambda text: order.append(("posted", text)),
        ack=lambda i: order.append(("ack", i)),
        fail=lambda i, why: order.append(("fail", i)),
    )
    assert order == [("posted", "one"), ("ack", 1)]


def test_a_message_that_cannot_be_posted_is_reported_with_why_and_the_next_still_goes():
    out = []

    def post(text):
        if text == "one":
            raise OSError("the pipe is gone")
        out.append(("posted", text))

    lines = [json.dumps({"id": i, "content": c}).encode() + b"\n" for i, c in ((1, "one"), (2, "two"))]
    channel.carry(lines, post=post, ack=lambda i: out.append(("ack", i)), fail=lambda i, why: out.append((i, why)))
    assert out == [(1, "the pipe is gone"), ("posted", "two"), ("ack", 2)]


async def test_a_message_reaches_the_session_through_the_bridges_hub(tmp_path):
    link = tmp_path / "channel.json"
    hub = ChannelHub(link, session_of=lambda pid: "sess-1" if pid == 4242 else None)
    await hub.start()
    posted, stop = [], threading.Event()
    ready = threading.Event()
    ready.set()
    worker = threading.Thread(
        target=channel.bridge_loop, args=(posted.append, ready, link, 4242), kwargs={"stop": stop, "pause": 0.05}
    )
    worker.start()
    try:
        for _ in range(100):
            if hub.connected("sess-1"):
                break
            await asyncio.sleep(0.02)
        out = await hub.deliver("sess-1", "Hi from the relay")
    finally:
        stop.set()
        await hub.stop()
        await asyncio.to_thread(worker.join, 5)
    assert out["delivered"] is True and out["path"] == "channel"
    assert posted == ["Hi from the relay"]


def test_a_channel_that_reaches_itself_drops_the_connection_and_tries_again(monkeypatch, tmp_path):
    # Seen 2026-11-29 (ledger F271): while the bridge was away, a channel dialled the hub's old
    # port every two seconds until the PC gave it that same port as its own, and TCP connected
    # the socket to itself. It then read its own hello forever and never reached the new hub.
    link = tmp_path / "channel.json"
    link.write_text(json.dumps({"port": 56192, "secret": "s"}))

    class Itself:
        sent = b""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def getsockname(self):
            return ("127.0.0.1", 56192)

        def getpeername(self):
            return ("127.0.0.1", 56192)

        def settimeout(self, value):
            pass

        def makefile(self, mode):
            raise AssertionError("a connection to itself is not used")

    monkeypatch.setattr(channel.socket, "create_connection", lambda address, timeout: Itself())
    with pytest.raises(OSError):
        channel.connect_once(link, post=lambda text: None, pid=1)


def test_a_post_to_a_missing_inbox_fails_and_makes_no_file(tmp_path):
    # Opened for writing only, never created: a path that isn't the inbox gets nothing written to it.
    where = tmp_path / "no-inbox"
    with pytest.raises(OSError):
        channel.post("hi", {"CLAUDE_CODE_MESSAGING_SOCKET": str(where), "CLAUDE_CODE_MESSAGING_TOKEN": "tok"})
    assert not where.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="a named pipe's instances are a Windows matter")
def test_a_busy_inbox_is_tried_again_for_a_moment(tmp_path):
    # Every instance of a named pipe can be taken at once, when several processes write to one
    # session's inbox; Claude Code's own clients wait and try again, and so does the channel. A real
    # pipe with one instance, since Windows reports a busy pipe to os.open as an invalid argument,
    # not as the busy error a hand-made one would carry (the review of 2026-12-11).
    import _winapi

    where = rf"\\.\pipe\claude-voice-busy-{tmp_path.name}"
    mode = _winapi.PIPE_WAIT  # in bytes, as Windows makes it by default

    def instance():
        return _winapi.CreateNamedPipe(where, _winapi.PIPE_ACCESS_INBOUND, mode, 2, 65536, 65536, 0, _winapi.NULL)

    pipes = [instance()]
    first = os.open(where, os.O_WRONLY)  # takes the one instance there is, so the pipe is busy
    got = []

    def free_it_later():
        time.sleep(0.3)
        pipes.append(instance())  # a second one, free
        with contextlib.suppress(OSError):  # the post may have connected already
            _winapi.ConnectNamedPipe(pipes[-1], False)
        data = b""
        while data.count(b"\n") < 2:
            chunk, _ = _winapi.ReadFile(pipes[-1], 65536)
            data += chunk
        got.append(data)

    worker = threading.Thread(target=free_it_later, daemon=True)
    worker.start()
    try:
        began = time.monotonic()
        channel.post("hi", {"CLAUDE_CODE_MESSAGING_SOCKET": where, "CLAUDE_CODE_MESSAGING_TOKEN": "tok"})
        waited = time.monotonic() - began
        worker.join(5)
    finally:
        os.close(first)
        for handle in pipes:
            _winapi.CloseHandle(handle)
    assert 0.2 < waited < channel.BUSY_SECONDS
    assert [json.loads(line)["type"] for line in got[0].splitlines()] == ["auth", "user"]


def test_every_byte_of_a_line_is_written_even_when_a_write_falls_short():
    out, sizes = bytearray(), []

    def write(data):
        n = min(len(data), 7)
        sizes.append(n)
        out.extend(bytes(data[:n]))
        return n

    channel.write_all(write, b"0123456789abcdefghij")
    assert bytes(out) == b"0123456789abcdefghij" and sizes == [7, 7, 6]
