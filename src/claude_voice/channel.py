"""The channel a bridge-started session runs: the relay's messages, carried in with no model between.

Claude Code starts this as an MCP server over stdio, from the plugin in ``plugin/``. It
connects to the bridge's hub on this computer, says which process it is so the hub can tell
which session it serves, and posts each message the hub hands it into its own session's
cross-session inbox, the one ``SendMessage`` uses. Claude Code takes such a message as
another session's request, whether the session is busy or idle, where a channel event sent
mid-turn was set aside as untrusted (ADR-CV-110). It then tells the hub the message went in,
or why it couldn't.

Standard library only, and no imports from the rest of the package: it runs as a plain
script, with whatever Python the plugin's command finds.
"""

from __future__ import annotations

import errno
import json
import os
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

NAME = "claude-voice"
VERSION = "0.1.0"
LINK = Path("~/.local/state/claude-voice/channel.json")  # the hub's port and secret, written at each start
PAUSE = 2.0  # seconds between tries while the bridge is away
# Where Claude Code gives its child processes the session's inbox and the token that admits them.
SOCKET_VAR = "CLAUDE_CODE_MESSAGING_SOCKET"
TOKEN_VAR = "CLAUDE_CODE_MESSAGING_TOKEN"
# Windows' error when every instance of a named pipe is taken; Claude Code's own clients wait and retry.
PIPE_BUSY = 231
BUSY_SECONDS = 2.0  # how long a busy inbox is tried again
# The reason the bridge puts in brackets in its own sentence to the sender (server.py, NOT_POSTED).
NO_INBOX = (
    f"{SOCKET_VAR} or {TOKEN_VAR} is missing from the channel's environment, so Claude Code may have changed "
    "how it runs channels"
)

Message = dict[str, Any]


def _reply(mid: Any, result: Message) -> Message:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def answer(msg: Message) -> Message | None:
    """The reply to one message from Claude Code; None for a notification, which gets none."""
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        params = msg.get("params") or {}
        return _reply(
            mid,
            {
                "protocolVersion": params.get("protocolVersion") or "2025-06-18",
                "capabilities": {"experimental": {"claude/channel": {}}},
                "serverInfo": {"name": NAME, "version": VERSION},
                # No instructions, on purpose. Who sent a message, how to answer it and what
                # authority it carries live in the note the bridge puts under every relayed message
                # (server.py, relayed_note), their one home: it reaches every session, channel or not,
                # while instructions here reach only sessions started with the channel. Said in both,
                # the rule drifted and a session read it twice; Claude Code already says where a
                # channel message comes from (owner, 2026-11-15). Don't add a rule here.
            },
        )
    if method == "ping":
        return _reply(mid, {})
    if method in ("tools/list", "resources/list", "prompts/list"):
        return _reply(mid, {str(method).split("/")[0]: []})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}


class NoInbox(OSError):
    """This process wasn't given its session's inbox, so it can post nothing."""


def inbox_lines(token: str, text: str) -> list[bytes]:
    """The two lines that put `text` in a session's inbox: the token that admits this process,
    then the message. Claude Code documents the first; the second is from its debug log's recipe,
    and a line it doesn't know is dropped without a word, which the bridge's check in the
    session's transcript catches (ADR-CV-110)."""
    auth = {"type": "auth", "token": token}
    message = {"type": "user", "message": {"role": "user", "content": text}}
    return [json.dumps(auth).encode() + b"\n", json.dumps(message).encode() + b"\n"]


def write_all(write: Callable[[memoryview], int], data: bytes) -> None:
    """Write all of `data` with `write`, which may write less than it was given."""
    view = memoryview(data)
    while view:
        view = view[write(view) :]


def _open_pipe(where: str) -> int:
    """Open the named pipe at `where` for writing, waiting a moment while all its instances are busy.

    Opened without O_CREAT, so a path that isn't the pipe gets no file made there. os.open reports a
    busy pipe as an invalid argument, with no Windows error code, so Windows' own wait for a free
    instance, WaitNamedPipe, says which it is: it fails at once for a pipe that isn't there."""
    import _winapi  # Windows' own module, standard library there

    deadline = time.monotonic() + BUSY_SECONDS
    while True:
        try:
            return os.open(where, os.O_WRONLY | getattr(os, "O_BINARY", 0))
        except OSError as exc:
            left = deadline - time.monotonic()
            # RULE: a busy inbox is tried again for a moment
            if not (exc.errno == errno.EINVAL or getattr(exc, "winerror", None) == PIPE_BUSY) or left <= 0:
                raise
            try:
                # Typeshed gives _winapi this function only when checking for Windows.
                _winapi.WaitNamedPipe(where, max(1, int(left * 1000)))  # type: ignore[attr-defined,unused-ignore]
            except OSError:
                raise exc from None  # still busy when the time ran out, or not a pipe at all


def _send(where: str, lines: list[bytes]) -> None:
    """Write `lines` to the inbox at `where`, one write each, as tested against Claude Code."""
    if sys.platform == "win32":
        # A named pipe, written and never read: a read left waiting on it blocks its close.
        pipe = _open_pipe(where)
        try:
            for line in lines:
                write_all(lambda chunk: os.write(pipe, chunk), line)
        finally:
            os.close(pipe)
    else:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect(where)
            for line in lines:
                sock.sendall(line)


def post(
    text: str,
    environ: Mapping[str, str] | None = None,
    send: Callable[[str, list[bytes]], None] = _send,
) -> None:
    """Post `text`, unchanged, into the inbox of the session that started this process.

    Args:
        text: The message, the bridge's note under it included.
        environ: Where to find the inbox and its token; this process's environment by default.
        send: What writes the lines to the inbox.

    Raises:
        NoInbox: This process wasn't given its session's inbox or token.
        OSError: Writing to the inbox failed.
    """
    environ = os.environ if environ is None else environ
    where, token = environ.get(SOCKET_VAR), environ.get(TOKEN_VAR)
    # No other path is tried: a channel without its inbox is the bridge broken, said on every send.
    # RULE: a channel without its session's inbox refuses every message
    if not where or not token:
        raise NoInbox(NO_INBOX)
    send(where, inbox_lines(token, text))


def carry(
    lines: Iterable[bytes],
    post: Callable[[str], None],
    ack: Callable[[Any], None],
    fail: Callable[[Any, str], None],
) -> None:
    """Post each message from the hub into the session's inbox, and tell the hub it went in, or why not."""
    for raw in lines:
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(item, dict) or "id" not in item:
            continue
        try:
            post(str(item.get("content", "")))
        except OSError as exc:
            fail(item["id"], str(exc) or type(exc).__name__)
            continue
        ack(item["id"])


def connect_once(link: Path, post: Callable[[str], None], pid: int) -> None:
    """One connection to the hub: say who this is, then carry messages until it ends."""
    info = json.loads(link.expanduser().read_text(encoding="utf-8"))
    with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=5) as sock:
        # Dialling a port nothing listens on, again and again while the bridge is away, ends when
        # the PC hands that same port to the channel's own end: TCP then connects the socket to
        # itself, and the channel would read its own hello forever (seen 2026-11-29, ledger F271).
        # RULE: a channel that reaches itself drops the connection and tries again
        if sock.getsockname() == sock.getpeername():
            raise ConnectionRefusedError("connected to itself: no hub on that port")
        sock.settimeout(None)
        stream = sock.makefile("rwb")

        def send(msg: Message) -> None:
            stream.write(json.dumps(msg).encode() + b"\n")
            stream.flush()

        # "posts" tells the bridge this channel posts into the inbox, unlike one started before it.
        send({"secret": info["secret"], "pid": pid, "posts": "inbox"})
        carry(stream, post, lambda i: send({"ack": i}), lambda i, why: send({"fail": i, "why": why}))


def bridge_loop(
    post: Callable[[str], None],
    ready: threading.Event,
    link: Path = LINK,
    pid: int | None = None,
    stop: threading.Event | None = None,
    pause: float = PAUSE,
) -> None:
    """Stay connected to the hub, through bridge restarts, once Claude Code has started the session."""
    stop = stop or threading.Event()
    ready.wait()
    while not stop.is_set():
        try:
            connect_once(link, post, pid if pid is not None else os.getpid())
        except (OSError, ValueError, KeyError, TypeError):
            pass
        stop.wait(pause)


def main() -> None:
    """Serve Claude Code on stdin and stdout, and post the hub's messages into the session's inbox."""
    out, ready = sys.stdout.buffer, threading.Event()

    def write(msg: Message) -> None:
        out.write(json.dumps(msg).encode() + b"\n")
        out.flush()

    threading.Thread(target=bridge_loop, args=(post, ready), daemon=True).start()
    for raw in sys.stdin.buffer:
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get("method") == "notifications/initialized":
            ready.set()
        reply = answer(msg)
        if reply is not None:
            write(reply)
    # stdin closed: Claude Code has gone, and the daemon thread goes with this process.


if __name__ == "__main__":
    main()
