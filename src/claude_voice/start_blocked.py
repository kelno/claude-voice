"""A session just started that the bridge doesn't see running yet (fork feature).

Claude Code asks some questions before a session starts, such as approving a new MCP server
from a folder's `.mcp.json`. A background session waiting there writes no live-session file,
so the bridge never sees it start; its job record says it is blocked and what it needs.

A session can also simply be slow to come up: one woken with a long conversation was listed
20 to 25 s after its wake, past the bridge's wait (2026-11-30, F285). Told it had failed, an
agent might wake it again and start a second copy, so it is told it is still starting."""

import json
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

STARTING_NOTE = (
    "Claude Code is still bringing it up, which can take a minute for a long conversation. list_active_sessions"
    " shows it once it's up, so look there rather than attaching it again."
)

# For an attach while the bridge restarts the session in place: the bridge, not an earlier start,
# is bringing it back, as a message in the same moment is told (the third review of 2026-12-05).
RESTARTING_NOTE = (
    "The bridge is restarting it in place, which means it stopped it and starts it again itself, keeping its"
    " conversation, usually in under a minute. list_active_sessions shows it once it's up, so look there rather"
    " than attaching it again."
)

# For a message to a closed session the bridge resumes first: the sender was sending, not
# starting anything, so it hears that the message is lost and when to send it again. It doesn't say
# the bridge resumed it: Claude Code may be bringing it up from an earlier start, not woken again.
NOT_SENT = (
    "'{name}' was {why}, and Claude Code is bringing it back but hasn't listed it yet, so the message"
    " wasn't sent. Send it again once list_active_sessions shows the session, usually within a minute."
)

# For a session whose process has run past a start's time while Claude Code doesn't list it and
# its job record shows it waiting on nothing, hung most likely: "still bringing it up" would be said
# for good, and a wake would start a second copy beside it (the second review of 2026-12-05).
STUCK = (
    "Claude Code's process for session {sid} (process {pid}) has run for over two minutes, but Claude Code"
    " doesn't list the session, and its job record shows it waiting on nothing, so the bridge doesn't start a"
    " second copy. Tell the owner: once they end that process, attach_conversation brings the session back"
    " with its conversation."
)


def still_waiting_note(record: dict[str, Any] | None) -> str:
    """For a start whose wait ran out while the session's job record still shows the need it had
    before the start, or one not made again because Claude Code is still bringing the session up
    from an earlier start: that need may be the session's own last question, or a Claude Code
    prompt it stopped at (a second wake in a folder with an unapproved server, say). Unnamed, the
    caller would retry for ever, each try leaving one more process waiting (2026-11-29)."""
    if not record:
        return ""
    return (
        f" Its job record still shows it waiting on: {record.get('needs')}. That may be its"
        " own last question to its owner, or a Claude Code prompt it stopped at again, which the owner answers in a"
        f" terminal with `claude attach {_short(record)}`, so if it isn't listed within a minute, tell the owner that."
    )


class StillStarting(ToolError):
    """Claude Code started the session but hasn't listed it within the bridge's wait.
    `session_id` is the id it will run under when that is certain, which only a former background
    session woken in place is: any other start may come up under a new id, or not at all.
    `waiting_on` is its job record when that still shows the need it had before the start."""

    def __init__(
        self,
        wanted: str,
        session_id: str | None,
        seconds: float | None,
        waiting_on: dict[str, Any] | None = None,
        restarting: bool = False,
    ) -> None:
        """`seconds` is how long the bridge waited for it, None when it didn't start it again
        because Claude Code was still bringing it up from an earlier start, or, with `restarting`,
        because the bridge is restarting it in place."""
        if restarting:
            said = f"The bridge is restarting {wanted} in place, keeping its conversation, so it isn't started again."
        elif seconds is None:
            said = f"Claude Code is still bringing {wanted} up from an earlier start, so it isn't started again."
        else:
            likely = (
                "so it is probably still starting"
                if session_id
                else "so it may still be starting, or it may have failed to start"
            )
            said = f"Claude Code started {wanted} but hasn't listed it after {seconds:g} s, {likely}."
        super().__init__(
            f"{said} list_active_sessions shows it once it's up,"
            f" so look there in a minute rather than starting it again.{still_waiting_note(waiting_on)}"
        )
        self.session_id = session_id
        self.waiting_on = waiting_on
        self.restarting = restarting


def coming_up(exc: Exception) -> bool:
    """Whether a start's failure means the session is on its way up: Claude Code started it and
    hasn't listed it yet, and its job record shows it waiting on nothing. One whose record still
    shows a need may sit at a prompt until the owner answers, so it isn't: its failure names the
    need and the `claude attach` that answers it, which the caller must not lose."""
    return isinstance(exc, StillStarting) and exc.waiting_on is None


def starting(
    name: str,
    session_id: str,
    folder: str | None,
    waiting_on: dict[str, Any] | None = None,
    restarting: bool = False,
) -> dict[str, Any]:
    """The answer for a session Claude Code is still bringing up, or the bridge is restarting in place."""
    # RULE: an attach during a restart in place says the bridge is restarting it
    note = RESTARTING_NOTE if restarting else STARTING_NOTE + still_waiting_note(waiting_on)
    return {"name": name, "claude_session_id": session_id, "folder": folder, "status": "starting", "note": note}


# What Claude Code writes as the need of a session it woke that waits for its next message, when
# the record still said "blocked" from before (a shutdown leaves it so): its words for idle, written
# 60 ms after the wake, well before the session is listed. It is no question to anyone: taken for a
# prompt before the start, a session that was up was reported stuck, and never told to run its
# start-up steps (2026-12-23, Claude Code 2.1.347).
AWAITS_MESSAGE = "send a prompt to start"


def _waits_on(record: dict[str, Any] | None) -> bool:
    """Whether a job record shows its session blocked on a need someone must answer."""
    if not (isinstance(record, dict) and record.get("state") == "blocked" and record.get("needs")):
        return False
    # RULE: a woken session waiting for its next message is not blocked on a need
    return record["needs"] != AWAITS_MESSAGE


def blocked(jobs_dir: Path, short: str) -> dict[str, Any] | None:
    """The job record of background session `short` (a session id's first 8 characters) when it
    shows the session blocked on a need; None otherwise, or when it can't be read."""
    try:
        record = json.loads((jobs_dir / short / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if _waits_on(record) else None


def _short(record: dict[str, Any]) -> str:
    return str(record.get("daemonShort") or str(record.get("sessionId", ""))[:8])


def _records(
    jobs_dir: Path, cwd: str, match: Callable[[dict[str, Any]], bool]
) -> Iterator[tuple[str, dict[str, Any] | None]]:
    """The job records of sessions in `cwd` matching `match`, by their path, and every record that
    couldn't be read (being written, or held by another process) as None, since it may be one."""
    for path in jobs_dir.glob("*/state.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            yield str(path), None
            continue
        if isinstance(record, dict) and record.get("cwd") == cwd and match(record):
            yield str(path), record


def needs_before(jobs_dir: Path, cwd: str, match: Callable[[dict[str, Any]], bool]) -> dict[str, str | None]:
    """What each matching job record says its session needs, read just before a start, and None
    for a record that couldn't be read then.

    Claude Code also shows a session blocked when its own last turn asked its owner something,
    with that question as what it needs, and keeps it there across a retire and a wake. Read
    after a resume, it looked like a prompt the start had stopped at (2026-12-01, F289), so only
    a need that wasn't there before the start counts as one. The file's time can't tell: on
    Windows it can lag the clock read just before the start."""
    return {
        path: (str(record.get("needs") or "") if record else None) for path, record in _records(jobs_dir, cwd, match)
    }


def waiting_at_start(
    jobs_dir: Path, cwd: str, match: Callable[[dict[str, Any]], bool], before: Mapping[str, str | None]
) -> dict[str, Any] | None:
    """The job record of a session in `cwd` matching `match` that Claude Code shows blocked with
    a need it didn't have before the start (`before`, from needs_before); or None. A prompt that
    repeats the need the session had before isn't seen here, and the start's wait runs out
    instead, with still_waiting naming it."""
    for path, record in _records(jobs_dir, cwd, match):
        needs = record.get("needs") if record else None
        # RULE: a job record unreadable before the start is not taken for a start prompt
        if path in before and before[path] is None:
            continue  # what it needed then is unknown, so a need now may be the session's own question
        # RULE: a question the session asked before its start is not taken for a start prompt
        if record and _waits_on(record) and before.get(path) != needs:
            return record
    return None


def still_waiting(
    jobs_dir: Path, cwd: str, match: Callable[[dict[str, Any]], bool], before: Mapping[str, str | None]
) -> dict[str, Any] | None:
    """The job record of a session in `cwd` matching `match` that still shows it blocked on the
    very need it had before the start; or None."""
    for path, record in _records(jobs_dir, cwd, match):
        if record and _waits_on(record) and before.get(path) == record["needs"]:
            return record
    return None


def refusal(wanted: str, record: dict[str, Any]) -> str:
    """What the caller is told about a session waiting at a prompt before it starts."""
    return (
        f"{wanted} was started but waits at a Claude Code prompt before it runs, which says: {record['needs']}."
        f" Nothing reaches it until the owner answers it in a terminal, with `claude attach {_short(record)}`."
    )
