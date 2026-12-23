"""Old Fable sessions come back on Opus, up to the date config.toml names (fable_cutoff.py, temporary)."""

import json

import pytest
from claude_agent_sdk import project_key_for_directory

from claude_voice import jobs

SID = "520c4670-f4fc-4ccb-90b7-cfabb0512fa0"
CUTOFF = "fable_cutoff = 2026-12-23T18:45:00Z"
BEFORE, AFTER = "2026-12-23T18:31:19.989Z", "2026-12-23T18:56:14.514Z"


@pytest.fixture
def resumed(tmp_path, monkeypatch):
    """What a session is resumed on, given its last reply and config.toml's text: by its job record,
    with `saved` as the model there, and as a conversation without one."""
    file = tmp_path / "config.toml"
    monkeypatch.setenv("CLAUDE_VOICE_CONFIG", str(file))
    talk = tmp_path / "projects" / project_key_for_directory(str(tmp_path)) / f"{SID}.jsonl"
    talk.parent.mkdir(parents=True)
    record = tmp_path / "jobs" / SID[:8] / "state.json"
    record.parent.mkdir(parents=True)

    def on(settings, replied_at, model="claude-fable-5-2", saved=("--model", "claude-fable-5-2")):
        file.write_text(settings + "\n", encoding="utf-8", newline="")
        reply = {"type": "assistant", "timestamp": replied_at, "message": {"role": "assistant", "model": model}}
        talk.write_text(json.dumps(reply) + "\n", encoding="utf-8", newline="")
        flags = {"sessionId": SID, "respawnFlags": ["--name", "desk", *saved]}
        record.write_text(json.dumps(flags), encoding="utf-8", newline="")
        jobs.on_bridge(SID, tmp_path / "jobs", talk)
        woken = json.loads(record.read_text(encoding="utf-8"))["respawnFlags"][-1]
        return woken, jobs.resumes_on(SID, str(tmp_path), tmp_path / "projects")

    return on


def test_a_session_last_on_fable_before_the_cutoff_resumes_on_opus(resumed):
    assert resumed(CUTOFF, BEFORE) == ("opus", "opus")
    assert resumed(CUTOFF, BEFORE, saved=("--model", "fable[1m]")) == ("opus", "opus")
    assert resumed(CUTOFF, BEFORE, model="claude-fable-5-1", saved=()) == ("opus", "opus")


def test_a_session_that_replied_on_fable_since_the_cutoff_stays_on_fable(resumed):
    assert resumed(CUTOFF, AFTER) == ("fable", "fable")


def test_without_a_cutoff_an_old_fable_session_stays_on_fable(resumed):
    assert resumed("", BEFORE) == ("fable", "fable")


def test_the_cutoff_leaves_other_families_alone(resumed):
    assert resumed(CUTOFF, BEFORE, model="claude-sonnet-5-5") == ("sonnet", "sonnet")


@pytest.mark.parametrize("unusable", ["2026-12-23", "2026-12-23T18:45:00", '"yesterday"'])
def test_a_fable_cutoff_without_a_time_and_its_offset_is_left_out_with_a_warning(resumed, caplog, unusable):
    assert resumed(f"fable_cutoff = {unusable}", BEFORE) == ("fable", "fable")
    assert "it needs a time and its offset" in caplog.text


def test_a_config_file_that_cannot_be_read_leaves_fable_and_says_so(resumed, caplog):
    assert resumed("fable_cutoff =", BEFORE) == ("fable", "fable")
    assert "fable_cutoff not read" in caplog.text
