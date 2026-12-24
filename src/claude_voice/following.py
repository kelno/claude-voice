"""Where a session stands for the relay: at rest or working, and, for one it follows, whether its
reply has come and been read.

Each relay keeps one mark per session it has read or follows (by handle: handles.py). A mark holds:
- `seen`: the last turn the relay has read;
- `sent`: while the relay follows the session, the turn after which it expects a finished turn (its
  message, its question, or a hand-off), with `probe`, the first words of its own message, and
  `replied`, whether that turn was seen to end; also `since` (when following started), `told`
  (whether a pause on a permission prompt was said), `state` and `last` (how it stood at the last
  call, and its latest message) and `silent_since` (whether its message had landed, and when it was
  first seen at rest so, with no reply);
- `then` and `then_probe`: a message sent while an earlier reply was still unread, followed once that
  reply is read;
- `quiet`: once a followed reply is read, when the quiet follow started or last saw something new;
- `name` and `cwd`: to name the session and read its conversation once it has ended.

This is the fork's own module, kept out of upstream's server.py so merges from upstream don't meet it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

# A session whose turn has ended while a task it started runs on in the background: the task's
# completion note will start another turn, so it is not at rest (owner, 2026-11-12, ledger F58).
BACKGROUND = "turn ended, background task still running"
PERMISSION_PROMPT = "waiting on a permission prompt"
ASKING = "waiting for an answer"
# The states in which a session's turn has ended: at rest, or asking its user something.
TURN_ENDED = ("idle", ASKING)

Stance = Literal["followed", "quiet", "read"]
Where = Literal["unread", "read", "waiting", "silent", "working"]
# How long a followed session rests with nothing written after the relay's message before its turn
# is taken to have ended without a reply: Claude Code can list it idle a moment before it writes its
# last words, and longer before a message still on its way is taken in (a session just resumed).
SILENT_SECONDS = 3.0
SILENT_UNLANDED_SECONDS = 15.0


def session_state(d: dict[str, Any] | None, background_running: Callable[[dict[str, Any]], bool]) -> str:
    """Where a running session stands, as the relay is told it: "ended" (not running), "idle" (at
    rest), BACKGROUND, PERMISSION_PROMPT, ASKING or "busy". `d` is Claude Code's listing of the
    session; `background_running` says whether a turn ended with a background task still running."""
    if d is None:
        return "ended"
    if d.get("status") == "waiting":
        return PERMISSION_PROMPT if d.get("waitingFor") == "permission prompt" else ASKING
    # Both: the desktop app reports such a session as idle, and only a background session says "shell".
    if d.get("status") in ("idle", "shell") and background_running(d):
        # RULE: a session with a background task still running is not at rest
        return BACKGROUND
    return "idle" if d.get("status") == "idle" else "busy"


def stance(mark: dict[str, Any]) -> Stance:
    """How the relay holds a session: "followed" (a finished turn is expected), "quiet" (its reply
    was read; only a new turn is news) or "read" (only a read mark)."""
    if mark.get("sent") is not None:
        return "followed"
    return "quiet" if mark.get("quiet") is not None else "read"


def sent_by_someone(turn: dict[str, Any]) -> bool:
    """Whether a turn is a message to the session, not one Claude Code writes itself in the middle of
    its work: a background task's completion note, or the summary of a compaction."""
    # RULE: a compaction's summary is not a later message
    return turn["role"] == "user" and turn.get("origin") not in ("task-notification", "compaction")


def own_message(turns: list[dict[str, Any]], mark: dict[str, Any]) -> int | None:
    """Where the relay's own message landed after the turn it was sent at, or None: not yet, or
    not as a turn (a message to a busy session can come in a form that isn't one)."""
    probe = mark.get("probe")
    if not probe:
        return None
    # RULE: a message the owner typed is never taken for the relay's own
    relayed = [i for i, t in enumerate(turns) if t.get("origin") in ("peer", "channel")]
    return next((i for i in relayed if i > mark["sent"] and probe in turns[i]["text"]), None)


def follow_state(
    turns: list[dict[str, Any]], mark: dict[str, Any], state: str, now: float, rests_since: float | None = 0.0
) -> tuple[Where, str | None]:
    """Where a followed, running session stands, from its turns and its state: "unread" (its turn
    ended, not read yet), "read" (read: following it is over), "waiting" (paused mid-turn on a
    permission prompt, or on a question it asked its user before writing anything), "silent" (its turn
    ended with nothing written, as when it was interrupted) or "working"; and its latest message
    since the relay's, if any. Notes in the mark once the reply is seen to have ended, and since
    when the session has rested without one (`now`, in seconds). `rests_since` is when it last changed
    by its own records, which the relay's looks may have missed; None when it is about to go on."""
    # A message to a busy session reaches it at its next tool call, as no turn of its own, or, when
    # the turn ends first, starts the next one: what comes before it then is the end of that turn,
    # not a reply to it.
    # RULE: a follow waits for its own message to land
    landed = own_message(turns, mark)
    start = mark["sent"] if landed is None else landed
    answer = [i for i, t in enumerate(turns) if t["role"] == "assistant" and i > start]
    # Its turn has ended once it rests, or asks its user something (not mid-turn on a
    # prompt), or once a later message came in after its reply.
    # RULE: a background task's completion note is not a later message
    ended = state in TURN_ENDED or any(sent_by_someone(t) and answer and i > answer[0] for i, t in enumerate(turns))
    mark["replied"] = mark["replied"] or (bool(answer) and ended)
    last = turns[answer[-1]]["text"] if answer else None
    if mark["replied"]:
        return ("unread" if any(i > mark["seen"] for i in answer) else "read"), last
    # RULE: a session that asks its user before it wrote anything is paused on the owner
    if state in (PERMISSION_PROMPT, ASKING):
        return "waiting", last
    # RULE: a session the bridge is about to have go on is not said to have ended silent
    if state != "idle" or rests_since is None:
        mark.pop("silent_since", None)
        return "working", last
    # Counted afresh once the message lands, since that starts a turn Claude Code may list a moment later.
    if (mark.get("silent_since") or [None])[0] != (landed is not None):
        mark["silent_since"] = [landed is not None, now]
    # RULE: a turn worked between two looks is not taken for a rest
    rested = now - max(mark["silent_since"][1], rests_since)
    # RULE: a turn that ended with nothing written is no longer waited for
    if rested >= (SILENT_UNLANDED_SECONDS if landed is None else SILENT_SECONDS):
        return "silent", last
    return "working", last


def read_from(turns: list[dict[str, Any]], mark: dict[str, Any]) -> int:
    """Where a followed session's unread turns start: after the relay's last send, unless the turn
    the relay last read ran on until that send: the rest of it is unread too, and was skipped (ledger
    F250). Once another message came in between, the owner's at the PC or another relay's, what
    followed isn't the relay's to read."""
    sent, seen = mark["sent"], mark["seen"]
    if sent is None or sent <= seen:
        return seen
    cut = any(t["role"] == "user" and t.get("origin") != "compaction" and seen < i <= sent for i, t in enumerate(turns))
    # RULE: a reply written between the relay's last read and its next send is read too
    between = not cut and any(t["role"] == "assistant" and seen < i <= sent for i, t in enumerate(turns))
    return seen if between else sent


def unread_reply(turns: list[dict[str, Any]], mark: dict[str, Any]) -> bool:
    """Whether the session wrote anything after the relay's message that the relay hasn't read."""
    return any(t["role"] == "assistant" and i > max(mark["sent"], mark["seen"]) for i, t in enumerate(turns))


def quiet_new_turn(turns: list[dict[str, Any]], mark: dict[str, Any], state: str) -> dict[str, Any] | None:
    """The message that started a quietly followed session's new finished turn the relay hasn't
    read ({} when none is found), or None: nothing new, or a turn still running."""
    unread = [i for i, t in enumerate(turns) if t["role"] == "assistant" and i > mark["seen"]]
    if not unread or state not in TURN_ENDED:
        return None
    started = (t for t in reversed(turns[: unread[0]]) if t["role"] == "user" and t.get("origin") != "compaction")
    return next(started, {})
