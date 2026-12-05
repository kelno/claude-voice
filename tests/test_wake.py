"""Sessions a shutdown interrupted are woken when the bridge starts, so the owner finds them on the phone.

A shutdown stops every background session, and Claude Code shows each as failed; nothing restarts
them. The bridge stops with them and starts again at logon, so it wakes the background ones,
the owner's own too, that were running when it last looked. Windows' boot time can't tell: with Fast Startup a
shutdown resumes the old kernel, and the boot time stays weeks old.
"""

import asyncio
import logging

from fakes import FakeClaude
from mcp.client import Client
from test_start import Starter

from claude_voice import jobs as claude_jobs
from claude_voice import transcripts
from claude_voice.server import build_server, wake_interrupted
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


def job(sid, cwd, state="failed", name=None):
    return {"id": sid[:8], "sessionId": sid, "cwd": str(cwd), "state": state, "kind": "background", "name": name or sid}


def setup(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    return work, Store(tmp_path / "b.db")


async def test_a_session_the_bridge_started_that_a_shutdown_interrupted_is_woken(tmp_path, caplog):
    work, store = setup(tmp_path)
    store.record_started("s-mine", "Triplicate", str(work))
    starter = Starter(tmp_path, register=False)

    async def jobs():
        return [job("s-mine", work, name="Triplicate")]

    with caplog.at_level(logging.INFO, logger="claude_voice"):
        woken = await wake_interrupted(store, jobs, {"s-mine"}, starter.wake)
    assert woken == ["Triplicate"]
    assert starter.woken == [(str(work), "s-mine")]
    assert any("Triplicate" in r.message and "woke" in r.message for r in caplog.records)


async def test_only_sessions_the_shutdown_interrupted_are_woken(tmp_path):
    work, store = setup(tmp_path)
    for sid in ("s-stopped", "s-failed-earlier", "s-done-earlier", "s-running"):
        store.record_started(sid, sid, str(work))
    starter = Starter(tmp_path, register=False)

    async def jobs():
        return [
            job("s-stopped", work, state="stopped"),  # stopped on purpose
            job("s-failed-earlier", work),  # failed while the bridge watched: gone from its last look
            job("s-done-earlier", work, state="done"),  # ended while the bridge watched
            job("s-running", work, state="working"),  # running again already
        ]

    assert await wake_interrupted(store, jobs, {"s-stopped", "s-running"}, starter.wake) == []
    assert starter.calls == []


async def test_a_background_session_the_owner_started_is_woken_too(tmp_path):
    work, store = setup(tmp_path)  # nothing recorded as started by the bridge
    starter = Starter(tmp_path, register=False)

    async def jobs():
        return [job("s-owners", work, name="Owner's own")]

    assert await wake_interrupted(store, jobs, {"s-owners"}, starter.wake) == ["Owner's own"]
    assert starter.woken == [(str(work), "s-owners")]


async def test_a_session_that_will_not_wake_is_logged_and_the_others_still_are(tmp_path, caplog):
    work, store = setup(tmp_path)
    for sid in ("s-broken", "s-fine"):
        store.record_started(sid, sid, str(work))

    async def wake(cwd, session_id):
        if session_id == "s-broken":
            raise RuntimeError("Workspace not trusted")

    async def jobs():
        return [job("s-broken", work), job("s-fine", work)]

    with caplog.at_level(logging.INFO, logger="claude_voice"):
        woken = await wake_interrupted(store, jobs, {"s-broken", "s-fine"}, wake)
    assert woken == ["s-fine"]
    assert any("s-broken" in r.message and "Workspace not trusted" in r.message for r in caplog.records)


async def test_the_served_bridge_wakes_what_was_running_at_its_last_look(tmp_path, monkeypatch):
    class Reader:  # the served bridge warms its side-question reader; no real one here
        async def warm(self):
            pass

    monkeypatch.setattr(transcripts, "shared_reader", Reader)
    work, store = setup(tmp_path)
    store.record_started("s-mine", "Triplicate", str(work))
    live = tmp_path / "live"
    live.mkdir()  # nothing runs now: the watcher's first look forgets the last one
    starter = Starter(tmp_path, register=False)

    async def jobs():
        return [job("s-mine", work, name="Triplicate")]

    m = SessionManager(store, project_root=work, client_factory=FakeClaude())

    async def up():
        return True

    srv = build_server(
        m,
        live_dir=live,
        watch_interval=60.0,
        wake_background=starter.wake,
        background_jobs=jobs,
        connectors_reachable=up,
    )
    with store.db:  # what the bridge saw running before the shutdown
        store.db.execute("INSERT INTO live_snapshot VALUES(?,?,?)", ("Triplicate", "idle", "s-mine"))
    async with Client(srv) as c:
        for _ in range(100):
            if starter.woken:
                break
            await asyncio.sleep(0.01)
        await c.list_tools()
    assert [sid for _, sid in starter.woken] == ["s-mine"]


async def test_a_bridge_given_no_background_list_asks_the_one_in_place_when_it_is_built(tmp_path, monkeypatch):
    """The suite puts a fake in place of the helper that asks the owner's own Claude Code for its
    background sessions (conftest.py). A bridge built without one asks that fake, not the helper
    that was in place when the server module loaded."""
    asked = []

    async def jobs():
        asked.append(True)
        return []

    monkeypatch.setattr(claude_jobs, "background_jobs", jobs)
    work, store = setup(tmp_path)
    live = tmp_path / "live"
    live.mkdir()
    m = SessionManager(store, project_root=work, client_factory=FakeClaude())
    srv = build_server(m, live_dir=live, watch_interval=60.0, start_background=Starter(tmp_path, register=False))
    async with Client(srv) as c:
        for _ in range(100):
            if asked:
                break
            await asyncio.sleep(0.01)
        await c.list_tools()
    assert asked


async def test_the_sessions_to_wake_wait_until_claude_ai_answers(tmp_path):
    # Seen 2026-11-13: the bridge woke a session at logon before the network was back after a
    # sleep, and the session ran without any claude.ai connector (ledger Q104).
    work, store = setup(tmp_path)
    store.record_started("s-mine", "Triplicate", str(work))
    order = []
    answers = iter([False, False, True])

    async def ready():
        order.append("asked")
        return next(answers)

    async def wake(cwd, session_id):
        order.append("woken")

    async def jobs():
        return [job("s-mine", work, name="Triplicate")]

    woken = await wake_interrupted(store, jobs, {"s-mine"}, wake, ready=ready, retry=0)
    assert woken == ["Triplicate"]
    assert order == ["asked", "asked", "asked", "woken"]


async def test_the_sessions_are_woken_anyway_when_claude_ai_never_answers(tmp_path, caplog):
    work, store = setup(tmp_path)
    store.record_started("s-mine", "Triplicate", str(work))
    starter = Starter(tmp_path, register=False)

    async def never():
        return False

    async def jobs():
        return [job("s-mine", work, name="Triplicate")]

    with caplog.at_level(logging.INFO, logger="claude_voice"):
        woken = await wake_interrupted(store, jobs, {"s-mine"}, starter.wake, ready=never, retry=0, patience=0.05)
    assert woken == ["Triplicate"]
    assert any("claude.ai" in r.message for r in caplog.records)


async def test_nothing_to_wake_asks_nothing_of_claude_ai(tmp_path):
    work, store = setup(tmp_path)
    asked = []

    async def ready():
        asked.append(1)
        return True

    async def jobs():
        return []

    assert await wake_interrupted(store, jobs, set(), Starter(tmp_path, register=False).wake, ready=ready) == []
    assert asked == []


async def test_a_session_at_rest_when_the_pc_shut_down_is_woken_too(tmp_path):
    # Seen 2026-11-13: after a shutdown, Claude Code listed the sessions that were mid-turn as
    # "failed", and the ones at rest as "done", or "blocked" for one waiting on a permission prompt.
    work, store = setup(tmp_path)
    for sid in ("s-idle", "s-blocked", "s-busy"):
        store.record_started(sid, sid, str(work))
    starter = Starter(tmp_path, register=False)

    async def jobs():
        return [job("s-idle", work, state="done"), job("s-blocked", work, state="blocked"), job("s-busy", work)]

    woken = await wake_interrupted(store, jobs, {"s-idle", "s-blocked", "s-busy"}, starter.wake)
    assert woken == ["s-idle", "s-blocked", "s-busy"]


async def test_a_session_still_running_is_never_woken(tmp_path):
    # Seen 2026-11-13: the bridge restarted while the PC stayed on; a session at rest, still
    # running, was listed as blocked, and waking it made Claude Code start an empty copy of it.
    import os

    work, store = setup(tmp_path)
    for sid in ("s-running", "s-dead"):
        store.record_started(sid, sid, str(work))
    starter = Starter(tmp_path, register=False)

    async def jobs():
        return [
            {**job("s-running", work, state="blocked"), "pid": os.getpid(), "status": "idle"},
            job("s-dead", work, state="done"),
        ]

    assert await wake_interrupted(store, jobs, {"s-running", "s-dead"}, starter.wake) == ["s-dead"]


async def test_a_session_still_starting_is_not_woken_again_at_start(tmp_path):
    # The sessions named to wake at every start are woken first; one Claude Code was still bringing
    # up when that wake's wait ran out isn't counted as woken, and showed no pid yet, so it was woken
    # a second time, which can start an empty copy (the review of 2026-12-05).
    work, store = setup(tmp_path)
    for sid in ("s-starting", "s-dead"):
        store.record_started(sid, sid, str(work))
    starter = Starter(tmp_path, register=False)

    async def jobs():
        return [job("s-starting", work, state="blocked"), job("s-dead", work, state="done")]

    woken = await wake_interrupted(
        store, jobs, {"s-starting", "s-dead"}, starter.wake, starting=lambda sid: sid == "s-starting"
    )
    assert woken == ["s-dead"]


def test_a_spawn_from_before_the_system_started_is_not_still_starting(tmp_path):
    # A shutdown kills a session with no settled line: spawned a minute before it, the session
    # counted as still starting after the reboot, so the wake at start, which runs once, left it
    # down for good (the second review of 2026-12-05).
    from datetime import UTC, datetime

    from claude_voice import jobs as claude_jobs

    log = tmp_path / "daemon.log"
    log.write_text("[2026-11-21T09:35:30.000Z] [bg] bg spawned 852a88fe (fleet)\n")
    now = datetime(2026, 11, 21, 9, 37, tzinfo=UTC)
    booted = datetime(2026, 11, 21, 9, 36, 48, tzinfo=UTC).timestamp()
    assert claude_jobs.still_starting("852a88fe", log, now, booted=booted) is False
    assert claude_jobs.still_starting("852a88fe", log, now, booted=booted - 3600) is True


# Seen 2026-11-21: a session stop_active_session had parked was woken after a PC restart, as if it
# had been running for its own sake. Parking only keeps a session listed in the Claude app; the
# owner asked for it to stop, so the bridge leaves it down (owner, 2026-11-21).


async def test_a_session_parked_when_the_bridge_last_ran_is_not_woken_at_start(tmp_path, caplog):
    work, store = setup(tmp_path)
    starter = Starter(tmp_path, register=False)

    async def jobs():
        return [job("s-parked", work, state="done", name="Backup"), job("s-busy", work)]

    def still_parked(sid, cwd):
        return sid == "s-parked"

    with caplog.at_level(logging.INFO, logger="claude_voice"):
        woken = await wake_interrupted(store, jobs, {"s-parked", "s-busy"}, starter.wake, still_parked=still_parked)
    assert woken == ["s-busy"]
    assert any("Backup" in r.message and "parked" in r.message for r in caplog.records)


def test_a_parked_session_that_worked_since_is_not_counted_as_parked(tmp_path):
    from claude_voice import parking

    store = Store(tmp_path / "b.db")
    parking.park(store, "s-parked", 1_000.0)
    marks = parking.marks(store)
    assert parking.left_parked(marks, "s-parked", 900.0)  # its conversation untouched since
    assert parking.left_parked(marks, "s-parked", None)  # no conversation to read: as it was
    assert not parking.left_parked(marks, "s-parked", 1_500.0)  # it worked after being parked
    assert not parking.left_parked(marks, "s-other", 900.0)  # never parked


async def test_the_served_bridge_leaves_a_parked_session_down_and_still_wakes_one_named_to_wake_at_start(
    tmp_path, monkeypatch
):
    import json
    import os

    from claude_agent_sdk import project_key_for_directory

    from claude_voice import config, parking

    class Reader:
        async def warm(self):
            pass

    monkeypatch.setattr(transcripts, "shared_reader", Reader)
    work, store = setup(tmp_path)
    projects = tmp_path / "projects"
    folder = projects / project_key_for_directory(str(work))
    folder.mkdir(parents=True)
    for sid in ("s-parked", "s-coord"):
        talk = folder / f"{sid}.jsonl"
        talk.write_text("{}\n", encoding="utf-8")
        os.utime(talk, (1_000, 1_000))  # last written before both were parked
        parking.park(store, sid, 2_000_000.0)
    jobs_dir = tmp_path / "jobs"
    (jobs_dir / "s-coord").mkdir(parents=True)
    (jobs_dir / "s-coord" / "state.json").write_text(
        json.dumps({"sessionId": "s-coord", "name": "Coordinator", "cwd": str(work)}), encoding="utf-8"
    )
    settings = tmp_path / "config.toml"
    settings.write_text('wake_at_start = ["Coordinator"]\n', encoding="utf-8")
    live = tmp_path / "live"
    live.mkdir()
    starter = Starter(live, register=True)

    async def jobs():
        return [
            job("s-parked", work, state="done", name="Backup"),
            job("s-coord", work, state="done", name="Coordinator"),
        ]

    async def background():
        return {"s-parked", "s-coord"}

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
        projects_dir=projects,
        repo_config=config.load(settings, env={"HOME": str(tmp_path)}),
    )
    with store.db:  # both were running at the bridge's last look
        for sid in ("s-parked", "s-coord"):
            store.db.execute("INSERT INTO live_snapshot VALUES(?,?,?)", (sid, "idle", sid))
    async with Client(srv) as c:
        for _ in range(100):
            if starter.woken:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)  # room for a wrong wake
        await c.list_tools()
    assert [sid for _, sid in starter.woken] == ["s-coord"]


# Seen 2026-11-21: left down after a restart, a parked session ran nowhere and showed nowhere: not
# among the running sessions, not under offline_in_app, and a bridge message to it failed, while the
# Claude app still listed it for the owner to type to. So it counts as closed, like one Claude Code
# closed on its own, until it runs again (owner, 2026-11-21).


async def test_a_parked_session_left_down_at_start_is_marked_as_left_down(tmp_path):
    import os

    from claude_voice import parking

    work, store = setup(tmp_path)
    starter = Starter(tmp_path, register=False)

    async def jobs():
        return [
            job("s-parked", work, state="done", name="Backup"),
            {**job("s-resting", work, state="done"), "pid": os.getpid()},  # a restart of the bridge alone
            job("s-busy", work),
        ]

    def still_parked(sid, cwd):
        return sid in ("s-parked", "s-resting")

    woken = await wake_interrupted(
        store, jobs, {"s-parked", "s-resting", "s-busy"}, starter.wake, still_parked=still_parked
    )
    assert woken == ["s-busy"]
    assert list(parking.left_down(store, {})) == ["s-parked"]


def test_a_session_left_down_stays_down_only_until_it_runs_again(tmp_path):
    from claude_voice import parking

    store = Store(tmp_path / "b.db")
    parking.leave_down(store, "a1b2c3d4-0000", "2026-11-21T08:00:00.000Z", {})
    assert parking.left_down(store, {}) == {"a1b2c3d4": "2026-11-21T08:00:00.000Z"}
    assert "a1b2c3d4" in parking.left_down(store, {"a1b2c3d4": "2026-11-21T07:00:00.000Z"})  # an earlier start
    assert parking.left_down(store, {"a1b2c3d4": "2026-11-21T09:00:00.000Z"}) == {}  # woken since
    # and a later mark drops the ones that ran since
    parking.leave_down(store, "e5f6a7b8-0000", "2026-11-22T08:00:00.000Z", {"a1b2c3d4": "2026-11-21T09:00:00.000Z"})
    assert list(parking.left_down(store, {})) == ["e5f6a7b8"]
