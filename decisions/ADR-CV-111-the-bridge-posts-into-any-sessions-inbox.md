# ADR-CV-111: The bridge posts each message into any session's inbox itself

## Status

Accepted, 2026-12-14, by the owner of the kelno/claude-voice fork, who chose this option ("D") of a proposal researched the same day by a scout session. It replaces the relay channel through which ADR-CV-110 posted into the inbox, and keeps ADR-CV-110's line, its check in the transcript and its rule of no fallback.

## Context

- Since ADR-CV-110, the relay channel had one job: a process inside each session the bridge started, it got the session's inbox socket and token from Claude Code and posted each message the bridge's hub handed it. Only the bridge loaded it, at start, so only sessions the bridge started or resumed could be messaged. A session the owner started from a terminal, `/bg` or agent view got none, and everything else existed to keep the channel alive: the hub and its secret, the check that a session was started with `--channels`, the 15-second wait for the channel, restarts in place when it was lost or out of date, adding `--channels` back on wake, and a managed policy allowing the plugin.
- The owner wants every session to work the same, whoever started it, so any tool can manage sessions without asking the bridge to do it (owner, 2026-12-14).
- Every running session names its inbox in its record in Claude Code's registry, `~/.claude/sessions/<pid>.json`, as `messagingSocketPath`. On Linux it is a Unix socket under `/run/user/<uid>/cc-socks`, and that folder and the registry are open to the owner's user alone (mode 700).
- Tested 2026-12-14 on Claude Code 2.1.337, twice, with throwaway background sessions started from a shell: a process that is not one of the session's own connected to that socket, sent no token, then ADR-CV-110's line; the session queued it in its transcript, took it as another session's request ("Another Claude session sent a message"), marked from `unknown` as the channel's posts were, and answered. On Windows the inbox is a named pipe that wants the session's key first (ledger Q215).

## Options considered

- **Keep the channel** (ADR-CV-110): sessions started elsewhere stay out of reach.
- **The relay plugin on for every session**: a helper process in every Claude Code process, `claude -p` included, and the hub, secret, `--channels`, allowlist and restarts all stay.
- **A start hook that hands each session's socket and token to the bridge**: a store of tokens to guard, only sessions started after the hook, and the channel kept alongside during the move.
- **The bridge posts into the inbox itself** (chosen).

## Decision

The bridge finds the running session's socket in Claude Code's record of it and writes ADR-CV-110's line there, with no token, from its own process (`src/claude_voice/inbox.py`). A session listed before its inbox listens, right after a start or a resume, is waited for up to 15 seconds, its record read again meanwhile. Everything else ADR-CV-110 decided stands: the bridge confirms the message by the `enqueue` line in the session's transcript, reports a message that wasn't posted or wasn't queued as not delivered with why, and falls back to nothing. The relay channel goes, with the plugin, the hub, `--channels` at start, the wait for the channel, the restarts for lost or outdated channels, and adding the channel back on wake; a session woken with the channel's flags still saved has them taken out. On Windows the bridge refuses with the reason rather than read the session's key.

## Consequences

- Any running session can be messaged, whoever started it: the bridge, the owner in a terminal or agent view, another session with `claude --bg`. The bridge's line that a session the owner opened is "theirs to type to" goes; it was an agent's wording of what dropping the courier left, not a rule of the owner's.
- A message can arrive while the owner is typing in a session, as a session's `SendMessage` can.
- Simpler: no hub, no secret file, no plugin to install or keep where the clone is, no `--channels`, no allowlist policy, no restart when a channel is lost.
- Worse: delivery now rests on two undocumented things, the record's `messagingSocketPath` and the line. A change to either breaks every delivery at once; the bridge then says so on each send and in its log.
- Worse, and accepted: any program running as the owner's user can post into any running session without a token, where before ADR-CV-110 it needed one of the session's own processes, or `claude` and a `SendMessage`. Such a program could already read the hub's secret and talk to the hub, or run `claude`, so the reach is about the same. What limits a post stays what it was: the note under each message says a quote isn't enough for anything hard to reverse, outward-facing, or touching secrets, permissions or another machine, which goes through `confirm_ask`, and Claude Code's framing of a peer's message says a peer can't grant escalation. Sending the session's key with each post would add nothing against a program running as the same user, which can read the key too.
- Unchanged: the sessions the bridge starts or resumes get Remote Control from it; a session started elsewhere gets it from Claude Code's own setting (`remoteControlAtStartup`), if the user turns it on.
- Not tested: a desktop-app session's inbox; Windows; how the post behaves under a `crossSessionInbound` setting.

## Related

- ADR-CV-110, whose line, transcript check and no-fallback rule this keeps.
- `docs/inbox.md`; `src/claude_voice/inbox.py`.
- Ledger Q215, Q204.
