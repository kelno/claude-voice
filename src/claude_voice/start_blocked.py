"""A session just started that stops at a prompt before it runs (fork feature).

Claude Code asks some questions before a session starts, such as approving a new MCP server
from a folder's `.mcp.json`. A background session waiting there writes no live-session file,
so the bridge never sees it start; its job record says it is blocked and what it needs."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any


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
