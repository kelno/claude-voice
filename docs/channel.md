# Delivering messages through a channel

The relay's messages reach a running session through its channel, and no other way. Each session the bridge starts or resumes in the background, or opens in a window, runs a small MCP server, `src/claude_voice/channel.py`, from the plugin in `plugin/`. The server declares Claude Code's `claude/channel` capability, connects to the bridge's hub on this computer, and turns each message the bridge hands it into a channel event, which starts a turn in an idle session. No model sits in between: the hand-over takes a fraction of a second.

A session started with the channel is waited for, up to 15 seconds, until its channel connects, for a message sent right after a start or a resume. A session with no channel (one the owner opened themselves, in the desktop app or a terminal) gets no message, and the relay is told why. Upstream's courier, a small model session that sent each message with Claude Code's SendMessage in a few seconds, carried those until 2026-11-21; the owner then dropped sessions outside the bridge from what it serves, and the courier is left unused. Only a bridge built without channels (stdio, upstream's way) still sends by courier.

## How the parts find each other

- The hub (`src/claude_voice/channel_hub.py`) listens on `127.0.0.1`, on a port it picks at each start, and writes that port and a secret made at the same time to `~/.local/state/claude-voice/channel.json`. A channel reads the file, connects, and sends the secret first; a connection without it is refused. A channel reconnects by itself after a bridge restart, dialling every two seconds while the bridge is away; a connection that reached the channel's own end, which TCP makes when the PC hands the channel the very port it dials, is dropped and dialled again. A background session started with the channel whose channel still hasn't connected when a message is sent is restarted in place first (`channel_lost.py`), its conversation, name and Remote Control kept; one mid-turn or in a window is not, and the relay is told why. Whether it is mid-turn is read once the wait for the channel is over, and a restart already under way for the session, for a message or for its connectors, is waited for rather than run again, since a second stop could end the session the first had just woken. The restart wakes the session only once Claude Code's daemon log says it settled the stop, since a wake that came 17 ms sooner started a new, empty session instead (2026-11-30); a wake that still starts another session has that one stopped and says so, and the message waits until the session is listed again under its own id. A channel that still doesn't connect after the restart is reported as such, with the message not sent, rather than as a session the owner opened themselves.
- Which session a channel serves is found from its process: the Claude Code process that started it is one of its parents, and Claude Code's session registry (`~/.claude/sessions/<pid>.json`) names its session.
- A message counts as delivered once the channel confirms it wrote the event to Claude Code. A message the channel took but never confirmed is reported as not delivered and not sent again, since it may already be in the session.

## Setting it up once

Channels are a research preview. `--channels` loads only plugins on the channel allowlist, and an account without an organization sets that allowlist with a managed policy on the computer. On Windows, a user-level policy needs no administrator rights. These steps are typed by the owner, in PowerShell, from the clone's folder (`<clone>` below):

1. Add the clone's plugin folder as a marketplace: `claude plugin marketplace add <clone>\plugin`
2. Install the plugin for the user: `claude plugin install relay-channel@claude-voice --scope user`
3. Disable it for the user, so sessions the owner starts don't load it (the bridge enables it per session): `claude plugin disable relay-channel@claude-voice --scope user`
4. Put it on the channel allowlist: `if (-not (Test-Path 'HKCU:\SOFTWARE\Policies\ClaudeCode')) { New-Item -Path 'HKCU:\SOFTWARE\Policies\ClaudeCode' | Out-Null }; Set-ItemProperty -Path 'HKCU:\SOFTWARE\Policies\ClaudeCode' -Name Settings -Value '{"channelsEnabled": true, "allowedChannelPlugins": [{"marketplace": "claude-voice", "plugin": "relay-channel"}]}'`

The plugin runs in place from the clone, so the clone stays where it was when the marketplace was added. Its server runs with `uv`, which must be on the PATH of the sessions.

The bridge then starts each session with `--settings` enabling `relay-channel@claude-voice` and `--channels plugin:relay-channel@claude-voice`. Claude Code keeps both in the session's job record, so a session woken later keeps its channel.
