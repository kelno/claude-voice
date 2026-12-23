"""Sessions the bridge resumes whenever it starts, unless they already run (a fork feature:
UPSTREAM.md).

The bridge wakes the sessions a shutdown interrupted, but only those it saw running at its last
look. At a shutdown, Windows may end a session a moment before the bridge, which then misses it
(seen 2026-11-21: the session that coordinates the owner's other sessions stayed down after an
update restart, and the owner couldn't reach it from the phone). Some sessions must always be up, so
config.toml names them: a top-level `wake_at_start`, a list of session names or ids. At each start,
after a boot or a restart of the bridge alone, the bridge resumes each one that isn't running, in
place with its whole history and its saved options (Remote Control included), the way
attach_conversation does, and tells it so once it is idle (TOLD); one already running is left alone.
A name finds the session last active that had it (most_recent.py), so it still works when the
conversation behind the name changes; an id never changes.
"""

from __future__ import annotations

import asyncio
import logging
import time
import tomllib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

log = logging.getLogger("claude_voice")

KEY = "wake_at_start"
# What a session the bridge resumed at its start is told once it is idle again: Claude Code wakes it with
# no turn to take, so it sat idle and never ran the steps its role runs at each start, and a one-shot
# timer that fell due while it was down was dropped without a trace it can see (owner, 2026-12-19,
# ledger F451). Each session's role note says what its start-up steps are.
TOLD = (
    "The bridge resumed you as it started, after the PC or the bridge restarted, so a one-shot timer"
    " that fell due while you weren't running never fired. Run your start-up steps."
)


# The sessions told which ones the bridge's start left down, a top-level list of names or ids in
# config.toml like KEY: the session that starts and stops the others is the one to hear of it, and
# the bridge's log, the only place it was said, is read by nobody (owner, 2026-12-23, ledger F542).
FAILURES_KEY = "wake_failures_to"


def _named(file: Path | None, key: str) -> list[str]:
    """The session names or ids config.toml lists under top-level `key`; none without the file or
    the list. A file that can't be parsed is the rest of the config's problem: here it means none."""
    if file is None or not file.is_file():
        return []
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return []
    named = raw.get(key)
    if named is None:
        return []
    if not isinstance(named, list):
        log.warning("%s in %s isn't a list of session names or ids, so it names no session", key, file)
        return []
    return [str(n).strip() for n in named if str(n).strip()]


def configured(file: Path | None) -> list[str]:
    """The sessions config.toml names to wake at start."""
    return _named(file, KEY)


def told_of_failures(file: Path | None) -> list[str]:
    """The sessions config.toml names to tell which sessions the bridge's start left down."""
    return _named(file, FAILURES_KEY)


def reason(exc: Exception) -> str:
    """Why a wake failed, in words even when the failure carries none: asyncio's TimeoutError has no
    text, and the session told read a name with nothing after it."""
    return str(exc).strip() or f"the wake failed with {type(exc).__name__}, which says no more"


# Why the bridge was waking a session, as the session told of a failure reads it: one named in KEY
# must always be up, while one a shutdown interrupted was cut off in its work.
NAMED = f"named in {KEY}"
INTERRUPTED = "interrupted by the last shutdown"
# Why a session is down when Claude Code answered its wake by starting another session: the reader
# must not attach the original beside a copy that still runs. The copy's id is given whole, since
# stop_active_session finds a session by its whole id and Claude Code prints eight characters of it.
COPY = (
    "Claude Code started a copy under id {other} instead of waking it in place, and the copy still runs."
    " Stop the copy with stop_active_session before bringing the original back"
)
# The same when the bridge doesn't see the copy listed, so it has only the start of its id.
COPY_UNSEEN = (
    "Claude Code started a copy instead of waking it in place, under an id that starts with {other}, which"
    " the bridge doesn't see listed as running. Look for it with list_active_sessions, and stop it with"
    " stop_active_session if it runs, before bringing the original back"
)


def failures_text(failed: list[tuple[str, str, str, str]]) -> str:
    """What a session named in FAILURES_KEY is told: each session left down on a line of its own,
    its name, its id (none for a name no session has), why the bridge was waking it and why that
    failed, then the tool that brings one back. A reason can be several sentences or raw terminal
    output, so its line breaks are taken out."""
    lines = [
        f"- {name} ({sid}), {woken_as}: {' '.join(why.split())}" if sid else f"- {name}, {woken_as}: {why}"
        for sid, name, woken_as, why in failed
    ]
    return (
        "As the bridge started, it tried to wake these sessions, and Claude Code doesn't list them as"
        " running now:\n" + "\n".join(lines) + "\nTo bring one back once what stopped it is settled, call"
        " attach_conversation with its id."
    )


async def until_ready(ready: Callable[[], Awaitable[bool]], retry: float, patience: float) -> None:
    """Wait until claude.ai answers, asked every `retry` seconds, for up to `patience` seconds: a
    session started before the network is back runs without its claude.ai connectors."""
    deadline = time.monotonic() + patience
    # RULE: the sessions to wake wait until claude.ai answers
    while not await ready():
        if time.monotonic() >= deadline:
            log.info("claude.ai still doesn't answer after %d s; waking the sessions anyway", patience)
            return
        await asyncio.sleep(retry)


async def wake(
    wanted: list[str],
    running: Callable[[str], bool],
    known: Callable[[str], dict[str, Any] | None],
    resume: Callable[[dict[str, Any]], Awaitable[Any]],
    ready: Callable[[], Awaitable[bool]] | None = None,
    retry: float = 5.0,
    patience: float = 300.0,
    coming_up: Callable[[Exception], bool] = lambda exc: False,
    not_woken: Callable[[str, str, str], Any] = lambda sid, name, why: None,
) -> list[str]:
    """Resume each session `wanted` names that isn't running; returns the ids resumed.

    `running` says whether a session runs, by a name or id; `known` finds one that doesn't (its
    claude_session_id, name and cwd, as every_session.known gives it); `resume` continues it in
    place. A failure is logged and the others are still resumed. `coming_up` says whether what
    `resume` raised means the session is on its way up, not listed yet and waiting on nothing.
    `not_woken` is given each session whose wake failed, by its id (empty for a name no session
    has), the name config.toml or Claude Code has for it, and why: the log alone is read by nobody,
    and these sessions are the ones that must always be up (ledger F542)."""
    todo: dict[str, dict[str, Any]] = {}
    for session in wanted:
        # RULE: a session named to wake at start that already runs is left alone
        if running(session):
            continue
        found = known(session)
        if found is None:
            log.warning("%s names %r, but no session the bridge knows has that name or id", KEY, session)
            # RULE: a name to wake at start that no session has is reported
            not_woken("", session, "no session the bridge knows has that name or id")
            continue
        sid = str(found["claude_session_id"])
        if running(sid):
            continue  # named by a name it had before, and running under its id
        todo.setdefault(sid, found)
    if todo and ready is not None:
        await until_ready(ready, retry, patience)
    woken = []
    for sid, found in todo.items():
        try:
            # RULE: a session named to wake at start is resumed when it is not running
            await resume(found)
        except Exception as exc:
            # Claude Code started it and hasn't listed it yet, as with a long conversation, or is
            # bringing it up from an earlier start. It is on its way, so it is one of the sessions
            # woken: the caller tells it to run its start-up steps once it is idle, and records for
            # the owner one that never comes up. Counted as failed, it came up untold.
            # RULE: a session still coming up after its wake at start counts as woken
            if coming_up(exc):
                woken.append(getattr(exc, "session_id", None) or sid)
                log.info("%s (%s), named in %s, is still coming up: %s", found.get("name"), sid, KEY, exc)
                continue
            log.warning("could not wake %s (%s), named in %s: %s", found.get("name"), sid, KEY, exc)
            # RULE: a wake at start that failed is reported with its reason
            not_woken(sid, str(found.get("name") or sid), reason(exc))
            continue
        log.info("woke %s (%s), named in %s", found.get("name"), sid, KEY)
        woken.append(sid)
    return woken
