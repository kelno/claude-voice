"""Processes: whether one still runs, and where a tool is installed.

Whether a process is still running is asked of the operating system without touching it.

os.kill(pid, 0) is the usual probe on Linux and macOS, but on Windows it ends the
process, so every liveness check in the bridge goes through here instead.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path

import psutil

# Where tools install themselves for one user. A systemd user service's search path
# leaves these out, so a tool there looked missing although the owner had it.
USER_BINS = ("~/.local/bin", "~/.cargo/bin", "~/.bun/bin", "~/bin", "/usr/local/bin")


def alive(pid: int) -> bool:
    """True while a process with this pid exists."""
    return psutil.pid_exists(pid)


def booted() -> float:
    """When the system started, as a Unix time."""
    return float(psutil.boot_time())


#: How far a process's own start may lie from the start a record gives it (alive_as). On this PC,
#: Claude Code's background processes started 0.7 to 1.2 s before their job's startedAt (2026-12-05).
SAME_START_SECONDS = 10.0


def alive_as(pid: int, started: float, marker: str) -> bool:
    """True while process `pid` exists and is the one a record names: started within
    SAME_START_SECONDS of `started` (a Unix time), or with `marker` in its command line. An
    operating system hands a freed pid to a new process, so a pid alone may name another one."""
    try:
        process = psutil.Process(pid)
        if abs(process.create_time() - started) <= SAME_START_SECONDS:
            return True
        return any(marker in part for part in process.cmdline())
    except (psutil.Error, OSError):
        return False


def end(pid: int, started: float, *words: str) -> bool:
    """End process `pid`, and what it started, if it is the one a record names: started within
    SAME_START_SECONDS of `started` (a Unix time), with each of `words` in its command line, so
    neither a reused pid nor another program under the same id is ended. Whether it was."""
    try:
        process = psutil.Process(pid)
        if not _named(process, started, words):
            return False
        _kill_tree(process)
    except (psutil.Error, OSError, ValueError):
        return False
    return True


def runs(pid: int, started: float, *words: str) -> bool:
    """True while process `pid` runs and is the one a record names, as `end` judges it."""
    try:
        return _named(psutil.Process(pid), started, words)
    except (psutil.Error, OSError, ValueError):
        return False


def _named(process: psutil.Process, started: float, words: tuple[str, ...]) -> bool:
    line = " ".join(process.cmdline())
    # RULE: a process is taken for a record's only when it started when the record says
    return abs(process.create_time() - started) <= SAME_START_SECONDS and all(w in line for w in words)


def _kill_tree(process: psutil.Process) -> None:
    for child in process.children(recursive=True):
        with contextlib.suppress(psutil.Error, OSError):
            child.kill()
    process.kill()


def find(name: str) -> str | None:
    """Where tool `name` is: on the search path, or in one of the user's own tool folders."""
    extra = os.pathsep.join(str(Path(p).expanduser()) for p in USER_BINS)
    return shutil.which(name, path=os.pathsep.join(filter(None, [os.environ.get("PATH", ""), extra])))


def claude() -> str | None:
    """Claude Code's command line: the owner's own first, then the copy bundled with the SDK,
    only when it is there. The owner's copy is the one kept up to date; both share one sign-in."""
    return find("claude") or _bundled_claude()


def claude_copies() -> list[str]:
    """Every copy of Claude Code a session may run: the owner's own and the bundled one."""
    return list(filter(None, (find("claude"), _bundled_claude())))


def _bundled_claude() -> str | None:
    """The copy of Claude Code that comes with the SDK, when it is there."""
    import claude_agent_sdk

    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
    return str(bundled) if bundled.exists() else None


def claude_or_fail() -> str:
    """Claude Code's command line, or a plain error saying it is missing."""
    cli = claude()
    if cli is None:
        raise RuntimeError("Claude Code was not found; install it with: curl -fsSL https://claude.ai/install.sh | bash")
    return cli
