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
KINDS = ("user", "assistant", "attachment")
SOON = 60 * 60  # seconds from a yes to a refusal of what it confirmed, and from that to asking again

#: What a session is told instead of a second link.
NEXT_STEP = (
    "No link was made. The owner confirmed this same summary as request {code}, and Claude Code's auto mode refused a"
    " call of yours after that ({tool}). First, did the confirmed action run after that"
    " confirmation? If it did, don't pass the tell_the_relay line on: this is a new run, so call"
    " confirm_ask with a summary that says so, and you get a link."
    " If it never ran, another link wouldn't clear the refusal, but the owner's OK typed in this session usually does:"
    " pass the tell_the_relay line word for word to whoever brought you the request, end your turn, and make the call"
    " again once the owner has typed it here. If auto mode refuses even then, leave the action and tell the owner."
)


def tell_the_relay(name: str, summary: str, app_url: str | None) -> str:
    """The line that brings the owner to the session, for a relay to pass on whole."""
    where = f", which opens at {app_url}," if app_url else ""
    return (
        "If you don't talk to the owner yourself, pass this whole line on word for word to whoever does, and do"
        " nothing else with it. Please ask the owner to type their OK themselves in the chat of the session"
        f' "{name}"{where} in the Claude app or at the PC, because Claude Code refused a call there even after'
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
        if isinstance(entry, dict) and entry.get("type") in KINDS and not entry.get("isSidechain"):
            yield entry


def _at(entry: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(str(entry.get("timestamp"))).timestamp()
    except ValueError:
        return 0.0


def _typed(entry: dict[str, Any]) -> bool:
    """Whether the owner typed this message in the session, there or in the Claude app. One typed while
    the session was at work is written only as an attachment, a command that waited its turn."""
    if entry.get("type") == "attachment":
        entry = entry.get("attachment") or {}
        # RULE: what the owner types while the session is at work counts as typed
        if entry.get("type") != "queued_command":
            return False
    elif entry.get("type") != "user":
        return False
    return (entry.get("origin") or {}).get("kind") == "human"


def refused_since(path: Path, since: float, now: float) -> str | None:
    """The tool of the last call auto mode refused soon after the owner's yes at `since` and not long before
    `now`, when they have typed nothing in the session after it, as the transcript at `path` shows; else
    None. It can't tell which action was refused, so it means something only for a request that repeats
    the confirmed one, and what the session and the owner are told says no more than that."""
    tools: dict[str, str] = {}
    refused = None
    for entry in _entries(path):
        content = (entry.get("message") or {}).get("content")
        at = _at(entry)
        # RULE: a refusal long past says nothing of what is asked now
        recent = at >= now - SOON
        # RULE: what the owner types in the session ends a refusal their passkey didn't clear
        if at > since and _typed(entry):
            refused = None
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                tools[str(block.get("id"))] = str(block.get("name"))
            # RULE: only a refusal soon after the yes is one of what the owner confirmed
            elif entry.get("toolDenialKind") == BLOCKED and recent and since < at <= since + SOON:
                refused = tools.get(str(block.get("tool_use_id")), "an earlier one")
    return refused
