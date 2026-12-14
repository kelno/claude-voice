"""The bridge posts each message straight into a running session's cross-session inbox.

Every running Claude Code session has an inbox, the one ``SendMessage`` uses, and names it in its
record in Claude Code's session registry (``~/.claude/sessions/<pid>.json``, ``messagingSocketPath``),
whoever started the session: the bridge, a terminal, ``/bg`` or agent view. On Linux and macOS it is
a Unix socket in a folder only the owner's user can open, and a post needs no token: the bridge
writes one line carrying the message, and Claude Code takes it as another session's request, busy or
idle (seen 2026-12-14 on Claude Code 2.1.337, ledger Q215; ADR-CV-111). Neither the record's field
nor the line is a documented interface, so nothing falls back to another path when they change:
every message is then reported not delivered, with why (ADR-CV-110).

On Windows the inbox is a named pipe that wants the session's key first, which the bridge doesn't
read, so a message there is refused with the reason.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from collections.abc import Callable
from typing import Any

# Where Claude Code's record of a running session names its inbox.
SOCKET_FIELD = "messagingSocketPath"
# How long a session listed without a working inbox is waited for: right after a start or a resume,
# Claude Code lists it a moment before its inbox listens.
WAIT_SECONDS = 15.0
POLL_SECONDS = 0.25
CONNECT_SECONDS = 5.0
# The reasons the bridge puts in brackets in its own sentence to the sender (server.py, NOT_POSTED).
NO_INBOX = "Claude Code's record of the session names no inbox, so Claude Code may have changed where it keeps it"
ON_WINDOWS = "on Windows a session's inbox wants a key the bridge doesn't read"


def message_line(text: str) -> bytes:
    """The line that puts `text` in a session's inbox, from Claude Code's debug log's recipe. A line
    it doesn't know is dropped without a word, which the bridge's check in the session's transcript
    catches (ADR-CV-110)."""
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}}).encode() + b"\n"


def post(where: str, text: str) -> None:
    """Write `text` into the inbox at `where`, a Unix socket.

    Raises:
        OSError: The inbox isn't there, refused the connection, or the write failed.
    """
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(CONNECT_SECONDS)
        sock.connect(where)
        # RULE: a message is posted into the session's inbox as one user line with no token
        sock.sendall(message_line(text))


class Inbox:
    """Posts messages into running sessions' inboxes, and counts them for `health`."""

    def __init__(
        self,
        live: Callable[[], list[dict[str, Any]]],
        platform: str = sys.platform,
        send: Callable[[str, str], None] = post,
        wait_seconds: float = WAIT_SECONDS,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self.live = live  # Claude Code's registry of running sessions, read again while waiting
        self.platform = platform
        self.send = send
        self.wait_seconds = wait_seconds
        self.poll_seconds = poll_seconds
        self.posted = 0
        self.not_posted = 0

    def status(self) -> dict[str, int]:
        return {"posted": self.posted, "not_posted": self.not_posted}

    def _where(self, sid: str) -> str | None:
        found = next((d for d in self.live() if str(d.get("sessionId")) == sid), None)
        return str(found.get(SOCKET_FIELD) or "") or None if found else None

    async def deliver(self, target: dict[str, Any], text: str) -> dict[str, Any]:
        """Post `text` into the inbox of the running session `target`, as Claude Code lists it.

        The result says whether it went in; one that didn't carries why in `not_posted`. Posted only
        says the line was written: the bridge then looks for it in the session's transcript."""
        # RULE: a session on windows is not posted to without its key
        if self.platform == "win32":
            return self._failed(ON_WINDOWS)
        sid = str(target.get("sessionId"))
        where = str(target.get(SOCKET_FIELD) or "") or None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.wait_seconds
        why = NO_INBOX
        while True:
            if where:
                try:
                    await asyncio.to_thread(self.send, where, text)
                except (FileNotFoundError, ConnectionRefusedError) as exc:
                    # RULE: a session whose inbox is not up yet is waited for
                    why = str(exc) or type(exc).__name__
                except OSError as exc:
                    return self._failed(str(exc) or type(exc).__name__)
                else:
                    self.posted += 1
                    return {"delivered": True, "detail": "", "path": "inbox"}
            # RULE: a session with no inbox is reported not posted with why
            if loop.time() >= deadline:
                return self._failed(why)
            await asyncio.sleep(self.poll_seconds)
            # RULE: a session whose record names no inbox yet is read again
            where = await asyncio.to_thread(self._where, sid) or where

    def _failed(self, why: str) -> dict[str, Any]:
        self.not_posted += 1
        return {"delivered": False, "detail": why, "path": "inbox", "not_posted": why}
