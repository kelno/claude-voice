"""A beads store in fleet_recap: the open issues and those closed lately, read through bd.

beads is an issue tracker for agents, used through its command, bd. A top-level `beads_dir` in
config.toml names the store's folder, and fleet_recap called with beads true asks bd for what it
holds, read-only, so a page showing the sessions can show the work they are on, read the same way
the sessions coordinating through it read it (owner, 2026-12-20). Other calls, the bridge's own
included, never read it.
"""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeClaude
from mcp.client import Client

from claude_voice import beads, config
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

NOW = datetime(2026, 11, 19, 15, 0, tzinfo=UTC)
STORE = Path("/stores/coordinator/.beads")


def stamp(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")


@pytest.fixture(autouse=True)
def nothing_logged_yet():
    """Each test starts as a bridge just started, which has logged no unreadable store."""
    beads._logged.clear()


@pytest.fixture
def held(monkeypatch):
    """A store holding the issues put in the returned list, as bd lists them."""
    issues = []
    monkeypatch.setattr(beads, "listed", lambda store: json.dumps(issues))
    return issues


WAITING = {
    "id": "co-1",
    "title": "billing: fix the totals",
    "status": "in_progress",
    "issue_type": "task",
    "labels": ["waiting:owner"],
    "metadata": {"session": "4d0a5840-aaaa", "what": "Merge it now?", "since": "2026-11-19"},
}
EPIC = {"id": "co-2", "title": "Q4", "status": "open", "issue_type": "epic"}
CLOSED_LATELY = {
    "id": "co-3",
    "title": "export: tidy",
    "status": "closed",
    "issue_type": "task",
    "close_reason": "Done.",
    "closed_at": stamp(2),
}
CLOSED_LONG_AGO = {**CLOSED_LATELY, "id": "co-4", "closed_at": stamp(30)}


def config_file(tmp_path, store=None):
    file = tmp_path / "config.toml"
    top = f"beads_dir = {json.dumps(str(store))}\n" if store else ""
    file.write_text(top + "[budgets]\nclaude_app = 180\n", encoding="utf-8", newline="")
    return file


def test_the_store_is_named_in_config_toml(tmp_path):
    assert beads.configured(config_file(tmp_path, STORE)) == STORE


def test_a_relative_store_is_found_next_to_config_toml(tmp_path):
    file = tmp_path / "config.toml"
    file.write_text('beads_dir = "coordinator/.beads"\n', encoding="utf-8", newline="")
    assert beads.configured(file) == tmp_path / "coordinator" / ".beads"


def test_without_the_key_there_is_no_beads_store(tmp_path):
    assert beads.configured(None) is None
    assert beads.configured(config_file(tmp_path)) is None


class Bd:
    """Stands in for one bd process, as subprocess.Popen starts it: what it prints, how it ends, and
    whether it finishes within `hangs` seconds; records what it was started with and asked."""

    def __init__(self, out="[]", err="", code=0, hangs=False):
        self.out, self.err, self.code, self.hangs = out, err, code, hangs
        self.started, self.signals = [], []

    def __call__(self, command, **how):
        self.started.append((command, how))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def returncode(self):
        return self.code

    def communicate(self, timeout=None):
        if self.hangs and not self.signals:
            raise subprocess.TimeoutExpired("bd", timeout)
        return self.out, self.err

    def terminate(self):
        self.signals.append("TERM")

    def kill(self):
        self.signals.append("KILL")


def test_the_bridge_reads_beads_only_through_bd_read_only(monkeypatch):
    bd = Bd(err="repair: add a git origin")
    monkeypatch.setattr(subprocess, "Popen", bd)
    assert beads.listed(STORE) == "[]"
    command, how = bd.started[0]
    assert command[:2] == ["bd", "list"] and "--readonly" in command and "--json" in command
    assert how["env"]["BEADS_DIR"] == str(STORE)


def test_bd_is_given_only_what_it_needs_from_the_bridge_s_environment(monkeypatch):
    # The bridge's service environment holds its login secret, which bd has no use for.
    bd = Bd()
    monkeypatch.setenv("CLAUDE_VOICE_TOKEN", "the-bridge-s-secret")
    monkeypatch.setattr(subprocess, "Popen", bd)
    beads.listed(STORE)
    env = bd.started[0][1]["env"]
    assert "CLAUDE_VOICE_TOKEN" not in env and "PATH" in env
    assert set(env) <= {*beads.BD_ENVIRONMENT, "BEADS_DIR"}


def test_a_bd_that_takes_too_long_is_asked_to_stop_before_it_is_killed(monkeypatch):
    # Each read opens the store as a writer; asked to stop, bd lets go of it cleanly, where a kill can
    # leave its temporary files behind.
    bd = Bd(hangs=True)
    monkeypatch.setattr(subprocess, "Popen", bd)
    with pytest.raises(beads.Unreadable, match="too long"):
        beads.listed(STORE)
    assert bd.signals == ["TERM"]


def failing_with(monkeypatch, printed):
    monkeypatch.setattr(subprocess, "Popen", Bd(out="", err=printed, code=1))


def test_what_bd_printed_goes_only_to_the_log(monkeypatch, caplog):
    # A reader of the board is told the store couldn't be read, never where it is on the PC or what bd
    # printed about it; the owner's log has both.
    failing_with(monkeypatch, "no database at /home/someone/private")
    error = beads.board(STORE, now=NOW)["error"]
    assert "could not be read" in error and "/home/someone" not in error and str(STORE) not in error
    assert "/home/someone/private" in caplog.text


def test_an_unreadable_store_is_logged_once_until_the_reason_changes(monkeypatch, caplog):
    # Each device's Dashboard reads the board every few seconds: one line per reason, not per read.
    failing_with(monkeypatch, "locked")
    for _ in range(3):
        beads.board(STORE, now=NOW)
    failing_with(monkeypatch, "gone")
    beads.board(STORE, now=NOW)
    assert [r.getMessage().count("locked") for r in caplog.records] == [1, 0]


def test_open_issues_and_those_closed_in_the_last_day_are_listed(held):
    held.extend([WAITING, EPIC, CLOSED_LATELY, CLOSED_LONG_AGO])
    board = beads.board(STORE, now=NOW)
    assert board["open"] == [
        {
            "id": "co-1",
            "title": "billing: fix the totals",
            "status": "in_progress",
            "labels": ["waiting:owner"],
            "metadata": WAITING["metadata"],
        }
    ]
    assert board["closed"] == [{"id": "co-3", "title": "export: tidy", "close_reason": "Done.", "closed_at": stamp(2)}]
    assert board["closed_within_hours"] == beads.CLOSED_WITHIN_HOURS


def test_the_newest_closed_issue_comes_first_whatever_its_offset(held):
    older = {**CLOSED_LATELY, "id": "co-5", "closed_at": stamp(5)}
    # 13:30+01:00 is 12:30 UTC, older than co-3's 13:00 UTC though its text sorts after it.
    offset = {**CLOSED_LATELY, "id": "co-6", "closed_at": "2026-11-19T13:30:00+01:00"}
    held.extend([older, offset, CLOSED_LATELY])
    board = beads.board(STORE, now=NOW)
    assert [i["id"] for i in board["closed"]] == ["co-3", "co-6", "co-5"]


def test_a_closing_time_without_an_offset_is_taken_as_utc(held):
    held.append({**CLOSED_LATELY, "closed_at": "2026-11-19T10:00:00"})
    assert [i["id"] for i in beads.board(STORE, now=NOW)["closed"]] == ["co-3"]


def test_a_store_bd_cannot_read_is_said(monkeypatch):
    def failing(store):
        raise beads.Unreadable("bd list failed (exit 1)", "no database here")

    monkeypatch.setattr(beads, "listed", failing)
    assert "bd list failed" in beads.board(STORE, now=NOW)["error"]


def test_an_answer_that_is_not_a_list_of_issues_is_said(monkeypatch):
    for answer in ("{not json", '{"id": "co-1"}', "[1]"):
        monkeypatch.setattr(beads, "listed", lambda store, answer=answer: answer)
        assert "error" in beads.board(STORE, now=NOW)


def server(tmp_path, store=None):
    (tmp_path / "live").mkdir()
    return build_server(
        SessionManager(Store(tmp_path / "b.db"), project_root=tmp_path, client_factory=FakeClaude()),
        conversations=lambda **k: [],
        live_dir=tmp_path / "live",
        projects_dir=tmp_path / "projects",
        repo_config=config.load(config_file(tmp_path, store), env={"HOME": str(tmp_path)}),
    )


async def test_fleet_recap_carries_the_beads_store_when_asked(tmp_path, held):
    held.append(WAITING)
    srv = server(tmp_path, STORE)
    async with Client(srv) as c:
        fleet = (await c.call_tool("fleet_recap", {"beads": True})).structured_content
    assert [i["id"] for i in fleet["beads"]["open"]] == ["co-1"]


async def test_fleet_recap_reads_no_beads_unless_asked(tmp_path, monkeypatch):
    def unread(*args, **kwargs):
        raise AssertionError("the beads store was read")

    monkeypatch.setattr(beads, "board", unread)
    srv = server(tmp_path, STORE)
    srv.hints_check()  # the bridge's own calls to fleet_recap
    async with Client(srv) as c:
        fleet = (await c.call_tool("fleet_recap", {})).structured_content
    assert "beads" not in fleet


async def test_beads_asked_of_a_bridge_without_a_store_is_said(tmp_path):
    srv = server(tmp_path)
    async with Client(srv) as c:
        fleet = (await c.call_tool("fleet_recap", {"beads": True})).structured_content
    assert fleet["beads"] == {"error": beads.NOT_SET}
