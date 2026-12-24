"""A name a running session has given up can be taken by another one, and then reaches that one only.

A new coordinating session couldn't be given the name the old one had given up while the old one still
ran, since old names keep reaching the session that had them (2026-12-24)."""

import os

import pytest
from live_files import live_session, session_pid
from mcp.client import Client
from test_launch import bridge
from test_name_upkeep import StarredStarter, world
from test_rename import SID, Recorder, call, job_record, jobs, live, names, own_pid, root, server, words, write

from claude_voice import given_up_names, renames
from claude_voice.store import Store

__all__ = ["jobs", "live", "root", "world"]  # fixtures

NEW = "11111111-3840-4006-864a-5aa9930e26e0"


def two(live, root, old="Lead*", new="Lead*-15d9", status="idle"):
    """The old holder of the name and the session that is to take it, both running in the background."""
    write(live, own_pid(live), SID, old, root, status=status, kind="bg")
    write(live, os.getppid(), NEW, new, root, kind="bg")


async def renamed(c, live, root, session, new):
    out = await call(c, "rename_session", session=session, new_name=new, owner_chose=True)
    # The running session takes its new name from its job record, as Claude Code does.
    write(
        live,
        own_pid(live) if out["claude_session_id"] == SID else os.getppid(),
        out["claude_session_id"],
        new,
        root,
        kind="bg",
    )
    return out


@pytest.fixture
def given_up(tmp_path, root, live, jobs):
    two(live, root)
    job_record(jobs, SID, "Lead*")
    job_record(jobs, NEW, "Lead*-15d9")


async def test_a_name_a_running_session_has_given_up_is_free(tmp_path, root, live, jobs, given_up):
    async with Client(server(tmp_path, root, live, jobs)) as c:
        await renamed(c, live, root, "Lead*", "Old lead")
        await renamed(c, live, root, "Lead*-15d9", "Lead*")
        assert sorted(await names(c)) == ["Lead*", "Old lead"]
    deliver = Recorder()
    async with Client(server(tmp_path, root, live, jobs, deliver=deliver)) as c:  # the bridge restarted
        for said in ("Lead", "Lead*", "Old lead"):
            await call(c, "message_active_session", session=said, message=said)
        assert words(deliver.sent) == [("Lead*", "Lead"), ("Lead*", "Lead*"), ("Old lead", "Old lead")]
        res = await c.call_tool("rename_session", {"session": "Old lead", "new_name": "Lead", "owner_chose": True})
        assert res.is_error and "in use" in res.content[0].text


async def test_a_taken_name_does_not_reach_the_old_session_while_the_new_one_is_down(
    tmp_path, root, live, jobs, given_up
):
    async with Client(server(tmp_path, root, live, jobs)) as c:
        await renamed(c, live, root, "Lead*", "Old lead")
        await renamed(c, live, root, "Lead*-15d9", "Lead*")
    store = Store(tmp_path / "b.db")
    assert "Lead*" not in store.old_names().get(SID, [])
    (live / f"{os.getppid()}.json").unlink()  # the new holder is down
    old = [{"sessionId": SID, "name": "Old lead", "aliases": store.old_names().get(SID, [])}]
    assert renames.find(old, "Lead") is None  # a wake or a word for the new one doesn't go to the old


def test_a_session_no_longer_answers_to_an_old_name_another_session_has_taken(tmp_path):
    store = Store(tmp_path / "b.db")
    store.rename("old", "Lead*", "Old lead", ["Lead*", "lead", "Payroll"])
    store.rename("new", "x", "Lead*", ["x", "Lead"])
    given_up_names.take(store, "new", "Lead*")
    left = store.old_names()
    assert left["old"] == ["Payroll"] and sorted(left["new"]) == ["Lead", "x"]  # its own old names stay


async def test_a_name_with_a_status_added_is_still_in_use_without_it(tmp_path, root, live, jobs, given_up):
    async with Client(server(tmp_path, root, live, jobs)) as c:
        await renamed(c, live, root, "Lead*", "Lead* (waiting)")
        res = await c.call_tool("rename_session", {"session": NEW, "new_name": "Lead*", "owner_chose": True})
        assert res.is_error and "in use" in res.content[0].text


async def test_a_session_started_under_a_given_up_name_gets_it(world):
    starter = StarredStarter(world / "live")
    old = {"pid": session_pid(world / "live", "old"), "sessionId": "old-id", "name": "Old lead", "status": "idle"}
    live_session(world / "live", {**old, "cwd": str(world / "home" / "billing")})
    store = Store(world / "b.db")
    store.rename("old-id", "Old lead", "Old lead", ["Lead*"])
    async with Client(bridge(world, starter)) as c:
        asked = {"folder": "billing", "name": "Lead*", "owner_chose": True}
        out = (await c.call_tool("start_active_session", asked)).structured_content
    assert out["name"] == "Lead*"
    assert store.old_names() == {}


def test_a_name_is_the_session_s_that_has_it_now_before_one_that_had_it():
    rows = [{"name": "Lead*", "sessionId": "new"}, {"name": "Old lead", "sessionId": "old", "aliases": ["Lead*"]}]
    assert renames.by_name(rows) == {"Lead*": "new", "Old lead": "old"}
