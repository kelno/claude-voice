"""The rules for a session's name: its length, the asterisk that marks it as the owner's, the status it may
end with, and what an agent may change in it without the owner's say.

Finding a session by a name, and the names a rename leaves behind, are in renames.py.

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

import re
from typing import Any

LONGEST = 64
# Anywhere in a name, marks it as the owner's, in the name Claude Code and the app show, so the
# owner sees which names are protected (owner, 2026-11-26). Claude Code's own record can't tell:
# it records a title given at launch as chosen by someone, as it does a name the owner gave.
MARK = "*"


def clean(name: str) -> str:
    """A session name on one line: control characters become spaces, runs of spaces one, at most
    LONGEST characters. The fork takes any visible text, as a start does: upstream's narrower names
    were for typing into tmux, which the fork never does."""
    return shortened(" ".join("".join(" " if not ch.isprintable() else ch for ch in name).split()))


def shortened(name: str, longest: int = LONGEST) -> str:
    """`name` within `longest` characters, its asterisk kept: a name cut short stays the owner's."""
    cut = name[:longest].strip()
    # RULE: a name cut short keeps its asterisk
    if is_marked(name) and not is_marked(cut):
        cut = cut[: longest - len(MARK)].rstrip() + MARK
    return cut


def is_marked(name: str) -> bool:
    """Whether a name holds the asterisk that marks it as the owner's."""
    # RULE: an asterisk anywhere makes a name the owner's
    return MARK in name


def bare(name: str) -> str:
    """A name without its asterisks: said aloud, a name comes back without them."""
    return " ".join(name.replace(MARK, "").split())


def owners(d: dict[str, Any]) -> bool:
    """Whether this running session's name is the owner's: whether it holds the asterisk."""
    return is_marked(str(d.get("name") or ""))


def refused(old: str, new: str) -> str | None:
    """Why an agent, without the owner's say (owner_chose), may not change a session's name from
    `old` to `new`, at a rename, a start (`old` empty) or a resume: "asterisk" when it would give the
    name an asterisk, "owners" when `old` is the owner's; None when it may."""
    if new == old:
        return None
    # RULE: only the owner gives a session name an asterisk
    if is_marked(new) and not is_marked(old):
        return "asterisk"
    # RULE: an agent cannot rename a session the owner named
    if is_marked(old) and not (is_marked(new) and only_status(old, new)):
        return "owners"
    return None


# A status in round brackets at the end of a name, such as " (waiting)".
STATUS = re.compile(r"\s+\([^()]*\)$")


def only_status(old: str, new: str) -> bool:
    """Whether `new` is `old` with a status in round brackets added at its end, or `old` with one
    dropped: the one change an agent may make to a name the owner chose, so a session can show its
    state on it (owner, 2026-11-17). Replacing part of the name, brackets included, isn't one."""

    def drop(name: str) -> str | None:
        found = STATUS.search(name)
        return name[: found.start()] if found else None

    # RULE: an agent may add and drop a status after a name the owner chose
    return drop(new) == old or drop(old) == new
