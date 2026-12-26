# ADR-CV-115: A background session's blocked call is asked about through confirm_ask

## Status

Accepted, 2026-12-20, by the owner, through the voice messenger, after two failures of ADR-CV-113's passkey link the same day. It replaces what ADR-CV-113 does with a background session's permission prompt. ADR-CV-113's way in for the hook, the Unix socket only the owner can open, stands.

## Context

- ADR-CV-113 turned a background session's permission prompt into a passkey link of the bridge's own, whose page showed the exact call. The session waited on it for up to 10 minutes.
- The page showed a call only when it fitted 300 characters and 12 lines, so that the owner always confirmed the whole call. Agents' compound shell commands are often longer: on 2026-12-20 two prompts got no link, one for a command of 831 characters, and the owner had to answer at the PC (ledger F502). Nothing told the relay why until a fix that day.
- The owner, asked whether to show longer calls: scrolling isn't the problem, a call that size isn't something to review on a phone. What they can judge is a summary of what the session is about to do, as `confirm_ask` already gives them for everything else.
- A plain `confirm_ask` confirmation doesn't get past Claude Code's prompt: the session makes the call again and Claude Code asks again (tried 2026-12-05, F339). Only the `PermissionRequest` hook's answer does (Q195).
- The hook can answer at once: allow, or a refusal whose message Claude Code hands the session as the call's result.
- Claude Code takes no hook's answer for a few calls, and keeps its own box: deleting a claude.ai artifact did on 2026-12-20 (Claude Code 2.1.346, ledger F498, Q227). That box showed in the session's chat in the Claude app, where the owner answered it.
- The owner named a drawback of ADR-CV-113 on 2026-12-18: the session sits blocked while they decide, where with a `confirm_ask` link it sends the link and carries on.

## Options considered

- **Keep ADR-CV-113 and raise the page's limit to 1,500 characters, scrolling.** Long calls would get a link, but the owner would approve calls they can't realistically read. Turned down (owner).
- **Refuse every such prompt, with no way through.** The session rewrites its command when it can. What Claude Code's check guards for good, such as a session removing its own working folder, would be left to the owner by hand, as before 2026-12-05. Turned down.
- **Let a confirmed `confirm_ask` pass that session's next blocked call, whatever it is.** One system, but nothing ties the owner's yes to the call the summary described. Turned down once the next option was on the table.
- **`confirm_ask` with a second field where the session types the exact command.** The owner's own first wording. The command the owner could open would be the session's retyping, it would cover shell commands only, and a retyped command that differs by a space would be refused.
- **`confirm_ask` naming the refused call by a reference the bridge gave** (chosen). The bridge already holds the exact call, from Claude Code's own prompt.

## Decision

- In a background session, the bridge answers Claude Code's permission prompt at once, through the hook, and no session waits on a box (owner).
- The answer is a refusal that tells the session to ask the owner with `confirm_ask`, giving a summary (owner).
- The owner's confirmation lets through only the exact call that was refused, once (owner). The page shows the summary first and the exact call in a section the owner can open (owner).
- The refusal gives Claude Code's own reason for asking, read from the box on the session's screen since the hook isn't told it, and says so when none could be read. Without the setting below, when Claude Code's whole reason is that it couldn't read the command, and the call deletes nothing and only reads on this PC or writes only the work's own files there, the session may run the same program with the same arguments written out literally, which costs the owner nothing; any other way round goes to the owner like the call itself (AI suggestion, 2026-12-25, after two links went out for one harmless test run, ledger F617).
- Where the setting `CLAUDE_VOICE_PROTECTED_PLACES` names the places to protect, a command Claude Code only couldn't tell the effect of is the session's to write out with its real paths and run, if it only works with files on this PC and changes nothing in those places (owner, 2026-12-26). The rule is by place and nothing else, so that one short list can serve both here and in what auto mode is told, and stays simple enough to hold (owner). A deletion Claude Code stops for the place itself still goes to the owner (AI suggestion). A setting that names anything but absolute paths is ignored, with a warning in the log, since setting it is what allows more (AI suggestion).
- The session names the refused call by a reference from the refusal, and the bridge takes the call from its own record of Claude Code's prompt, not from a field the session types (AI suggestion; the owner was told and can ask for the typed field).
- A call is the same call when its tool, its input and its folder are the same; a shell command's description, the model's own account, doesn't count (AI suggestion).
- A reference lasts 15 minutes from when it was last given, in memory. A confirmed call passes within 5 minutes of the confirmation, enough for a session that has just read "confirmed" to make the call again (AI suggestion).
- A character in a call that could make it read otherwise than it runs (a format character such as a right-to-left override, a space other than the plain one, a combining mark on anything but a letter, a character with no shape) is shown as its code, `\uXXXX`, which can hide and reorder nothing. A code reads the same as those six characters typed, so the section's heading says how many characters are written so, and the session reading the call back is told too. Refusing such a call left ordinary typography in what a call writes, a no-break space or an emoji, with no way through (AI suggestion).
- A folder with such a character in its name, or a call over 20,000 characters, is refused with that reason and can't be asked about. No other length limit applies, since the owner reads the summary; ADR-CV-113's limit of 12 lines goes with its 300 characters, and the section's heading says how many lines and characters the call has, so that a call padded to push its end out of sight shows its size before it is opened (AI suggestion).
- A look-alike can't be written as a code without wrecking any text that isn't English: curly quotes around `$(id)` read as an inert string where the shell runs it, a Cyrillic letter in an address reads as the Latin one. The section marks every character outside plain ASCII and its heading counts them, so the owner sees where to look; telling a look-alike from an honest accent stays theirs (AI suggestion).
- The section the owner opens names the call's tool beside the call, since a shell command alone doesn't say which shell runs it and could be written to read like another tool's call (AI suggestion).
- A refusal that follows an answered request says what came of that request (let through already, confirmed too long ago, declined, ended unanswered), and one for another call than the session's confirmed one says which call was confirmed, so that the session doesn't just ask again (AI suggestion).
- A background session's live record showing a permission prompt reads as a session at work everywhere else in the bridge for 5 seconds after Claude Code raised the prompt, and for 5 seconds after the bridge answered it, since Claude Code's record shows the prompt for as long as the hook runs, and a wait or the news would otherwise send the owner to a prompt that isn't there. A prompt left to Claude Code's own box reads as waiting from the moment the bridge leaves it (AI suggestion).
- A session can't ask twice about a call that one of its requests already covers, pending or confirmed and not yet let through (AI suggestion).
- A call Claude Code takes from no hook is left to Claude Code's own box, which the owner answers in the session, and the news says so (owner: such calls stay possible from the Claude app; AI suggestion: the bridge knows them by name, in the code, and learns none by itself, since a prompt that stands after the bridge's yes may only mean the hook never handed the yes over; the news then names the call and sends the owner to the session).
- ADR-CV-113's passkey page for a prompt, its 300-character rule, `passkey_link` in what the relays read, and the hook's 10-minute wait are removed (owner).

## Consequences

- The owner approves a summary the session wrote, not a call they read. A session could describe a call as milder than it is, and the owner would only see it by opening the section. This is the trust `confirm_ask` already rests on, and it is what gets worse: ADR-CV-113 put the exact call in front of them every time.
- A session can't ask ahead. Its call is refused once, then it asks, then it makes the call again: one more step than a link that arrived by itself.
- What the owner read and what runs are now apart in time: up to 15 minutes for the reference, 15 for the request and 5 after the confirmation, with the session free to work meanwhile, where ADR-CV-113 held it blocked on the call. The call is matched by its text and folder, so what it names can change in between: the script it runs, the branch it pushes, the files a pattern matches.
- The session isn't blocked while the owner decides, and long calls are no longer left without a way through.
- In a background session nothing Claude Code would ask a person runs without a `confirm_ask`, ordinary prompts included, such as one from an `ask` rule, which the Claude app could show over Remote Control. The owner chose one system over that tap.
- Each call Claude Code takes from no hook, other than the one the code names, costs the owner a confirmation that runs nothing, until its tool is named in the code.
- The 5 minutes run from the owner's confirmation, not from when the session reads it. A session in a long tool call reads it later, is refused as too late, and has to ask again. If the live use shows this often, the window could run from the session's first confirmed `confirm_check`.
- Whoever holds the bridge's token can spend a session's confirmed call by posing as its hook; nothing runs, and the session has to ask again (`docs/owner-confirmation.md`, "The limits").
- The reason is read from what Claude Code draws, so a new layout of its box can lose it. The refusal then says that no reason could be read, and works as before. Each refusal takes about half a second more.
- The bridge compares no paths with `CLAUDE_VOICE_PROTECTED_PLACES`. The places are guarded by the session following what the refusal says, then by Claude Code's own checks of the call it writes out.
- With the bridge down, Claude Code's own box stands in a background session, unseen, as before ADR-CV-113.
- Not tried live when written: that Claude Code hands a hook's refusal to the session for every kind of prompt, including a call it takes from no hook; that a call made again reaches the hook with the same input, field for field; how long Claude Code's record shows the prompt around a refusal; whether Claude Code rewrites `statusUpdatedAt` while a prompt stands, on a rename or when the owner opens the session, which would hide a standing box from the news for 5 seconds and drop its "answer it in the session" note; and what a call refused inside a subagent can do with its refusal.

## Related

- `src/claude_voice/blocked_calls.py`, `src/claude_voice/prompt_screen.py`, `src/claude_voice/phone_hook.py`, `src/claude_voice/confirm.py`, `src/claude_voice/confirm_page.py`
- `docs/owner-confirmation.md`; ADR-CV-106 (the passkey); ADR-CV-113 (the hook's socket)
- Ledger F339, F498, F502, F617, Q97, Q195, Q227
