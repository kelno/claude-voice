"""A session compacts its own conversation at a break it chooses, without the owner typing /compact.

The session calls compact_after_turn and ends its turn; once the turn has ended, the bridge stops
it, runs /compact on the stopped conversation with `claude -p --resume`, and wakes it in place.
Claude Code runs /compact without a terminal (tried on a throwaway session, 2026-11-13: the
conversation was compacted in the same transcript, the PreCompact hook ran, and the woken session
showed it compacted). The owner's wish (2026-11-13, ledger F32): the session picks the moment.
"""

import asyncio
import json

import pytest
from fakes import FakeClaude
from mcp.client import Client
from test_channel_delivery import Hub
from test_confirm import call, outcome, reached, transcript

from claude_voice import channel_hub, confirm, jobs, procs, server, transcripts
from claude_voice.server import build_server, compact_when_idle
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


def test_the_compaction_runs_headless_on_the_stopped_conversation_with_its_instructions():
    command = jobs.compact_command("claude", "sid-1", "Keep the open questions.")
    assert command == ["claude", "-p", "/compact Keep the open questions.", "--resume", "sid-1"]
    assert jobs.compact_command("claude", "sid-1") == ["claude", "-p", "/compact", "--resume", "sid-1"]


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
            raise RuntimeError("compaction failed")

    async def wake(self):
        self.done.append("wake")

    async def run(self, **kw):
        async def no_wait(_):
            return None

        return await compact_when_idle(self.state, self.stop, self.compact, self.wake, sleep=no_wait, **kw)


async def test_the_session_is_stopped_compacted_and_woken_only_once_its_turn_has_ended():
    steps = Steps(["busy", "busy", "idle", "idle"])
    assert await steps.run() == "compacted"
    assert steps.done == ["stop", "compact", "wake"]


async def test_a_turn_counts_as_ended_only_once_the_session_is_seen_at_rest_twice_in_a_row():
    steps = Steps(["busy", "idle", "busy", "idle", "idle"])
    await steps.run()
    assert steps.states == ["idle"]  # every look was used up before stopping


async def test_a_session_stopped_to_be_compacted_is_always_woken_again_compacted_or_not():
    steps = Steps(["idle"], compact_fails=True)
    assert await steps.run() == "compact_failed"
    assert steps.done == ["stop", "compact", "wake"]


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


@pytest.fixture
def channel_bridge(tmp_path, monkeypatch):
    """The same, with the session started with the relay channel, which never connects."""
    monkeypatch.setattr(channel_hub, "started_with_channel", lambda pid: True)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_POLL_SECONDS", 0.05)
    monkeypatch.setattr(server, "CHANNEL_CONNECT_SECONDS", 1.0)
    return compact_bridge(tmp_path, monkeypatch, channels=Hub(None))


def compact_bridge(tmp_path, monkeypatch, **options):
    monkeypatch.setattr(procs, "alive", lambda pid: True)
    monkeypatch.setattr(confirm, "FIND_SECONDS", 0.25)
    monkeypatch.setattr(server, "COMPACT_POLL_SECONDS", 0.05)
    home, live, projects = tmp_path / "home", tmp_path / "live", tmp_path / "projects"
    for d in (home, live, home / "app"):
        d.mkdir()
    entry = {"pid": 7, "sessionId": "sid-7", "cwd": str(home / "app"), "name": "desk", "status": "busy", "kind": "bg"}
    (live / "7.json").write_text(json.dumps(entry), encoding="utf-8")
    transcript(projects, home / "app", "sid-7", "toolu_compact")
    store = Store(tmp_path / "b.db")
    done: list[tuple] = []
    woken: dict = {}  # the registry entry a wake writes back, when a test gives one
    held = asyncio.Event()  # the compaction runs once this is set; a test may clear it
    held.set()
    broken: list[str] = []  # a test puts an error here to have the compaction fail with it

    async def stop(sid):
        done.append(("stop", sid))
        (live / "7.json").unlink(missing_ok=True)

    async def compact(cwd, sid, instructions):
        done.append(("compact", cwd, sid, instructions))
        await held.wait()
        if broken:
            raise RuntimeError(broken[0])

    async def wake(cwd, session_id):
        done.append(("wake", cwd, session_id))
        if woken:
            (live / "7.json").write_text(json.dumps(woken), encoding="utf-8")

    async def deliver(name, text):
        done.append(("told", name, text))
        return {"delivered": True}

    bridge_server = build_server(
        SessionManager(store, project_root=home, client_factory=FakeClaude()),
        conversations=lambda **k: [],
        live_dir=live,
        deliver=deliver,
        projects_dir=projects,
        claude_config=tmp_path / "claude.json",
        stop_background=stop,
        wake_background=wake,
        compact_stopped=compact,
        stop_window=lambda pid: done.append(("window", pid)),
        **options,
    )
    return {
        "server": bridge_server,
        "store": store,
        "live": live,
        "entry": entry,
        "done": done,
        "woken": woken,
        "held": held,
        "broken": broken,
        "cwd": str(home / "app"),
        "projects": projects,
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
        (bridge["live"] / "7.json").write_text(json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8")
        for _ in range(100):
            if any(step[0] == "wake" for step in bridge["done"]):
                break
            await asyncio.sleep(0.05)
    assert bridge["done"] == [
        ("stop", "sid-7"),
        ("compact", bridge["cwd"], "sid-7", "Keep the plan."),
        ("wake", bridge["cwd"], "sid-7"),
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
    (bridge["live"] / "7.json").write_text(json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8")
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
    (bridge["live"] / "7.json").write_text(json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8")
    await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
    for _ in range(100):
        if any(step[0] == "compact" for step in bridge["done"]):
            break
        await asyncio.sleep(0.05)


def compaction_process(bridge):
    """Claude Code's listing of `claude -p /compact --resume sid-7` while it runs: under the session's
    own id, but not in the background, with no channel and no Remote Control link."""
    row = {"pid": 8, "sessionId": "sid-7", "cwd": bridge["cwd"], "name": "desk", "status": "busy"}
    (bridge["live"] / "8.json").write_text(json.dumps(row), encoding="utf-8")


async def test_a_message_to_a_session_whose_compaction_runs_says_it_is_being_compacted(bridge):
    # Seen 2026-12-05 (ledger F340): while the compaction ran, Claude Code listed its process under
    # the session's id, and a message was refused as for a session the owner opened themselves, so
    # the relay told the owner the session couldn't be reached.
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        compaction_process(bridge)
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
    # Listed under the compaction's own process, it showed as a terminal session with no link to
    # the app, and the relay told the owner it couldn't be reached (ledger F340).
    bridge["woken"].update({**bridge["entry"], "status": "idle"})
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        async with Client(bridge["server"]) as c:
            compaction_process(bridge)
            listed = await c.call_tool("list_active_sessions", {})
            bridge["held"].set()
            (bridge["live"] / "8.json").unlink()
            for _ in range(100):
                if any(step[0] == "wake" for step in bridge["done"]):
                    break
                await asyncio.sleep(0.05)
            back = await c.call_tool("list_active_sessions", {})
    assert [(r["status"], r["kind"], r["name"]) for r in desk(listed)] == [("compacting", "background", "desk")]
    assert [r["status"] for r in desk(back)] == ["idle"]


async def test_the_session_list_shows_a_session_being_compacted_even_while_claude_code_doesn_t_list_it(bridge):
    # Between its stop, the compaction's own process and its wake, the session was missing from
    # the list, as if it had ended (ledger F340).
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        async with Client(bridge["server"]) as c:
            unlisted = await c.call_tool("list_active_sessions", {})
        bridge["held"].set()
    assert [(r["status"], r["kind"], r["name"]) for r in desk(unlisted)] == [("compacting", "background", "desk")]


async def test_only_a_background_session_is_stopped_to_be_compacted(bridge):
    # One in a terminal window: Claude Code compacts and wakes only background sessions.
    (bridge["live"] / "7.json").write_text(json.dumps({**bridge["entry"], "kind": "interactive"}), encoding="utf-8")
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
    (bridge["live"] / "7.json").write_text(json.dumps({**bridge["entry"], "status": "shell"}), encoding="utf-8")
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
    (bridge["live"] / "7.json").write_text(json.dumps(remote), encoding="utf-8")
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


@pytest.mark.parametrize("failed", [False, True])
async def test_a_session_woken_from_its_compaction_is_told_to_carry_on(bridge, monkeypatch, failed):
    # Seen 2026-11-19 (ledger F119): Claude Code wakes the session with no turn to take, so it sat
    # idle until the owner told it to resume.
    monkeypatch.setattr(server, "RELISTED_SECONDS", 0.3)
    if failed:
        bridge["broken"].append("claude -p /compact exited 1")
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    (bridge["live"] / "7.json").write_text(json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8")
    bridge["woken"].update(bridge["entry"], status="idle")
    async with reached(bridge["server"]) as app:
        await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
        for _ in range(100):
            if any(step[0] == "told" for step in bridge["done"]):
                break
            await asyncio.sleep(0.05)
    steps = [step[0] for step in bridge["done"]]
    assert steps[-2:] == ["wake", "told"]
    [(_, name, text)] = [step for step in bridge["done"] if step[0] == "told"]
    assert name == "desk" and "carry on" in text.lower()
    assert ("failed" in text) is failed


def test_a_session_stopped_to_be_compacted_counts_as_compacting_until_it_is_listed_in_the_background_again():
    from claude_voice import compacting

    under_way = compacting.UnderWay()
    background, compaction = {"kind": "bg"}, {"kind": "interactive"}
    under_way.stopping("sid-7", "desk", "/work/app")
    assert under_way.now("sid-7", None) and under_way.now("sid-7", compaction) and under_way.now("sid-7", background)
    under_way.woke("sid-7")
    assert under_way.now("sid-7", None) and under_way.now("sid-7", compaction)
    assert not under_way.now("sid-7", background) and not under_way.now("sid-8", None)
    assert list(under_way.unlisted(set())) == ["sid-7"] and under_way.unlisted({"sid-7"}) == {}


async def test_a_session_stopped_to_be_compacted_during_the_wait_for_its_channel_is_not_restarted(channel_bridge):
    # The review of 2026-12-05 (ledger F340): a message found the session running and waited for
    # its channel, the compaction stopped the session meanwhile, and the message then restarted it
    # in place for its channel, a second stop and wake in the middle of the compaction.
    bridge = channel_bridge
    bridge["store"].record_started("sid-7", "desk", bridge["cwd"])
    bridge["held"].clear()
    (bridge["live"] / "7.json").write_text(json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8")
    async with reached(bridge["server"]) as app:
        async with Client(bridge["server"]) as c:
            sending = asyncio.ensure_future(c.call_tool("message_active_session", {"session": "desk", "message": "Hi"}))
            await asyncio.sleep(0.1)  # it found the session running and waits for its channel
            await call(app, "compact_after_turn", {}, tool_use_id="toolu_compact")
            refused = await sending
        bridge["held"].set()
    text = refused.content[0].text
    assert refused.is_error and "being compacted" in text and "within two minutes" in text
    assert [step for step in bridge["done"] if step[0] == "stop"] == [("stop", "sid-7")]  # the compaction's own


@pytest.mark.parametrize("listed", [False, True])
async def test_a_session_being_compacted_is_not_stopped(bridge, listed):
    # The review of 2026-12-05 (ledger F340): listed under the compaction's own process, which
    # Claude Code shows as a terminal session, it was stopped by closing that process, and the
    # bridge then woke the session anyway.
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        if listed:
            compaction_process(bridge)
        async with Client(bridge["server"]) as c:
            stopped = await c.call_tool("stop_active_session", {"name": "desk", "now": True})
        bridge["held"].set()
    assert stopped.structured_content["status"] == "compacting"
    assert [step[0] for step in bridge["done"] if step[0] in ("stop", "window")] == ["stop"]


@pytest.mark.parametrize("listed", [False, True])
async def test_a_wait_on_a_session_being_compacted_waits_until_it_runs_again(bridge, listed):
    # The review of 2026-12-05 (ledger F340): unlisted, the session was "not running"; listed under
    # the compaction's own process, the wait watched that process and said the session had ended.
    bridge["woken"].update({**bridge["entry"], "status": "idle"})
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        if listed:
            compaction_process(bridge)
        async with Client(bridge["server"]) as c:
            waiting = asyncio.ensure_future(c.call_tool("wait_for_session", {"session": "desk", "wait_seconds": 10}))
            await asyncio.sleep(0.3)
            assert not waiting.done()
            (bridge["live"] / "8.json").unlink(missing_ok=True)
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
        (bridge["live"] / "7.json").write_text(json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8")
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
    (bridge["live"] / "7.json").write_text(json.dumps({**bridge["entry"], "status": "idle"}), encoding="utf-8")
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
    # The second review of 2026-12-05 (ledger F340): the compaction's own process, listed as a
    # terminal session, could be told it runs in a window and lacks its claude.ai connectors.
    from claude_voice import compacting

    under_way = compacting.UnderWay()
    under_way.stopping("sid-7", "desk", "/work/app")
    other = {"sessionId": "sid-8", "kind": "bg"}
    assert under_way.running([{"sessionId": "sid-7", "kind": "terminal"}, other]) == [other]
    under_way.woke("sid-7")
    back = {"sessionId": "sid-7", "kind": "bg"}
    assert under_way.running([back, other]) == [back, other]


async def test_a_session_s_name_is_looked_up_among_running_and_compacting_sessions_together(bridge):
    # The second review of 2026-12-05 (ledger F340): looked up among the sessions being compacted
    # alone, a name that fits a running session too found the one being compacted, and a name the
    # session had before was not found at all.
    other = {**bridge["entry"], "pid": 9, "sessionId": "sid-9", "name": "Desk", "status": "idle"}
    (bridge["live"] / "9.json").write_text(json.dumps(other), encoding="utf-8")
    bridge["store"].rename("sid-7", "desk", "desk", ["old-desk"])
    async with reached(bridge["server"]) as app:
        await compaction_running(bridge, app)
        async with Client(bridge["server"]) as c:
            either = await c.call_tool("stop_active_session", {"name": "DESK", "now": True})
            by_old_name = await c.call_tool("stop_active_session", {"name": "old-desk", "now": True})
        bridge["held"].set()
    assert either.is_error and "Desk" in either.content[0].text
    assert by_old_name.structured_content["status"] == "compacting"
    assert [step for step in bridge["done"] if step[0] == "stop"] == [("stop", "sid-7")]  # the compaction's own


async def relay_follows(app):
    """A relay in the Claude app follows the session while it is busy: the handle it was given."""
    followed = outcome(await call(app, "follow_session", {"session": "desk"}))
    assert followed["status"] == "following"
    return {"handle": followed["handle"]}


def replied(bridge, text):
    """The session writes `text` as its reply, after the call that asked for the compaction."""
    folder = bridge["projects"] / transcripts.project_key_for_directory(bridge["cwd"])
    line = {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
    with (folder / "sid-7.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
