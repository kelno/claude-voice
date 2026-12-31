"""Says in the log, as the served bridge starts, which of upstream's features the settings switch off.

They are off only as long as the settings file says so, and a bridge whose file is lost, or has no
`[features]`, starts as if nothing were wrong, with every one of them on. The owner of this fork
keeps some off (UPSTREAM.md), so a start with none off is a warning.

The fork's own.
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("claude_voice")


def say(off: frozenset[str], file: Path | None) -> None:
    if off:
        log.info("switched off in the settings ([features] off): %s", ", ".join(sorted(off)))
    else:
        # RULE: a bridge that starts with no feature switched off says so
        log.warning("no feature is switched off: %s names none under [features] off, so all are on", file)
