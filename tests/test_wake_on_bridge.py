"""A session the bridge wakes comes back with the Remote Control link and relay channel it had,
whatever flags Claude Code saved for it (2026-12-08: a session sent to the background with /bg had
neither saved). One kept off them stays off."""

import json
import sys

import pytest

from claude_voice import jobs
from claude_voice.jobs import wake_background as the_real_wake  # the suite swaps jobs.wake_background

SID = "520c4670-f4fc-4ccb-90b7-cfabb0512fa0"
NAME = "Viper: run 3 docs and rows view"
CHANNEL = "relay-channel@claude-voice"
# As Claude Code saved them for the Viper session, sent to the background from a window with /bg.
WITH_RELAY = json.dumps({"worktree": {"bgIsolation": "none"}, "enabledPlugins": {CHANNEL: True}})
VIPER = ["--settings", WITH_RELAY, "--permission-mode", "auto", "--name", NAME, "--model", "opus"]


def job(tmp_path, flags, linked=True, **more):
    """A job record as Claude Code keeps it, with these saved flags; `linked` when the session has
    had a Remote Control link, whose id the record then keeps."""
    record = tmp_path / "jobs" / SID[:8] / "state.json"
    record.parent.mkdir(parents=True)
    fields = {"sessionId": SID, "name": NAME, "respawnFlags": flags, **more}
    if linked:
        fields["bridgeSessionId"] = "cse_017aWUqhpyYPMcih211K6WDy"
    record.write_text(json.dumps(fields), encoding="utf-8")
    return record


def saved(record):
    return json.loads(record.read_text(encoding="utf-8"))["respawnFlags"]


def no_claude_code(monkeypatch):
    """The wake runs a harmless process in place of Claude Code, and says it ran."""
    monkeypatch.setattr(jobs, "claude_cli", lambda: sys.executable)
    monkeypatch.setattr(jobs, "wake_command", lambda cli, session_id: [cli, "-c", "print('woken')"])


async def test_a_session_the_bridge_wakes_gets_back_its_remote_control_link_and_relay_channel(tmp_path, monkeypatch):
    record = job(tmp_path, list(VIPER))
    no_claude_code(monkeypatch)
    await the_real_wake(str(tmp_path), SID, tmp_path / "jobs")
    assert saved(record) == ["--remote-control", "--channels", f"plugin:{CHANNEL}", *VIPER]


def test_a_woken_session_that_had_a_remote_control_link_gets_it_back(tmp_path):
    # Claude Code saves the flag bare, the name it was given dropped (the review of 2026-12-08).
    record = job(tmp_path, ["--name", NAME])
    assert jobs.on_bridge(SID, tmp_path / "jobs") == ["--remote-control"]
    assert saved(record) == ["--remote-control", "--name", NAME]


def test_a_woken_session_whose_settings_enable_the_relay_s_plugin_gets_its_channel(tmp_path):
    record = job(tmp_path, ["--remote-control", *VIPER])
    assert jobs.on_bridge(SID, tmp_path / "jobs") == ["--channels"]
    assert saved(record) == ["--remote-control", "--channels", f"plugin:{CHANNEL}", *VIPER]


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
def test_a_woken_session_kept_off_remote_control_and_the_channel_stays_so(tmp_path, flags):
    record = job(tmp_path, list(flags), linked=False)
    before = record.read_text(encoding="utf-8")
    assert jobs.on_bridge(SID, tmp_path / "jobs") == []
    assert record.read_text(encoding="utf-8") == before


def test_a_session_already_on_the_bridge_keeps_its_saved_flags(tmp_path):
    # As Claude Code saves a session the bridge started (transcripts.start_command).
    record = job(tmp_path, ["--remote-control", "--channels", f"plugin:{CHANNEL}", *VIPER])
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
    assert "woken" in await the_real_wake(str(tmp_path), SID, tmp_path / "jobs")
    kept = json.loads(record.read_text(encoding="utf-8"))
    assert kept["respawnFlags"] == ["--remote-control", "--name", NAME]
    assert kept["detail"] == cut
    assert not record.with_name("state.json.rename").exists()


async def test_a_wake_goes_ahead_when_its_saved_flags_can_t_be_changed(tmp_path, monkeypatch):
    # A restart in place has already stopped the session, which a failed write would leave down.
    def locked(session_id, jobs_dir):
        raise PermissionError("the record is locked")

    monkeypatch.setattr(jobs, "on_bridge", locked)
    no_claude_code(monkeypatch)
    assert "woken" in await the_real_wake(str(tmp_path), SID, tmp_path / "jobs")
