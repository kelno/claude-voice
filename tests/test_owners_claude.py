"""Every Claude Code the bridge runs is the owner's own when one is installed, never the copy the Agent SDK
bundles: on NixOS the bundled one can't start, and elsewhere it is a second, older Claude Code beside the owner's."""

import subprocess

import pytest

from claude_voice import cli, fork, procs, transcripts

OWNERS = "/owner/bin/claude"
# The suite swaps summarize for a fake in every test (conftest); this is the real one.
REAL_SUMMARIZE = transcripts.summarize


@pytest.fixture
def owners_claude(monkeypatch):
    monkeypatch.setattr(procs, "find", lambda name: OWNERS if name == "claude" else None)


class Stop(Exception):
    """Ends a client before it starts Claude Code, once its options are seen."""


def stopping_factory(seen):
    def factory(options):
        seen.append(options)
        raise Stop

    return factory


def test_the_side_session_runs_the_owners_claude(owners_claude):
    assert fork.fork_options("abc", "/tmp").cli_path == OWNERS


async def test_the_side_question_reader_runs_the_owners_claude(owners_claude):
    seen = []
    with pytest.raises(Stop):
        await transcripts.SideReader(client_factory=stopping_factory(seen))._open()
    assert seen[0].cli_path == OWNERS


async def test_the_courier_runs_the_owners_claude(owners_claude):
    seen = []
    with pytest.raises(Stop):
        await transcripts.Courier(client_factory=stopping_factory(seen))._open()
    assert seen[0].cli_path == OWNERS


async def test_summaries_run_the_owners_claude(owners_claude, monkeypatch):
    seen = []
    monkeypatch.setattr(transcripts, "ClaudeSDKClient", stopping_factory(seen))
    with pytest.raises(Stop):
        await REAL_SUMMARIZE("Owner: hi", None)
    assert seen[0].cli_path == OWNERS


def test_the_sign_in_check_asks_the_owners_claude(owners_claude, monkeypatch):
    ran = []

    def run(argv, **_):
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout='{"loggedIn": true}', stderr="")

    monkeypatch.setattr(cli.subprocess, "run", run)
    cli.claude_code_login()
    assert ran[0][0] == OWNERS
