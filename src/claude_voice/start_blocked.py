"""A session just started that the bridge doesn't see running yet (fork feature).

Claude Code asks some questions before a session starts, such as approving a new MCP server
from a folder's `.mcp.json`. A background session waiting there writes no live-session file,
so the bridge never sees it start; its job record says it is blocked and what it needs.

A session can also simply be slow to come up: one woken with a long conversation was listed
20 to 25 s after its wake, past the bridge's wait (2026-11-30, F285). Told it had failed, an
agent might wake it again and start a second copy, so it is told it is still starting."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

STARTING_NOTE = (
    "Claude Code is still bringing it up, which can take a minute for a long conversation. list_active_sessions"
    " shows it once it's up, so look there rather than attaching it again."
)

# For a message to a closed session the bridge resumes first: the sender was sending, not
# starting anything, so it hears that the message is lost and when to send it again.
NOT_SENT = (
    "'{name}' was {why}, so the bridge resumed it, but Claude Code hasn't listed it yet, so the message"
    " wasn't sent. Send it again once list_active_sessions shows the session, usually within a minute."
)


class StillStarting(ToolError):
    """Claude Code started the session but hasn't listed it within the bridge's wait.
    `session_id` is the id it will run under when that is certain, which only a former background
    session woken in place is: any other start may come up under a new id, or not at all."""

    def __init__(self, wanted: str, session_id: str | None, seconds: float | None) -> None:
        """`seconds` is how long the bridge waited for it, None when it didn't start it again
        because Claude Code was still bringing it up from an earlier start."""
        if seconds is None:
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
            " so look there in a minute rather than starting it again."
        )
        self.session_id = session_id


def starting(name: str, session_id: str, folder: str) -> dict[str, Any]:
    """The answer for a session Claude Code is still bringing up."""
    return {
        "name": name,
        "claude_session_id": session_id,
        "folder": folder,
        "status": "starting",
        "note": STARTING_NOTE,
    }


def waiting_at_start(
    jobs_dir: Path, cwd: str, match: Callable[[dict[str, Any]], bool], since: float
) -> dict[str, Any] | None:
    """The job record of a session in `cwd` matching `match`, changed at or after `since` (a
    time stamp in seconds), that Claude Code shows blocked with what it needs; or None."""
    for path in jobs_dir.glob("*/state.json"):
        try:
            if path.stat().st_mtime < since:
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("cwd") != cwd or not match(record):
            continue
        if record.get("state") == "blocked" and record.get("needs"):
            return record
    return None


def refusal(wanted: str, record: dict[str, Any]) -> str:
    """What the caller is told about a session waiting at a prompt before it starts."""
    short = str(record.get("daemonShort") or str(record.get("sessionId", ""))[:8])
    return (
        f"{wanted} was started but waits at a Claude Code prompt before it runs, which says: {record['needs']}."
        f" Nothing reaches it until the owner answers it in a terminal, with `claude attach {short}`."
    )
