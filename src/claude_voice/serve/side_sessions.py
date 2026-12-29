"""The side session's tools: a question to a read-only fork of a running session (ADR-CV-103).

build_server calls `register` where the tools belong in its list. What a fork may do, and how it is
asked, is in fork.py.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
Its annotations are read as the tools are defined, not later as text, since the type of a wait is
handed in: that is why it has no `from __future__ import annotations`.
"""

import asyncio
import secrets
import time
from collections.abc import Callable
from typing import Annotated, Any

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .. import fork
from ..sessions import SessionManager
from ..tool_texts import SESSION_PARAM

READ_ONLY = ToolAnnotations(read_only_hint=True)
# How long a side session may work in the background, and how long its answer is kept.
FORK_LIFETIME_SECONDS = 300.0
FORK_KEPT_SECONDS = 3600.0


def register(
    *,
    tool: Callable[..., Any],
    manager: SessionManager,
    find_live: Callable[[str], dict[str, Any]],
    within_budget: Callable[[float | None], float],
    optional_wait: Any,
) -> None:
    """The three tools of the side session. `optional_wait` is the type of a wait that may be left out."""
    # Side sessions at work or done, by fork id; kept in memory only, so a restart forgets them.
    forks: dict[str, dict[str, Any]] = {}

    def start_fork(session: str, question: str) -> str:
        target = find_live(session)
        now = time.monotonic()
        for old in [k for k, f in forks.items() if f["task"].done() and now - f["started"] > FORK_KEPT_SECONDS]:
            del forks[old]

        async def run() -> dict[str, Any]:
            try:
                return await fork.ask(
                    manager.client_factory,
                    str(target["sessionId"]),
                    str(target["cwd"]),
                    question,
                    FORK_LIFETIME_SECONDS,
                )
            except Exception as exc:
                return {"status": "error", "answer": "", "tools_used": {}, "detail": f"{type(exc).__name__}: {exc}"}

        fork_id = secrets.token_hex(4)
        forks[fork_id] = {"task": asyncio.create_task(run()), "session": target.get("name"), "started": now}
        return fork_id

    async def collect_fork(fork_id: str, wait_seconds: float | None) -> dict[str, Any]:
        entry = forks.get(fork_id)
        if entry is None:
            raise ToolError(
                f"There is no side session {fork_id!r}, since answers are kept for an hour, and forgotten when the"
                " bridge restarts"
            )
        task = entry["task"]
        await asyncio.wait({task}, timeout=within_budget(wait_seconds))
        head = {"fork_id": fork_id, "session": entry["session"]}
        if not task.done():
            return {**head, "status": "still_working", "answer": ""}
        return {**head, **task.result()}

    @tool(annotations=READ_ONLY)
    async def ask_forked_session(
        session: Annotated[str, Field(description=SESSION_PARAM)],
        question: Annotated[
            str, Field(description="What to ask, and each question forks the session anew, from its latest state.")
        ],
        wait_seconds: optional_wait = None,  # type: ignore[valid-type]
    ) -> dict[str, Any]:
        """Ask the side session, a read-only fork that reads code, and wait for it.
        The fork can read any file on the PC but those that hold secrets, while the session works on, untouched.
        status is "answered", "still_working" (wait on with read_forked_session(fork_id)), "timed_out", or
        "error" with `detail`."""
        return await collect_fork(start_fork(session, question), wait_seconds)

    @tool(annotations=READ_ONLY)
    async def message_forked_session(
        session: Annotated[str, Field(description=SESSION_PARAM)],
        question: Annotated[
            str, Field(description="What to ask, and each question forks the session anew, from its latest state.")
        ],
    ) -> dict[str, Any]:
        """Send the side session a question and return, to read with read_forked_session.
        Like ask_forked_session, but returns at once, and read_forked_session(fork_id) gets the
        answer."""
        fork_id = start_fork(session, question)
        return {"fork_id": fork_id, "session": forks[fork_id]["session"], "status": "started"}

    @tool(annotations=READ_ONLY)
    async def read_forked_session(
        fork_id: Annotated[
            str, Field(description="The fork_id ask_forked_session or message_forked_session returned.")
        ],
        wait_seconds: optional_wait = None,  # type: ignore[valid-type]
    ) -> dict[str, Any]:
        """Wait for the side session's answer, calling again on still_working.
        status is "answered", "still_working" (call again), "timed_out" (it worked five minutes and was stopped)
        or "error" with `detail`.
        Answers are kept for an hour, and forgotten when the bridge restarts."""
        return await collect_fork(fork_id, wait_seconds)
