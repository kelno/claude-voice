"""Where a slow read_session_output spent its time, as one line in the bridge's log (fork feature).

A read of a long conversation took 6 to 18 s about half the time in December 2026, while a copy of the
same conversation read apart took 0.1 s, so what slows it is something else the bridge does then. The
line names each step of the read and the processor time used meanwhile: when the bridge used most of
those seconds and the read itself little, the read was waiting for the bridge's other work.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import logging
import time
from collections.abc import Callable, Iterator
from typing import Any

log = logging.getLogger("claude_voice")

TOOL = "read_session_output"
SLOW_SECONDS = 2.0


class Steps:
    """The time one call has spent, by step: a step inside another counts apart from it."""

    def __init__(self) -> None:
        self.began, self.bridge_began = time.monotonic(), time.process_time()
        self.spent: dict[str, float] = {}
        self.inner = [0.0]  # what the steps inside each step under way took, the outermost first
        self.own = 0.0  # the read's own processor time, on the thread it runs on
        self.returned: float | None = None

    @contextlib.contextmanager
    def step(self, name: str) -> Iterator[None]:
        began = time.monotonic()
        self.inner.append(0.0)
        try:
            yield
        finally:
            took = time.monotonic() - began
            self.spent[name] = self.spent.get(name, 0.0) + took - self.inner.pop()
            self.inner[-1] += took

    def said(self, session: str) -> str:
        """The line: every step of a tenth of a second or more, and the processor time."""
        now = time.monotonic()
        steps = {
            **self.spent,
            **({"adding the news and notes to its result": now - self.returned} if self.returned else {}),
        }
        steps["the rest"] = now - self.began - sum(steps.values())
        parts = [f"{took:.1f} s {name}" for name, took in steps.items() if took >= 0.1]  # noqa: PLR2004 - as rounded
        return (
            f"slow read of {session}: {now - self.began:.1f} s, of which {', '.join(parts)}. Processor time meanwhile:"
            f" {self.own:.1f} s by the read itself, {time.process_time() - self.bridge_began:.1f} s by the whole bridge"
        )


_steps: contextvars.ContextVar[Steps | None] = contextvars.ContextVar("slow_read_steps", default=None)


def step(name: str) -> contextlib.AbstractContextManager[None]:
    """Count what runs inside as `name`, when a read is being timed."""
    steps = _steps.get()
    return steps.step(name) if steps else contextlib.nullcontext()


def timed[**P, R](read: Callable[P, R]) -> Callable[P, R]:
    """`read`, the tool, with the wait before it begins and its own processor time counted."""

    @functools.wraps(read)
    def reading(*args: P.args, **kwargs: P.kwargs) -> R:
        steps = _steps.get()
        if steps is None:
            return read(*args, **kwargs)
        steps.spent["waiting to begin"] = time.monotonic() - steps.began
        used = time.thread_time()
        try:
            return read(*args, **kwargs)
        finally:
            steps.own, steps.returned = time.thread_time() - used, time.monotonic()

    return reading


async def middleware(ctx: Any, call_next: Callable[[Any], Any]) -> Any:
    """Times each call of TOOL, and logs one that took SLOW_SECONDS, given up by its caller or not."""
    params = ctx.params if isinstance(ctx.params, dict) else {}
    if ctx.method != "tools/call" or params.get("name") != TOOL:
        return await call_next(ctx)
    steps = Steps()
    token = _steps.set(steps)
    try:
        return await call_next(ctx)
    finally:
        _steps.reset(token)
        # RULE: a read slower than two seconds is logged with where its time went
        if time.monotonic() - steps.began >= SLOW_SECONDS:
            log.info("%s", steps.said(str((params.get("arguments") or {}).get("session"))))
