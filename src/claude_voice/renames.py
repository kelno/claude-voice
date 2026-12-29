"""Renaming a running session: the name the bridge shows, the old names that still reach it,
and, where the session runs in tmux and is idle, `/rename` typed into Claude Code itself.

Claude Code keeps a session's name in its own record. The bridge cannot change that record,
only ask Claude Code to by typing `/rename`, and only where a terminal it can type into
exists. So the bridge keeps its own name on top: shown while Claude Code still has the
old one, dropped once Claude Code has the new one or someone renames it another way.
"""

from __future__ import annotations

import secrets
import subprocess
from collections.abc import Callable, Iterable
from typing import Any

from . import tmuxing
from .session_names import STATUS, bare


def valid(name: str) -> bool:
    # RULE: a session name needs at least one visible character
    return bool(name.strip())


def apply(rows: Iterable[dict[str, Any]], names: dict[str, tuple[str, str]], aliases: dict[str, list[str]]):
    """The running sessions with the bridge's names on top. `names` maps a session id to
    (the name Claude Code had when it was renamed, the new name); `aliases` its old names.
    `deliver_to` is the name Claude Code itself still answers to, when it differs."""
    out = []
    for d in rows:
        sid = str(d.get("sessionId"))
        d = {**d, "aliases": aliases.get(sid, [])}
        was, new = names.get(sid, (None, None))
        if new and d.get("name") == was and was != new:
            d["deliver_to"], d["name"] = d.get("name"), new
        out.append(d)
    return out


def called(d: dict[str, Any], session: str, old_names: bool = False, any_case: bool = False) -> bool:
    """Whether `session` names this running session: by name or id, or with `old_names`
    by a name it had before; with `any_case`, whatever the capitals, the asterisk and a status
    in round brackets at its end, which the owner's name may carry ("Shaman* (waiting)")."""

    def same(a: Any) -> bool:
        if a is None:
            return False
        name, wanted = str(a), session
        if any_case:
            # RULE: a session is found by its name without the asterisk
            name, wanted = bare(name), bare(wanted)
            # RULE: a session is found by its name without its status
            if STATUS.sub("", name).casefold() == wanted.casefold():
                return True
        # RULE: a session name is found whatever its capitals
        return name.casefold() == wanted.casefold() if any_case else name == wanted

    if same(d.get("name")) or same(str(d.get("sessionId"))):
        return True
    # RULE: a message to an old name reaches the renamed session
    return old_names and (any(same(n) for n in d.get("aliases", [])) or same(d.get("deliver_to")))


def find(
    rows: list[dict[str, Any]], session: str, last_active: Callable[[dict[str, Any]], float] | None = None
) -> dict[str, Any] | None:
    """The session `session` names: by its id or its own name, whatever the capitals, the asterisk
    and a status, as a name said aloud comes back with the capitals the transcription chose and no
    asterisk; only then by a name it had, the same way, so another session's old name never beats a
    session's own ("Chief" finds "Chief*" before the session once called "Chief"). When several
    answer to it, the one last active (most_recent.py), by `last_active` or else by their records."""
    from . import most_recent  # the fork's own part, imported where it hooks in

    # RULE: a session's own name is found before another's old name
    for old_names in (False, True):
        found = [d for d in rows if called(d, session, old_names, any_case=True)]
        if found:
            # RULE: a name several sessions answer to reaches the one last active
            return max(found, key=last_active or most_recent.recorded)
    return None


def answers_to(d: dict[str, Any]) -> list[str]:
    """Every name a running session answers to: its own, a name it had, and Claude Code's."""
    return [str(n) for n in (*d.get("aliases", []), d.get("deliver_to"), d.get("name")) if n]


def by_name(rows: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Each name a running session answers to, and that session's id: the one called so now, before
    one that had the name."""
    rows = list(rows)
    out = {name: str(d.get("sessionId")) for d in rows for name in answers_to(d)}
    return {**out, **{str(d["name"]): str(d.get("sessionId")) for d in rows if d.get("name")}}


def names_now(d: dict[str, Any]) -> set[str]:
    """The names a running session has now: its own, with and without a status, and Claude Code's, which
    differs while a rename waits there or the session has a window. Not the names it gave up."""
    own = str(d.get("name") or "")
    # RULE: a name with a status added is still in use without it
    return {n for n in (own, STATUS.sub("", own), str(d.get("deliver_to") or "")) if n}


def taken(rows: Iterable[dict[str, Any]], but: str | None = None) -> set[str]:
    """Every name a running session has now, other than session `but`'s."""
    # RULE: a name a running session has given up is free
    return {name for d in rows if str(d.get("sessionId")) != but for name in names_now(d)}


def in_use(name: str, rows: Iterable[dict[str, Any]], but: str | None = None) -> bool:
    """Whether `name` is taken, its asterisk aside: names that differ only by it would be found as one."""
    # RULE: a name that differs only by the asterisk is in use
    return bare(name) in {bare(n) for n in taken(rows, but)}


def unique(wanted: str, taken_names: set[str]) -> str:
    """`wanted`, or with a short suffix until no name in `taken_names` has it, its asterisk aside."""
    bares = {bare(n) for n in taken_names}
    name = wanted
    while bare(name) in bares:
        name = f"{wanted}-{secrets.token_hex(2)}"
    return name


class Tmux:
    """Typing into a tmux pane, found by the process running in it."""

    def __init__(self, run: Callable[[list[str]], str] | None = None) -> None:
        self.run = run or self._run

    @staticmethod
    def _run(command: list[str]) -> str:
        return subprocess.run(command, check=True, capture_output=True, text=True, timeout=5).stdout

    def pane(self, pid: int) -> tuple[str, str] | None:
        """(tmux session, pane) where process `pid` runs, if it runs directly in a pane."""
        try:
            listing = self.run(tmuxing.argv("list-panes", "-a", "-F", "#{pane_pid} #{session_name} #{pane_id}"))
        except (OSError, subprocess.SubprocessError):
            return None
        for line in listing.splitlines():
            parts = line.split(" ")
            if len(parts) == 3 and parts[0] == str(pid):
                return parts[1], parts[2]
        return None

    def type(self, pane: str, text: str) -> None:
        self.run(tmuxing.argv("send-keys", "-t", pane, "-l", text))
        self.run(tmuxing.argv("send-keys", "-t", pane, "Enter"))

    def rename(self, old: str, new: str) -> None:
        self.run(tmuxing.argv("rename-session", "-t", f"={old}", new))
