"""Earlier conversations for a page listing every session (a fork feature: UPSTREAM.md).

The owner controls their sessions from a page beside the chat, since the desktop app doesn't let
them: running ones and stopped ones, newest first, a search by name as they type, and older ones
a page at a time. list_claude_conversations gives the stopped ones; this module picks which of
them a call returns and says what kind of session each was, so the page can mark the ones the
bridge runs (no window) apart from the desktop app's and a terminal's.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

from claude_agent_sdk import SDKSessionInfo

from . import every_session, fork
from .transcript_files import transcript_path

log = logging.getLogger("claude_voice")

# How far into a transcript to look for where the session ran: its first entries say.
HEAD_LINES = 40
# How much of a transcript's end to look through for a side session's question, which comes after the
# whole conversation it was copied from: at most 240 kB from the end in 47 of them (2026-12-24).
TAIL_BYTES = 2 * 1024 * 1024


def title(c: SDKSessionInfo) -> str:
    """The name a conversation is known by: the one it was given, else Claude Code's summary."""
    return c.custom_title or c.summary or ""


def matches(c: SDKSessionInfo, query: str | None) -> bool:
    """Whether a conversation's name holds the words searched for, whatever their case."""
    return not query or query.casefold().strip() in title(c).casefold()


def background_ids(jobs_dir: Path) -> set[str]:
    """The sessions Claude Code keeps a job record for: those it ran with no window."""
    return {k["claude_session_id"] for k in every_session.job_records(jobs_dir)}


def _entrypoint(path: Path) -> str | None:
    """The first entrypoint a transcript names, or None when it is missing or names none."""
    try:
        with path.open(encoding="utf-8") as f:
            for _, line in zip(range(HEAD_LINES), f, strict=False):
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(entry, dict) and entry.get("entrypoint"):
                    return str(entry["entrypoint"])
    except (OSError, UnicodeDecodeError) as exc:
        log.debug("no transcript to tell where %s ran (%s)", path.stem, exc)
    return None


def ran_in(session_id: str, cwd: str, projects_dir: Path) -> str | None:
    """Where a conversation ran, from the first entrypoint its transcript names: "desktop" or
    "terminal"; None when the transcript is missing or names none (a program's own session)."""
    where = _entrypoint(transcript_path(projects_dir, cwd, session_id))
    return {"claude-desktop": "desktop", "cli": "terminal"}.get(where or "")


def is_side_session(c: SDKSessionInfo, projects_dir: Path) -> bool:
    """Whether a conversation is the copy a side session answered one question in (fork.py). It has
    the session's own name and is newer, so it was listed, and resumed, in the session's place."""
    path = transcript_path(projects_dir, c.cwd or "", c.session_id)
    if _entrypoint(path) != "sdk-py":
        return False
    try:
        with path.open("rb") as f:
            f.seek(max(path.stat().st_size - TAIL_BYTES, 0))
            return fork.SIDE_SESSION_MARK.encode() in f.read()
    except OSError as exc:
        log.debug("no transcript to tell whether %s is a side session (%s)", c.session_id, exc)
        return False


def kinder(jobs_dir: Path, projects_dir: Path) -> Callable[[SDKSessionInfo], str | None]:
    """What kind each conversation was: background (no window), desktop, terminal, or None when
    nothing says. The job records are read once per call, not once per conversation."""
    background = background_ids(jobs_dir)

    def kind(c: SDKSessionInfo) -> str | None:
        if c.session_id in background:
            return "background"
        return ran_in(c.session_id, c.cwd or "", projects_dir)

    return kind
