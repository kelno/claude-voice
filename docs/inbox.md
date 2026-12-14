# Delivering messages into a session's inbox

The relay's messages reach a running session through its cross-session inbox, the one `SendMessage` uses, and no other way. The bridge posts each one there itself (`src/claude_voice/inbox.py`), whoever started the session: the bridge, the owner in a terminal or agent view, or another session with `claude --bg`. Claude Code takes such a message as another session's request and acts on it, whether the session is idle, where it starts a turn, or in the middle of one, where it arrives at the next tool call ([ADR-CV-110](../decisions/ADR-CV-110-the-channel-posts-each-message-into-the-sessions-inbox.md), [ADR-CV-111](../decisions/ADR-CV-111-the-bridge-posts-into-any-sessions-inbox.md)). No model sits in between: the hand-over takes a fraction of a second.

## How a message gets there

- Claude Code keeps a record of each running session in `~/.claude/sessions/<pid>.json`, which names its inbox as `messagingSocketPath`. On Linux and macOS that is a Unix socket in a folder only the user can open.
- The bridge connects to it and writes one line, `{"type":"user","message":{"role":"user","content":…}}`, with no token. The session marks the message as from another session, with no sender address, which is how the bridge tells its own messages apart from a session's `SendMessage` when it reads the conversation.
- A session listed before its inbox listens, right after a start or a resume, is waited for up to 15 seconds, its record read again meanwhile.
- On Windows the inbox is a named pipe that wants the session's key first. The bridge doesn't read the key, so a message there is refused with the reason.

## When delivery breaks

Neither the record's field nor the line is in Claude Code's documentation: the line comes from its debug log, and a line it doesn't know is dropped without a word. So nothing falls back to another path. A message the bridge couldn't post is reported as not delivered, with why. Once it is posted, the bridge looks in the session's transcript, past where it ended before the send, for the `queue-operation` line Claude Code writes the moment a message reaches the inbox, busy or idle, for up to 15 seconds; a message whose line doesn't come is reported as not delivered and logged as an error, so a change on Claude Code's side shows on the first send. `health` counts the messages posted and not.

## Setting it up

Nothing to set up. A bridge built without the inbox (stdio, upstream's way) still sends by courier, a small model session that hands each message on with `SendMessage`.

Sessions the bridge started before 2026-12-14 were started with the relay channel, a plugin that carried messages in for them (ADR-CV-110). When the bridge wakes one, it takes the channel's flags out of what Claude Code saved for it. The plugin, its marketplace and the channel allowlist policy can then be removed from the computer: `claude plugin uninstall relay-channel@claude-voice --scope user`, `claude plugin marketplace remove claude-voice`, and the `channelsEnabled` and `allowedChannelPlugins` entries of the managed policy.
