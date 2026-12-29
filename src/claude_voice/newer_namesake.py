"""A call that gives a session's id still goes to that session, but its result says so when a session
last active after it carries the same name, with that one's id, so the caller can tell whether it
meant the newer one (owner, 2026-12-19, ledger F447, F491). An id kept from earlier (a note, a
keep-file, Claude's memory) goes stale once a newer session takes the name: on 2026-12-16 a message by
id resumed an old shaman beside the running one, and nothing told the caller. It warns and never
redirects: an id names one conversation, and the caller may mean exactly that one.

"Last active" and which session a name reaches are most_recent.py's and renames.find's, so a name and
this warning always point at the same session.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from . import renames, session_names

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

# The calls that go to a session, with the argument that names it: those that deliver to it or
# resume it, where reaching the wrong conversation does something.
TOOLS = {
    "message_active_session": "session",
    "ask_active_session": "session",
    "attach_conversation": "claude_session_id",
}

FIELD = "newer_namesake"

NOTE = (
    "You gave this session's id, and the call went to it, but {name!r} also names a session last active"
    " after it: claude_session_id {newer}. That name reaches the newer one; if you meant it, call it by"
    " that id or by the name."
)


def newer(
    rows: list[dict[str, Any]], said: str, last_active: Callable[[dict[str, Any]], float]
) -> dict[str, Any] | None:
    """The session last active among those answering to the name of the session whose id is `said`,
    when it isn't that one, by `last_active` (most_recent.last_active); None when `said` is no
    session's id among `rows`."""
    given = next((d for d in rows if str(d.get("sessionId")) == said), None)
    if given is None or not given.get("name"):
        return None
    # RULE: a session given by id answers to its name without its status
    name = session_names.STATUS.sub("", str(given["name"]))
    reached = renames.find(rows, name, last_active)
    # RULE: a call by id names a newer session that shares its name
    if reached is None or reached is given:
        return None
    return reached


def middleware(
    rows: Callable[[], list[dict[str, Any]]], last_active: Callable[[dict[str, Any]], float]
) -> Callable[[Any, Callable[[Any], Awaitable[Any]]], Awaitable[Any]]:
    """Adds NOTE to a call in TOOLS that gave a session's id while a newer one shares its name. Looked up
    before the call, since resuming or messaging the old session makes it the last active."""

    async def warn(ctx: Any, call_next: Callable[[Any], Awaitable[Any]]) -> Any:
        params = ctx.params if isinstance(ctx.params, dict) else {}
        key = TOOLS.get(str(params.get("name", ""))) if ctx.method == "tools/call" else None
        said = (params.get("arguments") or {}).get(key) if key else None
        found = newer(rows(), str(said), last_active) if said else None
        result = await call_next(ctx)
        structured = result.get("structuredContent") if isinstance(result, dict) else None
        if found is None or result.get("isError") or not isinstance(structured, dict):
            return result
        body = {**structured, FIELD: NOTE.format(name=found.get("name"), newer=found.get("sessionId"))}
        text = json.dumps(body, indent=2, ensure_ascii=False, default=str)
        return {**result, "structuredContent": body, "content": [{"type": "text", "text": text}]}

    return warn
