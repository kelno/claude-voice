"""Claude Code's entries for the bridge's helper folders, dropped once the folders are gone.

Claude Code writes an entry in its config file for every folder it runs in, and never removes
one; each message helper runs in a folder of its own, so the file grew by one entry per helper.
"""

import json
import stat
import sys

import pytest

from claude_voice import folder_access

PREFIX = "claude-voice-msg-"


def config_with(path, projects):
    path.write_text(json.dumps({"numStartups": 7, "projects": projects}), encoding="utf-8", newline="")
    return path


def test_only_entries_of_helper_folders_that_are_gone_are_dropped(tmp_path):
    alive = tmp_path / f"{PREFIX}side-alive"
    alive.mkdir()
    gone = (tmp_path / f"{PREFIX}side-gone").as_posix()
    mine = (tmp_path / "my-project").as_posix()  # also gone, but not a helper's
    config = config_with(
        tmp_path / "claude.json",
        {gone: {"hasTrustDialogAccepted": True}, alive.as_posix(): {"lastCost": 0}, mine: {"lastCost": 1}},
    )
    assert folder_access.forget_gone_helpers(PREFIX, config) == 1
    kept = json.loads(config.read_text(encoding="utf-8"))
    assert set(kept["projects"]) == {alive.as_posix(), mine} and kept["numStartups"] == 7


def test_nothing_to_drop_leaves_the_file_untouched(tmp_path):
    config = config_with(tmp_path / "claude.json", {(tmp_path / "mine").as_posix(): {}})
    before = config.read_bytes()
    assert folder_access.forget_gone_helpers(PREFIX, config) == 0
    assert config.read_bytes() == before


def test_a_missing_or_broken_config_drops_nothing(tmp_path):
    assert folder_access.forget_gone_helpers(PREFIX, tmp_path / "missing.json") == 0
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8", newline="")
    assert folder_access.forget_gone_helpers(PREFIX, broken) == 0
    assert broken.read_text(encoding="utf-8") == "{not json"


def test_a_config_holding_half_a_character_is_rewritten_as_it_was(tmp_path):
    """Claude Code keeps the start of each prompt there, cut to a length, at times in the middle of an
    emoji: the drop raised instead of dropping, and left its half-written file behind."""
    gone = (tmp_path / f"{PREFIX}side-gone").as_posix()
    config = config_with(tmp_path / "claude.json", {gone: {}, "/mine": {"history": "Så bra \ud83d"}})
    assert folder_access.forget_gone_helpers(PREFIX, config) == 1
    assert json.loads(config.read_text(encoding="utf-8"))["projects"] == {"/mine": {"history": "Så bra \ud83d"}}
    assert [p.name for p in tmp_path.iterdir()] == ["claude.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps no such file mode")
def test_claude_code_s_config_stays_the_owner_s_alone_when_the_bridge_writes_it(tmp_path):
    config = config_with(tmp_path / "claude.json", {(tmp_path / f"{PREFIX}side-gone").as_posix(): {}})
    config.chmod(0o600)
    assert folder_access.forget_gone_helpers(PREFIX, config) == 1
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    folder_access.trust_new_folder(tmp_path / "new", config)
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
