"""Reading the running sessions' conversations before a call needs them (a fork feature: UPSTREAM.md).

A message to a session says where in its conversation the reply will come, so the bridge reads that
conversation first. It keeps what it read and goes on from there, but the first reading after a
restart is of the whole file: 4.4 s for one of 540 MB, on the event loop, so the call and every other
one waited (2026-12-24). A session that runs is read here instead, in a worker thread, as soon as the
bridge has started and whenever its reading isn't kept.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

log = logging.getLogger("claude_voice")

EVERY = 5.0  # seconds between two looks for a running session whose conversation isn't read


async def keep_read(
    running: Callable[[], list[dict[str, Any]]],
    is_read: Callable[[dict[str, Any]], bool],
    read: Callable[[str, str], Any],
    every: float = EVERY,
) -> None:
    """Keep the conversation of every running session read, the one last written first."""
    while True:
        try:
            # RULE: a running session's conversation is read before a call needs it
            for d in [d for d in await asyncio.to_thread(running) if not is_read(d)]:
                await asyncio.to_thread(read, str(d.get("sessionId")), str(d.get("cwd")))
        except Exception:  # the next look tries again, and a call still reads what it needs
            log.exception("reading ahead of the calls failed")
        await asyncio.sleep(every)
