"""A session the bridge wakes comes back with the Remote Control link it had, whatever flags Claude
Code saved for it (2026-12-08: a session sent to the background with /bg had it unsaved). One kept
off it stays off. It comes back on the model it last ran on, too, which Claude Code doesn't save
when the owner changes it mid-session (2026-12-09). The relay channel the bridge once started its
sessions with is dropped from the saved flags: the bridge posts into any session's inbox (ADR-CV-111)."""

import asyncio
import json
import sys

import pytest
from claude_agent_sdk import project_key_for_directory
from live_files import live_session, session_pid
from mcp.client import Client
from test_wake_at_start import COORDINATOR, served

from claude_voice import jobs, procs
from claude_voice.jobs import wake_background as the_real_wake  # the suite swaps jobs.wake_background

SID = "520c4670-f4fc-4ccb-90b7-cfabb0512fa0"
NAME = "Viper: run 3 docs and rows view"
CHANNEL = "relay-channel@claude-voice"
# As Claude Code saved them for the Viper session, sent to the background from a window with /bg.
WITH_RELAY = json.dumps({"worktree": {"bgIsolation": "none"}, "enabledPlugins": {CHANNEL: True}})
WITHOUT_RELAY = json.dumps({"worktree": {"bgIsolation": "none"}})
VIPER = ["--settings", WITHOUT_RELAY, "--permission-mode", "auto", "--name", NAME, "--model", "opus"]
# As Claude Code saved them for a session the bridge started with the relay channel (ADR-CV-110).
BRIDGE_STARTED = ["--remote-control", "--channels", f"plugin:{CHANNEL}", "--settings", WITH_RELAY, *VIPER[2:]]


def job(tmp_path, flags, linked=True, **more):
    """A job record as Claude Code keeps it, with these saved flags; `linked` when the session has
    had a Remote Control link, whose id the record then keeps."""
    record = tmp_path / "jobs" / SID[:8] / "state.json"
    record.parent.mkdir(parents=True)
    fields = {"sessionId": SID, "name": NAME, "respawnFlags": flags, **more}
    if linked:
        fields["bridgeSessionId"] = "cse_017aWUqhpyYPMcih211K6WDy"
    record.write_text(json.dumps(fields), encoding="utf-8", newline="")
    return record


def saved(record):
    return json.loads(record.read_text(encoding="utf-8"))["respawnFlags"]


def no_claude_code(monkeypatch):
    """The wake runs a harmless process in place of Claude Code, and says it ran."""
    monkeypatch.setattr(procs, "claude_or_fail", lambda: sys.executable)
    monkeypatch.setattr(jobs, "wake_command", lambda cli, session_id: [cli, "-c", "print('woken')"])


async def test_a_session_the_bridge_wakes_gets_back_its_remote_control_link(tmp_path, monkeypatch):
    record = job(tmp_path, list(VIPER))
    no_claude_code(monkeypatch)
    await the_real_wake(str(tmp_path), SID, tmp_path / "jobs", tmp_path / "projects")
    assert saved(record) == ["--remote-control", *VIPER]


def test_a_woken_session_that_had_a_remote_control_link_gets_it_back(tmp_path):
    # Claude Code saves the flag bare, the name it was given dropped (the review of 2026-12-08).
    record = job(tmp_path, ["--name", NAME])
    assert jobs.on_bridge(SID, tmp_path / "jobs") == ["--remote-control"]
    assert saved(record) == ["--remote-control", "--name", NAME]


def test_a_woken_session_loses_the_relay_channel_it_was_started_with(tmp_path):
    # Its plugin and the channel allowlist go with the channel, so the flags would name a plugin
    # no longer there.
    record = job(tmp_path, list(BRIDGE_STARTED))
    assert jobs.on_bridge(SID, tmp_path / "jobs") == ["--channels"]
    assert saved(record) == ["--remote-control", *VIPER]


def test_a_woken_session_keeps_the_other_channels_it_was_started_with(tmp_path):
    record = job(tmp_path, ["--remote-control", "--channels", "plugin:ci@x", f"plugin:{CHANNEL}", *VIPER])
    assert jobs.on_bridge(SID, tmp_path / "jobs") == ["--channels"]
    assert saved(record) == ["--remote-control", "--channels", "plugin:ci@x", *VIPER]


def test_a_woken_session_whose_settings_alone_enable_the_relay_s_plugin_loses_it(tmp_path):
    # A session sent to the background from a window the bridge opened saved the plugin, not --channels.
    record = job(tmp_path, ["--remote-control", "--settings", WITH_RELAY, *VIPER[2:]])
    assert jobs.on_bridge(SID, tmp_path / "jobs") == ["--channels"]
    assert saved(record) == ["--remote-control", *VIPER]


@pytest.mark.parametrize(
    "flags",
    [
        # The owner's own `claude --bg`, never on Remote Control nor the relay's plugin.
        ["--name", "Prompt probe 2", "--permission-mode", "manual"],
        # A settings file, whose plugins aren't read here.
        ["--name", NAME, "--settings", "C:\\hooktest\\settings.json"],
        # Settings that don't enable the relay's plugin.
        ["--name", NAME, "--settings", json.dumps({"worktree": {"bgIsolation": "none"}})],
    ],
)
def test_a_woken_session_kept_off_remote_control_stays_so(tmp_path, flags):
    record = job(tmp_path, list(flags), linked=False)
    before = record.read_text(encoding="utf-8")
    assert jobs.on_bridge(SID, tmp_path / "jobs") == []
    assert record.read_text(encoding="utf-8") == before


def test_a_session_already_on_the_bridge_keeps_its_saved_flags(tmp_path):
    # As Claude Code saves a session the bridge starts (transcripts.start_command).
    record = job(tmp_path, ["--remote-control", *VIPER])
    before = record.read_text(encoding="utf-8")
    assert jobs.on_bridge(SID, tmp_path / "jobs") == []
    assert record.read_text(encoding="utf-8") == before


def test_a_session_with_no_job_record_is_woken_as_it_is(tmp_path):
    (tmp_path / "jobs").mkdir()
    assert jobs.on_bridge(SID, tmp_path / "jobs") == []


async def test_a_record_with_a_cut_emoji_is_written_back_as_it_came(tmp_path, monkeypatch):
    # Claude Code cuts a long text anywhere, an emoji's two halves included, and saves the lone half
    # escaped; UTF-8 can't encode it, which stopped the wake (the second review of 2026-12-08).
    cut = "done \ud83d"
    record = job(tmp_path, ["--name", NAME], detail=cut)
    no_claude_code(monkeypatch)
    assert "woken" in await the_real_wake(str(tmp_path), SID, tmp_path / "jobs", tmp_path / "projects")
    kept = json.loads(record.read_text(encoding="utf-8"))
    assert kept["respawnFlags"] == ["--remote-control", "--name", NAME]
    assert kept["detail"] == cut
    assert not record.with_name("state.json.rename").exists()


@pytest.mark.parametrize("failure", [PermissionError("the record is locked"), RecursionError("a line nested deep")])
async def test_a_wake_goes_ahead_when_its_saved_flags_can_t_be_changed(tmp_path, monkeypatch, failure):
    # A restart in place has already stopped the session, which a failed write would leave down.
    # The conversation it reads first is written by another program, and may fail in other ways.
    def locked(session_id, jobs_dir, transcript=None):
        raise failure

    monkeypatch.setattr(jobs, "on_bridge", locked)
    no_claude_code(monkeypatch)
    assert "woken" in await the_real_wake(str(tmp_path), SID, tmp_path / "jobs", tmp_path / "projects")


# -- the model a session last ran on (ledger F376) ----------------------------------------------
# Claude Code keeps the model a session started with. The owner moved the shaman to Fable in the
# Claude app, and a wake brought it back on Opus (2026-12-09). The effort it keeps current itself,
# so a saved effort stays as it is, even one the turns weren't sent with yet.

STARTED_ON = ["--name", NAME, "--effort", "high", "--model", "opus"]


def ran_on(transcript, model, **more):
    """A reply as Claude Code writes one into the conversation, by `model`."""
    transcript.parent.mkdir(parents=True, exist_ok=True)
    entry = {"type": "assistant", "isSidechain": False, "message": {"role": "assistant", "model": model}, **more}
    with transcript.open("a", encoding="utf-8", newline="") as f:
        f.write(json.dumps(entry) + "\n")
    return transcript


def conversation(projects, cwd, sid=SID):
    return projects / project_key_for_directory(str(cwd)) / f"{sid}.jsonl"


def test_a_woken_session_keeps_the_model_it_last_ran_on(tmp_path):
    record = job(tmp_path, list(STARTED_ON), linked=False)
    talk = ran_on(tmp_path / "talk.jsonl", "claude-opus-5-5")
    ran_on(talk, "claude-fable-5-2")  # the owner's pick, mid-session
    assert jobs.on_bridge(SID, tmp_path / "jobs", talk) == ["--model"]
    assert saved(record) == ["--name", NAME, "--effort", "high", "--model", "fable"]


def test_only_a_session_s_own_turns_say_what_it_runs_on(tmp_path):
    record = job(tmp_path, list(STARTED_ON), linked=False)
    talk = ran_on(tmp_path / "talk.jsonl", "claude-fable-5-2")
    ran_on(talk, "claude-haiku-5-5", isSidechain=True)  # a helper agent's
    ran_on(talk, "<synthetic>")  # Claude Code's own words, such as an error's
    # Its compaction's /compact run leaves a request entry, on Claude Code's default model, and no reply.
    with talk.open("a", encoding="utf-8", newline="") as f:
        run = {"type": "api-request", "querySource": "sdk", "params": {"model": "claude-opus-5-5"}}
        f.write(json.dumps(run) + "\n")
    jobs.on_bridge(SID, tmp_path / "jobs", talk)
    assert saved(record) == ["--name", NAME, "--effort", "high", "--model", "fable"]


def test_a_switched_model_is_saved_as_its_family_s_alias(tmp_path):
    # So it follows the family's next model, as a session started on opus does, and a retired one
    # doesn't leave it failing at its first message. A model of a family with no alias is pinned.
    record = job(tmp_path, list(STARTED_ON), linked=False)
    jobs.on_bridge(SID, tmp_path / "jobs", ran_on(tmp_path / "talk.jsonl", "claude-sonnet-5-5"))
    assert saved(record)[-2:] == ["--model", "sonnet"]
    jobs.on_bridge(SID, tmp_path / "jobs", ran_on(tmp_path / "talk.jsonl", "claude-newfam-1-0"))
    assert saved(record)[-2:] == ["--model", "claude-newfam-1-0"]


def test_a_saved_alias_of_the_model_s_family_is_kept(tmp_path):
    # Claude Code resolves opus to the family's newest model, which pinning would stop.
    record = job(tmp_path, list(STARTED_ON), linked=False)
    before = record.read_text(encoding="utf-8")
    talk = ran_on(tmp_path / "talk.jsonl", "claude-opus-5-5")
    assert jobs.on_bridge(SID, tmp_path / "jobs", talk) == []
    assert record.read_text(encoding="utf-8") == before


def test_a_model_saved_by_its_full_id_is_saved_as_its_family_s_alias(tmp_path):
    # Started with the full id, a session came back on that version for good, after its family's next.
    record = job(tmp_path, ["--name", NAME, "--model", "claude-opus-5-5"], linked=False)
    talk = ran_on(tmp_path / "talk.jsonl", "claude-opus-5-5")
    assert jobs.on_bridge(SID, tmp_path / "jobs", talk) == ["--model"]
    assert saved(record) == ["--name", NAME, "--model", "opus"]


def test_a_full_id_is_saved_as_its_alias_even_when_the_conversation_names_no_model(tmp_path):
    record = job(tmp_path, ["--name", NAME, "--model", "claude-opus-5-5"], linked=False)
    assert jobs.on_bridge(SID, tmp_path / "jobs", tmp_path / "none.jsonl") == ["--model"]
    assert saved(record) == ["--name", NAME, "--model", "opus"]


def test_a_saved_context_suffix_is_kept_within_its_family(tmp_path):
    # The suffix asks for the larger context window; the request names the model without it.
    record = job(tmp_path, ["--name", NAME, "--model", "claude-fable-5-2[1m]"], linked=False)
    talk = ran_on(tmp_path / "talk.jsonl", "claude-fable-5-2")
    jobs.on_bridge(SID, tmp_path / "jobs", talk)
    assert saved(record)[-1] == "fable[1m]"
    assert jobs.on_bridge(SID, tmp_path / "jobs", talk) == []
    jobs.on_bridge(SID, tmp_path / "jobs", ran_on(talk, "claude-opus-5-5"))
    assert saved(record)[-1] == "opus"


def test_the_wake_s_log_says_what_model_it_saved_and_when_it_read_none(tmp_path, caplog):
    # Without it, Claude Code writing its entries another way would bring F376 back unseen.
    caplog.set_level("INFO", logger="claude_voice")
    job(tmp_path, list(STARTED_ON), linked=False)
    jobs.on_bridge(SID, tmp_path / "jobs", ran_on(tmp_path / "talk.jsonl", "claude-fable-5-2"))
    assert f"wake {SID}: --model opus -> fable" in caplog.text
    jobs.on_bridge(SID, tmp_path / "jobs", tmp_path / "none.jsonl")
    assert f"wake {SID}: no reply found in its conversation, so it goes by its saved model fable" in caplog.text


def test_only_the_end_of_a_long_conversation_is_read(tmp_path, monkeypatch):
    # The read starts inside an older turn's entry, which is skipped, and that turn isn't read.
    monkeypatch.setattr(jobs, "RAN_ON_TAIL", 300)
    record = job(tmp_path, list(STARTED_ON), linked=False)
    before = record.read_text(encoding="utf-8")
    talk = tmp_path / "talk.jsonl"
    older = {"type": "assistant", "message": {"model": "claude-fable-5-2"}}
    talk.write_text(json.dumps({"padding": "x" * 400, **older}) + "\n", encoding="utf-8", newline="")
    ran_on(talk, "<synthetic>")
    assert jobs.on_bridge(SID, tmp_path / "jobs", talk) == []
    assert record.read_text(encoding="utf-8") == before


def test_a_session_with_no_model_saved_gets_the_one_it_last_ran_on(tmp_path):
    record = job(tmp_path, ["--name", NAME], linked=False)
    talk = ran_on(tmp_path / "talk.jsonl", "claude-fable-5-2")
    jobs.on_bridge(SID, tmp_path / "jobs", talk)
    assert saved(record) == ["--name", NAME, "--model", "fable"]


def test_a_session_whose_conversation_says_nothing_of_its_model_keeps_its_saved_flags(tmp_path):
    record = job(tmp_path, list(STARTED_ON), linked=False)
    before = record.read_text(encoding="utf-8")
    talk = tmp_path / "talk.jsonl"
    talk.write_text(json.dumps({"type": "user", "message": {"content": "Hi"}}) + "\n", encoding="utf-8", newline="")
    assert jobs.on_bridge(SID, tmp_path / "jobs", talk) == []
    assert jobs.on_bridge(SID, tmp_path / "jobs", tmp_path / "none.jsonl") == []
    assert record.read_text(encoding="utf-8") == before


async def test_a_session_the_bridge_wakes_keeps_the_model_it_last_ran_on(tmp_path, monkeypatch):
    record = job(tmp_path, list(STARTED_ON), linked=False)
    ran_on(conversation(tmp_path / "projects", tmp_path), "claude-fable-5-2")
    no_claude_code(monkeypatch)
    await the_real_wake(str(tmp_path), SID, tmp_path / "jobs", tmp_path / "projects")
    assert saved(record) == ["--name", NAME, "--effort", "high", "--model", "fable"]


async def test_a_woken_session_s_conversation_is_found_by_its_id_under_another_project(tmp_path, monkeypatch):
    # A session working in a worktree writes under the worktree's project, while its record names
    # the main folder (6 obsidian-mcp sessions on the owner's PC, 2026-12-09).
    record = job(tmp_path, list(STARTED_ON), linked=False)
    ran_on(conversation(tmp_path / "projects", tmp_path / ".claude" / "worktrees" / "wt"), "claude-fable-5-2")
    no_claude_code(monkeypatch)
    await the_real_wake(str(tmp_path), SID, tmp_path / "jobs", tmp_path / "projects")
    assert saved(record) == ["--name", NAME, "--effort", "high", "--model", "fable"]


async def test_a_conversation_attached_again_keeps_the_model_it_last_ran_on(tmp_path, monkeypatch):
    # A session Claude Code closed, which the relay attaches to or messages, is woken through this.
    from fakes import FakeClaude
    from test_server import FakeConversations
    from test_server import conversation as listed_conversation

    from claude_voice.server import build_server
    from claude_voice.sessions import SessionManager
    from claude_voice.store import Store

    monkeypatch.setattr(jobs, "wake_background", the_real_wake)  # the bridge builds its own wake from it
    no_claude_code(monkeypatch)
    folder, live = tmp_path / "home" / "desk", tmp_path / "live"
    folder.mkdir(parents=True)
    live.mkdir()
    record = job(tmp_path, list(STARTED_ON), linked=False)
    ran_on(conversation(tmp_path / "projects", folder), "claude-fable-5-2")

    async def known():
        return {SID}

    srv = build_server(
        SessionManager(Store(tmp_path / "b.db"), project_root=tmp_path / "home", client_factory=FakeClaude()),
        conversations=FakeConversations([listed_conversation(SID, str(folder), "Desk work")]),
        live_dir=live,
        start_seconds=0.2,
        background_sessions=known,
        daemon_log=tmp_path / "daemon.log",
        jobs_dir=tmp_path / "jobs",
        projects_dir=tmp_path / "projects",
    )
    async with Client(srv) as c:
        await c.call_tool("attach_conversation", {"claude_session_id": SID})
    assert saved(record) == ["--name", NAME, "--effort", "high", "--model", "fable"]


class TheBridgesOwnWake:
    """Handed to the served bridge in place of a stand-in, so it wakes through its own, Claude Code's."""

    wake = None


@pytest.mark.parametrize("how", ["named_to_wake_at_start", "interrupted_by_a_shutdown"])
async def test_a_session_woken_at_the_bridge_s_start_keeps_the_model_it_last_ran_on(tmp_path, monkeypatch, caplog, how):
    # The bridge's restart at 2026-12-09 20:08 could have brought the shaman back so.
    monkeypatch.setattr(jobs, "wake_background", the_real_wake)  # the bridge builds its own wake from it
    no_claude_code(monkeypatch)
    sid = COORDINATOR if how == "named_to_wake_at_start" else SID
    log = tmp_path / "daemon.log"
    log.write_text("", encoding="utf-8", newline="")

    def listed(work):
        return [{"sessionId": s, "cwd": str(work), "state": "done", "name": s} for s in (COORDINATOR, SID)]

    srv, work, live = served(
        tmp_path,
        monkeypatch,
        listed,
        TheBridgesOwnWake(),
        was_live=[SID],
        daemon_log=log,
        projects_dir=tmp_path / "projects",
    )
    if how == "interrupted_by_a_shutdown":
        # The session named to wake at start runs, so the bridge goes straight to the interrupted ones.
        pid = session_pid(live, "Coordinator")
        record = {"pid": pid, "sessionId": COORDINATOR, "cwd": str(work), "name": "Coordinator"}
        live_session(live, {**record, "kind": "bg"})
    record = tmp_path / "jobs" / sid[:8] / "state.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    fields = {"sessionId": sid, "name": "Coordinator" if sid == COORDINATOR else NAME, "cwd": str(work)}
    record.write_text(json.dumps({**fields, "respawnFlags": list(STARTED_ON)}), encoding="utf-8", newline="")
    ran_on(conversation(tmp_path / "projects", work, sid), "claude-fable-5-2")
    caplog.set_level("INFO", logger="claude_voice")

    def done():
        if '"fable"' not in record.read_text(encoding="utf-8"):
            return False
        # Left running, the wake's process outlives the test's event loop.
        return ("named in" if how == "named_to_wake_at_start" else "interrupted by the last shutdown") in caplog.text

    async with Client(srv) as c:
        for _ in range(200):
            if done():
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)  # Windows closes an ended process's pipes a moment later
        await c.list_tools()
    assert saved(record)[-4:] == ["--effort", "high", "--model", "fable"]


def test_a_sessions_saved_flags_are_read_from_its_job_record(tmp_path):
    job(tmp_path, VIPER)
    assert jobs.saved_flags(SID, tmp_path / "jobs") == VIPER
    assert jobs.saved_flags("someone-else", tmp_path / "jobs") is None
