"""The channel a bridge-started session runs: the relay's messages, carried in with no model between.

Claude Code starts this as an MCP server over stdio, from the plugin in ``plugin/``, and
it declares the ``claude/channel`` capability (Claude Code's channels, a research
preview). It connects to the bridge's hub on this computer, says which process it is so
the hub can tell which session it serves, and turns each message the hub hands it into a
``notifications/claude/channel`` event, which starts a turn in an idle session. It then
acknowledges the message, so the bridge knows it reached Claude Code.

Standard library only, and no imports from the rest of the package: it runs as a plain
script, with whatever Python the plugin's command finds.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

NAME = "claude-voice"
VERSION = "0.1.0"
LINK = Path("~/.local/state/claude-voice/channel.json")  # the hub's port and secret, written at each start
PAUSE = 2.0  # seconds between tries while the bridge is away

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


def event(item: Message) -> Message:
    """The channel event for one message the hub handed over, its text unchanged."""
    return {
        "jsonrpc": "2.0",
        "method": "notifications/claude/channel",
        "params": {"content": str(item.get("content", "")), "meta": {"via": "claude-voice bridge"}},
    }


def carry(lines: Iterable[bytes], write: Callable[[Message], None], ack: Callable[[Any], None]) -> None:
    """Pass on each message from the hub as an event, and acknowledge it once written."""
    for raw in lines:
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(item, dict) or "id" not in item:
            continue
        write(event(item))
        ack(item["id"])


def connect_once(link: Path, write: Callable[[Message], None], pid: int) -> None:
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

        send({"secret": info["secret"], "pid": pid})
        carry(stream, write, lambda i: send({"ack": i}))


def bridge_loop(
    write: Callable[[Message], None],
    ready: threading.Event,
    link: Path = LINK,
    pid: int | None = None,
    stop: threading.Event | None = None,
    pause: float = PAUSE,
) -> None:
    """Stay connected to the hub, through bridge restarts, once Claude Code is ready for events."""
    stop = stop or threading.Event()
    ready.wait()
    while not stop.is_set():
        try:
            connect_once(link, write, pid if pid is not None else os.getpid())
        except (OSError, ValueError, KeyError, TypeError):
            pass
        stop.wait(pause)


def main() -> None:
    """Serve Claude Code on stdin and stdout, and carry the hub's messages in."""
    out, lock, ready = sys.stdout.buffer, threading.Lock(), threading.Event()

    def write(msg: Message) -> None:
        with lock:
            out.write(json.dumps(msg).encode() + b"\n")
            out.flush()

    threading.Thread(target=bridge_loop, args=(write, ready), daemon=True).start()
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
