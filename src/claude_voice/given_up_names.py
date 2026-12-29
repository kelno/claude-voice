"""A name a session has given up goes to the next session that takes it (fork feature).

A renamed session still answers to the names it had (renames.py, the store's old_names), until another
session takes one, by a rename or a start. From then on the name means the new holder only, running or
not: the old session no longer answers to it, or a message for the new one, while that one is down,
would reach the old, as would what the bridge's start tells or wakes by name (wake_at_start.py).

The fork's own; it lives apart from upstream's files so a merge from upstream doesn't meet it there.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import session_names

if TYPE_CHECKING:
    from .store import Store


def take(store: Store, sid: str, name: str) -> None:
    """Session `sid` is called `name` now, so no other session answers to it as a name it had, whatever
    its capitals and asterisk, as names are looked up (renames.find)."""
    wanted = session_names.bare(name).casefold()
    gone = [
        old
        for holder, names in store.old_names().items()
        if holder != sid
        for old in names
        if session_names.bare(old).casefold() == wanted
    ]
    with store.db:
        # RULE: a session no longer answers to an old name another session has taken
        store.db.executemany("DELETE FROM old_names WHERE name = ?", [(old,) for old in gone])
