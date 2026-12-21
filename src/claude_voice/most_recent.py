"""When a session was last active, which decides the session a name means when several answer to it.

A name several sessions share, whatever their capitals or asterisk, reaches the one last active, and
whether it runs now doesn't decide: when the owner names a session, they mean the conversation they
last worked with (owner, 2026-12-19, ledger F447).

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .transcripts import transcript_path

if TYPE_CHECKING:
    from pathlib import Path


def last_active(d: dict[str, Any], projects_dir: Path) -> float:
    """When session `d` last did anything, in seconds since the epoch: when its transcript last changed,
    since Claude Code writes each step of the conversation there, running or not. Its own record
    changes only with its status, so a session busy on a long turn would look idle since the turn
    began; it is the fallback, for a session whose transcript isn't where its folder says."""
    sid, cwd = d.get("sessionId"), d.get("cwd")
    if sid and cwd:
        try:
            # RULE: a session was last active when its transcript last changed
            return transcript_path(projects_dir, str(cwd), str(sid)).stat().st_mtime
        except OSError:
            pass  # no transcript there: its record says
    return recorded(d)


def recorded(d: dict[str, Any]) -> float:
    """When session `d`'s own record last changed, in seconds: Claude Code's updatedAt, else its
    startedAt, both in milliseconds as Claude Code writes them; 0 when it has neither."""
    # RULE: without a transcript a session was last active when its record last changed
    for key in ("updatedAt", "startedAt"):
        value = d.get(key)
        if isinstance(value, int | float):
            return value / 1000
    return 0.0
