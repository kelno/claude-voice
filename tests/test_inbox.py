"""The bridge posts each message straight into the session's cross-session inbox, whoever started it.

Every running session names its inbox in Claude Code's record of it (`~/.claude/sessions/<pid>.json`,
`messagingSocketPath`). On Linux and macOS it is a Unix socket only the owner's user can open, and a
post needs no token (seen 2026-12-14, ledger Q215): the bridge writes the one line that carries the
message, and Claude Code takes it as another session's request (ADR-CV-111).
"""

import asyncio
import json
import socket
import sys
import threading

import pytest

from claude_voice import inbox

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets")


class Listener:
    """A session's inbox: a Unix socket that keeps every line written to it."""

    def __init__(self, path):
        self.path = str(path)
        self.lines = []
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn, conn.makefile("rb") as f:
                self.lines.extend(json.loads(line) for line in f)

    def close(self):
        self.sock.close()


@pytest.fixture
def short_dir():
    # A Unix socket's path is capped near 100 bytes, which pytest's tmp_path can pass.
    import tempfile

    with tempfile.TemporaryDirectory(prefix="cv-") as d:
        yield d


def session(where, **more):
    return {"sessionId": "sid-1", "name": "billing", "pid": 1, inbox.SOCKET_FIELD: where, **more}


async def wait_for(cond, seconds=2.0):
    for _ in range(int(seconds / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)


async def test_a_message_is_posted_into_the_session_s_inbox_as_one_user_line_with_no_token(short_dir):
    listener = Listener(f"{short_dir}/1.sock")
    try:
        out = await inbox.Inbox(lambda: []).deliver(session(listener.path), "hello")
        await wait_for(lambda: listener.lines)
    finally:
        listener.close()
    assert out == {"delivered": True, "detail": "", "path": "inbox"}
    assert listener.lines == [{"type": "user", "message": {"role": "user", "content": "hello"}}]


async def test_a_session_whose_inbox_is_not_up_yet_is_waited_for(short_dir):
    # Right after a start or a resume, Claude Code lists the session a moment before its inbox listens.
    where = f"{short_dir}/1.sock"
    box = inbox.Inbox(lambda: [], wait_seconds=2.0, poll_seconds=0.01)
    later = asyncio.get_running_loop().call_later(0.2, lambda: setattr(box, "_late", Listener(where)))
    try:
        out = await box.deliver(session(where), "hello")
    finally:
        later.cancel()
        if hasattr(box, "_late"):
            box._late.close()
    assert out["delivered"] is True


async def test_a_session_whose_record_names_no_inbox_yet_is_read_again(short_dir):
    listener = Listener(f"{short_dir}/1.sock")
    reads = []

    def live():
        reads.append(1)
        return [session(listener.path)] if len(reads) > 2 else [session(None)]

    try:
        out = await inbox.Inbox(live, wait_seconds=2.0, poll_seconds=0.01).deliver(session(None), "hello")
        await wait_for(lambda: listener.lines)
    finally:
        listener.close()
    assert out["delivered"] is True and len(listener.lines) == 1


async def test_a_session_with_no_inbox_is_reported_not_posted_with_why(short_dir):
    box = inbox.Inbox(lambda: [session(None)], wait_seconds=0.05, poll_seconds=0.01)
    out = await box.deliver(session(None), "hello")
    assert out["delivered"] is False and out["path"] == "inbox"
    assert out["not_posted"] == inbox.NO_INBOX
    assert box.status() == {"posted": 0, "not_posted": 1}


async def test_an_inbox_that_never_comes_up_is_reported_not_posted_with_why(short_dir):
    box = inbox.Inbox(lambda: [], wait_seconds=0.05, poll_seconds=0.01)
    out = await box.deliver(session(f"{short_dir}/gone.sock"), "hello")
    assert out["delivered"] is False and "gone.sock" not in out["not_posted"]
    assert "No such file" in out["not_posted"] or "refused" in out["not_posted"].lower()


async def test_health_counts_the_messages_posted_and_not(short_dir):
    listener = Listener(f"{short_dir}/1.sock")
    box = inbox.Inbox(lambda: [], wait_seconds=0.05, poll_seconds=0.01)
    try:
        await box.deliver(session(listener.path), "one")
        await box.deliver(session(None), "two")
    finally:
        listener.close()
    assert box.status() == {"posted": 1, "not_posted": 1}


def test_the_line_is_the_one_claude_code_takes_from_another_session():
    line = inbox.message_line("hi\nthere")
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert json.loads(line) == {"type": "user", "message": {"role": "user", "content": "hi\nthere"}}


async def test_a_session_on_windows_is_not_posted_to_without_its_key():
    # On Windows the inbox is a named pipe that wants the session's key first, which the bridge
    # doesn't read (ledger Q215): said on every send rather than tried.
    box = inbox.Inbox(lambda: [], platform="win32")
    out = await box.deliver(session(r"\\.\pipe\claude-1"), "hello")
    assert out["delivered"] is False and out["not_posted"] == inbox.ON_WINDOWS
