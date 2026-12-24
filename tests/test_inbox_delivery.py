"""How a relayed message reaches a session: posted into its inbox, whoever started it, and no other way.

The bridge posts the message straight into the session's cross-session inbox, with no model in
between (ADR-CV-111). The courier, a small model session that sent it with SendMessage, is left
unused by the served bridge; only a bridge built without the inbox, upstream's way, still sends by
courier.
"""

import asyncio
import json
import os

import pytest
from fakes import FakeClaude
from mcp.client import Client

from claude_voice import config, connectors, jobs, transcripts
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

PID = os.getpid()
POSTED = {"delivered": True, "detail": "", "path": "inbox"}


class Inbox:
    """Stands in for the inbox: what each session was handed, and what each post answers. With
    `queues`, a message it posts is queued in the session's transcript, as Claude Code does on
    receipt (queuing, below)."""

    def __init__(self, answer=POSTED, queues=True):
        self.answer = answer
        self.handed = []
        self.queues = queues

    async def deliver(self, target, text):
        self.handed.append((target["sessionId"], text))
        return self.answer

    def status(self):
        return {"posted": len(self.handed), "not_posted": 0}


def queuing(box, world):
    """`box`, whose posts Claude Code queues in the session's transcript, with the line it writes
    when a message reaches the session's inbox, unless the box's `queues` is off."""
    tmp_path, root, _ = world
    handed = box.deliver

    async def deliver(target, text):
        out = await handed(target, text)
        if box.queues and (out or {}).get("delivered"):
            path = transcripts.transcript_path(tmp_path / "projects", str(root / "billing"), target["sessionId"])
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", newline="") as f:
                f.write(json.dumps({"type": "queue-operation", "operation": "enqueue", "content": text}) + "\n")
        return out

    box.deliver = deliver
    return box


class Courier:
    def __init__(self):
        self.carried = []

    async def __call__(self, name, text):
        self.carried.append((name, text))
        return {"delivered": True, "detail": ""}


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "src"
    (root / "billing").mkdir(parents=True)
    live = tmp_path / "live"
    live.mkdir()
    (live / f"{PID}.json").write_text(
        json.dumps(
            {"pid": PID, "sessionId": "sid-1", "cwd": str(root / "billing"), "name": "billing", "status": "idle"}
        ),
        encoding="utf-8",
        newline="",
    )
    return tmp_path, root, live


def bridge(world, box, courier, **options):
    tmp_path, root, live = world
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=courier,
        inbox=queuing(box, world) if box is not None else None,
        read_transcript=lambda sid, directory: [],
        poll_seconds=0.01,
        projects_dir=tmp_path / "projects",
        **options,
    )


async def test_any_running_session_gets_the_message_through_its_inbox_not_the_courier(world):
    box, courier = Inbox(), Courier()
    async with Client(bridge(world, box, courier)) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        ).structured_content
    assert out["delivered"] is True
    assert [s for s, _ in box.handed] == ["sid-1"]
    # the relay note still goes along
    assert box.handed[0][1].startswith("hello\n\n[Sent through the claude-voice bridge")
    assert courier.carried == []


@pytest.mark.parametrize("started", [{"kind": "interactive", "entrypoint": "cli"}, {"kind": "bg"}])
async def test_a_session_the_owner_started_themselves_gets_the_message_too(world, started):
    # A terminal session or one from agent view, which the bridge never started (owner, 2026-12-14).
    _, _, live = world
    record = live / f"{PID}.json"
    record.write_text(
        json.dumps(json.loads(record.read_text(encoding="utf-8")) | started), encoding="utf-8", newline=""
    )
    box = Inbox()
    async with Client(bridge(world, box, Courier())) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        ).structured_content
    assert out["delivered"] is True and [s for s, _ in box.handed] == ["sid-1"]


async def test_a_bridge_without_the_inbox_still_sends_by_courier(world):
    courier = Courier()
    async with Client(bridge(world, None, courier)) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        ).structured_content
    assert out["delivered"] is True and [name for name, _ in courier.carried] == ["billing"]


async def test_a_message_claude_code_never_queued_is_reported_not_delivered(world, monkeypatch, caplog):
    # The line into the inbox is from Claude Code's debug log, and a line it no longer takes is
    # dropped without a word; with no fallback, the sender hears it on each send (ADR-CV-110).
    from claude_voice import server

    monkeypatch.setattr(server, "QUEUED_SECONDS", 0.2)
    box, courier = Inbox(queues=False), Courier()
    async with Client(bridge(world, box, courier)) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    assert result.is_error and courier.carried == []
    said = result.content[0].text
    assert "billing" in said and "inbox" in said
    assert "sign-in" not in said.lower()  # nothing to do with Claude Code's sign-in
    assert any(r.levelname == "ERROR" and "never queued" in r.getMessage() for r in caplog.records)


async def test_a_message_the_bridge_could_not_post_is_explained_to_the_sender(world):
    # The reason is a Python error about a socket, read by a sender who knows neither the socket nor
    # which session it was (the review of 2026-12-11).
    from claude_voice import server

    why = "[Errno 111] Connection refused " + "x" * 2000
    box = Inbox({"delivered": False, "detail": why, "path": "inbox", "not_posted": why})
    async with Client(bridge(world, box, Courier())) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    said = result.content[0].text
    assert result.is_error and server.NOT_POSTED.split("{why}")[0].format(name="billing") in said
    assert "'billing'" in said and "[Errno 111]" in said and len(said) < 1000
    assert "sign-in" not in said.lower()


async def test_asking_a_session_goes_through_its_inbox_too(world):
    box, courier = Inbox(), Courier()
    async with Client(bridge(world, box, courier)) as c:
        await c.call_tool("ask_active_session", {"session": "billing", "message": "what now?", "wait_seconds": 0.05})
    assert [s for s, _ in box.handed] == ["sid-1"] and courier.carried == []


async def test_health_counts_the_messages_posted_into_inboxes(world):
    async with Client(bridge(world, Inbox(), Courier())) as c:
        out = (await c.call_tool("health", {})).structured_content
    assert out["inbox"] == {"posted": 0, "not_posted": 0}


def test_a_session_the_bridge_starts_gets_no_channel_flags():
    command = transcripts.background_command("claude", "job", prompt="go")
    assert "--channels" not in command
    assert "enabledPlugins" not in json.loads(command[command.index("--settings") + 1])
    terminal = ["wt.exe", "-d", "D:/work/app", "--"]
    assert "--channels" not in transcripts.background_command("claude", "job", prompt="go", terminal=terminal)


def restarting_bridge(
    world,
    monkeypatch,
    settles_after=0.0,
    lists_after=0.0,
    copy=None,
    sid=None,
    stopped=None,
    held=None,
    copy_stays=False,
    **options,
):
    """A watched bridge whose connectors check finds the background session without its claude.ai
    connectors until a wake, so it restarts it in place: stopping takes it off the live list, and
    Claude Code's daemon log says it settled `settles_after` seconds later; waking puts it back
    `lists_after` seconds later, or, with `copy`, starts a new session under that short id instead,
    as Claude Code did once (ledger F271). `sid` gives the session another id than the world's, and
    the event `stopped` is set once the bridge stops it, which takes effect only once the event `held`
    is set, if given. With `copy_stays`, the stop of the copy fails."""
    tmp_path, root, live = world
    record = live / f"{PID}.json"
    row = (
        json.loads(record.read_text(encoding="utf-8"))
        | {"kind": "bg", "status": "idle"}
        | ({"sessionId": sid} if sid else {})
    )
    record.write_text(json.dumps(row), encoding="utf-8", newline="")
    daemon_log = tmp_path / "daemon.log"
    daemon_log.write_text("", encoding="utf-8", newline="")
    settings = tmp_path / "config.toml"
    settings.write_text("wake_at_start = []\n", encoding="utf-8", newline="")
    (tmp_path / "jobs").mkdir()
    done, later = [], []

    def log(line):
        with daemon_log.open("a", encoding="utf-8", newline="") as f:
            f.write(f"[{jobs.stamp()}] [bg] {line}\n")

    async def settle(sid):
        await asyncio.sleep(settles_after)
        done.append(("settled", sid))
        log(f"bg settled {sid[:8]} (killed)")

    async def stop(sid):
        done.append(("stop", sid))
        if copy_stays and sid == copy:
            raise RuntimeError("claude stop exited 1")
        if stopped is not None:
            stopped.set()
        if held is not None:
            await asyncio.wait_for(held.wait(), 5)
        if record.exists():
            record.unlink()
            later.append(asyncio.create_task(settle(sid)))

    async def listed():
        await asyncio.sleep(lists_after)
        record.write_text(json.dumps(row | {"status": "idle"}), encoding="utf-8", newline="")

    async def wake(cwd, sid):
        done.append(("wake", sid))
        if copy:
            return f"  claude attach {copy}    open in this terminal\n"
        later.append(asyncio.create_task(listed()))
        return f"  claude attach {sid[:8]}    open in this terminal\n"

    async def up():
        return True

    async def none():
        return []

    async def no_ids():
        return set()

    monkeypatch.setattr(connectors, "missing", lambda cache, d: not any(step == "wake" for step, _ in done))
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    options = {"background_jobs": none, "background_sessions": no_ids} | options
    srv = build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=Courier(),
        inbox=queuing(Inbox(), world),
        read_transcript=lambda sid, directory: [],
        poll_seconds=0.01,
        projects_dir=tmp_path / "projects",
        stop_background=stop,
        wake_background=wake,
        daemon_log=daemon_log,
        start_seconds=5.0,
        watch_interval=0.05,
        repo_config=config.load(settings, env={"HOME": str(tmp_path)}),
        jobs_dir=tmp_path / "jobs",
        connectors_reachable=up,
        **options,
    )
    return srv, done


async def until(cond, tries=200):
    for _ in range(tries):
        if cond():
            return
        await asyncio.sleep(0.02)


async def test_a_stopped_session_is_woken_only_once_claude_code_has_settled_it(world, monkeypatch):
    # Seen 2026-11-30 (ledger F271): the wake reached Claude Code 17 ms before it had settled the
    # stopped session, and Claude Code started a new, empty session instead of resuming it.
    srv, done = restarting_bridge(world, monkeypatch, settles_after=0.3)
    async with Client(srv):
        await until(lambda: ("wake", "sid-1") in done)
    assert done[:3] == [("stop", "sid-1"), ("settled", "sid-1"), ("wake", "sid-1")]


async def test_a_wake_that_starts_a_new_session_instead_is_stopped_and_said(world, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.INFO)
    srv, done = restarting_bridge(world, monkeypatch, copy="b8b86e43")

    def said():
        return [r.getMessage() for r in caplog.records if "new session" in r.getMessage()]

    async with Client(srv):
        await until(lambda: bool(said()))
    assert ("stop", "b8b86e43") in done
    assert said() and ".." not in said()[0]


async def test_a_copy_a_restart_in_place_couldn_t_stop_is_said_with_its_id(world, monkeypatch, caplog):
    """Only the failed stop was logged, not that a copy exists, nor its id, while the copy still ran."""
    caplog.set_level("INFO")
    srv, _done = restarting_bridge(world, monkeypatch, copy="b8b86e43", copy_stays=True)

    def said():
        return [r.getMessage() for r in caplog.records if "claude stop exited 1" in r.getMessage()]

    async with Client(srv):
        await until(lambda: bool(said()))
    assert said() and "an id that starts with b8b86e43" in said()[0]


async def test_a_restarted_session_is_waited_for_until_it_is_listed_again(world, monkeypatch, caplog):
    import logging

    caplog.set_level(logging.INFO)
    srv, done = restarting_bridge(world, monkeypatch, lists_after=0.5)
    async with Client(srv):
        await until(lambda: any("restarted billing" in r.getMessage() for r in caplog.records), tries=300)
    assert [step for step, _ in done][:3] == ["stop", "settled", "wake"]
    assert not any("doesn't list it again" in r.getMessage() for r in caplog.records)


async def test_a_message_for_a_session_being_restarted_in_place_is_not_sent(world, monkeypatch):
    """Still listed while its stop took effect, it was sent the message, which was reported delivered
    and stopped with it."""
    stopped, held = asyncio.Event(), asyncio.Event()
    srv, done = restarting_bridge(world, monkeypatch, stopped=stopped, held=held)
    async with Client(srv) as c:
        await asyncio.wait_for(stopped.wait(), 5)
        out = await c.call_tool("message_active_session", {"session": "sid-1", "message": "Hi"})
        held.set()
        await until(lambda: ("wake", "sid-1") in done)
    assert out.is_error and "is being restarted in place" in out.content[0].text


@pytest.mark.parametrize("listed", [True, False])
async def test_a_session_being_restarted_in_place_is_not_stopped(world, monkeypatch, listed):
    """It was reported stopped, or not running, and the restart then brought it back."""
    stopped, held = asyncio.Event(), asyncio.Event()
    srv, done = restarting_bridge(world, monkeypatch, settles_after=0.5, stopped=stopped, held=held)
    Store(world[0] / "b.db").record_started("sid-1", "billing", str(world[1] / "billing"))
    async with Client(srv) as c:
        await asyncio.wait_for(stopped.wait(), 5)
        if not listed:
            held.set()
            await asyncio.sleep(0.1)
        out = (await c.call_tool("stop_active_session", {"name": "billing", "even_unread": True})).structured_content
        held.set()
        await until(lambda: ("wake", "sid-1") in done)
    assert out["status"] == "restarting" and "starts it again itself" in out["note"]
    assert [step for step, _ in done].count("stop") == 1


async def test_a_session_being_restarted_in_place_is_not_woken_again(world, monkeypatch):
    # Stopped for its restart, the session read as not running, and the relay was told to attach
    # it: that wake ran beside the restart's own, a stray copy or an empty session (ledger F271;
    # the second review of 2026-12-05).
    sid = "0d1c2b3a-1111-4222-8333-444455556666"
    stopped = asyncio.Event()

    async def background():
        return {sid}

    srv, done = restarting_bridge(
        world, monkeypatch, settles_after=0.3, sid=sid, stopped=stopped, background_sessions=background
    )
    async with Client(srv) as c:
        await stopped.wait()
        attached = await c.call_tool(
            "attach_conversation", {"claude_session_id": sid, "folder": str(world[1] / "billing")}
        )
        await until(lambda: ("wake", sid) in done)
    assert [step for step, _ in done][:3] == ["stop", "settled", "wake"]
    assert not attached.is_error, attached.content[0].text
    assert attached.structured_content["status"] == "starting"
    assert "restarting it in place" in attached.structured_content["note"]


async def test_a_message_to_a_session_being_restarted_in_place_says_it_is_coming_back(world, monkeypatch):
    # Told the session wasn't running and that attach_conversation resumes it, the sender attached
    # it beside the restart (the second review of 2026-12-05).
    tmp_path, root, _ = world
    sid = "0d1c2b3a-1111-4222-8333-444455556666"
    stopped = asyncio.Event()
    srv, _ = restarting_bridge(world, monkeypatch, settles_after=0.3, sid=sid, stopped=stopped)
    Store(tmp_path / "b.db").record_started(sid, "billing", str(root / "billing"))
    async with Client(srv) as c:
        await stopped.wait()
        second = await c.call_tool("message_active_session", {"session": "billing", "message": "and this"})
    said = second.content[0].text
    assert second.is_error and "being restarted in place" in said and "again then" in said
    assert "attach_conversation" not in said
