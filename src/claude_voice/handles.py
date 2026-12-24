"""Relay handles: which relay is calling, so each keeps its own read marks and followed sessions.

The owner often has two or more voice conversations open at once, and each must hear only of its
own sessions. Nothing a call carries identifies its conversation for long: a voice call carries an
MCP session id, which the app gives up when its own session ends, and a typed chat in the Claude app
carries none (seen 2026-11-15; likely because it speaks the MCP version without sessions,
unconfirmed). So the conversation names itself, with a handle the bridge hands out (checked with the
owner, 2026-11-14).

A relay's handle is a code the bridge hands out; a Claude Code session's is its session id, and the
news shows its name. A Claude Code call the bridge can't place in a transcript yet has none, and what
it follows is filed under its session once it lands (server.py, place_later). Each handle keeps the
time it was last used and its marks, one per Claude session, by session id; what a mark holds and
means is in following.py. A handle the bridge handed out also keeps when it was handed out and
whether a relay has passed it back since. Kept in the bridge's database, so a bridge restart doesn't
drop them: the voice call runs in the Claude app's cloud and outlives it.

This is the fork's own module, kept out of upstream's server.py so merges from upstream don't meet it.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import following

if TYPE_CHECKING:  # only for its type
    from .store import Store

# The settings row holding the handles: {handle: {"used": when, "sessions": {session id: mark}}}.
SETTING = "relay_handles"
# A handle the bridge hands out: "@" and four letters of mixed case, such as "@kQzw", so no one takes
# it for a name, nor for the owner's codes (P62, F70); l, I, o and O left out, as easily misread.
LETTERS = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ"
# A handle not used for this long is dropped, with what it follows: its conversation is taken as
# gone for good, so its follows don't pile up, nor an unread reply in them keep a session from being
# stopped forever. A chat picked up later than this gets a new handle and misses what changed while
# it was away; its sessions stay readable. One rule for every handle, whether it follows something
# or not (owner, 2026-11-15; until then, a day for a handle following nothing, never otherwise).
IDLE_SECONDS = 3 * 24 * 3600
# Handles handed out this close together, none passed back yet, are taken for one relay's calls made
# at once without a handle: the first passed back takes the others over (owner, 2026-11-12). Safe
# because the owner talks to one relay at a time, so two conversations don't start within ten
# seconds of each other; two that did would merge. Within one bridge run a voice conversation's calls
# already share its handle by their MCP session id (server.py, conversation_handles), so this now
# only meets calls that came over different MCP sessions, or on both sides of a bridge restart.
MERGE_SECONDS = 10
# A handle handed out to a call that forgot or mistyped the relay's own, not passed back since, is
# folded into the relay's handle when it next passes it, within this time, if it follows only
# sessions the relay's handle already had: that keeps a new relay's first handle, on sessions of
# its own, from being swallowed (owner, 2026-11-13). Within one bridge run a voice call that leaves
# its handle out already gets its conversation's by its MCP session id, so this now covers the slip
# just after a bridge restart, when the bridge no longer knows which handle went with it. Never
# seen happen; kept for that case.
STRAY_SECONDS = 60


class Handles:
    """The relays' handles and their marks, as kept in the bridge's database."""

    def __init__(self, store: Store, clock: Callable[[], float]) -> None:
        self.store = store
        self.clock = clock
        self.all: dict[str, dict[str, Any]] = dict(store.get_setting(SETTING) or {})
        self.saved = self.snapshot()

    def marks(self, handle: str) -> dict[str, dict[str, Any]]:
        """A handle's marks, by session id; a handle not kept yet starts empty."""
        # RULE: each handle follows its own sessions
        return self.all.setdefault(handle, {"used": self.clock(), "sessions": {}})["sessions"]

    def follows(self, handle: str) -> list[str]:
        """The sessions a handle follows, by name."""
        return [
            str(m.get("name") or sid)
            for sid, m in self.all[handle]["sessions"].items()
            if following.stance(m) == "followed"
        ]

    def in_use(self) -> list[dict[str, Any]]:
        """The relays' handles, with what each follows; not Claude Code sessions', which no relay
        takes back."""
        return [{"handle": h, "follows": self.follows(h)} for h, r in self.all.items() if not r.get("session")]

    def session(self, sid: str, name: str) -> None:
        """Note that the Claude Code session `sid`, called `name` now, used its handle now."""
        self.touch(sid)
        self.all[sid].update(session=True, name=name)

    def label(self, handle: str) -> str:
        """How the news names a handle: a Claude Code session's name as it is now, else the handle."""
        return str(self.all.get(handle, {}).get("name") or handle)

    def find(self, given: str) -> str | None:
        """The handle kept that `given` names, whatever its capitals; None for one not kept, since
        a typo would otherwise quietly start an empty list."""
        # RULE: a handle not in use counts as none
        return next((h for h in self.all if h.casefold() == given.casefold()), None)

    def touch(self, handle: str) -> None:
        """Note that a relay used `handle` now."""
        self.all.setdefault(handle, {"used": 0, "sessions": {}})["used"] = self.clock()

    def drop_idle(self, keep: str | None = None) -> None:
        """Drop the handles unused for three days, but `keep`, the caller's."""
        now = self.clock()
        for h in list(self.all):
            # RULE: any handle unused for three days is dropped
            if h != keep and now - self.all[h].get("used", 0) > IDLE_SECONDS:
                del self.all[h]

    def snapshot(self) -> str:
        """The handles as kept, to tell whether they changed since the last save."""
        return json.dumps(self.all, sort_keys=True)

    def save(self) -> None:
        self.store.set_setting(SETTING, self.all)
        self.saved = self.snapshot()

    def save_if_changed(self) -> None:
        """Save the handles if anything changed since the last save, whatever changed them: a
        relay's last use and a dropped handle are kept over a restart too."""
        # RULE: a change to the handles is kept whatever made it
        if self.snapshot() != self.saved:
            self.save()

    def hand_out(self) -> str:
        """A new handle, kept from now on, that no relay has passed back yet."""
        while True:
            # RULE: a handle looks like a code, not a name
            handle = "@" + "".join(secrets.choice(LETTERS) for _ in range(4))
            mixed = handle != handle.lower() and handle != handle.upper()
            if mixed and not any(h.casefold() == handle.casefold() for h in self.all):
                break
        now = self.clock()
        self.all[handle] = {"used": now, "sessions": {}, "handed_out": now, "claimed": False}
        return handle

    def merge_batch(self, handle: str) -> list[str]:
        """Fold into `handle` the handles handed out with it that no one has passed back: calls a
        relay made at once without one, each given its own. Returns what they followed."""
        own, now = self.all[handle], self.clock()
        if own.get("handed_out") is not None:
            own["claimed"] = True
        merged = []
        for other in [h for h in self.all if h != handle]:
            theirs = self.all[other]
            if theirs.get("claimed") is not False:
                continue
            # RULE: handles handed out at the same moment merge on first use
            batch = own.get("handed_out") is not None and abs(theirs["handed_out"] - own["handed_out"]) <= MERGE_SECONDS
            # A relay that forgot or mistyped its handle wrote to a session it already had: a new
            # relay's first handle, on sessions this one never touched, is left alone, even while
            # another relay's waits call every half minute.
            followed = [sid for sid, m in theirs["sessions"].items() if following.stance(m) == "followed"]
            # RULE: a stray handle folds into the next handle passed that already had its sessions
            stray = now - theirs["handed_out"] <= STRAY_SECONDS and bool(followed)
            stray = stray and all(sid in own["sessions"] for sid in followed)
            if batch or stray:
                merged += self.follows(other)
                for sid, mark in theirs["sessions"].items():
                    if following.stance(own["sessions"].get(sid, {})) != "followed":
                        own["sessions"][sid] = mark
                del self.all[other]
        return merged
