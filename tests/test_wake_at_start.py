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


def settings(tmp_path, *named):
    path = tmp_path / "config.toml"
    path.write_text("wake_at_start = [" + ", ".join(json.dumps(n) for n in named) + "]\n", encoding="utf-8", newline="")
    return path


def test_the_sessions_to_wake_at_start_are_named_in_config_toml(tmp_path):
    assert wake_at_start.configured(settings(tmp_path, "Coordinator", COORDINATOR)) == ["Coordinator", COORDINATOR]


def test_no_file_or_no_list_names_no_session(tmp_path):
    assert wake_at_start.configured(None) == []
    assert wake_at_start.configured(tmp_path / "missing.toml") == []
    other = tmp_path / "other.toml"
    other.write_text('wake_at_start = "Coordinator"\n', encoding="utf-8", newline="")
    assert wake_at_start.configured(other) == []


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


def served(tmp_path, monkeypatch, jobs_listed, starter, was_live=(), daemon_log=None, **extra):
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
        background_jobs=jobs,
        background_sessions=background,
        connectors_reachable=up,
        jobs_dir=jobs_dir,
        repo_config=config.load(settings(tmp_path, "Coordinator"), env={"HOME": str(tmp_path)}),
        daemon_log=daemon_log,
        **extra,
    )
    with store.db:  # what the bridge saw running before the shutdown
        for sid in was_live:
            store.db.execute("INSERT INTO live_snapshot VALUES(?,?,?)", ("Coordinator", "idle", sid))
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

    def both(work):
        return [*ended(work), {"sessionId": OTHER, "cwd": str(work), "state": "done", "name": "Other"}]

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
