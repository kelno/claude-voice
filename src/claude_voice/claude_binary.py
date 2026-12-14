"""Which Claude Code program the bridge runs, chosen in one place.

The owner's own Claude Code comes first, wherever the bridge starts it (background sessions, the
side session, summaries, the courier, the sign-in check). The copy bundled with the Agent SDK is only
for a computer with none installed: it can't start on NixOS, which runs no ready-made Linux programs,
and elsewhere it is a second, often older Claude Code beside the owner's, sharing the one sign-in.
"""

from __future__ import annotations

from pathlib import Path


def claude_cli() -> str:
    """The Claude Code program the bridge runs: the one installed for the owner, found where a
    service's PATH may not reach (procs.find), else the one bundled with the Agent SDK."""
    import claude_agent_sdk

    # Imported here, not when the module loads, so this foundation imports nothing of the bridge's own.
    from . import procs

    return procs.find("claude") or str(Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude")
