"""What the side session may not read (side_reading.py), and that all else stays open to it."""

import json
import os

import pytest
from homes import point_home

from claude_voice import fork, side_reading
from claude_voice.server import build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A made-up home folder with a project in it, and made-up secrets."""
    home = tmp_path / "home"
    for name in (
        ".ssh/config",
        ".config/claude-voice/env",
        ".config/chromium/Default/Login Data",
        ".config/chromium/Default/Preferences",
        ".mozilla/firefox/x.default/logins.json",
        "pass/Passwords.kdbx",
        "work/app/.env",
        "work/app/app.py",
        "notes/todo.md",
    ):
        file = home / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("made up\n", encoding="utf-8", newline="")
    point_home(monkeypatch, home)
    return home


async def refused(home, tool, **given):
    call = {"tool_name": tool, "tool_input": given, "cwd": str(home / "work" / "app")}
    out = await fork.refuse_changes(call, None, None)
    return out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


SECRETS = [
    ".ssh/config",
    ".ssh",
    ".config/claude-voice/env",
    ".config/chromium/Default/Login Data",
    ".mozilla/firefox/x.default/logins.json",
    "pass/Passwords.kdbx",
    "work/app/.env",
]


@pytest.mark.parametrize("place", SECRETS)
async def test_the_side_session_opens_nothing_the_bridge_counts_as_secret(pc, place):
    path = str(pc / place)
    assert await refused(pc, "Read", file_path=path)
    assert await refused(pc, "Grep", pattern="x", path=path)
    assert await refused(pc, "Glob", pattern="*", path=path)
    assert await refused(pc, "NotebookRead", notebook_path=path)


async def test_a_secret_is_refused_by_a_relative_path_or_from_the_home_folder(pc):
    assert await refused(pc, "Read", file_path="../../.ssh/config")
    assert await refused(pc, "Read", file_path="~/.ssh/config")
    assert await refused(pc, "Read", file_path="/proc/self/environ")
    assert await refused(pc, "Read", file_path="/run/secrets/x")


async def test_a_secret_is_refused_in_a_copy_of_the_home_folder(pc):
    assert await refused(pc, "Read", file_path="/backups/monday/home/someone/.ssh/config")


async def test_a_secret_is_refused_through_a_symbolic_link(pc):
    app = pc / "work" / "app"
    (app / "plain.txt").symlink_to(pc / ".ssh" / "config")
    (app / "house").symlink_to(pc)
    (app / "keys").symlink_to(pc / ".ssh")
    assert await refused(pc, "Read", file_path=str(app / "plain.txt"))
    assert await refused(pc, "Read", file_path=str(app / "house" / ".config" / "claude-voice" / "env"))
    assert await refused(pc, "Grep", pattern="x", path=str(app / "keys"))
    assert not await refused(pc, "Read", file_path=str(app / "house" / "notes" / "todo.md"))


async def test_the_side_session_opens_no_secret_through_a_hard_link(pc):
    link = pc / "work" / "app" / "plain.txt"
    os.link(pc / ".ssh" / "config", link)
    assert await refused(pc, "Read", file_path=str(link))


@pytest.fixture
def named(pc):
    yield side_reading.configure
    side_reading.configure("")


async def test_a_place_the_setting_names_is_closed_with_all_it_holds(pc, named):
    (pc / "notes" / "old").mkdir()
    (pc / "notes" / "old" / "list.csv").write_text("made up\n", encoding="utf-8", newline="")
    file = str(pc / "notes" / "old" / "list.csv")
    assert not await refused(pc, "Read", file_path=file)
    named(f"{pc}/notes/old, /srv/vault/")
    assert await refused(pc, "Read", file_path=file)
    assert await refused(pc, "Grep", pattern="x", path=str(pc / "notes" / "old"))
    assert await refused(pc, "Read", file_path="/backups/monday/home/someone/notes/old/list.csv")
    assert await refused(pc, "Read", file_path="/srv/vault/deep/file")
    assert not await refused(pc, "Read", file_path=str(pc / "notes" / "todo.md"))
    assert "Read(//**/notes/old)" in side_reading.deny_rules() and "Read(//srv/vault/**)" in side_reading.deny_rules()


async def test_a_place_that_is_a_link_closes_what_it_leads_to(pc, named):
    (pc / "linked").symlink_to(pc / "notes")
    named(f"{pc}/linked")
    assert await refused(pc, "Read", file_path=str(pc / "notes" / "todo.md"))
    assert "Read(//**/notes/**)" in side_reading.deny_rules()


def test_a_secret_place_that_is_no_plain_absolute_path_is_reported_and_the_others_still_count(pc, named, caplog):
    named("notes/old, /srv/a [old], /srv/b*, /srv/vault")
    assert all(place in caplog.text for place in ("'notes/old'", "'/srv/a [old]'", "'/srv/b*'"))
    assert side_reading.named_places == ["/srv/vault", "/srv/vault/*"]


def test_the_secret_places_come_from_the_bridge_s_own_setting(pc, named, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_VOICE_SECRET_PLACES", "/srv/vault")
    build_server(SessionManager(Store(tmp_path / "b.db"), project_root=tmp_path))
    assert "/srv/vault/*" in side_reading.patterns()


async def test_a_path_the_bridge_can_t_check_stays_closed_to_the_side_session(pc):
    assert await refused(pc, "Read", file_path="notes\0.txt")


async def test_the_side_session_reads_any_other_file_in_its_folder_or_out_of_it(pc):
    assert not await refused(pc, "Read", file_path=str(pc / "work" / "app" / "app.py"))
    assert not await refused(pc, "Read", file_path=str(pc / "notes" / "todo.md"))
    assert not await refused(pc, "Grep", pattern="x")
    assert not await refused(pc, "Grep", pattern="x", path=str(pc))
    assert not await refused(pc, "Glob", pattern="**/*.py")


async def test_a_side_session_in_a_secret_folder_searches_nothing_there(pc):
    call = {"tool_name": "Grep", "tool_input": {"pattern": "x"}, "cwd": str(pc / ".ssh")}
    out = await fork.refuse_changes(call, None, None)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_the_side_session_is_given_the_list_as_deny_rules():
    # Claude Code applies these to a search over a folder and to a file named with an @, which no hook sees.
    denied = json.loads(fork.fork_options("desk-1", "/x").settings)["permissions"]["deny"]
    assert denied == side_reading.deny_rules()
    for rule in (
        "Read(//**/.ssh/**)",
        "Read(//**/.config/claude-voice/env*)",
        "Read(//**/.config/**/*token*)",
        "Read(//**/.env)",
        "Read(//**/*secrets.yaml*)",
        "Read(//**/Login Data*)",
        "Read(//**/.mozilla/**)",
        "Read(//run/secrets/**)",
        "Read(//proc/**/environ)",
    ):
        assert rule in denied
