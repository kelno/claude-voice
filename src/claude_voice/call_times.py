"""How many calls each tool had lately and how long they took on average, for `health` (a fork
feature: UPSTREAM.md). Read from the call log (calllog.py), which already keeps a line per call, so
nothing more is recorded. The owner's other MCP servers say it in the same words."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from .calllog import MAX_BYTES, CallLog

PERIOD = timedelta(days=7)


def counted_since(log: CallLog, rows: list[dict[str, Any]]) -> float | None:
    """When the log's count begins: when it was first written, as its lock file, made then and never
    written to since, says; or its oldest line's start, once it was cut to size, or when that is earlier,
    as for a log copied without its files' dates. None before the first call."""
    oldest = next(filter(None, map(_began, rows)), None)
    try:
        made = log.path.with_name(log.path.name + ".lock").stat().st_mtime
        # A cut leaves max_lines lines, or a file of nearly three quarters of MAX_BYTES (CallLog.prune).
        cut = len(rows) >= log.max_lines or log.path.stat().st_size >= MAX_BYTES * 0.7
    except OSError:
        return oldest
    # RULE: the call times of a log cut to size begin at its oldest line
    return oldest if oldest is not None and (cut or oldest < made) else made


def _began(row: Any) -> float | None:
    """When a line's call began, or None for a damaged line."""
    try:
        return datetime.fromisoformat(row["at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def of(log: CallLog | None, now: float) -> dict[str, Any]:
    """What `health` says of the calls in `log`; a bridge that keeps none has counted since now."""
    rows = log.read() if log else []
    return lately(rows, now, (counted_since(log, rows) if log else None) or now)


def lately(rows: Iterable[dict[str, Any]], now: float, began: float) -> dict[str, Any]:
    """The calls that ended within PERIOD before `now`, by tool, the highest average first. `from` is
    when the period starts, or when counting `began` if that is later: with few calls, the oldest one's
    time would make the period look shorter than it is. A failed call counts; so does one refused for
    its arguments, which the log doesn't tell from a failed one."""
    to = datetime.fromtimestamp(now, UTC)
    # RULE: the call times say since when they count, not when the first call came
    since = max(to - PERIOD, datetime.fromtimestamp(began, UTC))
    times: dict[str, list[int]] = {}
    for row in rows:
        try:
            ended, tool, ms = datetime.fromisoformat(row["ended_at"]), str(row["tool"]), int(row["ms"])
            # Not held to `since`: the first call ever ends just before the log it is written to exists.
            # RULE: only the calls of the last seven days count in the call times
            recent = ended >= to - PERIOD
        except (KeyError, TypeError, ValueError):
            continue  # a damaged line, which the call log leaves out of its own totals too
        if recent:
            times.setdefault(tool, []).append(ms)
    tools: list[dict[str, Any]] = [
        {"tool": t, "calls": len(ms), "average_ms": round(sum(ms) / len(ms))} for t, ms in times.items()
    ]
    # RULE: the call times list the slowest tool first
    tools.sort(key=lambda t: t["average_ms"], reverse=True)
    return {"from": since.isoformat(timespec="seconds"), "to": to.isoformat(timespec="seconds"), "tools": tools}
