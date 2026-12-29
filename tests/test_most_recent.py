"""A name several sessions answer to reaches the one last active, running or not (owner, 2026-12-19,
ledger F447): when the owner names a session, they mean the conversation they last worked with."""

import json
import os

import pytest
from live_files import live_session, session_pid
from mcp.client import Client
from test_start import OLD, Starter, resuming

from claude_voice import every_session, most_recent, renames, transcripts
from claude_voice.store import Store

DAY = 86_400.0
NOW = 1_800_000_000.0  # a fixed time, in seconds, so the transcripts' times are the test's own


def transcript(projects, sid, cwd, when):
    """A transcript for session `sid`, last written at `when`."""
    path = transcripts.transcript_path(projects, str(cwd), sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"type": "user"}\n', encoding="utf-8", newline="")
    os.utime(path, (when, when))


def test_a_name_several_sessions_answer_to_reaches_the_one_last_active():
    # Capitals and the asterisk aside, these are one name; an id still names one session only.
    rows = [
        {"name": "Billing", "sessionId": "a", "updatedAt": 2_000},
        {"name": "billing*", "sessionId": "b", "updatedAt": 3_000},
        {"name": "Billing", "sessionId": "c", "updatedAt": 1_000},
    ]
    for said in ("Billing", "billing", "BILLING", "billing*"):
        assert renames.find(rows, said)["sessionId"] == "b"
    assert renames.find(rows, "a")["sessionId"] == "a"
    # Told when each was last active, it goes by that rather than by the rows' own times.
    assert (
        renames.find(rows, "billing", last_active=lambda d: {"a": 9, "b": 1, "c": 5}[d["sessionId"]])["sessionId"]
        == "a"
    )
    # An old name too reaches the session last active of those that had it.
    renamed = [
        {"name": "Payroll", "sessionId": "p", "aliases": ["Coordinator"], "updatedAt": 1_000},
        {"name": "Invoices", "sessionId": "i", "aliases": ["Coordinator"], "updatedAt": 2_000},
    ]
    assert renames.find(renamed, "coordinator")["sessionId"] == "i"


def test_a_session_was_last_active_when_its_transcript_last_changed(tmp_path):
    # Claude Code changes its own record only when the status does, so one busy on a long turn would
    # look idle since that turn began; its transcript grows with each step.
    projects, cwd = tmp_path / "projects", tmp_path / "billing"
    row = {"sessionId": "s1", "cwd": str(cwd), "updatedAt": 5_000}
    transcript(projects, "s1", cwd, NOW)
    assert most_recent.last_active(row, projects) == NOW


def test_without_a_transcript_a_session_was_last_active_when_its_record_last_changed(tmp_path):
    row = {"sessionId": "s1", "cwd": str(tmp_path / "billing"), "updatedAt": 5_000, "startedAt": 1_000}
    assert most_recent.last_active(row, tmp_path / "projects") == 5.0
    assert most_recent.last_active({"sessionId": "s2", "startedAt": 1_000}, tmp_path / "projects") == 1.0
    assert most_recent.last_active({"sessionId": "s3"}, tmp_path / "projects") == 0.0


def stopped(jobs, sid, name, cwd, when):
    """A background session that isn't running, whose job record last changed at `when`."""
    record = jobs / sid / "state.json"
    record.parent.mkdir(parents=True)
    record.write_text(
        json.dumps({"sessionId": sid, "name": name, "cwd": str(cwd), "updatedAt": when}), encoding="utf-8", newline=""
    )


def test_a_session_not_running_is_known_by_its_job_record_before_the_bridge_s_record_of_its_start(tmp_path):
    # The bridge's record keeps the name it started it under; Claude Code's job record keeps the name
    # it has now. A session renamed since must not be found by its old name as if it were its own.
    store = Store(tmp_path / "b.db")
    store.record_started("old-id", "Shaman*", str(tmp_path))
    stopped(tmp_path / "jobs", "old-id", "Old shaman", tmp_path, "2026-12-18T12:00:00Z")
    stopped(tmp_path / "jobs", "new-id", "Shaman*", tmp_path, "2026-12-16T12:00:00Z")
    assert every_session.known(store, "Shaman*", tmp_path / "jobs")["claude_session_id"] == "new-id"
    assert every_session.known(store, "old-id", tmp_path / "jobs")["name"] == "Old shaman"


def deliveries():
    delivered = []

    async def deliver(name, text):
        delivered.append(name)
        return {"delivered": True, "detail": ""}

    return delivered, deliver


def running(live, projects, sid, name, cwd, when):
    """A background session running now, its transcript last written at `when`."""
    entry = {"pid": session_pid(live, name), "sessionId": sid, "cwd": str(cwd), "name": name, "kind": "bg"}
    live_session(live, {**entry, "status": "idle", "updatedAt": when * 1000})
    transcript(projects, sid, cwd, when)


def two_shamans(tmp_path, world, closed_when, running_when):
    """A bridge where "Shaman*" names a running session and a closed one (OLD), Claude Code closed it."""
    root, live = world
    billing = root / "billing"
    projects, jobs = tmp_path / "projects", tmp_path / "jobs"
    jobs.mkdir()
    running(live, projects, "running-id", "Shaman*", billing, running_when)
    stopped(jobs, OLD, "Shaman*", billing, "2026-12-15T10:00:00Z")
    transcript(projects, OLD, billing, closed_when)
    log = tmp_path / "daemon.log"
    log.write_text(
        f"[2026-12-15T10:11:04.398Z] [bg] bg retire {OLD[:8]}: settled, idle 10h\n", encoding="utf-8", newline=""
    )
    return projects, jobs, log


@pytest.fixture
def world(tmp_path):
    """A folder to start sessions in and Claude Code's list of running ones, as tests/test_start.py has."""
    root = tmp_path / "home"
    (root / "billing").mkdir(parents=True)
    live = tmp_path / "live"
    live.mkdir()
    return root, live


async def background():
    return [{"sessionId": OLD}]


async def test_a_name_reaches_the_running_session_when_it_was_active_after_a_closed_one(tmp_path, world):
    # As on 2026-12-16 (ledger F447): the running shaman worked after the one Claude Code had closed.
    projects, jobs, log = two_shamans(tmp_path, world, closed_when=NOW - DAY, running_when=NOW)
    delivered, deliver = deliveries()
    starter = Starter(world[1])
    server = resuming(
        tmp_path,
        world,
        starter,
        background_jobs=background,
        deliver=deliver,
        daemon_log=log,
        jobs_dir=jobs,
        projects_dir=projects,
    )
    async with Client(server) as c:
        out = (await c.call_tool("message_active_session", {"session": "Shaman*", "message": "Hi"})).structured_content
    assert starter.woken == [] and delivered == ["Shaman*"] and "resumed" not in out


async def test_a_name_reaches_a_session_not_running_when_it_was_active_after_every_running_one(tmp_path, world):
    # Not running or running doesn't decide: the conversation last worked with does (owner, 2026-12-19).
    projects, jobs, log = two_shamans(tmp_path, world, closed_when=NOW, running_when=NOW - DAY)
    delivered, deliver = deliveries()
    starter = Starter(world[1])
    server = resuming(
        tmp_path,
        world,
        starter,
        background_jobs=background,
        deliver=deliver,
        daemon_log=log,
        jobs_dir=jobs,
        projects_dir=projects,
    )
    async with Client(server) as c:
        sent = (await c.call_tool("message_active_session", {"session": "shaman", "message": "Hi"})).structured_content
    assert [sid for _, sid in starter.woken] == [OLD] and len(delivered) == 1 and "resumed" in sent


async def test_a_name_that_means_a_session_not_running_names_the_older_one_still_running(tmp_path, world):
    # Read, stop, rename and the like act only on a running session: told the name means one that
    # isn't, the caller learns how to resume it and how to reach the older one instead.
    projects, jobs, log = two_shamans(tmp_path, world, closed_when=NOW, running_when=NOW - DAY)
    starter = Starter(world[1])
    server = resuming(
        tmp_path, world, starter, background_jobs=background, daemon_log=log, jobs_dir=jobs, projects_dir=projects
    )
    async with Client(server) as c:
        read = await c.call_tool("read_session_output", {"session": "Shaman*"})
        stop = (await c.call_tool("stop_active_session", {"name": "Shaman*"})).structured_content
        rename = await c.call_tool("rename_session", {"session": "Shaman*", "new_name": "x", "owner_chose": True})
    assert read.is_error and OLD in read.content[0].text and "running-id" in read.content[0].text
    assert stop["status"] == "not_running" and starter.woken == []
    assert rename.is_error
