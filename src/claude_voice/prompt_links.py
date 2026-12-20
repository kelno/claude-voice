"""A background session's permission prompt, held for the owner's passkey (fork feature, ADR-CV-113).

A background session has no screen. When Claude Code would ask the owner for permission there, no
surface shows the prompt, and Claude Code refuses the call once nothing answers it: Claude Code's
built-in check on removing a working folder ends that way, and allow rules can't pass it (ledger
Q97, F339). A `PermissionRequest` hook's answer does pass it (Q195).

The owner's own Claude Code settings run upstream's phone hook for `PermissionRequest`, in every
session. The hook hands each prompt to the bridge's prompts API, over a Unix socket only the owner
can open; Windows has none, so a bridge there holds nothing. For a session Claude Code lists in the
background, the bridge holds the prompt: it makes a passkey confirmation whose summary is the exact
call, taken from the tool's input only, and tells the hook to wait as long as that confirmation
lasts. The relays see its link wherever they see the prompt waiting. The owner's confirmation
answers the prompt yes; a decline answers it no; with neither, the hook refuses the call itself,
rather than leave Claude Code's own box, which nobody sees there and which Claude Code doesn't
always end.

The fork's own; upstream's api.py and phone_hook.py only hook it in.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import sys
import unicodedata
from collections.abc import Callable
from typing import Any

from . import confirm

log = logging.getLogger("claude_voice.prompt_links")

# How long the hook waits on a held prompt, and how long its confirmation lasts: time for a relay
# to see the link and the owner to open it, while the session waits with nothing else to do.
HOLD_SECONDS = 600
DECLINED = "The owner declined this on the bridge's confirmation page, so don't run it."
GONE = (
    "Claude Code no longer waits on this prompt, so it has refused the call already, and confirming now would run "
    "nothing."
)

# Characters that can make a call read otherwise than it runs (the reviews of 2026-12-06 and
# 2026-12-07): control characters other than a line break or a tab, format characters such as a
# right-to-left override, the Unicode line and paragraph separators, spaces other than the plain
# one (a no-break space reads as two words where the shell sees one), combining marks left after
# composing what composes (an overlay on a letter), and letters that print as nothing.
HIDING = {"Cc", "Cf", "Zl", "Zp", "Zs", "Mn", "Mc", "Me"}
BLANK = frozenset(map(chr, (0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800)))
MAX_LINES = 12  # a call laid out longer could push part of it below the page's fold
MAX_FOLDER = 260  # Windows' own limit on a path, so a real folder always fits
OPENING = 10.0  # seconds a prompt counts as held before its hook's first wait arrives
SETTLING = 5.0  # seconds Claude Code gets to take the passkey's yes before its prompt counts as left standing
#: Why a prompt isn't held when its call or its folder doesn't fit a confirmation.
UNSHOWABLE = "its call or its folder can't be shown whole and as it runs"
#: What the news says of such a prompt, after "waiting on a permission prompt". One sentence for every
#: check behind UNSHOWABLE (length, layout, a character that hides, the folder), so it names none as
#: the reason: a relay told "too long" of a call that hides something would pass on a harmless reason.
NO_LINK = (
    "which got no passkey link, because the confirmation page can't show its call or its folder whole and exactly"
    f" as it runs, most often a call over {confirm.MAX_SUMMARY} characters, so the owner reads and answers it in the"
    " session itself, in the Claude app or at the PC"
)
#: What the news says of a prompt left standing, after "waiting on a permission prompt".
LEFT_STANDING = (
    "which Claude Code still shows after the owner's passkey said yes, because it takes this call only from the"
    " owner in the session itself, so they answer it there, in the Claude app or at the PC"
)
SHELLS = {"Bash", "PowerShell"}  # tools whose input is a command and the model's description of it


def plain(text: str) -> bool:
    """Whether `text` reads as it is: no character in it can hide or reorder what the owner sees."""
    for c in unicodedata.normalize("NFC", text):
        if c not in " \n\t" and (unicodedata.category(c) in HIDING or c in BLANK):
            return False
    return True


def laid_out_to_hide(text: str) -> bool:
    """Whether a call's lines could push part of it out of view on the page: too many of them, or
    two blank lines in a row."""
    lines = text.split("\n")
    return len(lines) > MAX_LINES or any(not a.strip() and not b.strip() for a, b in itertools.pairwise(lines))


def folder_ok(cwd: str) -> bool:
    """Whether the folder a call runs in can be shown as it is. Claude Code always sends one, and a
    real folder never holds a line break or a tab."""
    return 0 < len(cwd) <= MAX_FOLDER and "\n" not in cwd and "\t" not in cwd and plain(cwd)


def call_text(tool: str, tool_input: Any) -> str:
    """The call as the owner reads it: a shell command alone as it stands, anything else as the
    tool's name and its input. Only a shell command's description is left out, since it is the
    model's own account of the call, not part of what runs."""
    # RULE: a powershell call is shown as a shell command
    if tool not in SHELLS or not isinstance(tool_input, dict):
        return f"{tool} {json.dumps(tool_input, ensure_ascii=False)}"
    # RULE: a held prompt shows the exact call from the tool's input
    fields = {k: v for k, v in tool_input.items() if k != "description"}
    # A field such as dangerouslyDisableSandbox changes what runs, so the owner sees it.
    # RULE: a held prompt shows every field of the call but the model's own description
    if set(fields) == {"command"} and isinstance(fields["command"], str):
        return str(fields["command"])
    return f"{tool} {json.dumps(fields, ensure_ascii=False)}"


def summary(tool: str, tool_input: Any) -> str | None:
    """What the owner confirms: the exact call, from the tool's input only. None when it can't be
    shown whole and as it runs, since a call shown cut or disguised isn't the call they'd approve."""
    text = call_text(tool, tool_input)
    # RULE: a call with a character that can hide what it shows is not held
    if not plain(text):
        return None
    # RULE: a call laid out to push part of it out of view is not held
    if laid_out_to_hide(text):
        return None
    return text if 0 < len(text.strip()) <= confirm.MAX_SUMMARY else None


def shown(held: dict[str, str]) -> str:
    """A held call for the relays, with the folder it runs in, each quoted on one line, so neither
    can pass for other news or an instruction."""
    call = json.dumps(held["call"], ensure_ascii=False)
    # RULE: a held prompt's folder reaches the relays quoted
    return f"{call} in {json.dumps(held['cwd'], ensure_ascii=False)}" if held.get("cwd") else call


def in_the_background(rows: list[dict[str, Any]], session_id: str) -> bool:
    """Whether Claude Code lists `session_id` as a background session, with no screen of its own."""
    row = next((r for r in rows if str(r.get("sessionId")) == session_id), None)
    # RULE: only a session claude code lists in the background has its prompt held
    return row is not None and row.get("kind") == "bg"


def asking(rows: list[dict[str, Any]], session_id: str) -> bool:
    """Whether Claude Code's own live record of `session_id` shows it waiting on a permission prompt.
    It already does when the hook starts (seen 2026-12-07), so a real prompt always passes; a prompt
    forged with the bridge's token for a session that asks nothing doesn't."""
    row = next((r for r in rows if str(r.get("sessionId")) == session_id), {})
    # RULE: a prompt is held only while claude code itself shows one in its session
    return row.get("status") == "waiting" and row.get("waitingFor") == "permission prompt"


def asked_at(rows: list[dict[str, Any]], session_id: str) -> float:
    """When Claude Code last wrote its live record of `session_id`, in its milliseconds. Each new
    permission prompt writes it, so two prompts with the same time are one prompt of Claude Code's."""
    row = next((r for r in rows if str(r.get("sessionId")) == session_id), {})
    value = row.get("statusUpdatedAt")
    return float(value) if isinstance(value, int | float) else 0.0


class Links:
    """The prompts held for the owner's passkey, and what their confirmation does."""

    def __init__(
        self,
        confirmations: confirm.Confirmations,
        live: Callable[[], list[dict[str, Any]]],
        link_to: Callable[[dict[str, Any]], str],
        book: Any,
        settle: Callable[[dict[str, Any], dict[str, Any]], bool],
    ) -> None:
        self.confirmations, self.live, self.link_to = confirmations, live, link_to
        self.book, self.settle = book, settle  # prompts.Book: the open prompts; answers.settle, bound
        self.handed: dict[str, float] = {}  # per session, asked_at of the last prompt of Claude Code's handed over
        # Per session, the last prompt of Claude Code's the owner's passkey answered yes: its asked_at, when,
        # and its call as the relays were shown it.
        self.passed: dict[str, tuple[float, float, str]] = {}
        self.unshown: dict[str, float] = {}  # per session, asked_at of the last prompt not held as UNSHOWABLE

    async def hold(self, prompt: dict[str, Any]) -> int | None:
        """Hold an approval from a background session for the owner's passkey: how many seconds the
        hook is to wait for it, or 0 when it isn't held, so its box shows as it always did. None for
        a question, which upstream's rules decide."""
        if prompt.get("kind") != "approval":
            return None
        session = str(prompt.get("session") or "")
        # There the hook reaches the bridge over 127.0.0.1, so whatever held the port while the bridge
        # wasn't on it could answer the hook itself, and a passkey would guard nothing (the review of
        # 2026-12-18).
        # RULE: a bridge on windows holds no prompt
        if sys.platform == "win32":
            log.info(
                "prompt %s for %s not held: the hook has no owner-only way to the bridge here",
                prompt.get("id"),
                session,
            )
            return 0
        # The hook gives up on the bridge after 5 s, and a held prompt it gave up on would leave a
        # dead link in the news (the review of 2026-12-07).
        # RULE: a held prompt's session is looked up off the event loop
        rows = await asyncio.to_thread(self.live)
        # Nothing awaits from here on, so two prompts of one session can't both pass the checks.
        text, cwd = summary(str(prompt.get("tool") or ""), prompt.get("raw_input")), str(prompt.get("cwd") or "")
        why = self._unheld(rows, session, text, cwd)
        if why == UNSHOWABLE:
            self.unshown[session] = asked_at(rows, session)
        if why or text is None:  # _unheld refuses a call with no summary; this tells the type checker
            log.info("prompt %s for %s not held: %s", prompt.get("id"), session, why)
            return 0
        name = next((str(r.get("name") or session) for r in rows if str(r.get("sessionId")) == session), session)
        payload = {"prompt": prompt["id"], "cwd": cwd}
        req = self.confirmations.ask_prompt(session, name, text, payload, HOLD_SECONDS)
        link = self.link_to(self.confirmations.by_link(req["link"]) or req)
        # RULE: a background session's permission prompt is held for the owner's passkey
        prompt["held"] = {"code": req["code"], "link": link, "call": text, "cwd": cwd, "since": asked_at(rows, session)}
        log.info("prompt %s for %s held for the owner's passkey as %s", prompt["id"], name, req["code"])
        return HOLD_SECONDS

    def _unheld(self, rows: list[dict[str, Any]], session: str, text: str | None, cwd: str) -> str:
        """Why a prompt isn't held, or "" when it is to be. Past the checks on Claude Code's own record,
        it marks the prompt Claude Code shows as handed over, held or not."""
        if not in_the_background(rows, session):
            return "its session isn't in the background"
        if not asking(rows, session):
            return "Claude Code shows no permission prompt in that session"
        # Claude Code keeps showing a prompt for about 90 s after its hook stepped aside, whether the
        # bridge didn't hold it or its hold ran out, and a prompt forged then would pass the checks
        # above (the review of 2026-12-07).
        since = asked_at(rows, session)
        if not since:  # else every later prompt of the session would look like this one, unsaid
            return "Claude Code's record of that session has no time to tell its prompts apart"
        # RULE: a prompt of claude code's is handed to the owner at most once
        if session in self.handed and since <= self.handed[session]:
            return "the prompt Claude Code shows there was handed to the bridge already"
        self.handed[session] = since
        # Whoever holds the bridge's token can open a prompt for any session, so a second one can't
        # push aside the link of one already waiting (the review of 2026-12-06).
        # RULE: a session has one prompt held at a time
        if self.held(session) is not None:
            return "another prompt is held for that session"
        # RULE: a prompt whose call doesn't fit a confirmation is not held
        if text is None or not folder_ok(cwd):
            return UNSHOWABLE
        return ""

    def held(self, session_id: str) -> dict[str, str] | None:
        """The prompt held for `session_id` now, if one is: its passkey `link`, the exact `call` and
        the folder it runs in (`cwd`)."""
        for prompt in self.book.items.values():
            if prompt.get("session") != session_id or not prompt.get("held") or prompt.get("answer") is not None:
                continue
            if self._alive(prompt):
                return {k: str(prompt["held"].get(k) or "") for k in ("link", "call", "cwd")}
        return None

    def _alive(self, prompt: dict[str, Any]) -> bool:
        """Whether a hook waits on the prompt, or it opened a moment ago and its hook's wait is on its way."""
        hook = prompt["hook"]
        just_opened = hook["ended"] is None and self.book.clock() - hook["last"] < OPENING
        # A hook that died leaves its prompt in the book until the sweep (the review of 2026-12-07).
        # RULE: a held prompt whose hook has gone holds nothing for its session
        return bool(self.book.hook_waits(prompt)) or just_opened

    def waits(self, req: dict[str, Any]) -> bool:
        """Whether Claude Code still waits on the prompt a confirmation holds, so an answer reaches it."""
        prompt = self.book.items.get(str(req["payload"].get("prompt")))
        # RULE: a held prompt's confirmation is refused once claude code no longer waits on it
        return prompt is not None and prompt.get("answer") is None and bool(self.book.hook_waits(prompt))

    def answer(self, req: dict[str, Any], confirmed: bool) -> bool:
        """Answer the prompt a decided confirmation holds: yes once confirmed, no once declined.
        False when no hook waits on it any more."""
        if not self.waits(req):
            return False
        prompt = self.book.items[str(req["payload"].get("prompt"))]
        # RULE: the owner's passkey answers the held prompt yes
        # RULE: the owner declining answers the held prompt no
        body = {"decision": "allow"} if confirmed else {"decision": "deny", "reason": DECLINED}
        settled = self.settle(prompt, body)
        # RULE: a prompt the owner declined is not left standing
        if settled and confirmed:
            held = prompt["held"]
            self.passed[str(prompt["session"])] = (held["since"], self.book.clock(), shown(held))
        return settled

    def unshowable(self, row: dict[str, Any] | None) -> bool:
        """Whether the prompt Claude Code shows, in the session of its live record `row`, is one the
        bridge left to Claude Code's own box as UNSHOWABLE, so a relay can be told why no link came."""
        session = str((row or {}).get("sessionId"))
        # RULE: a prompt whose call can't be shown is kept as one with no link
        return row is not None and asking([row], session) and asked_at([row], session) == self.unshown.get(session)

    def left_standing(self, row: dict[str, Any] | None) -> str | None:
        """The call, as `shown`, of the prompt the owner's passkey answered yes, when Claude Code still
        shows that prompt in the session of its live record `row`; else None. The prompt has left the
        book by then, so a relay that never saw its link learns here which call the box is about.
        Claude Code takes no hook's answer for some calls and keeps its
        own box, with no word to the hook: deleting a claude.ai artifact stayed on its No/Yes box, its
        record unchanged (seen 2026-12-20, Claude Code 2.1.346). Only the owner answers such a box, in
        the session itself."""
        session = str((row or {}).get("sessionId"))
        since, answered, call = self.passed.get(session, (0.0, 0.0, ""))
        # A prompt that was answered leaves the record at once, and any later one writes a new time.
        # RULE: a prompt claude code still shows after the passkey's yes was left standing
        same = row is not None and asking([row], session) and asked_at([row], session) == since
        return call if same and since > 0 and self.book.clock() - answered >= SETTLING else None
