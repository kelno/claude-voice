# claude-voice

Talk to the Claude Code sessions on your own computer from your phone.

You speak to a voice assistant (Claude's mobile app in voice mode is the one
this was proven with). The assistant calls this bridge over the internet,
and the bridge does the work on your computer:
- it starts and follows Claude Code sessions there;
- it passes your messages into sessions already open in a terminal;
- it reads back what they did.

Claude Code runs under your own Claude subscription, not a pay-per-use API key.
Anything risky, such as editing files or running commands, waits until you say
yes.

The bridge is an [MCP](https://modelcontextprotocol.io) server: a program
offering named tools that an AI assistant can call.

<!-- not run: a diagram, not commands -->
```text
voice assistant on the phone (Claude app, voice mode)
   │  custom connector, signed in with OAuth
   ▼
public HTTPS address (e.g. Tailscale Funnel)
   ▼
claude-voice on your computer
   ├─ sessions it starts ──► Claude Code in the background, on Remote Control
   ├─ side questions ──► Claude Agent SDK ──► a read-only fork of a session
   └─ sessions open elsewhere ──► Claude Code's own session messaging and transcripts
```

## Start here: five minutes on one computer

You need Linux or macOS, a Claude subscription (Pro or Max), and an internet
connection. Nothing else has to be installed first.
An assistant doing this for you should read [AGENTS.md](AGENTS.md) first.

<!-- not run: installs software on the reader's computer; the clean-install job runs it in an empty container on every change -->
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh          # uv, which installs Python tools
curl -fsSL https://claude.ai/install.sh | bash           # Claude Code
export PATH="$HOME/.local/bin:$PATH"
uv tool install git+https://github.com/roykollensvendsen/claude-voice
mkdir -p ~/src                                           # the bridge only works in folders under here
claude-voice check
```

`check` now says that Claude Code is not signed in. Run `claude`, type
`/login`, sign in with your Claude account, and run `claude-voice check` again.
It should print `ready to serve over stdio`. Your work folders belong in `~/src`;
to use another folder, set `CLAUDE_VOICE_ROOT` (see [the settings](#settings)).

Then connect it to Claude Code on the same computer:

<!-- not run: changes the reader's Claude Code configuration -->
```bash
claude mcp add --scope user claude-voice -- claude-voice serve
```

Start `claude` in any folder and ask: *"Which Claude Code sessions are running
on this computer?"* The answer comes from the bridge. In Claude Desktop, add
this to its configuration file instead (*Settings → Developer → Edit Config*),
with the full path that `which claude-voice` prints:

<!-- not run: a configuration snippet, not commands -->
```json
{ "mcpServers": { "claude-voice": { "command": "/home/you/.local/bin/claude-voice", "args": ["serve"] } } }
```

That is the whole bridge, used locally. The next two steps let you reach it from
a phone: [run it as a service](#run-it-as-a-service-and-reach-it-from-the-phone),
then give it a public address.

To see every setup step at once, run `claude-voice setup --check`. It says what
is done, what is missing and what only you can do, and changes nothing. It also
covers the repositories and plugins your profile names
([docs/setup.md](docs/setup.md)).

## What it depends on

Only a signed-in Claude Code is required. Each of the rest adds something, and
the bridge says which are missing, with the exact fix, through its
`check_dependencies` tool and the event API's `/api/v1/doctor`:

| Dependency | What it adds |
| --- | --- |
| Claude Code, signed in | everything; required |
| git | git status on the companion app's cards, and the contribute session |
| GitHub CLI (`gh`), signed in | pull requests on the cards, and the contribute session |
| uv | updating claude-voice and running its tests |
| Tailscale, with Funnel | reaching the bridge from the phone |
| a tailnet-only `tailscale serve` port | the companion app on the phone |
| the status line writing its figures | the plan's five-hour and weekly bars, and how full each session is |

## What you can ask for

| Tool | What it is for |
| --- | --- |
| `guide` | how to use the bridge: its roles, rules and which tool for what; the same text as its server instructions, also handed over with a conversation's first result |
| `list_folders` | the folders Claude Code was used in lately, anywhere on the computer, from its own history; or any folder under the root found by a word from its name |
| `fleet_recap` | every session in one call, each with a line on what it is doing |
| `check_dependencies` | which dependencies are missing for full use of the bridge, and the exact fix for each |
| `update_bridge` | update claude-voice: pull, install, test when asked (`run_tests`), restart, and roll back if anything fails; on Windows the script that runs the bridge restarts it when it ends with code 75 |
| `update_changes` | what an update would bring: the new commits on GitHub, grouped by kind |
| `update_status` | how the latest update is going or how it ended: its step, whether it was rolled back, and why |
| `health` | the bridge's own state: uptime, version, memory, calls and errors per tool, courier and watcher, and whether developer mode is on |
| `session_tree` | the sessions as a tree, including which ones have been messaging each other |
| `list_active_sessions` | every Claude Code session running on the computer now, terminal or background |
| `open_folder`, `close_folder` | open a folder to the bridge for good, a listed session's or one given by its full path, once you confirm it with your passkey; close it again |
| `confirm_ask`, `confirm_link`, `confirm_check` | the owner's own OK for a session: the session asks with its exact summary and passes on the link to the bridge's page where you confirm it with your passkey (`confirm_link` gets that link from a bare code), and the session checks the result itself; in a background session, a call Claude Code would ask a person about is refused with how to ask this way, and your confirmation then lets that exact call through once, shown on the page in a section to open; how and why: [docs/owner-confirmation.md](docs/owner-confirmation.md) |
| `compact_after_turn` | for a background session, called by the session itself: once its current turn ends, the bridge stops it and wakes it on `/compact` (with the session's instructions, if given), so a session compacts at a break it chooses with no one typing `/compact`; with Remote Control, it is off the Claude app's session list for a moment, while `list_active_sessions` shows it as compacting, a message to it is told when to send again, a wait on it waits until it runs again, and `stop_active_session` leaves it alone; a restart of the bridge in the middle takes the compaction up again |
| `start_active_session` | start a new Claude Code session on Remote Control, ready to talk to at once, on Opus unless another model is chosen, optionally with an effort; with `create_folder`, a new folder by a plain name under the root, only when asked |
| `stop_active_session` | stop a running session at once, one the bridge started or one the owner opened, with no window or in a terminal, in a folder open to the bridge; a session in the desktop app or a program's own (Claude Code's SDK) is refused. Whoever started a session, the bridge treats it alike (ADR-CV-108) |
| `propose_session_name` | propose a new name, with a few words on why, for a session whose name the owner chose; the proposal shows on the session's row in `list_active_sessions` and once in each relay's news, for a day or until the session is renamed |
| `rename_session` | give a running session a new name; messages to the old name still reach it, until another session takes that name. A name with an asterisk anywhere in it, as `Billing*`, is the owner's: it is renamed, and an asterisk given or taken off, only with `owner_chose` (so too a start's name and a resume's label), and a name is found with or without its asterisk; any other name an agent may change. A background session is renamed in Claude Code too once its turn has ended, through Claude Code's job record for it, and keeps the name when woken again; one in a window keeps its old name in Claude Code and the desktop app |
| `message_active_session` | send a message into a session that is open in a terminal; answered `sending` when delivery outlasts the caller's time budget, and finished in the background; returns `next_after` to read the answer from |
| `ask_active_session` | ask such a session something and wait for its answer, as if talking to it directly |
| `ask_forked_session`, `message_forked_session`, `read_forked_session` | ask the side session, a read-only fork of a busy session's whole conversation that can read the code, but no file that holds secrets: ask and wait (within the caller's time budget), send and return, or read its answer later |
| `wait_for_session` | wait, sending nothing, until such a session's turn ends or it needs its user, then hear its reply |
| `follow_session` | follow a session the owner hands over until its current turn ends, in the news line that starts every result, or stop following one; a message or a question follows a session by itself, and once its reply is read it stays in a quiet follow, named only when a new turn comes. What is followed is kept per relay handle, a code the bridge hands each relay, passed as `handle` on the tools that follow or read |
| `peek_session` | a quick look at a busy session: a small model answers from the last few turns it wrote, never sent into it |
| `digest_session` | a whole conversation summed up, or a question about it answered, in a few sentences; slower than a peek |
| `read_session_output`, `search_session_history` | read what such a session said lately, or search everything it said |
| `list_claude_conversations`, `attach_conversation` | continue an earlier conversation on Remote Control, in its own permission mode |

## The companion app

[claude-voice-ui](https://github.com/roykollensvendsen/claude-voice-ui) is a
phone app, built as its own project, that sits beside the voice. It shows every session as a card. Tapping one makes it the session the
voice talks to, and while you talk it shows what that session last wrote and
whether it waits for you. It reads the bridge only through the
[event API](docs/event-api.md): a few JSON endpoints and one stream of live
events, behind the bridge's own login. Any other app can use the same API.

The app and the API answer only this computer and your tailnet, never the
internet through Funnel. To open it on the phone:

1. Clone and build the app (its README says how), and set `CLAUDE_VOICE_UI_DIR` in
   `~/.config/claude-voice/env` to its built folder; `deploy/install.sh` does
   this when it finds `../claude-voice-ui/dist`. Restart the service.
2. Give the bridge a port that only the tailnet reaches. Choose one or both:

<!-- not run: changes the reader's Tailscale configuration -->
```
tailscale serve --bg --https=8814 http://127.0.0.1:8811
tailscale serve --bg --tcp=8813 tcp://127.0.0.1:8811
```

   - `https://<machine>.<tailnet>.ts.net:8814/ui/` works when the phone can look
     up the computer's tailnet name.
   - `http://<the computer's tailnet address>:8813/ui/` works even when it
     cannot. It must be a TCP forward, because Tailscale's web ports answer
     only by name. The tailnet encrypts the traffic either way.
3. Name the address you will open in `CLAUDE_VOICE_UI_ORIGINS`, for example
   `http://100.x.y.z:8813`, so a change made in the app is accepted.

`--bg` keeps the ports across restarts. The bridge's `check_dependencies` tool
and `/api/v1/doctor` say whether such a port is there.

On the laptop itself, open the page at `http://127.0.0.1:8812/ui/`. That is the
bridge's local port, the only one where the page may open a session's terminal.
Use `127.0.0.1`, not `localhost`, which may lead to an address the port is not
on. Never forward the local port: `claude-voice check` fails while it is.

## How it behaves

- **Every session is an ordinary Claude Code session.** New work and resumed
  conversations run in the background on Remote Control, so you can open them on
  the phone or at the PC, see what happened and take over. They outlive restarts
  of the bridge.
- **Your subscription, not the API.** The bridge refuses to start while
  `ANTHROPIC_API_KEY` is set, because Claude would then be billed per token.
  Set `CLAUDE_VOICE_ALLOW_API_KEY=1` if that is what you want.
- **Your own Claude Code settings apply**, including your permission rules.
  Nothing is pre-approved beyond them. A conversation the bridge resumes keeps
  its own permission mode, and the folders added to it, as recorded by the
  desktop app or in its transcript; one with no recorded mode gets
  `CLAUDE_VOICE_PERMISSION_MODE`. A new session starts as Claude Code starts any.
- **Risky actions wait for your yes.** Anything Claude Code would normally ask
  you about is asked of you, on the phone or in the desktop app, where you answer
  it; the assistant can tell you a session is waiting, but cannot answer for you.
- **A session that came back without its claude.ai connectors is restarted.**
  After a sleep, Claude Code can respawn a background session before the network
  is back, and it then runs without them. The bridge notices from Claude Code's
  MCP logs, and once the session is at rest and claude.ai answers, stops and
  resumes it in place, its conversation kept. A session it can't restart, or
  whose restart didn't help, is told to warn you. Sessions of the Claude
  desktop app aren't checked: the app gives them the connectors without
  those logs.
- **A session open in a terminal is never taken over.**
  - Messages are delivered into it, the way one Claude Code session messages
    another.
  - Continuing such a conversation from the bridge makes a separate copy, and
    the two then carry on independently.
  - The bridge never stops a terminal session.
- **Projects are confined** to `CLAUDE_VOICE_ROOT` and the folders you opened.
  - Every running session is listed, but one outside those folders shows only
    its name, folder and status, marked `access: "folder_not_open"`: it cannot be
    read or messaged.
  - `open_folder` opens that session's folder and everything under it, for
    good; given a full path instead, it opens a folder no session runs in yet,
    and marks it trusted in Claude Code, which won't start a session in a folder
    it never trusted. It opens nothing itself: it returns a link to the bridge's
    page, where you confirm the folder with your passkey, and only you can.
  - Some folders are never opened, inside the root or not: `.ssh`, `.gnupg`,
    `.claude`, `.config/claude-voice` and `AppData` in your home folder, and the
    system's own folders. A session there, or in a folder holding one, is listed
    as `access: "folder_closed"`, and a refusal names the closed folder.
  - One exception: a scratch folder the Claude desktop app made for a quick
    session (`…\Claude-Data\…\scratch-workspaces\…\scratch-*`) can be opened,
    one at a time; nothing above it opens.
  - Why, and what it costs: [ADR-CV-101](decisions/ADR-CV-101-folders-outside-the-root-are-opened-by-the-owner.md), [ADR-CV-102](decisions/ADR-CV-102-desktop-scratch-folders-open-and-clearer-access-names.md).

> **Know the trust boundary.** Signing in proves that the caller is *your*
> assistant. It cannot prove that *you* said yes to a particular action. The
> assistant is told to act only on what you asked for, but a misbehaving one
> could send a session work on its own. Keep your Claude Code permission rules
> sensible, and guard the login secret like an SSH key.

## Settings

`check` says whether the bridge could start, without starting it. It also asks
Claude Code whether it is signed in. When something is missing, it says how to
fix it, and when all is well it prints `ready to serve`. `check --json` lists
every check, for an assistant doing the setup:

```console
$ env -u ANTHROPIC_API_KEY -u CLAUDE_VOICE_ALLOW_API_KEY CLAUDE_VOICE_ROOT=no-such-folder claude-voice check
claude-voice: CLAUDE_VOICE_ROOT is not a directory: no-such-folder. Make it with `mkdir -p no-such-folder`, or set CLAUDE_VOICE_ROOT to the folder that holds your work folders.
$ env -u CLAUDE_VOICE_ALLOW_API_KEY CLAUDE_VOICE_ROOT=src ANTHROPIC_API_KEY=sk-ant-example claude-voice check
claude-voice: ANTHROPIC_API_KEY is set, so Claude would bill the API instead of your subscription. Unset it, or set CLAUDE_VOICE_ALLOW_API_KEY=1 if that is intended.
```

`check` also reads the environment file the service loads,
`~/.config/claude-voice/env`, when it exists. systemd reads that file, and so
does a shell that runs `set -a; . ~/.config/claude-voice/env`. A line the two
would read differently is a warning, not a stop. An unquoted value with a space
is one: the shell runs its second word as a command. So is an unquoted shell
character (`` $ ` ; & | < > ( ) `` and quotes, a backslash, or `#` after a
space), an unclosed quote, or a line that is not `KEY=value`. Each warning names
the line and its KEY, never the value:

<!-- not run: needs an environment file with a mistake in it -->
```
claude-voice: note: env line 4 (SOME_KEY): the value has a space and no quotes. Put the value in double quotes: SOME_KEY="…"
```

The bridge logs the same lines as warnings when it starts, and starts anyway.

`serve` runs it. Over HTTP it refuses to start without a login secret:

```console
$ env -u ANTHROPIC_API_KEY -u CLAUDE_VOICE_TOKEN CLAUDE_VOICE_ROOT=src claude-voice serve --transport http
claude-voice: CLAUDE_VOICE_TOKEN must be set to serve over HTTP. Make one with `export CLAUDE_VOICE_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')`. The bridge and the phone hook read it from ~/.config/claude-voice/env; a session the bridge starts is given none, so inside one this check fails while the bridge is fine.
```

With a secret it listens on `http://127.0.0.1:8811/mcp`:

<!-- not run: it serves until stopped -->
```
export CLAUDE_VOICE_ROOT=~/src
export CLAUDE_VOICE_TOKEN=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
uv run claude-voice serve --transport http
```

`serve --transport stdio` is for a local MCP client on the same computer. It is
also the default.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CLAUDE_VOICE_ROOT` | `~/src` | Claude may only be started in folders under here |
| `CLAUDE_VOICE_TOKEN` | — | required over HTTP, at least 32 characters; it is also the login secret |
| `CLAUDE_VOICE_PUBLIC_URL` | `https://<first public host>` | the address clients reach the bridge at |
| `CLAUDE_VOICE_PUBLIC_HOSTS` | — | comma-separated hostnames the tunnel serves |
| `CLAUDE_VOICE_HOST` / `_PORT` | `127.0.0.1` / `8811` | keep it on this computer and tunnel in |
| `CLAUDE_VOICE_LOCAL_PORT` | `8812` | the local port, always on `127.0.0.1` and never forwarded; the laptop's own page opens here. The bridge's request log shows `127.0.0.1` for every forwarded request, which is expected |
| `CLAUDE_VOICE_COURIER_NAME` | `Owner via claude-voice` | the sender name a session sees when the voice messages it, e.g. `Owner via stemmen` |
| `CLAUDE_VOICE_UI_ORIGINS` | — | comma-separated origins of a companion app served elsewhere, allowed to call the [event API](docs/event-api.md) across sites |
| `CLAUDE_VOICE_UI_DIR` | — | a folder with a companion app's built files, served at `/ui/` |
| `CLAUDE_VOICE_PERMISSION_MODE` | `default` | the permission mode for conversations that have none recorded, e.g. `auto` to match the desktop app |
| `CLAUDE_VOICE_PROTECTED_PLACES` | — | comma-separated absolute paths, e.g. `/snapshots, /boot`. With it set, a background session whose command Claude Code couldn't tell the effect of may write it out and run it without asking you, if it only works with files on this computer and changes nothing in those places ([how](docs/owner-confirmation.md)). Unset, it may do so only for a command that deletes nothing and writes only its own work's files |
| `CLAUDE_VOICE_SECRET_PLACES` | — | comma-separated absolute paths of this computer's own secret places, each closed to the side session with all it holds, on top of the bridge's list; one with a wildcard or a bracket is ignored, with a warning in the log |
| `CLAUDE_VOICE_DB` | `~/.local/state/claude-voice/bridge.db` | where sessions and events are kept |
| `CLAUDE_VOICE_PROOF` | — | `1` marks a bridge started for a test or a proof. It starts no plugins, whatever the settings list, and its health answer says `proof: true`. Give it a spare port and a database of its own, such as `CLAUDE_VOICE_PROOF=1 CLAUDE_VOICE_PORT=8899 CLAUDE_VOICE_DB=/tmp/proof.db claude-voice serve --transport http` |
| `CLAUDE_VOICE_ENV_FILE` | `~/.config/claude-voice/env` | the environment file `check` and the bridge look over for lines a shell would misread |
| `CLAUDE_VOICE_ACCESS_TOKEN_SECONDS` | `3600` | how long a sign-in's access token lasts before the app must refresh it; set it to a week (`604800`) on a computer that sleeps, since the Claude app gives a connector up after about an hour of failed refreshes |

### Signing in

`GET /healthz` answers anyone. `/mcp` needs one of two things:
- an **OAuth access token**, which is how phone apps connect;
- the **login secret** itself, sent as `Authorization: Bearer …`, for local tools.

When an app connects, it registers itself and sends you to a sign-in page on
the bridge. You type the login secret there once.
- Each sign-in attempt allows five tries.
- Starting a new attempt does not start the count again: after five wrong
  secrets in ten minutes, across every attempt, the page refuses every try,
  the right secret too, for ten minutes. Apps already signed in keep
  working; only a new sign-in waits.
- A lockout within a day of the last one lasts twice as long: ten minutes,
  then twenty, forty and so on, up to a day. A day without a lockout starts
  again from ten minutes. The page says how long is left.
- The bridge keeps the lockout and the count of wrong secrets only in
  memory, so restarting the bridge ends a lockout at once.
- Anyone may register an app, so the bridge keeps no endless list of strangers:
  an app that never signs in is forgotten after an hour; while twenty such apps
  wait, registering stops; and while twenty sign-ins are open, a new one is
  refused until they expire ten minutes later. Apps already signed in are never
  affected.
- Access tokens last an hour.
- Refresh tokens last 90 days and are replaced each time they are used. A replaced one
  still works for a minute, because an app may refresh twice at once.
- Tokens are stored only as hashes.

## Run it as a service and reach it from the phone

This step needs Linux with systemd; on macOS, run `claude-voice serve
--transport http` in a terminal for now. The script lives in the repository,
so clone it first:

<!-- not run: installs a system service on the reader's computer -->
```
git clone https://github.com/roykollensvendsen/claude-voice && cd claude-voice
deploy/install.sh
journalctl --user -u claude-voice -f
```

The script installs a user service that starts with your login. It also writes
a fresh login secret to `~/.config/claude-voice/env`, readable only by you.

The phone needs a public HTTPS address. With Tailscale, first enable Funnel for
the machine in the admin console, then:

<!-- not run: changes the reader's Tailscale configuration -->
```
tailscale funnel --bg --https=443 http://127.0.0.1:8811
```

The bridge is then at `https://<machine>.<tailnet>.ts.net/mcp`. Use port 443:
claude.ai could not reach the bridge on port 10000.

In the Claude app, add a custom connector with that address and connect. Then
set the tools to *always allow*, so the app does not ask before each one.
Nothing that needs your own OK rests on those approvals: opening a folder and a
session's request for your OK are confirmed with a passkey on the bridge's own
page. Add one with `claude-voice passkey add`, which prints a one-time link to open
on your phone; the page answers only from your own network (the tailnet here).
The passkey works only at the address in the link, so `add` refuses until
`CLAUDE_VOICE_PUBLIC_URL` or `CLAUDE_VOICE_PUBLIC_HOSTS` is set, as for the bridge.
`claude-voice passkey list` shows the passkeys added so far, each with its id, and
`claude-voice passkey remove <id>` removes one; an id it doesn't know is refused:

```console
$ claude-voice passkey remove no-such-id
claude-voice: no passkey 'no-such-id'; `claude-voice passkey list` shows their ids
```

ChatGPT on a Plus plan could not connect to a custom MCP server from Android at
the time of writing.

To restart the service on purpose, say why, so `health` can tell the voice:

```console
$ claude-voice restart --why "a new plugin" --dry-run
claude-voice: would note a planned restart "a new plugin", then run: systemctl --user restart claude-voice
```

Without `--dry-run` it writes the reason to `~/.local/state/claude-voice/restart-reason.json`
and restarts. `update_bridge` writes one too, with the commits it moved between.
The next start reads the file and deletes it. `health` then gives `last_restart`
as `at`, `reason`, `by`, `changes` (commits since the start before), `from`, `to` and
`note`. The note is the `--why` text, cut to one line of at most 120 characters.
A note over ten minutes old is ignored, and the log says so. The reason is one of these:

- `planned`, `update` or `rollback`, from a reason file under ten minutes old;
- `crash`, when systemd started it again by itself;
- `boot`, when the computer has been up under five minutes;
- `unplanned`, for anything else, such as a plain `systemctl --user restart`.

### Keep a project board in step

`deploy/install.sh` also installs a timer that runs `claude-voice tracker sync` every five
minutes, apart from the bridge. It keeps a GitHub project board in step with the open pull
requests and issues of the repositories linked to that board. It uses your own `gh` login,
which needs the `project` scope. Without a board in the settings file, a run does nothing:

```console
$ claude-voice tracker sync --dry-run
claude-voice: no [tracker] board in the settings file; nothing to sync
```

To use it, name the board in `~/.config/claude-voice/config.toml`. `project_id` is the board's
node id, which `gh project view <number> --owner <you> --format json` shows as `id`:

```toml
[tracker]
owner = "your-login"
board = 7
project_id = "PVT_..."
waiting = "Waiting on you"  # the column for what waits on you
owner_merges = ["risky"]  # the tiers whose ready pull requests wait on you to merge
```

The board needs a Status field with the columns Backlog, To do, In progress, Waiting for
review, Being reviewed, Changes requested, Ready to merge, the waiting column, Blocked and
Done. It may have a Health field with one option, Stalled, and a "Blocked by" text field. A
run reads the board and the open work in two queries, and sends only what changed. It writes
no text: it adds existing pull requests and issues and sets their Status and Health, on that
board only. A column the board does not have is left alone.

- A draft pull request goes in **In progress**.
- A ready pull request is placed by the reviewers' verdict files at its current head and by
  its checks. It moves through **Waiting for review**, **Being reviewed** and **Changes
  requested** to **Ready to merge**. A risky one goes in the waiting column instead, since
  you merge it. Nobody merges because of a column: the merge checks the verdicts again.
- An open issue with someone assigned goes in **In progress**. Unassigned again, it goes back
  to **To do**.
- An outside issue you have not labelled or answered yet goes in the waiting column.
- **Backlog**, **To do** and **Blocked** are moved by hand, and stay. So does your own issue
  moved to the waiting column.
- Merged or closed work goes in **Done**.
- Work that has gone quiet is flagged **Stalled** in Health. So is Blocked work with no reason.

A reviewer starting a review claims it in its own verdict file, keeping the file's notes:

```console
$ claude-voice tracker claim demo-12.quality.json --by nobody --head 0000000000000000000000000000000000000000
claude-voice: Refused: give your own verdict file's name, --by with your reviewer name, and --head with the full 40-character sha.
```

When fewer than 500 GraphQL points are left, a run does nothing, and the journal
(`journalctl --user -u claude-voice-board`) says so once.

### Check a yes the support role recorded

A support session records each decision of yours as one line in
`~/.local/state/claude-voice/decisions.jsonl`, with the uuid of the turn that holds your words.
Before acting on one, the manager checks it against support's own transcript:

```console
$ claude-voice decisions check no-such-uuid --head 0000000000000000000000000000000000000000
claude-voice: Refused: there is no decision line with that uuid.
```

The check accepts a line only when the turn is yours. That means typed in support's own
window, or carried from the voice by the bridge's own courier. The quote must be all of your
words in that turn, not a part of them. Support's question just before it must name the item,
the action and the sha. The item must still be at that sha, given in full, and each uuid
counts once. Support's transcript is read only from the folder the bridge started it in. A
support session started before the bridge recorded that folder is refused until it is started
again with `start_role`. Every check is logged to `decision-checks.jsonl` beside it, for you to read after.
The reasons are in `src/claude_voice/decisions.py`.

### Why the day's boxes came

The bridge logs why each permission box reached you, one line per box in
`~/.local/state/claude-voice/boxes.jsonl`. Each night the manager reads the day's boxes,
grouped with counts, and one proposal for each group to make it go away:

```console
$ claude-voice boxes --day 1999-01-01
No boxes reached the owner on 1999-01-01.
```

The report only proposes, and writes nothing. Without `--day` it reports yesterday, in local
time. The causes are in docs/permissions.md, "Why a box came".

## Answer questions and approvals from the phone

With the companion app open, a session's choice box or permission prompt can be
answered on the phone instead of at the terminal. A hook in your Claude Code
settings hands it to the bridge; with the app closed it steps aside and the box
shows in the terminal as before. Install it once:

<!-- not run: changes the reader's Claude Code settings -->
```
claude-voice phone-hook install
```

The hook runs as you on every tool call, so it is installed only from the clone that
`[paths] claude_voice` names in `~/.config/claude-voice/config.toml`. That clone must be
a main checkout, not a linked worktree, which a session may change. Its HEAD must be on
main, with the hook file as committed. The hook line names that clone's file, wherever
the command itself runs from. The hook goes into `~/.claude/settings.json`, or into the
clone's `.claude/settings.local.json` when you name it; any other file is refused:

```console
$ claude-voice phone-hook install /tmp/elsewhere.json
claude-voice: refused: /tmp/elsewhere.json is neither ~/.claude/settings.json nor <clone>/.claude/settings.local.json. Nothing was written.
```

It merges two hooks into the settings file, keeps everything already there, and saves
the old file as `settings.json.bak`. A refusal writes nothing. The hooks run the file
itself with the system's `python3 -I -S`, so they load nothing but the standard
library. Running it again replaces an older phone hook line. The hook's own
`--install` no longer installs; it names this command. The app and the API answer
only this computer and the tailnet, behind the login, and every answer is
logged. Anyone signed in to the app can approve commands on this computer, so
sign in only on your own devices.

Only a prompt reaches the phone. In Claude Code's auto mode, most actions are
decided without asking, and an action its safety check refuses is simply
refused: there is nothing to answer, on the phone or anywhere else. To have such
an action asked about instead, list it under `ask` in your settings. That is a
choice for each owner. For example, to be asked before a force push rather than
have it refused:

<!-- not run: a settings example, not commands -->
```json
{ "permissions": { "ask": ["Bash(git push --force-with-lease *)"] } }
```

Keep the patterns narrow. An `ask` rule is a door the phone can open, and
anyone signed in to the app holds the key. Put a rule meant only for you in a
project's `.claude/settings.local.json`, which stays out of git, rather than in
its shared `.claude/settings.json`.

## Where your clones are

The bridge works out where the project's repositories are, on GitHub and on
this computer, and the defaults suit a clone of this repository with the
companion app next to it. To change any of it, for example to work from a fork
or to keep the clones elsewhere, write `~/.config/claude-voice/config.toml`
(another file can be named in `CLAUDE_VOICE_CONFIG`):

<!-- not run: a configuration example, not commands -->
```toml
voice_instructions_file = "~/.config/claude-voice/voice-instructions.md"  # your own rules for the voice

[repos]
claude_voice = "roykollensvendsen/claude-voice"        # the project, on GitHub
claude_voice_ui = "roykollensvendsen/claude-voice-ui"
fork = "you/claude-voice"                               # your fork, if you have one

[paths]
claude_voice = "~/src/claude-voice"          # default: the clone the bridge runs from
claude_voice_ui = "~/src/claude-voice-ui"    # default: next to it
ui_dist = "~/src/claude-voice-ui/dist"       # default: inside it; CLAUDE_VOICE_UI_DIR wins
contribute = "~/src/claude-voice"            # the contribute session's clone; default: claude_voice
claude_voice_mobile = "~/src/claude-voice-mobile"  # the phone app's clone; default: next to it

[sessions]
remote_control = true                        # a started session can be opened in the Claude app
launch = "background"                        # or "terminal"
terminal_command = "kitty --directory {cwd}" # default: gnome-terminal, kgx, konsole or xterm, the first found
max_workers = 12                             # no builder starts while this many Claude Code sessions run; default: no cap

[budgets]                                    # seconds each kind of client is answered within
claude_app = 8
voice_app = 120
default = 60
```

A session the bridge starts runs in the background with Remote Control, so you
can open it on your phone or at the PC, with no terminal needed. With
`launch = "terminal"` it opens in a terminal window on your desktop instead, so
you can watch it and type into it; without a desktop that is tmux (`tmux attach`
reaches it), and with no terminal at all it falls back to the background. The
companion app's settings page changes `remote_control` and where sessions start,
and one start can ask otherwise for `remote_control` only; the terminal command
is set only here.

Each kind of client is answered within its own time budget, set in a `[budgets]`
section. The Claude app drops a tool call after about 30 seconds, and its clock
may already have run while it reconnected, so it gets 8 (`claude_app`). The
voice app waits longer and gets 120 (`voice_app`); anything else gets
`default`, 60. A message that takes Claude Code longer to deliver is answered
"sending" and delivered in the background. Its `say` tells the caller the
message is on its way but not yet confirmed, and that wait_for_session, with
the next_after it was given, waits for its reply. A wait for a session's answer ends at the budget,
counted from the start of the call, with "still working".

Your own rules for the voice go in the file `voice_instructions_file` names,
outside this repository: which session takes your proposals, which role answers
small questions, how you like to be spoken to. The bridge adds its text to the
voice's instructions under "The owner's own rules:". Keep the setting at the top
of the file, before any `[section]`, or TOML reads it as part of that section.
Without it the voice gets the general rules only. A file that cannot be read
never stops the bridge: the log names the path and what to do. Only the first
8 KB is used, and the log says when a file was cut. A starting point, with
placeholders, is [docs/examples/voice-instructions.md](docs/examples/voice-instructions.md).
The file is read when the bridge starts, so restart it after a change.

The update works in `claude_voice`. The contribute session works in
`contribute`, and sends its pull request to `repos.claude_voice`; it may push
only to your `fork`. The doctor checks that every folder exists, is a clone,
and points at the right repository or your fork, and says how to fix it if not.

## Send a change back

Ask the bridge for a *contribute* session, by voice or in the companion app,
and say what you want changed. It works in your own clone, makes a fork under
your GitHub account if needed, runs the tests and opens a pull request here. It
cannot push to this repository itself. [CONTRIBUTING.md](CONTRIBUTING.md) has
the rules it follows, which apply to any change.

A guard checks every push the session makes, by remote name, by address, and
by any setting given on the command or in the environment. When this repository
is your own, you can let a role work in it directly: add
`push_mode = "own-clone"` to the role in your own roles file. The guard then
checks that the clone pushes to the role's `upstream`, refuses the push when it
does not, and asks you before every other push. Only your own roles file turns
this on; the clone, the environment and the command cannot.

## Develop

[CONTRIBUTING.md](CONTRIBUTING.md) has the gates and how a change is made. Once
per clone, `uv run claude-voice permissions` gives Claude Code the rules for the
voice repositories: what it may run without asking, what it must ask about
first, and what it may never run ([docs/permissions.md](docs/permissions.md)). In short:
- Tests are written first, and run against a scripted stand-in for Claude, so
  they need no account.
- A separate set runs against a real signed-in Claude Code. It uses a little of
  the subscription and never runs in CI:

<!-- not run: needs a signed-in Claude Code and spends subscription quota -->
```
uv run pytest -m e2e
```

## Skills

A skill is a set of written steps that Claude Code follows for one kind of
task. These come with the clone, in `.claude/skills/`, and Claude Code offers
them as soon as you open it in this folder; type `/` to see them by name.

| Skill | When it is used | What it does |
| --- | --- | --- |
| `plugin` | Making, joining, reviewing or backfilling a voice plugin | Builds a plugin from the template, brings it into the team, and checks it against numbered rules |
| `write-plugin` | A session that still has the old name loaded | Points to `plugin`; removed in the next release |
| `code-quality` | A measure on the code-health page is amber or red | Measures it locally, fixes the worst one test-first and lands the fix |
| `write-commit` | Every commit and every pull request description | Writes the message for a reader who has never seen the project |
| `review-contribution` | A pull request comes from outside the project | Reviews it, runs its code only in a sandbox, merges it and thanks the author |
| `batch` | Building, rebuilding, merging or deploying a batch of approved changes | Gives the builder's and the manager's steps, and links to the guide for the reasons |
| `org-chart` | Sessions that belong together should show as one programme | Writes the programme file the bridge's org chart reads, after the owner's yes |
| `manage` | You are the session the owner talks to about the bridge and its plugins | Keeps the overview, passes decisions on and collects the owner's questions |

The last two are for running several sessions as an organisation, and are
optional.

## Plugins: other local tools for the voice

A plugin is another MCP server on this computer whose tools the voice may call
through the bridge, behind the same sign-in. Nothing changes until you add one.
Name it in the settings file, with the tools the voice may call; any other
tool it has stays out of reach:

<!-- not run: a configuration example, not commands -->
```toml
[plugins.garage]
command = "uv"
args = ["run", "garage-door-mcp", "--secrets-file", "firmware/secrets.yaml", "--host", "192.168.0.46"]
cwd = "~/garage-door"
tools = ["garage_status", "garage_request", "garage_confirm"]
timeout = 30          # seconds a call may take
branch = "main"       # the branch its checkout follows, for approving by voice (default main)
```

Then approve it by typing its name. A bridge that is running picks the approval up
within a few seconds and offers the plugin's tools without restarting; connected
clients are told the tool list changed:

<!-- not run: it asks for typed input -->
```
claude-voice plugins approve garage
```

The approval covers exactly that command, folder, branch and list of tools, what each
tool takes as the plugin describes it then, and every word the voice reads from the
plugin: each tool's description and the plugin's own instructions. Once approved, the
command starts the plugin and prints those inputs and words. Move its command, folder
or branch, and the plugin stops until it is approved again. Add a tool, or let the
plugin give a tool a new input or rewrite what a tool says, and only that tool waits:
the others stay offered. You hear about a waiting tool once, and `health` and the work
page list it until you approve it. A change to the plugin's own instructions reaches
every tool, so all of them wait. The bridge logs why each one waits.
`claude-voice plugins list` starts each plugin and checks it the same way, so it says
`approved` only when a restart would offer the plugin's tools. The bridge never holds a plugin's secrets:
the plugin reads its own, and starts with only a small default environment. Each
plugin runs as a process of its own, started again after a failure, and a call
that runs past `timeout` is cut off. Its tools reach the voice named after it
(`garage_status`), its safety rules stay inside it, and the health report shows
each plugin's state.

Once a plugin is approved, three things can happen to it
([ADR-CV-010](decisions/ADR-CV-010-a-known-plugin-is-approved-again-by-voice.md)):

- **New code, the same tools taking the same inputs.** It runs without asking, and
  the log names the commit. `plugin_restart` starts one plugin again with its new
  code, without restarting the bridge or dropping the call. The new one must list
  its tools within 60 seconds, or its own `timeout` when that is longer. If it does
  not, it counts as not started, never as changed: the one running stays offered,
  and the voice says to try again.
- **A tool added, removed, taking new inputs, with a changed read-only mark, or with
  new words for the voice in its description or the plugin's instructions.** You
  can type the approval as above, or approve it by voice in **developer mode**. You
  switch that on by voice: the voice asks, you say yes. It ends by itself after eight
  hours, can be switched off at once from anywhere, and `health` and the work page
  show it. The voice then names each changed tool and approves on your yes. It works
  only from the Claude app, never from a program on this computer, and only when the
  plugin's checkout is clean and at the tip of the branch it follows (`branch`) as
  GitHub has it. The bridge asks GitHub when the question is asked and again at your
  yes, for the repository in its own list of known plugins; if GitHub cannot be
  read, you type the approval instead. Any file git does not know about counts as
  unclean, a backup included, so keep such files out of the plugin's folder or list
  them in its `.git/info/exclude`.
- **A new plugin, or a new command, folder or branch.** Always typed, as above.

To take an approval back, run `claude-voice plugins revoke garage`. A running bridge
stops offering the plugin's tools within a few seconds, and it waits for a typed
approval again.

An approval written by an older version of the bridge did not cover the words the
voice reads. So after upgrading, every plugin waits for one more approval, typed as
above or by voice in developer mode, because its command and folder are still known.
Until then its tools are not offered, and `claude-voice plugins list` says `tools changed`.

An approval from before the branch counted is given the branch your settings name
now, once, at the bridge's first start after the upgrade, so no plugin stops. You
hear in one line which plugins that put on a branch other than main; if one is wrong,
take it back with `claude-voice plugins revoke`
([ADR-CV-020](decisions/ADR-CV-020-a-plugins-tools-come-from-its-manifest-and-wait-alone.md)).

### Changing a plugin's tools

A plugin's tools come only from its own manifest. When a plugin gains a tool, this
sets its list in the settings file, with no list typed:

<!-- not run: it changes the bridge's settings file -->
```
claude-voice plugins tools weather --from-manifest
```

It reads the manifest in the plugin's checkout, which must be clean and level with
the branch it follows, and refuses when the manifest names another plugin or command.
It adds only the tools new to the manifest since you last approved the plugin, so a
tool you left out stays out, and it removes the tools the manifest dropped. Each
approval keeps the manifest's list for that comparison, so the command asks for one
approval first on a plugin approved before this. It keeps a copy of the settings
file in `~/.local/state/claude-voice/backups/bridge-config/` and prints how to put it
back. It never approves: a new tool waits for you, as above.
`claude-voice plugins set <name> tools …` is refused and points here.

### Installing a plugin in one command

A plugin that ships a manifest ([docs/plugin-manifest.md](docs/plugin-manifest.md))
is installed from its checkout in one go, instead of the steps above by hand:

<!-- not run: it asks for typed input -->
```
claude-voice plugins install fuel --from ~/fuel-mcp --dry-run   # shows each change, writes nothing
claude-voice plugins install fuel --from ~/fuel-mcp             # does it, step by step
```

Each step is numbered and names the file it changes:

1. It reads the manifest. The checkout must be a clean git checkout on the
   manifest's branch. If the folder is missing, it prints the `git clone` command
   for you to run; it never fetches anything itself.
2. It adds the plugin's entry to the settings file, after a backup. The entry is
   written as TOML by a library, so no text in the manifest can add another table, and
   the result must read back as your old file plus exactly that entry. If an entry by
   that name is already there and differs, it changes nothing and shows the
   difference for you to edit by hand.
3. When the plugin uses the shared home position and there is none yet, it asks for
   it, as `home set` does.
4. It writes the plugin's own config to `~/.config/<dir>/config.toml`, from the default
   the plugin ships, and asks only for the values the manifest marks as yours, without
   showing them. A config that is already there is kept. It writes nowhere else: never
   through a symlink, never outside that folder, never inside a git repository, and it
   asks first when no known plugin uses the folder.
5. It ends with the usual typed approval, or says the plugin is already approved.

The summary at the end lists each file it changed, where the backup is and the exact
command that undoes it. A second run changes nothing. A dry run shows each file's
difference with your values masked, and asks nothing. It asks you questions, so it
runs only in a terminal of your own:

```console
$ claude-voice plugins install fuel --from ~/fuel-mcp
claude-voice: plugins install asks you questions; run it in a terminal of your own, not from Claude Code or through a pipe.
```

A plugin of your own that needs no answer from you can be installed with no one at a
terminal, by a session as well:

<!-- not run: it changes the bridge's settings file -->
```
claude-voice plugins install weather --no-ask
```

It runs only for a plugin in the bridge's list of known plugins
(`src/claude_voice/known_plugins.toml`), from its folder in your home, named after its
repository. The checkout must be clean, level with its branch, and push only to that
repository. And install must have nothing to ask: a home position and a plugin
config that are already there count, and a plugin key is the plugin's own step,
printed for you at the end. Otherwise it refuses before writing anything and names
the command for you to run. It writes the same settings entry as above, with the same
backup and undo line. It never approves: you type `claude-voice plugins approve
weather`, as for any new plugin.

To list them:

```console
$ claude-voice plugins
No plugins in the settings file.
```

### One home position for every plugin

A plugin that needs to know where home is, such as a weather or fuel price plugin,
reads one shared file: `~/.config/claude-voice-home/home.toml`, readable by you
alone. It holds only `lat` and `lon`, rounded to 2 decimals (about 1 km), and it is
outside the bridge's own config and every repository. Each plugin is told the file's
path in its own config, as `home_file`, and reads it itself; the bridge passes it
nothing, and nothing looks the position up from the network.

`claude-voice home set` asks for latitude and longitude, typed or pasted from your
phone's map, without showing them. Each must be a number inside Norway (57 to 72
north, 4 to 32 east) unless you add `--anywhere`. It keeps one backup, of the file
it replaced, and prints the command that undoes the change. It refuses when the file
would land inside a git repository, as it would if `~/.config` linked into a dotfiles
repository. That check finds a `.git` folder above the file, so it cannot see a
dotfiles tool that keeps its repository elsewhere: never add
`~/.config/claude-voice-home` to a dotfiles tool such as yadm or vcsh. A folder others
could list is narrowed to owner-only, and it says so.
Every plugin sees the new position at its next read. It asks you questions, so it runs only in a terminal of your own:

```console
$ claude-voice home set
claude-voice: home set asks you questions; run it in a terminal of your own, not from Claude Code or through a pipe.
```

## Another machine

Any other computer you own can be reached through this one. It runs a small
claude-voice of its own, the agent, which this bridge calls over Tailscale; its
tools, and with sessions turned on its Claude Code sessions, reach the voice with
the machine's name in front. The agent listens on its Tailscale address only,
answers only the bridge it was paired with, and offers nothing about the bridge
itself. Setting one up, pairing it and what to do when it fails are in
[docs/other-machines.md](docs/other-machines.md).

```console
$ claude-voice agent --help
usage: claude-voice agent [-h] [--sessions] [{serve,pair,install}]

positional arguments:
  {serve,pair,install}  serve (the default), pair, or install as a service

options:
  -h, --help            show this help message and exit
  --sessions            with install: offer this machine's sessions
```

To list the machines this bridge knows:

```console
$ claude-voice machines
No machines in the settings file.
```

## Acknowledgements

- [kelno](https://github.com/kelno) measured that the Claude app drops a tool call
  after about 30 seconds, and capped waiting calls in their fork; the time budgets
  here come from that idea. Several earlier changes came from their fork too.
- [AndresSM415](https://github.com/AndresSM415) reported, with care and with fixes,
  that the sign-in could be guessed at without end and that strangers could
  register apps without limit (issues #75 and #76).

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE).
