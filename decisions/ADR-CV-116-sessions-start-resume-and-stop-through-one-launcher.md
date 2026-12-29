# ADR-CV-116: Sessions start, resume and stop through one launcher

## Status

Accepted, 2026-12-29, by the owner, as a first version to learn from before it is offered upstream.

## Context

- The fork's sessions run as Claude Code's background sessions, with no terminal. Upstream's run in tmux or in a window, and can start in the background too.
- The code that knows this was mixed into the tools in `server.py`: six places asked Claude Code to stop a session, three to wake one, and each wake checked for itself whether Claude Code had started a copy instead.
- Upstream's ADR-CV-029 plans one launcher seam, with tmux as the default and room for others beside it: start, stop, say whether a session runs, list what was started, and say what the launcher can do. It isn't written yet. It names neither resuming nor renaming, which the fork does far more often than it starts a session.
- Upstream's harness contract (its #643) is a different seam: which program runs the session, Claude Code or another. It has start, send, read, list, alive and stop, and one adapter so far, for Claude Code.

## Options considered

- **Do nothing until upstream's launcher lands.** No difference to carry, but upstream would settle the interface without anyone having tried it on background sessions.
- **Keep the prototype on a branch.** It would drift from `main`, and nothing would use it. Turned down (owner).
- **An interface with only what upstream names.** Resuming and renaming would stay in the tools, and those are what differs most between the two sides. Turned down.
- **Launchers for tmux and windows too.** Nobody here runs sessions that way, so they would be untested. Not taken.
- **One interface with resume, rename and a stuck start in it, and the background launcher behind it** (chosen).

## Decision

- Sessions run through one interface, `Launcher` in `src/claude_voice/background_launcher.py`, which several launchers can fill. The fork has one, `BackgroundLauncher` (owner).
- Resuming, renaming and a start stuck at a question are part of the interface, beside starting, stopping and listing (owner).
- What the interface has (AI suggestion):
  - `start(folder, name, **how)` starts a new session, and returns what Claude Code printed.
  - `resume(folder, session_id, prompt)` continues a session in place, on a prompt when given one, such as `/compact`. It says when Claude Code started a new session instead.
  - `stop(session_id)` stops one.
  - `rename(session_id, name)` names one, for good.
  - `list()` gives every session the launcher can still resume, running or not.
  - `watch(folder, match)`, made just before a start, tells whether that start is stuck at a question; `waits_on(session_id)` tells it of a session started earlier.
- The launcher holds how a session is run. What a tool checks before, waits for after and tells the caller stays in `server.py` (AI suggestion).
- `build_server` still takes the functions that run Claude Code, and builds the launcher from them, so upstream's parameters stay as they are. Two of the fork's own went, `background_sessions` and `wake_to_compact`, since the launcher covers what they did (AI suggestion).
- `server.py` reaches background sessions only through the launcher, held by a test (AI suggestion).
- Upstream's adapter for Claude Code sits one level above: `build_server` hands it the launcher's start and stop, so what upstream's own code starts and stops, such as a role, goes through the launcher too. The fork's tools call the launcher itself where the contract has less than they need: it has no resume or rename, its start returns nothing, and its stop takes a session's listing where a stop of a copy, a restart or a compaction has only an id (AI suggestion).
- Two things stay outside (AI suggestion):
  - upstream's window, reached only through its `launch` setting, passes through `start` as given, and its stop is the adapter's;
  - where a permission prompt goes when there is no terminal stays with the hook (ADR-CV-115). A launcher would only say whether its session has a terminal, as the owner put it to upstream on its #697 (owner). Nothing here needs that yet, so the interface doesn't have it.

## Consequences

- What asks Claude Code to start, stop or resume a session is in one file, and most of what the bridge needs from the place its sessions run in can be read there. What `server.py` still knows of it is the last point below. That a session in a window is stopped by ending its process is the adapter's to know.
- The three wakes no longer each look for a copy: the launcher does, once.
- Worse: it is one more layer to read through, for one launcher.
- Worse: the lines of `server.py` that call it differ from upstream's until upstream has a launcher of its own, and its interface may come out different. The fork's then follows it.
- The interface isn't free of Claude Code. `list`, `watch` and `waits_on` give its own records, with its field names (`sessionId`, `needs`), and `start` takes the options of upstream's `start_background`. A tmux launcher can fill all of it, since upstream's sessions are Claude Code's too, but another program could not without the harness contract above it.
- `watch` and `waits_on` see only what Claude Code writes in a session's job record. Tried 2026-12-29 with Claude Code 2.1.347 on a folder with a new MCP server to approve: a resume held at that question said so at once, but a new session held at the same one kept showing `working`, with or without a first message. So a new start stuck there is answered as slow to come up, not as stuck, as it was before this record. The question shows on the session's screen (`claude logs`), which is where a fix would read it.
- Claude Code's daemon log (whether a stop is settled, whether a session is still coming up) is still read by `server.py` through `jobs.py`, and so are the process ids in the listing. It is about background sessions alone, so it would be the next thing to move behind the interface.

## Related

- `src/claude_voice/background_launcher.py`, `src/claude_voice/harness/claude_code.py`, `src/claude_voice/jobs.py`, `src/claude_voice/start_blocked.py`
- ADR-CV-108 (every session, not only those the bridge started), ADR-CV-112 (a stop stops), ADR-CV-115 (blocked calls)
- Upstream's ADR-CV-029 and ADR-CV-019
