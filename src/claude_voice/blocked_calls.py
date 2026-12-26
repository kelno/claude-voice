"""A background session's permission prompt, sent back to the session to ask the owner (fork feature, ADR-CV-115).

A background session has no screen. When Claude Code would ask a person for permission there, the
owner's own Claude Code settings run the phone hook (`PermissionRequest`), which hands the prompt to
the bridge over a Unix socket only the owner can open. The bridge answers it at once, so no session
waits on a box:

- It refuses the call. The refusal gives Claude Code's reason, read from the session's screen
  (prompt_screen.py), and tells the session to ask the owner with `confirm_ask`, giving a summary and
  the reference of the refused call (`blocked_call`). The bridge took the call from Claude Code's own
  prompt, so what the owner can open on the confirmation page is the call that will run, which the
  session never retypes.
- Once the owner has confirmed that request with their passkey, the same call, made again from the
  same folder, passes once: the hook hands Claude Code `allow`.
- A call Claude Code takes from no hook (PERSON_ONLY) is left to Claude Code's own box, which the
  owner answers in the session itself.

Windows has no such socket, so a bridge there decides nothing. A prompt in any other session, in a
window or the desktop app, isn't the bridge's either, and its box shows as before.

The fork's own; upstream's api.py and phone_hook.py only hook it in.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from . import confirm

log = logging.getLogger("claude_voice.blocked_calls")

OFFER_SECONDS = 15 * 60  # how long a refused call can be put to the owner
SETTLING = 5.0  # seconds Claude Code gets to take a yes before its prompt counts as left standing
HOOK_SECONDS = 3.0  # by when a refusal goes out, reason or not: the hook gives up on the bridge after 5 s
MAX_CALL = 20_000  # characters of a call the page will show; a longer one is a mistake or an attack
MAX_FOLDER = 260  # Windows' own limit on a path, so a real folder always fits
SHELLS = {"Bash", "PowerShell"}  # tools whose input is a command and the model's description of it

# Calls Claude Code takes from no hook: its own box is the user's answer, and it ignores a hook's
# allow (seen 2026-12-20, Claude Code 2.1.346, deleting a claude.ai artifact). The bridge learns
# none by itself (`Calls.left_standing`).
PERSON_ONLY = frozenset({"mcp__claude-artifacts__delete_artifact"})

# Characters that can make a call read otherwise than it runs (the reviews of 2026-12-06 and
# 2026-12-07): control characters other than a line break or a tab, format characters such as a
# right-to-left override, the Unicode line and paragraph separators, spaces other than the plain
# one (a no-break space reads as two words where the shell sees one), combining marks on anything
# but a letter (an overlay on `>` reads as another sign where the shell sees a redirect), and
# letters that print as nothing.
HIDING = {"Cc", "Cf", "Zl", "Zp", "Zs", "Mn", "Mc", "Me", "Cs", "Co", "Cn"}
BLANK = frozenset(map(chr, (0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800)))

#: What a session is told of a refused call it can put to the owner. The hook hands it to Claude
#: Code as the refusal's message, so it is all the session knows of what to do next.
BLOCKED = (
    "Not run. {earlier}Claude Code asks a person before this call, and in a background session, where no person sees"
    " its prompt, the claude-voice bridge refuses the call at once. Don't get the same thing done another way, such as"
    " with another tool or program, or in smaller calls. {why} To get the owner's OK for this call, call the bridge's"
    ' confirm_ask with a summary that says exactly what it does, and blocked_call "{ref}", then pass'
    " on its tell_the_relay line as it says. Once confirm_check says the request is confirmed, make this call again"
    " within {minutes} minutes of the confirmation: the same tool with the same arguments (a shell call's description"
    " aside), from the same folder. The bridge then lets it through, once."
)
#: Why Claude Code asks, so that a session can tell the way it wrote a call from what the call does.
REASON = 'Claude Code\'s reason for asking, in its own words: "{reason}".'
#: The whole reason Claude Code gives when only its reading of the command was in doubt (2.1.347). Joined to
#: another reason, cut short or worded anew, it is another text, and the call goes to the owner.
UNREAD = (
    "Claude Code can't be sure it read this command the way the shell will, so it can't rule out a dangerous"
    " removal. Read the command, and don't go ahead if you can't tell what it does."
)
#: The reasons Claude Code gives when it couldn't tell what a command does or would remove (2.1.347, each seen
#: in a real box). A place it calls dangerous, such as a critical path or a drive, is none of them, and neither
#: is one of these joined to another reason.
UNCLEAR = tuple(
    map(
        re.compile,
        (
            re.escape(UNREAD),
            "Dangerous rm(dir)? operation not ruled out \N{EM DASH} the shell may read this command differently"
            " than it was parsed",
            # known by its kind, since the advice in the brackets changes with the command; outside the quoted
            # command, no word of another kind of reason
            r"Dangerous rm(dir)? operation on possibly-empty variable path: (?:(?!critical|Dangerous)[^()`])+"
            r" in `[^`]+` \((?:(?!critical|Dangerous)[^()`])+\)",
            r"Dangerous rm(dir)? operation on '[^']+': Claude Code can't follow the directory changes in this command,"
            r" so it can't tell what that would remove",
        ),
    )
)
#: The setting that names the places where nothing is changed without the owner, as absolute paths, such as
#: "/snapshots, /boot". With it set, a session may write any other unclear work with files out by itself.
PLACES_SETTING = "CLAUDE_VOICE_PROTECTED_PLACES"
FREELY = (
    " There is one exception, by the owner's rule: Claude Code only couldn't tell what this command does or would"
    " remove. So if all it does is work with files on this PC, such as deleting some or running the repo's tests, and"
    " it changes nothing in these places: {places}, you may do the same without the owner, with the same programs."
    " Find out the real paths first, links followed, check that they are the ones you mean, and write them out in"
    " full, in more than one call if you need to. What the programs it runs do counts too. Anything else goes to the"
    " owner."
)
#: What a session may do by itself after UNREAD alone, when no such places are set. It says what is allowed, not
#: what isn't, since no list holds all that a call can reach: a push, a mail, another machine.
PLAINLY = (
    " There is one exception: if this call deletes nothing, by rm or any other means, and only reads on this PC or"
    " writes only this work's own files there, such as a run of the repo's tests, which may clean up after"
    " themselves, you may run the same program with the same arguments written out literally, without the owner. What"
    " the programs it runs do counts too. Anything else goes to the owner, and so does a call you have any doubt"
    " about."
)
NO_REASON = "Claude Code gave no reason the bridge could read, so what made it ask isn't known."
#: What a refusal says first of the request that already asked about this call, by what came of it.
EARLIER = {
    "passed": "The owner's confirmation of request {code} let this call through once already, and only once. ",
    "late": (
        "The owner confirmed request {code} for this call more than {minutes} minutes ago, too long ago to let it"
        " through. "
    ),
    "declined": "The owner declined request {code} for this call, so ask again only if they tell you to. ",
    "expired": "Request {code} for this call ended with no answer from the owner. ",
}
#: What a refusal says first when the session holds a confirmation for another call than this one.
ANOTHER = (
    "This is not the call request {code} confirmed, which is {tool}: {call} in the folder {folder}. Only that call"
    " passes, with the same arguments and from that folder. "
)
WAITING = (
    "Not run. This call is the one request {code} asks the owner about, and they haven't confirmed it yet. Check it"
    " with the bridge's confirm_check, and make this call again once it says confirmed."
)
DISGUISED = (
    "Not run. Claude Code asks a person before this call, and the claude-voice bridge can't put it to the owner: the"
    " folder it runs in can't be shown as it is (a control or format character in its name, a space other than the"
    f" plain one, a combining mark), or the call is over {MAX_CALL} characters. Make the call from a folder with a"
    " plain name, or in smaller calls."
)
#: What a session is told when it asks again about a call one of its requests already covers.
ASKED = "Request {code} already asks the owner about this call, so wait for it: check it with confirm_check."
CONFIRMED = "The owner confirmed request {code} for this call, so make the call again now: it passes."
#: What the news says of a prompt left to Claude Code's own box, after "waiting on a permission prompt".
OWN_BOX = (
    "which Claude Code takes only from the owner in the session itself, so they answer it there, in the Claude app"
    " or at the PC"
)
#: What the news says of a prompt Claude Code still shows after the bridge let its call through.
LEFT_STANDING = (
    "which Claude Code still shows after the owner's confirmation let it through, so they answer it in the session"
    " itself, in the Claude app or at the PC"
)
UNKNOWN_REF = (
    'There is no refused call "{ref}" of yours to ask about: the reference is another session\'s, older than'
    " {minutes} minutes, or from before the bridge restarted. Make the call again, and ask with the reference its"
    " refusal gives."
)


def hiding(text: str) -> list[bool]:
    """For each character of `text`, whether it can hide or reorder what the owner reads. A combining
    mark is an accent on a letter and an overlay on anything else, so it counts unless it follows a
    letter, whether the text came composed or not."""
    out, lettered = [], False
    for c in text:
        kind = unicodedata.category(c)
        mark = kind in ("Mn", "Mc")
        out.append(c not in " \n\t" and (kind in HIDING or c in BLANK) and not (mark and lettered))
        lettered = kind.startswith("L") or (mark and lettered)
    return out


def plain(text: str) -> bool:
    """Whether `text` reads as it is: no character in it can hide or reorder what the owner sees."""
    return not any(hiding(text))


def shown(text: str) -> str:
    """`text` as the owner reads it whole: each character that could hide or reorder it written as
    its code, which can do neither. Refusing such a call instead left no way through for ordinary
    typography in what a call writes: a no-break space, an emoji's variation selector (the review of
    2026-12-20). How many were written so goes with the text wherever it is given (`Offer.codes`),
    since a code reads the same as those six characters typed."""

    def as_code(c: str) -> str:
        return f"\\u{ord(c):04x}" if ord(c) < 0x10000 else f"\\U{ord(c):08x}"

    # RULE: a character that could hide what a call does is shown as its code
    return "".join(as_code(c) if hides else c for c, hides in zip(text, hiding(text), strict=True))


def folder_ok(cwd: str) -> bool:
    """Whether the folder a call runs in can be shown as it is. Claude Code always sends one, and a
    real folder never holds a line break or a tab."""
    return 0 < len(cwd) <= MAX_FOLDER and "\n" not in cwd and "\t" not in cwd and plain(cwd)


def what_runs(tool: str, tool_input: Any) -> Any:
    """A call's input without what doesn't change what runs: a shell command's description, which is
    the model's own account of the call and may differ from one try to the next."""
    if tool in SHELLS and isinstance(tool_input, dict):
        return {k: v for k, v in tool_input.items() if k != "description"}
    return tool_input


def call_text(tool: str, tool_input: Any) -> str:
    """The call as the owner reads it: a shell command alone as it stands, anything else as the
    tool's name and its input."""
    fields = what_runs(tool, tool_input)
    # A field such as dangerouslyDisableSandbox changes what runs, so the owner sees it.
    # RULE: a blocked call shows every field that changes what runs
    alone = tool in SHELLS and isinstance(fields, dict) and set(fields) == {"command"}
    if alone and isinstance(fields["command"], str):
        return str(fields["command"])
    return f"{tool} {json.dumps(fields, ensure_ascii=False)}"


def call_key(tool: str, tool_input: Any, cwd: str) -> str:
    """What makes two calls the same call: the tool, what runs, and the folder it runs in, since
    `rm -rf .` is another call in another folder."""
    exact = {"tool": tool, "input": what_runs(tool, tool_input), "cwd": cwd}
    # In ASCII, so a lone surrogate, which JSON can carry and UTF-8 can't, still has a key.
    return hashlib.sha256(json.dumps(exact, sort_keys=True).encode()).hexdigest()


def in_the_background(rows: list[dict[str, Any]], session_id: str) -> bool:
    """Whether Claude Code lists `session_id` as a background session, with no screen of its own."""
    row = next((r for r in rows if str(r.get("sessionId")) == session_id), None)
    return row is not None and row.get("kind") == "bg"


def asking(rows: list[dict[str, Any]], session_id: str) -> bool:
    """Whether Claude Code's own live record of `session_id` shows it waiting on a permission prompt.
    It already does when the hook starts (seen 2026-12-07), so a real prompt always passes; a prompt
    forged with the bridge's token for a session that asks nothing doesn't."""
    row = next((r for r in rows if str(r.get("sessionId")) == session_id), {})
    return row.get("status") == "waiting" and row.get("waitingFor") == "permission prompt"


def asked_at(rows: list[dict[str, Any]], session_id: str) -> float:
    """When Claude Code last wrote its live record of `session_id`, in its milliseconds. Each new
    permission prompt writes it, so two prompts with the same time are one prompt of Claude Code's."""
    row = next((r for r in rows if str(r.get("sessionId")) == session_id), {})
    value = row.get("statusUpdatedAt")
    return float(value) if isinstance(value, int | float) else 0.0


@dataclass(frozen=True)
class Offer:
    """A refused call its session can put to the owner."""

    session: str
    tool: str  # shown beside the call, which alone doesn't always say which tool runs it
    key: str  # call_key: what the call made again must match
    call: str  # shown(call_text): what the owner reads
    codes: int  # how many of the call's characters are written as their code there
    cwd: str
    at: float


def deny(reason: str) -> dict[str, Any]:
    return {"decision": "deny", "reason": reason}


def protected(setting: str) -> str:
    """The places PLACES_SETTING names, or none when it names anything but absolute paths: with places
    set, a session may do more by itself, so a value that protects nothing must not count as set."""
    places = [place.strip() for place in setting.split(",")]
    # RULE: a setting that names anything but absolute paths frees nothing
    if all(place.startswith("/") for place in places):
        return ", ".join(places)
    if setting.strip():
        log.warning("%s isn't a comma-separated list of absolute paths, so it is ignored", PLACES_SETTING)
    return ""


class Calls:
    """The calls refused in background sessions, and what the owner's confirmation lets through."""

    def __init__(
        self,
        confirmations: confirm.Confirmations,
        live: Callable[[], list[dict[str, Any]]],
        clock: Callable[[], float],
        reason: Callable[[str, str], str | None],
        places: str = "",
    ) -> None:
        self.confirmations, self.live, self.clock = confirmations, live, clock
        self.reason = reason  # why Claude Code asks about a shell call in a job, as its screen says
        self.places = protected(places)  # where nothing is changed without the owner
        self.offers: dict[str, Offer] = {}  # by reference; in memory, so a restart asks for the call again
        # Per session, the prompt of Claude Code's the bridge last answered yes: its asked_at, when,
        # the tool and the call as the owner read it.
        self.passed: dict[str, tuple[float, float, str, str]] = {}
        self.own_box: dict[str, float] = {}  # per session, asked_at of the last prompt left to Claude Code's box
        self.answered: dict[
            str, tuple[float, float]
        ] = {}  # per session, asked_at of the last prompt answered, and when

    async def decide(self, prompt: dict[str, Any]) -> dict[str, Any] | None:
        """The hook's answer to an approval from a background session, at once: allow for a call the
        owner confirmed, else a refusal that says how to ask them. None when the prompt isn't the
        bridge's to answer, so its box shows as it always did."""
        if prompt.get("kind") != "approval":
            return None
        pid, session = prompt.get("id"), str(prompt.get("session") or "")
        # There the hook reaches the bridge over 127.0.0.1, so whatever held the port while the bridge
        # wasn't on it could answer the hook itself, an allow included (the review of 2026-12-18).
        # RULE: a bridge on windows answers no prompt
        if sys.platform == "win32":
            log.info("prompt %s for %s not answered: no owner-only way to the bridge here", pid, session)
            return None
        began = asyncio.get_running_loop().time()
        # RULE: a prompt's session is looked up off the event loop
        rows = await asyncio.to_thread(self.live)
        # RULE: only a session claude code lists in the background has its prompt answered
        if not in_the_background(rows, session):
            return None
        # RULE: a prompt is answered only while claude code itself shows one in its session
        if not asking(rows, session):
            log.info("prompt %s for %s not answered: Claude Code shows no permission prompt there", pid, session)
            return None
        tool, raw, cwd = str(prompt.get("tool") or ""), prompt.get("raw_input"), str(prompt.get("cwd") or "")
        since = asked_at(rows, session)
        # RULE: a call claude code takes from no hook is left to its own box
        if tool in PERSON_ONLY:
            self.own_box[session] = since
            log.info("prompt %s for %s left to Claude Code's box: %s is the owner's there", pid, session, tool)
            return None
        whole = call_text(tool, raw)
        text = shown(whole)
        # From here on the bridge answers, and Claude Code's record shows the prompt until it has the answer.
        self.answered[session] = (since, self.clock())
        # RULE: a call that can't be shown as it runs is refused with why
        if len(text) > MAX_CALL or not folder_ok(cwd):
            log.info("prompt %s for %s refused: its call or folder can't be shown as it runs", pid, session)
            return deny(DISGUISED)
        key = call_key(tool, raw, cwd)
        req = self.confirmations.for_call(session, key)
        state = self.confirmations.state(req) if req else ""
        # RULE: a confirmed call passes once
        if req and state == "confirmed" and self.confirmations.pass_call(req, confirm.PASS_SECONDS):
            self.passed[session] = (since, self.clock(), tool, text)
            log.info("prompt %s for %s allowed: the owner confirmed its call as %s", pid, session, req["code"])
            return {"decision": "allow"}
        # RULE: a call whose request still waits is told to wait for it
        if req and state == "pending":
            return deny(WAITING.format(code=req["code"]))
        minutes = confirm.PASS_SECONDS // 60
        earlier = self._earlier(session, req, state, minutes)
        ref = self._offer(Offer(session, shown(tool), key, text, sum(hiding(whole)), cwd, self.clock()))
        reason = await self._reason(rows, session, tool, raw, began + HOOK_SECONDS)
        # The look took a moment, in which a later prompt may have been answered.
        self.answered[session] = max(self.answered[session], (since, self.clock()))
        # The reason can quote the call, which may hold a secret, so the log only says whether there was one.
        log.info(
            "prompt %s for %s refused: it can ask the owner with blocked_call %s; Claude Code's reason %s",
            pid,
            session,
            ref,
            "read" if reason else "not read",
        )
        # RULE: a refusal carries claude code's reason or says there is none
        why = REASON.format(reason=reason) if reason else NO_REASON
        # RULE: an unclear command may be written out without the owner only where places to protect are set
        if self.places and reason and any(unclear.fullmatch(reason) for unclear in UNCLEAR):
            why += FREELY.format(places=self.places)
        # RULE: only a command claude code couldn't read may be written out without the owner
        elif reason == UNREAD:
            why += PLAINLY
        # RULE: a background session's blocked call is refused with how to ask the owner
        return deny(BLOCKED.format(earlier=earlier, why=why, ref=ref, minutes=minutes))

    async def _reason(self, rows: list[dict[str, Any]], session: str, tool: str, raw: Any, until: float) -> str | None:
        """Why Claude Code asks about a shell call, in its own words, as data on one line. A look that
        fails or takes too long says nothing: a hook that gives up refuses nothing, and leaves Claude
        Code's box standing where nobody sees it."""
        job = next((r.get("jobId") for r in rows if str(r.get("sessionId")) == session), None)
        command = raw.get("command") if tool in SHELLS and isinstance(raw, dict) else None
        if not job or not isinstance(command, str):
            return None
        try:
            # RULE: a refusal goes out in time whatever keeps its reason
            async with asyncio.timeout_at(until):
                # RULE: a refusal's reason is read off the event loop
                said = await asyncio.to_thread(self.reason, str(job), command)
        except TimeoutError:
            log.info("the reason of the prompt in %s wasn't read in time", session)
            return None
        except Exception:
            log.exception("the reason of the prompt in %s couldn't be read", session)
            return None
        # RULE: a reason can't close the quotes it is given in
        return shown(said or "").replace('"', "'")

    def _earlier(self, session: str, req: dict[str, Any] | None, state: str, minutes: int) -> str:
        """What a refusal says first, so that a session holding "confirmed" or an earlier answer knows
        why this call is refused all the same, and doesn't just ask the owner again."""
        # RULE: a call refused after its request was answered is told what came of the request
        if req:
            came = (
                ("passed" if req["payload"].get("passed_at") is not None else "late") if state == "confirmed" else state
            )
            return EARLIER[came].format(code=req["code"], minutes=minutes)
        other = self.confirmations.passable(session, confirm.PASS_SECONDS)
        # RULE: a call that is not the confirmed one is told which call was confirmed
        if other:
            kept = other["payload"]
            return ANOTHER.format(code=other["code"], tool=kept.get("tool"), call=kept["call"], folder=kept.get("cwd"))
        return ""

    def _offer(self, new: Offer) -> str:
        """The reference of a refused call, the same one while the session makes that call again."""
        self.offers = {r: o for r, o in self.offers.items() if new.at - o.at <= OFFER_SECONDS}
        for ref, offer in self.offers.items():
            if offer.session == new.session and offer.key == new.key:
                # RULE: a reference given again lasts from then
                self.offers[ref] = replace(offer, at=new.at)
                return ref
        ref = ""
        while not ref or ref in self.offers:
            ref = "".join(secrets.choice(confirm.CODE_LETTERS) for _ in range(6))
        self.offers[ref] = new
        return ref

    def at_work(self, row: dict[str, Any]) -> dict[str, Any]:
        """Claude Code's live record `row` as everything but this module reads it. While the hook runs,
        the record shows the session waiting on a permission prompt, and it still does for a moment
        after the bridge's answer; a wait or the news reading it then would send the owner to a prompt
        that isn't there. So for SETTLING seconds after the bridge answered that very prompt, the
        session reads as at work. Past that, a record still showing it is a box that really stands."""
        session = str(row.get("sessionId"))
        since = asked_at([row], session) if in_the_background([row], session) and asking([row], session) else 0.0
        # One left to Claude Code's own box is a real wait, whatever else was answered meanwhile.
        if since <= 0 or since == self.own_box.get(session) or sys.platform == "win32":
            return row
        answered, at = self.answered.get(session, (0.0, 0.0))
        # The record shows the prompt from before the hook starts, so a prompt Claude Code has only
        # just raised is one the hook is still bringing; its time is the wall clock's, in milliseconds.
        fresh = 0 <= self.clock() - since / 1000 < SETTLING
        # RULE: a prompt the bridge has just answered does not read as a session waiting
        if fresh or (answered == since and self.clock() - at < SETTLING):
            return {k: v for k, v in row.items() if k != "waitingFor"} | {"status": "busy"}
        return row

    def claim(self, session: str, ref: str) -> dict[str, Any]:
        """What a request for the refused call `ref` keeps, for the session that made the call.
        Raises ValueError, with what to do, for a reference that isn't that session's or is gone."""
        offer = self.offers.get(ref.strip().upper())
        # RULE: a blocked call is asked about only by the session that made it
        if offer is None or offer.session != session or self.clock() - offer.at > OFFER_SECONDS:
            raise ValueError(UNKNOWN_REF.format(ref=ref, minutes=OFFER_SECONDS // 60))
        req = self.confirmations.for_call(session, offer.key)
        state = self.confirmations.state(req) if req else ""
        # Judged by itself: another call confirmed after it takes nothing from it.
        # RULE: a confirmed call is not asked about again though another was confirmed after it
        passable = req and state == "confirmed" and self.confirmations.can_pass(req, confirm.PASS_SECONDS)
        # A second request for the same call costs the owner a confirmation that lets nothing more through.
        # RULE: a call one request already covers is not asked about again
        if req and (state == "pending" or passable):
            raise ValueError((ASKED if state == "pending" else CONFIRMED).format(code=req["code"]))
        return {"tool": offer.tool, "call": offer.call, "codes": offer.codes, "cwd": offer.cwd, "key": offer.key}

    def left_to_its_box(self, row: dict[str, Any] | None) -> bool:
        """Whether the prompt Claude Code shows, in the session of its live record `row`, is one the
        bridge left to Claude Code's own box as the owner's alone to answer."""
        session = str((row or {}).get("sessionId"))
        since = asked_at([row], session) if row is not None and asking([row], session) else 0.0
        return since > 0 and since == self.own_box.get(session)

    def left_standing(self, row: dict[str, Any] | None) -> str | None:
        """The call of the prompt the bridge answered yes, when Claude Code still shows that prompt in
        the session of its live record `row`; else None. Claude Code takes no hook's answer for some
        calls and keeps its own box, with no word to the hook, and its record stays as it was (seen
        2026-12-20, Claude Code 2.1.346). The bridge learns nothing from it: the same prompt stands
        when the hook never handed the bridge's yes over, and a tool taken for the owner's alone on one
        sighting would send its prompts back to a box nobody sees, in every background session."""
        session = str((row or {}).get("sessionId"))
        since, answered, _, call = self.passed.get(session, (0.0, 0.0, "", ""))
        # A prompt that was answered leaves the record at once, and any later one writes a new time.
        same = row is not None and asking([row], session) and asked_at([row], session) == since
        # RULE: a prompt claude code still shows after the bridge's yes was left standing
        if not (same and since > 0 and self.clock() - answered >= SETTLING) or since == self.own_box.get(session):
            return None
        return call
