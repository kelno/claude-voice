"""The Unix socket the permission hook reaches the bridge on (ADR-CV-113): how it is made, how a request
that came over it is told, and which routes it serves.

The hook's own side is in phone_hook.py, which loads by itself, outside the bridge.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import logging
import re
import socket
import stat
from pathlib import Path

from starlette.types import Scope

from . import safefile

log = logging.getLogger("claude_voice")

# What the permission hook asks the bridge over its socket (phone_hook.HttpBridge): open a prompt,
# wait on it, close it.
HOOK_ROUTES = re.compile(r"POST /api/v1/prompts|GET /api/v1/prompts/[^/]+/wait|POST /api/v1/prompts/[^/]+/close")


def over_unix_socket(scope: Scope) -> bool:
    """Whether a request came over a Unix socket, which has no peer address and no port."""
    return (
        scope.get("type") in ("http", "websocket")
        and scope.get("client") is None
        and (scope.get("server") or ("", 0))[1] is None
    )


def hook_listener(path: Path) -> socket.socket | None:
    """The bound Unix socket the permission hook reaches the bridge on, in a folder only the owner
    can open (ADR-CV-113). None when it can't be had, which is logged: the hook then can't reach the
    bridge, and Claude Code shows its own box."""
    try:
        # RULE: the bridge serves the hook on a socket only the owner can open
        safefile.private_folder(path.parent)
        if path.exists() or path.is_symlink():
            # A second bridge, a test run or a dev one, would take every hook from the live bridge,
            # and leave them a dead socket once stopped (the review of 2026-12-18).
            # RULE: a bridge leaves a hook socket another bridge serves alone
            if not _left_by_a_stopped_bridge(path):
                raise FileExistsError(f"{path} is served by another bridge, or isn't a socket")
            path.unlink()
        bound = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            bound.bind(str(path))
            path.chmod(0o600)
        except OSError:
            bound.close()
            raise
        return bound
    # RULE: the bridge starts even when the hook's socket can't be set up
    except OSError as missing:
        log.error("no socket for the permission hook, so no background prompt is answered: %s", missing)
        return None


def _left_by_a_stopped_bridge(path: Path) -> bool:
    """Whether `path` is a socket nothing listens on any more."""
    if not stat.S_ISSOCK(path.lstat().st_mode):
        return False
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        try:
            probe.connect(str(path))
        except ConnectionRefusedError:
            return True
    return False
