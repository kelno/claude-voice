"""A model the owner picked by hand is kept across a resume; one that is only old moves on.

What each conversation holds is what Claude Code 2.1.347 wrote on 2026-12-24.
"""

import json

import pytest

from claude_voice import jobs, model_picks

SID = "5d6c7b8a-0000-4000-8000-000000000001"


def reply(model, **more):
    return {"type": "assistant", "isSidechain": False, "message": {"role": "assistant", "model": model}, **more}


def typed(args):
    said = f"<command-name>/model</command-name>\n  <command-message>model</command-message>\n  <command-args>{args}"
    return {"type": "user", "message": {"role": "user", "content": f"{said}</command-args>"}}


def answered(words="Set model to `Opus 5.5` and saved as your default for new sessions"):
    said = f"<local-command-stdout>{words}</local-command-stdout>"
    return {"type": "user", "message": {"role": "user", "content": said}}


def safeguards(to, subtype="model_refusal_fallback", **more):
    """Claude Code's note that it moved the session itself."""
    return {"type": "system", "subtype": subtype, "isSidechain": False, "fallbackModel": to, **more}


@pytest.fixture
def resumed(tmp_path):
    """What a session whose conversation holds these entries is resumed on."""

    def on(*entries):
        talk = tmp_path / "talk.jsonl"
        talk.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8", newline="")
        return jobs.comes_back_on(talk)

    return on


def test_an_older_version_picked_by_hand_is_kept_across_a_resume(resumed):
    # Nothing but the replies shows a pick made in the Claude app.
    picked = [reply("claude-opus-5-6"), reply("claude-opus-5-5"), reply("claude-opus-5-5")]
    assert resumed(*picked) == "claude-opus-5-5"
    # A later pick replaces it, of another family or of the newest version.
    assert resumed(*picked, reply("claude-fable-5-2")) == "fable"
    assert resumed(*picked, reply("claude-opus-5-6")) == "opus"
    # Back from another family, on a version older than the session once ran on.
    assert resumed(*picked, reply("claude-fable-5-2"), reply("claude-opus-5-5")) == "claude-opus-5-5"


def test_a_session_nobody_switched_moves_to_its_family_s_current_model(resumed):
    assert resumed(reply("claude-opus-5-5")) == "opus"
    assert resumed(reply("claude-opus-5"), reply("claude-opus-5-5")) == "opus"
    assert resumed(reply("claude-fable-5-2"), reply("claude-opus-5-5")) == "opus"
    helper = reply("claude-opus-5-6", isSidechain=True)
    assert resumed(helper, reply("claude-opus-5-5")) == "opus"


@pytest.mark.parametrize("subtype", ["model_refusal_fallback", "model_fallback", "model_consent_fallback"])
def test_a_version_claude_code_s_safeguards_moved_a_session_to_is_not_a_pick(resumed, subtype):
    moved = [reply("claude-opus-5-6"), safeguards("claude-opus-5-5", subtype), reply("claude-opus-5-5")]
    assert resumed(*moved) == "opus"
    assert resumed(*moved, typed("claude-opus-5-5"), answered(), reply("claude-opus-5-5")) == "claude-opus-5-5"
    # One moved, and put back by the owner on the version picked before.
    picked = [reply("claude-opus-5-6"), reply("claude-opus-5-5")]
    moved_on = safeguards("claude-opus-5", subtype)
    assert resumed(*picked, moved_on, reply("claude-opus-5"), reply("claude-opus-5-5")) == "claude-opus-5-5"
    # Put back before a reply came from where it was moved, and a helper agent's own move.
    assert resumed(*picked, moved_on, reply("claude-opus-5-5")) == "claude-opus-5-5"
    helper = safeguards("claude-opus-5-5", subtype, isSidechain=True)
    assert resumed(*picked, helper, reply("claude-opus-5-5")) == "claude-opus-5-5"


def test_the_last_typed_model_that_names_a_model_settles_the_pick(resumed):
    named = [typed("claude-opus-5-5"), answered(), reply("claude-opus-5-5")]
    assert resumed(*named) == "claude-opus-5-5"
    assert resumed(typed("claude-opus-5-5[1m]"), answered(), reply("claude-opus-5-5")) == "claude-opus-5-5"
    # An alias asks for the family, also in place of a version named before, or gone back to, and
    # also when no turn has run on it yet.
    went_back = [reply("claude-opus-5-6"), reply("claude-opus-5-5")]
    for before in (named, went_back):
        assert resumed(*before, typed("opus"), answered()) == "opus"
        assert resumed(*before, typed("opus"), answered(), reply("claude-opus-5-5")) == "opus"
        assert resumed(*before, typed("claude-opus-5-6"), answered()) == "opus"
        # One refused, or closed with nothing chosen, changes nothing.
        assert resumed(*before, typed("opsu"), answered("Model 'opsu' not found")) == "claude-opus-5-5"
        assert resumed(*before, typed(""), answered("Kept model as `Opus 5.5`")) == "claude-opus-5-5"
    # The picker names nothing there, so what the replies show counts.
    assert resumed(typed(""), answered(), reply("claude-opus-5-5")) == "opus"
    assert resumed(reply("claude-opus-5-6"), typed(""), answered(), reply("claude-opus-5-5")) == "claude-opus-5-5"
    # One typed for a run that has ended since.
    assert resumed(*named, reply("claude-fable-5-2"), reply("claude-opus-5-5")) == "opus"
    # A message that quotes the command and its answer.
    quoted = [typed("claude-opus-5-5"), answered()]
    for entry in quoted:
        entry["message"]["content"] = "They typed " + entry["message"]["content"]
    assert resumed(*quoted, reply("claude-opus-5-5")) == "opus"


def test_a_resume_keeps_its_model_family_when_a_pick_can_t_be_looked_for(resumed, monkeypatch, caplog):
    def broken(transcript, model):
        raise OSError("the disk is gone")

    monkeypatch.setattr(model_picks, "picked_by_hand", broken)
    assert resumed(reply("claude-fable-5-2")) == "fable"
    assert "the disk is gone" in caplog.text


def test_a_pick_is_found_however_far_back(resumed, monkeypatch):
    # The switch is looked for in the whole conversation, a chunk at a time, whatever a chunk cuts.
    long = [reply("claude-opus-5-6"), *[reply("claude-opus-5-5")] * 50]
    for size in (1, 7, 100, 1000):
        monkeypatch.setattr(model_picks, "CHUNK", size)
        assert resumed(*long) == "claude-opus-5-5"
        assert resumed(*long[1:]) == "opus"


def test_a_picked_version_is_saved_with_the_context_suffix_it_had(tmp_path):
    record = tmp_path / "jobs" / "5d6c7b8a" / "state.json"
    record.parent.mkdir(parents=True)
    talk = tmp_path / "talk.jsonl"
    entries = [reply("claude-opus-5-6"), reply("claude-opus-5-5")]
    talk.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8", newline="")
    for before, after in (("opus[1m]", "claude-opus-5-5[1m]"), ("fable[1m]", "claude-opus-5-5")):
        record.write_text(
            json.dumps({"sessionId": SID, "respawnFlags": ["--model", before]}), encoding="utf-8", newline=""
        )
        assert jobs.on_bridge(SID, tmp_path / "jobs", talk) == ["--model"]
        assert json.loads(record.read_text(encoding="utf-8"))["respawnFlags"] == ["--model", after]
        assert jobs.on_bridge(SID, tmp_path / "jobs", talk) == []
