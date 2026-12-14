"""The bridge's side of the channels: who is connected, and handing each one its session's messages.

Each session the bridge starts runs a channel (``channel.py``), which connects here. The
hub listens on this computer only, on a port it picks, and writes the port and a secret
made at each start to a file in the bridge's state folder; a channel proves it was
started for this bridge by sending that secret first. Which session a channel serves is
found when a message is sent, from the channel's process: the Claude Code session that
started it is one of its parents, and has a record in Claude Code's session registry.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psutil

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
# The relay channel's plugin, as Claude Code names it in --channels and enabledPlugins.
CHANNEL_PLUGIN = "relay-channel@claude-voice"
ACK_SECONDS = 5.0  # how long a channel has to confirm it passed a message on
# What a channel says in its hello when it posts messages into its session's inbox. A session keeps
# the channel process it started with, so one started before the inbox (ADR-CV-110) still sends
# channel events, which a busy session sets aside and the bridge can't confirm in the transcript.
POSTS = "inbox"
OUTDATED = "the session's relay channel is from before the bridge posted into the inbox"


def _parents(pid: int) -> list[int] | None:
    try:
        return [p.pid for p in psutil.Process(pid).parents()]
    except psutil.Error:
        return None


def _cmdline(pid: int) -> list[str] | None:
    try:
        return psutil.Process(pid).cmdline()
    except psutil.Error:
        return None


def started_with_channel(pid: int, cmdline: Callable[[int], list[str] | None] = _cmdline) -> bool:
    """Whether Claude Code process `pid` was started with the relay channel in --channels.

    Without it, Claude Code still runs an enabled plugin's channel, which connects here, but
    drops its events: a message handed to it would be lost without a word."""
    return any(arg == f"plugin:{CHANNEL_PLUGIN}" for arg in cmdline(pid) or [])


def channel_expected(pid: int, session: str, saved_flags: Callable[[str], list[str] | None]) -> bool:
    """Whether session `session`, in Claude Code process `pid`, runs the relay channel: started with
    it on its command line, or with it in the flags its job record saved (`saved_flags`).

    Claude Code's daemon wakes a background session in a process it started ahead of time
    ("claude bg-spare"), whose command line holds none of the session's own flags: they reach it
    later, from the job record. Judged by its command line alone, every session woken that way
    was refused its channel (seen 2026-12-14)."""
    # RULE: a session woken in a spare process is judged by its saved flags
    return started_with_channel(pid) or f"plugin:{CHANNEL_PLUGIN}" in (saved_flags(session) or [])


def ancestor_session(
    pid: int,
    live: Callable[[], list[dict[str, Any]]],
    parents: Callable[[int], list[int] | None] = _parents,
    accepts: Callable[[int, str], bool] = lambda pid, session: True,
) -> str | None:
    """The session whose Claude Code process is the nearest parent of process `pid`, if any,
    and if `accepts` takes that process and its session."""
    chain = parents(pid)
    if not chain:
        return None
    by_pid = {int(d["pid"]): str(d["sessionId"]) for d in live() if "pid" in d and "sessionId" in d}
    found = next((p for p in chain if p in by_pid), None)
    # RULE: a channel whose session was started without channels is passed over
    return by_pid[found] if found is not None and accepts(found, by_pid[found]) else None


class _Link:
    """One connected channel: its process, how to write to it, and the messages awaiting its word."""

    def __init__(self, pid: int, writer: asyncio.StreamWriter, posts: bool = True) -> None:
        self.pid = pid
        self.writer = writer
        self.posts = posts  # into its session's inbox, rather than as channel events (POSTS)
        # Each message's outcome: None once posted, or why the channel couldn't post it.
        self.waiting: dict[int, asyncio.Future[str | None]] = {}


def _settle(link: _Link, line: bytes) -> None:
    """Settle the message a channel's line answers for: `{"ack": id}` once posted, or
    `{"fail": id, "why": ...}` when the channel couldn't post it. A line that isn't one of
    those, or answers for no message still waiting, settles nothing; the message it may
    concern then times out as unconfirmed."""
    with contextlib.suppress(ValueError, TypeError, AttributeError, KeyError):
        word = json.loads(line)
        failed = "fail" in word
        done = link.waiting.get(int(word["fail" if failed else "ack"]))
        if done is not None and not done.done():
            done.set_result(str(word.get("why") or "no reason given") if failed else None)


class ChannelHub:
    def __init__(
        self,
        link: Path,
        session_of: Callable[[int], str | None],
        ack_seconds: float = ACK_SECONDS,
    ) -> None:
        self.link = link.expanduser()
        self.session_of = session_of
        self.ack_seconds = ack_seconds
        self.host = HOST
        self.port = 0
        self._secret = ""
        self._server: asyncio.Server | None = None
        self._links: list[_Link] = []
        self._next = 0

    async def start(self) -> None:
        self._secret = secrets.token_urlsafe(32)
        self._server = await asyncio.start_server(self._serve, self.host, 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        self.link.parent.mkdir(parents=True, exist_ok=True)
        self.link.write_text(json.dumps({"port": self.port, "secret": self._secret}), encoding="utf-8")

    async def stop(self) -> None:
        for link in list(self._links):
            link.writer.close()
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            hello = json.loads(await asyncio.wait_for(reader.readline(), 10))
            given = str(hello.get("secret", ""))
            # RULE: a channel connection without the bridge's secret is refused
            if not secrets.compare_digest(given.encode(), self._secret.encode()):
                writer.close()
                return
            link = _Link(int(hello["pid"]), writer, posts=hello.get("posts") == POSTS)
        except (TimeoutError, ValueError, KeyError, TypeError, AttributeError, OSError):
            writer.close()
            return
        self._links.append(link)
        try:
            while line := await reader.readline():
                _settle(link, line)
        except OSError:
            pass
        finally:
            self._links.remove(link)
            writer.close()

    def _link_of(self, session: str) -> _Link | None:
        """The session's newest channel, preferring one that posts into the inbox."""
        mine = [link for link in reversed(self._links) if self.session_of(link.pid) == session]
        return next((link for link in mine if link.posts), mine[0] if mine else None)

    def connected(self, session: str) -> bool:
        return self._link_of(session) is not None

    def status(self) -> dict[str, Any]:
        """Whether the hub listens, how many channels are connected, and how many of them are from
        before the inbox, whose sessions are restarted at their next message (OUTDATED)."""
        outdated = sum(1 for link in self._links if not link.posts)
        return {"listening": self._server is not None, "connected": len(self._links), "outdated": outdated}

    async def deliver(self, session: str, text: str) -> dict[str, Any] | None:
        """Hand `text` to the channel of `session`, to post into the session's inbox; None when
        that session has no channel.

        A message written to a channel that then never confirms it is reported as not
        delivered, and not sent again any other way: it may already be in the session. One the
        channel couldn't post is reported with the channel's reason, and not sent any other way
        either (ADR-CV-110).
        """
        link = self._link_of(session)
        if link is None:
            return None
        # Not handed over: the bridge restarts its session in place for a new channel, as for a lost one.
        # RULE: a channel from before the inbox is reported outdated
        if not link.posts:
            return {"delivered": False, "detail": OUTDATED, "path": "channel", "outdated": True}
        self._next += 1
        mid = self._next
        done: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        link.waiting[mid] = done
        try:
            link.writer.write(json.dumps({"id": mid, "content": text}).encode() + b"\n")
            await link.writer.drain()
            why = await asyncio.wait_for(done, self.ack_seconds)
        except (TimeoutError, OSError):
            return {
                "delivered": False,
                "detail": "the session's channel did not confirm the message",
                "path": "channel",
            }
        finally:
            link.waiting.pop(mid, None)
        # RULE: a message the channel could not post is reported not delivered with its reason
        if why is not None:
            log.error("channel of %s could not post a message: %s", session, why)
            return {"delivered": False, "detail": why, "path": "channel", "not_posted": why}
        return {"delivered": True, "detail": "", "path": "channel"}
