"""Telling a model the owner picked by hand from one that is only old (a fork feature: UPSTREAM.md).

A resumed session comes back on its family's current model (jobs.by_family), so one that ran on Opus 5.5
moves on to Opus 5.6. The owner may also want an older version for one session, and that pick is kept.
Claude Code marks a typed /model in the conversation, but not a pick made in the Claude app. What both
leave is a session that went back: it replies on an older version of its family than one it replied on
before. A resume moves it forward, to what the family's alias means then, and an agent has no way to
switch a session's model. A pick of the family's newest version is no reason to stay behind later, so
it is not told apart, unless a typed /model names the version in full.

What can't be seen: an older version picked in the app or the picker before the session ran on a newer
one of that family. And should the alias itself go back to an older model, by a setting or an older
Claude Code, a session resumed meanwhile reads as picked, until it is switched again.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

#: How much of a conversation is held at once, read from its end: some pass 500 MB.
CHUNK = 16 * 1024 * 1024

_VERSIONED = re.compile(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?")
_COMMAND = "<command-name>/model</command-name>"
_TAKEN = "<local-command-stdout>Set model to "

#: The entries Claude Code writes when it switches a session's model by itself: its safeguards stopped
#: a turn, or the model was unavailable. The last two are named in 2.1.347, not seen in a conversation.
_BY_ITSELF = ("model_refusal_fallback", "model_fallback", "model_consent_fallback")
_ARGS = re.compile(r"<command-args>\s*(\S*?)(?:\[[^\]]*\])?\s*</command-args>")


def picked_by_hand(transcript: Path, model: str) -> bool:
    """Whether `model`, which the last reply of a conversation came from, is an older version of its
    family the owner went back to, or one named in full in the last typed /model."""
    ran = _version(model)
    if ran is None:
        return False
    quoted = f'"{model}"'.encode()
    latest_run = True  # still among the replies since the session last changed model
    moved_by_itself = False
    taken = False  # whether the /model met next, further up, was carried out
    for raw in _lines_from_end(transcript):
        if latest_run and b'_fallback"' in raw and _switched_itself_to(raw) == model:
            moved_by_itself = True
        if latest_run and _TAKEN.encode() in raw:
            taken = taken or _typed(raw).startswith(_TAKEN)
        if latest_run and _COMMAND.encode() in raw and (command := _typed(raw)).startswith(_COMMAND):
            named = _ARGS.search(command)
            if taken and named and named[1]:
                # RULE: the last typed /model that names a model settles the pick
                return named[1] == model
            taken = False
        # Parsing every line of a long conversation takes many seconds, so those on `model` are passed over.
        if b'"assistant"' not in raw or quoted in raw:
            continue
        reply = own_reply(raw)
        if reply is None or reply["message"]["model"] == model:
            continue
        # RULE: a version claude code's safeguards moved a session to is not a pick
        if latest_run and moved_by_itself:
            return False
        latest_run = False
        other = _version(reply["message"]["model"])
        if other is not None and other[0] == ran[0] and other[1] > ran[1]:
            return True
    return False


def own_reply(raw: bytes) -> dict[str, Any] | None:
    """One transcript line's entry when it is the session's own reply, which names its model, or None."""
    entry = _entry(raw)
    if entry.get("type") != "assistant":
        return None
    message = entry.get("message")
    model = message.get("model") if isinstance(message, dict) else None
    # A helper agent's reply is a sidechain, and a text Claude Code wrote itself is by "<synthetic>".
    # RULE: only a session's own turns say what it runs on
    if entry.get("isSidechain") or model == "<synthetic>":
        return None
    return entry if isinstance(model, str) and model else None


def _typed(raw: bytes) -> str:
    """What a line holds of a command typed in the session, or of its answer; empty for anything that
    isn't plain text, and a message that only quotes one doesn't start with it."""
    entry = _entry(raw)
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return content if entry.get("type") == "user" and isinstance(content, str) else ""


def _switched_itself_to(raw: bytes) -> str | None:
    """The model a line says Claude Code moved this session to by itself, or None."""
    entry = _entry(raw)
    if entry.get("type") != "system" or entry.get("subtype") not in _BY_ITSELF or entry.get("isSidechain"):
        return None
    return str(entry.get("fallbackModel"))


def _version(model: str) -> tuple[str, tuple[int, int]] | None:
    """A model's family and version, ("opus", (5, 6)) for claude-opus-5-6; None for a name without them."""
    found = _VERSIONED.fullmatch(model)
    return (found[1], (int(found[2]), int(found[3] or 0))) if found else None


def _entry(raw: bytes) -> dict[str, Any]:
    try:
        entry = json.loads(raw)
    except ValueError:
        return {}
    return entry if isinstance(entry, dict) else {}


def _lines_from_end(transcript: Path) -> Iterator[bytes]:
    """A file's lines, the last first."""
    with transcript.open("rb") as f:
        end = f.seek(0, 2)
        begun = b""  # the end of a line that starts in the chunk before
        while end:
            start = max(0, end - CHUNK)
            f.seek(start)
            lines = (f.read(end - start) + begun).split(b"\n")
            begun = lines.pop(0) if start else b""
            yield from reversed(lines)
            end = start
