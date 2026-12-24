"""A session compacts its own conversation at a break it chooses, without the owner typing /compact.

The session calls compact_after_turn and ends its turn. Once the turn has ended, the bridge stops it and
wakes it in place on /compact, which the session then runs itself (tried on a throwaway session,
2026-12-24, Claude Code 2.1.347: `claude --resume <id> --bg "/compact ..."` compacts the conversation in
the same transcript, and a message sent meanwhile is answered after it, in the session's own permission
mode). The owner's wish (2026-11-13, ledger F32): the session picks the moment.
"""

import asyncio
import json
import os
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from claude_agent_sdk import project_key_for_directory
from fakes import FakeClaude
from mcp.client import Client
from test_confirm import call, outcome, reached, transcript

from claude_voice import compacting as compactions
from claude_voice import config, confirm, connectors, following, jobs, procs, server, transcripts
from claude_voice.jobs import wake_background as the_real_wake  # the suite swaps jobs.wake_background
from claude_voice.server import build_server, compact_when_idle
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


def test_a_session_compacts_itself_as_it_is_woken(tmp_path, monkeypatch):
    # In a run of its own, a message sent meanwhile was answered with neither the session's
    # permissions nor its tools (ledger F607).
    given = []

    async def printed(what, args, seconds, **more):
        given.append(args)
        return ""

    monkeypatch.setattr(procs, "claude_or_fail", lambda: "claude")
    monkeypatch.setattr(jobs, "_printed", printed)
    monkeypatch.setattr(jobs, "wake_background", the_real_wake)
    places = {"jobs_dir": tmp_path / "jobs", "projects_dir": tmp_path / "projects"}
    asyncio.run(jobs.wake_to_compact(str(tmp_path), "sid-1", "Keep the open questions.", **places))
    asyncio.run(jobs.wake_to_compact(str(tmp_path), "sid-1", **places))
    assert given == [
        ["--resume", "sid-1", "--bg", "/compact Keep the open questions."],
        ["--resume", "sid-1", "--bg", "/compact"],
    ]


class Steps:
    """What compact_when_idle did, in order, against a session whose states are given in turn."""

    def __init__(self, states, compact_fails=False):
        self.states = list(states)
        self.done: list[str] = []
        self.compact_fails = compact_fails

    def state(self):
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    async def stop(self):
        self.done.append("stop")

    async def compact(self):
        self.done.append("compact")
        if self.compact_fails:
            return "compact_failed"
        return "compacted"

    async def run(self, **kw):
        async def no_wait(_):
            return None

        return await compact_when_idle(self.state, self.stop, self.compact, sleep=no_wait, **kw)


async def test_the_session_is_stopped_and_compacted_only_once_its_turn_has_ended():
    steps = Steps(["busy", "busy", "idle", "idle"])
    assert await steps.run() == "compacted"
    assert steps.done == ["stop", "compact"]


async def test_a_turn_counts_as_ended_only_once_the_session_is_seen_at_rest_twice_in_a_row():
    steps = Steps(["busy", "idle", "busy", "idle", "idle"])
    await steps.run()
    assert steps.states == ["idle"]  # every look was used up before stopping


async def test_a_compaction_that_failed_is_said_so():
    steps = Steps(["idle"], compact_fails=True)
    assert await steps.run() == "compact_failed"
    assert steps.done == ["stop", "compact"]


async def test_a_session_that_ended_or_never_rested_is_left_alone():
    ended = Steps(["busy", "ended"])
    assert await ended.run() == "ended"
    never = Steps(["busy"])
    assert await never.run(give_up=10.0, poll=2.0) == "gave_up"
    assert ended.done == never.done == []


# -- through the bridge, as a session calls it -------------------------------------------


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    return compact_bridge(tmp_path, monkeypatch)


class Refusing:
    """An inbox that posts nothing, with the reason Claude Code's missing socket gives."""

    def __init__(self):
        self.handed = []

    async def deliver(self, target, text):
        self.handed.append((target["sessionId"], text))
        why = "[Errno 2] No such file or directory"
        return {"delivered": False, "detail": why, "path": "inbox", "not_posted": why}

    def status(self):
        return {"posted": 0, "not_posted": len(self.handed)}


SUMMARY = {"type": "system", "subtype": "compact_boundary"}


def refused_compact(why):
    """What Claude Code writes when it makes no summary (2.1.347, on a conversation just compacted)."""
    said = f"<local-command-stdout>{why}</local-command-stdout>"
    return (
        {"type": "user", "message": {"role": "user", "content": "<command-name>/compact</command-name>"}},
        {"type": "system", "subtype": "local_command", "content": said},
    )


def transcript_of(projects, cwd):
    return projects / project_key_for_directory(str(cwd)) / "sid-7.jsonl"


def write(path, *entries):
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write("".join(json.dumps(e) + "\n" for e in entries))


def compact_bridge(tmp_path, monkeypatch, settle_after=0.0, copy=None, stop_after=0.0, **options):
    """A bridge whose session sid-7 ("desk") Claude Code lists in the background. Stopping it takes
    it off the list `stop_after` seconds later (never, with None), and Claude Code's daemon log says
    it settled `settle_after` seconds after that; with `copy`, a wake starts a new session under
    that short id instead, as Claude Code did once."""
    monkeypatch.setattr(procs, "alive", lambda pid: True)
    monkeypatch.setattr(confirm, "FIND_SECONDS", 0.25)
    monkeypatch.setattr(server, "COMPACT_POLL_SECONDS", 0.05)
    monkeypatch.setattr(compactions, "LOOK_SECONDS", 0.05)
    monkeypatch.setattr(compactions, "AT_REST_SECONDS", 1.0)
    monkeypatch.setattr(server, "DOWN_SECONDS", 0.3)
    home, live, projects = tmp_path / "home", tmp_path / "live", tmp_path / "projects"
    for d in (home, live, home / "app"):
        d.mkdir()
    entry = {"pid": 7, "sessionId": "sid-7", "cwd": str(home / "app"), "name": "desk", "status": "busy", "kind": "bg"}
    (live / "7.json").write_text(json.dumps(entry), encoding="utf-8", newline="")
    transcript(projects, home / "app", "sid-7", "toolu_compact")
    store = Store(tmp_path / "b.db")
    done: list[tuple] = []
    woken: dict = {}  # the registry entry a wake writes back, when a test gives one
    held = asyncio.Event()  # the compaction runs once this is set; a test may clear it
    held.set()
    broken: list[str] = []  # a test puts an error here to have the compaction fail with it

    daemon_log = tmp_path / "daemon.log"
    daemon_log.write_text("", encoding="utf-8", newline="")
    gate = asyncio.Event()  # a message is delivered once this is set; a test may clear it
    gate.set()

    async def settle(sid):
        await asyncio.sleep(settle_after)
        if settle_after:
            done.append(("settled", sid))
        with daemon_log.open("a", encoding="utf-8", newline="") as f:
            f.write(f"[{jobs.stamp()}] [bg] bg settled {sid[:8]} (killed)\n")

    async def gone(sid):
        await asyncio.sleep(stop_after)
        (live / "7.json").unlink(missing_ok=True)
        await settle(sid)

    async def stop(sid):
        done.append(("stop", sid))
        if stop_after is None:
            return  # Claude Code never stops it
        if stop_after:
            asyncio.ensure_future(gone(sid))  # noqa: RUF006 - the test's loop outlives it
            return
        (live / "7.json").unlink(missing_ok=True)
        if settle_after:
            asyncio.ensure_future(settle(sid))  # noqa: RUF006 - the test's loop outlives it
        else:
            await settle(sid)

    waking = asyncio.Event()  # a wake comes back once this is set; a test may clear it
    waking.set()

    # Each makes one wake fail: "refused"; "started" when it ran all the same; "starting" when it did
    # too, and Claude Code lists it only half a second later, as a long conversation (F285).
    wake_fails: list[str] = []

    def listed_woken():
        (live / "7.json").write_text(json.dumps(woken), encoding="utf-8", newline="")

    async def wake(cwd, session_id):
        await waking.wait()
        if wake_fails:
            how = wake_fails.pop(0)
            if how == "started" and woken:
                listed_woken()
            if how == "starting" and woken:
                with daemon_log.open("a", encoding="utf-8", newline="") as f:
                    f.write(f"[{jobs.stamp(datetime.now(UTC) + timedelta(seconds=1))}] [bg] bg spawned sid-7\n")
                asyncio.get_running_loop().call_later(0.5, listed_woken)
            done.append(("wake_failed",))
            raise RuntimeError("Claude Code could not resume it")
        done.append(("wake", cwd, session_id))
        if copy:
            return f"  claude attach {copy}    open in this terminal\n"
        if woken:
            listed_woken()
        return ""

    talk = transcript_of(projects, home / "app")

    async def summarise():
        """What Claude Code writes as the session's own /compact ends, and the session at rest again."""
        await held.wait()
        if broken:
            write(talk, *refused_compact(broken[0]))
        else:
            write(talk, SUMMARY)
        if woken:
            listed_woken()

    async def compact(cwd, sid, instructions=None):
        """Wake the session on /compact: listed at work, when a test says how a wake lists it."""
        await waking.wait()
        if wake_fails:
            how = wake_fails.pop(0)
            if how == "refused":
                done.append(("wake_failed",))
                raise RuntimeError("Claude Code could not resume it")
            if how == "starting":
                with daemon_log.open("a", encoding="utf-8", newline="") as f:
                    f.write(f"[{jobs.stamp(datetime.now(UTC) + timedelta(seconds=1))}] [bg] bg spawned sid-7\n")
                asyncio.get_running_loop().call_later(0.5, listed_woken)
            else:
                listed_woken()
            asyncio.get_running_loop().call_later(0.6, lambda: write(talk, SUMMARY))
            done.append(("wake_failed",))
            raise RuntimeError("Claude Code could not resume it")
        done.append(("compact", cwd, sid, instructions))
        if copy:
            return f"  claude attach {copy}    open in this terminal\n"
        if woken:
            at_work = {**woken, "status": "busy"}
            (live / "7.json").write_text(json.dumps(at_work), encoding="utf-8", newline="")
        asyncio.ensure_future(summarise())  # noqa: RUF006 - the test's loop outlives it
        return ""

    async def deliver(name, text):
        await gate.wait()
        done.append(("told", name, text))
        return {"delivered": True}

    async def claude_ai_answers():
        return True

    options.setdefault("connectors_reachable", claude_ai_answers)
    options.setdefault("take_up_compactions", True)  # as the served bridge does, which watches its sessions
    options.setdefault("wake_to_compact", compact)  # None for the bridge's own
    options.setdefault("wake_background", wake)  # None for the bridge's own, Claude Code's wake

    def build():
        """A bridge over this store and this Claude Code; a second one stands for the bridge restarted."""
        return build_server(
            SessionManager(store, project_root=home, client_factory=FakeClaude()),
            conversations=lambda **k: [],
            live_dir=live,
            deliver=deliver,
            projects_dir=projects,
            claude_config=tmp_path / "claude.json",
            stop_background=stop,
            stop_window=lambda pid: done.append(("window", pid)),
            daemon_log=daemon_log,
            **options,
        )

    return {
        "server": build(),
        "store": store,
        "live": live,
        "entry": entry,
        "done": done,
        "woken": woken,
        "held": held,
        "broken": broken,
        "cwd": str(home / "app"),
        "projects": projects,
        "gate": gate,
        "build": build,
        "daemon_log": daemon_log,
        "waking": waking,
        "wake_fails": wake_fails,
    }


async def test_a_session_the_bridge_started_is_compacted_after_the_turn_that_asked(bridge):
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    async with reached(bridge["server"]) as app:
        asked = outcome(
            await call(app, "compact_after_turn", {"instructions": "Keep the plan."}, tool_use_id="toolu_compact")
        )
        assert asked["status"] == "scheduled"
        await asyncio.sleep(0.3)
        assert bridge["done"] == []  # still mid-turn: nothing happens yet
        (bridge["live"] / "7.json").write_text(
            json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
        )
        for _ in range(100):
            if any(step[0] == "compact" for step in bridge["done"]):
                break
            await asyncio.sleep(0.05)
    assert bridge["done"][:2] == [
        ("stop", "sid-7"),
        ("compact", bridge["cwd"], "sid-7", "Keep the plan."),
    ]


async def test_a_compaction_asked_before_its_call_is_in_the_transcript_is_scheduled_on_the_retry(bridge):
    # Claude Code may write a call to its transcript only with its result (ledger F230, ADR-CV-109).
    async with reached(bridge["server"]) as app:
        first = outcome(await call(app, "compact_after_turn", {}, tool_use_id="toolu_held"))
        transcript(bridge["projects"], bridge["cwd"], "sid-7", "toolu_held")  # written with its answer
        retried = await call(app, "compact_after_turn", {"receipt": first["receipt"]}, tool_use_id="toolu_held2")
    assert first["status"] == "not_seen_yet"
    assert outcome(retried)["status"] == "scheduled"


async def test_a_message_to_a_session_stopped_for_its_compaction_says_it_is_coming_back(bridge):
    # Seen 2026-11-14: a message during the minute a session was stopped to be compacted was told
    # "not running ... attach_conversation resumes it", and the relay went resuming a session the
    # bridge was already bringing back.
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    bridge["held"].clear()
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        for _ in range(100):
            if any(step[0] == "compact" for step in bridge["done"]):
                break
            await asyncio.sleep(0.05)
        async with Client(bridge["server"]) as c:
            refused = await c.call_tool("message_active_session", {"session": "desk", "message": "Hi"})
        bridge["held"].set()
    text = refused.content[0].text
    assert refused.is_error and "being compacted" in text and "within two minutes" in text
    assert "attach_conversation" not in text


async def compaction_running(bridge, app):
    """Schedule the session's compaction, at rest, and wait until the compaction itself runs
    (held there until the test sets bridge["held"])."""
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    bridge["held"].clear()
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
    for _ in range(100):
        if any(step[0] == "compact" for step in bridge["done"]):
            break
        await asyncio.sleep(0.05)


def listed_compacting(bridge, status="busy"):
    """Claude Code's listing of the session while it compacts itself."""
    row = {**bridge["entry"], "status": status}
    (bridge["live"] / "7.json").write_text(json.dumps(row), encoding="utf-8", newline="")


async def test_a_message_to_a_session_whose_compaction_runs_says_it_is_being_compacted(bridge):
    # Seen 2026-12-05 (ledger F340): while the compaction ran, Claude Code listed its process under
    # the session's id, and a message was refused as for a session the owner opened themselves, so
    # the relay told the owner the session couldn't be reached.
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        listed_compacting(bridge)
        async with Client(bridge["server"]) as c:
            sent = await c.call_tool("message_active_session", {"session": "desk", "message": "Hi"})
            asked = await c.call_tool("ask_active_session", {"session": "desk", "message": "Hi?", "wait_seconds": 1})
        bridge["held"].set()
    for refused in (sent, asked):
        text = refused.content[0].text
        assert refused.is_error and "being compacted" in text and "within two minutes" in text
    assert not any(step[0] == "told" and "Hi" in step[2] for step in bridge["done"])


def desk(listed):
    """Session sid-7's rows in a list_active_sessions result."""
    return [s for s in listed.structured_content["sessions"] if s["claude_session_id"] == "sid-7"]


async def test_the_session_list_shows_a_session_being_compacted_as_compacting(bridge):
    # Shown as anything else, the relay told the owner it couldn't be reached (ledger F340).
    bridge["woken"].update({**bridge["entry"], "status": "idle"})
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        async with Client(bridge["server"]) as c:
            listed_compacting(bridge)
            listed = await c.call_tool("list_active_sessions", {})
            bridge["held"].set()
            await until(lambda: any(step[0] == "told" for step in bridge["done"]))
            back = await c.call_tool("list_active_sessions", {})
    assert [(r["status"], r["kind"], r["name"]) for r in desk(listed)] == [("compacting", "background", "desk")]
    assert [r["status"] for r in desk(back)] == ["idle"]


async def test_the_session_list_shows_a_session_being_compacted_even_while_claude_code_doesn_t_list_it(bridge):
    # Between its stop and its wake, the session was missing from the list, as if it had ended
    # (ledger F340).
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        async with Client(bridge["server"]) as c:
            unlisted = await c.call_tool("list_active_sessions", {})
        bridge["held"].set()
    assert [(r["status"], r["kind"], r["name"]) for r in desk(unlisted)] == [("compacting", "background", "desk")]


async def test_only_a_background_session_is_stopped_to_be_compacted(bridge):
    # One in a terminal window: Claude Code compacts and wakes only background sessions.
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "kind": "interactive"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        refused = await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
    assert refused.get("isError")
    assert "/compact" in refused["content"][0]["text"]
    assert bridge["done"] == []


async def test_a_background_session_the_owner_started_is_compacted_too(bridge):
    # Never recorded as started by the bridge: the owner started it.
    async with reached(bridge["server"]) as app:
        asked = outcome(await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact"))
    assert asked["status"] == "scheduled"


async def test_a_compaction_given_up_is_told_to_the_session_with_why(bridge, monkeypatch, caplog):
    monkeypatch.setattr(server, "COMPACT_GIVE_UP_SECONDS", 0.2)
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    # Its turn has ended but Claude Code says a background task still runs: never at rest.
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "shell"}), encoding="utf-8", newline=""
    )
    caplog.set_level("INFO", logger="claude_voice")
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        for _ in range(100):
            if bridge["done"]:
                break
            await asyncio.sleep(0.05)
    [(step, name, text)] = bridge["done"]
    assert (step, name) == ("told", "desk")
    assert "gave up" in text and "background task still running" in text and "compact_after_turn" in text
    assert any("gave_up" in r.message and "background task still running" in r.message for r in caplog.records)


@pytest.mark.parametrize("linked", [True, False])
async def test_a_session_woken_from_a_compaction_without_its_remote_control_link_is_logged(
    bridge, monkeypatch, caplog, linked
):
    # The wake un-archives the claude.ai session and reattaches to it; where claude.ai refuses
    # (an untrusted device), the session runs on without Remote Control, out of the app's list.
    monkeypatch.setattr(server, "RELISTED_SECONDS", 0.3)
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    remote = {**bridge["entry"], "status": "idle", "bridgeSessionId": "session_1"}
    (bridge["live"] / "7.json").write_text(json.dumps(remote), encoding="utf-8", newline="")
    bridge["woken"].update(remote if linked else bridge["entry"], status="idle")
    caplog.set_level("INFO", logger="claude_voice")
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        for _ in range(100):
            if any("compact_after_turn desk" in r.message for r in caplog.records):
                break
            await asyncio.sleep(0.05)
    warned = [r for r in caplog.records if "without Remote Control" in r.message]
    assert bool(warned) is not linked


async def test_a_compaction_whose_session_ended_before_its_turn_did_waits_for_no_link(bridge, caplog):
    # Nothing was woken, so there is no Remote Control link to wait 30 s for, nor to warn about.
    remote = {**bridge["entry"], "bridgeSessionId": "session_1"}  # at work
    (bridge["live"] / "7.json").write_text(json.dumps(remote), encoding="utf-8", newline="")
    caplog.set_level("INFO", logger="claude_voice")
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        (bridge["live"] / "7.json").unlink()  # it ends before its turn does
        await until(lambda: any(r.message.endswith(": ended") for r in caplog.records), tries=40)
    said = [r.message for r in caplog.records if "compact_after_turn desk" in r.message]
    assert said and said[-1].endswith(": ended")
    assert not any("without Remote Control" in r.message for r in caplog.records)


@pytest.mark.parametrize("failed", [False, True])
async def test_a_session_woken_from_its_compaction_is_told_to_carry_on(bridge, monkeypatch, failed):
    # Seen 2026-11-19 (ledger F119): Claude Code wakes the session with no turn to take, so it sat
    # idle until the owner told it to resume.
    monkeypatch.setattr(server, "RELISTED_SECONDS", 0.3)
    if failed:
        bridge["broken"].append("Not enough messages to compact.")
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        for _ in range(100):
            if any(step[0] == "told" for step in bridge["done"]):
                break
            await asyncio.sleep(0.05)
    steps = [step[0] for step in bridge["done"]]
    assert steps[-2:] == ["compact", "told"]
    [(_, name, text)] = [step for step in bridge["done"] if step[0] == "told"]
    assert name == "desk" and "carry on" in text.lower()
    assert ("failed" in text) is failed


def test_a_session_stopped_to_be_compacted_counts_as_compacting_until_it_is_listed_in_the_background_again():
    from claude_voice import compacting

    under_way = compacting.UnderWay()
    background, compaction = {"kind": "bg"}, {"kind": "interactive"}
    under_way.stopping("sid-7", "desk", "/work/app")
    assert under_way.now("sid-7", None) and under_way.now("sid-7", compaction) and under_way.now("sid-7", background)
    under_way.over("sid-7")
    assert under_way.now("sid-7", None) and under_way.now("sid-7", compaction)
    assert not under_way.now("sid-7", background) and not under_way.now("sid-8", None)
    assert list(under_way.unlisted(set())) == ["sid-7"] and under_way.unlisted({"sid-7"}) == {}


@pytest.mark.parametrize("listed", [False, True])
async def test_a_session_being_compacted_is_not_stopped(bridge, listed):
    # A stop would cut its compaction off, and the bridge would then wake the session anyway (the
    # review of 2026-12-05, ledger F340).
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        if listed:
            listed_compacting(bridge)
        async with Client(bridge["server"]) as c:
            stopped = await c.call_tool("stop_active_session", {"name": "desk"})
        bridge["held"].set()
    assert stopped.structured_content["status"] == "compacting"
    assert [step[0] for step in bridge["done"] if step[0] in ("stop", "window")] == ["stop"]


@pytest.mark.parametrize("listed", [False, True])
async def test_a_wait_on_a_session_being_compacted_waits_until_it_runs_again(bridge, listed):
    # The review of 2026-12-05 (ledger F340): unlisted, the session was "not running"; listed,
    # the wait watched a process the compaction ends and said the session had ended.
    bridge["woken"].update({**bridge["entry"], "status": "idle"})
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        if listed:
            listed_compacting(bridge)
        async with Client(bridge["server"]) as c:
            waiting = asyncio.ensure_future(c.call_tool("wait_for_session", {"session": "desk", "wait_seconds": 10}))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            bridge["held"].set()
            waited = await waiting
    assert not waited.is_error
    assert waited.structured_content["status"] == "idle" and not waited.structured_content["session_ended"]


async def test_a_wait_on_all_followed_sessions_waits_through_a_compaction(bridge):
    # The review of 2026-12-05 (ledger F340): unlisted while it was compacted, a followed session
    # was reported as ended.
    bridge["woken"].update({**bridge["entry"], "status": "idle"})
    async with reached(bridge["server"]) as app:
        handle = await relay_follows(app)
        await compaction_running(bridge, app)
        waiting = asyncio.ensure_future(call(app, "wait_for_session", {"wait_seconds": 10, **handle}))
        await asyncio.sleep(0.3)
        assert not waiting.done(), waiting.result()
        replied(bridge, "Done before the break.")
        bridge["held"].set()
        waited = outcome(await waiting)
    assert waited["status"] == "idle" and not waited["session_ended"]
    assert waited["reply"] == "Done before the break."


async def test_a_call_to_a_session_being_compacted_while_claude_code_doesn_t_list_it_says_it_is_being_compacted(
    bridge,
):
    # The review of 2026-12-05 (ledger F340): a read between the stop and the wake said the session
    # wasn't running, and pointed to attach_conversation, a second wake.
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        async with Client(bridge["server"]) as c:
            read = await c.call_tool("read_session_output", {"session": "desk"})
        bridge["held"].set()
    text = read.content[0].text
    assert read.is_error and "being compacted" in text and "within two minutes" in text
    assert "attach_conversation" not in text


async def test_a_followed_session_being_compacted_is_not_taken_for_ended(bridge):
    # The review of 2026-12-05 (ledger F340): unlisted while it was compacted, a followed session
    # was named in the news line as ended, and no longer followed.
    async with reached(bridge["server"]) as app:
        handle = await relay_follows(app)
        await compaction_running(bridge, app)
        during = outcome(await call(app, "list_active_sessions", handle))
        bridge["held"].set()
        still = outcome(await call(app, "follow_session", {"session": "desk", "follow": False, **handle}))
    assert during["news"] == f"[{handle['handle']}] desk (compacting): nothing new"
    assert still["status"] == "not_followed"  # it was still followed until then


async def test_a_quiet_follow_of_a_session_being_compacted_is_kept(bridge):
    # The review of 2026-12-05 (ledger F340): unlisted while it was compacted, a session in a quiet
    # follow was taken for ended and no longer followed.
    async with reached(bridge["server"]) as app:
        handle = await relay_follows(app)
        replied(bridge, "Done.")
        (bridge["live"] / "7.json").write_text(
            json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
        )
        read = outcome(await call(app, "read_session_output", {"session": "desk", **handle}))
        await call(app, "list_active_sessions", handle)  # its reply was read: a quiet follow
        await compaction_running(bridge, app)
        await call(app, "list_active_sessions", handle)
        bridge["held"].set()
        still = outcome(await call(app, "follow_session", {"session": "desk", "follow": False, **handle}))
    assert read["reply"] == "Done."
    assert still["status"] == "not_followed"  # it was still in a quiet follow until then


async def test_a_wait_under_way_when_its_session_s_compaction_begins_waits_through_it(bridge):
    # The second review of 2026-12-05 (ledger F340): a wait begun on the session at rest, before
    # the compaction stopped it, followed the process the stop ended, and said the session ended.
    bridge["held"].clear()
    bridge["woken"].update({**bridge["entry"], "status": "idle"})
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    replied(bridge, "Before the break.")  # turn 0, which the wait comes after
    async with reached(bridge["server"]) as app:
        async with Client(bridge["server"]) as c:
            asked = {"session": "desk", "after": 0, "wait_seconds": 10}
            waiting = asyncio.ensure_future(c.call_tool("wait_for_session", asked))
            await asyncio.sleep(0.2)  # the wait is under way
            await compaction_running(bridge, app)
            await asyncio.sleep(0.3)
            assert not waiting.done(), waiting.result()
            replied(bridge, "Back, and done.")
            bridge["held"].set()
            waited = await waiting
    assert not waited.is_error, waited.content
    assert waited.structured_content["status"] == "idle" and not waited.structured_content["session_ended"]
    assert waited.structured_content["reply"] == "Back, and done."


async def test_a_wait_that_runs_out_while_its_session_is_compacted_says_it_is_compacting(bridge):
    # The second review of 2026-12-05 (ledger F340): "still_working" gave no sign the session
    # wasn't running.
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        async with Client(bridge["server"]) as c:
            waited = await c.call_tool("wait_for_session", {"session": "desk", "wait_seconds": 0.3})
        bridge["held"].set()
    assert waited.structured_content["status"] == "compacting"
    assert not waited.structured_content["session_ended"]


def test_the_connectors_check_leaves_a_session_being_compacted_alone():
    # A session found without its connectors is restarted in place, which would cut its compaction off
    # (the second review of 2026-12-05, ledger F340).
    from claude_voice import compacting

    under_way = compacting.UnderWay()
    under_way.stopping("sid-7", "desk", "/work/app")
    other = {"sessionId": "sid-8", "kind": "bg"}
    assert under_way.running([{"sessionId": "sid-7", "kind": "terminal"}, other]) == [other]
    under_way.over("sid-7")
    back = {"sessionId": "sid-7", "kind": "bg"}
    assert under_way.running([back, other]) == [back, other]


async def test_a_session_s_name_is_looked_up_among_running_and_compacting_sessions_together(bridge):
    # The second review of 2026-12-05 (ledger F340): looked up among the sessions being compacted
    # alone, a name that fits a running session too found the one being compacted, and a name the
    # session had before was not found at all. The running one here was active since, so the name is
    # its own (ledger F447); it runs in the desktop app, so a stop of it is refused, not made.
    other = {**bridge["entry"], "pid": 9, "sessionId": "sid-9", "name": "Desk", "status": "idle"}
    other = {**other, "kind": "interactive", "entrypoint": "claude-desktop"}
    (bridge["live"] / "9.json").write_text(json.dumps(other), encoding="utf-8", newline="")
    later = transcripts.transcript_path(bridge["projects"], other["cwd"], "sid-9")
    later.write_text("{}\n", encoding="utf-8", newline="")
    os.utime(later, (time.time() + 3600, time.time() + 3600))
    bridge["store"].rename("sid-7", "desk", "desk", ["old-desk"])
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        async with Client(bridge["server"]) as c:
            either = await c.call_tool("stop_active_session", {"name": "DESK"})
            by_old_name = await c.call_tool("stop_active_session", {"name": "old-desk"})
        bridge["held"].set()
    assert either.structured_content["status"] == "not_stoppable"
    assert by_old_name.structured_content["status"] == "compacting"
    assert [step for step in bridge["done"] if step[0] == "stop"] == [("stop", "sid-7")]  # the compaction's own


async def relay_follows(app):
    """A relay in the Claude app follows the session while it is busy: the handle it was given."""
    followed = outcome(await call(app, "follow_session", {"session": "desk"}))
    assert followed["status"] == "following"
    return {"handle": followed["handle"]}


def replied(bridge, text):
    """The session writes `text` as its reply, after the call that asked for the compaction."""
    folder = bridge["projects"] / project_key_for_directory(bridge["cwd"])
    line = {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
    with (folder / "sid-7.jsonl").open("a", encoding="utf-8", newline="") as f:
        f.write(json.dumps(line) + "\n")


# -- a compaction against messages, restarts and wakes (ledger F343) ----------------------


async def until(check, tries=200):
    for _ in range(tries):
        if check():
            return
        await asyncio.sleep(0.05)


def steps(bridge):
    return [step[0] for step in bridge["done"]]


async def test_a_session_just_sent_a_message_is_not_stopped_to_be_compacted(bridge, monkeypatch):
    # Claude Code may list a session at rest a moment after a message reached it, before the message
    # starts its turn: a stop then would catch the message (the second review of 2026-12-05).
    monkeypatch.setattr(compactions, "JUST_MESSAGED_SECONDS", 0.5)
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    bridge["gate"].clear()
    async with reached(bridge["server"]) as app:
        sending = asyncio.ensure_future(call(app, "message_active_session", {"session": "desk", "message": "Hi"}))
        await until(lambda: False, tries=4)  # it is on its way
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "stop" in steps(bridge), tries=8)
        assert "stop" not in steps(bridge)  # not while the message is on its way
        bridge["gate"].set()
        await sending
        await until(lambda: "stop" in steps(bridge))
    assert steps(bridge)[:2] == ["told", "stop"]


async def test_a_message_for_a_session_whose_compaction_has_begun_is_not_sent(bridge, monkeypatch):
    # Its sender found the session listed, then read its conversation, which takes seconds for a long
    # one the bridge hasn't read yet, while the compaction stopped it.
    looked_up, stopping = asyncio.Event(), threading.Event()
    loop, real = asyncio.get_running_loop(), transcripts.read_raw_transcript

    def slow_reading(sid, cwd, projects_dir):
        if threading.current_thread() is not threading.main_thread() and not looked_up.is_set():
            loop.call_soon_threadsafe(looked_up.set)  # past finding the session: it reads it now
            stopping.wait(10)
        return real(sid, cwd, projects_dir)

    monkeypatch.setattr(transcripts, "read_raw_transcript", slow_reading)
    bridge["held"].clear()
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        sending = asyncio.ensure_future(
            call(app, "message_active_session", {"session": "desk", "message": "Hi"}, tool_use_id="toolu_nobody")
        )
        await asyncio.wait_for(looked_up.wait(), 10)
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        for _ in range(100):  # until the compaction has begun to stop it
            if "stop" in steps(bridge):
                break
            await asyncio.sleep(0.05)
        stopping.set()
        refused = await sending
        bridge["held"].set()
    assert "stop" in steps(bridge) and "told" not in steps(bridge)
    assert "is being compacted" in refused["content"][0]["text"]


@pytest.mark.parametrize("how", ["settled_late", "copy"])
async def test_a_session_stopped_to_be_compacted_is_woken_the_way_a_restart_in_place_wakes_it(
    tmp_path, monkeypatch, how
):
    # Woken before Claude Code had settled its stop, a session started a new, empty one (ledger F271).
    bridge = compact_bridge(
        tmp_path, monkeypatch, **({"settle_after": 0.5} if how == "settled_late" else {"copy": "b8b86e43"})
    )
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "compact" in steps(bridge) and steps(bridge).count("stop") == (2 if how == "copy" else 1))
    if how == "settled_late":
        assert steps(bridge)[:3] == ["stop", "settled", "compact"]
    else:
        assert ("stop", "b8b86e43") in bridge["done"]  # the copy is stopped, and the compaction logged as broken


async def test_a_compaction_asked_for_is_kept_across_a_bridge_restart(bridge):
    # The mark lived only in memory: a restart between the stop and the wake left the session
    # stopped, and nothing knew to wake it (ledger F343).
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {"instructions": "Keep the plan."}, tool_use_id="toolu_compact")
        kept = compactions.kept(bridge["store"])
    assert kept["sid-7"]["instructions"] == "Keep the plan." and kept["sid-7"]["name"] == "desk"


async def test_a_compaction_not_begun_is_taken_up_by_the_restarted_bridge(bridge):
    # The bridge restarts while the session is still at work, and compacts it once the turn ends.
    compactions.keep(
        bridge["store"], "sid-7", name="desk", cwd=bridge["cwd"], instructions="Keep the plan.", remote=False
    )
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["build"]()):
        await until(lambda: bool(bridge["done"]), tries=10)
        assert bridge["done"] == []  # still mid-turn
        (bridge["live"] / "7.json").write_text(
            json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
        )
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["stop", "compact", "told"]
    assert bridge["done"][1][3] == "Keep the plan."
    assert compactions.kept(bridge["store"]) == {}


async def test_a_compaction_cut_off_by_the_bridge_s_stop_stays_kept_with_its_stop(bridge):
    # What the restarted bridge reads to carry on: when the stop was made, and where the
    # conversation stood then, to tell whether its compaction got done.
    path = bridge["projects"] / project_key_for_directory(bridge["cwd"]) / "sid-7.jsonl"
    before = jobs.stamp()
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        running = [t for t in asyncio.all_tasks() if t.get_coro().__name__ == "compaction"]
        for task in running:
            task.cancel()  # as the bridge's stop cancels it
        await asyncio.gather(*running, return_exceptions=True)
    kept = compactions.kept(bridge["store"])["sid-7"]
    assert kept["stopped_at"] >= before and kept["offset"] == path.stat().st_size


def test_a_session_reached_by_a_message_counts_as_busy_for_a_while_after():
    now = [0.0]
    messages = compactions.Messages(clock=lambda: now[0])
    with messages.to("sid-7"):
        assert messages.busy("sid-7")
    now[0] = compactions.JUST_MESSAGED_SECONDS - 1
    assert messages.busy("sid-7")
    now[0] = compactions.JUST_MESSAGED_SECONDS + 1
    assert not messages.busy("sid-7") and not messages.busy("sid-8")


async def test_a_compaction_claude_code_refuses_is_over_with_what_it_answered(tmp_path):
    talk = tmp_path / "talk.jsonl"
    # What stands before the stop isn't this compaction's.
    write(talk, *refused_compact("an older one"), SUMMARY)
    offset = talk.stat().st_size
    write(talk, *refused_compact("Not enough messages to compact."))
    with pytest.raises(RuntimeError, match="Not enough messages to compact"):
        await asyncio.wait_for(compactions.summary_made(talk, offset, lambda: True), 5)
    write(talk, SUMMARY)
    await compactions.summary_made(talk, offset, lambda: False)


async def test_a_compaction_whose_session_comes_to_rest_or_ends_without_a_summary_is_over(tmp_path, monkeypatch):
    monkeypatch.setattr(compactions, "AT_REST_SECONDS", 0.1)
    monkeypatch.setattr(compactions, "LOOK_SECONDS", 0.01)
    with pytest.raises(RuntimeError, match="without compacting"):
        await asyncio.wait_for(compactions.summary_made(tmp_path / "none.jsonl", None, lambda: False), 5)


async def test_a_compaction_that_outlasts_its_time_is_over(tmp_path, monkeypatch):
    monkeypatch.setattr(compactions, "SUMMARY_SECONDS", 0.1)
    monkeypatch.setattr(compactions, "LOOK_SECONDS", 0.01)
    with pytest.raises(RuntimeError, match="took longer"):
        await asyncio.wait_for(compactions.summary_made(tmp_path / "none.jsonl", None, lambda: True), 5)


def stopped_before_the_restart(bridge, compacted, settled=True, listed=None):
    """The store as a bridge restarted after the stop left it, and the transcript as the stop left it,
    compacted since or not. With `settled`, Claude Code settled that stop; `listed` is how it lists
    the session now, if at all."""
    path = bridge["projects"] / project_key_for_directory(bridge["cwd"]) / "sid-7.jsonl"
    offset = path.stat().st_size
    compactions.keep(
        bridge["store"],
        "sid-7",
        name="desk",
        cwd=bridge["cwd"],
        instructions=None,
        remote=False,
        stopped_at=jobs.stamp(),
        offset=offset,
    )
    if compacted:
        with path.open("a", encoding="utf-8", newline="") as f:
            f.write(json.dumps({"type": "system", "subtype": "compact_boundary"}) + "\n")
    if listed:
        (bridge["live"] / "7.json").write_text(json.dumps(listed), encoding="utf-8", newline="")
    else:
        (bridge["live"] / "7.json").unlink(missing_ok=True)
    if settled:
        with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
            f.write(f"[{jobs.stamp()}] [bg] bg settled sid-7 (killed)\n")
    bridge["woken"].update(bridge["entry"], status="idle")


@pytest.mark.parametrize("compacted", [True, False])
async def test_a_compaction_taken_up_after_a_restart_compacts_only_a_conversation_not_compacted_yet(bridge, compacted):
    stopped_before_the_restart(bridge, compacted=compacted)
    async with reached(bridge["build"]()):
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == (["wake", "told"] if compacted else ["compact", "told"])
    assert "compacted this conversation" in bridge["done"][-1][2]
    assert compactions.kept(bridge["store"]) == {}


@pytest.mark.parametrize("compacted", [True, False])
async def test_a_compaction_taken_up_after_its_wake_only_tells_the_session_to_carry_on(bridge, compacted):
    # The old bridge had woken the session, and Claude Code lists it in the background again; with
    # its conversation not compacted, the compaction failed, or the restart came before it ended.
    stopped_before_the_restart(bridge, compacted=compacted, listed={**bridge["entry"], "status": "idle"})
    async with reached(bridge["build"]()):
        await until(lambda: "told" in steps(bridge))
        await until(lambda: False, tries=4)  # room for a wrong step after it
    assert steps(bridge) == ["told"]
    said = bridge["done"][-1][2]
    assert ("compacted this conversation" in said) if compacted else ("the compaction failed" in said)


@pytest.mark.parametrize("stop", ["settles", "never_made"])
async def test_a_compaction_taken_up_after_a_restart_whose_stop_has_not_settled_waits_for_it_or_starts_over(
    tmp_path, monkeypatch, stop
):
    # The store keeps stopped_at just before the stop, so a bridge killed then left a stop under
    # way, or none at all (the review of 2026-12-07).
    monkeypatch.setattr(server, "STOP_SECONDS", 1.0)
    bridge = compact_bridge(tmp_path, monkeypatch)
    stopped_before_the_restart(bridge, compacted=False, settled=False, listed=bridge["entry"])  # at work
    async with reached(bridge["build"]()):
        await until(lambda: False, tries=6)
        assert bridge["done"] == []  # not told to carry on, nor compacted beside it
        if stop == "settles":
            (bridge["live"] / "7.json").unlink()
            with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
                f.write(f"[{jobs.stamp()}] [bg] bg settled sid-7 (killed)\n")
        else:
            # Starting over, it waits for the turn's end, with the old stop no longer kept: a restart
            # now must not take it for made.
            await until(lambda: not compactions.kept(bridge["store"])["sid-7"]["stopped_at"], tries=60)
            assert not compactions.kept(bridge["store"])["sid-7"]["stopped_at"] and bridge["done"] == []
            (bridge["live"] / "7.json").write_text(
                json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
            )
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == (["compact", "told"] if stop == "settles" else ["stop", "compact", "told"])


async def test_a_compaction_taken_up_after_a_restart_doesn_t_wake_a_session_still_coming_up_from_its_wake(bridge):
    # The old bridge woke it, and Claude Code lists a long conversation only 20 to 25 s later (F285).
    stopped_before_the_restart(bridge, compacted=True)
    spawned = jobs.stamp(datetime.now(UTC) + timedelta(seconds=1))  # after the settle
    with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
        f.write(f"[{spawned}] [bg] bg spawned sid-7\n")
    async with reached(bridge["build"]()):
        await until(lambda: False, tries=10)
        assert bridge["done"] == []  # no second wake
        (bridge["live"] / "7.json").write_text(
            json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
        )
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["told"]


async def test_a_compaction_taken_up_after_a_restart_waits_for_claude_ai_before_it_compacts_and_wakes(
    tmp_path, monkeypatch
):
    # At a PC's start the network may not be back, and a session woken then runs without its
    # claude.ai connectors (Q104), as the wakes at start know.
    monkeypatch.setattr(server, "READY_RETRY_SECONDS", 0.05)
    held = {}

    async def claude_ai_answers():
        held["bridge"]["done"].append(("asked",))
        return steps(held["bridge"]).count("asked") > 2

    bridge = held["bridge"] = compact_bridge(tmp_path, monkeypatch, connectors_reachable=claude_ai_answers)
    stopped_before_the_restart(bridge, compacted=False)
    async with reached(bridge["build"]()):
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["asked", "asked", "asked", "compact", "told"]


async def test_a_compaction_taken_up_after_a_restart_looks_again_after_its_wait_for_claude_ai(tmp_path, monkeypatch):
    # The old bridge's wake can be listed while the take-up waits for claude.ai, for minutes at a
    # PC's start, and a compaction and a wake then would run beside the woken session (the second
    # review of 2026-12-07).
    held = {}

    async def claude_ai_answers():
        bridge = held["bridge"]
        (bridge["live"] / "7.json").write_text(
            json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
        )
        return True

    bridge = held["bridge"] = compact_bridge(tmp_path, monkeypatch, connectors_reachable=claude_ai_answers)
    stopped_before_the_restart(bridge, compacted=False)
    async with reached(bridge["build"]()):
        await until(lambda: "told" in steps(bridge))
        await until(lambda: False, tries=4)  # room for a wrong step after it
    assert steps(bridge) == ["told"]


@pytest.mark.parametrize("watching", [True, False])
async def test_only_a_bridge_that_watches_its_sessions_takes_up_the_compactions_a_restart_cut_off(
    tmp_path, monkeypatch, watching
):
    # A stdio bridge, for a local MCP client, opens the same database as the service beside it.
    bridge = compact_bridge(tmp_path, monkeypatch, take_up_compactions=watching)
    stopped_before_the_restart(bridge, compacted=False)
    async with reached(bridge["build"]()):
        await until(lambda: "told" in steps(bridge), tries=40 if watching else 10)
    assert steps(bridge) == (["compact", "told"] if watching else [])
    assert ("sid-7" in compactions.kept(bridge["store"])) is not watching


# -- a compaction against a restart in place, as the connectors check makes one (ledger F364) --


def mended_bridge(tmp_path, monkeypatch, claude_ai_answers, **more):
    """A bridge that watches its sessions, so its connectors check runs every 0.1 s. It finds the
    session without its claude.ai connectors until a wake has started it again. `more` goes to
    compact_bridge."""
    monkeypatch.setattr(compactions, "JUST_MESSAGED_SECONDS", 0.1)
    settings = tmp_path / "config.toml"
    settings.write_text("wake_at_start = []\n", encoding="utf-8", newline="")
    (tmp_path / "jobs").mkdir()

    async def none():
        return []

    async def no_ids():
        return set()

    bridge = compact_bridge(
        tmp_path,
        monkeypatch,
        watch_interval=0.1,
        repo_config=config.load(settings, env={"HOME": str(tmp_path)}),
        background_jobs=none,
        background_sessions=no_ids,
        jobs_dir=tmp_path / "jobs",
        connectors_reachable=claude_ai_answers,
        **more,
    )
    monkeypatch.setattr(connectors, "missing", lambda cache, d: "wake" not in steps(bridge))
    bridge["woken"].update(bridge["entry"], status="idle")
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    return bridge


async def test_a_session_being_restarted_in_place_is_not_taken_for_ended_by_its_compaction(tmp_path, monkeypatch):
    # The restart takes it off the list until its wake, and a compaction that looked then dropped
    # itself as ended: the session came back never compacted nor told to carry on.
    bridge = held_restart_bridge(tmp_path, monkeypatch)
    bridge["waking"].clear()
    async with reached(bridge["build"]()) as app:
        await restart_under_way(bridge, app)
        await until(lambda: False, tries=10)  # the compaction looks while the restart is under way
        bridge["waking"].set()
        await until(lambda: "compact" in steps(bridge))
    assert steps(bridge)[:4] == ["stop", "wake", "stop", "compact"]


async def test_a_session_being_compacted_is_not_restarted_in_place(tmp_path, monkeypatch):
    # The connectors check saw it at rest and waited on claude.ai, and the compaction stopped it
    # meanwhile: a restart then woke it while /compact still wrote its conversation.
    asked, go = asyncio.Event(), asyncio.Event()

    async def claude_ai_answers():
        asked.set()
        await go.wait()
        return True

    bridge = mended_bridge(tmp_path, monkeypatch, claude_ai_answers)
    bridge["gate"].clear()
    bridge["held"].clear()
    async with reached(bridge["build"]()) as app:
        sending = asyncio.ensure_future(call(app, "message_active_session", {"session": "desk", "message": "Hi"}))
        await until(lambda: False, tries=4)
        scheduled = outcome(await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact"))
        assert scheduled["status"] == "scheduled"
        await asyncio.wait_for(asked.wait(), 10)  # the check is past its look at the session
        bridge["gate"].set()
        await sending
        await until(lambda: "compact" in steps(bridge))
        go.set()
        await until(lambda: False, tries=10)  # room for a wrong restart
        bridge["held"].set()
        await until(lambda: steps(bridge).count("told") == 2)
    assert steps(bridge)[:3] == ["told", "stop", "compact"] and steps(bridge).count("stop") == 1


async def test_a_session_just_sent_a_message_is_not_restarted_in_place(tmp_path, monkeypatch):
    """The connectors check saw it at rest and waited on claude.ai; a message reached it meanwhile, and
    the restart's stop ended the turn it started."""
    bridge = held_restart_bridge(tmp_path, monkeypatch)
    monkeypatch.setattr(compactions, "JUST_MESSAGED_SECONDS", 60)
    async with reached(bridge["build"]()) as app:
        await asyncio.wait_for(bridge["asked"].wait(), 10)
        await call(app, "message_active_session", {"session": "desk", "message": "Hi"})
        bridge["go"].set()
        await until(lambda: False, tries=10)  # room for a wrong restart
    assert steps(bridge) == ["told"]


async def test_a_session_that_started_a_turn_since_is_not_restarted_in_place(tmp_path, monkeypatch):
    """The connectors check saw it at rest and waited on claude.ai; the owner typed in it meanwhile, and
    the restart's stop ended that turn."""
    bridge = held_restart_bridge(tmp_path, monkeypatch)
    async with reached(bridge["build"]()) as app:
        await asyncio.wait_for(bridge["asked"].wait(), 10)
        assert app
        (bridge["live"] / "7.json").write_text(
            json.dumps({**bridge["entry"], "status": "busy"}), encoding="utf-8", newline=""
        )
        bridge["go"].set()
        await until(lambda: False, tries=10)  # room for a wrong restart
    assert steps(bridge) == []


def followed_desk(bridge):
    """A relay's handle that the next send makes follow the session."""
    bridge["store"].set_setting("relay_handles", {"Juniper": {"used": time.time(), "sessions": {}}})
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    return {"handle": "Juniper"}


@pytest.mark.parametrize("named", [{}, {"session": "desk"}])
async def test_a_followed_session_being_restarted_in_place_is_not_taken_for_ended(tmp_path, monkeypatch, named):
    """The relay was told it had ended, with every reply read, and stopped following it."""
    bridge = held_restart_bridge(tmp_path, monkeypatch)
    handle = followed_desk(bridge)
    bridge["waking"].clear()
    async with reached(bridge["build"]()) as app:
        await asyncio.wait_for(bridge["asked"].wait(), 10)
        await call(app, "message_active_session", {"session": "desk", "message": "Report", **handle})
        await asyncio.sleep(0.3)  # past the moment a message holds the restart back
        bridge["go"].set()
        await until(lambda: "stop" in steps(bridge) and not (bridge["live"] / "7.json").exists())
        away = outcome(await call(app, "wait_for_session", {"wait_seconds": 0.2, **named, **handle}))
        read = await call(app, "read_session_output", {"session": "desk"})
        bridge["waking"].set()
        await until(lambda: (bridge["live"] / "7.json").exists())
        listed = outcome(await call(app, "list_active_sessions", handle))
    assert away["status"] == ("restarting" if named else "still_working")
    assert "desk (restarting): nothing new" in away["news"]
    assert "is being restarted in place" in read["content"][0]["text"]
    assert "desk (idle): nothing new" in listed["news"]


async def test_a_wait_on_a_named_session_goes_on_through_its_restart_in_place(tmp_path, monkeypatch):
    bridge = held_restart_bridge(tmp_path, monkeypatch)
    handle = followed_desk(bridge)
    bridge["waking"].clear()
    async with reached(bridge["build"]()) as app:
        await asyncio.wait_for(bridge["asked"].wait(), 10)
        await call(app, "message_active_session", {"session": "desk", "message": "Report", **handle})
        await asyncio.sleep(0.3)
        waiting = asyncio.ensure_future(
            call(app, "wait_for_session", {"session": "desk", "after": 0, "wait_seconds": 2, **handle})
        )
        await asyncio.sleep(0.1)
        bridge["go"].set()
        await until(lambda: "stop" in steps(bridge))
        await asyncio.sleep(0.6)  # the wait looks while nothing is listed
        bridge["waking"].set()
        await until(lambda: "wake" in steps(bridge))
        out = outcome(await waiting)
    assert out["status"] == "still_working" and out["session_ended"] is False


async def test_a_session_the_bridge_is_about_to_have_go_on_is_not_said_to_have_ended_silent(tmp_path, monkeypatch):
    """Woken from its compaction, it sits idle until it is told to carry on, up to half a minute later."""
    monkeypatch.setattr(following, "SILENT_SECONDS", 0.2)
    monkeypatch.setattr(following, "SILENT_UNLANDED_SECONDS", 0.2)
    monkeypatch.setattr(server, "RELISTED_SECONDS", 2.0)
    monkeypatch.setattr(compactions, "JUST_MESSAGED_SECONDS", 0.1)
    bridge = compact_bridge(tmp_path, monkeypatch, writing_grace=0.0)
    handle = followed_desk(bridge)
    linked = {**bridge["entry"], "bridgeSessionId": "session_x"}
    listed = bridge["live"] / "7.json"
    listed.write_text(json.dumps({**linked, "status": "busy"}), encoding="utf-8", newline="")
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["build"]()) as app:
        await call(app, "message_active_session", {"session": "desk", "message": "Compact, then report", **handle})
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        listed.write_text(json.dumps({**linked, "status": "idle"}), encoding="utf-8", newline="")
        await until(lambda: "compact" in steps(bridge))
        out = outcome(await call(app, "wait_for_session", {"wait_seconds": 1, **handle}))
        assert steps(bridge).count("told") == 1  # not yet told to carry on
    assert out["status"] == "still_working" and "wrote nothing" not in out["next_step"]


async def test_a_session_woken_from_its_compaction_can_be_restarted_in_place(tmp_path, monkeypatch):
    # Once listed in the background again, it is back, and the connectors check restarts it like any
    # other session when it came back without its claude.ai connectors (the review of 2026-12-08).
    async def claude_ai_answers():
        return True

    bridge = mended_bridge(tmp_path, monkeypatch, claude_ai_answers)
    monkeypatch.setattr(
        connectors, "missing", lambda cache, d: "compact" in steps(bridge) and "wake" not in steps(bridge)
    )
    async with reached(bridge["build"]()) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "wake" in steps(bridge))
    assert [step for step in steps(bridge) if step != "told"][:4] == ["stop", "compact", "stop", "wake"]


async def test_a_woken_session_is_told_again_when_a_send_fails(tmp_path, monkeypatch):
    # Its inbox not up a moment after its wake, the first carry-on fails (ledger F119).
    monkeypatch.setattr(server, "CARRY_ON_RETRY_SECONDS", 0.1)
    box = Refusing()
    bridge = compact_bridge(tmp_path, monkeypatch, inbox=box)
    bridge["woken"].update(bridge["entry"], status="idle")
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: len(box.handed) == server.CARRY_ON_TRIES, tries=600)
    assert len(box.handed) == server.CARRY_ON_TRIES and steps(bridge)[:3] == ["stop", "compact"]


async def test_a_woken_session_still_at_work_after_a_minute_is_told_anyway(bridge, monkeypatch):
    """Another message reached it first, and its turn outlasted the look for it at rest: it was never
    told to carry on with its own work, and was recorded as not seen running."""
    monkeypatch.setattr(server, "RESUMED_SECONDS", 0.3)
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    bridge["woken"].update(bridge["entry"], status="busy")
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge)[-2:] == ["compact", "told"]
    assert fed(bridge, "compaction_not_told") == []


async def test_a_session_its_compaction_couldn_t_tell_to_carry_on_is_recorded_for_the_owner(bridge, monkeypatch):
    # Untold, it sits idle for good (ledger F119), as after a wake Claude Code never lists.
    monkeypatch.setattr(server, "RESUMED_SECONDS", 0.3)
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: bool(fed(bridge, "compaction_not_told")))
    [(session, text)] = fed(bridge, "compaction_not_told")
    assert session == "desk" and "couldn't confirm it told it to carry on" in text


async def test_a_woken_session_is_told_once_a_restart_in_place_brings_it_back(tmp_path, monkeypatch):
    # The connectors check may restart it while it sits idle waiting to be told, and the restart can
    # take longer than the look for it running again (the review of 2026-12-08).
    go = asyncio.Event()

    async def claude_ai_answers():
        await go.wait()
        return True

    monkeypatch.setattr(server, "RELISTED_SECONDS", 1.5)  # the restart starts during this wait
    monkeypatch.setattr(server, "RESUMED_SECONDS", 0.3)
    bridge = mended_bridge(tmp_path, monkeypatch, claude_ai_answers)
    monkeypatch.setattr(connectors, "missing", lambda cache, d: "wake" not in steps(bridge))
    linked = {**bridge["entry"], "status": "idle", "bridgeSessionId": "cse_7"}
    (bridge["live"] / "7.json").write_text(json.dumps(linked), encoding="utf-8", newline="")
    async with reached(bridge["build"]()) as app:
        asked = outcome(await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact"))
        assert asked["status"] == "scheduled"
        await until(lambda: "compact" in steps(bridge))
        bridge["waking"].clear()  # the restart's wake comes back late
        go.set()
        await until(lambda: steps(bridge).count("stop") == 2)
        await until(lambda: False, tries=50)
        bridge["waking"].set()
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge)[:5] == ["stop", "compact", "stop", "wake", "told"]


# -- the gaps left after F343 (ledger F361) -------------------------------------------------


async def test_a_compaction_taken_up_after_its_session_was_woken_on_it_is_seen_through_not_made_again(bridge):
    stopped_before_the_restart(bridge, compacted=False, listed={**bridge["entry"], "status": "busy"})
    async with reached(bridge["build"]()):
        await until(lambda: False, tries=10)
        assert steps(bridge) == []  # it is still at it
        write(transcript_of(bridge["projects"], bridge["cwd"]), SUMMARY)
        listed_compacting(bridge, status="idle")
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["told"]
    assert "compacted this conversation" in bridge["done"][-1][2]


async def test_a_compaction_taken_up_after_a_restart_whose_stop_was_never_asked_starts_over_soon(tmp_path, monkeypatch):
    # The old bridge kept the stop's time and went before it asked Claude Code for the stop, so the
    # session runs on at rest and reachable, and five minutes as "compacting" would refuse its messages.
    monkeypatch.setattr(server, "UNASKED_STOP_SECONDS", 0.5)
    bridge = compact_bridge(tmp_path, monkeypatch)
    stopped_before_the_restart(bridge, compacted=False, settled=False, listed={**bridge["entry"], "status": "idle"})
    compactions.keep(bridge["store"], "sid-7", stop_asked=False)
    async with reached(bridge["build"]()):
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["stop", "compact", "told"]


async def test_a_compaction_taken_up_after_a_restart_waits_five_minutes_for_its_stop_to_settle(tmp_path, monkeypatch):
    # The stop a bridge made just before its restart can take minutes to settle (F274).
    monkeypatch.setattr(server, "STOP_SECONDS", 4.0)
    bridge = compact_bridge(tmp_path, monkeypatch)
    stopped_before_the_restart(bridge, compacted=False, settled=False, listed=bridge["entry"])
    async with reached(bridge["build"]()):
        await until(lambda: False, tries=40)  # two seconds
        assert bridge["done"] == []
        (bridge["live"] / "7.json").unlink()
        with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
            f.write(f"[{jobs.stamp()}] [bg] bg settled sid-7 (killed)\n")
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["compact", "told"]


@pytest.mark.parametrize("failed", ["refused", "started"])
async def test_a_failed_wake_of_a_session_stopped_to_be_compacted_is_tried_again(bridge, monkeypatch, failed):
    # A wake that failed but started the session all the same isn't made a second time.
    monkeypatch.setattr(server, "WAKE_RETRY_SECONDS", 0.05)
    bridge["wake_fails"].append(failed)
    bridge["woken"].update(bridge["entry"], status="idle")
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "told" in steps(bridge))
    tried = ["wake_failed", "compact"] if failed == "refused" else ["wake_failed"]
    assert steps(bridge) == ["stop", *tried, "told"]


@pytest.mark.parametrize("which", ["first", "last"])
async def test_a_compaction_s_failed_wake_that_started_its_session_all_the_same_is_not_made_again(
    bridge, monkeypatch, which
):
    # Claude Code lists a long conversation only 20 to 25 s after its start (F285), longer than the
    # wait between tries; and the last try may start it too.
    monkeypatch.setattr(server, "WAKE_RETRY_SECONDS", 0.05)
    tries = ["starting"] if which == "first" else ["refused"] * (server.WAKE_TRIES - 1) + ["starting"]
    bridge["wake_fails"].extend(tries)
    bridge["woken"].update(bridge["entry"], status="idle")
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "told" in steps(bridge))
        await until(lambda: False, tries=4)
    assert steps(bridge) == ["stop", *["wake_failed"] * len(tries), "told"]
    assert "compacted this conversation" in bridge["done"][-1][2]
    assert bridge["store"].db.execute("SELECT kind FROM feed WHERE kind = 'compaction_wake_failed'").fetchall() == []


async def test_a_session_its_compaction_couldn_t_wake_is_recorded_for_the_owner(bridge, monkeypatch):
    monkeypatch.setattr(server, "WAKE_RETRY_SECONDS", 0.05)
    bridge["wake_fails"].extend(["refused"] * server.WAKE_TRIES * 2)  # on /compact, then on nothing
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: steps(bridge).count("wake_failed") == server.WAKE_TRIES * 2)
        await until(lambda: False, tries=4)
    feed = bridge["store"].db.execute("SELECT session, kind, text FROM feed").fetchall()
    assert [(session, kind) for session, kind, _ in feed if kind == "compaction_wake_failed"] == [
        ("desk", "compaction_wake_failed")
    ]


def ended(bridge, how="crashed"):
    """The session's process ends, as Claude Code lists it no more and its daemon log says."""
    (bridge["live"] / "7.json").unlink()
    with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
        f.write(f"[{jobs.stamp()}] [bg] bg settled sid-7 ({how})\n")


@pytest.mark.parametrize("why", ["ended", "not_started"])
async def test_a_session_stopped_to_be_compacted_is_always_woken_again_compacted_or_not(bridge, monkeypatch, why):
    # Killed for memory while it compacted, or refused by Claude Code on /compact, it stayed down
    # (the review of 2026-12-24).
    monkeypatch.setattr(server, "WAKE_RETRY_SECONDS", 0.05)
    bridge["woken"].update(bridge["entry"], status="idle")
    if why == "not_started":
        bridge["wake_fails"].extend(["refused"] * server.WAKE_TRIES)
    async with reached(bridge["server"]) as app:
        if why == "ended":
            await compaction_running(bridge, app)
            ended(bridge)
        else:
            (bridge["live"] / "7.json").write_text(json.dumps(bridge["woken"]), encoding="utf-8", newline="")
            await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "told" in steps(bridge))
    first = ["compact"] if why == "ended" else ["wake_failed"] * server.WAKE_TRIES
    assert steps(bridge) == ["stop", *first, "wake", "told"]
    assert "the compaction failed" in bridge["done"][-1][2]
    assert bridge["store"].db.execute("SELECT kind FROM feed WHERE kind = 'compaction_wake_failed'").fetchall() == []


async def test_a_session_the_owner_archived_while_it_compacted_is_not_woken_again(bridge):
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
            f.write(f"[{jobs.stamp()}] [bg] bg spawned sid-7\n")
        said = "Remote Control disconnected: archived from another device or app (code 4090)"
        write(transcript_of(bridge["projects"], bridge["cwd"]), {"content": said, "timestamp": jobs.stamp()})
        ended(bridge, "killed")
        await until(lambda: not compactions.kept(bridge["store"]))
    assert compactions.kept(bridge["store"]) == {}
    assert steps(bridge) == ["stop", "compact"]


async def test_a_session_is_taken_for_down_after_its_compaction_only_once_it_stays_off_the_list(bridge, monkeypatch):
    # A listing that misses it for a moment would have a second copy started beside it.
    monkeypatch.setattr(server, "DOWN_SECONDS", 1.5)
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        (bridge["live"] / "7.json").unlink()
        write(transcript_of(bridge["projects"], bridge["cwd"]), *refused_compact("Not enough messages to compact."))
        await until(lambda: False, tries=10)
        listed_compacting(bridge, status="idle")
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["stop", "compact", "told"]


def spawned(bridge, ago=0):
    """Claude Code's daemon log says it started the session, `ago` seconds ago."""
    with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
        f.write(f"[{jobs.stamp(datetime.now(UTC) - timedelta(seconds=ago))}] [bg] bg spawned sid-7\n")


async def test_a_session_that_ends_once_its_compaction_is_over_is_woken_again(bridge, monkeypatch):
    # Ended just after its summary, it stayed down, said to sit idle (the second review of 2026-12-24).
    monkeypatch.setattr(server, "RESUMED_SECONDS", 0.5)
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        write(transcript_of(bridge["projects"], bridge["cwd"]), SUMMARY)
        ended(bridge)
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["stop", "compact", "wake", "told"]
    assert "compacted this conversation" in bridge["done"][-1][2]


async def test_a_session_that_ended_while_it_compacted_is_woken_only_once_that_end_is_settled(bridge, monkeypatch):
    # Woken sooner, it started a new, empty session (ledger F271).
    monkeypatch.setattr(jobs, "STARTING_SECONDS", 0)
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        spawned(bridge)
        (bridge["live"] / "7.json").unlink()
        await until(lambda: "wake" in steps(bridge), tries=50)
        assert steps(bridge) == ["stop", "compact"]
        with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
            f.write(f"[{jobs.stamp()}] [bg] bg settled sid-7 (crashed)\n")
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["stop", "compact", "wake", "told"]


async def test_a_session_opened_in_a_window_between_two_wakes_is_not_woken_again(bridge, monkeypatch):
    monkeypatch.setattr(server, "WAKE_RETRY_SECONDS", 0.5)
    bridge["wake_fails"].append("refused")
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "wake_failed" in steps(bridge))
        window = {**bridge["entry"], "kind": "interactive", "status": "idle"}
        (bridge["live"] / "7.json").write_text(json.dumps(window), encoding="utf-8", newline="")
        await until(lambda: not compactions.kept(bridge["store"]))
    assert steps(bridge) == ["stop", "wake_failed"] and compactions.kept(bridge["store"]) == {}


@pytest.mark.parametrize("compacted", [True, False])
async def test_a_session_archived_while_it_compacted_is_not_woken_by_a_restarted_bridge(bridge, compacted):
    stopped_before_the_restart(bridge, compacted=compacted)
    compactions.keep(bridge["store"], "sid-7", stopped_at=jobs.stamp(datetime.now(UTC) - timedelta(seconds=60)))
    spawned(bridge, ago=30)
    said = "Remote Control disconnected: archived from another device or app (code 4090)"
    write(transcript_of(bridge["projects"], bridge["cwd"]), {"content": said, "timestamp": jobs.stamp()})
    with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
        f.write(f"[{jobs.stamp()}] [bg] bg settled sid-7 (killed)\n")
    async with reached(bridge["build"]()):
        await until(lambda: not compactions.kept(bridge["store"]))
    assert steps(bridge) == [] and compactions.kept(bridge["store"]) == {}


async def test_a_compaction_finds_its_session_s_conversation_under_another_project(bridge):
    # Where a session working in a worktree has it: looked for under its folder's own, a compaction that
    # worked was told as failed.
    stopped_before_the_restart(bridge, compacted=True)
    here = transcript_of(bridge["projects"], bridge["cwd"])
    (bridge["projects"] / "a-worktree").mkdir()
    here.rename(bridge["projects"] / "a-worktree" / here.name)
    async with reached(bridge["build"]()):
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["wake", "told"]


@pytest.mark.parametrize("compacted", [True, False])
async def test_a_compaction_taken_up_after_a_restart_leaves_a_session_opened_in_a_window_alone(bridge, compacted):
    window = {**bridge["entry"], "kind": "interactive", "status": "idle"}
    stopped_before_the_restart(bridge, compacted=compacted, listed=window)
    async with reached(bridge["build"]()):
        await until(lambda: not compactions.kept(bridge["store"]))
        await until(lambda: False, tries=4)
    assert compactions.kept(bridge["store"]) == {} and steps(bridge) == []


async def test_a_summary_made_before_the_compaction_is_not_taken_for_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(compactions, "AT_REST_SECONDS", 0.1)
    monkeypatch.setattr(compactions, "LOOK_SECONDS", 0.01)
    talk = tmp_path / "talk.jsonl"
    write(talk, SUMMARY)
    with pytest.raises(RuntimeError, match="without compacting"):
        await asyncio.wait_for(compactions.summary_made(talk, None, lambda: False), 5)


async def test_a_compaction_waits_five_minutes_for_its_session_s_stop(tmp_path, monkeypatch):
    # A stop once took about two minutes, with a broken relay channel (F274), and a compaction that
    # gave up after 20 s left the session to end later with nothing to wake it.
    bridge = compact_bridge(tmp_path, monkeypatch, stop_after=1.0, start_seconds=0.3)
    bridge["woken"].update(bridge["entry"], status="idle")
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["stop", "compact", "told"]


async def test_a_session_its_compaction_couldn_t_stop_is_told_so(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "STOP_SECONDS", 0.5)
    bridge = compact_bridge(tmp_path, monkeypatch, stop_after=None)
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["stop", "told"]
    assert "didn't compact this conversation" in bridge["done"][-1][2]
    assert compactions.kept(bridge["store"]) == {}


def stuck(tmp_path, monkeypatch):
    """A bridge whose session Claude Code never stops."""
    monkeypatch.setattr(server, "STOP_SECONDS", 0.5)
    bridge = compact_bridge(tmp_path, monkeypatch, stop_after=None)
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    return bridge


def fed(bridge, kind):
    return bridge["store"].db.execute("SELECT session, text FROM feed WHERE kind = ?", (kind,)).fetchall()


async def test_a_session_its_compaction_couldn_t_stop_is_recorded_for_the_owner(tmp_path, monkeypatch):
    # A stop that slow came with a broken relay channel (F274), so telling the session may fail too.
    bridge = stuck(tmp_path, monkeypatch)
    bridge["gate"].clear()  # the telling never gets through
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: bool(fed(bridge, "compaction_not_stopped")))
        bridge["gate"].set()
    [(session, text)] = fed(bridge, "compaction_not_stopped")
    assert session == "desk" and "wasn't compacted" in text


async def test_a_compaction_its_session_s_stop_outlasted_is_over_whatever_comes_of_telling_it(tmp_path, monkeypatch):
    # Kept, a restarted bridge would compact a session just told it wasn't compacted.
    bridge = stuck(tmp_path, monkeypatch)
    bridge["gate"].clear()
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: bool(fed(bridge, "compaction_not_stopped")))
        running = [t for t in asyncio.all_tasks() if t.get_coro().__name__ == "compaction"]
        for task in running:
            task.cancel()  # as the bridge's stop cancels it, while it tells the session
        await asyncio.gather(*running, return_exceptions=True)
    assert compactions.kept(bridge["store"]) == {}


# -- a session the bridge left stopped, which its compaction took for ended (ledger F367) ----


async def restart_under_way(bridge, app):
    """A compaction scheduled for the session, held back by its turn, and the connectors check's
    restart in place begun, its stop made, once that turn has ended and before the compaction looks."""
    await asyncio.wait_for(bridge["asked"].wait(), 10)
    listed = bridge["live"] / "7.json"
    listed.write_text(json.dumps({**bridge["entry"], "status": "busy"}), encoding="utf-8", newline="")
    asked = outcome(await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact"))
    assert asked["status"] == "scheduled"
    listed.write_text(json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline="")
    bridge["go"].set()
    await until(lambda: "stop" in steps(bridge))


def held_restart_bridge(tmp_path, monkeypatch):
    """mended_bridge, whose connectors check finds the session at rest, sets `asked` and restarts it
    only once `go` is set."""
    asked, go = asyncio.Event(), asyncio.Event()

    async def claude_ai_answers():
        asked.set()
        await go.wait()
        return True

    bridge = mended_bridge(tmp_path, monkeypatch, claude_ai_answers)
    monkeypatch.setattr(server, "COMPACT_POLL_SECONDS", 1.0)  # between two looks, the restart comes first
    return bridge | {"asked": asked, "go": go}


async def after_a_failed_restart(tmp_path, monkeypatch):
    """The steps when the restart in place's wake fails, with the compaction waiting through it."""
    bridge = held_restart_bridge(tmp_path, monkeypatch)
    bridge["wake_fails"].append("refused")
    async with reached(bridge["build"]()) as app:
        await restart_under_way(bridge, app)
        await until(lambda: "wake_failed" in steps(bridge))
        await until(lambda: "wake" in steps(bridge))
    return steps(bridge)


async def test_a_session_the_bridge_left_stopped_is_not_taken_for_ended_by_its_compaction(tmp_path, monkeypatch):
    # The restart's wake failed, and its compaction, which had waited through the restart, found the
    # session unlisted, took it for ended and dropped itself: nothing woke it again.
    done = await after_a_failed_restart(tmp_path, monkeypatch)
    assert "compact" in done and "wake" in done


async def test_a_session_the_bridge_left_stopped_is_compacted_and_woken_from_that_stop(tmp_path, monkeypatch):
    # It makes no stop of its own, and wakes the session once Claude Code has settled the restart's.
    done = await after_a_failed_restart(tmp_path, monkeypatch)
    assert done[:3] == ["stop", "wake_failed", "compact"]


async def test_a_restart_in_place_tells_a_compaction_waiting_on_its_session_when_it_stopped_it(tmp_path, monkeypatch):
    # And clears it once the session is back, so the compaction stops the session itself, as before.
    bridge = held_restart_bridge(tmp_path, monkeypatch)
    bridge["waking"].clear()
    async with reached(bridge["build"]()) as app:
        await restart_under_way(bridge, app)
        assert compactions.kept(bridge["store"])["sid-7"]["left_stopped_at"]
        bridge["waking"].set()
        await until(lambda: "compact" in steps(bridge))
    assert steps(bridge)[:4] == ["stop", "wake", "stop", "compact"]


async def test_a_compaction_whose_session_the_bridge_left_stopped_is_taken_up_at_start(tmp_path, monkeypatch):
    # The bridge restarted while a restart in place had the session stopped. The restarted bridge
    # dropped the compaction as one whose session had ended, and its wakes at start go by its last
    # look, which may not have seen the session running.
    bridge = held_restart_bridge(tmp_path, monkeypatch)
    bridge["waking"].clear()  # the restart's wake doesn't come back before the bridge stops
    async with reached(bridge["build"]()) as app:
        await restart_under_way(bridge, app)
        cut = [t for t in asyncio.all_tasks() if t.get_coro().__name__ in ("stop_and_wake", "compaction")]
        for task in cut:
            task.cancel()  # as the bridge's stop cancels them
        await asyncio.gather(*cut, return_exceptions=True)
    bridge["waking"].set()
    async with reached(bridge["build"]()):
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["stop", "compact", "told"]


async def test_a_compaction_taken_up_and_started_over_keeps_the_old_stop_as_one_that_may_still_land(
    tmp_path, monkeypatch
):
    # The old bridge asked for the stop and went before it marked it asked, so the take-up started
    # over soon. The stop landed after that, and the compaction took the session for ended.
    monkeypatch.setattr(server, "UNASKED_STOP_SECONDS", 0.5)
    bridge = compact_bridge(tmp_path, monkeypatch)
    stopped_before_the_restart(bridge, compacted=False, settled=False, listed=bridge["entry"])  # at work
    compactions.keep(bridge["store"], "sid-7", stop_asked=False)
    async with reached(bridge["build"]()):
        await until(lambda: not compactions.kept(bridge["store"])["sid-7"]["stopped_at"], tries=60)
        (bridge["live"] / "7.json").unlink()  # the old stop lands
        with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
            f.write(f"[{jobs.stamp()}] [bg] bg settled sid-7 (killed)\n")
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["compact", "told"]


async def test_a_restart_in_place_that_fails_tells_a_compaction_asked_for_meanwhile_when_it_stopped_the_session(
    tmp_path, monkeypatch
):
    # Asked for while Claude Code stopped the session for its restart, after the restart had looked for
    # a compaction to tell, it found no mark when the restart failed (the review of 2026-12-08).
    async def claude_ai_answers():
        return True

    bridge = mended_bridge(tmp_path, monkeypatch, claude_ai_answers, stop_after=1.0)
    bridge["wake_fails"].append("refused")
    async with reached(bridge["build"]()) as app:
        await until(lambda: "stop" in steps(bridge))  # the restart's stop, which takes a second to land
        asked = outcome(await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact"))
        assert asked["status"] == "scheduled"
        await until(lambda: "wake" in steps(bridge))
    assert steps(bridge)[:3] == ["stop", "wake_failed", "compact"]


async def test_a_session_back_since_the_bridge_s_stop_loses_the_mark(tmp_path, monkeypatch):
    # The restart's wake failed as the bridge saw it, yet brought the session up late (F285). Kept, the
    # mark would have the compaction wake the session after any later end, one the owner asked for too.
    bridge = held_restart_bridge(tmp_path, monkeypatch)
    monkeypatch.setattr(connectors, "missing", lambda cache, d: "stop" not in steps(bridge))  # one restart
    bridge["wake_fails"].append("starting")
    async with reached(bridge["build"]()) as app:
        await restart_under_way(bridge, app)
        await until(lambda: "wake_failed" in steps(bridge))
        await until(lambda: (bridge["live"] / "7.json").exists())
        await until(lambda: not compactions.kept(bridge["store"])["sid-7"]["left_stopped_at"])
        assert not compactions.kept(bridge["store"])["sid-7"]["left_stopped_at"]


def left_stopped_by_the_bridge(bridge):
    """A compaction not begun, kept with a stop the bridge made outside it (a restart in place)."""
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    compactions.keep(
        bridge["store"],
        "sid-7",
        name="desk",
        cwd=bridge["cwd"],
        instructions=None,
        remote=False,
        left_stopped_at=jobs.stamp(),
    )


async def test_a_session_the_owner_stops_loses_the_mark_the_bridge_s_own_stop_left_on_its_compaction(bridge):
    # Kept, the compaction waiting on the session would compact it and wake it again; it takes the
    # session for ended instead, as before ledger F367.
    left_stopped_by_the_bridge(bridge)
    restarted = bridge["build"]()
    async with reached(restarted), Client(restarted) as c:
        await c.call_tool("stop_active_session", {"name": "desk"})
        await until(lambda: False, tries=10)  # room for a wrong compaction and wake
    assert steps(bridge) == ["stop"]
    assert compactions.kept(bridge["store"]) == {}


async def test_a_compaction_from_the_bridge_s_stop_waits_for_claude_ai_before_it_compacts_and_wakes(
    tmp_path, monkeypatch
):
    # A PC shutdown during a restart in place leaves the session so, taken up at the next start, maybe
    # before the network is back, and a session woken then runs without its claude.ai connectors (Q104).
    monkeypatch.setattr(server, "READY_RETRY_SECONDS", 0.05)
    held = {}

    async def claude_ai_answers():
        held["bridge"]["done"].append(("asked",))
        return steps(held["bridge"]).count("asked") > 2

    bridge = held["bridge"] = compact_bridge(tmp_path, monkeypatch, connectors_reachable=claude_ai_answers)
    left_stopped_by_the_bridge(bridge)
    (bridge["live"] / "7.json").unlink()
    with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
        f.write(f"[{jobs.stamp()}] [bg] bg settled sid-7 (killed)\n")
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["build"]()):
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["asked", "asked", "asked", "compact", "told"]


async def test_a_session_still_running_five_minutes_after_the_bridge_s_stop_loses_the_mark(tmp_path, monkeypatch):
    # A restart in place whose stop never landed, or a take-up started over: kept, the mark would take
    # a later end of the session, a crash say, for the bridge's stop (the second review of 2026-12-08).
    monkeypatch.setattr(server, "STOP_SECONDS", 1.0)
    bridge = compact_bridge(tmp_path, monkeypatch)
    left_stopped_by_the_bridge(bridge)  # Claude Code still lists it, at work
    async with reached(bridge["build"]()):
        await until(lambda: not compactions.kept(bridge["store"])["sid-7"]["left_stopped_at"], tries=60)
        assert not compactions.kept(bridge["store"])["sid-7"]["left_stopped_at"]
    assert bridge["done"] == []


async def test_a_compaction_takes_up_the_bridge_s_stop_only_once_claude_code_has_settled_it(bridge):
    # Unlisted with no settle since, it may be a running session's registry file read half-written,
    # and its conversation would be compacted while it runs (the second review of 2026-12-08).
    left_stopped_by_the_bridge(bridge)
    (bridge["live"] / "7.json").unlink()
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["build"]()):
        await until(lambda: False, tries=10)
        assert bridge["done"] == []
        with bridge["daemon_log"].open("a", encoding="utf-8", newline="") as f:
            f.write(f"[{jobs.stamp()}] [bg] bg settled sid-7 (killed)\n")
        await until(lambda: "told" in steps(bridge))
    assert steps(bridge) == ["compact", "told"]


# -- the model a session last ran on, kept through its compaction's wake (ledger F376) -----------


async def test_a_session_woken_from_its_compaction_keeps_the_model_it_last_ran_on(tmp_path, monkeypatch):
    # The owner moved the shaman to Fable mid-session, and a wake brought it back on the Opus it
    # started with, which its job record still saved (2026-12-09).
    monkeypatch.setattr(jobs, "wake_background", the_real_wake)  # the bridge builds its own wake from it
    monkeypatch.setattr(procs, "claude_or_fail", lambda: sys.executable)
    ran_wake = tmp_path / "woken"  # the wake's process leaves it as it ends
    wakes = [sys.executable, "-c", f"open({str(ran_wake)!r}, 'w').close()"]
    monkeypatch.setattr(jobs, "wake_command", lambda cli, session_id, prompt=None: wakes)
    jobs_dir = tmp_path / "jobs"
    bridge = compact_bridge(tmp_path, monkeypatch, wake_background=None, wake_to_compact=None, jobs_dir=jobs_dir)
    record = jobs_dir / "sid-7" / "state.json"
    record.parent.mkdir(parents=True)
    started_on = ["--name", "desk", "--effort", "high", "--model", "opus"]
    record.write_text(json.dumps({"sessionId": "sid-7", "respawnFlags": started_on}), encoding="utf-8", newline="")
    path = bridge["projects"] / project_key_for_directory(bridge["cwd"]) / "sid-7.jsonl"
    reply = {"type": "assistant", "message": {"role": "assistant", "model": "claude-fable-5-2"}}
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write(json.dumps(reply) + "\n")
    (bridge["live"] / "7.json").write_text(
        json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8", newline=""
    )
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        await until(lambda: ran_wake.exists())
        await asyncio.sleep(0.3)  # Windows closes an ended process's pipes a moment later
    flags = json.loads(record.read_text(encoding="utf-8"))["respawnFlags"]
    assert flags == ["--name", "desk", "--effort", "high", "--model", "fable"]
    assert steps(bridge)[:1] == ["stop"]
