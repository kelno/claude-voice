"""Sessions named in config.toml's `wake_at_start` are resumed whenever the bridge starts, unless they run.

The bridge already wakes what a shutdown interrupted, but only what it saw running at its last look.
At a shutdown Windows may end a session a moment before the bridge, which then misses it (seen
2026-11-21: the session that coordinates the others stayed down after an update restart). The owner
names the sessions that must always be up; each start, after a boot or a restart of the bridge
alone, resumes those that aren't running, in place, as attach_conversation does, and leaves the
running ones alone.
"""

import asyncio
import json
import logging
import sys
from pathlib import Path

import pytest
from fakes import FakeClaude
from live_files import live_session, session_pid
from mcp.client import Client
from test_start import Starter

from claude_voice import compacting as compactions
from claude_voice import config, transcripts, wake_at_start
from claude_voice.jobs import stamp
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

COORDINATOR = "252eb71d-d82d-4a4b-9212-8ba291e1e692"


def settings(tmp_path, *named, failures_to=(), alert=()):
    path = tmp_path / "config.toml"
    lines = [
        f"{key} = [" + ", ".join(json.dumps(n) for n in names) + "]\n"
        for key, names in (("wake_at_start", named), ("wake_failures_to", failures_to), ("wake_failures_alert", alert))
        if names
    ]
    path.write_text("".join(lines) or "wake_at_start = []\n", encoding="utf-8", newline="")
    return path


def test_the_sessions_to_wake_at_start_are_named_in_config_toml(tmp_path):
    assert wake_at_start.configured(settings(tmp_path, "Coordinator", COORDINATOR)) == ["Coordinator", COORDINATOR]


def test_no_file_or_no_list_names_no_session(tmp_path):
    assert wake_at_start.configured(None) == []
    assert wake_at_start.configured(tmp_path / "missing.toml") == []
    other = tmp_path / "other.toml"
    other.write_text('wake_at_start = "Coordinator"\n', encoding="utf-8", newline="")
    assert wake_at_start.configured(other) == []


def test_the_sessions_told_of_failed_wakes_are_named_in_config_toml(tmp_path):
    assert wake_at_start.told_of_failures(settings(tmp_path, "Coordinator", failures_to=["Coordinator"])) == [
        "Coordinator"
    ]
    assert wake_at_start.told_of_failures(settings(tmp_path, "Coordinator")) == []
    assert wake_at_start.told_of_failures(None) == []


def test_the_message_on_failed_wakes_names_each_session_and_why():
    text = wake_at_start.failures_text(
        [
            ("s-1", "Builder", wake_at_start.INTERRUPTED, "Workspace not\ntrusted"),
            ("", "Notes", wake_at_start.NAMED, "no session has that name"),
        ]
    )
    # One line a session, with the id the next step takes, and a reason kept on its line.
    assert "\n- Builder (s-1), interrupted by the last shutdown: Workspace not trusted\n" in text
    assert "\n- Notes, named in wake_at_start: no session has that name\n" in text
    assert "doesn't list them as running" in text and "attach_conversation" in text


def test_a_failure_that_says_nothing_still_gets_a_reason():
    # asyncio's TimeoutError has no text, and the session told read "Other: " with nothing after it.
    assert "TimeoutError" in wake_at_start.reason(TimeoutError())
    assert wake_at_start.reason(RuntimeError("Workspace not trusted")) == "Workspace not trusted"


def test_a_list_of_sessions_written_as_plain_text_is_said_in_the_log(tmp_path, caplog):
    path = tmp_path / "config.toml"
    path.write_text('wake_failures_to = "Coordinator"\n', encoding="utf-8", newline="")
    with caplog.at_level(logging.WARNING, logger="claude_voice"):
        assert wake_at_start.told_of_failures(path) == []
    assert any("wake_failures_to" in r.message and "list" in r.message for r in caplog.records)


class World:
    """What wake() is given: which sessions run, which it knows, and a resume that records."""

    def __init__(self, running=(), known=None, broken=()):
        self.running = set(running)
        self.records = known or {}
        self.broken = set(broken)
        self.resumed = []

    def runs(self, session):
        return session in self.running

    def known(self, session):
        return self.records.get(session)

    async def resume(self, found):
        if found["claude_session_id"] in self.broken:
            raise RuntimeError("Workspace not trusted")
        self.resumed.append(found["claude_session_id"])


def record(sid, name, cwd="D:/vault"):
    return {"claude_session_id": sid, "name": name, "cwd": cwd}


async def test_a_session_named_to_wake_at_start_is_resumed_when_it_is_not_running(caplog):
    world = World(known={"Coordinator": record(COORDINATOR, "Coordinator")})
    with caplog.at_level(logging.INFO, logger="claude_voice"):
        woken = await wake_at_start.wake(["Coordinator"], world.runs, world.known, world.resume)
    assert woken == [COORDINATOR]
    assert world.resumed == [COORDINATOR]
    assert any("Coordinator" in r.message and "woke" in r.message for r in caplog.records)


async def test_a_session_named_to_wake_at_start_that_already_runs_is_left_alone():
    # A restart of the bridge alone, after a landing: the session runs on, untouched.
    world = World(running={"Coordinator"}, known={"Coordinator": record(COORDINATOR, "Coordinator")})
    assert await wake_at_start.wake(["Coordinator"], world.runs, world.known, world.resume) == []
    assert world.resumed == []


async def test_a_session_running_under_its_id_is_left_alone_when_named_by_an_old_name():
    world = World(running={COORDINATOR}, known={"Coord": record(COORDINATOR, "Coordinator")})
    assert await wake_at_start.wake(["Coord"], world.runs, world.known, world.resume) == []
    assert world.resumed == []


async def test_a_name_no_session_answers_to_is_logged_and_nothing_is_started(caplog):
    world = World()
    with caplog.at_level(logging.INFO, logger="claude_voice"):
        assert await wake_at_start.wake(["Nobody"], world.runs, world.known, world.resume) == []
    assert world.resumed == []
    assert any("Nobody" in r.message and "wake_at_start" in r.message for r in caplog.records)


async def test_a_session_that_will_not_resume_is_logged_and_the_others_still_are(caplog):
    world = World(known={"A": record("s-a", "A"), "B": record("s-b", "B")}, broken={"s-a"})
    with caplog.at_level(logging.INFO, logger="claude_voice"):
        assert await wake_at_start.wake(["A", "B"], world.runs, world.known, world.resume) == ["s-b"]
    assert any("s-a" in r.message and "Workspace not trusted" in r.message for r in caplog.records)


async def test_a_session_still_coming_up_after_its_wake_at_start_counts_as_woken(caplog):
    # A long conversation was listed 20 to 25 s after its wake, past the bridge's wait (F285).
    # Counted as a wake that failed, such a session came up with nobody telling it to run its
    # start-up steps, and nothing said so (the review of 2026-12-23, ledger F541).
    from claude_voice import start_blocked

    class Slow(World):
        async def resume(self, found):
            raise start_blocked.StillStarting(found["name"], found["claude_session_id"], 20.0)

    world = Slow(known={"Coordinator": record(COORDINATOR, "Coordinator")})
    with caplog.at_level(logging.INFO, logger="claude_voice"):
        woken = await wake_at_start.wake(
            ["Coordinator"], world.runs, world.known, world.resume, coming_up=start_blocked.coming_up
        )
    assert woken == [COORDINATOR]
    assert not any("could not wake" in r.message for r in caplog.records)
    assert any("still coming up" in r.message for r in caplog.records)


async def test_a_session_at_a_prompt_after_its_wake_at_start_is_not_counted_as_coming_up(caplog):
    # Its record still shows a need, so it may sit there until the owner answers in a terminal.
    # The failure names the need and the command: said only as "still coming up", the owner would
    # hear that it never came up, not what to type (the second review of 2026-12-23).
    from claude_voice import start_blocked

    need = {"needs": "approve 1 new project MCP server (vam) — attach to respond", "daemonShort": COORDINATOR[:8]}

    class AtPrompt(World):
        async def resume(self, found):
            raise start_blocked.StillStarting(found["name"], found["claude_session_id"], 20.0, need)

    world = AtPrompt(known={"Coordinator": record(COORDINATOR, "Coordinator")})
    with caplog.at_level(logging.INFO, logger="claude_voice"):
        woken = await wake_at_start.wake(
            ["Coordinator"], world.runs, world.known, world.resume, coming_up=start_blocked.coming_up
        )
    assert woken == []
    said = [r.message for r in caplog.records if "could not wake" in r.message]
    assert said and "approve 1 new project MCP server" in said[0] and "claude attach 252eb71d" in said[0]


async def test_a_wake_at_start_that_failed_is_reported_with_its_reason():
    # Written only to the bridge's log, a session that must always be up stayed down with nobody
    # hearing of it (the review of 2026-12-23, ledger F542).
    said = []
    world = World(known={"A": record("s-a", "A"), "B": record("s-b", "B")}, broken={"s-a"})
    woken = await wake_at_start.wake(
        ["A", "B"], world.runs, world.known, world.resume, not_woken=lambda *a: said.append(a)
    )
    assert woken == ["s-b"]
    assert said == [("s-a", "A", "Workspace not trusted")]


async def test_a_name_to_wake_at_start_that_no_session_has_is_reported():
    said = []
    world = World()
    await wake_at_start.wake(["Nobody"], world.runs, world.known, world.resume, not_woken=lambda *a: said.append(a))
    assert said == [("", "Nobody", "no session the bridge knows has that name or id")]


async def test_a_session_still_coming_up_is_not_reported_as_a_wake_that_failed():
    from claude_voice import start_blocked

    class Slow(World):
        async def resume(self, found):
            raise start_blocked.StillStarting(found["name"], found["claude_session_id"], 20.0)

    said = []
    world = Slow(known={"Coordinator": record(COORDINATOR, "Coordinator")})
    await wake_at_start.wake(
        ["Coordinator"],
        world.runs,
        world.known,
        world.resume,
        coming_up=start_blocked.coming_up,
        not_woken=lambda *a: said.append(a),
    )
    assert said == []


async def test_a_session_named_twice_is_resumed_once():
    world = World(known={"Coordinator": record(COORDINATOR, "Coordinator"), COORDINATOR: record(COORDINATOR, "C")})
    assert await wake_at_start.wake(["Coordinator", COORDINATOR], world.runs, world.known, world.resume) == [
        COORDINATOR
    ]
    assert world.resumed == [COORDINATOR]


async def test_the_sessions_to_wake_at_start_wait_until_claude_ai_answers():
    order = []
    answers = iter([False, True])

    async def ready():
        order.append("asked")
        return next(answers)

    world = World(known={"Coordinator": record(COORDINATOR, "Coordinator")})

    async def resume(found):
        order.append("resumed")

    await wake_at_start.wake(["Coordinator"], world.runs, world.known, resume, ready=ready, retry=0)
    assert order == ["asked", "asked", "resumed"]


async def test_nothing_to_wake_at_start_asks_nothing_of_claude_ai():
    asked = []

    async def ready():
        asked.append(1)
        return True

    world = World(running={"Coordinator"})
    await wake_at_start.wake(["Coordinator"], world.runs, world.known, world.resume, ready=ready)
    assert asked == []


# The served bridge: the setting read from config.toml, the session found from Claude Code's job
# record, resumed through the same path as attach_conversation.


class Reader:  # the served bridge warms its side-question reader; no real one here
    async def warm(self):
        pass


def served(
    tmp_path,
    monkeypatch,
    jobs_listed,
    starter,
    was_live=(),
    daemon_log=None,
    failures_to=(),
    wake=("Coordinator",),
    alert=(),
    **extra,
):
    monkeypatch.setattr(transcripts, "shared_reader", Reader)
    work = tmp_path / "vault"
    work.mkdir()
    jobs_dir = tmp_path / "jobs"
    (jobs_dir / COORDINATOR[:8]).mkdir(parents=True)
    (jobs_dir / COORDINATOR[:8] / "state.json").write_text(
        json.dumps({"sessionId": COORDINATOR, "name": "Coordinator", "cwd": str(work), "updatedAt": "2026-11-21"}),
        encoding="utf-8",
        newline="",
    )
    live = tmp_path / "live"
    live.mkdir(exist_ok=True)
    store = Store(tmp_path / "b.db")
    # Never Claude Code's own log: COORDINATOR is a real session's id, and for two minutes after
    # that session woke on this PC, the bridge under test took it for still starting.
    if daemon_log is None:
        daemon_log = tmp_path / "daemon.log"
        daemon_log.write_text("", encoding="utf-8", newline="")

    async def jobs():
        return jobs_listed(work)

    async def background():
        return {j["sessionId"] for j in jobs_listed(work)}

    async def up():
        return True

    srv = build_server(
        SessionManager(store, project_root=tmp_path, client_factory=FakeClaude()),
        live_dir=live,
        watch_interval=60.0,
        wake_background=starter.wake,
        background_jobs=extra.pop("background_jobs", jobs),
        background_sessions=background,
        connectors_reachable=up,
        jobs_dir=jobs_dir,
        repo_config=config.load(
            settings(tmp_path, *wake, failures_to=failures_to, alert=alert), env={"HOME": str(tmp_path)}
        ),
        daemon_log=daemon_log,
        **extra,
    )
    with store.db:  # what the bridge saw running before the shutdown
        for n, sid in enumerate(was_live):
            store.db.execute("INSERT INTO live_snapshot VALUES(?,?,?)", (f"Coordinator{n or ''}", "idle", sid))
    return srv, work, live


async def settle(starter):
    for _ in range(100):
        if starter.woken:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)  # room for a second, wrong wake


def ended(work):
    return [{"sessionId": COORDINATOR, "cwd": str(work), "state": "done", "name": "Coordinator"}]


async def test_the_served_bridge_resumes_a_session_named_to_wake_at_start_it_did_not_see_running(tmp_path, monkeypatch):
    # Seen 2026-11-21: the session ended a moment before the bridge at a shutdown, so the bridge's
    # last look no longer had it and nothing woke it.
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, _ = served(tmp_path, monkeypatch, ended, starter)
    async with Client(srv) as c:
        await settle(starter)
        await c.list_tools()
    assert starter.woken == [(str(work), COORDINATOR)]


async def test_the_served_bridge_leaves_a_session_named_to_wake_at_start_alone_when_it_runs(tmp_path, monkeypatch):
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, live = served(tmp_path, monkeypatch, ended, starter)
    entry = {"pid": session_pid(live, "Coordinator"), "sessionId": COORDINATOR, "cwd": str(work), "name": "Coordinator"}
    live_session(live, {**entry, "kind": "bg"})
    async with Client(srv) as c:
        await settle(starter)
        await c.list_tools()
    assert starter.woken == []


async def test_a_session_already_resumed_because_it_is_named_to_wake_at_start_is_not_woken_again(tmp_path, monkeypatch):
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, _ = served(tmp_path, monkeypatch, ended, starter, was_live=[COORDINATOR])
    async with Client(srv) as c:
        await settle(starter)
        await c.list_tools()
    assert starter.woken == [(str(work), COORDINATOR)]


async def test_a_session_named_to_wake_at_start_that_is_still_starting_is_not_woken_again(tmp_path, monkeypatch):
    # The bridge woke it, then stopped and started again before Claude Code listed it (a long
    # conversation took 20 to 25 s, F285): waking it again could start a second copy.
    from claude_voice import jobs

    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    log = tmp_path / "daemon.log"
    log.write_text(f"[{jobs.stamp()}] [bg] bg spawned {COORDINATOR[:8]} (fleet)\n", encoding="utf-8", newline="")
    srv, work, _ = served(tmp_path, monkeypatch, ended, starter, daemon_log=log)
    async with Client(srv) as c:
        await settle(starter)
        await c.list_tools()
    assert starter.woken == []


@pytest.mark.parametrize("was_live", [(), (COORDINATOR,)])
async def test_a_session_whose_compaction_is_taken_up_again_is_not_woken_at_start(tmp_path, monkeypatch, was_live):
    # A bridge restarted after it stopped the session to compact it takes the compaction up again,
    # and wakes the session itself once the compaction's own process has ended: a wake at start
    # beside it would be a second, maybe while /compact still writes the conversation (ledger F343).
    # Seen running at the last look, it is one the old bridge had woken before a shutdown, which
    # the wake of interrupted sessions would wake a second time.
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    daemon_log = tmp_path / "daemon.log"
    compacted, told = [], []

    async def compact(cwd, sid, instructions, started=None):
        await asyncio.sleep(0.3)  # /compact takes a while, during which the wake at start looks
        compacted.append(sid)

    async def deliver(name, text):
        told.append(name)
        return {"delivered": True}

    srv, work, _ = served(
        tmp_path,
        monkeypatch,
        ended,
        starter,
        was_live=was_live,
        daemon_log=daemon_log,
        compact_stopped=compact,
        deliver=deliver,
        projects_dir=tmp_path / "projects",
    )
    stopped_at = stamp()
    store = Store(tmp_path / "b.db")
    compactions.keep(
        store, COORDINATOR, name="Coordinator", cwd=str(work), instructions=None, remote=False, stopped_at=stopped_at
    )
    daemon_log.write_text(f"[{stamp()}] [bg] bg settled {COORDINATOR[:8]} (killed)\n", encoding="utf-8", newline="")
    async with Client(srv) as c:
        for _ in range(100):
            if compacted and starter.woken:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)  # room for a second, wrong wake
        await c.list_tools()
    assert starter.woken == [(str(work), COORDINATOR)]
    assert compacted == [COORDINATOR]


async def test_a_compaction_not_begun_whose_session_no_longer_runs_at_start_is_dropped(tmp_path, monkeypatch, caplog):
    # The session asked to be compacted and the PC shut down before its turn ended: nothing is left
    # to compact, and the wakes at start bring it back (the review of 2026-12-07). Taken up, it
    # would hold the session back from them while it looked.
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, _ = served(tmp_path, monkeypatch, ended, starter, was_live=[COORDINATOR], daemon_log=tmp_path / "d.log")
    store = Store(tmp_path / "b.db")
    compactions.keep(store, COORDINATOR, name="Coordinator", cwd=str(work), instructions=None, remote=True)
    with caplog.at_level(logging.INFO, logger="claude_voice"):
        async with Client(srv) as c:
            for _ in range(100):
                if starter.woken:
                    break
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.2)  # room for a second, wrong wake
            await c.list_tools()
    assert starter.woken == [(str(work), COORDINATOR)]
    assert compactions.kept(store) == {}
    said = [r.message for r in caplog.records if "compact_after_turn" in r.message]
    assert len(said) == 1 and "dropped" in said[0]


# Claude Code wakes a session with no turn to take, so a session that has steps to run at each start
# (the chief's timers, ledger F451) sat idle until someone wrote to it (owner, 2026-12-19).

OTHER = "7a1b2c3d-0000-4000-8000-000000000001"


def told(sent):
    """The messages the bridge sent, by the name it sent them to."""
    return [(name, text) for name, text in sent if text == wake_at_start.TOLD]


async def until(check, seconds=5.0):
    for _ in range(int(seconds / 0.02)):
        if check():
            return
        await asyncio.sleep(0.02)


async def test_a_session_woken_at_the_bridge_s_start_is_told_to_run_its_start_up_steps(tmp_path, monkeypatch):
    sent = []

    async def deliver(name, text):
        sent.append((name, text))
        return {"delivered": True, "detail": ""}

    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, _ = served(tmp_path, monkeypatch, ended, starter, deliver=deliver)
    async with Client(srv) as c:
        await settle(starter)
        await until(lambda: told(sent))
        await asyncio.sleep(0.2)  # room for a second, wrong message
        await c.list_tools()
    assert starter.woken == [(str(work), COORDINATOR)]
    assert told(sent) == [("Prompt test", wake_at_start.TOLD)]


async def test_the_served_bridge_tells_a_session_listed_after_the_start_wait(tmp_path, monkeypatch):
    # A long conversation is listed after the bridge's wait for a start (F285): the wake at start
    # still tells it to run its start-up steps once it is up.
    from claude_voice import jobs

    sent = []

    async def deliver(name, text):
        sent.append((name, text))
        return {"delivered": True, "detail": ""}

    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")

    class Slow(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            with log.open("a", encoding="utf-8", newline="") as f:
                f.write(f"[{jobs.stamp()}] [bg] bg claimed-spare {session_id[:8]} (fleet)\n")
            asyncio.get_running_loop().call_later(0.8, self.registered, cwd, "Prompt test", session_id)

    starter = Slow(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, _ = served(tmp_path, monkeypatch, ended, starter, deliver=deliver, daemon_log=log, start_seconds=0.3)
    async with Client(srv) as c:
        await settle(starter)
        await until(lambda: told(sent))
        await c.list_tools()
    assert starter.woken == [(str(work), COORDINATOR)]
    assert told(sent) == [("Prompt test", wake_at_start.TOLD)]


async def test_a_session_resumed_at_start_for_another_reason_is_not_told(tmp_path, monkeypatch):
    # The wake of what a shutdown interrupted brings back a session the owner had at work; it carries
    # on as it was, and has no start-up steps to run because the bridge started.
    sent = []

    async def deliver(name, text):
        sent.append((name, text))
        return {"delivered": True, "detail": ""}

    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, live = served(tmp_path, monkeypatch, both, starter, was_live=[OTHER], deliver=deliver)
    entry = {"pid": session_pid(live, "Coordinator"), "sessionId": COORDINATOR, "cwd": str(work), "name": "Coordinator"}
    live_session(live, {**entry, "kind": "bg", "status": "idle"})
    async with Client(srv) as c:
        await until(lambda: starter.woken)
        await asyncio.sleep(0.5)  # room for a wrong message
        await c.list_tools()
    assert starter.woken == [(str(work), OTHER)] and told(sent) == []


async def test_a_session_woken_at_start_that_couldn_t_be_told_is_recorded_for_the_owner(tmp_path, monkeypatch):
    # Untold, it sits idle with its start-up steps not run, so the owner hears of it.
    from claude_voice import server

    monkeypatch.setattr(server, "CARRY_ON_RETRY_SECONDS", 0.05)
    tries = []

    async def deliver(name, text):
        tries.append(name)
        return {"delivered": False, "detail": "its inbox isn't up"}

    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(tmp_path, monkeypatch, ended, starter, deliver=deliver)
    store = Store(tmp_path / "b.db")

    def fed():
        return store.db.execute("SELECT session, text FROM feed WHERE kind = 'start_not_told'").fetchall()

    async with Client(srv) as c:
        await until(fed)
        await c.list_tools()
    [(session, text)] = fed()
    assert session == "Prompt test" and "couldn't confirm it told it to run its start-up steps" in text
    assert len(tries) == server.CARRY_ON_TRIES


async def test_a_session_the_bridge_could_not_wake_at_its_start_is_recorded_for_the_owner(tmp_path, monkeypatch):
    # Seen 2026-12-23 (ledger F541, F542): the session that coordinates the others stayed down after
    # a boot, and the only trace was "could not wake" in the bridge's log.
    class Refusing(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            raise RuntimeError("Workspace not trusted")

    starter = Refusing(tmp_path / "live", register=False)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(tmp_path, monkeypatch, ended, starter)
    store = Store(tmp_path / "b.db")

    def fed():
        return store.db.execute("SELECT session, text FROM feed WHERE kind = 'start_not_woken'").fetchall()

    async with Client(srv) as c:
        await until(fed)
        await c.list_tools()
    [(session, text)] = fed()
    assert session == "Coordinator"
    assert "couldn't wake Coordinator" in text and "Workspace not trusted" in text


async def test_a_session_named_for_it_is_told_which_sessions_the_bridge_s_start_left_down(tmp_path, monkeypatch):
    # The owner asked for it on 2026-12-23: the session that starts and stops the others is the
    # one to hear that one of them stayed down, where the bridge's log was the only trace (F542).
    sent = []

    async def deliver(name, text):
        sent.append((name, text))
        return {"delivered": True, "detail": ""}

    class RefusingOther(Starter):
        async def wake(self, cwd, session_id):
            if session_id == OTHER:
                self.woken.append((cwd, session_id))
                raise RuntimeError("Workspace not trusted")
            return await super().wake(cwd, session_id)

    starter = RefusingOther(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path, monkeypatch, both, starter, was_live=[OTHER], deliver=deliver, failures_to=[COORDINATOR]
    )

    def failures():
        return [
            (name, text)
            for name, text in sent
            if f"Other ({OTHER}), interrupted by the last shutdown: Workspace not trusted" in text
        ]

    async with Client(srv) as c:
        await until(failures)
        await c.list_tools()
    [(name, text)] = failures()
    assert name == "Prompt test" and "doesn't list them as running" in text


async def test_a_session_left_down_is_not_told_of_its_own_failed_wake(tmp_path, monkeypatch):
    # It isn't running, so a message to it would only wait for a session that never comes.
    sent = []

    async def deliver(name, text):
        sent.append((name, text))
        return {"delivered": True, "detail": ""}

    class Refusing(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            raise RuntimeError("Workspace not trusted")

    starter = Refusing(tmp_path / "live", register=False)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(tmp_path, monkeypatch, ended, starter, deliver=deliver, failures_to=["Coordinator"])
    async with Client(srv) as c:
        await until(lambda: starter.woken)
        await asyncio.sleep(0.5)  # room for a wrong message
        await c.list_tools()
    assert sent == []


def both(work):
    return [*ended(work), {"sessionId": OTHER, "cwd": str(work), "state": "done", "name": "Other"}]


def knows_other(tmp_path, work):
    """Claude Code's record of OTHER, where the bridge reads the name of a session that isn't running."""
    (tmp_path / "jobs" / OTHER[:8]).mkdir()
    (tmp_path / "jobs" / OTHER[:8] / "state.json").write_text(
        json.dumps({"sessionId": OTHER, "name": "Other", "cwd": str(work), "updatedAt": "2026-11-21"}),
        encoding="utf-8",
        newline="",
    )


def recorder():
    sent = []

    async def deliver(name, text):
        sent.append((name, text))
        return {"delivered": True, "detail": ""}

    return sent, deliver


def not_woken(tmp_path):
    rows = Store(tmp_path / "b.db").db.execute("SELECT session, text FROM feed WHERE kind = 'start_not_woken'")
    return [tuple(r) for r in rows]


def failures(sent):
    return [(name, text) for name, text in sent if "doesn't list them as running" in text]


async def test_a_session_running_once_the_wakes_are_over_is_not_reported_as_left_down(tmp_path, monkeypatch):
    # A session named to wake at start that the bridge also saw running is woken a second time when
    # its first wake fails. The second wake worked, and the session itself was told it wasn't
    # running (the review of 2026-12-23).
    sent, deliver = recorder()

    class Flaky(Starter):
        async def wake(self, cwd, session_id):
            if not self.woken:
                self.woken.append((cwd, session_id))
                raise RuntimeError("first try failed")
            return await super().wake(cwd, session_id)

    starter = Flaky(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path, monkeypatch, ended, starter, was_live=[COORDINATOR], deliver=deliver, failures_to=[COORDINATOR]
    )
    async with Client(srv) as c:
        await until(lambda: len(starter.woken) == 2)
        await asyncio.sleep(0.5)  # room for a wrong report
        await c.list_tools()
    assert len(starter.woken) == 2
    assert not_woken(tmp_path) == [] and failures(sent) == []


async def test_a_named_session_its_second_wake_brought_back_is_told_to_run_its_start_up_steps(tmp_path, monkeypatch):
    # Its first wake, as a session named to wake at start, failed, and only those wakes were
    # followed by the message, so it came back from the wake of the interrupted sessions and sat
    # idle with its start-up steps not run.
    sent, deliver = recorder()

    class Flaky(Starter):
        async def wake(self, cwd, session_id):
            if not self.woken:
                self.woken.append((cwd, session_id))
                raise RuntimeError("first try failed")
            return await super().wake(cwd, session_id)

    starter = Flaky(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(tmp_path, monkeypatch, ended, starter, was_live=[COORDINATOR], deliver=deliver)
    async with Client(srv) as c:
        await until(lambda: told(sent))
        await asyncio.sleep(0.2)  # room for a second, wrong message
        await c.list_tools()
    assert len(starter.woken) == 2
    assert told(sent) == [("Prompt test", wake_at_start.TOLD)]


@pytest.mark.parametrize("was_live", [[], [COORDINATOR]])
async def test_a_named_session_that_came_up_after_its_wake_counted_as_failed_is_told(tmp_path, monkeypatch, was_live):
    # Its wake is answered as failed while Claude Code is bringing it up all the same: slow to be
    # listed while its job record still shows the question it had asked before the shutdown, or
    # past the wake's own time. No second wake is made for one still starting, so it came up
    # untold, and was recorded as left down though it ran.
    from claude_voice import jobs

    sent, deliver = recorder()
    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")

    class LateUp(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            with log.open("a", encoding="utf-8", newline="") as f:
                f.write(f"[{jobs.stamp()}] [bg] bg claimed-spare {session_id[:8]} (fleet)\n")
            asyncio.get_running_loop().call_later(0.8, self.registered, cwd, "Prompt test", session_id)
            raise RuntimeError("it is waiting on a question")

    starter = LateUp(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path,
        monkeypatch,
        ended,
        starter,
        was_live=was_live,
        deliver=deliver,
        failures_to=[COORDINATOR],
        daemon_log=log,
    )
    async with Client(srv) as c:
        await until(lambda: told(sent))
        await asyncio.sleep(0.5)  # room for a wrong report
        await c.list_tools()
    assert len(starter.woken) == 1
    assert told(sent) == [("Prompt test", wake_at_start.TOLD)]
    assert not_woken(tmp_path) == [] and failures(sent) == []


async def test_a_named_session_that_came_up_is_told_when_the_other_wakes_broke_off(tmp_path, monkeypatch):
    # Its wake was answered as failed while Claude Code brought it up, and the listing for the
    # interrupted sessions then failed: the step that waits for it was skipped with the rest.
    from claude_voice import jobs

    sent, deliver = recorder()
    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")

    class LateUp(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            with log.open("a", encoding="utf-8", newline="") as f:
                f.write(f"[{jobs.stamp()}] [bg] bg claimed-spare {session_id[:8]} (fleet)\n")
            asyncio.get_running_loop().call_later(0.8, self.registered, cwd, "Prompt test", session_id)
            raise RuntimeError("it is waiting on a question")

    asked = []

    async def works_once():
        asked.append(1)
        if len(asked) > 1:
            raise RuntimeError("claude agents --json --all exited 1: daemon unavailable")
        return ended(tmp_path / "vault")

    starter = LateUp(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path, monkeypatch, ended, starter, deliver=deliver, daemon_log=log, background_jobs=works_once
    )
    async with Client(srv) as c:
        await until(lambda: told(sent))
        await asyncio.sleep(0.5)  # room for a wrong report
        await c.list_tools()
    assert len(asked) == 2 and len(starter.woken) == 1
    assert told(sent) == [("Prompt test", wake_at_start.TOLD)]
    assert not_woken(tmp_path) == []


async def test_a_session_waited_for_after_one_failed_wake_is_reported_with_that_wake_s_reason(tmp_path, monkeypatch):
    # One stopped at a Claude Code prompt before it starts never comes up. Said to have had a
    # second wake that Claude Code accepted, its report sent the reader looking for a copy and
    # away from the prompt.
    from claude_voice import jobs, server

    monkeypatch.setattr(server, "RESUMED_SECONDS", 0.5)
    sent, deliver = recorder()
    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")

    class AtAPrompt(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            with log.open("a", encoding="utf-8", newline="") as f:
                f.write(f"[{jobs.stamp()}] [bg] bg claimed-spare {session_id[:8]} (fleet)\n")
            raise RuntimeError("it waits at a prompt, which says: approve 1 new MCP server")

    starter = AtAPrompt(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(tmp_path, monkeypatch, ended, starter, was_live=[COORDINATOR], deliver=deliver, daemon_log=log)
    async with Client(srv) as c:
        await until(lambda: not_woken(tmp_path))
        await c.list_tools()
    [(_, text)] = not_woken(tmp_path)
    assert len(starter.woken) == 1 and "approve 1 new MCP server" in text
    assert "second wake" not in text and "accepted the wake" not in text


async def test_an_interrupted_session_its_wake_brought_back_is_not_told_to_run_start_up_steps(tmp_path, monkeypatch):
    # Only a session named to wake at start has start-up steps the bridge knows of.
    sent, deliver = recorder()

    class Two(Starter):
        async def wake(self, cwd, session_id):
            if session_id != OTHER:
                return await super().wake(cwd, session_id)
            self.woken.append((cwd, session_id))
            self.registered(cwd, "Other", OTHER)

    starter = Two(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, _ = served(tmp_path, monkeypatch, both, starter, was_live=[OTHER], deliver=deliver)
    knows_other(tmp_path, work)
    async with Client(srv) as c:
        await until(lambda: len(starter.woken) == 2 and told(sent))
        await asyncio.sleep(0.2)
        await c.list_tools()
    assert sorted(sid for _, sid in starter.woken) == sorted([COORDINATOR, OTHER])
    assert told(sent) == [("Prompt test", wake_at_start.TOLD)]


async def test_a_session_both_wakes_left_down_is_reported_once(tmp_path, monkeypatch):
    from claude_voice import server

    monkeypatch.setattr(server, "CARRY_ON_RETRY_SECONDS", 0.05)
    sent, deliver = recorder()

    class Refusing(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            if session_id == COORDINATOR:
                raise RuntimeError("Workspace not trusted")
            return await super().wake(cwd, session_id)

    starter = Refusing(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path, monkeypatch, both, starter, was_live=[COORDINATOR, OTHER], deliver=deliver, failures_to=[OTHER]
    )
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await c.list_tools()
    assert len([w for w in starter.woken if w[1] == COORDINATOR]) == 2
    assert [session for session, _ in not_woken(tmp_path)] == ["Coordinator"]
    [(_, text)] = failures(sent)
    assert text.count("Coordinator (") == 1


async def test_the_failures_found_are_still_told_when_the_wakes_break_off(tmp_path, monkeypatch):
    # Claude Code's listing timed out while the interrupted sessions were looked for, which ended
    # the wakes, and nobody heard of the failure already found. That listing fails when Claude Code
    # is unwell, which is when wakes fail too (the review of 2026-12-23).
    import inspect

    sent, deliver = recorder()

    raised = []

    def listing(work):
        if any(f.function == "wake_interrupted" for f in inspect.stack()):
            raised.append(1)
            raise TimeoutError
        return ended(work)

    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path,
        monkeypatch,
        listing,
        starter,
        deliver=deliver,
        failures_to=[COORDINATOR],
        wake=("Coordinator", "Nobody"),
    )
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await c.list_tools()
    [(name, text)] = failures(sent)
    assert raised
    assert name == "Prompt test" and "- Nobody, named in wake_at_start: no session the bridge knows" in text


async def test_a_wake_claude_code_accepted_that_never_shows_the_session_running_is_reported(tmp_path, monkeypatch):
    # An interrupted session's wake counts any clean exit as woken, and a session named to wake at
    # start that is slow to come up counts as woken too: one that then never ran was left out of
    # the message, though it was down (ledger F542, the review of 2026-12-23).
    from claude_voice import server

    monkeypatch.setattr(server, "RESUMED_SECONDS", 0.3)
    sent, deliver = recorder()

    class Half(Starter):
        async def wake(self, cwd, session_id):
            if session_id == OTHER:
                self.woken.append((cwd, session_id))
                return "backgrounded"  # exit 0, and nothing listed
            return await super().wake(cwd, session_id)

    starter = Half(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, _ = served(
        tmp_path, monkeypatch, both, starter, was_live=[OTHER], deliver=deliver, failures_to=[COORDINATOR]
    )
    knows_other(tmp_path, work)
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await c.list_tools()
    [(session, recorded)] = not_woken(tmp_path)
    assert session == "Other" and "didn't list it as running" in recorded
    [(_, text)] = failures(sent)
    assert f"- Other ({OTHER}), interrupted by the last shutdown: Claude Code accepted" in text
    assert "list_active_sessions" in text


async def test_a_session_named_twice_to_be_told_is_told_once(tmp_path, monkeypatch):
    sent, deliver = recorder()
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path,
        monkeypatch,
        ended,
        starter,
        deliver=deliver,
        failures_to=[COORDINATOR, "Prompt test"],
        wake=("Coordinator", "Nobody"),
    )
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await asyncio.sleep(0.3)  # room for a second message
        await c.list_tools()
    assert len(failures(sent)) == 1


async def test_a_session_to_tell_of_failed_wakes_is_told_again_when_a_send_fails(tmp_path, monkeypatch):
    # It has often just been woken itself, and an inbox may not be up a moment after a wake.
    from claude_voice import server

    monkeypatch.setattr(server, "CARRY_ON_RETRY_SECONDS", 0.05)
    tries = []

    async def deliver(name, text):
        if "doesn't list them as running" not in text:
            return {"delivered": True, "detail": ""}
        tries.append(name)
        return {"delivered": len(tries) > 1, "detail": "its inbox isn't up"}

    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path,
        monkeypatch,
        ended,
        starter,
        deliver=deliver,
        failures_to=[COORDINATOR],
        wake=("Coordinator", "Nobody"),
    )
    async with Client(srv) as c:
        await until(lambda: len(tries) > 1)
        await c.list_tools()
    assert len(tries) == 2


async def test_a_session_the_wakes_never_looked_at_because_they_broke_off_is_reported(tmp_path, monkeypatch):
    # With Claude Code's listing down, no interrupted session is woken and none had failed a wake,
    # so every one of them stayed down with only the log saying so (the second review of 2026-12-23).
    import inspect

    sent, deliver = recorder()
    raised = []

    def listing(work):
        if any(f.function == "wake_interrupted" for f in inspect.stack()):
            raised.append(1)
            raise TimeoutError("claude agents took over 60 s")
        return both(work)

    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, work, _ = served(
        tmp_path, monkeypatch, listing, starter, was_live=[OTHER], deliver=deliver, failures_to=[COORDINATOR]
    )
    knows_other(tmp_path, work)
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await c.list_tools()
    assert raised
    [(_, text)] = failures(sent)
    assert f"- Other ({OTHER}), interrupted by the last shutdown: the wakes broke off (TimeoutError: claude" in text
    assert "can't tell whether it was stopped on purpose" in text
    assert [session for session, _ in not_woken(tmp_path)] == ["Other"]


COPY = "deadbeef-0000-4000-8000-000000000009"


class Copying(Starter):
    """Claude Code answers OTHER's wake by starting a copy of it, listed or not."""

    def __init__(self, live, listed=True):
        super().__init__(live, register=True)
        self.listed = listed

    async def wake(self, cwd, session_id):
        if session_id != OTHER:
            return await super().wake(cwd, session_id)
        self.woken.append((cwd, session_id))
        if self.listed:
            self.registered(cwd, "Other", COPY)
        return "backgrounded\n  claude attach deadbeef\n"


async def test_an_interrupted_session_s_wake_that_started_a_copy_has_the_copy_stopped(tmp_path, monkeypatch):
    # A session named to wake at start had its copy stopped, and an interrupted one's was left
    # running under the same name, for whoever was told to stop by hand.
    sent, deliver = recorder()
    stopped = []

    async def stop(session):
        stopped.append(session)

    starter = Copying(tmp_path / "live")
    srv, work, _ = served(
        tmp_path,
        monkeypatch,
        both,
        starter,
        was_live=[OTHER],
        deliver=deliver,
        failures_to=[COORDINATOR],
        stop_background=stop,
    )
    knows_other(tmp_path, work)
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await c.list_tools()
    assert stopped == ["deadbeef"]
    [(_, text)] = failures(sent)
    assert f"- Other ({OTHER}), interrupted by the last shutdown: Claude Code started a copy" in text
    assert "the bridge stopped the copy" in text and "stop_active_session" not in text


@pytest.mark.parametrize("listed", [True, False])
async def test_an_interrupted_session_whose_wake_started_a_copy_is_reported_with_the_copy_s_id(
    tmp_path, monkeypatch, listed
):
    # A copy the bridge couldn't stop still runs. The bridge reads its id in what Claude Code
    # printed. Told a minute later that the session "may have started a copy", the reader attaches
    # the original beside the running copy.
    from claude_voice import server

    monkeypatch.setattr(server, "RESUMED_SECONDS", 1.0)
    sent, deliver = recorder()

    async def stop(session):
        raise RuntimeError("claude stop exited 1")

    starter = Copying(tmp_path / "live", listed)
    srv, work, _ = served(
        tmp_path,
        monkeypatch,
        both,
        starter,
        was_live=[OTHER],
        deliver=deliver,
        failures_to=[COORDINATOR],
        stop_background=stop,
    )
    knows_other(tmp_path, work)
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await c.list_tools()
    [(_, text)] = failures(sent)
    assert f"- Other ({OTHER}), interrupted by the last shutdown: Claude Code started a copy" in text
    assert "stop_active_session" in text
    if listed:
        # The whole id, which is what stop_active_session finds a session by: Claude Code prints
        # eight characters of it, and stopping those answers that no such session runs.
        assert f"under id {COPY} instead" in text and "the copy still runs" in text
    else:
        assert "an id that starts with deadbeef" in text and "list_active_sessions" in text
        assert "still runs" not in text


async def test_a_session_that_came_up_and_was_stopped_since_is_not_reported_as_left_down(tmp_path, monkeypatch):
    # Archived in the app or stopped by another session while the bridge still waited for a slower
    # one: reported as never listed, it would be brought back against that stop.
    from claude_voice import server

    monkeypatch.setattr(server, "RESUMED_SECONDS", 1.5)
    sent, deliver = recorder()
    third = "9c9c9c9c-0000-4000-8000-000000000003"

    def three(work):
        return [*both(work), {"sessionId": third, "cwd": str(work), "state": "done", "name": "Third"}]

    class Mixed(Starter):
        async def wake(self, cwd, session_id):
            if session_id == third:
                self.woken.append((cwd, session_id))
                return "backgrounded"  # never listed
            self.woken.append((cwd, session_id))
            return self.registered(cwd, "Other" if session_id == OTHER else "Prompt test", session_id)

    starter = Mixed(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, live = served(
        tmp_path, monkeypatch, three, starter, was_live=[OTHER, third], deliver=deliver, failures_to=[COORDINATOR]
    )
    async with Client(srv) as c:
        await until(lambda: len(starter.woken) == 3)
        await asyncio.sleep(0.5)
        for f in live.glob("*.json"):
            if json.loads(f.read_text(encoding="utf-8")).get("sessionId") == OTHER:
                f.unlink()  # stopped, once it was up
        await until(lambda: failures(sent))
        await c.list_tools()
    [(_, text)] = failures(sent)
    assert third in text and OTHER not in text


async def test_a_session_named_to_wake_at_start_keeps_that_and_its_first_reason_when_a_second_wake_fails(
    tmp_path, monkeypatch
):
    # The coordinating session after a boot: named to wake at start, and also running at the
    # bridge's last look, so woken twice. The second failure took its label and its first reason.
    sent, deliver = recorder()

    class Refusing(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            if session_id == COORDINATOR:
                raise RuntimeError("Workspace not trusted" if len(self.woken) == 1 else "the daemon is down")
            return self.registered(cwd, "Other", session_id)

    starter = Refusing(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path, monkeypatch, both, starter, was_live=[COORDINATOR, OTHER], deliver=deliver, failures_to=[OTHER]
    )
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await c.list_tools()
    [(_, text)] = failures(sent)
    assert f"- Coordinator ({COORDINATOR}), named in wake_at_start: " in text
    first, _, second = text.partition(". Then a second wake: ")
    assert "Workspace not trusted" in first and "the daemon is down" in second


async def test_a_session_that_came_up_before_it_could_be_told_is_not_told_it_is_down(tmp_path, monkeypatch):
    # Slow to start after a boot: not running at the first try, running at the second, it got a
    # message listing itself among the sessions that don't run, with the advice to attach it.
    from claude_voice import server

    monkeypatch.setattr(server, "RESUMED_SECONDS", 0.3)
    monkeypatch.setattr(server, "CARRY_ON_RETRY_SECONDS", 0.6)
    sent, deliver = recorder()

    class Late(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            if session_id == OTHER:
                asyncio.get_running_loop().call_later(0.6, self.registered, cwd, "Other", session_id)
                return "backgrounded"
            return await super().wake(cwd, session_id)

    starter = Late(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(tmp_path, monkeypatch, both, starter, was_live=[OTHER], deliver=deliver, failures_to=[OTHER])
    async with Client(srv) as c:
        await until(lambda: len(starter.woken) == 2)
        await asyncio.sleep(2.0)  # past the first try, the wait and the second
        await c.list_tools()
    assert failures(sent) == []


async def test_a_session_named_to_wake_at_start_that_never_comes_up_is_reported_once(tmp_path, monkeypatch):
    # Claude Code started it, so it counts as resumed, and it never showed: it is the coordinating
    # session's own case. It was recorded twice, as resumed but untold and then as not woken.
    from claude_voice import jobs, server

    monkeypatch.setattr(server, "RESUMED_SECONDS", 0.4)
    monkeypatch.setattr(jobs, "spawned", lambda log=None: {COORDINATOR[:8]: "9999"})
    sent, deliver = recorder()
    starter = Starter(tmp_path / "live", register=False)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(tmp_path, monkeypatch, ended, starter, deliver=deliver, start_seconds=0.3)
    store = Store(tmp_path / "b.db")

    def fed():
        return [tuple(r) for r in store.db.execute("SELECT kind, session FROM feed WHERE kind LIKE 'start_%'")]

    async with Client(srv) as c:
        await until(fed)
        await asyncio.sleep(0.5)  # room for a second record
        await c.list_tools()
    assert fed() == [("start_not_woken", "Coordinator")]


def alerting(tmp_path):
    """A stand-in for the owner's notifier: a command that writes the title and text it is given to
    a file, and reading that file."""
    out = tmp_path / "alert.txt"
    write = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2] + '|' + sys.argv[3], newline='')"
    command = [sys.executable, "-c", write, str(out), "{title}", "{text}"]
    return command, lambda: out.read_text(encoding="utf-8") if out.exists() else ""


def test_the_alert_names_each_session_left_down_on_one_line():
    title, text = wake_at_start.alert(
        [
            ("s-1", "Builder", wake_at_start.NAMED, "Workspace not\ntrusted\0 \udc80"),
            ("", "Notes", wake_at_start.NAMED, "no"),
        ]
    )
    assert "nobody was told" in title
    assert "Builder (s-1), named in wake_at_start: Workspace not trusted" in text and "; Notes, named" in text
    # A program's argument can't hold a NUL or half a character, and a reason can be terminal output.
    assert "\n" not in text and "\0" not in text
    text.encode("utf-8")


def test_an_alert_command_that_is_not_a_list_of_texts_is_said_in_the_log(tmp_path, caplog):
    path = tmp_path / "config.toml"
    for written in ('"notify {title}"', '["notify", 3]', "[]"):
        path.write_text(f"wake_failures_alert = {written}\n", encoding="utf-8", newline="")
        with caplog.at_level(logging.WARNING, logger="claude_voice"):
            assert wake_at_start.alert_command(path) == []
    said = [r.message for r in caplog.records if "wake_failures_alert" in r.message]
    assert len(said) == 3 and all("must be a list of texts" in m and "no alert will be sent" in m for m in said)


def test_an_alert_command_keeps_its_arguments_as_written_and_a_missing_program_is_said(tmp_path, caplog):
    path = tmp_path / "config.toml"
    command = [sys.executable, "", " {text} ", "-x"]
    path.write_text(f"wake_failures_alert = {json.dumps(command)}\n", encoding="utf-8", newline="")
    assert wake_at_start.alert_command(path) == command
    path.write_text('wake_failures_alert = ["no-such-notifier-here", "{title}"]\n', encoding="utf-8", newline="")
    with caplog.at_level(logging.WARNING, logger="claude_voice"):
        assert wake_at_start.alert_command(path) == []
    assert any("no-such-notifier-here" in r.message and "no alert will be sent" in r.message for r in caplog.records)
    assert wake_at_start.alert_command(None) == []


async def test_the_owner_is_alerted_when_no_session_was_told_of_the_sessions_left_down(tmp_path, monkeypatch):
    # The session that hears of failed wakes is the one that coordinates the others. Left down
    # itself, nobody heard anything, and no session was up to tell the owner (owner, 2026-12-23).
    from claude_voice import server

    monkeypatch.setattr(server, "CARRY_ON_RETRY_SECONDS", 0.05)
    command, alerted = alerting(tmp_path)

    class Refusing(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            raise RuntimeError("Workspace not trusted")

    starter = Refusing(tmp_path / "live", register=False)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(tmp_path, monkeypatch, ended, starter, failures_to=["Coordinator"], alert=command)
    async with Client(srv) as c:
        await until(alerted)
        await c.list_tools()
    title, _, text = alerted().partition("|")
    assert "nobody was told" in title
    assert f"Coordinator ({COORDINATOR}), named in wake_at_start: " in text and "Workspace not trusted" in text


async def test_the_owner_is_alerted_when_the_message_on_failed_wakes_never_gets_through(tmp_path, monkeypatch):
    from claude_voice import server

    monkeypatch.setattr(server, "CARRY_ON_RETRY_SECONDS", 0.05)
    command, alerted = alerting(tmp_path)

    async def deliver(name, text):
        return {"delivered": "doesn't list them as running" not in text, "detail": "its inbox isn't up"}

    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path,
        monkeypatch,
        ended,
        starter,
        deliver=deliver,
        failures_to=[COORDINATOR],
        wake=("Coordinator", "Nobody"),
        alert=command,
    )
    async with Client(srv) as c:
        await until(alerted)
        await c.list_tools()
    assert "nobody was told" in alerted() and "Nobody, named in wake_at_start" in alerted()


async def test_the_owner_is_not_alerted_when_the_session_named_for_it_was_told(tmp_path, monkeypatch):
    sent, deliver = recorder()
    command, alerted = alerting(tmp_path)
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path,
        monkeypatch,
        ended,
        starter,
        deliver=deliver,
        failures_to=[COORDINATOR],
        wake=("Coordinator", "Nobody"),
        alert=command,
    )
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await asyncio.sleep(0.5)  # room for a wrong alert
        await c.list_tools()
    assert alerted() == ""


@pytest.mark.parametrize("failures_to", [["Somebody else"], []])
async def test_the_owner_is_not_alerted_at_a_start_that_leaves_no_session_down(tmp_path, monkeypatch, failures_to):
    # Also when the session to tell isn't running, or none is named: with nothing to say, that is no alert.
    command, alerted = alerting(tmp_path)
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    _, deliver = recorder()
    srv, _, _ = served(tmp_path, monkeypatch, ended, starter, deliver=deliver, failures_to=failures_to, alert=command)
    async with Client(srv) as c:
        await settle(starter)
        await asyncio.sleep(0.5)  # room for a wrong alert
        await c.list_tools()
    assert starter.woken and alerted() == ""


async def test_the_owner_is_not_alerted_when_one_of_the_sessions_named_for_it_was_told(tmp_path, monkeypatch):
    # The alert says nobody was told. With one session told, somebody knows, and it said so wrongly.
    from claude_voice import server

    monkeypatch.setattr(server, "CARRY_ON_RETRY_SECONDS", 0.05)
    sent, deliver = recorder()
    command, alerted = alerting(tmp_path)
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path,
        monkeypatch,
        ended,
        starter,
        deliver=deliver,
        failures_to=["Somebody else", COORDINATOR],
        wake=("Coordinator", "Nobody"),
        alert=command,
    )
    async with Client(srv) as c:
        await until(lambda: failures(sent))
        await asyncio.sleep(0.5)  # room for a wrong alert
        await c.list_tools()
    assert len(failures(sent)) == 1 and alerted() == ""


async def test_the_owner_is_alerted_when_no_session_is_named_to_be_told(tmp_path, monkeypatch):
    _, deliver = recorder()
    command, alerted = alerting(tmp_path)
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path, monkeypatch, ended, starter, deliver=deliver, wake=("Coordinator", "Nobody"), alert=command
    )
    async with Client(srv) as c:
        await until(alerted)
        await c.list_tools()
    assert "Nobody, named in wake_at_start" in alerted()


async def test_the_owner_is_alerted_once_when_two_sessions_named_for_it_were_not_told(tmp_path, monkeypatch):
    from claude_voice import server

    monkeypatch.setattr(server, "CARRY_ON_RETRY_SECONDS", 0.05)
    count = tmp_path / "count.txt"
    add = "import pathlib, sys; p = pathlib.Path(sys.argv[1]); p.write_text(p.read_text() + 'x' if p.exists() else 'x')"
    starter = Starter(tmp_path / "live", register=True)
    (tmp_path / "live").mkdir()
    srv, _, _ = served(
        tmp_path,
        monkeypatch,
        ended,
        starter,
        deliver=recorder()[1],
        failures_to=["Somebody else", "And another"],
        wake=("Coordinator", "Nobody"),
        alert=[sys.executable, "-c", add, str(count), "{title}"],
    )
    async with Client(srv) as c:
        await until(count.exists)
        await asyncio.sleep(0.5)  # room for a second alert
        await c.list_tools()
    assert count.read_text(encoding="utf-8") == "x"


def still_runs(pids):
    """The processes whose ids the file lists that still run: not gone, and not a zombie that its
    vanished parent no longer reaps."""
    running = []
    for pid in pids.read_text(encoding="utf-8").split():
        stat = Path(f"/proc/{pid}/stat")
        if stat.exists() and stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z":
            running.append(pid)
    return running


async def test_an_alert_command_that_hangs_is_ended_with_what_it_started_and_said_in_the_log(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setattr(wake_at_start, "ALERT_SECONDS", 0.5)
    pids = tmp_path / "pids"
    hang = (
        "import os, pathlib, subprocess, sys, time;"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
        "pathlib.Path(sys.argv[1]).write_text(f'{os.getpid()} {child.pid}');"
        "time.sleep(60)"
    )
    with caplog.at_level(logging.WARNING, logger="claude_voice"):
        # Well under the stand-in's minute: with nothing ended, the wait would last until it ends by itself.
        await asyncio.wait_for(wake_at_start.send_alert([sys.executable, "-c", hang, str(pids)], "T", "X"), 10)
    said = [r.message for r in caplog.records if "wake_failures_alert" in r.message]
    assert len(said) == 1 and "didn't finish within" in said[0] and "T: X" in said[0]
    await asyncio.sleep(0.2)
    assert not still_runs(pids)


async def test_an_alert_command_that_leaves_a_child_behind_is_not_taken_for_failed(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(wake_at_start, "ALERT_SECONDS", 2.0)
    leave = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'])"
    with caplog.at_level(logging.INFO, logger="claude_voice"):
        await wake_at_start.send_alert([sys.executable, "-c", leave], "T", "X")
    assert [r.levelname for r in caplog.records if "wake_failures_alert" in r.message] == ["INFO"]


async def test_what_an_alert_command_says_as_it_succeeds_is_in_the_log(caplog):
    # A notifier that kept the alert for later, with no desktop to show it on, says so and exits 0.
    kept = "import sys; print('kept for the next login', file=sys.stderr)"
    with caplog.at_level(logging.INFO, logger="claude_voice"):
        await wake_at_start.send_alert([sys.executable, "-c", kept], "T", "X")
    assert any("kept for the next login" in r.message and "T: X" in r.message for r in caplog.records)


async def test_an_alert_command_that_fails_is_said_in_the_log(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="claude_voice"):
        await wake_at_start.send_alert([sys.executable, "-c", "import sys; sys.exit('no bus')"], "T", "X")
        await wake_at_start.send_alert([str(tmp_path / "no-such-program"), "{title}"], "T", "X")
        await wake_at_start.send_alert([sys.executable, "-c", "pass", "\0"], "T", "X")  # not a valid argument
    said = [r.message for r in caplog.records if "wake_failures_alert" in r.message]
    assert len(said) == 3 and "no bus" in said[0] and all("T: X" in m for m in said)
