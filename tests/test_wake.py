"""Sessions a shutdown interrupted are woken when the bridge starts, so the owner finds them on the phone.

A shutdown stops every background session, and Claude Code shows each as failed; nothing restarts
them. The bridge stops with them and starts again at logon, so it wakes the background ones,
the owner's own too, that were running when it last looked. Windows' boot time can't tell: with Fast Startup a
shutdown resumes the old kernel, and the boot time stays weeks old.
"""

import asyncio
import logging

import pytest
from fakes import FakeClaude
from mcp.client import Client
from test_start import Starter

from claude_voice import jobs as claude_jobs
from claude_voice import procs, transcripts
from claude_voice.jobs import background_jobs as the_real_listing  # the suite swaps jobs.background_jobs
from claude_voice.jobs import wake_background as the_real_wake  # and jobs.wake_background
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


async def test_an_interrupted_session_that_could_not_be_woken_is_reported_with_its_reason(tmp_path):
    work, store = setup(tmp_path)
    store.record_started("s-broken", "s-broken", str(work))
    said = []

    async def wake(cwd, session_id):
        raise RuntimeError("Workspace not trusted")

    async def jobs():
        return [job("s-broken", work)]

    await wake_interrupted(store, jobs, {"s-broken"}, wake, not_woken=lambda *a: said.append(a))
    assert said == [("s-broken", "s-broken", "Workspace not trusted")]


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
    log.write_text("[2026-11-21T09:35:30.000Z] [bg] bg spawned 852a88fe (fleet)\n", encoding="utf-8", newline="")
    now = datetime(2026, 11, 21, 9, 37, tzinfo=UTC)
    booted = datetime(2026, 11, 21, 9, 36, 48, tzinfo=UTC).timestamp()
    assert claude_jobs.still_starting("852a88fe", log, now, booted=booted) is False
    assert claude_jobs.still_starting("852a88fe", log, now, booted=booted - 3600) is True


def test_a_start_from_a_prewarmed_process_is_read_as_a_start(tmp_path):
    # On Linux Claude Code starts a session from a process it keeps ready, and logs it as
    # "claimed-spare", and "spawned" only when none is ready. Read as no start at all, a session
    # woken a moment before the bridge's wake at start (an attach in a terminal, by the owner's
    # account) didn't count as starting, so the wake made a copy of its conversation that ran
    # beside it (2026-12-22, ledger F527).
    from datetime import UTC, datetime

    log = tmp_path / "daemon.log"
    log.write_text(
        "[2026-12-22T11:05:27.986Z] [bg] bg settled 252eb71d (killed)\n"
        "[2026-12-22T11:06:45.589Z] [bg] bg claimed-spare 252eb71d (fleet)\n"
        "[2026-12-22T11:06:45.596Z] [bg] bg spare spawned host pid=273939\n",
        encoding="utf-8",
        newline="",
    )
    now = datetime(2026, 12, 22, 11, 6, 46, tzinfo=UTC)
    assert claude_jobs.spawned(log) == {"252eb71d": "2026-12-22T11:06:45.589Z"}
    assert claude_jobs.still_starting("252eb71d", log, now, booted=0.0) is True
    assert claude_jobs.stopped(log) == {}


def test_a_session_closed_then_started_from_a_prewarmed_process_is_not_closed(tmp_path):
    # Its retire line stayed the last word, so a session the owner's agent had stopped and woken
    # was said to have been "closed by Claude Code for low memory" (2026-12-22).
    log = tmp_path / "daemon.log"
    log.write_text(
        "[2026-12-22T00:15:19.000Z] [bg] bg retire b7d60469: settled, idle 20m [low memory]\n"
        "[2026-12-22T10:26:52.713Z] [bg] bg claimed-spare b7d60469 (fleet)\n",
        encoding="utf-8",
        newline="",
    )
    assert claude_jobs.closed_by_claude_code(log) == {}


def test_a_wake_that_made_a_copy_names_the_copy_not_the_session_it_copied():
    # What Claude Code 2.1.347 prints when the session already runs. Its note names the original
    # first, in backquotes: read as the session started, the bridge stopped the original and left
    # the copy running (2026-12-22, ledger F527).
    printed = (
        "note: session bed7005c is already running in the background, so this started a copy as 6f736a46."
        " `claude attach bed7005c` opens the original.\n"
        "backgrounded · 6f736a46 (idle — send a prompt to start)\n"
        "  claude agents             list sessions\n"
        "  claude attach 6f736a46    open in this terminal\n"
        "  claude logs 6f736a46      show recent output\n"
        "  claude stop 6f736a46      stop this session\n"
    )
    assert claude_jobs.woken_as(printed) == "6f736a46"
    assert claude_jobs.woken_as("  claude attach bed7005c    open in this terminal\n") == "bed7005c"
    assert claude_jobs.woken_as("Started in the background.\nclaude attach deadbeef\n") == "deadbeef"
    assert claude_jobs.woken_as("") is None


def claude_that(tmp_path, monkeypatch, script):
    """Stands in for Claude Code's own program with a shell script."""
    program = tmp_path / "claude"
    program.write_text("#!/bin/sh\n" + script, encoding="utf-8", newline="")
    program.chmod(0o755)
    monkeypatch.setattr(procs, "claude_or_fail", lambda: str(program))


@pytest.mark.parametrize(
    ("script", "said"),
    [
        ("echo 'daemon unavailable' >&2\nexit 1\n", "exited 1: daemon unavailable"),
        ("echo 'Update available'\n", "isn't a JSON list"),
        ("echo '{}'\n", "isn't a JSON list"),
    ],
)
async def test_a_failed_listing_of_background_sessions_is_not_read_as_none(tmp_path, monkeypatch, script, said):
    # Read as none, a former background session was taken for one that never was and started with
    # flags, which makes Claude Code start a copy, and at the bridge's start no session was woken or
    # reported.
    claude_that(tmp_path, monkeypatch, script)
    with pytest.raises(RuntimeError, match=said):
        await the_real_listing()


async def test_a_listing_of_no_background_session_is_read_as_none(tmp_path, monkeypatch):
    claude_that(tmp_path, monkeypatch, "echo '[]'\n")
    assert await the_real_listing() == []


async def test_a_claude_code_command_that_outlasts_its_time_is_ended_and_said(tmp_path, monkeypatch):
    # Left running, each wake that timed out left one more process behind, and asyncio's
    # TimeoutError has no text, so the answer read "could not start a session: " and no more.
    claude_that(tmp_path, monkeypatch, f"echo $$ > {tmp_path}/pid\nexec sleep 20\n")
    monkeypatch.setattr(claude_jobs, "WAKE_SECONDS", 0.5)
    with pytest.raises(RuntimeError, match="took longer than 0.5 seconds, so the bridge ended it"):
        # well before the command would end by itself
        await asyncio.wait_for(
            the_real_wake(str(tmp_path), "0f1e2d3c-0000-4000-8000-000000000001", tmp_path, tmp_path), 10
        )
    pid = int((tmp_path / "pid").read_text(encoding="utf-8"))
    assert not procs.alive(pid)


async def test_an_ended_command_is_not_waited_for_past_a_short_limit(tmp_path, monkeypatch):
    # asyncio counts a process as ended only once its pipes are closed too, so a child of the ended
    # command that still held one kept the bridge waiting: the later wakes, the report of the
    # sessions left down and the alert would wait as long as that child lived.
    claude_that(tmp_path, monkeypatch, "sleep 15 &\nexec sleep 30\n")
    monkeypatch.setattr(claude_jobs, "WAKE_SECONDS", 0.5)
    monkeypatch.setattr(claude_jobs, "ENDED_SECONDS", 0.5)
    with pytest.raises(RuntimeError, match="took longer than 0.5 seconds"):
        await asyncio.wait_for(
            the_real_wake(str(tmp_path), "0f1e2d3c-0000-4000-8000-000000000001", tmp_path, tmp_path), 5
        )


def running(live, cwd, name, sid):
    from live_files import live_session, session_pid

    live.mkdir(exist_ok=True)
    record = {"pid": session_pid(live, sid), "sessionId": sid, "cwd": str(cwd), "name": name}
    live_session(live, {**record, "kind": "bg", "status": "idle"})


def test_two_running_sessions_with_one_name_are_both_kept_in_the_last_look(tmp_path):
    # Kept by name, only one of them was remembered, so after a shutdown the other was neither
    # woken nor reported as left down. 19 of the 673 job records on the owner's PC shared a name
    # (2026-12-24).
    from claude_voice.events import LiveWatcher

    work, store = setup(tmp_path)
    for sid in ("sid-a", "sid-b"):
        running(tmp_path / "live", work, "Shaman*", sid)
    watcher = LiveWatcher(store, tmp_path / "live", work)
    assert watcher.check() == []
    assert watcher.last_seen_live() == {"sid-a", "sid-b"}
    running(tmp_path / "live", work, "Other", "sid-c")
    assert [(e["session"], e["kind"]) for e in watcher.check()] == [("Other", "started")]


def test_a_last_look_kept_by_name_is_converted_once(tmp_path):
    from claude_voice.events import LiveWatcher

    work, store = setup(tmp_path)
    with store.db:
        store.db.execute("CREATE TABLE live_snapshot(name TEXT PRIMARY KEY, status TEXT, session_id TEXT)")
        store.db.execute("INSERT INTO live_snapshot VALUES('Shaman*', 'idle', 'sid-a'), ('Old', 'idle', NULL)")
    watcher = LiveWatcher(store, tmp_path / "live", work)
    assert watcher.last_seen_live() == {"sid-a"}
    with store.db:  # two sessions under one name now fit
        store.db.execute("INSERT INTO live_snapshot VALUES('Shaman*', 'idle', 'sid-b')")
    assert LiveWatcher(store, tmp_path / "live", work).last_seen_live() == {"sid-a", "sid-b"}


def test_a_conversion_of_the_last_look_that_breaks_off_leaves_it_as_it_was(tmp_path):
    # Half done, the table already had its new key, so the next start took it for converted: the
    # last look was empty, and no interrupted session was woken or reported.
    import sqlite3

    from claude_voice.events import LiveWatcher

    work, store = setup(tmp_path)
    with store.db:
        store.db.execute("CREATE TABLE live_snapshot(name TEXT PRIMARY KEY, status TEXT, session_id TEXT)")
        store.db.execute("INSERT INTO live_snapshot VALUES('Shaman*', 'idle', 'sid-a')")
    refuse_drop = lambda action, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_DROP_TABLE else sqlite3.SQLITE_OK  # noqa: E731
    store.db.set_authorizer(refuse_drop)
    with pytest.raises(sqlite3.DatabaseError):
        LiveWatcher(store, tmp_path / "live", work)
    store.db.set_authorizer(None)
    assert LiveWatcher(store, tmp_path / "live", work).last_seen_live() == {"sid-a"}


def test_a_session_that_comes_back_under_a_new_id_is_said_ended_then_started(tmp_path):
    # Said the other way round, the last thing read was that a running session had ended.
    from claude_voice.events import LiveWatcher

    work, store = setup(tmp_path)
    running(tmp_path / "live", work, "Shaman*", "sid-a")
    watcher = LiveWatcher(store, tmp_path / "live", work)
    watcher.check()
    for old in (tmp_path / "live").iterdir():
        old.unlink()
    running(tmp_path / "live", work, "Shaman*", "sid-b")
    assert [(e["session"], e["kind"]) for e in watcher.check()] == [("Shaman*", "ended"), ("Shaman*", "started")]


async def test_a_failed_listing_of_background_sessions_is_tried_once_more(tmp_path, monkeypatch):
    # At the bridge's start, one failure left every interrupted session down until someone acted.
    monkeypatch.setattr(claude_jobs, "LISTING_RETRY_SECONDS", 0.01)
    again = (
        f"if [ -e {tmp_path}/asked ]; then echo '[]'; else touch {tmp_path}/asked; echo 'starting up' >&2; exit 1; fi\n"
    )
    claude_that(tmp_path, monkeypatch, again)
    assert await the_real_listing() == []
