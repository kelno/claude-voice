"""How a relayed message reaches a session: through the session's channel, and no other way.

The channel hands a message to Claude Code at once, with no model in between. The courier, a
small model session that sent it with SendMessage, carried every message to a session with no
channel (desktop sessions, sessions started by hand); the served bridge no longer uses it, since
every session is to run under the bridge (owner, 2026-11-21). Only a bridge built without
channels, upstream's way, still sends by courier.
"""

import asyncio
import json
import os

import pytest
from fakes import FakeClaude
from mcp.client import Client

from claude_voice import jobs, transcripts
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

PID = os.getpid()


class Hub:
    """Stands in for the channel hub: connected sessions, and what each was handed. With `queues`,
    a message it calls delivered is queued in the session's transcript, as Claude Code does on
    receipt (queuing, below)."""

    def __init__(self, answer, queues=True):
        self.answer = answer  # what deliver returns: a result, or None for "no channel"
        self.handed = []
        self.started = self.stopped = False
        self.queues = queues

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True

    async def deliver(self, session, text):
        self.handed.append((session, text))
        return self.answer

    def status(self):
        return {"listening": True, "connected": 1}


def queuing(hub, world):
    """`hub`, whose deliveries Claude Code queues in the session's transcript, with the line it
    writes when a message reaches the session's inbox, unless the hub's `queues` is off."""
    tmp_path, root, _ = world
    handed = hub.deliver

    async def deliver(session, text):
        out = await handed(session, text)
        if getattr(hub, "queues", True) and (out or {}).get("delivered"):
            path = transcripts.transcript_path(session, str(root / "billing"), tmp_path / "projects")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "queue-operation", "operation": "enqueue", "content": text}) + "\n")
        return out

    hub.deliver = deliver
    return hub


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
        )
    )
    return tmp_path, root, live


def bridge(world, hub, courier):
    tmp_path, root, live = world
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=courier,
        channels=queuing(hub, world) if hub is not None else None,
        read_transcript=lambda sid, directory: [],
        poll_seconds=0.01,
        projects_dir=tmp_path / "projects",
    )


async def test_a_session_with_a_connected_channel_gets_the_message_through_it_not_the_courier(world):
    hub, courier = Hub({"delivered": True, "detail": "", "path": "channel"}), Courier()
    async with Client(bridge(world, hub, courier)) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        ).structured_content
    assert out["delivered"] is True
    assert [s for s, _ in hub.handed] == ["sid-1"]
    # the relay note still goes along
    assert hub.handed[0][1].startswith("hello\n\n[Sent through the claude-voice bridge")
    assert courier.carried == []


async def test_a_session_without_a_channel_is_not_reached_by_the_courier(world):
    # Seen 2026-11-21: of a week's messages, the courier carried 46, all to sessions the owner had
    # opened in the desktop app or by hand; the owner dropped those from what the bridge serves.
    hub, courier = Hub(None), Courier()
    async with Client(bridge(world, hub, courier)) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        asked = await c.call_tool("ask_active_session", {"session": "billing", "message": "hi?", "wait_seconds": 0.05})
    assert result.is_error and asked.is_error and courier.carried == []
    said = result.content[0].text
    assert "no relay channel" in said and "desktop app" in said
    assert "sign-in" not in said.lower()  # nothing to do with Claude Code's sign-in


async def test_a_session_started_with_the_channel_is_waited_for_until_it_connects(world, monkeypatch):
    # Right after a start or a resume, the session runs before its channel has connected; the
    # courier used to carry such a message.
    from claude_voice import channel_hub, server

    class Late(Hub):
        async def deliver(self, session, text):
            self.handed.append((session, text))
            return self.answer if len(self.handed) > 3 else None

    monkeypatch.setattr(channel_hub, "started_with_channel", lambda pid: pid == PID)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_POLL_SECONDS", 0.01)
    hub, courier = Late({"delivered": True, "detail": "", "path": "channel"}), Courier()
    async with Client(bridge(world, hub, courier)) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        ).structured_content
    assert out["delivered"] is True and len(hub.handed) == 4 and courier.carried == []


async def test_a_bridge_without_channels_still_sends_by_courier(world):
    tmp_path, root, live = world
    courier = Courier()
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    srv = build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=courier,
        read_transcript=lambda sid, directory: [],
        poll_seconds=0.01,
        projects_dir=tmp_path / "projects",
    )
    async with Client(srv) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        ).structured_content
    assert out["delivered"] is True and [name for name, _ in courier.carried] == ["billing"]


async def test_a_message_the_channel_took_but_never_confirmed_is_not_sent_again_by_the_courier(world):
    hub = Hub({"delivered": False, "detail": "the session's channel did not confirm the message", "path": "channel"})
    courier = Courier()
    async with Client(bridge(world, hub, courier)) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    assert result.is_error and "did not confirm" in result.content[0].text
    assert courier.carried == []


async def test_a_message_claude_code_never_queued_is_reported_not_delivered(world, monkeypatch, caplog):
    # The channel's line into the inbox is from Claude Code's debug log, and a line it no longer
    # takes is dropped without a word; with no fallback, the sender hears it on each send (ADR-CV-110).
    from claude_voice import server

    monkeypatch.setattr(server, "QUEUED_SECONDS", 0.2)
    hub, courier = Hub({"delivered": True, "detail": "", "path": "channel"}, queues=False), Courier()
    async with Client(bridge(world, hub, courier)) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    assert result.is_error and courier.carried == []
    said = result.content[0].text
    assert "billing" in said and "inbox" in said
    assert "sign-in" not in said.lower()  # nothing to do with Claude Code's sign-in
    assert any(r.levelname == "ERROR" and "never queued" in r.getMessage() for r in caplog.records)


async def test_a_message_the_channel_could_not_post_is_explained_to_the_sender(world):
    # The channel's own reason is a Python error about a pipe, read by a sender who knows neither the
    # pipe nor which session it was (the review of 2026-12-11).
    from claude_voice import server

    why = "[Errno 2] No such file or directory: '" + "x" * 2000 + "'"
    hub = Hub({"delivered": False, "detail": why, "path": "channel", "not_posted": why})
    async with Client(bridge(world, hub, Courier())) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    said = result.content[0].text
    assert result.is_error and server.NOT_POSTED.split("{why}")[0].format(name="billing") in said
    assert "'billing'" in said and "[Errno 2]" in said and len(said) < 1000
    assert "sign-in" not in said.lower()


async def test_asking_a_session_goes_through_its_channel_too(world):
    hub, courier = Hub({"delivered": True, "detail": "", "path": "channel"}), Courier()
    async with Client(bridge(world, hub, courier)) as c:
        await c.call_tool("ask_active_session", {"session": "billing", "message": "what now?", "wait_seconds": 0.05})
    assert [s for s, _ in hub.handed] == ["sid-1"] and courier.carried == []


async def test_health_says_how_many_channels_are_connected(world):
    hub = Hub(None)
    async with Client(bridge(world, hub, Courier())) as c:
        out = (await c.call_tool("health", {})).structured_content
    assert out["channels"] == {"listening": True, "connected": 1}


def test_a_session_the_bridge_starts_runs_the_relay_channel_when_it_is_set_up():
    command = transcripts.background_command("claude", "job", prompt="go", channel=True)
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["enabledPlugins"] == {"relay-channel@claude-voice": True}
    assert command[command.index("--channels") + 1] == "plugin:relay-channel@claude-voice"
    # --channels takes a list, so it must not be the last flag before the first message.
    assert command.index("--channels") < command.index("--settings") < command.index("--")


def test_a_session_in_a_window_runs_the_relay_channel_too():
    # Since the courier went (owner, 2026-11-21), a session the bridge opened in a window had no way
    # to get a message; the owner kept the feature, through the channel.
    terminal = ["wt.exe", "-d", "D:/work/app", "--"]
    command = transcripts.background_command("claude", "job", prompt="go", terminal=terminal, channel=True)
    assert command[: len(terminal)] == terminal and "--bg" not in command
    assert command[command.index("--channels") + 1] == "plugin:relay-channel@claude-voice"
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["enabledPlugins"] == {"relay-channel@claude-voice": True}


def test_without_the_channel_set_up_a_session_starts_as_before():
    command = transcripts.background_command("claude", "job", prompt="go")
    assert "--channels" not in command
    assert "enabledPlugins" not in json.loads(command[command.index("--settings") + 1])


def test_the_channel_counts_as_set_up_once_its_plugin_is_installed(tmp_path):
    record = tmp_path / "installed_plugins.json"
    assert transcripts.channel_installed(record) is False
    record.write_text(json.dumps({"version": 2, "plugins": {"relay-channel@claude-voice": [{"scope": "user"}]}}))
    assert transcripts.channel_installed(record) is True
    record.write_text(json.dumps({"version": 2, "plugins": {}}))
    assert transcripts.channel_installed(record) is False


def lost_channel_bridge(
    world,
    hub,
    status="idle",
    kind="bg",
    settles_after=0.0,
    lists_after=0.0,
    copy=None,
    sid=None,
    stopped=None,
    **options,
):
    """A session started with the channel, whose channel never connects until the bridge
    restarts it in place: stopping takes it off the live list, and Claude Code's daemon log says
    it settled `settles_after` seconds later; waking puts it back `lists_after` seconds later, or,
    with `copy`, starts a new session under that short id instead, as Claude Code did once
    (ledger F271). `sid` gives the session another id than the world's, and the event `stopped`
    is set once the bridge stops it."""
    tmp_path, root, live = world
    record = live / f"{PID}.json"
    row = json.loads(record.read_text()) | {"kind": kind, "status": status} | ({"sessionId": sid} if sid else {})
    record.write_text(json.dumps(row))
    daemon_log = tmp_path / "daemon.log"
    daemon_log.write_text("")
    done, later = [], []

    def log(line):
        with daemon_log.open("a") as f:
            f.write(f"[{jobs.stamp()}] [bg] {line}\n")

    async def settle(sid):
        await asyncio.sleep(settles_after)
        done.append(("settled", sid))
        log(f"bg settled {sid[:8]} (killed)")

    async def stop(sid):
        done.append(("stop", sid))
        if stopped is not None:
            stopped.set()
        if record.exists():
            record.unlink()
            later.append(asyncio.create_task(settle(sid)))

    async def listed():
        await asyncio.sleep(lists_after)
        record.write_text(json.dumps(row | {"status": "idle"}))
        hub.answer = {"delivered": True, "detail": "", "path": "channel"}

    async def wake(cwd, sid):
        done.append(("wake", sid))
        if copy:
            return f"  claude attach {copy}    open in this terminal\n"
        later.append(asyncio.create_task(listed()))
        return f"  claude attach {sid[:8]}    open in this terminal\n"

    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    srv = build_server(
        m,
        conversations=lambda directory=None, limit=None: [],
        live_dir=live,
        deliver=Courier(),
        channels=queuing(hub, world) if hub is not None else None,
        read_transcript=lambda sid, directory: [],
        poll_seconds=0.01,
        projects_dir=tmp_path / "projects",
        stop_background=stop,
        wake_background=wake,
        daemon_log=daemon_log,
        start_seconds=5.0,
        **options,
    )
    return srv, done


def lost_channel_fast(monkeypatch):
    from claude_voice import channel_hub, server

    monkeypatch.setattr(channel_hub, "started_with_channel", lambda pid: True)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_SECONDS", 0.05)


async def test_a_stopped_session_is_woken_only_once_claude_code_has_settled_it(world, monkeypatch):
    # Seen 2026-11-30 (ledger F271): the wake reached Claude Code 17 ms before it had settled the
    # stopped session, and Claude Code started a new, empty session instead of resuming it.
    lost_channel_fast(monkeypatch)
    srv, done = lost_channel_bridge(world, Hub(None), settles_after=0.3)
    async with Client(srv) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        ).structured_content
    assert done == [("stop", "sid-1"), ("settled", "sid-1"), ("wake", "sid-1")]
    assert out["delivered"] is True


async def test_a_wake_that_starts_a_new_session_instead_is_stopped_and_said(world, monkeypatch):
    lost_channel_fast(monkeypatch)
    srv, done = lost_channel_bridge(world, Hub(None), copy="b8b86e43")
    async with Client(srv) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    said = result.content[0].text
    assert result.is_error and ("stop", "b8b86e43") in done
    assert "new session" in said and "attach_conversation" in said
    assert ".." not in said


async def test_a_restarted_session_is_waited_for_until_it_is_listed_again(world, monkeypatch):
    lost_channel_fast(monkeypatch)
    srv, done = lost_channel_bridge(world, Hub(None), lists_after=0.5)
    async with Client(srv) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        ).structured_content
    assert out["delivered"] is True and "relay channel" in out["resumed"]


async def test_a_session_whose_channel_was_lost_is_restarted_in_place_and_gets_the_message(world, monkeypatch):
    # Seen 2026-11-29 (ledger F271): a parked session's channel was lost while the bridge was away,
    # and every message to it failed, saying the owner had opened it, until the owner stopped it.
    from claude_voice import channel_hub, server

    monkeypatch.setattr(channel_hub, "started_with_channel", lambda pid: True)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_SECONDS", 0.05)
    hub = Hub(None)
    srv, done = lost_channel_bridge(world, hub)
    async with Client(srv) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
        ).structured_content
    assert done == [("stop", "sid-1"), ("settled", "sid-1"), ("wake", "sid-1")]
    assert out["delivered"] is True and "relay channel" in out["resumed"]
    assert hub.handed[-1][1].startswith("hello")


async def test_a_session_whose_channel_is_from_before_the_inbox_is_restarted_like_one_whose_channel_was_lost(
    world, monkeypatch
):
    # A session keeps the channel process it started with, so after the bridge moves to the inbox
    # (ADR-CV-110) a session started before still runs one that sends channel events, which a busy
    # session sets aside and the bridge can't confirm. A restart in place gives it the new one, at its
    # first message rather than in a round over every session (the review of 2026-12-11).
    from claude_voice import channel_hub, server

    monkeypatch.setattr(channel_hub, "started_with_channel", lambda pid: True)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_SECONDS", 30)  # not waited for: it is connected
    old = {"delivered": False, "detail": channel_hub.OUTDATED, "path": "channel", "outdated": True}
    hub = Hub(old)
    srv, done = lost_channel_bridge(world, hub)
    async with Client(srv) as c:
        out = await asyncio.wait_for(
            c.call_tool("message_active_session", {"session": "billing", "message": "hello"}), 10
        )
    assert done == [("stop", "sid-1"), ("settled", "sid-1"), ("wake", "sid-1")]
    assert out.structured_content["delivered"] is True
    assert hub.handed[-1][1].startswith("hello")


async def test_a_working_session_whose_channel_was_lost_is_not_restarted_mid_turn(world, monkeypatch):
    from claude_voice import channel_hub, server

    monkeypatch.setattr(channel_hub, "started_with_channel", lambda pid: True)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_SECONDS", 0.05)
    srv, done = lost_channel_bridge(world, Hub(None), status="busy")
    async with Client(srv) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    said = result.content[0].text
    assert result.is_error and done == []
    assert "lost its relay channel" in said and "idle" in said
    assert "opened them" not in said  # the bridge started it: not the owner's to type to


async def test_a_session_whose_channel_was_lost_is_judged_at_rest_on_its_listing_after_the_wait(world, monkeypatch):
    # The send's listing said idle, but a turn started while the bridge waited for the channel:
    # restarting then would cut that turn off (the review of 2026-12-05).
    lost_channel_fast(monkeypatch)
    _, _, live = world
    record = live / f"{PID}.json"

    class StartsATurn(Hub):
        async def deliver(self, session, text):
            if len(self.handed) == 1:  # during the wait, after the first try
                record.write_text(json.dumps(json.loads(record.read_text()) | {"status": "busy"}))
            return await super().deliver(session, text)

    srv, done = lost_channel_bridge(world, StartsATurn(None))
    async with Client(srv) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    assert result.is_error and done == []
    assert "lost its relay channel" in result.content[0].text


async def test_a_session_whose_channel_stays_lost_after_its_restart_is_not_called_the_owner_s(world, monkeypatch):
    # Told it had no channel because the owner had opened it, the relay took a session the bridge
    # had just restarted for its own to type to (ledger F271; the review of 2026-12-05).
    lost_channel_fast(monkeypatch)

    class NeverConnects(Hub):
        async def deliver(self, session, text):
            self.handed.append((session, text))
            return None

    srv, done = lost_channel_bridge(world, NeverConnects(None))
    async with Client(srv) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    said = result.content[0].text
    assert result.is_error and ("wake", "sid-1") in done
    assert "restarted it in place" in said and "wasn't sent" in said
    assert "opened them" not in said


async def test_a_session_already_being_restarted_in_place_is_not_restarted_again(world, monkeypatch):
    # Two messages to a session whose channel was lost, sent at once: each restarted it, so the
    # second stop could end the session the first had just woken (the review of 2026-12-05).
    lost_channel_fast(monkeypatch)
    srv, done = lost_channel_bridge(world, Hub(None), settles_after=0.2)
    async with Client(srv) as c:
        first, second = await asyncio.gather(
            c.call_tool("message_active_session", {"session": "billing", "message": "hello"}),
            c.call_tool("message_active_session", {"session": "billing", "message": "and this"}),
        )
    assert [step for step, _ in done] == ["stop", "settled", "wake"]
    assert first.structured_content["delivered"] is True and second.structured_content["delivered"] is True


async def test_a_session_being_restarted_in_place_is_not_woken_again(world, monkeypatch):
    # Stopped for its restart, the session read as not running, and the relay was told to attach
    # it: that wake ran beside the restart's own, a stray copy or an empty session (ledger F271;
    # the second review of 2026-12-05).
    lost_channel_fast(monkeypatch)
    sid = "0d1c2b3a-1111-4222-8333-444455556666"

    async def background():
        return {sid}

    async def no_jobs():
        return []

    stopped = asyncio.Event()
    srv, done = lost_channel_bridge(
        world,
        Hub(None),
        settles_after=0.3,
        sid=sid,
        stopped=stopped,
        background_sessions=background,
        background_jobs=no_jobs,
    )
    async with Client(srv) as c:
        sending = asyncio.create_task(c.call_tool("message_active_session", {"session": "billing", "message": "hi"}))
        await stopped.wait()
        attached = await c.call_tool(
            "attach_conversation", {"claude_session_id": sid, "folder": str(world[1] / "billing")}
        )
        sent = await sending
    assert [step for step, _ in done] == ["stop", "settled", "wake"]
    assert not attached.is_error, attached.content[0].text
    assert attached.structured_content["status"] == "starting"
    assert "restarting it in place" in attached.structured_content["note"]
    assert sent.structured_content["delivered"] is True


async def test_a_session_restarted_by_another_send_during_the_wait_for_its_channel_is_not_restarted_again(
    world, monkeypatch
):
    # Another send restarted the session while this one waited for the channel, and the new
    # process's channel connected a moment later: a second restart here could cut off the message
    # the other send had just handed it (the second review of 2026-12-05).
    lost_channel_fast(monkeypatch)
    _, _, live = world
    record = live / f"{PID}.json"

    class RestartedMeanwhile(Hub):
        async def deliver(self, session, text):
            self.handed.append((session, text))
            if len(self.handed) == 2:  # during this send's wait: another send's restart is done
                record.write_text(json.dumps(json.loads(record.read_text()) | {"pid": os.getppid()}))
            return self.answer if len(self.handed) > 8 else None  # its channel connects a little later

    hub = RestartedMeanwhile({"delivered": True, "detail": "", "path": "channel"})
    srv, done = lost_channel_bridge(world, hub)
    async with Client(srv) as c:
        out = (await c.call_tool("message_active_session", {"session": "billing", "message": "hi"})).structured_content
    assert done == []
    assert out["delivered"] is True


async def test_a_message_to_a_session_being_restarted_in_place_says_it_is_coming_back(world, monkeypatch):
    # Told the session wasn't running and that attach_conversation resumes it, the sender attached
    # it beside the restart (the second review of 2026-12-05).
    lost_channel_fast(monkeypatch)
    tmp_path, root, _ = world
    sid = "0d1c2b3a-1111-4222-8333-444455556666"
    stopped = asyncio.Event()
    srv, _ = lost_channel_bridge(world, Hub(None), settles_after=0.3, sid=sid, stopped=stopped)
    Store(tmp_path / "b.db").record_started(sid, "billing", str(root / "billing"))
    async with Client(srv) as c:
        sending = asyncio.create_task(c.call_tool("message_active_session", {"session": "billing", "message": "hi"}))
        await stopped.wait()
        second = await c.call_tool("message_active_session", {"session": "billing", "message": "and this"})
        await sending
    said = second.content[0].text
    assert second.is_error and "being restarted in place" in said and "again then" in said
    assert "attach_conversation" not in said


async def test_only_a_background_session_is_restarted_for_its_channel(world, monkeypatch):
    from claude_voice import channel_hub, server

    monkeypatch.setattr(channel_hub, "started_with_channel", lambda pid: True)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_SECONDS", 0.05)
    srv, done = lost_channel_bridge(world, Hub(None), kind="interactive")
    async with Client(srv) as c:
        result = await c.call_tool("message_active_session", {"session": "billing", "message": "hello"})
    said = result.content[0].text
    assert result.is_error and done == []
    assert "lost its relay channel" in said and "window" in said


async def test_an_old_channel_that_connects_during_the_wait_for_it_is_restarted_too(world, monkeypatch):
    # Right after the bridge restarts, an old channel redials within two seconds: a message sent
    # then finds no channel, waits, and meets the old one (the second review of 2026-12-11).
    from claude_voice import channel_hub, server

    class RedialsOld(Hub):
        async def deliver(self, session, text):
            self.handed.append((session, text))
            return None if len(self.handed) == 1 else self.answer

    monkeypatch.setattr(channel_hub, "started_with_channel", lambda pid: True)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_POLL_SECONDS", 0.01)
    hub = RedialsOld({"delivered": False, "detail": channel_hub.OUTDATED, "path": "channel", "outdated": True})
    srv, done = lost_channel_bridge(world, hub)
    async with Client(srv) as c:
        out = await asyncio.wait_for(
            c.call_tool("message_active_session", {"session": "billing", "message": "hello"}), 10
        )
    assert done == [("stop", "sid-1"), ("settled", "sid-1"), ("wake", "sid-1")]
    assert out.structured_content["delivered"] is True
