"""The launcher: where the bridge's sessions run, and the one way it starts, resumes, stops, renames
and lists them (ADR-CV-116).

`Launcher` is the interface. `BackgroundLauncher` fills it with Claude Code's background sessions,
which run with no terminal and outlive the bridge. Upstream plans the same seam with tmux behind it
(its ADR-CV-029), so what a session runs in stays on this side of the interface, and what the tools
check, answer and wait for stays in server.py.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import builtins
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from . import jobs, start_blocked

#: What Claude Code keeps about a session: a row of its listing, or a session's job record.
Record = dict[str, Any]


@dataclass(frozen=True)
class Resumed:
    """What came of a resume: what Claude Code printed, and the short id of the new session it
    started instead of continuing the one asked for, None when it continued it."""

    said: str
    copy: str | None = None


@runtime_checkable
class StartWatch(Protocol):
    """One start or resume, watched for a question Claude Code asks before the session runs, such
    as approving a folder's new MCP server. Nobody sees it with no terminal to show it."""

    def stuck(self) -> Record | None:
        """The record of the session when it waits at a question the start brought up."""
        ...

    def still_waiting(self) -> Record | None:
        """The record of the session when it still shows the need it had before the start."""
        ...


@runtime_checkable
class Launcher(Protocol):
    """What the bridge asks of the place its sessions run in. A method that can't do its work raises,
    with a reason fit to be told to the caller."""

    async def start(self, folder: str, name: str, **how: Any) -> str:
        """Start a new session named `name` in `folder`, as `how` asks (its model, permission mode,
        Remote Control and the rest); what Claude Code printed. It returns once the start is asked
        for, so the session may not be listed yet."""
        ...

    async def resume(self, folder: str, session_id: str, prompt: str | None = None) -> Resumed:
        """Continue a session that isn't running in place: the same conversation and id, with the
        name, model and settings it had. It takes a turn on `prompt` when given one. The session may
        not be listed yet when this returns. After a stop, resume only once Claude Code has settled
        it, or it may start a copy instead (ledger F271)."""
        ...

    async def stop(self, session_id: str) -> None:
        """Stop a running session, by its id or the short one a `Resumed.copy` gives. It returns once
        the stop is asked for, so a caller that needs the session gone waits for that itself."""
        ...

    def rename(self, session_id: str, name: str) -> None:
        """Give a session at rest a new name, which it keeps through a resume. Raises OSError, and no
        other error, when the name can't be written: the caller then keeps the name in the bridge."""
        ...

    async def list(self) -> builtins.list[Record]:
        """Every session this launcher has run and can still resume, running or not."""
        ...

    def watch(self, folder: str, match: Callable[[Record], bool]) -> StartWatch:
        """Watch the start about to be made in `folder` for a question that holds it up; `match`
        tells the session's record."""
        ...

    def waits_on(self, session_id: str) -> Record | None:
        """The record of a session started earlier when it waits on someone's answer."""
        ...


@dataclass(frozen=True)
class JobWatch:
    """A start watched through Claude Code's job records. It is made just before the start: a session's
    own last question looks the same in its record, and is told from a new one only by having been
    there before."""

    jobs_dir: Path
    folder: str
    match: Callable[[Record], bool]
    before: Mapping[str, str | None]

    def stuck(self) -> Record | None:
        return start_blocked.waiting_at_start(self.jobs_dir, self.folder, self.match, self.before)

    def still_waiting(self) -> Record | None:
        return start_blocked.still_waiting(self.jobs_dir, self.folder, self.match, self.before)


@dataclass(frozen=True)
class BackgroundLauncher:
    """Claude Code's own background sessions, started with `claude --bg`. The parts that run Claude
    Code are handed in, as build_server is handed them, so a test's stand-ins reach here."""

    begin: Callable[..., Awaitable[str | None]]
    wake: Callable[..., Awaitable[str | None]]
    end: Callable[[str], Awaitable[None]]
    listing: Callable[[], Awaitable[builtins.list[Record]]]
    jobs_dir: Path

    async def start(self, folder: str, name: str, **how: Any) -> str:
        # `terminal`, upstream's window, goes through as given: its code opens one from the same call.
        return await self.begin(folder, name, **how) or ""

    async def resume(self, folder: str, session_id: str, prompt: str | None = None) -> Resumed:
        said = await self.wake(folder, session_id, **({"prompt": prompt} if prompt else {})) or ""
        woken_as = jobs.woken_as(said)
        # RULE: a resume that started a new session instead says which
        return Resumed(said, woken_as if woken_as and woken_as != session_id[:8] else None)

    async def stop(self, session_id: str) -> None:
        await self.end(session_id)

    def rename(self, session_id: str, name: str) -> None:
        jobs.rename_job(session_id, name, self.jobs_dir)

    async def list(self) -> builtins.list[Record]:
        return await self.listing()

    def watch(self, folder: str, match: Callable[[Record], bool]) -> StartWatch:
        return JobWatch(self.jobs_dir, folder, match, start_blocked.needs_before(self.jobs_dir, folder, match))

    def waits_on(self, session_id: str) -> Record | None:
        return start_blocked.blocked(self.jobs_dir, session_id[:8])
