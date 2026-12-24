"""Starting a background Claude Code session that the voice can talk to at once."""

import json
import os
import time

import psutil
import pytest
from fakes import FakeClaude
from live_files import live_session, session_file, session_pid
from mcp.client import Client

from claude_voice import start_blocked
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


class Starter:
    """Stands in for `claude --bg`: records the call and registers the session like Claude Code does."""

    def __init__(self, live, register=True, copies=False, note=None, entry=None):
        self.live = live
        self.register = register
        self.copies = copies  # Claude Code couldn't continue the conversation in place
        self.note = note  # what Claude Code prints, e.g. a "note:" line
        self.entry = entry or {}  # more of the registry entry, e.g. a Remote Control link or a status
        self.calls = []
        self.options = []
        self.woken = []

    async def __call__(self, cwd, name, **how):
        self.calls.append((cwd, name))
        self.options.append(how)
        sid = how.get("resume") if how.get("resume") and not self.copies else f"sid-{name}"
        return self.registered(cwd, name, sid)

    async def wake(self, cwd, session_id):
        """Stands in for `claude --resume <id> --bg`: a woken session keeps the name it was saved with."""
        self.woken.append((cwd, session_id))
        return self.registered(cwd, "Prompt test", session_id)

    def registered(self, cwd, name, sid):
        if self.register:
            pid = session_pid(self.live, name)
            entry = {"pid": pid, "sessionId": sid, "cwd": cwd, "name": name, "kind": "bg", "status": "idle"}
            live_session(self.live, {**entry, **self.entry})
        return self.note


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "home"
    (root / "billing").mkdir(parents=True)
    live = tmp_path / "live"
    live.mkdir()
    return root, live


def bridge(tmp_path, world, starter):
    root, live = world
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=starter,
        start_seconds=1.0,
        find_program=lambda n: None,
    )


async def test_a_started_session_runs_in_the_background_and_is_listed_at_once(tmp_path, world):
    starter = Starter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (await c.call_tool("start_active_session", {"folder": "billing", "name": "invoices"})).structured_content
        listed = (await c.call_tool("list_active_sessions", {})).structured_content
    assert out["started_in"] == "background" and "note" not in out
    assert {k: out[k] for k in ("name", "claude_session_id", "folder", "status")} == {
        "name": "invoices",
        "claude_session_id": "sid-invoices",
        "folder": "billing",
        "status": "idle",
    }
    assert starter.calls == [(str(world[0] / "billing"), "invoices")]
    assert "invoices" in {r["name"] for r in listed["sessions"]}


async def test_without_a_name_one_is_made_from_the_folder_and_never_clashes(tmp_path, world):
    starter = Starter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        first = (await c.call_tool("start_active_session", {"folder": "billing"})).structured_content
        second = (await c.call_tool("start_active_session", {"folder": "billing"})).structured_content
    assert first["name"].startswith("billing-") and second["name"].startswith("billing-")
    assert second["name"] != first["name"]  # no name given: a new session each time


async def test_a_folder_outside_the_root_is_refused(tmp_path, world):
    async with Client(bridge(tmp_path, world, Starter(world[1]))) as c:
        bad = await c.call_tool("start_active_session", {"folder": "/etc"})
    assert bad.is_error and ": folder must be under " in bad.content[0].text


async def test_a_session_that_never_appears_is_reported_not_promised(tmp_path, world):
    async with Client(bridge(tmp_path, world, Starter(world[1], register=False))) as c:
        bad = await c.call_tool("start_active_session", {"folder": "billing", "name": "ghost"})
    assert bad.is_error and "hasn't listed it" in bad.content[0].text


async def test_a_session_started_without_a_model_runs_on_opus(tmp_path, world):
    # Claude Code's own default on the owner's account is Fable; the owner wants Opus.
    starter = Starter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        await c.call_tool("start_active_session", {"folder": "billing", "name": "plain"})
    assert starter.options[0]["model"] == "opus"


async def test_a_chosen_model_comes_with_a_note_that_it_is_only_checked_at_the_first_reply(tmp_path, world):
    async with Client(bridge(tmp_path, world, Starter(world[1]))) as c:
        deep = (await c.call_tool("start_active_session", {"folder": "billing", "model": "opus"})).structured_content
        plain = (await c.call_tool("start_active_session", {"folder": "billing"})).structured_content
    assert "first reply" in deep["note"]
    assert "note" not in plain


OLD = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"


async def no_background_sessions():
    return set()


def resuming(tmp_path, world, starter, grant=None, background_sessions=no_background_sessions, **options):
    from test_server import FakeConversations, conversation

    from claude_voice.session_modes import Grant

    root, live = world
    m = SessionManager(
        Store(tmp_path / "b.db"),
        project_root=root,
        client_factory=FakeClaude(),
        grant_for=lambda sid, cwd, new_mode: grant or Grant(new_mode),
    )
    convs = FakeConversations([conversation(OLD, str(root / "billing"), "Invoice export")])
    return build_server(
        m,
        conversations=convs,
        live_dir=live,
        start_background=starter,
        wake_background=starter.wake,
        start_seconds=1.0,
        background_sessions=background_sessions,
        **options,
    )


async def test_a_former_background_session_is_woken_in_place_with_its_saved_options(tmp_path, world):
    # Given any other flag, Claude Code would start a copy of it rather than continue it.
    async def known():
        return {OLD}

    starter = Starter(world[1], note="note: woke session 0f1e2d3c with its saved options (--name).")
    async with Client(resuming(tmp_path, world, starter, background_sessions=known)) as c:
        out = (await c.call_tool("attach_conversation", {"claude_session_id": OLD})).structured_content
    assert starter.woken == [(str(world[0] / "billing"), OLD)] and starter.options == []
    assert out["name"] == "Prompt test" and out["claude_session_id"] == OLD and "copied_from" not in out
    assert out["claude_code_note"].startswith("note: woke session")


def ran_in_a_window(projects, folder, entrypoint, *models, efforts=()):
    """A conversation Claude Code has no job record of, begun in a terminal or the desktop app, with a
    reply by each model, each at the effort of the same rank when one is given."""
    from claude_agent_sdk import project_key_for_directory

    path = projects / project_key_for_directory(str(folder)) / f"{OLD}.jsonl"
    path.parent.mkdir(parents=True)
    replies = [{"type": "assistant", "entrypoint": entrypoint, "message": {"model": m}} for m in models]
    for reply, effort in zip(replies, efforts, strict=False):
        reply["effort"] = effort
    entries = [{"type": "user", "entrypoint": entrypoint}, *replies]
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8", newline="")


@pytest.mark.parametrize("entrypoint", ["cli", "claude-desktop"])
async def test_a_conversation_resumed_from_a_window_keeps_the_family_it_last_ran_on(tmp_path, world, entrypoint):
    # Given no model, Claude Code resumes it on its default, so a model picked in the window was lost
    # (tried 2026-12-23 with Claude Code 2.1.347: a conversation held on Sonnet came back on Opus).
    ran_in_a_window(tmp_path / "projects", world[0] / "billing", entrypoint, "claude-opus-5-5", "claude-fable-5-2")
    starter = Starter(world[1])
    async with Client(resuming(tmp_path, world, starter, projects_dir=tmp_path / "projects")) as c:
        await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert starter.options[0]["model"] == "fable"
    assert bool(starter.options[0].get("fork_session")) is (entrypoint == "claude-desktop")


async def test_a_resume_goes_ahead_when_its_model_can_t_be_read(tmp_path, world, monkeypatch, caplog):
    from claude_voice import jobs

    def broken(transcript):
        raise RecursionError("a line nested too deep")

    monkeypatch.setattr(jobs, "last_ran_on", broken)
    starter = Starter(world[1])
    async with Client(resuming(tmp_path, world, starter, projects_dir=tmp_path / "projects")) as c:
        out = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not out.is_error and "model" not in starter.options[0]
    assert "its model couldn't be read" in caplog.text


async def test_a_window_conversation_that_names_no_model_is_resumed_on_claude_code_s_default(tmp_path, world, caplog):
    caplog.set_level("INFO", logger="claude_voice")
    ran_in_a_window(tmp_path / "projects", world[0] / "billing", "cli")
    starter = Starter(world[1])
    async with Client(resuming(tmp_path, world, starter, projects_dir=tmp_path / "projects")) as c:
        await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert "model" not in starter.options[0]
    assert "no reply found in its conversation" in caplog.text


@pytest.mark.parametrize("entrypoint", ["cli", "claude-desktop"])
async def test_a_conversation_resumed_from_a_window_keeps_the_effort_it_last_ran_at(tmp_path, world, entrypoint):
    # Given no effort, Claude Code resumes it at its default (tried 2026-12-23 with Claude Code
    # 2.1.347: a conversation run at low came back at medium).
    models = ("claude-opus-5-6", "claude-opus-5-6")
    ran_in_a_window(tmp_path / "projects", world[0] / "billing", entrypoint, *models, efforts=("high", "low"))
    starter = Starter(world[1])
    async with Client(resuming(tmp_path, world, starter, projects_dir=tmp_path / "projects")) as c:
        await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert starter.options[0]["effort"] == "low"


@pytest.mark.parametrize("written", [None, "extreme", 3])
async def test_an_effort_claude_code_doesn_t_know_is_left_out_of_a_resume(tmp_path, world, caplog, written):
    # Claude Code refuses to start on an effort it doesn't know, so the session wouldn't come back.
    caplog.set_level("INFO", logger="claude_voice")
    efforts = () if written is None else (written,)
    ran_in_a_window(tmp_path / "projects", world[0] / "billing", "cli", "claude-opus-5-6", efforts=efforts)
    starter = Starter(world[1])
    async with Client(resuming(tmp_path, world, starter, projects_dir=tmp_path / "projects")) as c:
        out = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not out.is_error and starter.options[0]["model"] == "opus" and not starter.options[0].get("effort")
    assert "that names its effort, so Claude Code picks one" in caplog.text


async def test_a_resume_is_refused_when_claude_code_s_listing_failed(tmp_path, world):
    # Taken for a conversation that never ran in the background, a former background session was
    # started with flags, and Claude Code then starts a copy of it.
    async def broken():
        raise RuntimeError("claude agents --json --all exited 1: daemon unavailable")

    starter = Starter(world[1])
    async with Client(resuming(tmp_path, world, starter, background_sessions=broken)) as c:
        out = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert out.is_error and starter.calls == [] and starter.woken == []
    assert "exited 1: daemon unavailable" in out.content[0].text and "wasn't resumed" in out.content[0].text


async def test_a_wake_is_refused_when_claude_code_s_listing_failed(tmp_path, world):
    # The wake lists the background sessions itself, to see whether one still runs unlisted. That
    # listing failing after the resume's own had worked, the answer gave no reason at all.
    async def known():
        return {OLD}

    async def broken():
        raise RuntimeError("claude agents --json --all exited 1: daemon unavailable")

    starter = Starter(world[1])
    srv = resuming(tmp_path, world, starter, background_sessions=known, background_jobs=broken)
    async with Client(srv) as c:
        out = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert out.is_error and starter.calls == [] and starter.woken == []
    assert "exited 1: daemon unavailable" in out.content[0].text and "wasn't resumed" in out.content[0].text


async def test_a_conversation_is_resumed_however_many_are_newer(tmp_path, world):
    """Only the newest 1,000 were looked through, so one list_claude_conversations found by name came
    back as "No Claude Code conversation with id"."""
    from test_server import FakeConversations, conversation

    billing = str(world[0] / "billing")
    newer = [conversation(f"{i:08d}-0000-4000-8000-000000000000", billing, f"Work {i}", i) for i in range(1000)]
    m = SessionManager(Store(tmp_path / "b.db"), project_root=world[0], client_factory=FakeClaude())
    starter = Starter(world[1])

    async def known():
        return {OLD}

    server = build_server(
        m,
        conversations=FakeConversations([*newer, conversation(OLD, billing, "Invoice export", 9999)]),
        live_dir=world[1],
        start_background=starter,
        wake_background=starter.wake,
        start_seconds=1.0,
        background_sessions=known,
    )
    async with Client(server) as c:
        out = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not out.is_error, out.content
    assert [sid for _, sid in starter.woken] == [OLD]


async def test_a_conversation_still_running_is_not_started_again(tmp_path, world):
    # Seen 2026-11-13: an archived session still ran in the background; waking it made Claude Code
    # start a copy under the same name, and messages to that name then reached neither.
    async def known():
        return {OLD}

    root, live = world
    live_session(
        live,
        {
            "pid": session_pid(live, "Old one"),
            "sessionId": OLD,
            "cwd": str(root / "billing"),
            "name": "Old one",
            "kind": "bg",
            "status": "idle",
        },
    )
    starter = Starter(live)
    async with Client(resuming(tmp_path, world, starter, background_sessions=known)) as c:
        out = (await c.call_tool("attach_conversation", {"claude_session_id": OLD})).structured_content
    assert starter.calls == []
    assert out["already_running"] is True and out["name"] == "Old one" and out["claude_session_id"] == OLD
    assert "copied_from" not in out


async def test_a_message_to_a_session_claude_code_closed_for_low_memory_resumes_it_first(tmp_path, world):
    # Seen 2026-11-13: Claude Code closed eight idle sessions to free memory; their conversations stay.
    async def known():
        return {OLD}

    delivered = []

    async def deliver(name, text):
        delivered.append(name)
        return {"delivered": True, "detail": ""}

    root, live = world
    log = tmp_path / "daemon.log"
    log.write_text(
        f"[2026-11-13T00:19:50.365Z] [bg] bg retire {OLD[:8]}: settled, idle 2h [low memory]\n",
        encoding="utf-8",
        newline="",
    )
    starter = Starter(live)
    server = resuming(tmp_path, world, starter, background_sessions=known, deliver=deliver, daemon_log=log)
    Store(tmp_path / "b.db").record_started(OLD, "Prompt test", str(root / "billing"))
    async with Client(server) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "Prompt test", "message": "Hi"})
        ).structured_content
    assert [sid for _, sid in starter.woken] == [OLD] and starter.options == []  # woken in place, not copied
    assert delivered == ["Prompt test"] and out["delivered"] is True
    assert "low memory" in out["resumed"]


async def test_a_session_not_running_is_found_by_its_name_the_way_a_running_one_is(tmp_path, world):
    # Seen 2026-11-14 (ledger F88): a session named "bridge stop keeps session listed", closed for low
    # memory, messaged by its name, got "No running
    # session"; its id resumed it. Said aloud, the capitals may differ too.
    async def known():
        return {OLD}

    delivered = []

    async def deliver(name, text):
        delivered.append(name)
        return {"delivered": True, "detail": ""}

    root, live = world
    log = tmp_path / "daemon.log"
    log.write_text(
        f"[2026-11-14T09:39:50.365Z] [bg] bg retire {OLD[:8]}: settled, idle 2h [low memory]\n",
        encoding="utf-8",
        newline="",
    )
    starter = Starter(live)
    jobs = tmp_path / "jobs"  # not this PC's own
    jobs.mkdir()
    server = resuming(
        tmp_path, world, starter, background_sessions=known, deliver=deliver, daemon_log=log, jobs_dir=jobs
    )
    Store(tmp_path / "b.db").record_started(OLD, "Prompt test", str(root / "billing"))
    async with Client(server) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "prompt test", "message": "Hi"})
        ).structured_content
    assert [sid for _, sid in starter.woken] == [OLD]
    assert len(delivered) == 1 and out["delivered"] is True and "low memory" in out["resumed"]


async def test_a_message_to_a_session_claude_code_closed_while_idle_resumes_it_too(tmp_path, world):
    # Seen 2026-11-14: Claude Code closes a Remote Control session 8 hours after it last worked,
    # memory or not, and the log line then has no "[low memory]".
    async def known():
        return {OLD}

    async def deliver(name, text):
        return {"delivered": True, "detail": ""}

    root, live = world
    log = tmp_path / "daemon.log"
    log.write_text(
        f"[2026-11-15T10:54:58.513Z] [bg] bg retire {OLD[:8]}: settled, idle 10h\n", encoding="utf-8", newline=""
    )
    starter = Starter(live)
    server = resuming(tmp_path, world, starter, background_sessions=known, deliver=deliver, daemon_log=log)
    Store(tmp_path / "b.db").record_started(OLD, "Prompt test", str(root / "billing"))
    async with Client(server) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "Prompt test", "message": "Hi"})
        ).structured_content
    assert [sid for _, sid in starter.woken] == [OLD]
    assert "closed by Claude Code while idle" in out["resumed"]


async def test_a_message_to_a_stopped_session_resumes_it_first(tmp_path, world):
    # Seen 2026-12-15 (ledger F426): stopped with stop_active_session, a session messaged through the
    # bridge got "not running", and only attach_conversation brought it back. A stop loses nothing
    # now that the bridge no longer parks (owner, 2026-12-15).
    async def known():
        return {OLD}

    delivered = []

    async def deliver(name, text):
        delivered.append(name)
        return {"delivered": True, "detail": ""}

    root, live = world
    log = tmp_path / "daemon.log"
    log.write_text(f"[2026-12-15T10:11:04.398Z] [bg] bg settled {OLD[:8]} (killed)\n", encoding="utf-8", newline="")
    starter = Starter(live)
    server = resuming(tmp_path, world, starter, background_sessions=known, deliver=deliver, daemon_log=log)
    Store(tmp_path / "b.db").record_started(OLD, "Prompt test", str(root / "billing"))
    async with Client(server) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "Prompt test", "message": "Hi"})
        ).structured_content
    assert [sid for _, sid in starter.woken] == [OLD] and starter.options == []
    assert delivered == ["Prompt test"] and out["delivered"] is True
    assert "it was stopped, so the bridge resumed it" in out["resumed"]


async def test_a_background_session_the_owner_started_is_known_from_its_job_record_too(tmp_path, world):
    # The owner started it, so the bridge has no record of it: Claude Code's job record names it.
    async def known():
        return {OLD}

    async def deliver(name, text):
        return {"delivered": True, "detail": ""}

    root, live = world
    log = tmp_path / "daemon.log"
    log.write_text(
        f"[2026-11-15T10:54:58.513Z] [bg] bg retire {OLD[:8]}: settled, idle 10h\n", encoding="utf-8", newline=""
    )
    jobs = tmp_path / "jobs"
    (jobs / OLD[:8]).mkdir(parents=True)
    record = {
        "sessionId": OLD,
        "name": "Owner's own",
        "cwd": str(root / "billing"),
        "updatedAt": "2026-11-15T01:00:00Z",
    }
    (jobs / OLD[:8] / "state.json").write_text(json.dumps(record), encoding="utf-8", newline="")
    starter = Starter(live)
    server = resuming(
        tmp_path, world, starter, background_sessions=known, deliver=deliver, daemon_log=log, jobs_dir=jobs
    )
    async with Client(server) as c:
        out = (
            await c.call_tool("message_active_session", {"session": "Owner's own", "message": "Hi"})
        ).structured_content
    assert [sid for _, sid in starter.woken] == [OLD]
    assert "closed by Claude Code while idle" in out["resumed"]


async def test_a_message_to_a_session_stopped_on_purpose_does_not_bring_it_back(tmp_path, world):
    async def known():
        return {OLD}

    root, live = world
    starter = Starter(live)
    server = resuming(tmp_path, world, starter, background_sessions=known, daemon_log=tmp_path / "none.log")
    Store(tmp_path / "b.db").record_started(OLD, "Prompt test", str(root / "billing"))
    async with Client(server) as c:
        out = await c.call_tool("message_active_session", {"session": "Prompt test", "message": "Hi"})
    assert out.is_error and starter.calls == []


async def test_what_claude_code_notes_at_the_start_comes_back(tmp_path, world):
    starter = Starter(world[1], note="Some banner\nnote: something to know\nbackgrounded")
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (await c.call_tool("start_active_session", {"folder": "billing", "name": "noted"})).structured_content
    async with Client(bridge(tmp_path, world, Starter(world[1]))) as c:
        plain = (await c.call_tool("start_active_session", {"folder": "billing", "name": "quiet"})).structured_content
    assert out["claude_code_note"] == "note: something to know"
    assert "claude_code_note" not in plain


async def test_an_old_conversation_resumes_as_a_background_session_with_its_own_permissions(tmp_path, world):
    from claude_voice.session_modes import Grant

    starter = Starter(world[1])
    grant = Grant("acceptEdits", (r"D:\work\shared",))
    async with Client(resuming(tmp_path, world, starter, grant)) as c:
        out = (await c.call_tool("attach_conversation", {"claude_session_id": OLD})).structured_content
        listed = (await c.call_tool("list_active_sessions", {})).structured_content
    assert starter.calls == [(str(world[0] / "billing"), "Invoice export")]
    assert starter.options[0]["resume"] == OLD
    assert starter.options[0]["permission_mode"] == "acceptEdits"
    assert starter.options[0]["add_dirs"] == (r"D:\work\shared",)
    assert out["claude_session_id"] == OLD and out["name"] == "Invoice export" and "copied_from" not in out
    assert "Invoice export" in {r["name"] for r in listed["sessions"]}


async def test_a_conversation_claude_code_could_not_continue_in_place_is_reported_as_a_copy(tmp_path, world):
    async with Client(resuming(tmp_path, world, Starter(world[1], copies=True))) as c:
        out = (await c.call_tool("attach_conversation", {"claude_session_id": OLD})).structured_content
    assert out["copied_from"] == OLD and out["claude_session_id"] == "sid-Invoice export"


class SlowWaker(Starter):
    """Stands in for `claude --resume <id> --bg` on a long conversation: Claude Code's daemon logs
    the spawn at once, but the session is listed only after the bridge's wait."""

    def __init__(self, live, daemon_log):
        super().__init__(live, register=False)
        self.daemon_log = daemon_log

    async def wake(self, cwd, session_id):
        from claude_voice import jobs

        self.woken.append((cwd, session_id))
        with self.daemon_log.open("a", encoding="utf-8", newline="") as f:
            f.write(f"[{jobs.stamp()}] [bg] bg spawned {session_id[:8]} (fleet)\n")


async def test_a_resumed_session_slow_to_be_listed_is_answered_as_starting(tmp_path, world):
    # Seen 2026-11-30 (F285): a conversation closed three days earlier was listed 20 to 25 s after
    # its wake, past the wait, and the tool answered with a failure the next listing contradicted.
    async def known():
        return {OLD}

    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")
    waker = SlowWaker(world[1], log)
    async with Client(resuming(tmp_path, world, waker, background_sessions=known, daemon_log=log)) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not res.is_error, res.content[0].text
    out = res.structured_content
    assert out["status"] == "starting" and out["claude_session_id"] == OLD
    assert "list_active_sessions" in out["note"]


async def test_a_session_still_starting_is_not_woken_again(tmp_path, world):
    # Waking it a second time while Claude Code is still bringing it up could start a second copy.
    async def known():
        return {OLD}

    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")
    waker = SlowWaker(world[1], log)
    async with Client(resuming(tmp_path, world, waker, background_sessions=known, daemon_log=log)) as c:
        await c.call_tool("attach_conversation", {"claude_session_id": OLD})
        again = (await c.call_tool("attach_conversation", {"claude_session_id": OLD})).structured_content
    assert len(waker.woken) == 1
    assert again["status"] == "starting" and again["claude_session_id"] == OLD


async def test_a_resume_that_starts_a_new_session_instead_is_stopped_and_said(tmp_path, world):
    # A wake that comes too soon after a stop makes Claude Code start a new, empty session (F271).
    # Answered "starting" under the old id, it would leave that stray running and the old one down.
    async def known():
        return {OLD}

    class StrayWaker(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            return "Started in the background.\nclaude attach deadbeef\n"

    stopped = []

    async def stop(session_id):
        stopped.append(session_id)

    waker = StrayWaker(world[1], register=False)
    srv = resuming(tmp_path, world, waker, background_sessions=known, stop_background=stop)
    async with Client(srv) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert res.is_error and "deadbeef" in res.content[0].text
    assert stopped == ["deadbeef"]


async def test_a_copy_the_bridge_couldn_t_stop_is_said_with_its_id(tmp_path, world):
    # Only the failed stop was said ("claude stop exited 1"): not that a copy exists, nor its id,
    # while the copy still ran.
    async def known():
        return {OLD}

    class StrayWaker(Starter):
        async def wake(self, cwd, session_id):
            self.woken.append((cwd, session_id))
            return "Started in the background.\nclaude attach deadbeef\n"

    async def stop(session_id):
        raise RuntimeError("claude stop exited 1")

    waker = StrayWaker(world[1], register=False)
    srv = resuming(tmp_path, world, waker, background_sessions=known, stop_background=stop)
    async with Client(srv) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    said = res.content[0].text
    assert res.is_error and "an id that starts with deadbeef" in said and "claude stop exited 1" in said
    assert "couldn't stop" in said and "stop_active_session" in said


async def test_a_new_session_slow_to_be_listed_may_have_failed(tmp_path, world):
    # A brand-new session has no long conversation to load, so a start Claude Code doesn't list
    # in time may as well have failed.
    async with Client(bridge(tmp_path, world, Starter(world[1], register=False))) as c:
        bad = await c.call_tool("start_active_session", {"folder": "billing", "name": "ghost"})
    assert bad.is_error and "may have failed" in bad.content[0].text


async def test_a_wake_claude_code_never_started_is_not_answered_as_starting(tmp_path, world):
    # The wake returned, but Claude Code's daemon logged no start: told it is starting, the agent
    # would wait for a session that never comes.
    async def known():
        return {OLD}

    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")
    waker = Starter(world[1], register=False)  # wakes nothing and logs nothing
    async with Client(resuming(tmp_path, world, waker, background_sessions=known, daemon_log=log)) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert res.is_error and "no start" in res.content[0].text


async def test_a_message_to_a_closed_session_slow_to_come_back_says_it_was_not_sent(tmp_path, world):
    # The relay was sending a message, not starting anything, so it must hear the message is lost.
    async def known():
        return {OLD}

    delivered = []

    async def deliver(name, text):
        delivered.append(name)
        return {"delivered": True, "detail": ""}

    root, live = world
    log = tmp_path / "daemon.log"
    log.write_text(
        f"[2026-11-13T00:19:50.365Z] [bg] bg retire {OLD[:8]}: settled, idle 2h [low memory]\n",
        encoding="utf-8",
        newline="",
    )
    waker = SlowWaker(live, log)
    server = resuming(tmp_path, world, waker, background_sessions=known, deliver=deliver, daemon_log=log)
    Store(tmp_path / "b.db").record_started(OLD, "Prompt test", str(root / "billing"))
    async with Client(server) as c:
        res = await c.call_tool("message_active_session", {"session": "Prompt test", "message": "Hi"})
    assert res.is_error and "wasn't sent" in res.content[0].text and delivered == []


class AskingWaker(Starter):
    """Stands in for `claude --resume <id> --bg` on a session whose last turn asked its owner a
    question: Claude Code's job record shows it blocked with that question as what it needs, before
    the wake and after, and rewritten at the wake. The session is listed a moment later. With
    `prompt`, the wake instead stops at a new Claude Code prompt and is never listed. With
    `at_rest`, the wake writes Claude Code's own words for a session waiting for its next message
    as what it needs, as it does for a record a shutdown left blocked."""

    def __init__(self, live, jobs, cwd, question, prompt=None, spawn_log=None, at_rest=False):
        super().__init__(live)
        self.jobs, self.question, self.prompt, self.cwd = jobs, question, prompt, cwd
        self.at_rest = at_rest
        self.spawn_log = spawn_log  # Claude Code's daemon log, to which the wake adds its spawn line
        self.record = jobs / OLD[:8] / "state.json"
        self.record.parent.mkdir(parents=True)
        self.write(question)

    def write(self, needs, cwd=None):
        record = {"state": "blocked", "needs": needs, "sessionId": OLD, "daemonShort": OLD[:8]}
        self.record.write_text(json.dumps({**record, "cwd": cwd or self.cwd}), encoding="utf-8", newline="")

    async def wake(self, cwd, session_id):
        import asyncio

        from claude_voice import jobs

        self.woken.append((cwd, session_id))
        if self.spawn_log:
            with self.spawn_log.open("a", encoding="utf-8", newline="") as f:
                f.write(f"[{jobs.stamp()}] [bg] bg spawned {session_id[:8]} (fleet)\n")
        # the daemon rewrites the record at the wake
        self.write(start_blocked.AWAITS_MESSAGE if self.at_rest else self.prompt or self.question, cwd)
        if not self.prompt:  # listed a moment after the record is rewritten, once the wake returned
            asyncio.get_running_loop().call_later(0.6, self.registered, cwd, "Prompt test", session_id)


QUESTION = "OK on F287 with no rule change for the bridge fix?"
PROMPT = "approve 1 new project MCP server (vam) — attach to respond"


def asking(tmp_path, world, prompt=None, question=QUESTION, spawn_log=None, at_rest=False, **options):
    async def known():
        return {OLD}

    root, _ = world
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    waker = AskingWaker(world[1], jobs, str((root / "billing").resolve()), question, prompt, spawn_log, at_rest)
    return waker, resuming(tmp_path, world, waker, background_sessions=known, jobs_dir=jobs, **options)


async def test_a_question_the_session_asked_before_its_start_is_not_taken_for_a_start_prompt(tmp_path, world):
    # Seen 5 times on 2026-11-30 and 2026-12-01 (F289): sessions Claude Code retired while they
    # waited on the owner were resumed fine, but the bridge quoted their own last question as a
    # Claude Code prompt and answered with an error.
    waker, server = asking(tmp_path, world)
    async with Client(server) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not res.is_error, res.content[0].text
    assert res.structured_content["claude_session_id"] == OLD and res.structured_content["status"] == "idle"


async def test_a_session_a_shutdown_left_blocked_is_listed_after_its_wake_not_refused(tmp_path, world):
    # Seen 2026-12-23 (ledger F541): after a boot, the record of the session that coordinates the
    # others said "blocked" with no need. Claude Code woke it and wrote "send a prompt to start" as
    # its need before listing it, and the bridge answered that it waited at a prompt.
    waker, server = asking(tmp_path, world, question="", at_rest=True)
    async with Client(server) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not res.is_error, res.content[0].text
    assert res.structured_content["claude_session_id"] == OLD and res.structured_content["status"] == "idle"


async def test_a_message_to_a_closed_session_that_had_asked_a_question_is_delivered(tmp_path, world):
    # The same false prompt on message_active_session lost the message (F289).
    delivered = []

    async def deliver(name, text):
        delivered.append(name)
        return {"delivered": True, "detail": ""}

    root, _ = world
    log = tmp_path / "daemon.log"
    log.write_text(
        f"[2026-12-01T13:14:00.000Z] [bg] bg retire {OLD[:8]}: idle-prompt, idle 15h\n", encoding="utf-8", newline=""
    )
    waker, server = asking(tmp_path, world, deliver=deliver, daemon_log=log)
    Store(tmp_path / "b.db").record_started(OLD, "Prompt test", str(root / "billing"))
    async with Client(server) as c:
        res = await c.call_tool("message_active_session", {"session": "Prompt test", "message": "Hi"})
    assert not res.is_error, res.content[0].text
    assert delivered == ["Prompt test"] and res.structured_content["delivered"] is True


async def test_a_resume_that_stops_at_a_new_prompt_still_reports_it(tmp_path, world):
    # A new server in the folder's .mcp.json stops a resumed session at an approval prompt
    # (2026-11-29): that need is new at this start, so it is still reported at once.
    waker, server = asking(tmp_path, world, prompt=PROMPT)
    async with Client(server) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert res.is_error and PROMPT in res.content[0].text


async def test_a_start_still_waiting_on_the_need_it_had_before_names_it(tmp_path, world):
    # Woken again while still at the same prompt (a folder's unapproved .mcp.json server), the
    # session shows no new need. Answered only "starting", the caller would retry for ever, each
    # try leaving one more process waiting (2026-11-29), and never hear of the prompt.
    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")
    waker, server = asking(tmp_path, world, prompt=PROMPT, question=PROMPT, spawn_log=log, daemon_log=log)
    async with Client(server) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not res.is_error, res.content[0].text
    out = res.structured_content
    assert out["status"] == "starting" and PROMPT in out["note"] and f"claude attach {OLD[:8]}" in out["note"]


async def test_a_session_still_starting_names_what_its_job_record_says_it_waits_on(tmp_path, world):
    # Attached again while it waits at a prompt from the first attach, it was answered as coming
    # up, which it never does until the owner answers, and the prompt went unnamed (the review
    # of 2026-12-05).
    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")
    waker, server = asking(tmp_path, world, prompt=PROMPT, spawn_log=log, daemon_log=log)
    async with Client(server) as c:
        first = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
        again = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert first.is_error and PROMPT in first.content[0].text
    assert not again.is_error, again.content[0].text
    out = again.structured_content
    assert len(waker.woken) == 1
    assert out["status"] == "starting" and PROMPT in out["note"] and f"claude attach {OLD[:8]}" in out["note"]


async def test_a_session_whose_process_still_runs_unlisted_is_not_woken_again(tmp_path, world):
    # Stopped at a prompt more than two minutes ago, its process still waits there: each wake left
    # one more process waiting (2026-11-29; the review of 2026-12-05).
    log = tmp_path / "daemon.log"
    log.write_text(f"[2026-12-05T08:00:00.000Z] [bg] bg spawned {OLD[:8]} (fleet)\n", encoding="utf-8", newline="")

    async def waiting_job():
        return [job(state="blocked", startedAt=psutil.Process().create_time() * 1000, cwd=str(world[0] / "billing"))]

    waker, server = asking(tmp_path, world, prompt=PROMPT, question=PROMPT, daemon_log=log, background_jobs=waiting_job)
    async with Client(server) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not res.is_error, res.content[0].text
    assert waker.woken == []
    out = res.structured_content
    assert out["status"] == "starting" and PROMPT in out["note"]


def job(**fields):
    """Claude Code's job record of session OLD, with this test process's pid as its own."""
    return {"sessionId": OLD, "pid": os.getpid(), **fields}


async def test_a_pid_another_process_took_since_is_not_the_session_s(tmp_path, world):
    # The job record keeps a pid after a crash; once the system gave it to another process, the
    # session was answered as starting for good, never woken (the second review of 2026-12-05).
    async def stale_job():
        return [job(state="failed", startedAt=(psutil.Process().create_time() + 3600) * 1000)]

    waker, server = asking(tmp_path, world, background_jobs=stale_job)
    async with Client(server) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not res.is_error, res.content[0].text
    assert len(waker.woken) == 1 and res.structured_content["status"] == "idle"


async def test_a_session_whose_process_runs_unlisted_past_its_start_says_so(tmp_path, world, monkeypatch):
    # Hung after its start, unlisted and waiting on nothing: answered as starting, it would be for
    # good, where a wake used to follow (the second review of 2026-12-05).
    from claude_voice import procs

    monkeypatch.setattr(procs, "alive_as", lambda pid, started, marker: True)

    async def hung_job():
        return [job(state="working", startedAt=(time.time() - 600) * 1000)]

    waker, server = asking(tmp_path, world, background_jobs=hung_job)
    waker.record.write_text(json.dumps({"state": "working", "sessionId": OLD}), encoding="utf-8", newline="")
    async with Client(server) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    said = res.content[0].text
    assert res.is_error and waker.woken == []
    assert f"process {os.getpid()}" in said and "Tell the owner" in said


async def test_a_job_record_without_its_start_is_not_taken_for_a_stuck_process(tmp_path, world, monkeypatch):
    # With no startedAt, any process carrying the session id looked two minutes old at once, so
    # one that had just started was reported stuck (the third review of 2026-12-05).
    from claude_voice import procs

    monkeypatch.setattr(procs, "alive_as", lambda pid, started, marker: True)

    async def fresh_job():
        return [job(state="working")]

    waker, server = asking(tmp_path, world, background_jobs=fresh_job)
    waker.record.write_text(json.dumps({"state": "working", "sessionId": OLD}), encoding="utf-8", newline="")
    async with Client(server) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not res.is_error, res.content[0].text
    assert waker.woken == [] and res.structured_content["status"] == "starting"


async def test_a_job_record_unreadable_before_the_start_is_not_taken_for_a_start_prompt(tmp_path, world):
    # Half written, or held by another process, the record gave no need before the start, and the
    # session's own question read after the wake would count as a new one (F289's error again).
    waker, server = asking(tmp_path, world)
    waker.record.write_text('{"state": "blocked", "needs": "OK on', encoding="utf-8", newline="")
    async with Client(server) as c:
        res = await c.call_tool("attach_conversation", {"claude_session_id": OLD})
    assert not res.is_error, res.content[0].text
    assert res.structured_content["status"] == "idle"


async def test_a_message_whose_session_could_not_be_resumed_says_it_was_not_sent(tmp_path, world):
    # Its session stopped at a start prompt: the sender must not take the message for delivered.
    delivered = []

    async def deliver(name, text):
        delivered.append(name)
        return {"delivered": True, "detail": ""}

    root, _ = world
    log = tmp_path / "daemon.log"
    log.write_text(
        f"[2026-12-01T13:14:00.000Z] [bg] bg retire {OLD[:8]}: idle-prompt, idle 15h\n", encoding="utf-8", newline=""
    )
    waker, server = asking(tmp_path, world, prompt=PROMPT, deliver=deliver, daemon_log=log)
    Store(tmp_path / "b.db").record_started(OLD, "Prompt test", str(root / "billing"))
    async with Client(server) as c:
        res = await c.call_tool("message_active_session", {"session": "Prompt test", "message": "Hi"})
    text = res.content[0].text
    assert res.is_error and PROMPT in text and "wasn't sent" in text and delivered == []


async def test_a_resumed_session_can_be_stopped_like_one_the_bridge_started(tmp_path, world):
    stopper = Stopper(world[1])
    root, live = world
    from test_server import FakeConversations, conversation

    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    convs = FakeConversations([conversation(OLD, str(root / "billing"), "Invoice export")])
    srv = build_server(
        m,
        conversations=convs,
        live_dir=live,
        start_background=Starter(live),
        stop_background=stopper,
        start_seconds=1.0,
    )
    async with Client(srv) as c:
        await c.call_tool("attach_conversation", {"claude_session_id": OLD})
        out = (await c.call_tool("stop_active_session", {"name": "Invoice export"})).structured_content
    assert out["status"] == "stopped" and stopper.calls == [OLD]


class Stopper:
    """Stands in for `claude stop`: records the call and removes the session's registry entry."""

    def __init__(self, live):
        self.live = live
        self.calls = []

    async def __call__(self, session_id):
        self.calls.append(session_id)
        for f in self.live.glob("*.json"):
            if json.loads(f.read_text(encoding="utf-8")).get("sessionId") == session_id:
                f.unlink()


def bridge_with_stop(tmp_path, world, starter, stopper, windows=None, transcript=None):
    root, live = world
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    return build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=starter,
        find_program=lambda name: None,  # no terminal here: sessions start in the background
        stop_background=stopper,
        stop_window=windows or Windows(live),  # never the real one: it would end this test's process
        start_seconds=1.0,
        read_transcript=(lambda sid, cwd: transcript) if transcript is not None else None,
    )


async def test_a_session_the_bridge_started_can_be_stopped_and_is_gone_after(tmp_path, world):
    stopper = Stopper(world[1])
    async with Client(bridge_with_stop(tmp_path, world, Starter(world[1]), stopper)) as c:
        await c.call_tool("start_active_session", {"folder": "billing", "name": "invoices"})
        out = (await c.call_tool("stop_active_session", {"name": "invoices"})).structured_content
        listed = (await c.call_tool("list_active_sessions", {})).structured_content
        again = (await c.call_tool("stop_active_session", {"name": "invoices"})).structured_content
    assert out == {"name": "invoices", "status": "stopped"}
    assert stopper.calls == ["sid-invoices"]
    assert "invoices" not in {r["name"] for r in listed["sessions"]}
    assert again["status"] == "not_running"


REMOTE = {"bridgeSessionId": "session_017invoices"}  # Claude Code's registry names the session's Remote Control link


async def test_an_idle_session_on_remote_control_is_stopped_at_once(tmp_path, world):
    # Parked, it stayed running for up to 8 hours so the Claude app kept it listed; the owner gave
    # that up, and a message through the bridge resumes it (ADR-CV-112).
    stopper = Stopper(world[1])
    async with Client(bridge_with_stop(tmp_path, world, Starter(world[1], entry=REMOTE), stopper)) as c:
        await c.call_tool("start_active_session", {"folder": "billing", "name": "invoices"})
        out = (await c.call_tool("stop_active_session", {"name": "invoices"})).structured_content
        listed = (await c.call_tool("list_active_sessions", {})).structured_content
    assert out == {"name": "invoices", "status": "stopped"} and stopper.calls == ["sid-invoices"]
    assert "sid-invoices" not in {r["claude_session_id"] for r in listed["sessions"]}


def owners_session(live, cwd, name, sid, **extra):
    """A session the owner opened themselves: in the registry, never in the bridge's record of starts."""
    entry = {"pid": session_pid(live, name), "sessionId": sid, "cwd": str(cwd), "name": name, "status": "idle", **extra}
    live_session(live, entry)


async def test_any_session_in_a_folder_open_to_the_bridge_can_be_stopped_the_owner_s_own_too(tmp_path, world):
    root, live = world
    owners_session(live, root / "billing", "my-terminal", "sid-term", kind="interactive", entrypoint="cli")
    owners_session(live, root / "billing", "my-background", "sid-bg", kind="bg")
    stopper, windows = Stopper(live), Windows(live)
    async with Client(bridge_with_stop(tmp_path, world, Starter(live), stopper, windows)) as c:
        bg = (await c.call_tool("stop_active_session", {"name": "my-background"})).structured_content
        term = (await c.call_tool("stop_active_session", {"name": "my-terminal"})).structured_content
    assert term == {"name": "my-terminal", "status": "stopped"} and windows.closed == [session_pid(live, "my-terminal")]
    assert bg == {"name": "my-background", "status": "stopped"} and stopper.calls == ["sid-bg"]


async def test_a_session_in_a_folder_not_open_to_the_bridge_is_not_stopped(tmp_path, world):
    root, live = world
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    owners_session(live, outside, "private", "sid-private", kind="bg")
    stopper, windows = Stopper(live), Windows(live)
    async with Client(bridge_with_stop(tmp_path, world, Starter(live), stopper, windows)) as c:
        out = (await c.call_tool("stop_active_session", {"name": "private"})).structured_content
    assert out == {"name": "private", "status": "folder_not_open"}
    assert stopper.calls == [] and windows.closed == []
    assert session_file(live, "private").exists()


async def test_only_a_terminal_or_background_session_is_stopped(tmp_path, world):
    # A program's own session through Claude Code's SDK: ending its process would break that program.
    root, live = world
    owners_session(live, root / "billing", "sdk-agent", "sid-sdk", kind="interactive", entrypoint="sdk-py")
    stopper, windows = Stopper(live), Windows(live)
    async with Client(bridge_with_stop(tmp_path, world, Starter(live), stopper, windows)) as c:
        out = (await c.call_tool("stop_active_session", {"name": "sdk-agent"})).structured_content
    assert out["status"] == "not_stoppable" and "SDK" in out["why"]
    assert stopper.calls == [] and windows.closed == []


async def test_the_record_of_started_sessions_survives_a_restart_of_the_bridge(tmp_path, world):
    stopper = Stopper(world[1])
    async with Client(bridge_with_stop(tmp_path, world, Starter(world[1]), stopper)) as c:
        await c.call_tool("start_active_session", {"folder": "billing", "name": "invoices"})
    async with Client(bridge_with_stop(tmp_path, world, Starter(world[1]), stopper)) as c:  # same database
        out = (await c.call_tool("stop_active_session", {"name": "invoices"})).structured_content
    assert out["status"] == "stopped"


class ModelStarter(Starter):
    async def __call__(self, cwd, name, model=None, effort=None, **how):
        self.models = (model, effort)
        await super().__call__(cwd, name)


async def test_a_session_can_be_started_on_a_chosen_model_and_effort(tmp_path, world):
    starter = ModelStarter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (
            await c.call_tool("start_active_session", {"folder": "billing", "model": "opus", "effort": "high"})
        ).structured_content
        plain = (await c.call_tool("start_active_session", {"folder": "billing"})).structured_content
    assert starter.models == ("opus", None)  # the second start: Opus, as this fork chose, and Claude Code's effort
    assert "first reply" in out["note"] and "first reply" not in plain.get("note", "")


class ChromeStarter(Starter):
    async def __call__(self, cwd, name, chrome=None, **how):
        self.chrome = chrome
        await super().__call__(cwd, name)


async def test_a_session_can_be_started_with_the_chrome_tools(tmp_path, world):
    """A browser job (logging in to sites in the owner's Chrome) needs Claude in Chrome (F54)."""
    starter = ChromeStarter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        await c.call_tool("start_active_session", {"folder": "billing", "chrome": True})
        with_chrome = starter.chrome
        await c.call_tool("start_active_session", {"folder": "billing"})
    assert with_chrome is True and starter.chrome is None  # left out, Claude Code's own setting decides


def test_the_background_start_turns_chrome_on_when_asked():
    from claude_voice.transcripts import background_command

    assert "--chrome" in background_command("claude", "x", chrome=True)
    assert "--chrome" not in background_command("claude", "x")


@pytest.mark.parametrize(("field", "value"), [("model", "opus; rm -rf /"), ("model", ""), ("effort", "extreme")])
async def test_only_a_well_formed_model_name_and_a_known_effort_reach_claude_code(tmp_path, world, field, value):
    starter = ModelStarter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        bad = await c.call_tool("start_active_session", {"folder": "billing", field: value})
    assert bad.is_error and starter.calls == []


def test_the_background_start_passes_model_and_effort_to_claude_code():
    from claude_voice import transcripts
    from claude_voice.transcripts import background_command

    direct = ["--settings", json.dumps(transcripts.BRIDGE_SETTINGS)]
    assert background_command("claude", "x") == ["claude", "--bg", "--name", "x", *direct]
    assert background_command("claude", "x", model="opus", effort="max") == [
        "claude",
        "--bg",
        "--name",
        "x",
        "--model",
        "opus",
        "--effort",
        "max",
        *direct,
    ]


def test_a_role_set_to_dont_ask_is_started_with_that_mode():
    from claude_voice.transcripts import background_command

    command = background_command("claude", "x", permission_mode="dontAsk")
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert "--permission-mode" not in background_command("claude", "x")


async def test_starting_the_same_session_twice_gives_back_the_one_already_running(tmp_path, world):
    """A retry after an answer lost on the way must not open a second window."""
    starter = Starter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        first = (
            await c.call_tool("start_active_session", {"folder": "billing", "name": "invoices"})
        ).structured_content
        again = (
            await c.call_tool("start_active_session", {"folder": "billing", "name": "invoices"})
        ).structured_content
    assert len(starter.calls) == 1
    assert again["claude_session_id"] == first["claude_session_id"] and again["already_running"] is True


async def test_a_retried_start_with_a_long_name_opens_no_second_session(tmp_path, world):
    """The session runs under the name cut to 59 characters, which the whole name was compared with."""
    starter = Starter(world[1])
    asked = {"folder": "billing", "name": "Cleanup of the billing rules and of everything they name here"}
    async with Client(bridge(tmp_path, world, starter)) as c:
        await c.call_tool("start_active_session", asked)
        again = (await c.call_tool("start_active_session", asked)).structured_content
    assert len(asked["name"]) > 59 and len(starter.calls) == 1 and again["already_running"] is True
    assert "cut to 59 characters" in again["note"]


class Windows:
    """Stands in for closing a terminal window: records the process and removes its registry entry."""

    def __init__(self, live):
        self.live, self.closed = live, []

    def __call__(self, pid):
        self.closed.append(pid)
        for f in self.live.glob("*.json"):
            if json.loads(f.read_text(encoding="utf-8")).get("pid") == pid:
                f.unlink()


async def test_a_window_the_bridge_opened_can_be_stopped_by_the_bridge(tmp_path, world):
    root, live = world

    async def in_a_window(cwd, name, **how):
        record = {"pid": session_pid(live, name), "sessionId": f"sid-{name}", "cwd": cwd, "name": name}
        live_session(live, {**record, "kind": "interactive"})

    windows, stopper = Windows(live), Stopper(live)
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=in_a_window,
        stop_background=stopper,
        stop_window=windows,
        start_seconds=1.0,
        find_program=lambda n: None,
    )
    async with Client(server) as c:
        await c.call_tool("start_active_session", {"folder": "billing", "name": "inv"})
        out = (await c.call_tool("stop_active_session", {"name": "inv"})).structured_content
    assert out["status"] == "stopped" and windows.closed == [session_pid(live, "inv")] and stopper.calls == []


async def test_a_new_folder_is_made_only_when_asked(tmp_path, world):
    root, live = world
    starter = Starter(live)
    async with Client(bridge(tmp_path, world, starter)) as c:
        refused = await c.call_tool("start_active_session", {"folder": "utgifter", "name": "u"})
        made = (
            await c.call_tool("start_active_session", {"folder": "utgifter", "name": "u", "create_folder": True})
        ).structured_content
    assert refused.is_error  # not made by default
    assert (root / "utgifter").is_dir() and made["folder_created"] is True and made["folder"] == "utgifter"


@pytest.mark.parametrize("name", ["../escape", "a/b", "/etc", "..", ".hidden", "x" * 80, "with space"])
async def test_a_new_folder_must_be_a_simple_name_under_the_root(tmp_path, world, name):
    root, live = world
    async with Client(bridge(tmp_path, world, Starter(live))) as c:
        out = await c.call_tool("start_active_session", {"folder": name, "create_folder": True})
    assert out.is_error and "simple name" in out.content[0].text
    assert sorted(p.name for p in root.iterdir()) == ["billing"]


async def test_an_existing_folder_is_used_as_it_is_and_nothing_is_made(tmp_path, world):
    root, live = world
    (root / "billing" / "keep.txt").write_text("mine", encoding="utf-8", newline="")
    async with Client(bridge(tmp_path, world, Starter(live))) as c:
        out = (
            await c.call_tool("start_active_session", {"folder": "billing", "name": "b", "create_folder": True})
        ).structured_content
    assert out["folder_created"] is False and (root / "billing" / "keep.txt").read_text(encoding="utf-8") == "mine"


def test_trusting_a_folder_marks_only_that_folder_and_keeps_every_other_setting(tmp_path):
    from claude_voice import transcripts

    config = tmp_path / ".claude.json"
    config.write_text(
        json.dumps({"theme": "dark", "projects": {"/old": {"hasTrustDialogAccepted": False, "x": 1}}}),
        encoding="utf-8",
        newline="",
    )
    transcripts.trust_folder(tmp_path / "new", config)
    after = json.loads(config.read_text(encoding="utf-8"))
    assert after["theme"] == "dark" and after["projects"]["/old"] == {"hasTrustDialogAccepted": False, "x": 1}
    assert after["projects"][(tmp_path / "new").as_posix()]["hasTrustDialogAccepted"] is True


def test_a_folder_is_trusted_under_the_name_claude_code_looks_it_up_by(tmp_path):
    """Claude Code keys a Windows folder with forward slashes; a backslashed key goes unread."""
    from pathlib import PureWindowsPath

    from claude_voice import transcripts

    config = tmp_path / ".claude.json"
    config.write_text(json.dumps({"projects": {}}), encoding="utf-8", newline="")
    transcripts.trust_folder(PureWindowsPath(r"D:\work\new"), config)  # type: ignore[arg-type]
    assert list(json.loads(config.read_text(encoding="utf-8"))["projects"]) == ["D:/work/new"]


async def test_only_a_folder_the_bridge_just_made_is_trusted_for_claude_code(tmp_path, world):
    root, live = world
    trusted = []
    m = SessionManager(Store(tmp_path / "b.db"), project_root=root, client_factory=FakeClaude())
    server = build_server(
        m,
        conversations=lambda **k: [],
        live_dir=live,
        start_background=Starter(live),
        start_seconds=1.0,
        find_program=lambda n: None,
        trust_folder=trusted.append,
    )
    async with Client(server) as c:
        await c.call_tool("start_active_session", {"folder": "utgifter", "name": "u", "create_folder": True})
        await c.call_tool("start_active_session", {"folder": "billing", "name": "b", "create_folder": True})
    assert trusted == [root / "utgifter"]  # an existing folder is never trusted on its own


async def test_a_session_that_started_without_its_claude_ai_connectors_is_restarted_in_place(tmp_path, world):
    # Seen 2026-11-13: a session respawned as the PC woke had none of its claude.ai connectors (ledger Q104).
    import asyncio

    from test_connectors import EARLIER, WAKE, at, full_start, log

    root, live = world
    cwd = str(root / "billing")
    started = int(at(WAKE) * 1000) - 600
    entry = {"pid": session_pid(live, "Prompt test"), "sessionId": OLD, "cwd": cwd, "name": "Prompt test", "kind": "bg"}
    live_session(live, {**entry, "status": "idle", "startedAt": started})
    logs = tmp_path / "cache"
    full_start(logs, EARLIER, sid=OLD, cwd=cwd)
    log(logs, "plugin-relay-channel-claude-voice", WAKE, sid=OLD, cwd=cwd)
    stopped = []

    async def stop(sid):
        stopped.append(sid)
        session_file(live, "Prompt test").unlink()

    async def up():
        return True

    starter = Starter(live)
    Store(tmp_path / "b.db").record_started(OLD, "Prompt test", cwd)
    server = resuming(
        tmp_path,
        world,
        starter,
        stop_background=stop,
        connector_logs=logs,
        connectors_reachable=up,
        watch_interval=0.05,
    )
    async with Client(server):
        for _ in range(100):
            if starter.calls:
                break
            await asyncio.sleep(0.05)
    assert stopped == [OLD]
    assert [sid for _, sid in starter.woken] == [
        OLD
    ] and starter.options == []  # resumed in place, its conversation kept


async def test_a_name_already_taken_elsewhere_gets_a_suffix_rather_than_a_clash(tmp_path, world):
    root, live = world
    (root / "other").mkdir()
    record = {"pid": session_pid(live, "busy"), "sessionId": "sid-old", "cwd": str(root / "other")}
    live_session(live, {**record, "name": "invoices", "status": "idle"})
    starter = Starter(live)
    asked = {"folder": "billing", "name": "invoices", "owner_chose": True}
    async with Client(bridge(tmp_path, world, starter)) as c:
        out = (await c.call_tool("start_active_session", asked)).structured_content
    assert out["name"].startswith("invoices-") and starter.calls == [(str(root / "billing"), out["name"])]


async def test_an_unknown_place_to_start_in_is_refused_before_anything_starts(tmp_path, world):
    starter = Starter(world[1])
    async with Client(bridge(tmp_path, world, starter)) as c:
        bad = await c.call_tool("start_active_session", {"folder": "billing", "start_in": "moon"})
    assert (
        bad.is_error
        and bad.content[0].text.endswith("start_in is one of: terminal, background")
        and starter.calls == []
    )


async def test_a_start_claude_code_refuses_is_reported_with_its_reason(tmp_path, world):
    async def refuses(cwd, name, **how):
        raise OSError("claude not found")

    async with Client(bridge(tmp_path, world, refuses)) as c:
        bad = await c.call_tool("start_active_session", {"folder": "billing", "name": "x"})
    assert bad.is_error and bad.content[0].text.endswith(": Claude Code could not start a session: claude not found")


async def test_a_start_refused_for_an_untrusted_folder_names_open_folder_on_that_folder(tmp_path, world):
    root, _ = world

    async def refuses(cwd, name, **how):
        raise RuntimeError(
            f"Workspace not trusted. Run `claude` in {cwd} once and accept the trust prompt, then retry."
        )

    async with Client(bridge(tmp_path, world, refuses)) as c:
        bad = await c.call_tool("start_active_session", {"folder": "billing", "name": "x"})
    text = bad.content[0].text
    assert bad.is_error and "Workspace not trusted" in text
    assert f'call open_folder with folder "{root / "billing"}"' in text
