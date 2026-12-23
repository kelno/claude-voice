"""Bringing old Fable sessions back on Opus, up to a date the owner sets (a fork feature: UPSTREAM.md).

A resumed session keeps the model family it last ran on (jobs.last_ran_on). The owner stopped using
Fable for everyday work, and the many stopped sessions that ran on it would each come back on it. So
config.toml may name a moment (a top-level `fable_cutoff`, a date and time with its offset): a
session whose last reply came from Fable before it resumes on Opus. One that replied on Fable since
stays there, such as one the owner picks later. Without the setting, nothing changes.

Temporary: once the old sessions are resumed or forgotten, this file, its hook in jobs.py, its test,
its rows and its texts go. The file is read each time, so the setting needs no restart.
"""

from __future__ import annotations

import logging
import os
import tomllib
from datetime import datetime
from pathlib import Path

from . import config

log = logging.getLogger("claude_voice")


def configured() -> datetime | None:
    """The moment config.toml names, or None. One that can't be used is logged, not raised: the
    session is being resumed, and coming back on Fable is better than not at all."""
    file = Path(os.environ.get("CLAUDE_VOICE_CONFIG") or config.FILE).expanduser()
    try:
        cutoff = tomllib.loads(file.read_text(encoding="utf-8")).get("fable_cutoff")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("fable_cutoff not read, so a Fable session stays on Fable: %s: %s", file, exc)
        return None
    if cutoff is None:
        return None
    # RULE: a fable cutoff without a time and its offset is left out with a warning
    if not isinstance(cutoff, datetime) or cutoff.tzinfo is None:
        log.warning("fable_cutoff = %s left out: it needs a time and its offset, as 2026-01-31T12:00:00Z", cutoff)
        return None
    return cutoff


def applied(model: str, replied_at: object) -> str:
    """The model a session last ran on, or opus for a Fable reply older than the cutoff."""
    if not model.startswith("claude-fable-") or not isinstance(replied_at, str):
        return model
    cutoff = configured()
    # RULE: a session last on Fable before the cutoff resumes on Opus
    if cutoff is not None and datetime.fromisoformat(replied_at) < cutoff:
        log.info("last replied on %s at %s, before fable_cutoff, so it resumes on opus", model, replied_at)
        return "opus"
    return model
