"""The list of folders a session can be started in, from Claude Code's own history.

build_server calls `register` where the tool belongs in its list. Opening a folder to the bridge and
closing it again stay in server.py, beside the confirmations they go through.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from mcp.types import ToolAnnotations
from pydantic import Field

from .. import transcripts
from ..sessions import SessionManager
from ..transcript_files import project_folder

READ_ONLY = ToolAnnotations(read_only_hint=True)


def register(
    *,
    tool: Callable[..., Any],
    manager: SessionManager,
    projects_dir: Path,
    under_root: Callable[[str | None], str | None],
) -> None:
    """The `list_folders` tool."""

    def history_folder(conversations_dir: Path, by_key: dict[str, Path]) -> Path | None:
        """The real folder of one of Claude Code's history folders, which are named by a lossy
        key: a folder under the root by its key, otherwise the working folder a conversation records."""
        if conversations_dir.name in by_key:
            return by_key[conversations_dir.name]
        for f in sorted(conversations_dir.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[:3]:
            try:
                with f.open(encoding="utf-8") as lines:
                    for _, line in zip(range(20), lines, strict=False):
                        cwd = json.loads(line).get("cwd")
                        if cwd:
                            return Path(cwd)
            except (OSError, ValueError, AttributeError):
                continue
        return None

    @tool(annotations=READ_ONLY)
    def list_folders(
        query: Annotated[
            str | None,
            Field(description="A word from a folder's name, which also finds folders under the root never used."),
        ] = None,
    ) -> dict[str, Any]:
        """Folders to start a session in, used by Claude Code lately or found by a word.
        The folders Claude Code was used in during the last 30 days, anywhere on this machine,
        newest first, from its own history, and at most 20. `root` is the folder open to the bridge
        without asking, with everything under it. A folder's name is relative to the root when
        under it, else its full path, and its access is as list_active_sessions says."""
        children = [p for p in manager.root.iterdir() if p.is_dir() and not p.name.startswith(".")]
        by_key = {project_folder(projects_dir, p).name: p for p in children}
        found: dict[Path, tuple[float, int]] = {p.resolve(): (0.0, 0) for p in children}
        for d in projects_dir.iterdir() if projects_dir.is_dir() else []:
            used = [f.stat().st_mtime for f in d.glob("*.jsonl")] if d.is_dir() else []
            path = history_folder(d, by_key) if used else None
            if path is None or transcripts.is_courier_name(Path(path).name):
                continue
            key = Path(path).resolve()
            newest, count = found.get(key, (0.0, 0))
            found[key] = (max(newest, *used), count + len(used))
        rows = []
        for path, (newest, count) in found.items():
            if not path.is_dir():
                continue  # deleted since; its history outlives it
            if query and query.lower() not in path.name.lower():
                continue
            if not query and newest < time.time() - 30 * 24 * 3600:
                continue
            name = under_root(str(path))
            row: dict[str, Any] = {
                "name": name if name is not None else str(path),
                "last_used": datetime.fromtimestamp(newest, UTC).isoformat(timespec="minutes") if newest else None,
                "sessions": count,
            }
            if name is None:
                row["access"] = f"folder_{manager.access.state(path)}"
            rows.append((newest, row))
        rows.sort(key=lambda r: (-r[0], r[1]["name"]))
        return {"root": str(manager.root), "folders": [row for _, row in rows[:20]]}
