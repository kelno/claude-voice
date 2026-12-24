"""Claude Code's background jobs, as the fork drives them: listing them, renaming one through its job
record, reading the permission prompt one waits on, telling which Claude Code closed on its own,
waking a former one in place, and compacting a stopped one's conversation.

These are the fork's own; they live apart from upstream's transcripts.py so a merge from upstream
doesn't meet them there.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import fable_cutoff, model_picks, procs, transcripts
from .transcript_files import transcript_path
from .transcripts import clean_env

log = logging.getLogger("claude_voice")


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
            [procs.claude_or_fail(), "logs", job_id],
            capture_output=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired):  # RuntimeError: no Claude Code found
        return None
    return prompt_from_screen(out.stdout.decode("utf-8", errors="replace"))


def rename_job(session_id: str, name: str, jobs_dir: Path = JOBS_DIR) -> None:
    """Give a background session a new name through its job record, as Claude Code allows.

    A running background session watches its job record and renames itself at once when another
    process writes a new name there. Waking it again starts it with the record's saved flags, so
    the name in `--name`, or `-n` for one started so from a terminal, is changed too. The record is
    replaced whole, never half-written.
    """
    found = _job_record(session_id, jobs_dir)
    if found is None:
        raise FileNotFoundError(f"no job record for {session_id}")
    path, record = found
    record["name"], record["nameSource"] = name, "user"
    saved = record.get("respawnFlags")
    flags = saved if isinstance(saved, list) else []
    for i, flag in enumerate(flags[:-1]):
        # RULE: a rename reaches a name saved as -n
        if flag in ("--name", "-n"):
            flags[i + 1] = name
    if isinstance(saved, list):
        # RULE: a rename reaches a name saved in one word
        saved[:] = [f"--name={name}" if str(flag).startswith("--name=") else flag for flag in saved]
    _replace_record(path, record)


def on_bridge(session_id: str, jobs_dir: Path = JOBS_DIR, transcript: Path | None = None) -> list[str]:
    """Have a background session's next wake give it back the Remote Control link and the model it
    ran with, and drop the relay channel it may have been started with, through its job record's
    saved flags; the flags the record had to gain, change or lose.

    A session sent to the background from a window with /bg took that window's Remote Control link
    with it, but Claude Code didn't save the flag for it, so a wake brought it back with no link to
    open it from the Claude app (2026-12-08, the Viper session, ledger Q204). Only what a session
    had comes back: one kept off Remote Control stays so (the review of 2026-12-08). A session the
    bridge started before it posted into the inbox (ADR-CV-111) saved the relay channel's flags,
    which name a plugin no longer there. Claude Code keeps the
    model a session started with, and not one the owner picked later in it, so a wake brought the
    shaman back on Opus after the owner had moved it to Fable (2026-12-09, ledger F376, Q207): the model
    comes from the last reply in `transcript`, so a switch is kept once a turn has run on it. It is
    saved as its family's alias, so the session comes back on the family's current model, also when
    it was started with an older one's full id; only an older version picked by hand is saved as it
    is (model_picks). A session with no model saved gets that alias too,
    and follows its family rather than Claude Code's default. The effort needs nothing: Claude Code
    keeps the saved one current.
    """
    # Read before the record, so as little time as can be passes between its read and its write.
    model = comes_back_on(transcript) if transcript is not None else None
    found = _job_record(session_id, jobs_dir)
    flags = found[1].get("respawnFlags") if found else None
    if found is None or not isinstance(flags, list):
        return []
    path, record = found
    added = _give_back_reach(record, flags) + _drop_channel(flags)
    # RULE: a woken session keeps the model it last ran on
    if _keep_model(session_id, flags, model):
        added.append("--model")
    if added:
        _replace_record(path, record)
    return added


def _give_back_reach(record: dict[str, Any], flags: list[Any]) -> list[str]:
    """Add back to saved flags the Remote Control link the session had; the flags added."""
    added = []
    # Its record keeps the link's id once it has had one. Claude Code saves the flag bare.
    # RULE: a woken session that had a Remote Control link gets it back
    if record.get("bridgeSessionId") and "--remote-control" not in flags:
        flags.insert(0, "--remote-control")
        added.append("--remote-control")
    return added


def _drop_channel(flags: list[Any]) -> list[str]:
    """Take the relay channel out of saved flags: its --channels entry, and its plugin from inline
    settings; ["--channels"] when there was anything to take."""
    dropped = False
    if f"plugin:{RELAY_PLUGIN}" in flags:
        at = flags.index(f"plugin:{RELAY_PLUGIN}")
        # --channels takes a list, ended by the next flag: alone in it, the flag goes too.
        alone = at > 0 and flags[at - 1] == "--channels" and (at + 1 == len(flags) or str(flags[at + 1])[:1] == "-")
        # RULE: a woken session loses the relay channel it was started with
        del flags[at - (1 if alone else 0) : at + 1]
        dropped = True
    if "--settings" in flags[:-1]:
        at = flags.index("--settings") + 1
        try:
            settings = json.loads(str(flags[at]))
        except ValueError:
            settings = None
        enabled = settings.get("enabledPlugins") if isinstance(settings, dict) else None
        if isinstance(enabled, dict) and RELAY_PLUGIN in enabled:
            del enabled[RELAY_PLUGIN]
            if not enabled:
                del settings["enabledPlugins"]
            flags[at] = json.dumps(settings)
            dropped = True
    return ["--channels"] if dropped else []


#: How much of a transcript's end is read for the model of its last reply. That reply sat well within
#: this in every transcript on the owner's PC with one (2026-12-23); past it, the saved model is kept.
RAN_ON_TAIL = 4 * 1024 * 1024

#: The model aliases Claude Code resolves to a family's current model: the one named in
#: ANTHROPIC_DEFAULT_OPUS_MODEL and the like when it is set, or else the newest it knows.
FAMILY_ALIASES = ("fable", "opus", "sonnet", "haiku")


def last_ran_on(transcript: Path) -> str | None:
    """The model that wrote the last reply in a conversation; None when its end holds none.

    Read from the replies, not from the request entries Claude Code writes beside them: those tell a
    session's own turns from a /compact run's only in a terminal or background session. In the desktop
    app both are marked sdk, and some versions write none. A compaction's summary is no reply, but its
    run answers a message queued meanwhile, so compact_stopped keeps it on the session's family."""
    reply = _last_reply(transcript)
    if reply is None:
        return None
    # temporary, off unless config.toml sets it
    return fable_cutoff.applied(reply["message"]["model"], reply.get("timestamp"))


def comes_back_on(transcript: Path) -> str | None:
    """What a session is resumed on: the alias of the family its last reply came from, or that
    reply's very version when the owner picked it by hand; None when the conversation names none."""
    ran = last_ran_on(transcript)
    if ran is None:
        return None
    try:
        picked = model_picks.picked_by_hand(transcript, ran)
    except Exception as exc:
        # RULE: a resume keeps its model family when a pick can't be looked for
        log.warning("%s: whether %s was picked by hand couldn't be read: %s", transcript.stem, ran, exc)
        picked = False
    # RULE: an older version picked by hand is kept across a resume
    return ran if picked else by_family(ran)


def last_ran_at(transcript: Path) -> str | None:
    """The effort the last reply in a conversation was written at, which Claude Code notes on each
    reply; None when its end holds no reply, or that reply names no effort Claude Code would take."""
    effort = (_last_reply(transcript) or {}).get("effort")
    # Claude Code refuses to start on an effort it doesn't know, and the session wouldn't come back.
    # RULE: an effort Claude Code doesn't know is left out of a resume
    return effort if effort in transcripts.EFFORTS else None


def _last_reply(transcript: Path) -> dict[str, Any] | None:
    """The last of a session's own replies within its conversation's end, or None."""
    try:
        with transcript.open("rb") as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - RAN_ON_TAIL))
            tail = f.read()
    except OSError:
        return None
    lines = (raw for raw in reversed(tail.splitlines()) if b'"assistant"' in raw)
    return next(filter(None, map(model_picks.own_reply, lines)), None)


def resumes_on(session_id: str, cwd: str, projects_dir: Path) -> str | None:
    """The model to name when Claude Code is given a conversation without its job record's flags, for a
    first resume or a compaction, as comes_back_on says. None, so Claude Code picks
    its default, when that can't be read, which the log says: a change in what Claude Code writes
    would otherwise go unseen."""
    # RULE: a conversation resumed from a window keeps the family it last ran on
    return _read_for_resume(session_id, cwd, projects_dir, "model", lambda transcript: comes_back_on(transcript))


def resumes_at(session_id: str, cwd: str, projects_dir: Path) -> str | None:
    """The effort to name when Claude Code is given a conversation without its job record's flags, which
    it would otherwise run at its default: the one its last reply was written at. A former background
    session needs none, since Claude Code keeps its saved effort current. None, which the log says,
    when it can't be read."""
    # RULE: a conversation resumed from a window keeps the effort it last ran at
    return _read_for_resume(session_id, cwd, projects_dir, "effort", lambda transcript: last_ran_at(transcript))


def _read_for_resume(
    session_id: str, cwd: str, projects_dir: Path, what: str, read: Callable[[Path], str | None]
) -> str | None:
    """What `read` finds in a session's conversation, or None, with the log saying which it was."""
    try:
        found = read(conversation_of(session_id, cwd, projects_dir))
    except Exception as exc:
        # Reading a conversation another program wrote can fail in more ways than OSError.
        # RULE: a resume goes ahead when its model can't be read
        log.warning("resume %s: its %s couldn't be read, so Claude Code picks one: %s", session_id, what, exc)
        return None
    if found is None:
        log.info(
            "resume %s: no reply found in its conversation that names its %s, so Claude Code picks one",
            session_id,
            what,
        )
    return found


def conversation_of(session_id: str, cwd: str, projects_dir: Path) -> Path:
    """Where a session's conversation is written: under its folder's project, or under whichever
    project holds its id. A session working in a worktree has its conversation under the
    worktree's project while its job record names the main folder (6 obsidian-mcp sessions on the
    owner's PC, 2026-12-09); no id was found under two projects."""
    transcript = transcript_path(projects_dir, cwd, session_id)
    # RULE: a woken session's conversation is found by its id under another project
    if not transcript.exists():
        transcript = next(projects_dir.glob(f"*/{session_id}.jsonl"), transcript)
    return transcript


def by_family(model: str) -> str:
    """A model by the alias of its family, which Claude Code resolves to the family's current model:
    opus for claude-opus-5-5. A context suffix ([1m]) stays, and so does the name of a model whose
    family has no alias."""
    name, bracket, suffix = model.partition("[")
    alias = next((a for a in FAMILY_ALIASES if name.lower() == a or name.lower().startswith(f"claude-{a}-")), None)
    # RULE: a switched model is saved as its family's alias
    return (alias or name) + bracket + suffix


def _keep_model(session_id: str, flags: list[Any], model: str | None) -> bool:
    """Set saved flags' --model to the one the session comes back on (comes_back_on), or, when its
    conversation names none, to the family of the saved one; whether they changed. A version saved by
    its full id is not kept otherwise: one started with claude-opus-5-5 would stay on it after Opus
    moved on. A model whose family has no alias is saved as its id, and an alias that picks among
    families (opusplan, default) is replaced by the family that ran.

    A model Claude Code fell back to when its safeguards stopped a turn is read like any other: a
    fallback to another family is kept, and one to an older version of the same family is not, so the
    session is back on the current one, which may be stopped, and fall back, again.

    The log says what changed, and that no model was read, which is what a change in the entries
    Claude Code writes would look like, so neither goes unseen."""
    saved = _flag_value(flags, "--model")
    if model is None:
        log.info("wake %s: no reply found in its conversation, so it goes by its saved model %s", session_id, saved)
    if model is None and saved is None:
        return False
    wanted = model or by_family(str(saved))
    name, bracket, suffix = (saved or "").partition("[")
    # RULE: a saved context suffix is kept within its family
    if "[" not in wanted and by_family(name) == by_family(wanted):
        wanted += bracket + suffix
    if wanted == saved:
        return False
    _set_flag(flags, "--model", wanted)
    log.info("wake %s: --model %s -> %s, as its conversation says it last ran", session_id, saved, wanted)
    return True


def _flag_value(flags: list[Any], flag: str) -> str | None:
    return str(flags[flags.index(flag) + 1]) if flag in flags[:-1] else None


def _set_flag(flags: list[Any], flag: str, value: str) -> None:
    """Set a flag's value in place, or add it at the end."""
    if flag in flags[:-1]:
        flags[flags.index(flag) + 1] = value
    else:
        flags += [flag, value]


def saved_flags(session_id: str, jobs_dir: Path = JOBS_DIR) -> list[str] | None:
    """The flags Claude Code saved for a background session in its job record, which it is woken
    with; None when the session has no record."""
    found = _job_record(session_id, jobs_dir)
    flags = found[1].get("respawnFlags") if found else None
    return [str(f) for f in flags] if isinstance(flags, list) else None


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
    fresh.write_text(json.dumps(record, indent=2), encoding="utf-8", newline="")
    os.replace(fresh, path)


# Claude Code's background manager writes here when it starts and closes background sessions.
DAEMON_LOG = Path.home() / ".claude" / "daemon.log"
DAEMON_LOCK = Path.home() / ".claude" / "daemon.lock"


def daemon_settings(lock: Path = DAEMON_LOCK, proc: Path = Path("/proc")) -> list[str]:
    """The names of the bridge's settings in the environment of Claude Code's daemon, which every
    background session gets from it: never a value. Empty when it runs without any, isn't running, or
    can't be looked at, as on Windows."""
    try:
        pid = int(json.loads(lock.read_text(encoding="utf-8"))["pid"])
        given = (proc / str(pid) / "environ").read_bytes().split(b"\0")
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return sorted(e.split(b"=", 1)[0].decode(errors="replace") for e in given if e.startswith(b"CLAUDE_VOICE_"))


_RETIRE = re.compile(r"^\[(\S+?)\] \[bg\] bg retire (\S+?):(.*)$")


# How the daemon logs a session's start or wake: "spawned" for a process made for it, "claimed-spare"
# for one it kept ready, as most starts on Linux are. Read as no start, a session just woken
# doesn't count as starting, and a second wake makes a copy of its conversation (ledger F527).
# "bg spare spawned host" is the next process made ready, not a session.
_STARTED = r"\[bg\] bg (?:spawned|claimed-spare) (\S+)"
_SPAWN = re.compile(_STARTED)


_SPAWNED_AT = re.compile(r"^\[(\S+?)\] " + _STARTED)


_SETTLED_AT = re.compile(r"^\[(\S+?)\] \[bg\] bg settled (\S+)")


# How a wake names the session it started: "claude attach <short id>" at the start of a line, among
# the commands it prints. When the session already ran, a note above them names it too, inside a
# sentence ("`claude attach <id>` opens the original"), and the commands name the copy just made:
# taken from the note, the original was stopped and the copy left running (ledger F527).
_ATTACH = re.compile(r"^\s*claude attach (\S+)", re.MULTILINE)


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


_KILLED = re.compile(r"^\[(\S+?)\] \[bg\] bg settled (\S+) \(killed\)")


@dataclass(frozen=True)
class Closed:
    """A closed background session: why, as told to the relay, when, by whom, if anyone, and how."""

    why: str  # "for low memory" or "while idle", empty for one stopped on purpose
    at: str  # the log line's time stamp, UTC
    by: str = "Claude Code"  # empty for one stopped on purpose
    how: str = "closed"  # "stopped" for one stopped on purpose (stopped)

    def told(self) -> str:
        """How the relay is told it went: "closed by Claude Code for low memory", "stopped"."""
        return " ".join(part for part in (self.how, f"by {self.by}" if self.by else "", self.why) if part)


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


def stopped(log: Path = DAEMON_LOG) -> dict[str, Closed]:
    """The background sessions stopped on purpose, with `claude stop` (as stop_active_session does),
    that haven't run since, by short id. Claude Code's daemon settles such a session as "killed",
    and one it closed itself as "done", after a retire line. Their conversations are kept."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    found: dict[str, Closed] = {}
    for line in lines:
        if m := _KILLED.search(line):
            # RULE: a session stopped on purpose is read from its log
            found[m.group(2)] = Closed("", m.group(1), by="", how="stopped")
        elif m := _SPAWN.search(line):
            found.pop(m.group(1), None)
    return found


#: How long the bridge waits for a command it has just ended to be gone.
ENDED_SECONDS = 2.0


class Outlasted(RuntimeError):
    """A Claude Code command took longer than it was given."""


async def _printed(what: str, args: list[str], seconds: float, *, errors_apart: bool = False, **how: Any) -> str:
    """What a short Claude Code command printed. Raises RuntimeError saying why when it fails or
    outlasts `seconds`: `what` names the command in that text. With `errors_apart`, what it wrote
    as errors is kept out of what it printed, and is the reason given."""
    proc = await asyncio.create_subprocess_exec(
        procs.claude_or_fail(),
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE if errors_apart else asyncio.subprocess.STDOUT,
        **how,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), seconds)
    except TimeoutError:
        # Left running, each one that timed out stayed behind, and asyncio's TimeoutError has no
        # text, so the caller answered with a reason that said nothing.
        # RULE: a claude code command that outlasts its time is ended and said
        proc.kill()
        # asyncio counts it as ended only once its pipes are closed too, and a child of its own that
        # still holds one would keep the caller here as long as that child lives.
        # RULE: an ended command is not waited for past a short limit
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), ENDED_SECONDS)
        raise Outlasted(f"{what} took longer than {seconds:g} seconds, so the bridge ended it") from None
    if proc.returncode:
        said = (err if errors_apart else out).decode(errors="replace").strip()[-300:]
        raise RuntimeError(f"{what} exited {proc.returncode}" + (f": {said}" if said else ""))
    return out.decode(errors="replace")


#: How long the bridge waits before it asks Claude Code for its background sessions a second time.
LISTING_RETRY_SECONDS = 3.0


async def background_jobs() -> list[dict[str, Any]]:
    """Every background session Claude Code knows, finished ones too, as `claude agents` lists them:
    sessionId, cwd, name, and state (running, done, stopped, failed, ...). Raises RuntimeError when
    the listing fails or isn't a list: read as no background session, a former one was resumed with
    flags, which makes Claude Code start a copy, and the bridge's start woke and reported nothing
    (ledger F542). A failure is tried once more first, since at the bridge's start one failure leaves
    every interrupted session down; a listing that outlasted its minute is not, since whoever asked
    has waited long enough."""
    try:
        return await _background_jobs()
    except Outlasted:
        raise
    except RuntimeError as exc:
        log.warning("%s, so the bridge asks once more in %g s", exc, LISTING_RETRY_SECONDS)
    await asyncio.sleep(LISTING_RETRY_SECONDS)
    # RULE: a failed listing of background sessions is tried once more
    return await _background_jobs()


async def _background_jobs() -> list[dict[str, Any]]:
    what = "claude agents --json --all"
    raw = await _printed(what, ["agents", "--json", "--all"], 60, errors_apart=True)
    try:
        jobs = json.loads(raw or "[]")
    except ValueError:
        jobs = None
    # RULE: a failed listing of background sessions is not read as none
    if not isinstance(jobs, list):
        raise RuntimeError(f"{what} printed what isn't a JSON list: {raw.strip()[:300]}")
    return [j for j in jobs if isinstance(j, dict) and j.get("sessionId")]


async def background_sessions() -> set[str]:
    """The ids of every conversation Claude Code has run as a background session, finished ones too."""
    return {str(j["sessionId"]) for j in await background_jobs()}


# The relay channel the bridge once started its sessions with (ADR-CV-110), dropped from saved flags.
RELAY_PLUGIN = "relay-channel@claude-voice"
WAKE_SECONDS = 60  # how long Claude Code may take to hand a woken session to the background


def wake_command(cli: str, session_id: str) -> list[str]:
    """The command that continues a former background session in place.

    Claude Code saved that session's options in its job record (its name, Remote Control, model,
    permission mode) and starts it again with them; on_bridge first corrects
    those it saved wrong or not at all. Given any other flag, it would start a copy of the
    conversation instead, so this takes nothing but the id; anything else to change about a woken
    session is changed after it is running.
    """
    # RULE: a woken session is given only its id
    return [cli, "--resume", session_id, "--bg"]


async def wake_background(
    cwd: str, session_id: str, jobs_dir: Path = JOBS_DIR, projects_dir: Path = transcripts.PROJECTS_DIR
) -> str:
    """Continue a former background session in place (wake_command): a session a shutdown
    interrupted, one stopped for a compaction or a restart, or a conversation the relay attaches
    to. It comes back with the Remote Control link it had, on the model comes_back_on says, and without
    the relay channel it may have been started with (on_bridge). Returns what Claude Code printed, such
    as a "note:" line."""
    try:
        transcript = conversation_of(session_id, cwd, projects_dir)
        # In a thread: the whole conversation may be read for a picked model, over a second at 500 MB.
        # RULE: a session the bridge wakes gets back its Remote Control link
        if added := await asyncio.to_thread(on_bridge, session_id, jobs_dir, transcript):
            log.info("wake %s: set %s in its saved flags", session_id, " and ".join(added))
    except Exception as exc:
        # The wake matters more than the flags: a restart in place has already stopped the session.
        # Reading a conversation another program wrote can fail in more ways than OSError.
        # RULE: a wake goes ahead when its saved flags can't be changed
        log.warning("wake %s: its saved flags couldn't be changed, so it wakes as they are: %s", session_id, exc)
    cli, *args = wake_command(procs.claude_or_fail(), session_id)
    return await _printed("claude --resume --bg", args, WAKE_SECONDS, cwd=cwd, env=clean_env(os.environ))


COMPACT_SECONDS = 600  # how long a compaction may take before it counts as failed


def compact_command(cli: str, session_id: str, instructions: str | None = None, model: str | None = None) -> list[str]:
    """The command that compacts a stopped session's conversation in place, without a terminal:
    Claude Code runs /compact in print mode and writes the summary into the same transcript."""
    compact = [cli, "-p", f"/compact {instructions or ''}".strip(), "--resume", session_id]
    return [*compact, "--model", model] if model else compact


async def compact_stopped(
    cwd: str,
    session_id: str,
    instructions: str | None = None,
    started: Callable[[int], None] | None = None,
    projects_dir: Path = transcripts.PROJECTS_DIR,
) -> None:
    """Compact a stopped session's conversation, as typing /compact in it would.

    The session must not be running: two processes writing one conversation would clash. Its
    PreCompact hooks run as for a /compact typed in it. `started` is told the process's id as soon
    as it runs, so a bridge restarted meanwhile can find it (ledger F361).

    It runs on the session's model family, not Claude Code's default: a message queued for the session
    meanwhile is answered by this very run, and that answer is then the session's last reply, which
    its wake takes its model from."""

    cli = procs.claude_or_fail()
    # RULE: a compaction runs on its session's model family
    model = await asyncio.to_thread(resumes_on, session_id, cwd, projects_dir)
    proc = await asyncio.create_subprocess_exec(
        *compact_command(cli, session_id, instructions, model),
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
