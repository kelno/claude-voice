# ADR-CV-112: A stop stops, and a message resumes a stopped session

## Status

Accepted, 2026-12-15, by the owner of the kelno/claude-voice fork, after a review of parking by an agent working for the owner (the owner's vault, "Parking review"). It supersedes ADR-CV-107 and ends its trial.

## Context

- ADR-CV-107 had `stop_active_session` leave an idle background session on Remote Control running, "parked", for Claude Code to close about 8 hours after it last worked, because `claude stop` archives the session's claude.ai session and the Claude app then stops listing it. A parked session stayed in the app's list, and until Claude Code closed it, a message typed to it there reached it.
- The owner no longer has the Claude desktop app, which was the list that mattered: the reason "is gone" (owner, 2026-12-15). The phone app and claude.ai/code show the same list, and the owner accepts losing it there ("Acceptable loss for phone though", 2026-12-15). The Sessions page, a claude.ai Artifact, lists every session and resumes a stopped one from the phone.
- Once Claude Code had closed a parked session, a message typed in the app still waited unseen (ADR-CV-107's live check). Nothing on the PC can see such a message: it waits on Anthropic's side, and Claude Code 2.1.337 has no wake on a message for a session it closed. The owner's request to Anthropic for one is open (anthropics/claude-code#110445).
- A session stopped outright comes back with its history through `attach_conversation`, and shows in the app again (owner's observation, 2026-11-22). A message through the bridge resumed only a session Claude Code closed or a parked one a shutdown closed, so a stopped one got "not running" (ledger F426); since fork commit "Resume a stopped session when a message comes to it", it resumes a stopped one too.
- Parking cost memory for up to 8 hours per session, a "stop" that didn't stop, a `parked` mark and a "left down" mark kept in the bridge's database, a branch in the wake at start, and a race: a session that ended its turn a second or two before the stop was read as working and stopped outright anyway (ledger F427).

## Options considered

- **Keep parking.** Keeps the window in which a message typed in the app reaches the session, and the session in the app's list; the owner judges both not worth the cost now.
- **Keep parking, fixing the race.** Wait a few seconds for a session ending its turn. Keeps all of parking's cost for a window the owner gives up.
- **Leave parking to the callers.** `stop_active_session` always stops, and an agent that wants a session kept simply doesn't stop it. Callers then decide alone what a stop means, and the bridge loses the mark; no caller needs it.
- **Stop at once, and let a message resume a stopped session.** Chosen.

## Decision

`stop_active_session` stops a session at once, whatever its state, and its `now` argument goes. The `parked` status, the `parked` mark on `list_active_sessions` and `fleet_recap`, the marks kept in the bridge's database, and the wake at start leaving a parked session down all go. A message or a question through the bridge resumes a stopped session in place first, as it does one Claude Code closed. `offline_in_app` keeps listing the sessions Claude Code closed on its own, which the app still shows offline.

## Consequences

- Worse: a stopped session leaves the owner's session list in the Claude app at once, on the phone and at claude.ai/code, and a message typed to it there can't reach it; the Sessions page or a relay resumes it.
- Better: a stopped session frees its memory at once, and "stopped" means its process has ended.
- A session the owner stops can no longer be found under `offline_in_app`, since the app doesn't show it; `list_claude_conversations` and the Sessions page still do.
- Old `parked` and `left_down` settings stay in an existing database unread; nothing uses them.
- A caller that still passes `now` is not refused: the argument is ignored, and the session is stopped.

## Related

`src/claude_voice/server.py` (`stop_active_session`, `wake_interrupted`, `gone_now`), `src/claude_voice/jobs.py` (`stopped`), `src/claude_voice/offline.py`, ADR-CV-107, `UPSTREAM.md`, `UPSTREAM-CANDIDATES.md`.
