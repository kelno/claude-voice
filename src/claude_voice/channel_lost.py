"""A session the bridge started with the relay channel, whose channel is gone: restarted in place.

Seen 2026-11-29 (ledger F271): a parked session's channel stopped reaching the hub while the
bridge was away, and every message to it failed with the error for a session the owner opened
themselves, though the bridge had started it. A wake keeps the session's own flags, --channels
among them, so a restart in place brings a fresh channel, with the conversation, name and Remote
Control kept, as for a session that came back without its claude.ai connectors.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

# What the result's "resumed" says after a restart.
RESTARTED = "its relay channel was lost, so the bridge restarted it in place first and kept its conversation"
MID_TURN = (
    "'{name}' lost its relay channel, so the bridge can't write into it now. It is working, and the bridge"
    " doesn't restart a session mid-turn, so send again once it is idle, and the bridge then restarts it in"
    " place first and keeps its conversation."
)
IN_A_WINDOW = (
    "'{name}' lost its relay channel, so the bridge can't write into it. It runs in a window, which the"
    " bridge can't restart, so the owner types to it there, or closes it and attach_conversation brings it"
    " back with its conversation."
)
# A channel that doesn't come back even after the restart: told as the session the owner opened
# themselves, it read as theirs to type to, though the bridge had started it (ledger F271; the
# review of 2026-12-05).
STILL_LOST = (
    "'{name}' lost its relay channel, and the bridge restarted it in place, keeping its conversation, but"
    " the channel still hasn't connected, so the message wasn't sent. Send it again in a minute, and if it"
    " fails the same way, tell the owner the session's relay channel doesn't connect."
)
FAILED = (
    "'{name}' lost its relay channel, and restarting it in place failed: {why}. attach_conversation with"
    " claude_session_id {sid} brings it back with its conversation, but if list_active_sessions still shows"
    " it running, call stop_active_session with now=true first."
)


async def restart(
    target: dict[str, Any],
    at_rest: Callable[[dict[str, Any]], bool],
    restart_in_place: Callable[[dict[str, Any]], Awaitable[None]],
    find: Callable[[str], dict[str, Any]],
) -> tuple[dict[str, Any] | None, str]:
    """Restart `target` in place to get its channel back: the session as it runs again, or None
    with why not."""
    name = str(target.get("name"))
    # RULE: only a background session is restarted for its channel
    if target.get("kind") != "bg":
        return None, IN_A_WINDOW.format(name=name)
    # RULE: a working session whose channel was lost is not restarted mid turn
    if not at_rest(target):
        return None, MID_TURN.format(name=name)
    try:
        await restart_in_place(target)
        return find(str(target.get("sessionId"))), ""
    except Exception as exc:  # the relay hears why, whatever it was
        why = (str(exc) or type(exc).__name__).rstrip(".")
        return None, FAILED.format(name=name, why=why, sid=target.get("sessionId"))
