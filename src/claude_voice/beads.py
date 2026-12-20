"""A beads store's work, carried by fleet_recap on request (a fork feature: UPSTREAM.md).

beads is an issue tracker for agents. When sessions are coordinated through a beads store, a page
that shows the sessions also wants the work they are on: what waits on the owner, what is in
progress, what just closed. So a top-level `beads_dir` in config.toml names the store's folder (what
bd takes as BEADS_DIR), and fleet_recap called with `beads` true asks bd for it. Other calls leave it
out, so a relay asking what the sessions are up to doesn't read the store's history.

The bridge reads the store through bd, as the sessions do, never through its files: one way in
for everyone, so a page and the sessions it shows never see the store differently (owner,
2026-12-20). It runs bd read-only, so the bridge can't write to the store, and the sessions stay
its only writers.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

log = logging.getLogger("claude_voice")

# How far back a closed issue is still listed: a day's history, enough to see what just finished.
CLOSED_WITHIN_HOURS = 24
# Containers of other issues rather than work a session does.
SKIPPED_TYPES = ("epic",)
# What fleet_recap says when asked for beads while none is set, for the asker to pass on.
NOT_SET = "The bridge has no beads store, because its config.toml names no beads_dir."
# Every issue, closed ones included, without the free-form text the board doesn't show, which is
# most of each issue's size; --readonly makes bd refuse to write.
# RULE: the bridge reads beads only through bd read-only
LIST = ["bd", "list", "--json", "--all", "--brief", "--limit", "0", "--readonly"]
# bd answers in about a second; one that hangs must not hold the caller for long.
BD_SECONDS = 20


# The environment bd runs in: what it needs to find itself, its settings and the store. The bridge's
# own holds its login secret, which bd has no use for.
BD_ENVIRONMENT = ("PATH", "HOME", "XDG_CONFIG_HOME")


class Unreadable(ValueError):
    """A store bd could not list, or an answer that isn't a list of issues: `said` for whoever reads
    the board, `detail` (what bd printed, the store's path) for the owner's log only."""

    def __init__(self, said: str, detail: str = "") -> None:
        super().__init__(said)
        self.said = said
        self.detail = detail


_logged: list[str] = []  # the last reason an unreadable store was logged for


def configured(file: Path | None) -> Path | None:
    """The beads store's folder config.toml names, if any.

    Args:
        file: The settings file, or None when there is none.

    Returns:
        The folder's path, a relative one taken from the settings file's folder; None without the
        file or the key. A settings file that can't be parsed is the rest of the config's problem:
        here it means no beads store.
    """
    if file is None or not file.is_file():
        return None
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None
    named = raw.get("beads_dir")
    return file.parent / Path(str(named)).expanduser() if named else None


def listed(store: Path) -> str:
    """bd's JSON list of every issue in `store`. bd prints warnings on stderr even when it works
    (such as one about the store's git origin), so only its exit code says it failed.

    Raises:
        Unreadable: when bd can't be run, takes too long or fails, with what it printed as detail.
    """
    # RULE: bd is given only what it needs from the bridge's environment
    env = {k: os.environ[k] for k in BD_ENVIRONMENT if k in os.environ}
    try:
        done = subprocess.run(
            LIST,
            env={**env, "BEADS_DIR": str(store)},
            capture_output=True,
            text=True,
            timeout=BD_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable("bd list could not run", str(exc)) from exc
    if done.returncode != 0:
        raise Unreadable(f"bd list failed (exit {done.returncode})", (done.stderr or done.stdout).strip()[-400:])
    return done.stdout


def _issues(text: str) -> list[dict[str, Any]]:
    try:
        issues = json.loads(text)
    except json.JSONDecodeError as exc:
        raise Unreadable("bd's answer is not JSON", str(exc)) from exc
    if not isinstance(issues, list) or not all(isinstance(i, dict) for i in issues):
        raise Unreadable("bd's answer is not a list of issues", text[:80])
    return issues


def _closed_at(issue: dict[str, Any]) -> datetime | None:
    """When the issue was closed; a time without an offset is taken as UTC, as beads writes it."""
    try:
        at = datetime.fromisoformat(str(issue.get("closed_at")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def board(store: Path, now: datetime | None = None) -> dict[str, Any]:
    """What the beads store holds now: its open issues, and those closed lately, newest first.

    Args:
        store: The beads store's folder.
        now: The time "lately" is counted back from; the current time when left out.

    Returns:
        `open`, `closed` and `closed_within_hours`; or only `error`, saying why the store couldn't be
        read, for whoever shows the board to say so.
    """
    now = now or datetime.now(UTC)
    try:
        issues = _issues(listed(store))
    except Unreadable as exc:
        reason = f"{store}: {exc.said}: {exc.detail}"
        # RULE: an unreadable store is logged once until the reason changes
        if _logged != [reason]:
            log.warning("beads store %s could not be read: %s (%s)", store, exc.said, exc.detail)
            _logged[:] = [reason]
        # RULE: what bd printed goes only to the log
        return {"error": f"The beads store could not be read: {exc.said}. The bridge's log says why."}
    _logged.clear()
    open_issues: list[dict[str, Any]] = []
    closed: list[tuple[datetime, dict[str, Any]]] = []
    since = now - timedelta(hours=CLOSED_WITHIN_HOURS)
    for issue in issues:
        if issue.get("issue_type") in SKIPPED_TYPES:
            continue
        if issue.get("status") != "closed":
            open_issues.append(
                {
                    "id": issue.get("id"),
                    "title": issue.get("title"),
                    "status": issue.get("status"),
                    "labels": issue.get("labels") or [],
                    "metadata": issue.get("metadata") or {},
                }
            )
            continue
        closed_at = _closed_at(issue)
        if closed_at is not None and closed_at >= since:
            entry = {
                "id": issue.get("id"),
                "title": issue.get("title"),
                "close_reason": issue.get("close_reason") or "",
                "closed_at": issue.get("closed_at"),
            }
            closed.append((closed_at, entry))
    closed.sort(key=lambda pair: pair[0], reverse=True)
    return {
        "open": open_issues,
        "closed": [entry for _, entry in closed],
        "closed_within_hours": CLOSED_WITHIN_HOURS,
    }
