"""A refusal from Claude Code's auto mode that the owner's passkey didn't clear (a fork feature).

Auto mode's classifier weighs what the user types in a session (Claude Code's docs, "auto mode"). A
passkey confirmation reaches the session as the bridge's message and `confirm_check`'s result, which
cleared 9 of the 11 refusals on record up to 2026-12-25 and not the two others, where the owner's OK
typed in the session did (ledger F56, F615). No hook can add a word to such a refusal, but Claude Code
marks it in the transcript, so the bridge sees there that its confirmation wasn't enough.

It only reads: nothing here lets a call through.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

BLOCKED = "automode-blocked"  # the toolDenialKind Claude Code writes beside such a refusal
TAIL_BYTES = 2_000_000  # what is read of a transcript, from its end

#: What a session is told instead of a second link.
NEXT_STEP = (
    'No link was made. The owner confirmed your request {code}, "{confirmed}", and Claude Code\'s auto mode refused'
    " your {tool} call after that all the same. If you are asking about another action now, don't pass the"
    " tell_the_relay line on, and call confirm_ask once more with the summary you just gave, unchanged: that tells the"
    " bridge so, and you get a link. If it is the same action, no link would clear it, but the owner's OK typed in this"
    " session does: pass the tell_the_relay line word for word to whoever brought you the request, end your turn, and"
    " make the call again once the owner has typed it here. If auto mode refuses even then, leave the action and tell"
    " the owner."
)


def tell_the_relay(name: str, summary: str, app_url: str | None) -> str:
    """The line that brings the owner to the session, for a relay to pass on whole."""
    where = f", which opens at {app_url}," if app_url else ""
    return (
        "If you don't talk to the owner yourself, pass this whole line on word for word to whoever does, and do"
        " nothing else with it. Please ask the owner to type their OK themselves in the chat of the session"
        f' "{name}"{where} in the Claude app or at the PC, because Claude Code refused the action there even after'
        " their passkey confirmation. Only what they type there counts, not a yes they say to you or that you pass on."
        f' Show them these words as text in your chat, to type or paste there: "Yes, do this: {summary}"'
    )


def _entries(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with path.open("rb") as f:
            f.seek(max(f.seek(0, 2) - TAIL_BYTES, 0))
            raw = f.read()
    except OSError:
        return
    for line in raw.split(b"\n"):
        try:
            entry = json.loads(line)
        except ValueError:  # the line the tail begins in, or one still being written
            continue
        if isinstance(entry, dict) and entry.get("type") in ("user", "assistant") and not entry.get("isSidechain"):
            yield entry


def _at(entry: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(str(entry.get("timestamp"))).timestamp()
    except ValueError:
        return 0.0


def _typed(entry: dict[str, Any]) -> bool:
    """Whether the owner typed this message in the session, there or in the Claude app."""
    return entry.get("type") == "user" and (entry.get("origin") or {}).get("kind") == "human"


def refused_since(path: Path, since: float) -> str | None:
    """The tool whose call auto mode refused although the owner had confirmed it at `since`, as the
    transcript at `path` shows, or None. That is the first call of that tool since then: when the
    first went through, the confirmation worked, and a later refusal is about something else."""
    tools: dict[str, str] = {}
    answered: set[str] = set()
    refused = None
    for entry in _entries(path):
        content = (entry.get("message") or {}).get("content")
        late = _at(entry) > since
        # RULE: what the owner types in the session ends a refusal their passkey didn't clear
        if late and _typed(entry):
            refused = None
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                tools[str(block.get("id"))] = str(block.get("name"))
            elif block.get("type") == "tool_result" and late:
                tool = tools.get(str(block.get("tool_use_id")), "")
                # RULE: only the first call of a tool since the yes tells whether auto mode took it
                if entry.get("toolDenialKind") == BLOCKED and tool not in answered:
                    refused = tool
                answered.add(tool)
    return refused
