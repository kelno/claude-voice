"""The side session: a read-only fork of a running session's conversation, asked one question.

The Agent SDK can resume a conversation as a fork: a copy holding the whole conversation up to
that moment, which then goes its own way while the original carries on untouched. A new fork
per question answers from the freshest state, and can read the project's files as the session
itself would. Nothing it does may change anything: a hook refuses every tool that could,
whatever the owner's own permission rules allow. Nor does it open a file that holds secrets
(side_reading.py). See decisions/ADR-CV-103.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections import Counter
from collections.abc import Callable
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    TextBlock,
    ToolPermissionContext,
    ToolUseBlock,
)

from . import procs

# Tools that only read. Everything else is refused, including commands, which could read
# as well as write and can't be told apart.
READ_TOOLS = frozenset({"Read", "Grep", "Glob", "LS", "NotebookRead", "ToolSearch"})
# Empty turns a resumed session may close before reaching the question (see ask).
LEFTOVER_TURNS = 3
# The longest line the SDK takes from the side session, which ends on a longer one. A file it reads
# comes back whole in one line, a picture too, and the SDK's own limit is 1 MiB.
LINE_BYTES = 32 * 1024 * 1024

# The words a side session's own transcript is told apart by (history.is_side_session).
SIDE_SESSION_MARK = "you are the side session, a fork of this conversation made"
SIDE_SESSION_NOTE = (
    f"[From the claude-voice bridge: {SIDE_SESSION_MARK} "
    "just now to answer one question from the relay (the agent working with it through the bridge "
    "for the owner, either a voice assistant or another session), "
    "while the original session (the desk session) keeps working. You are read-only, so read files "
    "and look back through this conversation as you need, but change nothing, and any tool that could "
    "change something is refused, and so is reading a file that holds secrets. You know this conversation "
    "up to the fork, plus what you read now. The owner sees neither the question nor your answer "
    "unless the relay passes them on, so "
    "answer the relay in your reply text, self-contained, naming things rather than pointing "
    "back to earlier text.]"
)


async def refuse_changes(hook_input: Any, tool_use_id: str | None, context: Any) -> Any:
    """Before every tool the fork would run: let a reading tool through, except to a secret, refuse the rest."""
    from . import side_reading  # a part built on others, imported where it hooks in

    call = hook_input or {}
    tool = str(call.get("tool_name", ""))
    why: str | None = f"The side session is read-only, so {tool} is not run."
    # RULE: the side session never runs a tool that can change anything
    if tool in READ_TOOLS:
        given = call.get("tool_input") or {}
        # Off the loop: a hard link is looked up among the secret files on the disk.
        why = await asyncio.to_thread(side_reading.refusal, given, str(call.get("cwd") or "/"))
    if why is None:
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": why,
        }
    }


async def _only_reading(
    tool: str, tool_input: dict[str, Any], context: ToolPermissionContext
) -> PermissionResultAllow | PermissionResultDeny:
    """Anything that would otherwise ask for permission: reading yes, the rest no, nobody asked."""
    if tool in READ_TOOLS:
        return PermissionResultAllow()
    return PermissionResultDeny(message="The side session is read-only.")


def fork_options(session_id: str, cwd: str) -> ClaudeAgentOptions:
    """Options for a fork: the owner's own settings, as the session itself has them, and the secret
    files closed to it, which only this copy is told."""
    from . import side_reading  # a part built on others, imported where it hooks in

    settings = {"disableClaudeAiConnectors": True, "permissions": {"deny": side_reading.deny_rules()}}
    return ClaudeAgentOptions(
        cwd=cwd,
        resume=session_id,
        fork_session=True,
        setting_sources=["user", "project", "local"],
        permission_mode="default",
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[refuse_changes])]},
        can_use_tool=_only_reading,
        settings=json.dumps(settings),
        cli_path=procs.claude_or_fail(),
        # RULE: a side session can read a picture over one megabyte
        max_buffer_size=LINE_BYTES,
    )


async def ask(
    client_factory: Callable[[ClaudeAgentOptions], Any], session_id: str, cwd: str, question: str, wait_seconds: float
) -> dict[str, Any]:
    """Fork the session, ask it `question`, and return its answer and the tools it used.

    status is "answered", "timed_out", or "error" with a `detail`; an empty answer is an
    error, never an answer.
    """
    texts: list[str] = []
    tools: Counter[str] = Counter()
    final: str | None = None
    failure: str | None = None

    async def read_turn(client: Any) -> ResultMessage | None:
        nonlocal final
        last: ResultMessage | None = None
        async for msg in client.receive_response():
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock) and block.text.strip():
                        texts.append(block.text.strip())
                    elif isinstance(block, ToolUseBlock):
                        tools[block.name] += 1
            elif isinstance(msg, ResultMessage):
                last = msg
                if msg.result and not msg.is_error:
                    final = msg.result.strip()
        return last

    async def read(client: Any) -> None:
        nonlocal failure
        for _ in range(LEFTOVER_TURNS + 1):
            done = await read_turn(client)
            if done is None:
                return
            if done.is_error:
                failure = done.result or done.subtype or "the fork failed"
                return
            # Resuming a session can first close a turn left pending in its own history, such
            # as background-task notifications: no model call, no words. The answer follows it.
            if done.num_turns == 0 and not done.result and not texts:
                continue
            return

    status = "answered"
    async with client_factory(fork_options(session_id, cwd)) as client:
        await client.query(f"{SIDE_SESSION_NOTE}\n\nThe relay asks: {question}")
        try:
            async with asyncio.timeout(wait_seconds):
                await read(client)
        except TimeoutError:
            status = "timed_out"
            with contextlib.suppress(Exception):
                await client.interrupt()
    answer = final or (texts[-1] if texts else "")
    out: dict[str, Any] = {"status": status, "answer": answer, "tools_used": dict(tools)}
    if failure is not None:
        # Its last words are the error's, which would read as the answer.
        # RULE: a failed side session gives no answer
        out.update(status="error", answer="", detail=f"Claude Code reported an error: {failure}")
    elif status == "answered" and not answer:
        out.update(status="error", detail="the fork finished with no answer")
    return out
