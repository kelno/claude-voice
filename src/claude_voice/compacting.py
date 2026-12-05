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

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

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
