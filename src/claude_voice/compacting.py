"""A session the bridge has stopped to compact, until it runs again (fork feature, compact_after_turn).

While the bridge compacts a stopped session, Claude Code runs `claude -p /compact --resume <id>`,
and lists that short process under the session's own id: as a session in a terminal, with no
relay channel and no Remote Control. A message to it was refused as one the owner opened
themselves, which is theirs to type to, and the relay told the owner it couldn't be reached
(2026-12-05, ledger F340). Between the stop and that process, and between it and the wake, the
session isn't listed at all.

So the bridge keeps the sessions it stopped to compact, from the stop until it has woken them and
Claude Code lists them as background sessions again, and says so: a message to one is refused
with when to send it again, and the session list shows it as compacting. The rest follows from
the same mark (the two reviews of 2026-12-05): it isn't stopped, nor restarted for a channel a
message waited for, nor checked for missing connectors; a wait on it, even one begun before its
stop, waits until it runs again; the news line keeps following it; and any other call made while
Claude Code doesn't list it is told it is being compacted.

The bridge also keeps each compaction asked for in its database until it is over, so a restart of
the bridge takes it up again (`keep`, `kept`, `forget`), and counts the messages it sends into
each session (`Messages`), so a compaction doesn't stop a session a message has just reached
(ledger F343). Only the bridge's own messages are counted: one between Claude Code sessions, or
the owner typing in the app, shows nowhere the bridge can see until its turn starts (F361).

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import contextlib
import math
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .store import Store

# The store's setting for the compactions asked for and not over yet, by session id: name, cwd,
# instructions and remote from the ask; stopped_at (jobs.stamp), offset (the transcript's length
# then) and stop_asked from the stop; compact_pid and compact_at, the compaction's own process
# (ledger F361); left_stopped_at, a stop the bridge made outside the compaction, by a restart in place
# or before a take-up started over, which may leave the session stopped with nothing to wake it
# (ledger F367). A bridge restart takes each up again (ledger F343).
KEPT = "compactions"
# How long after a message the bridge sent into a session it counts the session as busy for its
# compaction: Claude Code may list it at rest until the message has started its turn. A guess, not
# measured: a turn starts within a second or two of its message, and the compaction can wait.
JUST_MESSAGED_SECONDS = 10.0

# Said to a message for a session being compacted: whether it is listed, as the compaction's own
# process, or not listed at all.
NOT_SENT = (
    "'{name}' is being compacted, which means the bridge stopped it to run /compact and starts it again"
    " itself, usually within two minutes. The message wasn't sent, so send it again then."
)
# Said to any other call for a session being compacted that Claude Code doesn't list, in place of
# "not running", which pointed to attach_conversation, a second wake.
AWAY = (
    "'{name}' is being compacted, which means the bridge stopped it to run /compact and starts it again"
    " itself, usually within two minutes, so try again then."
)
# A session list row's status while the bridge compacts the session, and stop_active_session's.
STATUS = "compacting"


@dataclass
class Compaction:
    """One session the bridge stopped to compact: its name and folder from before the stop, and
    whether the bridge has woken it yet."""

    name: str
    cwd: str
    woken: bool = False


class UnderWay:
    """The sessions the bridge has stopped to compact and not yet seen running again, by id."""

    def __init__(self) -> None:
        self.sessions: dict[str, Compaction] = {}

    def stopping(self, sid: str, name: str, cwd: str) -> None:
        """The bridge is about to stop `sid` to compact it."""
        self.sessions[sid] = Compaction(name, cwd)

    def woke(self, sid: str) -> None:
        """The bridge has woken `sid` again: it counts as back once listed as a background session."""
        if sid in self.sessions:
            self.sessions[sid].woken = True

    def done(self, sid: str) -> None:
        self.sessions.pop(sid, None)

    def now(self, sid: str, listed: dict[str, Any] | None) -> bool:
        """Whether session `sid`, as Claude Code lists it now (`listed`, None when it doesn't), is
        being compacted. Until the wake, whatever is listed under its id is the compaction's own
        process; after it, the session is back once listed as a background session again."""
        compaction = self.sessions.get(sid)
        if compaction is None:
            return False
        # RULE: a session stopped to be compacted counts as compacting until it is listed in the background again
        return not compaction.woken or listed is None or listed.get("kind") != "bg"

    def rows(self, listed: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        """The sessions being compacted now, given what Claude Code lists by id, as rows a session's
        name or id is looked up in: with the name each had before its stop, whatever is listed."""
        return [
            {"sessionId": sid, "name": c.name, "cwd": c.cwd}
            for sid, c in self.sessions.items()
            if self.now(sid, listed.get(sid))
        ]

    def running(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The listed sessions that aren't being compacted, for the checks that act on whatever
        runs: the compaction's own process, listed under the session's id, is left alone."""
        # RULE: the connectors check leaves a session being compacted alone
        return [d for d in rows if not self.now(str(d.get("sessionId")), d)]

    def unlisted(self, listed: set[str]) -> dict[str, Compaction]:
        """The sessions being compacted that Claude Code doesn't list at all, by id."""
        return {sid: c for sid, c in self.sessions.items() if sid not in listed}


def keep(store: Store, sid: str, **fields: Any) -> None:
    """Keep a compaction asked for, or what its stop adds, in the store, so a restart finds it."""
    marks = dict(store.get_setting(KEPT) or {})
    marks[sid] = {**marks.get(sid, {}), **fields}
    store.set_setting(KEPT, marks)


def kept(store: Store) -> dict[str, dict[str, Any]]:
    """The compactions asked for and not over, by session id, as `keep` wrote them."""
    return {sid: mark for sid, mark in (store.get_setting(KEPT) or {}).items() if mark.get("name")}


def forget(store: Store, sid: str) -> None:
    """Drop a compaction that is over from the store."""
    marks = dict(store.get_setting(KEPT) or {})
    if marks.pop(sid, None) is not None:
        store.set_setting(KEPT, marks)


class Messages:
    """The messages the bridge is sending into each session, and when it last sent one, so a
    compaction doesn't stop a session a message has just reached (ledger F343)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.sending: dict[str, int] = {}
        self.sent: dict[str, float] = {}

    @contextlib.contextmanager
    def to(self, sid: str) -> Iterator[None]:
        """Count a message as on its way into `sid` while the block runs."""
        self.sending[sid] = self.sending.get(sid, 0) + 1
        try:
            yield
        finally:
            self.sending[sid] -= 1
            if not self.sending[sid]:
                del self.sending[sid]
            self.sent[sid] = self.clock()

    def busy(self, sid: str) -> bool:
        """Whether a message is on its way into `sid`, or reached it a moment ago."""
        return sid in self.sending or self.clock() - self.sent.get(sid, -math.inf) < JUST_MESSAGED_SECONDS
