"""Claude Code's background jobs, as the fork drives them: listing them, renaming one through its job
record, reading the permission prompt one waits on, telling which Claude Code closed on its own,
waking a former one in place, and compacting a stopped one's conversation.

These are the fork's own; they live apart from upstream's transcripts.py so a merge from upstream
doesn't meet them there.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import procs, transcripts
from .transcripts import clean_env

log = logging.getLogger("claude_voice")


def claude_cli() -> str:
    """The Claude Code program the fork runs: the one installed for the owner, found where a
    service's PATH may not reach (procs.find), else the one bundled with the Agent SDK."""
    import claude_agent_sdk

    return procs.find("claude") or str(Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude")


# Claude Code keeps one record per background session here, as <short id>/state.json.
JOBS_DIR = Path("~/.claude/jobs").expanduser()


_CSI = re.compile(r"\x1b\[[0-9;?]*([A-Za-z])")


_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


_DRAWING = str.maketrans({c: " " for c in "╌─│❯"})


_OPTION = re.compile(r"\d\. ")


def prompt_from_screen(screen: str) -> str | None:
    """The permission prompt at the end of a session's screen, as plain text, if it waits on one.

    Claude Code's screen shows the tool call it wants to run, what it would do, the
    question and the numbered answers; the drawing around them is dropped.
    """
    text = _CSI.sub(lambda m: " " if m[1] == "C" else "", _OSC.sub("", screen))
    lines = [" ".join(line.translate(_DRAWING).split()) for line in re.split(r"\r\n|\r|\n", text)]
    lines = [line for line in lines if line]
    start = max((i for i, line in enumerate(lines) if line.startswith("● ")), default=None)
    options = [i for i, line in enumerate(lines) if _OPTION.match(line)]
    if start is None or not options or options[-1] < start:
        return None
    block = lines[start : options[-1] + 1]
    block[0] = block[0][2:]
    return "\n".join(block)[:800]


def pending_prompt(job_id: str) -> str | None:
    """The permission prompt a background session waits on, read from its screen (`claude logs`)."""
    import subprocess

    try:
        out = subprocess.run(
            [claude_cli(), "logs", job_id],
            capture_output=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return prompt_from_screen(out.stdout.decode("utf-8", errors="replace"))


def rename_job(session_id: str, name: str, jobs_dir: Path = JOBS_DIR) -> None:
    """Give a background session a new name through its job record, as Claude Code allows.

    A running background session watches its job record and renames itself at once when another
    process writes a new name there; waking it again starts it with the record's saved flags, so
    the name in `--name` is changed too. The record is replaced whole, never half-written.
    """
    found = _job_record(session_id, jobs_dir)
    if found is None:
        raise FileNotFoundError(f"no job record for {session_id}")
    path, record = found
    record["name"], record["nameSource"] = name, "user"
    flags = record.get("respawnFlags")
    if isinstance(flags, list) and "--name" in flags[:-1]:
        flags[flags.index("--name") + 1] = name
    _replace_record(path, record)


def on_bridge(session_id: str, jobs_dir: Path = JOBS_DIR) -> list[str]:
    """Have a background session's next wake give it back the Remote Control link and the relay
    channel it ran with, through its job record's saved flags; the flags the record had to gain.

    A session sent to the background from a window with /bg took that window's Remote Control link
    and the relay's plugin with it, but Claude Code saved neither flag for it, so a wake brought it
    back with no link to open it from the Claude app, and no channel for the relay's messages
    (2026-12-08, the Viper session). Only what a session had comes back: one kept off Remote Control
    or the channel stays so (the review of 2026-12-08).
    """
    found = _job_record(session_id, jobs_dir)
    flags = found[1].get("respawnFlags") if found else None
    if found is None or not isinstance(flags, list):
        return []
    path, record = found
    added = []
    # Its record keeps the link's id once it has had one. Claude Code saves the flag bare.
    # RULE: a woken session that had a Remote Control link gets it back
    if record.get("bridgeSessionId") and "--remote-control" not in flags:
        flags.insert(0, "--remote-control")
        added.append("--remote-control")
    # RULE: a woken session whose settings enable the relay's plugin gets its channel
    if "--channels" not in flags and (at := _relay_enabled_at(flags)) is not None:
        # --channels takes a list, which the flag after it, --settings here, ends.
        flags[at:at] = ["--channels", f"plugin:{transcripts.CHANNEL_PLUGIN}"]
        added.append("--channels")
    if added:
        _replace_record(path, record)
    return added


def _relay_enabled_at(flags: list[Any]) -> int | None:
    """Where saved flags hold `--settings` with the relay's plugin enabled inline, or None. A
    settings file, or settings that don't enable it, are left as they are."""
    if "--settings" not in flags[:-1]:
        return None
    at = flags.index("--settings")
    try:
        settings = json.loads(str(flags[at + 1]))
    except ValueError:
        return None
    enabled = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    return at if isinstance(enabled, dict) and enabled.get(transcripts.CHANNEL_PLUGIN) is True else None


def _job_record(session_id: str, jobs_dir: Path) -> tuple[Path, dict[str, Any]] | None:
    for path in jobs_dir.glob("*/state.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and record.get("sessionId") == session_id:
            return path, record
    return None


def _replace_record(path: Path, record: dict[str, Any]) -> None:
    """Write a job record whole, never half-written, since Claude Code reads it as it runs.

    Escaped as ASCII, so a text Claude Code cut in the middle of an emoji, which it saves as a lone
    "\\ud83d" that UTF-8 can't encode, is written back as it came (the second review of 2026-12-08).
    """
    fresh = path.with_name("state.json.rename")
    # RULE: a record with a cut emoji is written back as it came
    fresh.write_text(json.dumps(record, indent=2), encoding="utf-8")
    os.replace(fresh, path)


# Claude Code's background manager writes here when it starts and closes background sessions.
DAEMON_LOG = Path.home() / ".claude" / "daemon.log"


_RETIRE = re.compile(r"^\[(\S+?)\] \[bg\] bg retire (\S+?):(.*)$")


_SPAWN = re.compile(r"\[bg\] bg spawned (\S+)")


_SPAWNED_AT = re.compile(r"^\[(\S+?)\] \[bg\] bg spawned (\S+)")


_SETTLED_AT = re.compile(r"^\[(\S+?)\] \[bg\] bg settled (\S+)")


# How a wake names the session it started: "claude attach <short id>" among the commands it prints.
_ATTACH = re.compile(r"claude attach (\S+)")


def settled_since(short: str, since: str, log: Path = DAEMON_LOG) -> bool:
    """Whether Claude Code's daemon has settled background session `short` (a session id's first
    8 characters) since `since` (stamp): only then may it be woken in place. A wake that came
    17 ms sooner started a new, empty session instead (2026-11-30, ledger F271)."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    return any((m := _SETTLED_AT.search(line)) and m.group(2) == short and m.group(1) >= since for line in lines)


def woken_as(printed: str) -> str | None:
    """The short id of the session a wake started, from what it printed; None when it named none."""
    m = _ATTACH.search(printed)
    return m.group(1) if m else None


def stamp(at: datetime | None = None) -> str:
    """A time, now by default, as Claude Code's daemon log stamps its lines (UTC, to the millisecond),
    so the two compare as text."""
    return (at or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def spawned(log: Path = DAEMON_LOG) -> dict[str, str]:
    """When Claude Code last started or woke each background session, by short id: the log line's
    time stamp (stamp)."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    return {m.group(2): m.group(1) for line in lines if (m := _SPAWNED_AT.search(line))}


#: How long after its spawn a background session Claude Code hasn't listed yet is taken for still
#: starting. One with a long conversation was listed 20 to 25 s after its wake (2026-11-30, F285).
STARTING_SECONDS = 120


def still_starting(
    short: str, log: Path = DAEMON_LOG, now: datetime | None = None, booted: float | None = None
) -> bool:
    """Whether Claude Code spawned background session `short` less than STARTING_SECONDS ago and
    hasn't settled it since. Such a session is running or still coming up, so waking it again
    could start a second copy. A spawn from before the system started (`booted`, a Unix time,
    the system's own by default) is not one: a shutdown kills the session without a settled
    line, and the bridge's wake at start, which runs once, would leave it down for good (the
    second review of 2026-12-05). After a Windows shutdown with Fast Startup, the boot time stays
    that of the start before, so such a spawn still counts there."""
    at = spawned(log).get(short)
    recent = stamp((now or datetime.now(UTC)) - timedelta(seconds=STARTING_SECONDS))
    # RULE: a spawn from before the system started is not still starting
    since_boot = stamp(datetime.fromtimestamp(procs.booted() if booted is None else booted, UTC))
    return at is not None and at >= max(recent, since_boot) and not settled_since(short, at, log)


@dataclass(frozen=True)
class Closed:
    """A closed background session: why, as told to the relay, when, and by whom, if anyone."""

    why: str  # "for low memory" or "while idle"
    at: str  # the log line's time stamp, UTC
    by: str = "Claude Code"  # empty for one nobody closed on purpose (parking.left_down)


def closed_by_claude_code(log: Path = DAEMON_LOG) -> dict[str, Closed]:
    """The background sessions Claude Code closed on its own and that haven't run since, by short id
    (a session id's first 8 characters). It closes one at rest a while after it last worked (8 hours
    with Remote Control), sooner when memory runs low. Their conversations are kept."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    closed: dict[str, Closed] = {}
    for line in lines:
        if m := _RETIRE.search(line):
            # RULE: a session Claude Code closed while idle is read from its log
            why = "for low memory" if "[low memory" in m.group(3) else "while idle"
            closed[m.group(2)] = Closed(why, m.group(1))
        elif m := _SPAWN.search(line):
            closed.pop(m.group(1), None)
    return closed


async def background_jobs() -> list[dict[str, Any]]:
    """Every background session Claude Code knows, finished ones too, as `claude agents` lists them:
    sessionId, cwd, name, and state (running, done, stopped, failed, ...)."""
    cli = claude_cli()
    listing = await asyncio.create_subprocess_exec(
        cli, "agents", "--json", "--all", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE
    )
    raw, _ = await asyncio.wait_for(listing.communicate(), 60)
    try:
        jobs = json.loads(raw.decode(errors="replace") or "[]")
    except ValueError:
        return []
    return [j for j in jobs if isinstance(j, dict) and j.get("sessionId")] if isinstance(jobs, list) else []


async def background_sessions() -> set[str]:
    """The ids of every conversation Claude Code has run as a background session, finished ones too."""
    return {str(j["sessionId"]) for j in await background_jobs()}


WAKE_SECONDS = 60  # how long Claude Code may take to hand a woken session to the background


def wake_command(cli: str, session_id: str) -> list[str]:
    """The command that continues a former background session in place.

    Claude Code saved that session's options in its job record (its name, Remote Control, model,
    permission mode, the relay channel) and starts it again with them. Given any other flag, it
    would start a copy of the conversation instead, so this takes nothing but the id; anything to
    change about a woken session is changed after it is running.
    """
    # RULE: a woken session is given only its id
    return [cli, "--resume", session_id, "--bg"]


async def wake_background(cwd: str, session_id: str, jobs_dir: Path = JOBS_DIR) -> str:
    """Continue a former background session in place (wake_command): a session a shutdown
    interrupted, one stopped for a compaction or a restart, or a conversation the relay attaches
    to. It comes back with the Remote Control link and relay channel it had (on_bridge). Returns
    what Claude Code printed, such as a "note:" line."""
    try:
        # RULE: a session the bridge wakes gets back its Remote Control link and relay channel
        if added := on_bridge(session_id, jobs_dir):
            log.info("wake %s: added %s to its saved flags", session_id, " and ".join(added))
    except (OSError, ValueError) as exc:
        # The wake matters more than the flags: a restart in place has already stopped the session.
        # RULE: a wake goes ahead when its saved flags can't be changed
        log.warning("wake %s: its saved flags couldn't be changed, so it wakes as they are: %s", session_id, exc)
    proc = await asyncio.create_subprocess_exec(
        *wake_command(claude_cli(), session_id),
        cwd=cwd,
        env=clean_env(os.environ),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), WAKE_SECONDS)
    if proc.returncode:
        raise RuntimeError(
            out.decode(errors="replace").strip()[-300:] or f"claude --resume --bg exited {proc.returncode}"
        )
    return out.decode(errors="replace")


COMPACT_SECONDS = 600  # how long a compaction may take before it counts as failed


def compact_command(cli: str, session_id: str, instructions: str | None = None) -> list[str]:
    """The command that compacts a stopped session's conversation in place, without a terminal:
    Claude Code runs /compact in print mode and writes the summary into the same transcript."""
    return [cli, "-p", f"/compact {instructions or ''}".strip(), "--resume", session_id]


async def compact_stopped(
    cwd: str, session_id: str, instructions: str | None = None, started: Callable[[int], None] | None = None
) -> None:
    """Compact a stopped session's conversation, as typing /compact in it would.

    The session must not be running: two processes writing one conversation would clash. Its
    PreCompact hooks run as for a /compact typed in it. `started` is told the process's id as soon
    as it runs, so a bridge restarted meanwhile can find it (ledger F361)."""

    cli = claude_cli()
    proc = await asyncio.create_subprocess_exec(
        *compact_command(cli, session_id, instructions),
        cwd=cwd,
        env=clean_env(os.environ),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    # RULE: a compaction's own process is told as soon as it runs
    if started is not None:
        started(proc.pid)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), COMPACT_SECONDS)
    except TimeoutError:
        proc.kill()
        raise RuntimeError(f"the compaction took longer than {COMPACT_SECONDS} seconds") from None
    if proc.returncode:
        raise RuntimeError(
            out.decode(errors="replace").strip()[-300:] or f"claude -p /compact exited {proc.returncode}"
        )
