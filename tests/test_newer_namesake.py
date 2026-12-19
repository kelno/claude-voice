"""A call that gives a session's id goes to that session, and says so when a session last active after
it carries the same name (owner, 2026-12-19, ledger F447, F491): on 2026-12-16 a message went by id to
an old shaman, resuming it beside the running one, and nothing told the caller a newer one existed."""

from mcp.client import Client
from test_most_recent import DAY, NOW, background, deliveries, two_shamans, world  # noqa: F401
from test_start import OLD, Starter, resuming

from claude_voice import most_recent, newer_namesake

BY_RECORD = most_recent.recorded


def test_a_call_by_id_names_a_newer_session_that_shares_its_name():
    rows = [
        {"name": "Shaman*", "sessionId": "old", "updatedAt": 1_000},
        {"name": "shaman", "sessionId": "new", "updatedAt": 2_000},
        {"name": "Chief*", "sessionId": "chief", "updatedAt": 3_000},
    ]
    assert newer_namesake.newer(rows, "old", BY_RECORD)["sessionId"] == "new"
    # The newest of a name, a session no other shares, a name rather than an id, an id nobody has: none.
    assert newer_namesake.newer(rows, "new", BY_RECORD) is None
    assert newer_namesake.newer(rows, "chief", BY_RECORD) is None
    assert newer_namesake.newer(rows, "Shaman*", BY_RECORD) is None
    assert newer_namesake.newer(rows, "gone", BY_RECORD) is None
    # It goes by when each was last active as it is told, rather than by the rows' own times.
    assert (
        newer_namesake.newer(rows, "new", lambda d: {"old": 9, "new": 1, "chief": 0}[d["sessionId"]])["sessionId"]
        == "old"
    )


def test_a_session_given_by_id_answers_to_its_name_without_its_status():
    # A session renamed "Shaman (retired …)" still answers to "Shaman" (ledger Q226), so a call to it
    # by id is the case of 2026-12-16 all over again.
    rows = [
        {"name": "Shaman (retired 2026-12-16)", "sessionId": "old", "updatedAt": 1_000},
        {"name": "Shaman*", "sessionId": "new", "updatedAt": 2_000},
    ]
    assert newer_namesake.newer(rows, "old", BY_RECORD)["sessionId"] == "new"


def server_for(tmp_path, world, closed_when, running_when):  # noqa: F811
    projects, jobs, log = two_shamans(tmp_path, world, closed_when=closed_when, running_when=running_when)
    delivered, deliver = deliveries()
    starter = Starter(world[1])
    server = resuming(
        tmp_path,
        world,
        starter,
        background_sessions=background,
        deliver=deliver,
        daemon_log=log,
        jobs_dir=jobs,
        projects_dir=projects,
    )
    return server, starter, delivered


async def test_a_message_by_id_to_an_older_session_warns_and_still_goes_there(tmp_path, world):  # noqa: F811
    # As on 2026-12-16: the old shaman, closed, given by its id while the running one worked after it.
    server, starter, delivered = server_for(tmp_path, world, closed_when=NOW - DAY, running_when=NOW)
    async with Client(server) as c:
        out = (await c.call_tool("message_active_session", {"session": OLD, "message": "Hi"})).structured_content
    assert [sid for _, sid in starter.woken] == [OLD] and len(delivered) == 1
    assert "running-id" in out["newer_namesake"] and "Shaman*" in out["newer_namesake"]


async def test_a_resume_by_id_of_an_older_session_warns(tmp_path, world):  # noqa: F811
    server, starter, _ = server_for(tmp_path, world, closed_when=NOW - DAY, running_when=NOW)
    async with Client(server) as c:
        out = (await c.call_tool("attach_conversation", {"claude_session_id": OLD})).structured_content
    assert [sid for _, sid in starter.woken] == [OLD]
    assert "running-id" in out["newer_namesake"]


async def test_a_call_by_id_to_the_newest_of_its_name_carries_no_warning(tmp_path, world):  # noqa: F811
    server, starter, delivered = server_for(tmp_path, world, closed_when=NOW - DAY, running_when=NOW)
    async with Client(server) as c:
        by_id = await c.call_tool("message_active_session", {"session": "running-id", "message": "Hi"})
        by_name = await c.call_tool("message_active_session", {"session": "Shaman*", "message": "Hi"})
    assert starter.woken == [] and len(delivered) == 2
    assert "newer_namesake" not in by_id.structured_content and "newer_namesake" not in by_name.structured_content
